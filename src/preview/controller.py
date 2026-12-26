"""State machine shared by the local replay command and the GitHub poller."""

import hashlib
import json
import logging
import os
import re
import secrets

from . import data
from . import workloads as w
from .kube import MANAGED, MANAGER, resource
from .lifecycle import close, identity, stamp
from .lock import schedule
from .settings import App, Policy, admission, demand

log = logging.getLogger(__name__)


def validate_images(app, images, source):
    if set(images) != set(app.services):
        raise ValueError("Missing or unexpected image")
    if source != "local" and not all(
        re.fullmatch(r"ghcr\.io/[\w./-]+@sha256:[a-f0-9]{64}", i) for i in images.values()
    ):
        raise ValueError("GitHub builds must supply immutable registry digests")


def labels(app):
    edges = {name: svc.connects for name, svc in app.services.items()}
    if app.redis:
        edges["cache"] = []
    if app.postgres:
        edges.update(db=[], seed=["db"], copy=["db"], migrate=["db"])
    return edges


def secrets_for(k, s, app, rev):
    refs = {value for svc in app.services.values() for value in svc.secrets.values()}
    if s["external"] and refs:
        raise ValueError("External apps cannot access operator secrets")
    if refs:
        data = {ref: os.environ["PREVIEW_SECRET_" + ref.upper().replace("-", "_")] for ref in refs}
        k.ensure("secrets", s["key"], resource("Secret", "app-" + rev, {"rev": rev}, stringData=data))
    if s.get("pull_secret"):
        auth = os.environ["PREVIEW_REGISTRY_CONFIG"]
        k.ensure(
            "secrets",
            s["key"],
            resource(
                "Secret",
                "registry",
                type="kubernetes.io/dockerconfigjson",
                stringData={".dockerconfigjson": auth},
            ),
        )


def service_env(app, role, s, rev):
    svc = app.services[role]
    env = dict(svc.env)
    env.update(PREVIEW_PR=s["pr"], PREVIEW_SHA=s["head"], PREVIEW_REVISION=rev, PREVIEW_ROLE=role)
    if svc.port:
        env["PORT"] = svc.port
    for name, ref in svc.secrets.items():
        env[name] = {"secretKeyRef": {"name": "app-" + rev, "key": ref}}
    for target in svc.connects:
        if target == "db":
            env["DATABASE_URL"] = data.ref(rev, "db")
        if target == "cache":
            env["REDIS_URL"] = data.ref(rev, "cache")
        if target in app.services and app.services[target].port:
            env[target.upper().replace("-", "_") + "_URL"] = (
                f"http://{target}-{rev}:{app.services[target].port}"
            )
    return env


def stage(k, s, app, images, rev, old):
    ns = s["key"]
    edges = labels(app)
    w.network(k, ns, rev, edges)
    secrets_for(k, s, app, rev)
    data.start(k, s, app, rev, old)
    if app.migration:
        role = "api" if "api" in app.services else "web"
        env = {"DATABASE_URL": data.ref(rev, "db"), "PREVIEW_PR": s["pr"], "PREVIEW_SHA": s["head"]}
        data.job(k, s, rev, "migrate", images[role], app.migration, env, app.timeout)
    for role, svc in app.services.items():
        env = service_env(app, role, s, rev)
        check = {"httpGet": {"path": svc.ready, "port": svc.port}} if svc.port else None
        w.deploy(
            k,
            s,
            role,
            rev,
            images[role],
            env,
            svc.port,
            check,
            command=svc.command,
            cpu=svc.cpu,
            memory=svc.memory,
        )
    for role in app.services:
        w.ready(k, ns, role + "-" + rev, app.timeout)
    return {
        "sha": s["head"],
        "rev": rev,
        "web": app.services["web"].port,
        "api": app.services["api"].port if "api" in app.services else None,
        "services": list(app.services),
        "postgres": app.postgres,
        "redis": app.redis,
    }


def fingerprint(sha, app, images):
    return hashlib.sha256(
        json.dumps([sha, app.model_dump(), images], sort_keys=True).encode()
    ).hexdigest()


class Controller:
    def __init__(self, k, policy=None):
        self.k = k
        self.policy = policy or Policy()

    def apply(
        self,
        repo_id,
        repo,
        pr,
        sha,
        app,
        images,
        source="local",
        external=False,
        confirm=None,
        expected_version=None,
    ):
        k = self.k
        key = identity(repo_id, pr)
        if source != "local" and confirm is None:
            raise ValueError("Missing approval check")
        validate_images(app, images, source)
        if not re.fullmatch(r"[a-f0-9]{7,64}", sha):
            raise ValueError("Invalid commit")
        with schedule(k) as valid:
            s = k.read_state(key)
            if expected_version is not None and (not s or s["_version"] != expected_version):
                # Another operator closed or superseded this queued replay.
                return s
            if s and s.get("source", "local") != source:
                raise RuntimeError("Target already owned by another event source")
            if s and s["status"] == "deleting":
                raise RuntimeError("Deletion in progress")
            if s and s.get("external", False) != external:
                raise RuntimeError("Remove previous trust tier before redeploying")
            fp = fingerprint(sha, app, images)
            runtime = None
            if external:
                from .isolation import verify_external

                runtime = verify_external(k, self.policy)
                if app.data != "fresh":
                    raise ValueError("External PRs require disposable data")
            if s and app.access == "public" and s["access"] != "public" and app.data != "fresh":
                raise ValueError("Public access requires fresh data")
            spare = admission(self.policy, app, k.states(), key)
            if s and s.get("deployed") == fp and s["status"] == "ready":
                ns = k.get("namespaces", "", key)
                if (
                    not ns
                    or ns["metadata"]["uid"] != s["uid"]
                    or ns["metadata"].get("deletionTimestamp")
                ):
                    raise RuntimeError("Active namespace missing or replaced")
                return s
            if not s:
                s = {
                    "key": key,
                    "repo": repo,
                    "repo_id": repo_id,
                    "pr": pr,
                    "owner": secrets.token_hex(12),
                    "active": None,
                    "access": app.access,
                    "created": stamp(),
                    "source": source,
                    "external": external,
                }
            s.update(
                head=sha,
                updated=stamp(),
                error="",
                strategy=app.strategy,
                shape=app.shape,
                runtime=runtime,
                data=app.data,
                postgres=app.postgres,
                desired={"app": app.model_dump(), "images": images},
                quota=self.policy.quota,
                bind_controller=self.policy.bind_controller,
                pull_secret=self.policy.image_pull_secret,
            )
            if spare is False:
                s.update(status="queued")
                k.save(s)
                return s
            if confirm:
                confirm()
            old = s.get("active") or s.get("recovery")
            s.update(status="deploying", spare=spare, pending_demand=demand(app))
            k.save(s)
            w.isolate(k, s)
            if s.get("candidate"):
                w.retire(k, key, s["candidate"])
            if s.get("paused") and old and s.get("active"):
                data.scale_apps(k, s, old, 1)
                s.update(paused=False)
            rev = secrets.token_hex(5)
            s["candidate"] = rev
            k.save(s)
            try:
                if old and (app.strategy == "in-place" or app.data == "preserve"):
                    s.update(paused=True, recovery=old)
                    if app.strategy == "in-place":
                        s["active"] = None
                    k.save(s)
                    data.scale_apps(k, s, old, 0)
                active = stage(k, s, app, images, rev, old)
                valid()
                if confirm:
                    confirm()
                if external:
                    verify_external(k, self.policy)
                valid()
                s.update(
                    status="ready",
                    deployed=fp,
                    updated=stamp(),
                    candidate=None,
                    active=active,
                    access=app.access,
                    reserve=demand(app),
                    pending_demand=None,
                    recovery=None,
                    paused=False,
                    retiring=old["rev"] if old else None,
                )
                k.save(s)
            except Exception as exc:
                live = k.read_state(key)
                if live and live.get("candidate") == rev:
                    valid()
                    w.retire(k, key, rev)
                    if live.get("paused") and live.get("active"):
                        data.scale_apps(k, live, old, 1)
                        live.update(paused=False, recovery=None)
                    live.update(candidate=None, pending_demand=None)
                    live.update(
                        status="failed",
                        updated=stamp(),
                        error=str(exc)[:180]
                        if isinstance(exc, (TimeoutError, ValueError))
                        else type(exc).__name__,
                    )
                    k.save(live)
                raise
            if old:
                w.retire(k, key, old["rev"])
                s["retiring"] = None
                k.save(s)
            return s

    def remove(self, repo_id, pr):
        with schedule(self.k):
            close(self.k, identity(repo_id, pr))

    def resume(self):
        """Run each retry independently. Never guess ownership from a namespace name."""
        states = self.k.states()
        known = {s["key"] for s in states}
        for ns in self.k.items("namespaces", "", MANAGED + "=" + MANAGER):
            meta = ns["metadata"]
            if meta["labels"].get("preview-id") and meta["name"] not in known:
                log.error("Orphan namespace %s needs owner verification", meta["name"])
        for state in sorted(states, key=lambda s: s.get("created", "")):
            try:
                self.recover(state)
            except Exception as exc:  # noqa: BLE001 - continue independent cleanup retries
                log.warning("Retry required for %s (%s)", state["key"], type(exc).__name__)

    def recover(self, s):
        if s.get("retiring") and s["status"] != "deleting":
            with schedule(self.k):
                s = self.k.read_state(s["key"])
                if not s:
                    return
                if s.get("retiring"):
                    w.isolate(self.k, s)
                    w.retire(self.k, s["key"], s["retiring"])
                    s["retiring"] = None
                    self.k.save(s)
        if s["status"] == "deleting":
            with schedule(self.k):
                latest = self.k.read_state(s["key"])
                if latest and latest["owner"] == s["owner"] and latest["status"] == "deleting":
                    close(self.k, s["key"])
        elif s.get("source") == "local" and s["status"] in {"queued", "deploying"}:
            self.apply(
                s["repo_id"],
                s["repo"],
                s["pr"],
                s["head"],
                App.model_validate(s["desired"]["app"]),
                s["desired"]["images"],
                expected_version=s["_version"],
            )
