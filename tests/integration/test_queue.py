import os

import pytest

from preview.controller import Controller
from preview.kube import Kube
from preview.lifecycle import identity
from preview.settings import Policy, load

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PREVIEW_CLUSTER") != "1", reason="dedicated k3d cluster required"
)


def test_latest_commit_and_restart():
    k = Kube()
    ids = [identity(99004, n) for n in (41, 42, 43)]
    assert not any(k.read_state(key) for key in ids)
    count = sum(1 for s in k.states() if s.get("uid"))
    policy = Policy(max_previews=count + 1)
    c = Controller(k, policy)

    def start(n, sha):
        return c.apply(
            99004,
            "demo/hello",
            n,
            sha,
            load("examples/hello/preview.yaml"),
            {"web": "preview/hello:dev"},
        )

    try:
        first = start(41, "11111111")
        assert start(41, "11111111")["active"]["rev"] == first["active"]["rev"]
        assert start(42, "22222222")["status"] == "queued"
        assert start(42, "33333333")["status"] == "queued"
        assert start(43, "44444444")["status"] == "queued"
        c.remove(99004, 43)
        assert not k.get("namespaces", "", ids[1])
        # Simulate loss of the controller immediately after routing was revoked.
        state = k.read_state(ids[0])
        state.update(status="deleting", active=None)
        k.save(state)
        Controller(Kube(), policy).resume()
        assert not k.read_state(ids[0]) and not k.read_state(ids[2])
        assert k.read_state(ids[1])["active"]["sha"] == "33333333"
    finally:
        for n in (41, 42, 43):
            c.remove(99004, n)
