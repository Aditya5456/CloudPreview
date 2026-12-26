"""Outbound GitHub App client and trusted build receipts."""

import base64
import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

import httpx
import jwt
import yaml

from .settings import App

REPO = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+"
WORKFLOW = "preview-build.yml"
HEADERS = {"X-GitHub-Api-Version": "2026-03-10", "Accept": "application/vnd.github+json"}


class GitHub:
    def __init__(self, repo):
        if not re.fullmatch(REPO, repo) or repo.split("/")[1] in {".", ".."}:
            raise ValueError("Expected owner/repository")
        self.repo = repo
        self.client = httpx.Client(
            base_url="https://api.github.com", headers=HEADERS, timeout=20, trust_env=False
        )
        self.refresh = 0

    def authenticate(self):
        now = int(time.time())
        key = Path(os.environ["PREVIEW_APP_KEY_FILE"]).read_bytes()
        signed = jwt.encode(
            {"iat": now - 30, "exp": now + 480, "iss": os.environ["PREVIEW_APP_ID"]},
            key,
            algorithm="RS256",
        )
        install = int(os.environ["PREVIEW_INSTALLATION_ID"])
        r = self.client.post(
            f"/app/installations/{install}/access_tokens",
            headers={"Authorization": "Bearer " + signed},
            json={"repositories": [self.repo.split("/")[1]]},
        )
        r.raise_for_status()
        self.token = r.json()["token"]
        self.refresh = now + 3000

    def request(self, path, method="GET", **kwargs):
        if time.time() >= self.refresh:
            self.authenticate()
        r = self.client.request(
            method,
            f"/repos/{self.repo}" + path,
            headers={"Authorization": "Bearer " + self.token},
            **kwargs,
        )
        if r.status_code == 401:
            self.refresh = 0
        if r.status_code >= 400:
            r.raise_for_status()
        return r

    def get(self, path, **params):
        r = self.request(path, params=params)
        r.raise_for_status()
        return r.json()

    def pages(self, path, **params):
        for page in range(1, 101):
            rows = self.get(path, page=page, per_page=100, **params)
            yield from rows
            if len(rows) < 100:
                return
        raise RuntimeError("Pagination limit reached")

    def write(self, login):
        if not re.fullmatch(r"[a-zA-Z0-9-]+", login):
            return False
        return self.get(f"/collaborators/{login}/permission")["permission"] in {
            "admin",
            "write",
            "maintain",
        }

    contract = "preview.yaml"

    def config(self, branch):
        obj = self.get("/contents/" + self.contract, ref=branch)
        if obj["type"] != "file" or obj["size"] > 65536:
            raise ValueError("Invalid trusted contract")
        return App.model_validate(yaml.safe_load(base64.b64decode(obj["content"])))

    def dispatch(self, branch, pr, sha, app, approver):
        contexts = {role: svc.context for role, svc in app.services.items()}
        inputs = {
            "number": str(pr),
            "commit": sha,
            "contexts": json.dumps(contexts),
            "approver": approver or "internal",
        }
        r = self.request(
            "/actions/workflows/" + WORKFLOW + "/dispatches",
            "POST",
            json={"ref": branch, "inputs": inputs},
        )
        if r.status_code != 200:
            raise RuntimeError("GitHub did not confirm the workflow run ID")
        return int(r.json()["workflow_run_id"])

    def receipt(self, run, sha, app):
        listing = self.get(f"/actions/runs/{run}/artifacts", per_page=100)
        matches = [a for a in listing["artifacts"] if a["name"] == f"release-{run}" and not a["expired"]]
        if len(matches) != 1 or matches[0]["size_in_bytes"] > 32768:
            raise ValueError("Invalid build receipt")
        response = self.request(f"/actions/artifacts/{int(matches[0]['id'])}/zip")
        # Use a clean client for the signed blob redirect. Never forward the App token.
        if response.status_code != 302 or not response.headers["location"].startswith("https://"):
            raise ValueError("Expected a signed artifact download")
        with httpx.stream("GET", response.headers["location"], timeout=20, trust_env=False) as stream:
            stream.raise_for_status()
            buf = io.BytesIO()
            for chunk in stream.iter_bytes():
                if buf.write(chunk) > 32768 or buf.tell() > 32768:
                    raise ValueError("Oversized archive")
        return validate_receipt(buf, self.repo, run, sha, app)


def validate_receipt(buf, repo, run, sha, app):
    with zipfile.ZipFile(buf) as z:
        if z.namelist() != ["release.json"] or z.infolist()[0].file_size > 16384:
            raise ValueError("Unexpected receipt contents")
        doc = json.loads(z.read("release.json"))
    if doc["run"] != run or doc["sha"] != sha or set(doc["images"]) != set(app.services):
        raise ValueError("Build does not match request")
    for role, ref in doc["images"].items():
        prefix = "ghcr.io/" + repo.lower() + "/preview-" + role + "@sha256:"
        if not ref.startswith(prefix) or not re.fullmatch("[a-f0-9]{64}", ref[len(prefix) :]):
            raise ValueError("Untrusted image path or digest")
    return doc["images"]


def authorize(gh, repo_id, pr, policy):
    """Return (outside trust boundary, approved reviewer or None, eligible)."""
    if pr["base"]["repo"]["id"] != repo_id or pr["state"] != "open" or not pr["head"]["repo"]:
        return True, None, False
    sha = pr["head"]["sha"]
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid PR commit")
    author = pr["user"]
    if pr["head"]["repo"]["id"] == repo_id and author["type"] == "User" and gh.write(author["login"]):
        last = gh.get("/commits/" + sha)
        people = [last.get("author"), last.get("committer")]
        if all(p and p["type"] == "User" and gh.write(p["login"]) for p in people):
            return False, None, True
    if policy.external == "disabled":
        return True, None, False
    reviews = {}
    for review in gh.pages(f"/pulls/{int(pr['number'])}/reviews"):
        if review["state"] in {"APPROVED", "DISMISSED", "CHANGES_REQUESTED"} and review.get("user"):
            reviews[review["user"]["id"]] = review
    for review in reviews.values():
        user = review["user"]
        if (
            review["state"] == "APPROVED"
            and review["commit_id"] == sha
            and user["type"] == "User"
            and user["id"] != author["id"]
            and gh.write(user["login"])
        ):
            return True, user["login"], True
    return True, None, False
