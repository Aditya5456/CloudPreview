"""External execution requires a current, operator-supplied cluster attestation."""

import time

from .kube import SYSTEM


def verify_external(k, policy):
    if policy.external != "approval" or policy.target == "local" or not policy.verified_cluster_uid:
        raise RuntimeError("External builds require a verified cloud target")
    cluster = k.get("namespaces", "", "kube-system")["metadata"]["uid"]
    if cluster != policy.verified_cluster_uid:
        raise RuntimeError("Wrong cluster")
    proof = (k.get("configmaps", SYSTEM, "preview-isolation") or {}).get("data", {})
    if (
        proof.get("cluster") != cluster
        or proof.get("mode") != policy.isolation
        or proof.get("network") != "verified"
        or proof.get("metadata") != "blocked"
        or not proof.get("expires", "").isdigit()
        or int(proof["expires"]) <= time.time()
    ):
        raise RuntimeError("Missing or expired isolation attestation")
    nodes = k.items("nodes")
    if not nodes or sorted(n["metadata"]["uid"] for n in nodes) != sorted(
        proof.get("nodes", "").split(",")
    ):
        raise RuntimeError("Node inventory changed. Revalidate isolation.")
    if policy.isolation == "dedicated":
        if policy.target != "external" or not proof.get("shared") or proof["shared"] == cluster:
            raise RuntimeError("A separate external cluster is required")
        return None
    runtime = k.get("runtimeclasses", "", policy.runtime)
    if (
        policy.target != "shared"
        or not runtime
        or runtime.get("handler") != proof.get("handler")
        or proof.get("runtime") != policy.runtime
    ):
        raise RuntimeError("Sandbox runtime unavailable")
    return policy.runtime
