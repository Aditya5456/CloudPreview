import time
from unittest.mock import Mock

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from preview import gateway

KEY = "preview-r1-pr42"
ORIGIN = "http://" + KEY + ".localhost:8080"


def backend(request):
    assert "cookie" not in request.headers
    assert "authorization" not in request.headers
    assert "x-forwarded-user" not in request.headers
    return httpx.Response(200, text="ok", headers={"set-cookie": "auth=bad"})


@pytest.fixture
def ctx(monkeypatch):
    k = Mock()
    monkeypatch.setattr(gateway, "Kube", lambda: k)
    s = {
        "access": "password",
        "status": "ready",
        "repo": "org/project",
        "key": KEY,
        "owner": "created",
        "active": {"web": 8080, "rev": "a", "sha": "12345678"},
    }
    k.read_state.return_value = s
    with TestClient(gateway.app, base_url=ORIGIN, follow_redirects=False) as client:
        gateway.app.state.client._transport = httpx.MockTransport(backend)
        yield client, gateway.app.state.access, s


def test_public_boundary(ctx):
    client, _access, s = ctx
    s["access"] = "public"
    r = client.get(
        "/", headers={"X-Forwarded-User": "me", "Authorization": "Bearer demo", "Cookie": "token=x"}
    )
    assert r.text == "ok" and "set-cookie" not in r.headers
    assert client.get("/", headers={"Host": "evil.com"}).status_code == 404
    assert client.get("/_platform/previews").status_code == 404
    assert client.get("/", headers={"Service-Worker": "script"}).status_code == 403


def test_password(ctx):
    client, access, _s = ctx
    assert client.get("/").status_code == 403
    access.passwords[KEY] = PasswordHasher().hash("local-test")
    assert client.get("/").status_code == 401

    def login(password, origin=ORIGIN):
        return client.post("/_platform/login", data={"password": password}, headers={"Origin": origin})

    assert login("local-test", "https://unrelated.invalid").status_code == 403
    assert login("wrong").status_code == 403
    assert login("local-test").status_code == 303
    assert client.get("/").status_code == 200
    access.passwords[KEY] = "rotated"
    assert client.get("/").status_code == 403
    client.cookies.clear()
    for _ in range(5):
        assert login("wrong").status_code == 403
    assert login("wrong").status_code == 429


@pytest.mark.parametrize("mode", ["invite", "github"])
def test_oauth(ctx, mode):
    client, access, s = ctx
    s["access"] = mode
    access.client_id = "id"
    access.client_secret = "oauth-secret"
    access.members = "metadata-token"
    allowed = True

    def mock(req):
        if req.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "user-token"})
        if req.url.path in {"/user", "/users/tester"}:
            return httpx.Response(200, json={"login": "tester", "id": 123})
        if req.url.path.endswith("/collaborators/tester"):
            return httpx.Response(204 if allowed else 404)
        return backend(req)

    gateway.app.state.client._transport = httpx.MockTransport(mock)
    assert client.get("/").status_code == 401
    access.invites[KEY] = {"123": time.time() + 45}
    auth = "http://auth.localhost:8080/_platform/"
    start = client.get(auth + "start?id=" + next(iter(access.entries)))
    assert start.status_code == 303
    assert client.get(auth + "callback?state=invalid&code=c").status_code == 403
    state = client.cookies["preview-oauth"]
    dest = client.get(auth + "callback?state=" + state + "&code=c")
    assert dest.status_code == 303
    ticket = dest.headers["location"]
    assert client.get(ticket).status_code == 303
    assert client.get(ticket).status_code == 403
    assert client.get("/").text == "ok"
    allowed = False
    access.invites[KEY]["123"] = time.time() - 1
    assert client.get("/").status_code == 403
    s["owner"] = "reopened"
    assert client.get("/").status_code == 401
