from unittest.mock import Mock

import pytest

from preview.isolation import verify_external
from preview.settings import Policy
from preview.workloads import pod


def test_missing_controls():
    k = Mock()
    with pytest.raises(RuntimeError):
        verify_external(k, Policy())
    proof = {
        "cluster": "new",
        "mode": "sandbox",
        "nodes": "one",
        "expires": "9999999999",
        "network": "verified",
        "metadata": "blocked",
        "runtime": "gvisor",
        "handler": "runsc",
    }
    k.items.return_value = [{"metadata": {"uid": "one"}}]
    entries = {
        "namespaces": {"metadata": {"uid": "new"}},
        "configmaps": {"data": proof},
        "runtimeclasses": None,
    }
    k.get.side_effect = lambda kind, *x: entries[kind]
    p = Policy(target="shared", verified_cluster_uid="new")
    with pytest.raises(RuntimeError, match="runtime"):
        verify_external(k, p)
    entries["runtimeclasses"] = {"handler": "runsc"}
    assert verify_external(k, p) == "gvisor"
    proof["nodes"] = "old"
    with pytest.raises(RuntimeError, match="inventory"):
        verify_external(k, p)
    proof.update(nodes="one", mode="dedicated", shared="new")
    p.target = "external"
    p.isolation = "dedicated"
    with pytest.raises(RuntimeError, match="separate"):
        verify_external(k, p)
    proof["shared"] = "other"
    assert verify_external(k, p) is None
    proof["expires"] = "1"
    with pytest.raises(RuntimeError):
        verify_external(k, p)


def test_restricted_template():
    _, _, spec = pod({"runtime": "gvisor"}, "web", "a", "image", {})
    assert spec["runtimeClassName"] == "gvisor"
    assert not spec["automountServiceAccountToken"]
    security = spec["containers"][0]["securityContext"]
    assert security["readOnlyRootFilesystem"] and not security["allowPrivilegeEscalation"]
    assert security["capabilities"]["drop"] == ["ALL"]
