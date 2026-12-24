"""A read-only MusicBrainz client (stdlib only). `cadence candidates --musicbrainz` uses it as a tiebreaker.

MusicBrainz asks for a User-Agent that identifies you and at most one request per second, and both are enforced here (the
agent only names the program, no personal address is sent).

Responses are cached in `catalog_cache` (`mb:artist:{norm}`, `mb:artistsrch:{norm}`, `mb:aliases:{mbid}`, `mb:rg:{mbid}`,
`mb:relsearch:...`, `mb:reltracks:{mbid}`, `mb:discog:{mbid}`). The opener, sleep and clock can be injected, so tests never
touch the network.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from cadence.identity.normalize import norm_artist

# MusicBrainz asks clients to identify themselves with a way to reach the operator. Set CADENCE_CONTACT to your own
# email or URL; the default points at the project page.
USER_AGENT = f"Cadence/0.1 ({os.environ.get('CADENCE_CONTACT') or 'https://github.com/Endermoon21/cadence'})"
_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_LUCENE_WORDS = {"AND", "OR", "NOT"}


def _lucene(text: str) -> str:
    """Plain text made safe for a Lucene query: every special character escaped, and the operator words AND / OR / NOT
    (which break the query when they stand first or last, and change it anywhere) made ordinary lower-case words."""
    words = [w.lower() if w in _LUCENE_WORDS else w for w in text.split()]
    return _LUCENE_SPECIAL.sub(r"\\\1", " ".join(words))


def _key(text: str) -> str:
    """A cache key for a text: its normalised form, or (when that is empty, e.g. "!!!") the raw lower-cased text, so two
    texts that normalise to nothing do not share an entry."""
    return norm_artist(text) or "raw:" + text.strip().casefold()
BASE_URL = "https://musicbrainz.org/ws/2"
MIN_INTERVAL = 1.1
TIMEOUT = 20
PAGE_SIZE = 100
MAX_PAGES = 10
TRANSIENT = (429, 502, 503, 504)  # worth one more try; anything else is a real answer
RETRIES = 2
RETRY_WAIT = 1.5  # seconds; the wait grows with each retry (1.5, 3), or is MusicBrainz's own Retry-After when it sends one
MAX_RETRY_AFTER = 8.0


def _retry_wait(err: urllib.error.HTTPError, attempt: int) -> float:
    """How long to wait before asking again: the server's Retry-After (whole seconds, at most MAX_RETRY_AFTER), else a wait
    that grows with each retry."""
    try:
        asked = float((err.headers or {}).get("Retry-After", ""))
    except (TypeError, ValueError, AttributeError):
        asked = None
    if asked is not None and 0 <= asked <= 3600:
        return min(max(asked, RETRY_WAIT), MAX_RETRY_AFTER)
    return RETRY_WAIT * (attempt + 1)


class Gate:
    """One pace for every MusicBrainz client in this process. MusicBrainz allows about one request a second per IP address
    and answers requests from an address over that with 503; separate clients (type-ahead, the album finder, the artist
    lookup, a sync) each kept a pace of their own, so together they could go over. `pace()` reserves the next slot and
    sleeps until it."""

    def __init__(self, interval: float = MIN_INTERVAL, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval, self._clock, self._sleep = interval, clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def pace(self) -> None:
        with self._lock:
            now = self._clock()
            at = max(now, self._next)
            self._next = at + self.interval
        if at > now:
            self._sleep(at - now)


GATE = Gate()  # the one real pace; a client built with its own opener (tests) keeps a pace of its own


class MusicBrainz:
    def __init__(self, conn: sqlite3.Connection | None = None, *, opener: Callable | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 interval: float = MIN_INTERVAL, max_age_days: int = 30, gate: Gate | None = None):
        self.conn = conn
        self._gate = gate if gate is not None else (GATE if opener is None else None)
        self._opener = opener or urllib.request.urlopen
        self._sleep, self._clock = sleep, clock
        self.interval, self.max_age_days = interval, max_age_days
        self._last: float | None = None
        self.requests = 0

    def _get(self, path: str, params: dict) -> dict:
        if self._gate is not None:
            self._gate.pace()
        elif self._last is not None:
            wait = self._last + self.interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        url = f"{BASE_URL}/{path}?{urllib.parse.urlencode({**params, 'fmt': 'json'})}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        for attempt in range(RETRIES + 1):
            self._last = self._clock()
            self.requests += 1
            try:
                resp = self._opener(req, timeout=TIMEOUT)
                break
            except urllib.error.HTTPError as e:  # MusicBrainz sheds load with short 503s: wait a moment and ask once more
                if e.code not in TRANSIENT or attempt == RETRIES:
                    raise
                self._sleep(_retry_wait(e, attempt))
                if self._gate is not None:
                    self._gate.pace()  # a retry is paced too
        try:
            return json.loads(resp.read().decode("utf-8"))
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()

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
                (key, json.dumps(obj)))
            self.conn.commit()
        except sqlite3.Error:  # the cache is a courtesy: an answer MusicBrainz gave is not lost because the ledger is busy
            try:
                self.conn.rollback()
            except sqlite3.Error:
                pass

    def search_artists(self, name: str) -> list[dict]:
        """[{mbid, name, disambiguation, score}] best score first (MusicBrainz's own order)."""
        key = f"mb:artist:{norm_artist(name)}"
        hit = self._cached(key)
        if hit is not None:
            return hit
        phrase = name.replace("\\", "\\\\").replace('"', '\\"')
        data = self._get("artist/", {"query": f'artist:"{phrase}"', "limit": 25})
        out = [{"mbid": a["id"], "name": a.get("name", ""), "disambiguation": a.get("disambiguation", ""),
                "score": int(a.get("score", 0))} for a in data.get("artists", [])]
        self._store(key, out)
        return out

    def lookup_artists(self, name: str) -> list[dict]:
        """[{mbid, name, sort_name, score, disambiguation, type, country}] best score first, for `artist:"X" OR alias:"X"`.
        `search_artists` (name only) finds nothing for a name that is only an alias: `artist:"Tatsuro Yamashita"` is empty
        while `alias:"Tatsuro Yamashita"` finds 山下達郎. An empty answer is not cached (it may be a hiccup)."""
        q = _lucene(name)
        if not q:
            return []
        key = f"mb:artistsrch:{_key(name)}"
        if hit := self._cached(key):
            return hit
        data = self._get("artist/", {"query": f'artist:"{q}" OR alias:"{q}"', "limit": 10})
        out = []
        for a in data.get("artists", []):
            if not isinstance(a, dict) or not _MBID.fullmatch(str(a.get("id", ""))):
                continue
            out.append({"mbid": a["id"], "name": a.get("name") or "", "sort_name": a.get("sort-name") or "",
                        "score": int(a.get("score", 0)), "disambiguation": a.get("disambiguation") or "",
                        "type": a.get("type") or "", "country": a.get("country") or ""})
        if out:
            self._store(key, out)
        return out

    def artist_aliases(self, mbid: str) -> dict:
        """{mbid, name, sort_name, aliases: [{name, locale, primary, type}]} of one artist (the lookup with inc=aliases):
        the other names MusicBrainz knows, e.g. "Tatsuro Yamashita" (en, primary) for 山下達郎."""
        if not _MBID.fullmatch(mbid or ""):
            raise ValueError("not a MusicBrainz artist id")
        key = f"mb:aliases:{mbid}"
        if hit := self._cached(key):
            return hit
        data = self._get(f"artist/{mbid}", {"inc": "aliases"})
        out = {"mbid": mbid, "name": data.get("name") or "", "sort_name": data.get("sort-name") or "",
               "aliases": [{"name": a["name"], "locale": a.get("locale") or "", "primary": bool(a.get("primary")),
                            "type": a.get("type") or ""}
                           for a in data.get("aliases") or [] if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()]}
        self._store(key, out)
        return out

    def search_releases(self, query: str, *, artist: str | None = None, album: str | None = None) -> list[dict]:
        """[{mbid, group, title, artist, date, type, score, track_count}] in MusicBrainz's own order (best first). With both an
        artist and an album the search is `release:(album) AND artist:(artist)`; with free text it is `release:(text) OR
        artist:(text)`, so "neil young harvest" can match the artist as well as the title. Specials are escaped and operator
        words made plain. An empty answer is not cached (it may be a hiccup)."""
        if artist and album:
            a, b = _lucene(album), _lucene(artist)
            q = f"release:({a}) AND artist:({b})" if a and b else ""
            key = f"mb:relsearch:{_key(artist)}|{_key(album)}"
        else:
            t = _lucene(query)
            q = f"release:({t}) OR artist:({t})" if t else ""
            key = f"mb:relsearch:{_key(query)}"
        if not q:
            return []
        if hit := self._cached(key):
            return hit
        data = self._get("release/", {"query": q, "limit": 10})
        out = []
        for r in data.get("releases", []):
            if not isinstance(r, dict) or not _MBID.fullmatch(str(r.get("id", ""))):
                continue
            credit = [c for c in (r.get("artist-credit") or []) if isinstance(c, dict)]
            out.append({"mbid": r["id"], "title": r.get("title") or "", "date": r.get("date") or "",
                        "artist": "".join((c.get("name") or "") + (c.get("joinphrase") or "") for c in credit),
                        "artists": [(c.get("artist") or {}).get("name") or c.get("name") or "" for c in credit],
                        "artist_ids": [str((c.get("artist") or {}).get("id") or "") for c in credit],
                        "type": (r.get("release-group") or {}).get("primary-type") or "", "group": (r.get("release-group") or {}).get("id") or "",
                        "score": int(r.get("score", 0)), "track_count": r.get("track-count")})
        if out:
            self._store(key, out)
        return out

    def release_group(self, mbid: str) -> dict:
        """{mbid, title, primary_type, first_release_date, artist_ids, genres: [{name, count}]} of one release group (the lookup
        with inc=genres+artist-credits). `genres` are MusicBrainz's community-voted genres, most votes first; it is empty for
        a group nobody has voted on. An answer without a title is not cached."""
        if not _MBID.fullmatch(mbid or ""):
            raise ValueError("not a MusicBrainz release group id")
        key = f"mb:rginfo:{mbid}"
        if hit := self._cached(key):
            return hit
        data = self._get(f"release-group/{mbid}", {"inc": "genres+artist-credits"})
        genres = [{"name": g["name"].strip(), "count": int(g.get("count") or 0)}
                  for g in data.get("genres") or [] if isinstance(g, dict) and isinstance(g.get("name"), str) and g["name"].strip()]
        out = {"mbid": mbid, "title": data.get("title") or "", "primary_type": data.get("primary-type") or "",
               "first_release_date": data.get("first-release-date") or "",
               "artist_ids": [str((c.get("artist") or {}).get("id") or "") for c in data.get("artist-credit") or []
                              if isinstance(c, dict)],
               "genres": sorted(genres, key=lambda g: (-g["count"], g["name"].casefold()))}
        if out["title"]:
            self._store(key, out)
        return out

    def release_tracks(self, mbid: str) -> list[dict]:
        """[{title, duration_seconds, trackNumber, disc}] of one release, discs in order."""
        if not _MBID.fullmatch(mbid or ""):
            raise ValueError("not a MusicBrainz release id")
        key = f"mb:reltracks:{mbid}"
        if hit := self._cached(key):
            return hit
        data = self._get(f"release/{mbid}", {"inc": "recordings"})
        out = []
        for m in data.get("media", []):
            for t in m.get("tracks", []) if isinstance(m, dict) else []:
                length = t.get("length")
                out.append({"title": t.get("title") or "", "disc": m.get("position") or 1,
                            "duration_seconds": length // 1000 if isinstance(length, int) and length >= 0 else None,
                            "trackNumber": t.get("position") if isinstance(t.get("position"), int) else None})
        if out:
            self._store(key, out)
        return out

    def release_group_titles(self, mbid: str) -> set[str]:
        key = f"mb:rg:{mbid}"
        hit = self._cached(key)
        if hit is not None:
            return set(hit)
        titles: set[str] = set()
        for page in range(MAX_PAGES):
            data = self._get("release-group", {"artist": mbid, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE})
            groups = data.get("release-groups", [])
            titles |= {g["title"] for g in groups if g.get("title")}
            if not groups or (page + 1) * PAGE_SIZE >= data.get("release-group-count", 0):
                break
        self._store(key, sorted(titles))
        return titles

    def artist_discography(self, mbid: str) -> list[dict]:
        """The artist's official releases folded into their release groups, for the three-provider discography:
        [{mbid, title, primary_type, secondary_types, first_release_date, barcodes, track_counts, releases}], where mbid
        is the release group's, barcodes the digits of every barcode its official releases carry, track_counts each
        release's track total (all media) and releases their mbids. Bootlegs, promos and pseudo-releases are left out
        (the browse asks for status=official), and so are groups the artist is not credited on (the browse follows the
        release's artist credit). One request per 100 releases, at most MAX_PAGES; an empty answer is not cached."""
        if not _MBID.fullmatch(mbid or ""):
            raise ValueError("not a MusicBrainz artist id")
        key = f"mb:discog:{mbid}"
        if hit := self._cached(key):
            return hit
        groups: dict[str, dict] = {}
        for page in range(MAX_PAGES):
            data = self._get("release", {"artist": mbid, "status": "official", "inc": "release-groups+media",
                                         "limit": PAGE_SIZE, "offset": page * PAGE_SIZE})
            releases = [r for r in data.get("releases") or [] if isinstance(r, dict)]
            for r in releases:
                rg = r.get("release-group")
                if not isinstance(rg, dict) or not _MBID.fullmatch(str(rg.get("id", ""))) or not rg.get("title"):
                    continue
                g = groups.setdefault(rg["id"], {
                    "mbid": rg["id"], "title": str(rg["title"]), "primary_type": rg.get("primary-type") or "",
                    "secondary_types": [str(t) for t in rg.get("secondary-types") or [] if isinstance(t, str)],
                    "first_release_date": rg.get("first-release-date") or "", "barcodes": [], "track_counts": [],
                    "releases": []})
                if _MBID.fullmatch(str(r.get("id", ""))):
                    g["releases"].append(r["id"])
                code = "".join(ch for ch in str(r.get("barcode") or "") if ch.isdigit())
                if code and code not in g["barcodes"]:
                    g["barcodes"].append(code)
                media = [m for m in r.get("media") or [] if isinstance(m, dict)]
                n = sum(m["track-count"] for m in media if isinstance(m.get("track-count"), int))
                if n > 0:
                    g["track_counts"].append(n)
            if not releases or (page + 1) * PAGE_SIZE >= int(data.get("release-count") or 0):
                break
        out = sorted(groups.values(), key=lambda g: (g["first_release_date"] or "9999", g["title"].casefold()))
        if out:
            self._store(key, out)
        return out
