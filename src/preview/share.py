"""One supervised Quick Tunnel per preview, each with a fixed loopback destination."""

import asyncio
import logging
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from threading import Event, Thread

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

log = logging.getLogger(__name__)
HOST = re.compile(r"https://([a-z0-9][a-z0-9-]{0,61}[a-z0-9]\.trycloudflare\.com)\b")


def available(record, owner, access, automatic=False):
    return (
        record
        and record["owner"] == owner
        and record.get("active")
        and record["status"] != "deleting"
        and record["access"] == access
        and access in {"public", "password"}
        and (
            not automatic
            or (
                access == "public"
                and record.get("source") == "github"
                and record.get("external") is False
                and record.get("data") == "fresh"
            )
        )
    )


def relay(k, key, owner, access, automatic=False):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.host = None
    local = key + ".localhost:8080"

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def route(request: Request, path: str):
        host = app.state.host
        if not host or request.headers.get("host") != host:
            return PlainTextResponse("Unknown host", 404)
        if path.startswith("_platform/") and not (path == "_platform/login" and access == "password"):
            return PlainTextResponse("Unknown endpoint", 404)
        if (
            request.headers.get("service-worker")
            or request.headers.get("sec-fetch-dest") == "serviceworker"
        ):
            return PlainTextResponse("Service workers disabled", 403)
        if not available(await asyncio.to_thread(k.read_state, key), owner, access, automatic):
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
        out["cache-control"] = "no-store"
        out["referrer-policy"] = "no-referrer"
        out["x-robots-tag"] = "noindex, nofollow"
        if "set-cookie" in out:
            out["set-cookie"] += "; Secure"
        return Response(response.content, response.status_code, headers=out)

    return app


def executable():
    binary = shutil.which("cloudflared")
    if not binary or any(
        (Path.home() / ".cloudflared" / n).exists() for n in ("config.yml", "config.yaml")
    ):
        raise ValueError("Quick Tunnel needs cloudflared and no conflicting .cloudflared config")
    return binary


class QuickTunnel:
    def __init__(self, k, key, record, *, automatic=False):
        self.k, self.key = k, key
        self.owner, self.access = record["owner"], record["access"]
        self.automatic = automatic
        if not available(record, self.owner, self.access, automatic):
            raise ValueError("Preview is not eligible for sharing")
        self.app = relay(k, key, self.owner, self.access, automatic)
        self.stopped = Event()
        self.started = time.monotonic()
        self.assigned = None
        self.deadline = self.started + 600
        self.proc = None
        self.thread = Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.app.state.host = None
        self.thread.join(timeout=9)

    @property
    def url(self):
        host = self.app.state.host
        return "https://" + host if host and not self.stopped.is_set() else None

    def _read_log(self):
        for line in self.proc.stdout:
            found = HOST.search(line)
            if found and "-" in found[1] and not self.assigned and not self.stopped.is_set():
                self.assigned = time.monotonic()
                self.app.state.host = found[1]

    def _run(self):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                server = uvicorn.Server(
                    uvicorn.Config(
                        self.app,
                        access_log=False,
                        proxy_headers=False,
                        log_level="warning",
                        limit_concurrency=32,
                        timeout_graceful_shutdown=1,
                    )
                )
                worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
                worker.start()
                try:
                    self._serve(sock, worker)
                finally:
                    self.stopped.set()
                    self.app.state.host = None
                    server.should_exit = True
                    if self.proc and self.proc.poll() is None:
                        self.proc.terminate()
                        try:
                            self.proc.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            self.proc.kill()
                            self.proc.wait(timeout=2)
                    worker.join(timeout=2)
        except Exception as exc:  # noqa: BLE001 - isolate relay failures and never log credentials
            log.warning("Quick Tunnel stopped for %s (%s)", self.key, type(exc).__name__)
        finally:
            self.stopped.set()

    def _serve(self, sock, worker):
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cmd = [executable(), "tunnel", "--no-autoupdate", "--metrics", "127.0.0.1:0", "--url", origin]
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "HOME", "PATH", "LOCALAPPDATA"}
        }
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        Thread(target=self._read_log, daemon=True).start()
        while not self.stopped.wait(2):
            if self.proc.poll() is not None or not worker.is_alive():
                return
            now = time.monotonic()
            if (not self.assigned and now - self.started > 60) or (
                self.automatic and now > self.deadline
            ):
                return
            if not available(self.k.read_state(self.key), self.owner, self.access, self.automatic):
                return


class PublicPreviews:
    """Owned by one local watcher. Never publish an unverified or stale hostname."""

    def __init__(self, interval):
        self.lifetime = max(600, interval * 3)
        self.tunnels = {}
        self.last_ok = {}

    def stop(self, key):
        tunnel = self.tunnels.pop(key, None)
        self.last_ok.pop(key, None)
        if tunnel:
            tunnel.stop()

    def close(self):
        for key in list(self.tunnels):
            self.stop(key)

    def sync(self, k, record):
        key = record["key"]
        tunnel = self.tunnels.get(key)
        if tunnel and (tunnel.owner != record["owner"] or tunnel.stopped.is_set()):
            self.stop(key)
            tunnel = None
        if not tunnel:
            tunnel = QuickTunnel(k, key, record, automatic=True)
            self.tunnels[key] = tunnel
            tunnel.start()
        now = time.monotonic()
        tunnel.deadline = now + self.lifetime
        url = tunnel.url
        if not url or now - tunnel.assigned < 8:
            return None
        # Let DNS propagate before the first lookup. Never send a GitHub token to a preview.
        try:
            with httpx.stream("GET", url + "/", timeout=8, trust_env=False, follow_redirects=False) as r:
                if (
                    r.status_code == 200
                    and r.headers.get("x-preview-commit") == record["active"]["sha"]
                    and tunnel.url == url
                ):
                    self.last_ok[key] = now
                    return url
                log.warning("Public verification failed for %s (HTTP %d)", key, r.status_code)
        except httpx.HTTPError as exc:
            log.warning("Public verification failed for %s (%s)", key, type(exc).__name__)
        if now - self.last_ok.get(key, tunnel.started) > 120:
            self.stop(key)
        return None


def share(k, key):
    record = k.read_state(key)
    if not record or not available(record, record["owner"], record["access"]):
        raise ValueError("Sharing requires an active public or password preview. OAuth stays local.")
    try:
        executable()
    except ValueError:
        print("Quick Tunnel unavailable. Your local URL is unchanged.")
        return
    tunnel = QuickTunnel(k, key, record)
    tunnel.start()
    try:
        printed = False
        while not tunnel.stopped.wait(1):
            if tunnel.url and not printed:
                print("Temporary URL for", key, tunnel.url, "(Ctrl+C to stop)", flush=True)
                printed = True
    except KeyboardInterrupt:
        pass
    finally:
        tunnel.stop()
        print("Sharing stopped. Local routing is unchanged.")
