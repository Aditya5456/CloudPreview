"""Owner-operated public GitHub builds delivered to a single local k3d node."""

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import PurePosixPath

import httpx

from .github import HEADERS, GitHub

NODE = "k3d-pr-preview-server-0"
CTR = ["docker", "exec", "-i", NODE, "ctr", "-n", "k8s.io", "images"]
MAX_TAR = 512 * 1024 * 1024


def contract_path(name):
    if (
        not re.fullmatch(r"[a-zA-Z0-9_./-]+\.ya?ml", name)
        or name.startswith("/")
        or ".." in PurePosixPath(name).parts
    ):
        raise ValueError("Use a repository-relative YAML path")
    return name


def validate_oci(file, reference):
    """Require one untagged manifest, matching the publisher's verified digest."""
    digest = reference.split("@", 1)[1]
    with tarfile.open(fileobj=file, mode="r:") as tar:
        seen = set()
        for member in tar:
            name = member.name
            if name in seen or len(seen) > 4096:
                raise ValueError("Invalid OCI entry set")
            seen.add(name)
            if member.isdir() and name in {"blobs", "blobs/sha256"}:
                continue
            if not member.isfile() or (
                name not in {"index.json", "oci-layout", "manifest.json"}
                and not re.fullmatch("blobs/sha256/[a-f0-9]{64}", name)
            ):
                raise ValueError("Unexpected OCI archive entry")
        if tar.getmember("index.json").size > 65536:
            raise ValueError("Oversized OCI index")
        entries = json.load(tar.extractfile("index.json"))["manifests"]
        if len(entries) != 1 or entries[0]["digest"] != digest:
            raise ValueError("Registry digest mismatch")
        if any(
            key in entries[0].get("annotations", {})
            for key in ("org.opencontainers.image.ref.name", "io.containerd.image.name")
        ):
            raise ValueError("Image must not supply its own tag")
        blob = tar.extractfile("blobs/" + digest.replace(":", "/"))
        if hashlib.file_digest(blob, "sha256").hexdigest() != digest[7:]:
            raise ValueError("Manifest content mismatch")
    file.seek(0)


def cached():
    return set(subprocess.check_output([*CTR, "list", "-q"], text=True, timeout=20).splitlines())


class LocalGitHub(GitHub):
    def __init__(self, repo, controller, app_file):
        super().__init__(repo)
        self.contract = contract_path(app_file)
        self.k = controller.k
        policy = controller.policy
        if (
            policy.target != "local"
            or policy.external != "disabled"
            or policy.image_pull_secret
            or policy.allowed_secrets
            or self.k.api.configuration.host != "https://127.0.0.1:16552"
        ):
            raise ValueError("Use the github-local policy on the loopback k3d-pr-preview cluster")
        if [node["metadata"]["name"] for node in self.k.items("nodes")] != [NODE]:
            raise ValueError("Expected the single-node k3d-pr-preview cluster")
        self.check_owner()

    def authenticate(self):
        # Read once from the current user's credential manager. Never pass this to a pod or job.
        self.token = subprocess.check_output(
            ["gh", "auth", "token", "--hostname", "github.com"], text=True, timeout=20
        ).strip()
        self.refresh = time.time() + 900

    def check_owner(self):
        meta = self.get("")
        who = (
            self.client.get("/user", headers={**HEADERS, "Authorization": "Bearer " + self.token})
            .raise_for_status()
            .json()
        )
        if (
            meta["private"]
            or meta["owner"]["id"] != who["id"]
            or meta["full_name"].lower() != self.repo.lower()
            or meta["owner"]["type"] != "User"
        ):
            raise ValueError(
                "Local GitHub mode requires a public repository owned by the signed-in user"
            )

        self.owner_id = who["id"]

    def preview_comment(self, number, message, *, create=False):
        """Maintain one marker owned by the authenticated user on this PR, including after restart."""
        marker = f"<!-- branchline:preview:{int(number)} -->"
        path = f"/issues/{int(number)}/comments"
        body = marker + "\n" + message
        for comment in self.pages(path):
            if (comment.get("user") or {}).get("id") != self.owner_id:
                continue
            old = comment.get("body") or ""
            if not old.startswith(marker + "\n"):
                continue
            if old != body:
                self.request(f"/issues/comments/{int(comment['id'])}", "PATCH", json={"body": body})
            return
        if create:
            self.request(path, "POST", json={"body": body})

    def dispatch(self, *args):
        self.check_owner()
        return super().dispatch(*args)

    def install(self, build):
        run = build["run"]
        name = f"images-{run}-{build['sha']}"
        artifacts = self.get(f"/actions/runs/{run}/artifacts", per_page=100)["artifacts"]
        matches = [a for a in artifacts if a["name"] == name and not a["expired"]]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous OCI image artifact")
        artifact = matches[0]
        limit = len(build["images"]) * (MAX_TAR + 65536)
        if artifact["size_in_bytes"] > limit:
            raise ValueError("OCI artifact too large")
        redirect = self.request(f"/actions/artifacts/{int(artifact['id'])}/zip")
        if redirect.status_code != 302 or not redirect.headers["location"].startswith("https://"):
            raise ValueError("Expected an HTTPS artifact download")
        with tempfile.TemporaryFile() as buffer:
            checksum = hashlib.sha256()
            with httpx.stream(
                "GET", redirect.headers["location"], timeout=90, trust_env=False
            ) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    checksum.update(chunk)
                    buffer.write(chunk)
                    if buffer.tell() > limit:
                        raise ValueError("Artifact exceeds download limit")
            if artifact["digest"] != "sha256:" + checksum.hexdigest():
                raise ValueError("Artifact digest mismatch")
            with zipfile.ZipFile(buffer) as z:
                expected = {"SHA256SUMS", *(r + ".tar" for r in build["images"])}
                if set(z.namelist()) != expected or len(z.infolist()) != len(expected):
                    raise ValueError("Unexpected artifact contents")
                existing = cached()
                for role, image in build["images"].items():
                    if image in existing:
                        continue
                    info = z.getinfo(role + ".tar")
                    if not 0 < info.file_size <= MAX_TAR:
                        raise ValueError("Image too large")
                    with tempfile.TemporaryFile() as archive, z.open(info) as src:
                        shutil.copyfileobj(src, archive)
                        archive.seek(0)
                        validate_oci(archive, image)
                        subprocess.run(
                            [
                                *CTR,
                                "import",
                                "--local",
                                "--base-name",
                                image.split("@")[0],
                                "--digests",
                                "-",
                            ],
                            stdin=archive,
                            check=True,
                            stdout=subprocess.DEVNULL,
                            timeout=150,
                        )
                    if image not in cached():
                        raise RuntimeError("Digest missing from local node")
                    build.setdefault("imported", []).append(image)
            for a in artifacts:
                if a["name"] in {name, f"release-{run}"}:
                    build.setdefault("artifacts", []).append(int(a["id"]))

    def discard(self, build):
        protected = {i for s in self.k.states() for i in s.get("desired", {}).get("images", {}).values()}
        for ref in set(build.get("imported", [])) - protected:
            if ref.startswith("ghcr.io/" + self.repo.lower() + "/preview-") and ref in cached():
                subprocess.run([*CTR, "rm", ref], check=True, timeout=30, stdout=subprocess.DEVNULL)
        for artifact_id in build.get("artifacts", []):
            try:
                self.request(f"/actions/artifacts/{int(artifact_id)}", "DELETE")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
