"""Optional foreground Quick Tunnel with one fixed loopback destination."""

import asyncio
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from threading import Thread

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response


def available(record, owner, access):
    return (
        record
        and record["owner"] == owner
        and record.get("active")
        and record["status"] != "deleting"
        and record["access"] == access
        and access in {"public", "password"}
    )


def relay(k, key, owner, access):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.host = None
    local = key + ".localhost:8080"

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def route(request: Request, path: str):
        host = app.state.host
        if not host or request.headers.get("host") != host:
            return PlainTextResponse("Unknown host", 404)
        if not available(await asyncio.to_thread(k.read_state, key), owner, access):
            return PlainTextResponse("Sharing stopped", 410)
        origin = request.headers.get("origin")
        if origin and origin != "https://" + host:
            return PlainTextResponse("Invalid origin", 403)
        headers = {
            h: v
            for h, v in request.headers.items()
            if h.lower() in {"accept", "content-type", "cookie", "user-agent"}
        }
        headers["host"] = local
        if origin:
            headers["origin"] = "http://" + local
        target = httpx.URL("http://127.0.0.1:8080").copy_with(
            raw_path=request.scope["raw_path"]
            + (b"?" + request.scope["query_string"] if request.scope["query_string"] else b"")
        )
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.request(
                request.method, target, headers=headers, content=request.stream()
            )
        out = {
            h: v
            for h, v in response.headers.items()
            if h not in {"content-encoding", "content-length", "connection", "transfer-encoding"}
        }
        if "set-cookie" in out:
            out["set-cookie"] += "; Secure"
        return Response(response.content, response.status_code, headers=out)

    return app


def share(k, key):
    record = k.read_state(key)
    binary = shutil.which("cloudflared")
    if not record or not available(record, record["owner"], record["access"]):
        raise ValueError(
            "Sharing requires an active local public or password preview. OAuth stays local."
        )
    if not binary or any(
        (Path.home() / ".cloudflared" / n).exists() for n in ("config.yml", "config.yaml")
    ):
        print("Quick Tunnel unavailable. Your local URL is unchanged.")
        return
    owner, access = record["owner"], record["access"]
    app = relay(k, key, owner, access)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, proxy_headers=False, log_level="warning")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cmd = [binary, "tunnel", "--no-autoupdate", "--url", url]
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "HOME", "PATH", "LOCALAPPDATA"}
        }
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", env=env
        )

        def read_log():
            for line in proc.stdout:
                found = re.search(r"https://([a-z0-9-]+\.trycloudflare\.com)\b", line)
                if found and not app.state.host:
                    app.state.host = found[1]
                    print("Temporary URL for", key, found[0], "(Ctrl+C to stop)", flush=True)

        Thread(target=read_log, daemon=True).start()
        try:
            start = time.monotonic()
            while proc.poll() is None and thread.is_alive():
                if not available(k.read_state(key), owner, access):
                    break
                if time.monotonic() - start > 45 and not app.state.host:
                    break
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            app.state.host = None
            server.should_exit = True
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            thread.join(3)
            print("Sharing stopped. Local routing is unchanged.")
