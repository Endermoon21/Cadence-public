"""How the koi UI asks `cadence serve` for the things only serve can do (catalogue suggestions today, searches and grabs next).

The UI never calls Tidal, MusicBrainz, YouTube Music or Soulseek itself. `cadence serve` owns the sources and the download
line, so the UI forwards to it from its own server side. The API key stays in this process (it's never sent to a browser,
logged or put in an answer), and redirects are refused so it can't follow one somewhere else.

The link only exists when both CADENCE_SERVE_URL and CADENCE_API_KEY are set. Without them the Add page still searches your
library.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit


class ServeError(Exception):
    """Something to tell the owner. The message never contains the address or the key."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # the Bearer key must go to the configured server and nowhere else
        return None


class ServeLink:
    def __init__(self, url: str, key: str):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("CADENCE_SERVE_URL must be an http(s) address")
        self.url, self._key = url.rstrip("/"), key
        self._opener = urllib.request.build_opener(_NoRedirect)

    @classmethod
    def from_env(cls, env=os.environ) -> "ServeLink | None":
        url, key = (env.get("CADENCE_SERVE_URL") or "").strip(), (env.get("CADENCE_API_KEY") or "").strip()
        if not (url and key):
            return None
        try:
            return cls(url, key)
        except ValueError:
            return None

    def get(self, path: str, params: dict | None = None, timeout: float = 10) -> tuple[int, dict]:
        """(status, JSON answer) of a GET to serve; params with a None value are left out."""
        query = urlencode({k: v for k, v in (params or {}).items() if v is not None})
        req = urllib.request.Request(self.url + path + (f"?{query}" if query else ""), method="GET",
                                     headers={"Authorization": f"Bearer {self._key}"})
        return self._open(req, timeout)

    def post(self, path: str, body: dict, timeout: float = 150) -> tuple[int, dict]:
        """(status, JSON answer) of a POST to serve. A search can take up to a minute, hence the long timeout."""
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._key}"})
        return self._open(req, timeout)

    def raw(self, path: str, params: dict, timeout: float = 30, limit: int = 8 * 1024 ** 2) -> tuple[int, bytes]:
        """(status, the bytes) of a GET that answers with a picture; b"" for anything but a 200 of at most `limit` bytes."""
        req = urllib.request.Request(f"{self.url}{path}?{urlencode(params)}", headers={"Authorization": f"Bearer {self._key}"})
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                data = resp.read(limit + 1)
                return resp.status, data if len(data) <= limit else b""
        except urllib.error.HTTPError as exc:
            return exc.code, b""
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
            raise ServeError("Could not reach Cadence's search server. Is `cadence serve` running?", 502) from None

    def send(self, path: str, headers: dict, length: int, chunks, timeout: float = 120) -> tuple[int, dict]:
        """(status, JSON answer) of a POST whose body is `length` bytes from the iterable `chunks`, passed on as they come.
        When serve answers before it has read them all, that answer counts. An error in `chunks` closes the connection, so
        serve sees a body that ended early, and is raised."""
        parts = urlsplit(self.url)
        conn = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(parts.netloc, timeout=timeout)
        try:
            try:
                conn.putrequest("POST", parts.path + path)
                for k, v in {**headers, "Content-Length": str(length), "Authorization": f"Bearer {self._key}"}.items():
                    conn.putheader(k, v)
                conn.endheaders()
            except (OSError, http.client.HTTPException):
                raise ServeError("Could not reach Cadence's search server. Is `cadence serve` running?", 502) from None
            for data in chunks:
                try:
                    conn.send(data)
                except (BrokenPipeError, ConnectionResetError):
                    break
            try:
                resp = conn.getresponse()
                code, data = resp.status, _json(resp.read())
            except (OSError, http.client.HTTPException):
                raise ServeError("Cadence's search server stopped answering. Nothing was added.", 502) from None
        finally:
            conn.close()
        if code == 401:
            raise ServeError("Cadence's search server refused the request. Check CADENCE_API_KEY.", 502)
        return code, data

    def _open(self, req, timeout: float) -> tuple[int, dict]:
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return resp.status, _json(resp.read())
        except urllib.error.HTTPError as exc:
            data = _json(exc.read())
            if exc.code in (401, 403):
                raise ServeError("Cadence's search server refused the request. Check CADENCE_API_KEY.", 502) from None
            return exc.code, data
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ServeError("Could not reach Cadence's search server. Is `cadence serve` running?", 502) from None


def _json(raw: bytes) -> dict:
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return {"error": "the search server gave an answer Cadence could not read"}
    return data if isinstance(data, dict) else {}
