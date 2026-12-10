"""`cadence serve`: a small HTTP endpoint for Home Assistant and the ntfy buttons (standard library only).

  POST /api/requests            Bearer CADENCE_API_KEY, {"text": "...", "source": "home-assistant"} -> plan + notify
  GET  /api/requests/<id>       Bearer CADENCE_API_KEY -> the request's state and result
  POST /requests/<id>/approve   {"token": "..."} (the ntfy button) -> approved, queued for the worker
  POST /requests/<id>/reject    {"token": "..."}
  GET  /healthz
  GET  /card                    the FiiO card checkboxes (open /card?key=CADENCE_API_KEY once per browser: a cookie)
  POST /card/pick               cookie or Bearer, {"scope": "artist"|"album", "key": "...", "mode": ...} -> the state
  GET  /api/card/manifest       Bearer -> the files of every chosen album that fits the budget (for a card agent)
  GET  /search?q=...            manual search: find a release (cookie, as for /card)
  GET  /search/<release id>     its last results; POST .../run searches the sources again
  POST /search/grab/<result id> queue the fetch of one result (the owner's go-ahead); answers at once with the job
  GET  /search/queue            the grab queue as JSON (queued, running, recently finished)

Approve / reject need no API key: the single-use token in the body is the authority, and it only ever decides its own
pending request. Approved requests run one at a time on a single worker thread, each with its own ledger connection.
The card page's cookie is derived from the API key (not the key itself), HttpOnly and SameSite=Strict, so another site
cannot tick boxes through the owner's browser. Bind it to the LAN / Tailscale address (the default is 127.0.0.1);
there are no other routes."""
from __future__ import annotations

import hashlib
import hmac
import json
import queue
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from cadence.card import page, picks
from cadence.fetch import grabq, manual as manual_mod
from cadence.inbox import flow, search_page, store

MAX_BODY = 4096
_DECIDE = re.compile(r"^/requests/(\d+)/(approve|reject)$")
_STATUS = re.compile(r"^/api/requests/(\d+)$")
_SEARCH = re.compile(r"^/search/(\d+)$")
_SEARCH_RUN = re.compile(r"^/search/(\d+)/run$")
_GRAB = re.compile(r"^/search/grab/(\d+)$")
COOKIE = "cadence_ui"
_KEY_IN_URL = re.compile(r"key=[^&\s\"]*")


class Inbox:
    """The server's state: how to open the ledger, the API key, the notifier, and the worker for approved requests."""

    def __init__(self, connect: Callable[[], sqlite3.Connection], api_key: str, *, run_fetch, notifier=None,
                 public_url: str | None = None, quality: str, include_variants: bool = False, log=print, llm=None,
                 manual=None):
        self.connect, self._key, self.run_fetch, self.notifier, self.llm = connect, api_key, run_fetch, notifier, llm
        self.manual = manual  # cli.ManualSources (search / grab), or None: the search pages then only read the ledger
        self.public_url, self.quality, self.include_variants, self.log = public_url, quality, include_variants, log
        # Two lanes, so a Soulseek grab runs beside a Tidal fetch and a search never waits for either:
        self.jobs: queue.Queue = queue.Queue()  # request ids, or ('grab', job id) for a Tidal grab; one at a time
        self.soulseek_jobs: queue.Queue = queue.Queue()  # ('grab', job id) for Soulseek; one at a time
        self.worker = threading.Thread(target=self._work, args=(self.jobs,), name="cadence-requests", daemon=True)
        self.soulseek_worker = threading.Thread(target=self._work, args=(self.soulseek_jobs,),
                                                name="cadence-soulseek", daemon=True)
        self.worker.start()
        self.soulseek_worker.start()

    def resume(self) -> list[int]:
        """Queue the approved requests a previous server did not finish (a restart loses the in-memory queue)."""
        conn = self.connect()
        try:
            ids = store.unfinished(conn)
        finally:
            conn.close()
        for rid in ids:
            self.log(f"request {rid}: approved before a restart; queued again")
            self.jobs.put(rid)
        conn = self.connect()
        try:
            grabs = grabq.unfinished(conn)
        finally:
            conn.close()
        for row in grabs:
            self.log(f"grab {row['id']}: queued before a restart; queued again")
            self._lane(row["source"]).put(("grab", row["id"]))
        return ids

    def _lane(self, source: str) -> queue.Queue:
        return self.soulseek_jobs if grabq.lane(source) == "soulseek" else self.jobs

    def enqueue_grab(self, conn, result_id: int) -> tuple[int, bool]:
        """Store the grab as a job and hand it to its lane: (job id, newly queued)."""
        jid, new = grabq.enqueue(conn, result_id)
        if new:
            self._lane(grabq.get(conn, jid)["source"]).put(("grab", jid))
        return jid, new

    def authorized(self, header: str | None) -> bool:
        given = (header or "").removeprefix("Bearer ").strip()
        return bool(given) and hmac.compare_digest(given.encode(), self._key.encode())

    def ui_token(self) -> str:
        return hmac.new(self._key.encode(), b"cadence card page", hashlib.sha256).hexdigest()

    def ui_authorized(self, cookie_header: str | None, auth_header: str | None) -> bool:
        if self.authorized(auth_header):
            return True
        try:
            morsel = SimpleCookie(cookie_header or "").get(COOKIE)
        except Exception:
            return False
        return morsel is not None and hmac.compare_digest(morsel.value.encode(), self.ui_token().encode())

    def _work(self, jobs: queue.Queue) -> None:
        while (rid := jobs.get()) is not None:
            conn = self.connect()
            try:
                if isinstance(rid, tuple):
                    self._grab(conn, rid[1])
                    continue
                res = flow.execute(conn, rid, self.run_fetch, notifier=self.notifier, quality=self.quality,
                                   include_variants=self.include_variants)
                self.log(f"request {rid}: {res}")
            except Exception as exc:  # the worker keeps serving the next approval
                self.log(f"request {rid}: {type(exc).__name__}: {exc}")
            finally:
                conn.close()
                jobs.task_done()

    def _grab(self, conn, job_id: int) -> None:
        row = grabq.get(conn, job_id)
        if row is None or not grabq.start(conn, job_id):
            return  # gone, or already taken
        ok = True
        try:
            res = self.manual.grab(conn, row["result_id"], out=self.log, found=grabq.found(row))
            text, tags = ", ".join(f"{v} {k}" for k, v in res.items()) or "nothing to do", ["tada"]
        except Exception as exc:
            ok, text, tags = False, f"{type(exc).__name__}: {exc}", ["warning"]
        grabq.finish(conn, job_id, ok, text)
        self.log(f"grab {job_id}: {text}")
        if self.notifier:
            try:
                self.notifier.send("Manual grab finished", f"{row['label']}: {text}", [], tags)
            except Exception as exc:
                self.log(f"grab {job_id}: notification not sent: {exc}")

    def stop(self) -> None:
        self.jobs.put(None)
        self.soulseek_jobs.put(None)


def make_handler(inbox: Inbox):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cadence"
        timeout = 30  # a client that stops sending mid-request does not hold a thread forever
        _replied = False

        def end_headers(self):
            self._replied = True
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def _guarded(self, fn) -> None:
            """Run one route; an unexpected error is logged and answered with a 500, never a dropped connection."""
            self._replied = False
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                inbox.log(f"{self.command} {_KEY_IN_URL.sub('key=***', urlsplit(self.path).path)}: "
                          f"{type(exc).__name__}: {exc}")
                if not self._replied:
                    try:
                        self._send(500, {"error": "internal error (see the server log)"})
                    except OSError:
                        pass

        def do_GET(self):
            self._guarded(self._get)

        def do_POST(self):
            self._guarded(self._post)

        def _same_site(self) -> bool:
            """For the cookie-authenticated routes: a JSON body (a plain form cannot send one) and, when the browser
            names an Origin, this server's own."""
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                return False
            origin = self.headers.get("Origin")
            return origin is None or urlsplit(origin).netloc == (self.headers.get("Host") or "")

        def log_message(self, fmt, *args):  # method, path and status only: no bodies, so no tokens
            inbox.log(f"{self.address_string()} {_KEY_IN_URL.sub('key=***', fmt % args)}")

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, code: int, html: str, headers: dict | None = None) -> None:
            body = html.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _ui_ok(self) -> bool:
            return inbox.ui_authorized(self.headers.get("Cookie"), self.headers.get("Authorization"))

        def _card(self, url) -> None:
            key = (parse_qs(url.query).get("key") or [""])[0]
            if key:  # trade the key for the cookie, then drop it from the address bar and history
                if not inbox.authorized(key):
                    return self._html(401, _LOCKED)
                return self._html(303, "", {"Location": "/card", "Set-Cookie": f"{COOKIE}={inbox.ui_token()}; Path=/; "
                                            "HttpOnly; SameSite=Strict; Max-Age=31536000"})
            if not self._ui_ok():
                return self._html(401, _LOCKED)
            conn = inbox.connect()
            try:
                return self._html(200, page.render(conn))
            finally:
                conn.close()

        def _body(self) -> dict | None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if n > MAX_BODY:
                return None
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def _get(self):
            url = urlsplit(self.path)
            if self.path == "/healthz":
                return self._send(200, {"ok": True})
            if url.path == "/card":
                return self._card(url)
            if url.path == "/search/queue":
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                conn = inbox.connect()
                try:
                    return self._send(200, {"jobs": [grabq.as_dict(r) for r in grabq.recent(conn)]})
                finally:
                    conn.close()
            if url.path == "/search" or _SEARCH.match(url.path):
                if not self._ui_ok():
                    return self._html(401, _LOCKED)
                conn = inbox.connect()
                try:
                    if url.path == "/search":
                        return self._html(200, search_page.find_page(conn, (parse_qs(url.query).get("q") or [""])[0]))
                    html = search_page.release_page(conn, int(_SEARCH.match(url.path).group(1)))
                    return self._html(200, html) if html else self._html(404, "no such release")
                finally:
                    conn.close()
            if self.path == "/api/card/manifest":
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                conn = inbox.connect()
                try:
                    return self._send(200, picks.manifest(conn))
                finally:
                    conn.close()
            if m := _STATUS.match(self.path):
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                conn = inbox.connect()
                try:
                    row = store.get(conn, int(m.group(1)))
                finally:
                    conn.close()
                if row is None:
                    return self._send(404, {"error": "no such request"})
                return self._send(200, {"id": row["id"], "state": row["state"], "summary": row["summary"],
                                        "result": json.loads(row["result"]) if row["result"] else None})
            self._send(404, {"error": "not found"})

        def _post(self):
            body = self._body()
            if body is None:
                return self._send(400, {"error": "a JSON object of at most 4 KB is expected"})
            if (m := _SEARCH_RUN.match(self.path)) or (g := _GRAB.match(self.path)):
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                if inbox.manual is None:
                    return self._send(503, {"error": "manual search is not set up on this server"})
                if not m:
                    conn = inbox.connect()
                    try:
                        jid, new = inbox.enqueue_grab(conn, int(g.group(1)))
                        return self._send(202, {"queued": jid, "new": new})
                    except manual_mod.SearchError as exc:
                        return self._send(400, {"error": str(exc)})
                    finally:
                        conn.close()
                conn = inbox.connect()
                try:
                    res = inbox.manual.search(conn, int(m.group(1)), dsd=body.get("dsd") is True)
                    return self._send(200, {"results": len(res["results"]), "errors": res["errors"]})
                except Exception as exc:
                    return self._send(400, {"error": str(exc)})
                finally:
                    conn.close()
            if self.path == "/card/pick":
                if not self._same_site():
                    return self._send(403, {"error": "cross-site request refused"})
                if not self._ui_ok():
                    return self._send(401, {"error": "open /card?key=... once in this browser"})
                mode = body.get("mode")
                conn = inbox.connect()
                try:
                    picks.pick(conn, str(body.get("scope") or ""), str(body.get("key") or ""),
                               None if mode in (None, "none") else str(mode))
                    return self._send(200, page.state(conn))
                except picks.PickError as exc:
                    return self._send(400, {"error": str(exc)})
                finally:
                    conn.close()
            if self.path == "/api/requests":
                if not inbox.authorized(self.headers.get("Authorization")):
                    return self._send(401, {"error": "unauthorized"})
                text = body.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 500:
                    return self._send(400, {"error": "text is required (at most 500 characters)"})
                source = body.get("source") if isinstance(body.get("source"), str) else "api"
                conn = inbox.connect()
                try:
                    res = flow.submit(conn, text.strip(), source=source[:40], notifier=inbox.notifier,
                                      public_url=inbox.public_url, quality=inbox.quality,
                                      include_variants=inbox.include_variants, llm=inbox.llm)
                finally:
                    conn.close()
                return self._send(201 if res["status"] == "pending" else 200, res)
            if m := _DECIDE.match(self.path):
                rid, verb = int(m.group(1)), m.group(2)
                token = body.get("token") if isinstance(body.get("token"), str) else ""
                conn = inbox.connect()
                try:
                    decision = store.decide(conn, rid, token)
                except store.Refused as exc:
                    return self._send(403, {"error": str(exc)})
                finally:
                    conn.close()
                if decision == "approved":  # the token decides, whichever of the two paths it was sent to
                    inbox.jobs.put(rid)
                out = {"id": rid, "state": decision}
                if (decision == "approved") != (verb == "approve"):
                    out["note"] = f"the token was the {decision[:-1]} token"
                return self._send(200, out)
            self._send(404, {"error": "not found"})

    return Handler


_LOCKED = ("<!doctype html><meta name=viewport content='width=device-width'><title>FiiO card</title>"
           "<body style='background:#0F2B33;color:#DDF3EC;font:16px system-ui;padding:16px'>"
           "<p>Open <code>/card?key=</code> followed by CADENCE_API_KEY once in this browser.</p>")


def serve(inbox: Inbox, bind: str, port: int) -> ThreadingHTTPServer:
    """The bound server (call serve_forever on it); port 0 picks a free one."""
    return ThreadingHTTPServer((bind, port), make_handler(inbox))
