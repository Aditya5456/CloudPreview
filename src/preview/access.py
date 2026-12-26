"""Single-gateway sessions. All sign-in state disappears on rotation/restart."""

import asyncio
import json
import os
import secrets
import time
from collections import defaultdict
from urllib.parse import urlencode

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from .github import HEADERS

DENY = "Access denied"
PAGE = """<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Preview access</title><style>body{color:#20262b;background:#f5f6f8;margin:0;min-height:100vh;
display:grid;place-items:center;font:16px system-ui}form{display:grid;gap:16px;background:white;
padding:34px;width:min(75vw,340px);border:1px solid #ddd;border-radius:14px}input,button,a{
padding:12px;border-radius:7px;font:inherit;border:1px solid #ccc}button,a{background:#172e27;
color:white;text-align:center;text-decoration:none}h1{font-size:24px;margin:0}</style>
<form method="post" action="/_platform/login"><h1>Private preview</h1>{content}</form></html>"""


def denied(code=403):
    return PlainTextResponse(DENY, code, headers={"Cache-Control": "no-store"})


def opaque():
    return secrets.token_urlsafe(32)


class Access:
    def __init__(self, domain):
        self.domain = domain
        self.local = domain == "localhost"
        self.origin = "http://{}.localhost:8080" if self.local else "https://{}." + domain
        self.cookie = "preview-session" if self.local else "__Host-preview-session"
        self.passwords = json.loads(os.getenv("PREVIEW_PASSWORD_HASHES", "{}"))
        self.invites = json.loads(os.getenv("PREVIEW_INVITES", "{}"))
        self.client_id = os.getenv("PREVIEW_OAUTH_ID")
        self.client_secret = os.getenv("PREVIEW_OAUTH_SECRET")
        self.members = os.getenv("PREVIEW_MEMBERS_TOKEN")
        self.entries = {}
        self.attempts = defaultdict(list)
        self.limit = asyncio.Semaphore(2)

    def save(self, kind, payload, ttl=300):
        now = time.time()
        if len(self.entries) >= 4096:
            self.entries = {k: v for k, v in self.entries.items() if v[0] > now}
            if len(self.entries) >= 4096:
                self.entries.pop(next(iter(self.entries)))
        ident = opaque()
        self.entries[ident] = (now + ttl, kind, payload)
        return ident

    def read(self, ident, kind, consume=False):
        entry = self.entries.get(ident)
        if not entry or entry[1] != kind or entry[0] <= time.time():
            return None
        if consume:
            self.entries.pop(ident)
        return entry[2]

    def establish(self, record, user):
        session = self.save("session", (record["key"], record["owner"], record["access"], user), 3600)
        r = RedirectResponse(
            "/", 303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        )
        r.set_cookie(
            self.cookie, session, max_age=3600, secure=not self.local, httponly=True, samesite="lax"
        )
        return r

    async def permitted(self, client, s, user):
        mode = s["access"]
        if mode == "password":
            return bool(user and self.passwords.get(s["key"]) == user)
        if not isinstance(user, dict):
            return False
        if mode == "invite":
            return self.invites.get(s["key"], {}).get(str(user["id"]), 0) > time.time()
        if mode == "github" and self.members:
            try:
                url = "https://api.github.com/repos/" + s["repo"] + "/collaborators/" + user["login"]
                headers = {**HEADERS, "Authorization": "Bearer " + self.members}
                # An ID comparison prevents a reused login from inheriting permissions.
                profile = await client.get(
                    "https://api.github.com/users/" + user["login"], headers=headers, timeout=8
                )
                return (
                    profile.status_code == 200
                    and profile.json()["id"] == user["id"]
                    and (await client.get(url, headers=headers, timeout=8)).status_code == 204
                )
            except (httpx.HTTPError, ValueError, KeyError):
                return False
        return False

    async def authorize(self, request, s, path):
        if s["access"] == "public":
            return None
        key = s["key"]
        client = request.app.state.client
        method = request.method
        origin = request.headers.get("origin")
        if method not in {"GET", "HEAD", "OPTIONS"} and origin != self.origin.format(key):
            return denied()
        if path == "_platform/accept" and method == "GET":
            ticket = self.read(request.query_params.get("ticket"), "ticket", True)
            if ticket and ticket[:2] == (key, s["owner"]) and await self.permitted(client, s, ticket[2]):
                return self.establish(s, ticket[2])
            return denied()
        session = self.read(request.cookies.get(self.cookie), "session")
        if session and session[:3] == (key, s["owner"], s["access"]):
            if await self.permitted(client, s, session[3]):
                return None
            return denied()
        if s["access"] == "password":
            digest = self.passwords.get(key)
            if not digest:
                return denied()
            if method == "POST" and path == "_platform/login":
                from urllib.parse import parse_qs

                attempts = self.attempts[key] = [v for v in self.attempts[key] if v > time.time() - 60]
                if len(attempts) >= 5:
                    return denied(429)
                attempts.append(time.time())
                if (
                    request.headers.get("content-type", "").split(";")[0]
                    != "application/x-www-form-urlencoded"
                ):
                    return denied()
                raw = await request.body()
                if len(raw) > 2048:
                    return denied()
                password = parse_qs(raw.decode(errors="replace")).get("password", [""])[0]
                try:
                    async with self.limit:
                        await asyncio.to_thread(PasswordHasher().verify, digest, password)
                except (VerificationError, InvalidHashError):
                    return denied()
                self.attempts[key] = []
                return self.establish(s, digest)
            content = '<label for="pw">Preview password</label><input name="password" id="pw" type="password" required autocomplete="current-password"><button>Open preview</button>'
        else:
            if not (self.client_id and self.client_secret):
                return denied()
            begin = self.save("begin", (key, s["owner"]))
            content = (
                '<a href="'
                + self.origin.format("auth")
                + "/_platform/start?id="
                + begin
                + '">Sign in with GitHub</a>'
            )
        return HTMLResponse(
            PAGE.replace("{content}", content),
            401,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
            },
        )

    async def callback(self, request, path):
        if request.method != "GET" or not (self.client_id and self.client_secret):
            return denied()
        callback = self.origin.format("auth") + "/_platform/callback"
        cookie = "preview-oauth" if self.local else "__Host-preview-oauth"
        if path == "_platform/start":
            pair = self.read(request.query_params.get("id"), "begin", True)
            if not pair:
                return denied()
            state = self.save("oauth", pair)
            params = urlencode({"client_id": self.client_id, "redirect_uri": callback, "state": state})
            response = RedirectResponse("https://github.com/login/oauth/authorize?" + params, 303)
            response.set_cookie(
                cookie, state, max_age=300, httponly=True, secure=not self.local, samesite="lax"
            )
            return response
        state = request.query_params.get("state", "")
        if path != "_platform/callback" or not state or state != request.cookies.get(cookie):
            return denied()
        pair = self.read(state, "oauth", True)
        code = request.query_params.get("code")
        if not pair or not code:
            return denied()
        client = request.app.state.client
        try:
            res = await client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "redirect_uri": callback,
                },
                timeout=8,
            )
            res.raise_for_status()
            profile = await client.get(
                "https://api.github.com/user",
                headers={**HEADERS, "Authorization": "Bearer " + res.json()["access_token"]},
                timeout=8,
            )
            profile.raise_for_status()
            user = {k: profile.json()[k] for k in ("id", "login")}
        except (httpx.HTTPError, KeyError, ValueError):
            return denied()
        ticket = self.save("ticket", (*pair, user), 45)
        response = RedirectResponse(
            self.origin.format(pair[0]) + "/_platform/accept?ticket=" + ticket,
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
        response.delete_cookie(cookie, secure=not self.local, httponly=True)
        return response
