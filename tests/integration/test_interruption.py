"""Inject a crash after a real copy, then resume using a separate CLI process."""

import os
import subprocess
import sys

import httpx
import pytest
import yaml

from preview import data
from preview.controller import Controller
from preview.kube import Kube, wait_for
from preview.lifecycle import identity
from preview.settings import Policy, load


@pytest.mark.skipif(os.getenv("RUN_PREVIEW_CLUSTER") != "1", reason="dedicated k3d cluster required")
def test_restart_after_copy(monkeypatch, tmp_path):
    key = identity(99005, 46)
    k = Kube()
    assert not k.read_state(key)
    policy = Policy(max_previews=10)
    settings = tmp_path / "policy.yaml"
    settings.write_text(yaml.safe_dump(policy.model_dump()), encoding="utf-8")
    c = Controller(k, policy)
    app = load("examples/task-board/postgres.yaml")

    def deploy(sha):
        c.apply(99005, "demo/board", 46, sha, app, {"web": "preview/task-board:dev"})

    def http(method="GET"):
        return httpx.request(
            method,
            "http://127.0.0.1:8080/api/tasks",
            headers={"Host": key + ".localhost:8080"},
            json={"title": "Prior to copy"} if method == "POST" else None,
            trust_env=False,
            timeout=10,
        )

    def serving():
        try:
            return http().status_code == 200
        except httpx.TransportError:
            return False

    clone = data.clone

    class Interrupted(BaseException):
        pass

    def interrupt(*args):
        clone(*args)
        assert http("POST").status_code == 503
        raise Interrupted()

    try:
        deploy("deadd001")
        wait_for(serving, 45, "first database")
        assert http("POST").status_code == 201
        app.data = "preserve"
        monkeypatch.setattr(data, "clone", interrupt)
        with pytest.raises(Interrupted):
            deploy("deadd002")
        state = k.read_state(key)
        assert state["paused"] and state["status"] == "deploying" and state["copy_finished"]
        abandoned = state["candidate"]
        subprocess.run(
            [sys.executable, "-m", "preview", "--policy", str(settings), "resume"],
            check=True,
            timeout=300,
        )
        wait_for(serving, 45, "resumed database")
        assert k.read_state(key)["active"]["sha"] == "deadd002"
        assert not k.items("persistentvolumeclaims", key, "rev=" + abandoned)
        assert [t["title"] for t in http().json()["tasks"]].count("Prior to copy") == 1
    finally:
        c.remove(99005, 46)
