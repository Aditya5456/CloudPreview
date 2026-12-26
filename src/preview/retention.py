"""Optional GHCR GC for dedicated preview packages. Never delete a shared digest."""

import os
from urllib.parse import quote

import httpx

from .github import HEADERS


def retired(build):
    records = list(build.get("retired", []))
    if build.get("images") and os.getenv("PREVIEW_PACKAGE_CLEANUP_TOKEN"):
        records.append({"run": build["run"], "images": build["images"]})
    return records


def cleanup(gh, records, live_images):
    token = os.getenv("PREVIEW_PACKAGE_CLEANUP_TOKEN")
    if not token or not records:
        return
    owner, name = gh.repo.lower().split("/")
    scope = "orgs/" + owner if gh.get("")["owner"]["type"] == "Organization" else "user"
    with httpx.Client(
        base_url="https://api.github.com",
        timeout=10,
        trust_env=False,
        headers={**HEADERS, "Authorization": "Bearer " + token},
    ) as client:
        if scope == "user" and client.get("/user").raise_for_status().json()["login"].lower() != owner:
            raise RuntimeError("Package cleanup identity mismatch")
        for record in records:
            for role, image in record["images"].items():
                package = name + "/preview-" + role
                base = f"ghcr.io/{owner}/{package}@"
                if image in live_images or not image.startswith(base):
                    continue
                path = f"/{scope}/packages/container/{quote(package, safe='')}/versions"
                digest = image[len(base) :]
                for page in range(1, 101):
                    response = client.get(path, params={"page": page, "per_page": 100})
                    if response.status_code == 404:
                        break
                    versions = response.raise_for_status().json()
                    candidate = next((v for v in versions if v["name"] == digest), None)
                    if candidate:
                        endpoint = path + "/" + str(int(candidate["id"]))
                        latest = client.get(endpoint).raise_for_status().json()
                        if exclusive(latest, digest, record["run"]):
                            client.delete(endpoint).raise_for_status()
                        break
                    if len(versions) < 100:
                        break


def exclusive(version, digest, run):
    return version["name"] == digest and version.get("metadata", {}).get("container", {}).get(
        "tags"
    ) == [f"run-{run}"]
