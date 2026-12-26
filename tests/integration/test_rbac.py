"""Requires the two bootstrap manifests installed on the disposable k3d cluster."""

import os

import pytest

from preview.controller import Controller
from preview.kube import Kube, KubeError, resource
from preview.lifecycle import identity
from preview.settings import Policy, load


@pytest.mark.skipif(os.getenv("RUN_PREVIEW_RBAC") != "1", reason="bootstrap permissions required")
def test_controller_restrictions():
    k = Kube()
    k.api.default_headers["Impersonate-User"] = "system:serviceaccount:preview-system:preview-controller"
    with pytest.raises(KubeError) as err:
        k.request(
            "POST", "/api/v1/namespaces", resource("Namespace", "unrelated-test"), {"dryRun": "All"}
        )
    assert err.value.status in {403, 422}
    with pytest.raises(KubeError) as err:
        k.items("secrets", "default")
    assert err.value.status == 403
    c = Controller(k, Policy(bind_controller=True, max_previews=10))
    key = identity(99003, 42)
    assert not k.read_state(key)
    try:
        s = c.apply(
            99003,
            "demo/rbac",
            42,
            "0000ffff",
            load("examples/hello/preview.yaml"),
            {"web": "preview/hello:dev"},
        )
        assert s["status"] == "ready"
    finally:
        c.remove(99003, 42)
