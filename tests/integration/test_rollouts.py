"""Read/write checks against the gateway and real databases in a dedicated test namespace."""

import os

import httpx
import pytest

from preview.controller import Controller
from preview.kube import Kube, wait_for
from preview.lifecycle import identity
from preview.settings import Policy, load

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PREVIEW_CLUSTER") != "1", reason="dedicated k3d cluster required"
)
REPO = 99002
KEY = identity(REPO, 45)
IMAGES = {"web": "preview/task-board:dev"}


def request(method="GET", body=None):
    return httpx.request(
        method,
        "http://127.0.0.1:8080/api/tasks",
        headers={"Host": KEY + ".localhost:8080"},
        json=body,
        timeout=7,
        trust_env=False,
    )


def online(sha):
    try:
        r = request()
        return r.status_code == 200 and r.headers.get("x-preview-commit") == sha and r.json()["tasks"]
    except httpx.TransportError:
        return False


def test_rollouts():
    k = Kube()
    assert not k.read_state(KEY)
    c = Controller(k, Policy(max_previews=10))
    app = load("examples/task-board/postgres.yaml")

    def update(sha):
        c.apply(REPO, "demo/board", 45, sha, app, IMAGES)
        return wait_for(lambda: online(sha), 40, "new commit")

    try:
        update("00000000")
        index = 0
        for strategy in ("blue-green", "in-place"):
            for policy in ("fresh", "snapshot", "preserve"):
                index += 1
                title = "Only in test " + str(index)
                assert request("POST", {"title": title}).status_code == 201
                app.strategy = strategy
                app.data = policy
                sha = f"{index:08x}"
                rows = update(sha)
                assert (title in {t["title"] for t in rows}) == (policy != "fresh")
                print(strategy, policy, "OK", flush=True)
        app.strategy = "blue-green"
        app.migration = ["python", "-c", "raise SystemExit(1)"]
        with pytest.raises(RuntimeError, match="migrate job failed"):
            update("bad00000")
        assert wait_for(lambda: online(sha), 40, "original board")
        assert k.read_state(KEY)["status"] == "failed"
        assert title in {t["title"] for t in request().json()["tasks"]}
        app.strategy = "in-place"
        with pytest.raises(RuntimeError, match="migrate job failed"):
            update("bad00001")
        assert request().status_code == 503
        assert k.read_state(KEY)["recovery"]["sha"] == sha
        app.migration = ["python", "app.py", "migrate"]
        assert title in {t["title"] for t in update("abc00007")}
    finally:
        c.remove(REPO, 45)
