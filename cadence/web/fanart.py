"""Artist photos from fanart.tv for the web UI.

Cadence had no picture of an artist, so it showed one of their album covers. With a fanart.tv key you get a photo of the
artist instead. No key, or no photo on fanart.tv? Then you see the album cover, same as before.

You turn it on with `CADENCE_FANART_KEY`, or by putting the key in `secrets/fanart.key` (the `secrets` folder sits next to
the folder your ledger is in). The file is read each time, so you don't have to restart anything.

fanart.tv finds artists by their MusicBrainz id, so only artists that have one get a photo (`cadence artist identify`).
It's only asked when a page shows that artist. Then:

- The photo is saved in the covers cache as `artist/<mbid>.jpg`, and fanart.tv isn't asked about that artist again.
- "No photo" is remembered for 7 days, because new uploads can show up later.
- Anything else (a timeout, a 5xx, a rate limit, a refused key) pauses every fanart.tv request for a bit. A page full of
  artists shouldn't hang on a site that isn't answering.

The key goes to fanart.tv and nowhere else. It's never logged and never reaches your browser.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

from cadence.web import artwork

log = logging.getLogger("cadence.web")

API = "https://webservice.fanart.tv/v3.2/music/{}"
HOSTS = ("fanart.tv",)
MAX_ANSWER_BYTES = 2 * 1024 ** 2
NONE_S = 7 * 24 * 3600              # fanart.tv has no photo of them
PAUSE_S = 60                        # it didn't answer properly
KEY_PAUSE_S = 5 * 60                # it refused the key
MAX_PAUSE_S = 3600                  # the longest a Retry-After is believed
WAIT_S = 8                          # how long one page request queues for its turn
_KEY = re.compile(r"[A-Za-z0-9_-]{8,128}")


class State:
    """What all requests share: a turn with a small gap between questions, and when the next one may be asked."""

    def __init__(self, mono=time.monotonic):
        self.pacer = artwork.Pacer(mono=mono)
        self.until = 0.0

    def pause(self, seconds: float) -> None:
        self.until = self.pacer.mono() + seconds

    def paused(self) -> bool:
        return self.pacer.mono() < self.until


STATE = State()


def key(db_path, env=None) -> str | None:
    """Your fanart.tv key, or None when there isn't one (which turns the photos off)."""
    k = (os.environ if env is None else env).get("CADENCE_FANART_KEY", "").strip()
    if not k:
        try:
            k = (Path(db_path).parent.parent / "secrets" / "fanart.key").read_text().strip()
        except (OSError, UnicodeDecodeError):
            return None
    return k if _KEY.fullmatch(k) else None


def _pick(answer) -> str | None:
    """The address of the most liked artist photo in fanart.tv's answer, in its 400 px size."""
    def likes(p) -> int:
        try:
            return int(p.get("likes") or 0)
        except (TypeError, ValueError):
            return 0
    thumbs = answer.get("artistthumb") if isinstance(answer, dict) else None
    for p in sorted((p for p in thumbs or [] if isinstance(p, dict)), key=likes, reverse=True):
        url = str(p.get("url") or "")
        url = "https" + url[4:] if url.startswith("http:") else url
        if artwork._allowed(url, HOSTS):
            return url.replace("/fanart/", "/bigpreview/", 1)
    return None


def _ask(mbid: str, api_key: str, http, state: State) -> tuple[str | None, bool]:
    """(a photo's address or None, whether a None means there is no photo). A bad answer pauses `state` instead."""
    deadline = state.pacer.mono() + artwork.CDN_DEADLINE_S
    try:
        r = http.get(API.format(mbid), params={"api_key": api_key}, headers={"User-Agent": artwork.USER_AGENT},
                     timeout=(5, 10), allow_redirects=False, stream=True)
        try:
            if r.status_code == 404:
                return None, True
            if r.status_code == 429:
                wait = str(r.headers.get("Retry-After") or "")
                state.pause(min(max(int(wait), 5), MAX_PAUSE_S) if wait.isdigit() else PAUSE_S)
                return None, False
            if r.status_code in (401, 403):
                log.warning("fanart.tv refused the key (HTTP %s): artists keep their album covers", r.status_code)
                state.pause(KEY_PAUSE_S)
                return None, False
            if r.status_code != 200:
                state.pause(PAUSE_S)
                return None, False
            body = bytearray()
            for chunk in r.iter_content(64 * 1024):
                body += chunk
                if len(body) > MAX_ANSWER_BYTES or state.pacer.mono() > deadline:
                    raise ValueError("answer too big or too slow")
        finally:
            r.close()
        url = _pick(json.loads(bytes(body)))
        return url, url is None
    except Exception as exc:                  # only the type: an error's text can hold the address, and the key is in it
        log.warning("fanart.tv did not answer (%s)", type(exc).__name__)
        state.pause(PAUSE_S)
        return None, False


def photo(mbid: str, *, covers_dir: Path, api_key: str, http, now=time.time, sleep=time.sleep,
          state: State | None = None) -> bytes | None:
    """A JPEG of the artist with this MusicBrainz id, or None (show the album cover)."""
    state = state or STATE
    mbid = mbid.lower()
    if not artwork._UUID.fullmatch(mbid):
        return None
    folder = covers_dir / "artist"

    def saved() -> bytes | None:
        try:
            data = (folder / f"{mbid}.jpg").read_bytes()
        except OSError:
            return None
        return data if data.startswith(artwork.JPEG_MAGIC) else None

    def known_none() -> bool:
        return artwork._young(folder, f"{mbid}.miss", NONE_S, now)

    if (hit := saved()) is not None:
        return hit
    if known_none() or state.paused() or not state.pacer.lock.acquire(timeout=WAIT_S):
        return None
    try:
        if (hit := saved()) is not None:      # another request got it while this one waited
            return hit
        if known_none() or state.paused():
            return None
        state.pacer.wait(sleep)
        try:
            url, none = _ask(mbid, api_key, http, state)
        finally:
            state.pacer.done()
    finally:
        state.pacer.lock.release()
    data = None
    if url:
        try:
            data, none = artwork._remote_get(url, HOSTS, http, state.pacer.mono)
        except Exception as exc:
            log.warning("the fanart.tv picture did not arrive (%s)", type(exc).__name__)
        if data is None and not none:
            state.pause(PAUSE_S)
    if data is not None:
        artwork._put(folder, f"{mbid}.jpg", data)
    elif none:
        artwork._put(folder, f"{mbid}.miss", b"")
    return data
