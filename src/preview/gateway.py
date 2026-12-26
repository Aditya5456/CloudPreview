"""A read-only routing process. It does not hold cluster mutation credentials."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from .access import Access
from .kube import Kube

DOMAIN = os.getenv("PREVIEW_DOMAIN", "localhost")
STATIC = Path(__file__).parent / "static"
LABEL = re.compile(r"preview-r[1-9][0-9]{0,18}-pr[1-9][0-9]{0,9}")
BLOCKED = {
    "connection",
    "proxy-authorization",
    "proxy-authenticate",
    "host",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "keep-alive",
    "content-length",
    "accept-encoding",
}


@asynccontextmanager
async def lifespan(app):
    app.state.kube = Kube()
    app.state.access = Access(DOMAIN)
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        app.state.client = client
        yield


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)


@app.get("/_platform/ready")
def live():
    return {"ready": True}


def public_state(s):
    return {
        key: s.get(key)
        for key in (
            "key",
            "repo",
            "pr",
            "status",
            "active",
            "head",
            "updated",
            "access",
            "strategy",
            "shape",
            "error",
            "data",
            "paused",
            "postgres",
        )
    }


@app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "OPTIONS", "DELETE"])
async def route(request: Request, path: str):
    host = request.url.hostname or ""
    k = request.app.state.kube
    if not re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]{1,5})?", request.headers.get("host", "")):
        return PlainTextResponse("Invalid host", 400)
    if request.headers.get("service-worker") or request.headers.get("sec-fetch-dest") == "serviceworker":
        return PlainTextResponse("Service workers disabled", 403)
    if host == "auth." + DOMAIN:
        return await request.app.state.access.callback(request, path)
    if DOMAIN == "localhost" and host in {"localhost", "127.0.0.1"}:
        if path == "_platform/previews":
            return JSONResponse(
                [public_state(i) for i in await asyncio.to_thread(k.states)],
                headers={"Cache-Control": "no-store"},
            )
        if not path and (STATIC / "index.html").exists():
            return FileResponse(STATIC / "index.html")
        return PlainTextResponse("Preview control plane", status_code=404)
    key = host.removesuffix("." + DOMAIN)
    if not host.endswith("." + DOMAIN) or not LABEL.fullmatch(key):
        return PlainTextResponse("Unknown preview host", 404)
    s = await asyncio.to_thread(k.read_state, key)
    if not s or s["status"] == "deleting":
        return PlainTextResponse("Preview removed", 404)
    check = await request.app.state.access.authorize(request, s, path)
    if check is not None:
        return check
    if path == "favicon.ico":
        return Response(status_code=204)
    if path.startswith("_platform/"):
        return PlainTextResponse("Unknown endpoint", 404)
    if s.get("paused") and s["status"] != "failed":
        return PlainTextResponse(
            "Writes paused for data migration. Please retry shortly.", 503, headers={"Retry-After": "5"}
        )
    if not s.get("active"):
        return PlainTextResponse("Preview " + s["status"], 503)
    return await forward(request, s)


async def forward(request, s):
    rev = s["active"]
    service = (
        "api"
        if rev.get("api") and (request.url.path == "/api" or request.url.path.startswith("/api/"))
        else "web"
    )
    port = rev[service]
    base = f"http://{service}-{rev['rev']}.{s['key']}.svc.cluster.local:{port}"
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in BLOCKED | {"authorization", "cookie", "x-real-ip", "remote-user"}
        and not k.lower().startswith(
            ("x-forwarded", "x-preview", "forwarded", "x-auth-", "proxy-", "x-user", "x-remote", "cf-")
        )
    }
    headers["accept-encoding"] = "identity"
    url = httpx.URL(base).copy_with(
        raw_path=request.scope["raw_path"]
        + (b"?" + request.scope["query_string"] if request.scope["query_string"] else b"")
    )
    try:
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 8 * 1024 * 1024:
                return PlainTextResponse("Upload too large", 413)
        req = httpx.Request(request.method, url, headers=headers, content=bytes(body))
        res = await request.app.state.client.send(req, stream=True)
        content = bytearray()
        try:
            async for chunk in res.aiter_bytes():
                content.extend(chunk)
                if len(content) > 16 * 1024 * 1024:
                    return PlainTextResponse("Response too large", 502)
        finally:
            await res.aclose()
    except httpx.HTTPError:
        return PlainTextResponse("Preview is temporarily unavailable", 502)
    out = {
        k: v
        for k, v in res.headers.items()
        if k.lower()
        not in BLOCKED
        | {
            "content-encoding",
            "set-cookie",
            "server",
            "date",
            "clear-site-data",
            "service-worker-allowed",
            "access-control-allow-origin",
            "access-control-allow-credentials",
            "strict-transport-security",
            "alt-svc",
        }
    }
    out["x-frame-options"] = "DENY"
    out["cache-control"] = "no-store"
    out["x-preview-commit"] = rev["sha"]
    return Response(bytes(content), res.status_code, headers=out)
