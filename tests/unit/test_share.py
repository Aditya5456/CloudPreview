from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from preview.share import available, relay


def test_one_pr_only(monkeypatch):
    record = {"owner": "one", "active": {"rev": "aa"}, "access": "password", "status": "ready"}
    k = Mock()
    k.read_state.return_value = record
    app = relay(k, "preview-r1-pr42", "one", "password")
    app.state.host = "test.trycloudflare.com"

    async def capture(self, method, url, **kwargs):
        assert url.host == "127.0.0.1"
        assert url.query == b"filter=active"
        assert kwargs["headers"]["host"] == "preview-r1-pr42.localhost:8080"
        assert kwargs["headers"]["origin"] == "http://preview-r1-pr42.localhost:8080"
        return httpx.Response(401, text="Login required")

    monkeypatch.setattr(httpx.AsyncClient, "request", capture)
    with TestClient(app, base_url="https://test.trycloudflare.com") as c:
        assert c.get("/", headers={"host": "preview-r1-pr43.localhost"}).status_code == 404
        assert (
            c.post(
                "/?filter=active",
                headers={"origin": "https://test.trycloudflare.com", "x-forwarded-host": "localhost"},
            ).status_code
            == 401
        )
        record["owner"] = "new"
        assert c.get("/").status_code == 410
        for mode in ["invite", "github"]:
            record["access"] = mode
            assert not available(record, "new", mode)
