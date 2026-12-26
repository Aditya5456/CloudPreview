"""Opt in with RUN_PREVIEW_CLUSTER=1. Uses a reserved test repository on a disposable local cluster."""

import os

import httpx
import pytest

from preview.controller import Controller
from preview.kube import Kube, wait_for
from preview.lifecycle import close, identity
from preview.settings import Policy, load

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PREVIEW_CLUSTER") != "1", reason="dedicated k3d cluster required"
)


def get(key, path="/"):
    return httpx.get(
        "http://127.0.0.1:8080" + path, headers={"Host": key + ".localhost:8080"}, trust_env=False
    )


def serving(key, sha):
    try:
        return sha in get(key).text
    except httpx.TransportError:
        return False


def test_isolated_lifecycle():
    k = Kube()
    c = Controller(k, Policy(max_previews=16))
    a, b = identity(99001, 42), identity(99001, 43)
    assert not k.read_state(a) and not k.read_state(b)
    try:
        for n, sha in [(42, "abcd1234"), (43, "0099eedd")]:
            state = c.apply(
                99001,
                "demo/hello",
                n,
                sha,
                load("examples/hello/preview.yaml"),
                {"web": "preview/hello:dev"},
            )
            wait_for(lambda key=state["key"], sha=sha: serving(key, sha), 45, "gateway")
        close(k, a)
        close(k, a)
        assert get(a).status_code == 404 and not k.get("namespaces", "", a)
        assert "0099eedd" in get(b).text
    finally:
        for key in [a, b]:
            close(k, key)
