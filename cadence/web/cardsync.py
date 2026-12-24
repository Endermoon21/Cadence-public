"""POST /player/sync: asks the `cadence serve` server to start "Sync to card".

The koi UI never builds the card copy itself. That's the server's job, one build at a time. So it forwards your press to the
server's own POST /card/sync with the API key, and passes the answer back. The key only lives in this process's environment.
It's never logged and never part of an answer. Redirects are refused, so the key can never follow one to another host.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

TIMEOUT_S = 10.0
OK_MESSAGE = "Building the files on the server. The card copies when they are ready."


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # the key must not follow a redirect to another host
        return None


def post_sync(base_url: str, key: str, timeout: float = TIMEOUT_S) -> tuple[int, dict]:
    """(HTTP status to give the browser, {"ok": bool, "message": str[, "error": str]}). Never raises, never returns the key."""
    url = base_url.rstrip("/") + "/card/sync"
    if not url.lower().startswith(("http://", "https://")):
        return 503, _fail("Sync is not set up on this server (CADENCE_SERVE_URL).")
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            code, raw = r.status, r.read(65536)
    except urllib.error.HTTPError as exc:
        code, raw = exc.code, exc.read(65536)
    except TimeoutError:
        return 504, _fail("The Cadence server did not answer in time. Try again in a minute.")
    except (urllib.error.URLError, OSError, ValueError):
        return 502, _fail("Could not reach the Cadence server. Nothing was started.")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    text = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), str) else None
    if code in (200, 202):
        return 202, {"ok": True, "message": OK_MESSAGE}
    if code == 409 and isinstance(body, dict) and body.get("requested") is True:  # this card's build is already running
        return 200, {"ok": True, "message": "The files are already being built on the server."}
    if code in (401, 403):  # the server's own text says "open /card?key=...": wrong advice here
        return 502, _fail("The Cadence server did not accept the key (CADENCE_API_KEY). Nothing was started.")
    return (code if 400 <= code <= 599 else 502), _fail((text or f"The Cadence server answered HTTP {code}.")[:300])


def _fail(message: str) -> dict:
    return {"ok": False, "message": message, "error": message}
