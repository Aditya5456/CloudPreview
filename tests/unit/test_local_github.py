import hashlib
import io
import json
import tarfile
from unittest.mock import Mock

import pytest

from preview.local_github import LocalGitHub, contract_path, validate_oci


def archive(tagged=False):
    manifest = b'{"schemaVersion":2}'
    sha = hashlib.sha256(manifest).hexdigest()
    entry = {"digest": "sha256:" + sha}
    if tagged:
        entry["annotations"] = {"org.opencontainers.image.ref.name": "other:latest"}
    f = io.BytesIO()
    with tarfile.open(fileobj=f, mode="w") as tar:
        for name, data in [
            ("index.json", json.dumps({"manifests": [entry]}).encode()),
            ("blobs/sha256/" + sha, manifest),
        ]:
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    f.seek(0)
    return f, "ghcr.io/owner/repo/preview-web@sha256:" + sha


def test_validate_local_archive():
    f, image = archive()
    validate_oci(f, image)
    assert f.tell() == 0
    with pytest.raises(ValueError, match="digest"):
        validate_oci(f, image + "0")
    with pytest.raises(ValueError, match="tag"):
        validate_oci(*archive(True))


def test_trusted_contract():
    assert contract_path("examples/task-board/preview.yaml") == "examples/task-board/preview.yaml"
    for path in ["../other.yaml", "/absolute.yaml", "x?ref=branch.yaml", "app.txt"]:
        with pytest.raises(ValueError):
            contract_path(path)


@pytest.mark.parametrize("private,owner", [(True, 123), (False, 999)])
def test_free_mode_rejects_private_or_foreign_repository(private, owner):
    client = Mock(repo="owner/preview", token="test-only")
    client.get.return_value = {
        "private": private,
        "owner": {"id": owner, "type": "User"},
        "full_name": client.repo,
    }
    client.client.get.return_value.raise_for_status.return_value.json.return_value = {"id": 123}
    with pytest.raises(ValueError, match="public repository"):
        LocalGitHub.check_owner(client)
