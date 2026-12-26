import copy
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from preview.controller import Controller, service_env, validate_images
from preview.kube import MANAGED, MANAGER
from preview.lifecycle import close, identity
from preview.retention import exclusive
from preview.settings import Policy, admission, load

KEY = identity(123, 42)
REV = {"rev": "original", "sha": "aaaabbbb", "web": 8080, "services": ["web"]}
STATE = {
    "source": "local",
    "key": KEY,
    "uid": "right",
    "owner": "one",
    "access": "public",
    "pr": 42,
    "status": "ready",
    "active": REV,
    "_version": "1",
}


def fake():
    k = Mock()
    k.state = copy.deepcopy(STATE)
    k.read_state.side_effect = lambda key: copy.deepcopy(k.state)
    k.states.side_effect = lambda: [copy.deepcopy(k.state)]
    k.save.side_effect = lambda s: setattr(k, "state", copy.deepcopy(s))
    return k


def test_namespace_identity_precondition():
    k = fake()
    k.get.return_value = {
        "metadata": {"uid": "replaced", "labels": {MANAGED: MANAGER, "preview-owner": "one"}}
    }
    with pytest.raises(RuntimeError, match="Ownership mismatch"):
        close(k, KEY)
    assert k.state["status"] == "deleting" and not k.state["active"]
    k.delete.assert_not_called()


def test_close_during_rollout_and_late_result(monkeypatch):
    k = fake()
    k.state.update(source="github", external=False)
    monkeypatch.setattr("preview.controller.schedule", lambda _: nullcontext(lambda: None))
    monkeypatch.setattr("preview.controller.w.isolate", Mock())
    retire = Mock()
    monkeypatch.setattr("preview.controller.w.retire", retire)
    monkeypatch.setattr(
        "preview.controller.stage", lambda *a: {"rev": a[-2], "sha": "b" * 40, "web": 8080}
    )
    verify = Mock(side_effect=[None, RuntimeError("closed")])
    with pytest.raises(RuntimeError, match="closed"):
        Controller(k).apply(
            123,
            "org/repo",
            42,
            "b" * 40,
            load("examples/hello/preview.yaml"),
            {"web": "ghcr.io/org/repo/preview-web@sha256:" + "a" * 64},
            "github",
            False,
            verify,
        )
    assert k.state["active"] == REV and k.state["status"] == "failed"
    assert retire.call_count == 1 and retire.call_args.args[2] != "original"


def test_stale_queue_does_not_recreate_closed_preview(monkeypatch):
    k = fake()
    k.state = None
    monkeypatch.setattr("preview.controller.schedule", lambda _: nullcontext(lambda: None))
    c = Controller(k)
    c.recover(
        dict(
            STATE,
            status="queued",
            repo_id=123,
            repo="org/repo",
            head="abcdef90",
            desired={
                "app": load("examples/hello/preview.yaml").model_dump(),
                "images": {"web": "demo:latest"},
            },
        )
    )
    k.save.assert_not_called()


def test_secret_scopes_and_external_digest():
    app = load("preview.yaml")
    app.services["api"].secrets["TEST_TOKEN"] = "fixture"
    with pytest.raises(ValueError, match="Unapproved"):
        admission(Policy(), app, [], KEY)
    assert admission(Policy(allowed_secrets=["fixture"]), app, [], KEY)
    state = dict(STATE, head="abcdef90")
    web, api, worker = (service_env(app, r, state, "one") for r in ["web", "api", "worker"])
    assert "TEST_TOKEN" not in web and "DATABASE_URL" not in worker
    assert api["TEST_TOKEN"]["secretKeyRef"]["key"] == "fixture"
    assert "REDIS_URL" in worker
    with pytest.raises(ValueError):
        validate_images(app, dict.fromkeys(app.services, "image:latest"), "github")


def test_never_delete_a_shared_image():
    def image(tags):
        return {"name": "sha256:a", "metadata": {"container": {"tags": tags}}}

    assert exclusive(image(["run-9"]), "sha256:a", 9)
    assert not exclusive(image(["run-9", "stable"]), "sha256:a", 9)
    assert not exclusive(image(["run-8"]), "sha256:a", 9)
    assert not exclusive(image(["run-9"]), "sha256:b", 9)
