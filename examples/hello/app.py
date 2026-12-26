"""A tiny, stateless sample with no third-party dependencies."""

import html
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        pr = html.escape(os.environ.get("PREVIEW_PR", "local"))
        commit = html.escape(os.environ.get("PREVIEW_SHA", "development")[:10])
        page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>PR #{pr} · Hello</title>
        <style>*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;
        background:#14271f;color:#effce3;font:16px system-ui}}main{{width:min(89%,700px); padding:30px 0}}
        h1{{font-size:clamp(44px,8vw,90px);letter-spacing:-.07em;line-height:1.06;margin:32px 0}}
        span{{color:#c2f585}}footer{{border-top:1px solid #42574b;padding-top:22px;display:flex;
        justify-content:space-between;gap:12px;flex-wrap:wrap;font:15px monospace}}</style></head>
        <body><main><span>● &nbsp; PREVIEW ONLINE</span><h1>Hello from<br>pull request <span>#{pr}.</span></h1>
        <footer><div>Commit &nbsp;{commit}</div><div>Single web container</div></footer></main></body></html>"""
        body = b"ready" if self.path == "/ready" else page.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
