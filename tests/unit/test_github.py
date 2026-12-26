import io
import json
import zipfile
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from preview.github import authorize, validate_receipt
from preview.settings import Policy, load
from preview.watcher import Watcher

SHA = "a" * 40
AUTHOR = {"login": "developer", "type": "User", "id": 1}
REVIEWER = {"login": "maintainer", "type": "User", "id": 2}


def pull():
    return {
        "number": 11,
        "state": "open",
        "user": AUTHOR,
        "head": {"repo": {"id": 7}, "sha": SHA},
        "base": {"repo": {"id": 7}},
    }


def test_approval_is_per_commit():
    g = Mock()
    p = pull()
    g.write.return_value = True
    g.get.return_value = {"author": AUTHOR, "committer": AUTHOR}
    assert authorize(g, 7, p, Policy()) == (False, None, True)
    p["head"]["repo"]["id"] = 99
    review = {"state": "APPROVED", "commit_id": SHA, "user": REVIEWER}
    g.pages.return_value = [review]
    assert authorize(g, 7, p, Policy(external="disabled"))[-1] is False
    assert authorize(g, 7, p, Policy()) == (True, "maintainer", True)
    p["head"]["sha"] = "b" * 40
    assert not authorize(g, 7, p, Policy())[-1]
    p["head"]["sha"] = SHA
    g.pages.return_value = [review, dict(review, state="DISMISSED")]
    assert not authorize(g, 7, p, Policy())[-1]
    p["head"]["repo"]["id"] = 7
    p["user"] = dict(AUTHOR, type="Bot")
    assert not authorize(g, 7, p, Policy())[-1]


def test_artifact_scope():
    buf = io.BytesIO()
    ref = "ghcr.io/org/repo/preview-web@sha256:" + "1" * 64
    app = load("examples/hello/preview.yaml")
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("release.json", json.dumps({"run": 42, "sha": SHA, "images": {"web": ref}}))
    assert validate_receipt(buf, "Org/Repo", 42, SHA, app) == {"web": ref}
    for repo, run in [("org/other", 42), ("org/repo", 41)]:
        with pytest.raises(ValueError):
            validate_receipt(buf, repo, run, SHA, app)


class Cluster:
    def __init__(self):
        self.rows = {}
        self.active = None

    def get(self, kind, ns, key):
        return self.rows.get(key)

    def create(self, kind, ns, row):
        row["metadata"].update(uid="abc", resourceVersion="1")
        self.rows[row["metadata"]["name"]] = row

    def patch(self, kind, ns, name, row):
        self.rows[name]["data"] = row["data"]

    def delete(self, kind, ns, name, uid):
        del self.rows[name]

    def items(self, *args):
        return self.rows.values()

    def read_state(self, key):
        return self.active

    def states(self):
        return [self.active] if self.active else []


def test_reconcile_events(monkeypatch):
    monkeypatch.setattr("preview.watcher.schedule", lambda *a, **k: nullcontext())
    gh = Mock(repo="org/repo")
    pr = pull()
    gh.write.return_value = True
    gh.config.return_value = load("examples/hello/preview.yaml")
    gh.dispatch.side_effect = [5, 6, 7, 8]
    gh.receipt.return_value = {"web": "digest"}
    gh.pages.side_effect = lambda *a, **kw: [pr] if pr["state"] == "open" else []

    def get(path):
        if not path:
            return {"id": 7, "default_branch": "main"}
        if path.startswith("/pulls"):
            return pr
        if path.startswith("/commits"):
            return {"author": AUTHOR, "committer": AUTHOR}
        return {
            "id": int(path.split("/")[-1]),
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
            "path": ".github/workflows/preview-build.yml",
            "head_branch": "main",
        }

    gh.get.side_effect = get
    k = Cluster()
    c = Mock(k=k, policy=Policy())

    def apply(r, repo, n, sha, app, imgs, source, external, confirm):
        confirm()
        k.active = {
            "repo_id": r,
            "key": "preview-r7-pr11",
            "pr": n,
            "source": source,
            "status": "ready",
            "external": external,
            "active": {"sha": sha},
        }
        return k.active

    c.apply.side_effect = apply
    c.remove.side_effect = lambda *_: setattr(k, "active", None)
    w = Watcher(c, gh)
    w.tick()
    w.tick()
    w.tick()
    assert gh.dispatch.call_count == 1 and k.active["active"]["sha"] == SHA
    pr["head"]["sha"] = "b" * 40
    w.tick()
    pr["head"]["sha"] = "c" * 40
    w.tick()
    assert k.active["active"]["sha"] == SHA
    w.tick()
    assert k.active["active"]["sha"] == "c" * 40
    gh.pages.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        w.tick()
    assert k.active
    gh.pages.side_effect = lambda *a, **kw: [pr] if pr["state"] == "open" else []
    for merged in (False, True):
        pr.update(state="closed", merged=merged)
        w.tick()
        w.tick()
        assert not k.rows and not k.active
        if not merged:
            pr["state"] = "open"
            w.tick()
            w.tick()
            assert k.active
