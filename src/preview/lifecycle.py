"""PR state changes. Revoking the route always precedes namespace removal."""

from datetime import UTC, datetime

from .kube import MANAGED, MANAGER, SYSTEM, wait_for


def stamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def identity(repo, pr):
    if not (0 < int(repo) < 10**19 and 0 < int(pr) < 10**10):
        raise ValueError("Expected numeric repository ID and pull request number")
    return f"preview-r{int(repo)}-pr{int(pr)}"


def close(k, key):
    s = k.read_state(key)
    if not s:
        return
    s.update(status="deleting", active=None, updated=stamp())
    k.save(s)
    ns = k.get("namespaces", "", key)
    if ns:
        meta = ns["metadata"]
        if (
            meta["labels"].get(MANAGED) != MANAGER
            or meta["labels"].get("preview-owner") != s["owner"]
            or meta["uid"] != s.get("uid", meta["uid"])
        ):
            raise RuntimeError("Ownership mismatch. Refusing namespace deletion.")
        k.delete("namespaces", "", key, meta["uid"])
        wait_for(lambda: not k.get("namespaces", "", key), 90, "namespace deletion")
    # Storage reclamation may lag namespace deletion or be blocked by a Retain policy.
    # Never delete a PV directly. Keep the tombstone until the provisioner finishes.
    if s.get("uid"):
        wait_for(
            lambda: (
                not any(
                    p.get("spec", {}).get("claimRef", {}).get("namespace") == key
                    for p in k.items("persistentvolumes")
                )
            ),
            90,
            "owned volume reclamation",
        )
    record = (k.get("configmaps", SYSTEM, key) or {}).get("metadata")
    if not record:
        return
    if record["resourceVersion"] == s["_version"]:
        k.delete("configmaps", SYSTEM, key, record["uid"])
        wait_for(lambda: not k.get("configmaps", SYSTEM, key), 20, "record deletion")
