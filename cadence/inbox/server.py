"""`cadence serve`: a small HTTP endpoint for Home Assistant and the ntfy buttons (standard library only).

  POST /api/requests            Bearer CADENCE_API_KEY, {"text": "...", "source": "home-assistant"} -> plan + notify
  GET  /api/requests/<id>       Bearer CADENCE_API_KEY -> the request's state and result
  POST /requests/<id>/approve   {"token": "..."} (the ntfy button) -> approved, queued for the worker
  POST /requests/<id>/reject    {"token": "..."}
  GET  /healthz

Approve / reject need no API key: the single-use token in the body is the authority, and it only ever decides its own
pending request. Approved requests run one at a time on a single worker thread, each with its own ledger connection.
Bind it to the LAN / Tailscale address (the default is 127.0.0.1); there are no other routes."""
from __future__ import annotations

import hmac
import json
import queue
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from cadence.inbox import flow, store

MAX_BODY = 4096
_DECIDE = re.compile(r"^/requests/(\d+)/(approve|reject)$")
_STATUS = re.compile(r"^/api/requests/(\d+)$")


class Inbox:
    """The server's state: how to open the ledger, the API key, the notifier, and the worker for approved requests."""

    def __init__(self, connect: Callable[[], sqlite3.Connection], api_key: str, *, run_fetch, notifier=None,
                 public_url: str | None = None, quality: str, include_variants: bool = False, log=print, llm=None):
        self.connect, self._key, self.run_fetch, self.notifier, self.llm = connect, api_key, run_fetch, notifier, llm
        self.public_url, self.quality, self.include_variants, self.log = public_url, quality, include_variants, log
        self.jobs: queue.Queue[int | None] = queue.Queue()
        self.worker = threading.Thread(target=self._work, name="cadence-requests", daemon=True)
        self.worker.start()

    def authorized(self, header: str | None) -> bool:
        given = (header or "").removeprefix("Bearer ").strip()
        return bool(given) and hmac.compare_digest(given.encode(), self._key.encode())

    def _work(self) -> None:
        while (rid := self.jobs.get()) is not None:
            conn = self.connect()
            try:
                res = flow.execute(conn, rid, self.run_fetch, notifier=self.notifier, quality=self.quality,
                                   include_variants=self.include_variants)
                self.log(f"request {rid}: {res}")
            except Exception as exc:  # the worker keeps serving the next approval
                self.log(f"request {rid}: {type(exc).__name__}: {exc}")
            finally:
                conn.close()
                self.jobs.task_done()

    def stop(self) -> None:
        self.jobs.put(None)


def make_handler(inbox: Inbox):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cadence"

        def log_message(self, fmt, *args):  # method, path and status only: no bodies, so no tokens
            inbox.log(f"{self.address_string()} {fmt % args}")

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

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

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, {"ok": True})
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

        def do_POST(self):
            body = self._body()
            if body is None:
                return self._send(400, {"error": "a JSON object of at most 4 KB is expected"})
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


def serve(inbox: Inbox, bind: str, port: int) -> ThreadingHTTPServer:
    """The bound server (call serve_forever on it); port 0 picks a free one."""
    return ThreadingHTTPServer((bind, port), make_handler(inbox))
