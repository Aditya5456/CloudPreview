"""Reconcile authoritative PR state. Missing pages and API failures never imply closure."""

import json
import logging
import os
import time

import httpx

from .github import WORKFLOW, GitHub, authorize
from .kube import SYSTEM, resource
from .lifecycle import identity
from .local_github import LocalGitHub
from .lock import schedule
from .retention import cleanup, retired
from .settings import App, admission, demand

log = logging.getLogger("preview")


class Superseded(RuntimeError):
    """The PR changed while the candidate was starting."""


class Watcher:
    def __init__(self, c, gh):
        self.c, self.k, self.gh = c, c.k, gh
        self.policy = c.policy
        metadata = gh.get("")
        self.repo_id = metadata["id"]
        self.branch = metadata["default_branch"]
        self.repo = gh.repo

    def read(self, key):
        obj = self.k.get("configmaps", SYSTEM, "build-" + key)
        if not obj:
            return {}
        if obj["metadata"]["labels"].get("preview-kind") != "build":
            raise RuntimeError("Invalid build record")
        return json.loads(obj["data"]["build"])

    def save(self, key, b):
        name = "build-" + key
        data = {"build": json.dumps(b)}
        live = self.k.get("configmaps", SYSTEM, name)
        if not live:
            self.k.create(
                "configmaps",
                SYSTEM,
                resource(
                    "ConfigMap",
                    name,
                    {"preview-kind": "build", "repository": str(self.repo_id)},
                    data=data,
                ),
            )
        else:
            self.k.patch(
                "configmaps",
                SYSTEM,
                name,
                {"metadata": {"resourceVersion": live["metadata"]["resourceVersion"]}, "data": data},
            )

    def status(self, key, b, state, detail):
        s = self.k.read_state(key)
        active = (s or {}).get("active")
        text = f"{detail} · attempted {b['sha'][:8]} · serving " + (
            active["sha"][:8] if active else "none"
        )
        payload = {"context": "preview/environment", "description": text[:140], "state": state}
        url = os.getenv("PREVIEW_ORIGIN", "").format(key=key)
        if active and url.startswith("https://"):
            payload["target_url"] = url
        elif isinstance(self.gh, LocalGitHub) and state == "success" and active:
            payload["description"] = (text + f" · http://{key}.localhost:8080/")[:140]
            payload["target_url"] = f"https://github.com/{self.repo}/actions/runs/{b['run']}"
        if b.get("reported") != payload:
            self.gh.request("/statuses/" + b["sha"], "POST", json=payload)
            b["reported"] = payload
            self.save(key, b)
            print(f"{self.repo} {key} {payload['description']}", flush=True)

    def cancel(self, b):
        if b.get("run") and not b.get("done"):
            run = self.gh.get("/actions/runs/" + str(b["run"]))
            if run["status"] != "completed":
                self.gh.request("/actions/runs/" + str(b["run"]) + "/cancel", "POST")

    def pending_capacity(self):
        # Count already-dispatched builds before spending another runner minute.
        rows = self.k.states()
        live = {s["key"] for s in rows if s.get("uid")}
        for cm in self.k.items("configmaps", SYSTEM, "preview-kind=build"):
            build = json.loads(cm["data"]["build"])
            key = cm["metadata"]["name"].removeprefix("build-")
            if key in live or not build.get("run") or build.get("failed"):
                continue
            app = App.model_validate(build["app"])
            rows.append(
                {"key": key, "uid": "reserved", "reserve": demand(app), "spare": build.get("spare", {})}
            )
        return rows

    def reconcile(self, number):
        key = identity(self.repo_id, number)
        pr = self.gh.get(f"/pulls/{number}")
        if pr["number"] != number or pr["base"]["repo"]["id"] != self.repo_id:
            raise ValueError("Repository mismatch")
        b = self.read(key)
        existing = self.k.read_state(key)
        if existing and existing.get("source") != "github":
            raise RuntimeError("Local replay owns this name")
        if pr["state"] == "closed":
            if existing:
                self.c.remove(self.repo_id, number)
            if b:
                self.cancel(b)
                if isinstance(self.gh, LocalGitHub):
                    self.gh.discard(b)
                self.status(key, b, "success", "Preview removed")
                cleanup(self.gh, retired(b), [])
                meta = self.k.get("configmaps", SYSTEM, "build-" + key)["metadata"]
                self.k.delete("configmaps", SYSTEM, "build-" + key, meta["uid"])
            return
        sha = pr["head"]["sha"]
        external, approver, eligible = authorize(self.gh, self.repo_id, pr, self.policy)
        if (self.policy.target == "external" and not external) or (
            self.policy.target == "shared" and external and self.policy.isolation == "dedicated"
        ):
            if existing:
                self.c.remove(self.repo_id, number)
            if b:
                self.cancel(b)
                meta = self.k.get("configmaps", SYSTEM, "build-" + key)["metadata"]
                self.k.delete("configmaps", SYSTEM, "build-" + key, meta["uid"])
            return
        if existing and existing.get("external") != external:
            self.c.remove(self.repo_id, number)
            existing = None
        if b.get("sha") != sha or b.get("approver") != approver or b.get("external") != external:
            self.cancel(b)
            b = {
                "imported": b.get("imported", []),
                "artifacts": b.get("artifacts", []),
                "retired": retired(b),
                "sha": sha,
                "external": external,
                "approver": approver,
                "target": self.policy.target,
                "pr": number,
            }
            self.save(key, b)
        if not eligible:
            if existing and external:
                self.c.remove(self.repo_id, number)
            return self.status(key, b, "pending", "Approval required or excluded")
        if external:
            from .isolation import verify_external

            try:
                verify_external(self.k, self.policy)
            except RuntimeError:
                if existing:
                    self.c.remove(self.repo_id, number)
                return self.status(key, b, "error", "External isolation unavailable")
        if b.get("failed"):
            return self.status(key, b, "failure", b["failed"])
        if not b.get("run"):
            app = self.gh.config(self.branch)
            if external and (app.data != "fresh" or any(s.secrets for s in app.services.values())):
                return self.status(key, b, "error", "External preview requires disposable data")
            with schedule(self.k):
                spare = admission(self.policy, app, self.pending_capacity(), key)
                if spare is False:
                    return self.status(key, b, "pending", "Queued for capacity")
                b["spare"] = spare
                b["app"] = app.model_dump()
                b["run"] = self.gh.dispatch(self.branch, number, sha, app, approver)
                self.save(key, b)
            return self.status(key, b, "pending", "Building")
        app = App.model_validate(b["app"])
        if not b.get("images"):
            run = self.gh.get(f"/actions/runs/{b['run']}")
            if run["status"] != "completed":
                return self.status(key, b, "pending", "Building")
            b["done"] = True
            if (
                run["conclusion"] != "success"
                or run["event"] != "workflow_dispatch"
                or run["head_branch"] != self.branch
                or run["path"] != ".github/workflows/" + WORKFLOW
                or run["id"] != b["run"]
            ):
                b["failed"] = "Build rejected"
                self.save(key, b)
                return self.status(key, b, "failure", b["failed"])
            b["images"] = self.gh.receipt(b["run"], sha, app)
            if isinstance(self.gh, LocalGitHub):
                self.gh.install(b)
            self.save(key, b)

        def confirm():
            current = self.gh.get(f"/pulls/{number}")
            if current["head"]["sha"] != sha or authorize(
                self.gh, self.repo_id, current, self.policy
            ) != (external, approver, True):
                raise Superseded("PR changed or approval revoked")

        try:
            result = self.c.apply(
                self.repo_id, self.repo, number, sha, app, b["images"], "github", external, confirm
            )
        except Superseded:
            # Re-read now so a close revokes the previous route in this poll.
            return self.reconcile(number)
        except httpx.HTTPError:
            raise
        except Exception:
            failed = self.k.read_state(key)
            if failed and failed["status"] == "failed" and failed["head"] == sha:
                b["failed"] = "Deployment failed"
                self.save(key, b)
                self.status(key, b, "failure", b["failed"])
            raise
        ready = result["status"] == "ready"
        self.status(key, b, "success" if ready else "pending", "Ready" if ready else "Queued")
        if ready and b.get("retired"):
            cleanup(self.gh, b["retired"], b["images"].values())
            b["retired"] = []
            self.save(key, b)

    def tick(self):
        # Reconcile known PRs even when they fall out of the open list.
        known = {
            s["pr"]
            for s in self.k.states()
            if s.get("repo_id") == self.repo_id and s.get("source") == "github"
        }
        for cm in self.k.items("configmaps", SYSTEM, f"preview-kind=build,repository={self.repo_id}"):
            known.add(json.loads(cm["data"]["build"])["pr"])
        ids = [
            p["number"] for p in self.gh.pages("/pulls", state="open", sort="created", direction="asc")
        ]
        for n in sorted(known - set(ids)) + ids:
            try:
                with schedule(self.k, lease=f"watch-r{self.repo_id}-pr{n}", timeout=2):
                    self.reconcile(n)
            except Exception as exc:  # noqa: BLE001 - reconcile other PRs independently
                log.warning("PR %d will be reconciled again (%s)", n, type(exc).__name__)


def watch(controller, repo, interval, once=False, local_github=False, app_file="preview.yaml"):
    if local_github:
        gh = LocalGitHub(repo, controller, app_file)
    elif app_file != "preview.yaml":
        raise ValueError("Alternative contracts require --local-github")
    else:
        gh = GitHub(repo)
    watcher = None
    while True:
        try:
            controller.resume()
            watcher = watcher or Watcher(controller, gh)
            watcher.tick()
        except Exception as exc:
            log.warning("Sync interrupted (%s). Retaining last known state.", type(exc).__name__)
            if once:
                raise
        if once:
            return
        time.sleep(max(20, interval))
