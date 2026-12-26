"""The local developer and operator command line."""

import argparse
import hashlib
import os

from .controller import Controller
from .kube import Kube
from .settings import Policy, load


def display(s):
    url = os.environ.get("PREVIEW_ORIGIN", "http://{key}.localhost:8080").format(key=s["key"])
    print(f"{s['repo']} #{s['pr']}  {s['status']}  {url}  {s.get('head', '')[:10]}", flush=True)


def main():
    parser = argparse.ArgumentParser(prog="preview")
    parser.add_argument("--policy", default="config/policies/local.yaml")
    actions = parser.add_subparsers(dest="cmd", required=True)
    for name in ("open", "close", "share"):
        a = actions.add_parser(name)
        a.add_argument("pr", type=int)
        a.add_argument("--repo-id", type=int, default=1)
    a = actions.choices["open"]
    a.add_argument("--file", default="examples/hello/preview.yaml")
    a.add_argument("--sha")
    a.add_argument("--image", action="append", default=[], metavar="SERVICE=IMAGE")
    for name in ("list", "resume"):
        actions.add_parser(name)
    a = actions.add_parser("watch")
    a.add_argument("--repo", required=True)
    a.add_argument("--interval", default=60, type=int)
    a.add_argument("--once", action="store_true")
    a.add_argument(
        "--local-github",
        action="store_true",
        help="Use GitHub CLI and verified OCI archives on the local k3d cluster",
    )
    a.add_argument(
        "--app-file",
        default="preview.yaml",
        help="Trusted contract on the default branch in local GitHub mode",
    )
    a.add_argument(
        "--cloudflare",
        action="store_true",
        help="Share eligible local GitHub previews through temporary public HTTPS links",
    )
    a.add_argument("--stop-file", help="Stop after reconciliation when the launcher signals shutdown")
    a = actions.add_parser("validate")
    a.add_argument("--file", default="preview.yaml")
    args = parser.parse_args()
    if args.cmd == "validate":
        from .settings import admission, demand

        app = load(args.file)
        admission(load(args.policy, Policy), app, [], "validation")
        print(app.name, app.shape, app.strategy, app.data, demand(app))
        return
    k = Kube()
    c = Controller(k, load(args.policy, Policy))
    if args.cmd == "share":
        from .lifecycle import identity
        from .share import share

        if c.policy.target != "local":
            raise ValueError("Only local previews can be shared")
        share(k, identity(args.repo_id, args.pr))
    if args.cmd == "watch":
        from .watcher import watch

        watch(
            c,
            args.repo,
            args.interval,
            args.once,
            args.local_github,
            args.app_file,
            args.cloudflare,
            args.stop_file,
        )
    if args.cmd == "open":
        spec = load(args.file)
        images = {r: "preview/" + spec.name + ":dev" for r in spec.services}
        images.update(dict(i.split("=", 1) for i in args.image))
        sha = (
            args.sha
            or hashlib.sha1(f"demo-{args.repo_id}-{args.pr}".encode(), usedforsecurity=False).hexdigest()
        )
        display(c.apply(args.repo_id, "demo/" + spec.name, args.pr, sha, spec, images))
    if args.cmd == "close":
        c.remove(args.repo_id, args.pr)
        c.resume()
    if args.cmd == "list":
        for s in k.states():
            display(s)
    if args.cmd == "resume":
        c.resume()
