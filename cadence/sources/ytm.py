"""Read-only YouTube Music metadata (ytmusicapi, without logging in). `cadence ytm-match` uses it.

It only asks for album search and album listings. No login, no streams, no downloads, no Tidal. `ytmusicapi` is imported the
first time it's used (it's an optional extra), and the client object can be injected, so tests never need it.

Responses are cached in `catalog_cache` (`ytm:search:{norm query}`, `ytm:album:{browseId}`, `ytm:artists:{norm name}`,
`ytm:discog:{channelId}`, 30 days), so running it again makes no network calls. Real calls are spaced `pause` seconds apart.
A failed call is retried once after a backoff, and then raises `YtmError`.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import re
import time
from collections.abc import Callable

from cadence.identity.normalize import fold

PAUSE = 1.2
BACKOFF = 5.0
SEARCH_LIMIT = 6
ARTIST_LIMIT = 10
_CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
_BROWSE = re.compile(r"MPRE[A-Za-z0-9_-]{6,60}")
_SECTIONS = (("albums", "Album"), ("eps", "EP"), ("singles", "Single"))


class YtmError(RuntimeError):
    """A YouTube Music call failed twice (or the answer was unusable)."""


class YtmUnavailable(YtmError):
    """ytmusicapi is not installed; nothing can be asked, so a run stops instead of failing album by album."""


def _seconds(v) -> int | None:
    """Whole seconds from an int, a float or a 'm:ss' / 'h:mm:ss' string; None when it is none of those."""
    try:
        if v is None or isinstance(v, bool):
            return None
        if isinstance(v, str):
            parts = [int(x) for x in v.strip().split(":")]
            if not 1 <= len(parts) <= 3 or any(x < 0 for x in parts):
                return None
            n = 0
            for x in parts:
                n = n * 60 + x
            return n
        if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0:
            return int(v)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _tracks(raw) -> list[dict]:
    """Tracks as plain dicts; anything that is not a track is skipped and a bad length becomes None."""
    if not isinstance(raw, list):
        return []
    out = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        no = t.get("trackNumber")
        out.append({"title": t.get("title") if isinstance(t.get("title"), str) else "",
                    "duration_seconds": _seconds(t.get("duration_seconds")),
                    "trackNumber": no if isinstance(no, int) and not isinstance(no, bool) else None,
                    "isAvailable": t.get("isAvailable"),
                    "videoId": t.get("videoId") if isinstance(t.get("videoId"), str) else None})
    return out


def _artists(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    return [{"name": a.get("name") if isinstance(a.get("name"), str) else ""} for a in raw if isinstance(a, dict)]


def _thumb(raw) -> str | None:
    """The address of the last (largest) thumbnail YouTube listed."""
    last = raw[-1] if isinstance(raw, list) and raw else None
    return last["url"] if isinstance(last, dict) and isinstance(last.get("url"), str) else None


def _key(query: str) -> str:
    """Cache key of a query: its folded text, or (for a query with no letters or digits at all) a hash of the raw
    text, so '!!! ???' and '### @@@' do not share one entry."""
    f = fold(query)
    return f if f else "raw:" + hashlib.sha1(query.strip().casefold().encode("utf-8")).hexdigest()[:16]


class YtmClient:
    def __init__(self, yt=None, pause: float = PAUSE, conn: sqlite3.Connection | None = None, *,
                 sleep: Callable[[float], None] = time.sleep, backoff: float = BACKOFF, max_age_days: int = 30):
        self._yt = yt
        self.pause, self.backoff, self.max_age_days = pause, backoff, max_age_days
        self.conn = conn
        self._sleep = sleep
        self.requests = 0          # real calls made (cache hits are not counted)

    def _api(self):
        if self._yt is None:
            try:
                from ytmusicapi import YTMusic
            except ImportError as exc:
                raise YtmUnavailable("ytmusicapi is not installed (pip install 'ytmusicapi>=1.12,<2')") from exc
            self._yt = YTMusic()
        return self._yt

    def _call(self, what: str, fn: Callable):
        """`fn(api)` with the pause before every real call but the first, and one retry after a backoff."""
        api = self._api()
        last: Exception | None = None
        for attempt in (1, 2):
            if self.requests:
                self._sleep(self.pause if attempt == 1 else self.backoff)
            self.requests += 1
            try:
                return fn(api)
            except Exception as exc:  # ytmusicapi raises its own, requests' and parsing errors alike
                last = exc
        raise YtmError(f"YouTube Music {what} failed: {type(last).__name__}: {str(last)[:160]}") from last

    def _cached(self, key: str):
        if self.conn is None:
            return None
        row = self.conn.execute("SELECT body FROM catalog_cache WHERE key = ? AND fetched_at >= datetime('now', ?)",
                                (key, f"-{self.max_age_days} days")).fetchone()
        return json.loads(row[0]) if row else None

    def _store(self, key: str, obj) -> None:
        if self.conn is None:
            return
        try:
            self.conn.execute(
                "INSERT INTO catalog_cache(key, fetched_at, body) VALUES (?, datetime('now'), ?) "
                "ON CONFLICT(key) DO UPDATE SET fetched_at = excluded.fetched_at, body = excluded.body",
                (key, json.dumps(obj, default=str)))
            self.conn.commit()
        except sqlite3.Error:  # the cache is a courtesy: an answer YouTube Music gave is not lost because the ledger is busy
            try:
                self.conn.rollback()
            except sqlite3.Error:
                pass

    def search_albums(self, query: str, limit: int = SEARCH_LIMIT, *, pictures: bool = False) -> list[dict]:
        """[{browseId, title, year, type, artists: [{name}], thumb}] in YouTube's order (thumb: a picture's address). The cache key has no limit; the
        list is cut to `limit` on the way out. `pictures`: answers kept from before Cadence saved the thumb don't have one, so
        ask YouTube again for those. If it can't answer right now, you still get the old answer, just without pictures."""
        key = f"ytm:search:{_key(query)}"
        hit = self._cached(key)
        old = bool(pictures and hit) and not any("thumb" in h for h in hit)
        if hit is not None and not old:
            return hit[:limit]
        try:
            found = self._call(f"album search '{query}'", lambda yt: yt.search(query, filter="albums", limit=limit))
        except Exception:
            if old:
                return hit[:limit]
            raise
        out = [{"browseId": h.get("browseId"), "title": h.get("title") or "", "year": h.get("year"),
                "type": h.get("type"), "artists": _artists(h.get("artists")), "thumb": _thumb(h.get("thumbnails"))}
               for h in (found if isinstance(found, list) else []) if isinstance(h, dict) and h.get("browseId")]
        if out:                  # an empty answer may be a hiccup: never keep it for 30 days
            self._store(key, out)
        return (out or (hit if old else out))[:limit]

    def get_album(self, browse_id: str) -> dict:
        """{browseId, title, year, type, artists: [{name}], tracks: [{title, duration_seconds, trackNumber,
        isAvailable, videoId}]}"""
        key = f"ytm:album:{browse_id}"
        hit = self._cached(key)
        if hit is not None:
            return hit
        raw = self._call(f"album {browse_id}", lambda yt: yt.get_album(browse_id))
        if not isinstance(raw, dict):
            raise YtmError(f"YouTube Music album {browse_id}: unexpected answer")
        out = {"browseId": browse_id, "title": raw.get("title") or "", "year": raw.get("year"),
               "type": raw.get("type"), "artists": _artists(raw.get("artists")), "tracks": _tracks(raw.get("tracks"))}
        if out["tracks"]:        # likewise an album that came back without tracks
            self._store(key, out)
        return out

    def search_artists(self, name: str, limit: int = ARTIST_LIMIT) -> list[dict]:
        """[{channelId, name}] for an artist search, in YouTube's order. Hits without a channel id are left out."""
        key = f"ytm:artists:{_key(name)}"
        hit = self._cached(key)
        if hit is not None:
            return hit[:limit]
        found = self._call(f"artist search '{name}'", lambda yt: yt.search(name, filter="artists", limit=limit))
        out, seen = [], set()
        for h in found if isinstance(found, list) else []:
            if not isinstance(h, dict):
                continue
            cid, n = h.get("browseId"), h.get("artist") or h.get("name")
            if isinstance(cid, str) and _CHANNEL.fullmatch(cid) and isinstance(n, str) and n.strip() and cid not in seen:
                seen.add(cid)
                out.append({"channelId": cid, "name": n.strip()})
        if out:
            self._store(key, out)
        return out[:limit]

    def artist_albums(self, channel_id: str) -> list[dict]:
        """[{browseId, title, year, type}] of an artist's albums, EPs and singles. The artist page lists a few of each;
        when a section has more, its full list is asked for too (one more call per section)."""
        if not isinstance(channel_id, str) or not _CHANNEL.fullmatch(channel_id):
            raise ValueError("not a YouTube Music channel id")
        key = f"ytm:discog:{channel_id}"
        hit = self._cached(key)
        if hit is not None:
            return hit
        page = self._call(f"artist {channel_id}", lambda yt: yt.get_artist(channel_id))
        if not isinstance(page, dict):
            raise YtmError(f"YouTube Music artist {channel_id}: unexpected answer")
        out: dict[str, dict] = {}
        for section, default in _SECTIONS:
            sec = page.get(section)
            if not isinstance(sec, dict):
                continue
            items = sec.get("results")
            more_id, params = sec.get("browseId"), sec.get("params")
            if isinstance(more_id, str) and isinstance(params, str) and more_id and params:
                full = self._call(f"artist {channel_id} {section}",
                                  lambda yt: yt.get_artist_albums(more_id, params, limit=None))
                if isinstance(full, list) and full:
                    items = full
            for a in items if isinstance(items, list) else []:
                if not isinstance(a, dict):
                    continue
                bid = a.get("browseId")
                if not isinstance(bid, str) or not _BROWSE.fullmatch(bid) or bid in out:
                    continue
                kind = a.get("type") if isinstance(a.get("type"), str) and a.get("type") else default
                year = a.get("year")
                year = str(year) if isinstance(year, (str, int)) and re.fullmatch(r"(19|20)\d\d", str(year)) else None
                out[bid] = {"browseId": bid, "title": a.get("title") if isinstance(a.get("title"), str) else "",
                            "year": year, "type": kind}
        result = [a for a in out.values() if a["title"].strip()]
        if result:
            self._store(key, result)
        return result
