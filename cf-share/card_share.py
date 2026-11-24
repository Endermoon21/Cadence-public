"""Serve Cadence's card folder read-only under a secret path, for a one-off fast download through a Cloudflare tunnel.

    python3 card_share.py ROOT TOKEN PORT

Only GET/HEAD of /TOKEN/<file> answer; everything else is 404 (no directory listings). /TOKEN/_manifest.json lists
every file the Mac helper would copy: [relpath, size, mtime] (same excludes as its rsync).
"""
import json
import os
import shutil
import sys
import urllib.parse
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT, TOKEN, PORT = os.path.realpath(sys.argv[1]), sys.argv[2], int(sys.argv[3])
PREFIX = f"/{TOKEN}/"


def excluded(rel: str) -> bool:
    name = os.path.basename(rel)
    return (rel.split("/", 1)[0] == "playlist_data" or name in (".cadence-card.json", ".cadence-card")
            or name.startswith("._") or (name.startswith(".") and ".part" in name))


def manifest() -> bytes:
    rows = []
    for d, dirs, files in os.walk(ROOT):
        dirs.sort()
        for n in sorted(files):
            full = os.path.join(d, n)
            rel = os.path.relpath(full, ROOT)
            if excluded(rel) or os.path.islink(full):
                continue
            st = os.stat(full)
            rows.append([rel, st.st_size, st.st_mtime])
    return json.dumps(rows).encode()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _resolve(self):
        path = urllib.parse.urlsplit(self.path).path
        if not path.startswith(PREFIX):
            return None
        rel = urllib.parse.unquote(path[len(PREFIX):])
        if rel == "_manifest.json":
            return "manifest"
        full = os.path.realpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT + os.sep) or not os.path.isfile(full) or excluded(rel):
            return None
        return full

    def _go(self, body: bool):
        target = self._resolve()
        if target is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if target == "manifest":
            data = manifest()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if body:
                self.wfile.write(data)
            return
        st = os.stat(target)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(st.st_size))
        self.send_header("Last-Modified", formatdate(st.st_mtime, usegmt=True))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            with open(target, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

    def do_GET(self):
        self._go(True)

    def do_HEAD(self):
        self._go(False)


ThreadingHTTPServer.daemon_threads = True
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
