from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from preview.local_github import LocalGitHub
from preview.share import PublicPreviews, available, relay
from preview.watcher import Watcher, watch

SHA = "a" * 40
URL = "https://demo-test.trycloudflare.com"
KEY = "preview-r7-pr11"
RECORD = {
    "key": KEY,
    "owner": "one",
    "active": {"sha": SHA},
    "status": "ready",
    "source": "github",
    "external": False,
    "data": "fresh",
    "access": "public",
}


def test_disabled_for_other_modes():
    assert available(RECORD, "one", "public", True)
    for change in (
        {"access": "password"},
        {"source": "local"},
        {"external": True},
        {"owner": "other"},
        {"data": "preserve"},
        {"status": "deleting"},
        {"active": None},
    ):
        record = RECORD | change
        assert not available(record, "one", record["access"], True)
    for once, local in [(True, True), (False, False)]:
        with pytest.raises(ValueError, match="continuous"):
            watch(None, "org/repo", 30, once=once, local_github=local, cloudflare=True)


def test_public_relay_refuses_control_routes_and_cross_site_requests():
    k = Mock()
    k.read_state.return_value = RECORD
    app = relay(k, KEY, "one", "public", automatic=True)
    app.state.host = URL.split("//")[1]
    with TestClient(app, base_url=URL) as client:
        for path in ("previews", "ready", "login", "callback"):
            assert client.get("/_platform/" + path).status_code == 404
        assert client.get("/", headers={"service-worker": "script"}).status_code == 403
        assert client.post("/", headers={"origin": "https://example.org"}).status_code == 403
        k.read_state.return_value = RECORD | {"external": True}
        assert client.get("/").status_code == 410


def test_only_publish_current_revision_and_stop_on_tunnel_failure(monkeypatch):
    tunnel = Mock(owner="one", url=URL, assigned=30, started=20)
    tunnel.stopped.is_set.return_value = False
    factory = Mock(return_value=tunnel)
    monkeypatch.setattr("preview.share.QuickTunnel", factory)
    clock = Mock(return_value=31)
    monkeypatch.setattr("preview.share.time.monotonic", clock)
    http = Mock(
        side_effect=[
            nullcontext(httpx.Response(200, headers={"x-preview-commit": "b" * 40})),
            nullcontext(httpx.Response(302, headers={"x-preview-commit": SHA})),
            nullcontext(httpx.Response(200, headers={"x-preview-commit": SHA})),
            httpx.ConnectError("edge unavailable"),
        ]
    )
    monkeypatch.setattr("preview.share.httpx.stream", http)
    links = PublicPreviews(20)
    assert links.sync(None, RECORD) is None
    http.assert_not_called()
    clock.return_value = 60
    assert links.sync(None, RECORD) is None
    assert links.sync(None, RECORD) is None
    assert links.sync(None, RECORD) == URL
    assert http.call_args.kwargs["follow_redirects"] is False
    assert http.call_args.kwargs["trust_env"] is False
    clock.return_value = 200
    assert links.sync(None, RECORD) is None
    assert not links.tunnels
    factory.assert_called_once()
    tunnel.stop.assert_called_once()


def test_comment_is_scoped_idempotent_and_ignores_impersonation():
    client = Mock(owner_id=7)
    marker = "<!-- branchline:preview:11 -->\n"
    rows = [
        {"id": 90, "user": {"id": 8}, "body": marker + "fake"},
        {"id": 91, "user": {"id": 7}, "body": "Normal comment"},
    ]
    client.pages.return_value = rows
    LocalGitHub.preview_comment(client, 11, "removed")
    client.request.assert_not_called()
    LocalGitHub.preview_comment(client, 11, "ready", create=True)
    client.request.assert_called_once_with(
        "/issues/11/comments", "POST", json={"body": marker + "ready"}
    )
    rows.append({"id": 92, "user": {"id": 7}, "body": marker + "ready"})
    client.request.reset_mock()
    LocalGitHub.preview_comment(client, 11, "ready", create=True)
    client.request.assert_not_called()
    LocalGitHub.preview_comment(client, 11, "removed")
    client.request.assert_called_once_with(
        "/issues/comments/92", "PATCH", json={"body": marker + "removed"}
    )


def test_watcher_updates_existing_comment_and_withdraws_on_close():
    gh = Mock(spec=LocalGitHub, repo="org/repo")
    gh.get.return_value = {"id": 7, "default_branch": "main"}
    c = Mock()
    c.k.read_state.return_value = RECORD
    links = Mock()
    links.sync.side_effect = [None, URL, URL, None, URL + "2"]
    w = Watcher(c, gh, links)
    w.save = Mock()
    b = {"pr": 11, "sha": SHA, "run": 7, "done": True}
    confirm = Mock()
    w.publish(KEY, b, RECORD, confirm)
    gh.preview_comment.assert_not_called()
    assert b["reported"]["state"] == "pending"
    w.publish(KEY, b, RECORD, confirm)
    w.publish(KEY, b, RECORD, confirm)
    assert gh.preview_comment.call_count == 1
    assert URL in gh.preview_comment.call_args.args[1]
    assert b["reported"]["target_url"] == URL + "/"
    w.publish(KEY, b, RECORD, confirm)
    assert "target_url" not in b["reported"] and "published" not in b
    w.publish(KEY, b, RECORD, confirm)
    assert confirm.call_count == 2
    assert b["reported"]["target_url"] == URL + "2/"
    c.k.read_state.return_value = RECORD | {"source": "github"}
    c.k.get.return_value = {"metadata": {"uid": "abc"}}
    c.remove.side_effect = lambda *_: setattr(c.k.read_state, "return_value", None)
    gh.get.return_value = {"state": "closed", "number": 11, "base": {"repo": {"id": 7}}}
    w.read = Mock(return_value=b)
    w.reconcile(11)
    assert "published" not in b and "shared" not in b
    assert "Preview removed" in gh.preview_comment.call_args.args[1]
    assert "target_url" not in b["reported"]
    links.stop.assert_any_call(KEY)
    c.remove.assert_called_once_with(7, 11)
    gh.discard.assert_called_once_with(b)


def test_launcher_stop_closes_tunnels_before_withdrawing_comment(monkeypatch, tmp_path):
    from preview import watcher

    signal = tmp_path / "test.stop"
    gh = Mock()
    controller = Mock()
    sharing = Mock(tunnels={KEY: object()})
    current = Mock()
    current.read.return_value = {"pr": 11, "shared": True}
    current.tick.side_effect = signal.touch
    monkeypatch.setattr(watcher, "LocalGitHub", Mock(return_value=gh))
    monkeypatch.setattr(watcher, "Watcher", Mock(return_value=current))
    monkeypatch.setattr(watcher, "PublicPreviews", Mock(return_value=sharing))
    monkeypatch.setattr(watcher, "executable", Mock())
    watch(controller, "org/repo", 20, local_github=True, cloudflare=True, stop_file=signal)
    current.tick.assert_called_once()
    sharing.close.assert_called_once()
    current.withdraw.assert_called_once_with(KEY, current.read.return_value, "Watcher stopped")
    current.status.assert_called_once()
