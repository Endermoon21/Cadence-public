"""Tells your media servers about new files once a run has placed them: Music Assistant, Jellyfin, Navidrome, and an optional
Home Assistant webhook.

Each one is on when its variables are set. None of them can fail a fetch: an error gets logged as `hook.failed` and the next
one is still called.

  CADENCE_MA_URL, CADENCE_MA_TOKEN             Music Assistant: POST <url>/api {"command": "music/sync"}
  CADENCE_JELLYFIN_URL, CADENCE_JELLYFIN_TOKEN Jellyfin: POST /Library/Media/Updated for each placed album folder
  CADENCE_JELLYFIN_ROOT                        the library root as Jellyfin sees it (default /music)
  CADENCE_NAVIDROME_URL, _USER, _PASSWORD      Navidrome: Subsonic startScan (token = md5(password + salt))
  CADENCE_HA_WEBHOOK                           Home Assistant: POST {"event": "cadence_placed", "albums": [...]}

Tokens and passwords only ever go in headers or the salted Subsonic token. They're never logged or put in events.
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import secrets
from dataclasses import dataclass

import requests

from cadence.ledger.db import log_event

TIMEOUT = (5, 30)


class HookError(RuntimeError):
    pass


def _check(resp, what: str) -> None:
    if not 200 <= resp.status_code < 300:
        raise HookError(f"{what} answered HTTP {resp.status_code}")


@dataclass
class MusicAssistant:
    url: str
    token: str
    name = "music-assistant"

    def send(self, http, dirs: list[str]) -> str:
        r = http.post(self.url.rstrip("/") + "/api", json={"message_id": "cadence-sync", "command": "music/sync"},
                      headers={"Authorization": f"Bearer {self.token}"}, timeout=TIMEOUT, allow_redirects=False)
        _check(r, "Music Assistant")
        return "library sync started"


@dataclass
class Jellyfin:
    url: str
    token: str
    root: str = "/music"
    name = "jellyfin"

    def send(self, http, dirs: list[str]) -> str:
        updates = [{"Path": posixpath.join(self.root, d), "UpdateType": "Created"} for d in dirs]
        r = http.post(self.url.rstrip("/") + "/Library/Media/Updated", json={"Updates": updates},
                      headers={"Authorization": f'MediaBrowser Token="{self.token}"'}, timeout=TIMEOUT,
                      allow_redirects=False)
        _check(r, "Jellyfin")
        return f"{len(updates)} folder(s) announced"


@dataclass
class Navidrome:
    url: str
    user: str
    password: str
    name = "navidrome"

    def send(self, http, dirs: list[str]) -> str:
        salt = secrets.token_hex(8)
        params = {"u": self.user, "t": hashlib.md5((self.password + salt).encode()).hexdigest(), "s": salt,
                  "v": "1.16.1", "c": "cadence", "f": "json"}
        r = http.get(self.url.rstrip("/") + "/rest/startScan", params=params, timeout=TIMEOUT, allow_redirects=False)
        _check(r, "Navidrome")
        try:
            body = r.json().get("subsonic-response", {})
        except ValueError:
            raise HookError("Navidrome did not answer with JSON") from None
        if body.get("status") != "ok":
            raise HookError(f"Navidrome refused the scan: {(body.get('error') or {}).get('message', 'unknown')}")
        return "scan started"


@dataclass
class HomeAssistant:
    url: str
    name = "home-assistant"

    def send(self, http, dirs: list[str]) -> str:
        r = http.post(self.url, json={"event": "cadence_placed", "albums": dirs}, timeout=TIMEOUT,
                      allow_redirects=False)
        _check(r, "Home Assistant")
        return "webhook sent"


def from_env(env=os.environ) -> tuple[list, str | None]:
    """(hooks, error): the configured hooks; an error names a half-set group (never a value)."""
    hooks, missing = [], []

    def group(names: list[str]) -> list[str] | None:
        vals = [env.get(n) or "" for n in names]
        if any(vals) and not all(vals):
            missing.append(" and ".join(n for n, v in zip(names, vals) if not v))
            return None
        return vals if all(vals) else None

    if v := group(["CADENCE_MA_URL", "CADENCE_MA_TOKEN"]):
        hooks.append(MusicAssistant(*v))
    if v := group(["CADENCE_JELLYFIN_URL", "CADENCE_JELLYFIN_TOKEN"]):
        hooks.append(Jellyfin(*v, root=env.get("CADENCE_JELLYFIN_ROOT") or "/music"))
    if v := group(["CADENCE_NAVIDROME_URL", "CADENCE_NAVIDROME_USER", "CADENCE_NAVIDROME_PASSWORD"]):
        hooks.append(Navidrome(*v))
    if url := env.get("CADENCE_HA_WEBHOOK"):
        hooks.append(HomeAssistant(url))
    return hooks, ("set " + "; set ".join(missing) if missing else None)


def announce(conn, dirs: list[str], hooks: list | None = None, *, http=None, out=print) -> dict:
    """Call every hook for the album folders a run placed files in. {hook name: 'ok: ...' | 'failed: ...'}."""
    if not dirs:
        return {}
    if hooks is None:
        hooks, err = from_env()
        if err:
            out(f"hooks: {err}")
    http = http or requests.Session()
    done = {}
    for h in hooks:
        try:
            done[h.name] = "ok: " + h.send(http, dirs)
            log_event(conn, "hook.sent", h.name, f"{h.name}: {done[h.name][4:]}", {"albums": dirs})
        except (HookError, requests.RequestException) as exc:
            why = str(exc) if isinstance(exc, HookError) else f"unreachable ({type(exc).__name__})"
            done[h.name] = "failed: " + why
            log_event(conn, "hook.failed", h.name, f"{h.name} not told about {len(dirs)} album(s): {why}",
                      {"albums": dirs})
        out(f"hook {h.name}: {done[h.name]}")
    conn.commit()
    return done
