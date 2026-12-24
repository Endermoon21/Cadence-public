"""The demo's front door: one copy of the library per visitor, the real web UI on top of it, and a small "Demo" tag.

A visitor gets their copy with their first page. It's thrown away after a few hours without a click. Only the pages the
web UI already has are served, and the two that would take a file or reach a Mac are answered here instead.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool

from cadence.web import create_app, diagnostics

from demo import pretend, seed

log = logging.getLogger("cadence.demo")

COOKIE = "cadence_demo"
MAX_VISITORS = 150          # copies kept at once; the one idle longest goes first
IDLE_S = 3 * 3600
NEW_PER_MINUTE = 60         # new copies; past that a newcomer can look but not change anything for a moment
BODY_MAX = 64 * 1024        # nothing the pages send comes close
TEMPLATE_S = 12 * 3600      # the library is rebuilt this often, so its dates stay fresh

# albums that are on their way in when a visitor arrives: (artist, title, seconds a song)
ARRIVING = [("Copperplate Summer", "Blotting Paper", 6.0), ("Juniper Vaudeville Dept.", "Curtain Money", 5.0)]

TAG = """<style>
.demo-chip{flex:none;align-self:center;background:none;border:2px solid #4FE0C1;color:#4FE0C1;padding:2px 7px;cursor:pointer;
font:700 14px/1.3 "Pixelify Sans",sans-serif}
header.top .demo-chip{margin-right:12px}
.demo-chip.demo-loose{position:fixed;left:8px;top:8px;z-index:40;background:#08111A}
.demo-tag{position:fixed;left:10px;bottom:10px;z-index:40;display:flex;align-items:center;gap:10px;max-width:calc(100vw - 20px);
padding:8px 10px;background:#08111A;color:#fff;box-shadow:0 0 0 2px #4FE0C1,0 6px 0 4px rgba(3,7,12,.35);
font:15px/1.3 "Atkinson Hyperlegible",system-ui,sans-serif}
.demo-tag[hidden]{display:none}
.demo-tag a{color:#fff;white-space:nowrap}
.demo-tag button{background:none;border:0;color:#fff;font:inherit;font-size:18px;cursor:pointer;min-width:28px;min-height:28px}
@media (max-width:760px){.demo-tag{left:8px;right:8px;bottom:calc(68px + env(safe-area-inset-bottom));font-size:14px}
.demo-tag span{margin-right:auto}header.top .demo-chip{margin:0 auto 0 8px}header.top .logo{margin-right:0}}
@media print{.demo-tag,.demo-chip{display:none}}
</style>
<button type="button" class="demo-chip demo-loose" aria-label="About this demo">Demo</button>
<aside class="demo-tag" aria-label="About this demo" hidden><span>Made-up music. Your changes are only yours.</span>
<a href="/demo/reset">Start over</a><button type="button" aria-label="Close">&times;</button></aside>
<script>(function(){var t=document.querySelector('.demo-tag'),c=document.querySelector('.demo-chip'),
l=document.querySelector('header.top .logo'),k='cadence.demo.seen',timer;
if(l){c.classList.remove('demo-loose');l.after(c)}
var show=function(on){clearTimeout(timer);t.hidden=!on};
c.onclick=function(){show(t.hidden)};t.querySelector('button').onclick=function(){show(false)};
var seen;try{seen=sessionStorage.getItem(k);sessionStorage.setItem(k,'1')}catch(e){}
if(!seen){show(true);timer=setTimeout(function(){show(false)},9000)}})();</script>
"""


class NoNet:
    """Stands where `requests` would: the demo fetches no pictures from anywhere."""

    def get(self, *args, **kwargs):
        raise OSError("the demo has no network")


def _quiet_diagnostics(root: Path) -> None:
    """Diagnostics would describe the machine the demo runs on. It describes a pretend server instead."""
    os.environ["CADENCE_LIBRARY"], os.environ["CADENCE_STAGING"] = str(root / "library"), str(root / "staging")
    diagnostics.platform = SimpleNamespace(system=lambda: "Linux", release=lambda: "(demo)", machine=lambda: "")
    diagnostics.check_folder = lambda path, **kw: ({"state": "ok", "exists": True, "readable": True, "writable": True,
                                                    "free_gb": 1840.0} if path else {"state": "unset"})


class Visitor:
    def __init__(self, folder: Path, app, serve: pretend.Pretend, now: float):
        self.folder, self.app, self.serve, self.seen = folder, app, serve, now


class Demo:
    """The ASGI app. `root` is a scratch folder it may fill; nothing outside it is written."""

    def __init__(self, root: str | Path, *, now=time.monotonic):
        self.root, self.now = Path(root), now
        shutil.rmtree(self.root, ignore_errors=True)
        (self.root / "visitors").mkdir(parents=True)
        os.environ.pop("CADENCE_API_KEY", None)
        os.environ.pop("CADENCE_SERVE_URL", None)
        os.environ["CADENCE_PODCAST_ART"] = str(self.root / "podcast-art")
        os.environ.setdefault("CADENCE_WEB_HOSTS", "demo.endershare.org")
        _quiet_diagnostics(self.root)
        self.covers = self.root / "covers"
        seed.covers(self.covers)
        self.visitors: OrderedDict[str, Visitor] = OrderedDict()
        self.started: deque[float] = deque()
        self.lock = threading.RLock()
        self.template_n = 0
        self._build_template()

    def _build_template(self) -> None:
        self.template_n += 1
        path = self.root / f"template-{self.template_n}.db"
        seed.build(path)
        old = getattr(self, "template", None)
        self.template, self.built = path, self.now()
        self.shared = self._app(path, pretend.Pretend(path, self.covers, now=self.now))
        if old:
            old.unlink(missing_ok=True)

    def _app(self, path: Path, serve: pretend.Pretend):
        return create_app(path, covers_dir=self.covers, art_http=NoNet(), serve_link=serve)

    # ---- visitors ----------------------------------------------------------------------------------------------------

    def _drop(self, sid: str) -> None:
        v = self.visitors.pop(sid, None)
        if v:
            shutil.rmtree(v.folder, ignore_errors=True)

    def find(self, sid: str | None) -> Visitor | None:
        with self.lock:
            v = self.visitors.get(sid or "")
            if v is None:
                return None
            if self.now() - v.seen > IDLE_S:
                self._drop(sid)
                return None
            v.seen = self.now()
            self.visitors.move_to_end(sid)
            return v

    def arrive(self) -> tuple[str, Visitor] | None:
        """A new visitor's copy, or None when too many arrived in the last minute."""
        with self.lock:
            now = self.now()
            while self.started and now - self.started[0] > 60:
                self.started.popleft()
            if len(self.started) >= NEW_PER_MINUTE:
                return None
            self.started.append(now)
            if now - self.built > TEMPLATE_S:
                self._build_template()
            for sid, v in list(self.visitors.items()):
                if now - v.seen > IDLE_S:
                    self._drop(sid)
            while len(self.visitors) >= MAX_VISITORS:
                self._drop(next(iter(self.visitors)))
            sid = secrets.token_urlsafe(18)
            folder = self.root / "visitors" / secrets.token_hex(8)
            folder.mkdir()
            path = folder / "cadence.db"
            shutil.copyfile(self.template, path)
            serve = pretend.Pretend(path, self.covers, now=self.now)
            self._welcome(serve)
            v = self.visitors[sid] = Visitor(folder, self._app(path, serve), serve, now)
            return sid, v

    def _welcome(self, serve: pretend.Pretend) -> None:
        """What's happening when they walk in: a card waiting in the Mac and two albums on their way."""
        conn = serve.connect()
        try:
            seed.plug_in(conn)
            for artist, title, per in ARRIVING:
                row = conn.execute("SELECT r.id FROM release r JOIN artist a ON a.id = r.artist_id WHERE a.name = ? AND "
                                   "r.title = ?", (artist, title)).fetchone()
                serve.queue(conn, row["id"], per=per)
            conn.commit()
        finally:
            conn.close()
        serve.tick()

    # ---- requests ----------------------------------------------------------------------------------------------------

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.shared(scope, receive, send)
        path, method = scope["path"], scope["method"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if path == "/robots.txt":
            return await _answer(send, 200, b"User-agent: *\nDisallow: /\n", "text/plain")
        if path == "/sw.js":       # the real one keeps pages for later, which would outlive a visitor's copy
            return await _answer(send, 200, b"self.addEventListener('install', () => self.skipWaiting());\n", "text/javascript")
        sid = _cookie(headers.get("cookie", ""))
        if path == "/demo/reset":
            with self.lock:
                self._drop(sid or "")
            return await _answer(send, 303, b"", "text/plain", [(b"location", b"/"), (b"set-cookie", _set_cookie("", 0, headers))])
        if path.startswith(("/static/", "/healthz", "/manifest")) and method in ("GET", "HEAD"):
            return await self.shared(scope, receive, send)
        if path.startswith("/cover/") and method in ("GET", "HEAD"):   # their copy knows the albums they've added
            visitor = self.find(sid)
            return await (visitor.app if visitor else self.shared)(scope, receive, send)

        writes = method not in ("GET", "HEAD")
        if writes:
            length = headers.get("content-length", "")
            if path == "/podcasts/upload":
                return await _json(send, 403, {"error": "Uploads are off in the demo."})
            if not length.isdigit() or int(length) > BODY_MAX:
                return await _json(send, 413, {"error": "That's too big for the demo."})
        visitor, cookie = self.find(sid), None
        if visitor is None and (writes or ("text/html" in headers.get("accept", "") and not path.startswith("/api/"))):
            made = await run_in_threadpool(self.arrive)
            if made:
                sid, visitor = made
                cookie = _set_cookie(sid, IDLE_S, headers)
            elif writes:
                return await _json(send, 429, {"error": "The demo is busy. Try again in a minute."})
        app = self.shared
        if visitor:
            await run_in_threadpool(visitor.serve.tick)
            app = visitor.app
        if writes and path == "/player/sync":
            origin = headers.get("origin")
            if not headers.get("content-type", "").startswith("application/json") or (
                    origin is not None and urlsplit(origin).netloc != headers.get("host", "")):
                return await _json(send, 403, {"error": "cross-site request refused"})
            code, out = await run_in_threadpool(visitor.serve.sync)
            return await _json(send, code, out, cookie)
        await app(scope, receive, _tagged(send, cookie))


def _cookie(header: str) -> str | None:
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return None


def _set_cookie(value: str, age: int, headers: dict) -> bytes:
    secure = "; Secure" if headers.get("x-forwarded-proto") == "https" else ""
    return f"{COOKIE}={value}; Path=/; Max-Age={int(age)}; HttpOnly; SameSite=Lax{secure}".encode("latin-1")


async def _answer(send, code: int, body: bytes, kind: str, extra: list | None = None) -> None:
    await send({"type": "http.response.start", "status": code, "headers": [
        (b"content-type", kind.encode()), (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store"),
        *(extra or [])]})
    await send({"type": "http.response.body", "body": body})


async def _json(send, code: int, out: dict, cookie: bytes | None = None) -> None:
    await _answer(send, code, json.dumps(out).encode(), "application/json", [(b"set-cookie", cookie)] if cookie else None)


def _tagged(send, cookie: bytes | None):
    """Pass an answer on, with the cookie on it and the Demo tag in whole pages."""
    held: dict = {}

    async def wrapped(message):
        if message["type"] == "http.response.start":
            if cookie:
                message = {**message, "headers": [*message.get("headers", []), (b"set-cookie", cookie)]}
            kind = next((v for k, v in message.get("headers", []) if k.lower() == b"content-type"), b"")
            if kind.startswith(b"text/html"):
                held.update(start=message, body=bytearray())
                return
            return await send(message)
        if "start" not in held:
            return await send(message)
        held["body"] += message.get("body", b"")
        if message.get("more_body"):
            return
        body = bytes(held["body"])
        if b"</body>" in body:           # a fragment for htmx has none, and gets no tag
            body = body.replace(b"</head>", b'<meta name="robots" content="noindex">\n</head>', 1)
            head, tail = body.rsplit(b"</body>", 1)
            body = head + TAG.encode() + b"</body>" + tail
        start = held.pop("start")
        start = {**start, "headers": [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
                 + [(b"content-length", str(len(body)).encode())]}
        await send(start)
        await send({"type": "http.response.body", "body": body})

    return wrapped
