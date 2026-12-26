"""Disposable PostgreSQL/Redis instances and bounded one-shot migration jobs."""

import secrets

from . import workloads as w
from .kube import resource, wait_for
from .lifecycle import stamp

POSTGRES = "postgres:16-alpine"
REDIS = "redis:7-alpine"


def ref(rev, key):
    return {"secretKeyRef": {"name": "data-" + rev, "key": key}}


def job(k, s, rev, role, image, command, env, timeout, **opts):
    name, labels, pod = w.pod(s, role, rev, image, env, command=command, **opts)
    pod["restartPolicy"] = "Never"
    ns = s["key"]
    k.create(
        "jobs",
        ns,
        resource(
            "Job",
            name,
            labels,
            spec={
                "activeDeadlineSeconds": timeout,
                "backoffLimit": 0,
                "template": {"metadata": {"labels": labels}, "spec": pod},
            },
        ),
    )

    def complete():
        status = k.get("jobs", ns, name).get("status", {})
        if status.get("failed"):
            raise RuntimeError(f"{role} job failed")
        return status.get("succeeded")

    wait_for(complete, timeout + 5, name)


def start(k, s, app, rev, old):
    if not (app.postgres or app.redis):
        return
    ns = s["key"]
    db = "db-" + rev
    cache = "cache-" + rev
    creds = {}
    if app.postgres:
        password = secrets.token_urlsafe(32)
        creds.update(
            root=secrets.token_urlsafe(32),
            password=password,
            db=f"postgresql://board:{password}@{db}:5432/board",
        )
    if app.redis:
        token = secrets.token_urlsafe(32)
        creds.update(cache=f"redis://:{token}@{cache}:6379/0", token=token)
    k.create("secrets", ns, resource("Secret", "data-" + rev, {"rev": rev}, stringData=creds))
    if app.redis:
        w.deploy(
            k,
            s,
            "cache",
            rev,
            REDIS,
            {"REDIS_PASSWORD": ref(rev, "token")},
            6379,
            {"tcpSocket": {"port": 6379}},
            command=["redis-server"],
            args=[
                "--save",
                "",
                "--appendonly",
                "no",
                "--maxmemory",
                "64mb",
                "--requirepass",
                "$(REDIS_PASSWORD)",
            ],
            uid=999,
            cpu=200,
            memory=128,
        )
        w.ready(k, ns, cache, app.timeout)
    if not app.postgres:
        return
    k.create(
        "persistentvolumeclaims",
        ns,
        resource(
            "PersistentVolumeClaim",
            db,
            {"rev": rev},
            spec={"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}},
        ),
    )
    w.deploy(
        k,
        s,
        "db",
        rev,
        POSTGRES,
        {"POSTGRES_PASSWORD": ref(rev, "root"), "PGDATA": "/var/lib/postgresql/data/pgdata"},
        5432,
        {"exec": {"command": ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]}},
        volumes=[
            {"name": "storage", "persistentVolumeClaim": {"claimName": db}},
            {"name": "socket", "emptyDir": {}},
        ],
        mounts=[
            {"name": "storage", "mountPath": "/var/lib/postgresql/data"},
            {"name": "socket", "mountPath": "/var/run/postgresql"},
        ],
        uid=70,
        cpu=500,
        memory=384,
    )
    w.ready(k, ns, db, app.timeout)
    # The owner login is confined to a single database. No root credentials reach app code or dumps.
    job(
        k,
        s,
        rev,
        "seed",
        POSTGRES,
        [
            "sh",
            "-ec",
            """
      until pg_isready -q -t 2; do sleep 1; done
      psql -X -v ON_ERROR_STOP=1 -c "CREATE ROLE board LOGIN PASSWORD '$BOARD_PASSWORD'"
      createdb -O board board
      psql -X -v ON_ERROR_STOP=1 -c 'REVOKE CONNECT ON DATABASE postgres FROM PUBLIC'
      """,
        ],
        {
            "PGHOST": db,
            "PGUSER": "postgres",
            "PGPASSWORD": ref(rev, "root"),
            "BOARD_PASSWORD": ref(rev, "password"),
        },
        app.timeout,
        uid=70,
    )
    if app.data != "fresh" and old and old.get("postgres"):
        clone(k, s, app, rev, old["rev"])


def clone(k, s, app, rev, previous):
    ns = s["key"]
    source = {"rev": previous, "role": "db"}
    copier = {"rev": rev, "role": "copy"}
    # The only cross-revision edge is removed before application code can run.
    policies = []
    try:
        for direction, target, peer in [("ingress", source, copier), ("egress", copier, source)]:
            rule = {
                "from" if direction == "ingress" else "to": [{"podSelector": {"matchLabels": peer}}],
                "ports": [{"port": 5432}],
            }
            spec = {
                "podSelector": {"matchLabels": target},
                "policyTypes": [direction.capitalize()],
                direction: [rule],
            }
            p = k.create(
                "networkpolicies",
                ns,
                resource("NetworkPolicy", "clone-" + direction + "-" + rev, {"rev": rev}, spec=spec),
            )
            policies.append(p["metadata"])
        s["copy_started"] = stamp()
        k.save(s)
        job(
            k,
            s,
            rev,
            "copy",
            POSTGRES,
            [
                "sh",
                "-ec",
                """
          until pg_isready -q -t 2 -d "$SOURCE" && pg_isready -q -t 2 -d "$TARGET"; do sleep 1; done
          if [ "$DRAIN" = preserve ]; then
            for n in $(seq 1 30); do
              busy=$(psql -XAt "$SOURCE" -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_stat_activity WHERE datname='board' AND pid<>pg_backend_pid() AND xact_start IS NOT NULL")
              if [ "$busy" = 0 ]; then break; fi
              sleep 1
            done
            test "$busy" = 0
          fi
          pg_dump -Fc --no-owner --no-privileges -f /tmp/snapshot "$SOURCE"
          pg_restore --single-transaction --no-owner --no-privileges -d "$TARGET" /tmp/snapshot
          """,
            ],
            {"SOURCE": ref(previous, "db"), "TARGET": ref(rev, "db"), "DRAIN": app.data},
            app.timeout,
            uid=70,
        )
        s["copy_finished"] = stamp()
        k.save(s)
    finally:
        for p in policies:
            k.delete("networkpolicies", ns, p["name"], p["uid"])


def scale_apps(k, s, old, count):
    """Fence every app writer, including background workers, by stopping its pods."""
    ns = s["key"]
    roles = old["services"]
    for role in roles:
        k.patch("deployments", ns, role + "-" + old["rev"], {"spec": {"replicas": count}})
    if count == 0:
        wait_for(
            lambda: (
                not any(
                    p["metadata"]["labels"].get("role") in roles
                    for p in k.items("pods", ns, "rev=" + old["rev"])
                )
            ),
            75,
            "writer shutdown",
        )
    else:
        for role in roles:
            w.ready(k, ns, role + "-" + old["rev"], 90)
