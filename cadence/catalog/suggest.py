"""Type-ahead suggestions for the Add page: exact album and artist names from Tidal, MusicBrainz and YouTube Music.

`cadence serve` answers GET /suggest with this; the koi web UI forwards to it (its own ledger matches it finds itself).
Read-only apart from the catalogue caches the clients already keep. A suggestion has to come back while someone is still
typing, so every source runs in its own thread and the answer goes out after `budget` seconds with whatever arrived; a
source that was late keeps filling its own cache, so the next keystroke usually finds it there.

Each source is a fetcher, `fetch(kind, q, artist) -> [hit]`, built and run in the worker thread (a ledger connection
belongs to one thread). An album hit is {title, artist, year, type}; an artist hit is {name, detail}. The sources are
polite: MusicBrainz and YouTube Music share one throttle each across all requests (a fetcher calls `wait()` before each
real network call), and Tidal is asked at most once every TIDAL_EVERY_S, through its gate as always."""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from cadence.catalog.ytm_match import norm, sim
from cadence.fetch.plan import strip_markers
from cadence.identity.normalize import fold, norm_artist

KINDS = ("album", "artist")
MAX_Q = 120
LIMIT, MAX_LIMIT = 8, 24
BUDGET_S, MAX_BUDGET_S = 2.5, 8.0
TIDAL_EVERY_S = 2.0
MEMO_TTL_S, MEMO_MAX = 600, 300
MAX_IN_FLIGHT = 4
SOURCE_ORDER = ("tidal", "musicbrainz", "ytm")


class Busy(Exception):
    """The source's throttle would not have a slot before the answer is due: skipped this time."""


class Throttle:
    """At most one real call every `interval` seconds, shared by every thread that holds it. `wait(deadline)` reserves the
    next slot and sleeps until it, or raises Busy when that slot is after the deadline (and reserves nothing)."""

    def __init__(self, interval: float, clock=time.monotonic, sleep=time.sleep):
        self.interval, self._clock, self._sleep = interval, clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self, deadline: float | None = None) -> None:
        with self._lock:
            now = self._clock()
            at = max(now, self._next)
            if deadline is not None and at > deadline:
                raise Busy()
            self._next = at + self.interval
        if at > now:
            self._sleep(at - now)


def clean_query(q) -> str:
    if not isinstance(q, str):
        raise ValueError("q must be text")
    q = " ".join(q.split())
    if not q:
        raise ValueError("type something first")
    if len(q) > MAX_Q:
        raise ValueError(f"at most {MAX_Q} characters")
    return q


def _txt(v, limit: int = 200) -> str:
    return " ".join(str(v).split())[:limit] if isinstance(v, (str, int)) and not isinstance(v, bool) else ""


def _starts(q: str, *texts: str) -> bool:
    fq = fold(q)
    return bool(fq) and any(fold(t).startswith(fq) for t in texts if t)


def album_key(artist: str, title: str) -> tuple[str, str]:
    """One album across sources: the first credited artist and the title without edition markers ("Deluxe", "Remaster")."""
    first = re.split(r"\s*(?:,|&| and | feat\.? | ft\.? | x )\s*", artist or "", maxsplit=1)[0]
    return norm_artist(first) or fold(artist or ""), fold(strip_markers(title or "", release=True)) or fold(title or "")


def _album_score(h: dict, q: str, artist: str | None) -> float:
    whole = f"{h['artist']} {h['title']}"
    asked, have = set(norm(q).split()), set(norm(whole).split())
    covered = len(asked & have) / len(asked) if asked else 0.0
    s = max(sim(q, h["title"]), sim(q, whole), 0.8 * covered)
    if artist:
        s = 0.6 * s + 0.4 * sim(artist, h["artist"])
    if _starts(q, h["title"], whole):
        s += 0.15
    return s


def _artist_score(h: dict, q: str) -> float:
    s = sim(q, h["name"])
    if fold(q) == fold(h["name"]):
        s += 0.3
    elif _starts(q, h["name"]):
        s += 0.15
    return s


def merge(kind: str, q: str, by_source: dict[str, list[dict]], artist: str | None = None, limit: int = LIMIT) -> list[dict]:
    """The hits of every source as one ranked list: the same album (or artist) from two sources is one row that names both.
    The display text is the first source's in SOURCE_ORDER (Tidal's spelling, then MusicBrainz's, then YouTube's)."""
    rows: dict[tuple, dict] = {}
    for src in sorted(by_source, key=lambda s: SOURCE_ORDER.index(s) if s in SOURCE_ORDER else 99):
        for h in by_source[src]:
            if kind == "album":
                title, who = _txt(h.get("title")), _txt(h.get("artist"))
                if not title or not who:
                    continue
                key = album_key(who, title)
                row = rows.get(key)
                if row is None:
                    row = rows[key] = {"kind": "album", "title": title, "artist": who, "year": _txt(h.get("year"), 4) or None,
                                       "type": (_txt(h.get("type"), 20).lower() or None), "sources": []}
                elif not row["year"]:
                    row["year"] = _txt(h.get("year"), 4) or None
            else:
                name = _txt(h.get("name"))
                if not name:
                    continue
                key = (norm_artist(name) or fold(name),)
                row = rows.get(key)
                if row is None:
                    row = rows[key] = {"kind": "artist", "name": name, "detail": _txt(h.get("detail"), 120) or None, "sources": []}
                elif not row["detail"]:
                    row["detail"] = _txt(h.get("detail"), 120) or None
            if src not in row["sources"]:
                row["sources"].append(src)
    out = list(rows.values())
    for r in out:
        base = _album_score(r, q, artist) if kind == "album" else _artist_score(r, q)
        r["score"] = round(base + 0.06 * (len(r["sources"]) - 1), 3)
    out.sort(key=lambda r: (-r["score"], -len(r["sources"]), -int(r["year"] if str(r.get("year") or "").isdigit() else 0)))
    keep = [r for r in out if r["score"] >= 0.35] or out[:3]
    return keep[:limit]


def failure_reason(exc: BaseException) -> str:
    """Why a source failed, in a few characters that are safe to show and log: "HTTP 503" for an HTTP error (urllib's
    `code`, requests' `response.status_code`), else the exception's class (and, for a failed connection, its cause's class),
    e.g. "URLError (TimeoutError)". Never the message: it can hold a URL or a token."""
    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        code = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return f"HTTP {code}"
    cause = getattr(exc, "reason", None) or exc.__cause__
    name = type(exc).__name__
    return f"{name} ({type(cause).__name__})" if cause is not None and not isinstance(cause, str) else name


class Suggester:
    """`fetchers`: {source: fetch(kind, q, artist, deadline) -> [hit]}, each run in a thread of its own per request.
    `suggest()` answers {"results": [...], "sources": {source: ok | late | busy | skipped | error}}. Complete answers are
    kept in memory for MEMO_TTL_S, so typing back over a word costs nothing."""

    def __init__(self, fetchers: dict[str, Callable], *, clock=time.monotonic, budget: float = BUDGET_S,
                 log: Callable[[str], None] | None = None):
        self.fetchers, self.clock, self.budget, self.log = fetchers, clock, budget, log
        self._memo: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_IN_FLIGHT)
        self._tidal_last = -1e9

    def suggest(self, kind: str, q, *, artist=None, limit: int = LIMIT, budget: float | None = None) -> tuple[int, dict]:
        if kind not in KINDS:
            return 400, {"error": "kind must be album or artist"}
        try:
            q = clean_query(q)
            artist = clean_query(artist) if artist not in (None, "") else None
        except ValueError as exc:
            return 400, {"error": str(exc)}
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            return 400, {"error": f"limit must be 1 to {MAX_LIMIT}"}
        budget = min(MAX_BUDGET_S, self.budget if budget is None else budget)
        key = (kind, fold(q), fold(artist or ""), limit)
        now = self.clock()
        with self._lock:
            hit = self._memo.get(key)
            if hit and now - hit[0] <= MEMO_TTL_S:
                self._memo.move_to_end(key)
                return 200, {**hit[1], "cached": True}
        if not self._slots.acquire(blocking=False):
            return 429, {"error": "busy: too many suggestions at once"}
        try:
            return 200, self._run(kind, q, artist, limit, budget, key)
        finally:
            self._slots.release()

    def _run(self, kind, q, artist, limit, budget, key) -> dict:
        deadline = self.clock() + budget
        found: dict[str, list[dict]] = {}
        states: dict[str, str] = {}
        why: dict[str, str] = {}
        threads = []
        lock = threading.Lock()

        def work(name, fetch):
            try:
                hits = fetch(kind, q, artist, deadline)
                state = "ok"
            except Busy:
                hits, state = [], "busy"
            except Exception as exc:  # a source that fails is one less source, never a failed suggestion
                hits, state = [], "error"
                reason = failure_reason(exc)
                with lock:
                    why[name] = reason
                if self.log is not None:
                    try:
                        self.log(f"suggest {name} ({kind}): {reason}")
                    except Exception:
                        pass
            with lock:
                if name not in states:  # not already marked late
                    found[name], states[name] = list(hits or []), state

        for name, fetch in self.fetchers.items():
            if name == "tidal":
                with self._lock:
                    if self.clock() - self._tidal_last < TIDAL_EVERY_S:
                        states[name] = "skipped"
                        continue
                    self._tidal_last = self.clock()
            t = threading.Thread(target=work, args=(name, fetch), name=f"cadence-suggest-{name}", daemon=True)
            t.start()
            threads.append((name, t))
        for name, t in threads:
            t.join(max(0.0, deadline - self.clock()))
        with lock:
            for name, t in threads:
                if name not in states:
                    states[name] = "late"
            snapshot = dict(found)
        out = {"results": merge(kind, q, snapshot, artist, limit), "sources": dict(states)}
        if why:
            out["why"] = {k: v for k, v in why.items() if states.get(k) == "error"}
        if all(s == "ok" for s in states.values()):
            with self._lock:
                self._memo[key] = (self.clock(), out)
                while len(self._memo) > MEMO_MAX:
                    self._memo.popitem(last=False)
        return out


# ------------------------------------------------------------------ the real sources (built by `cadence serve`)

MB_THROTTLE = Throttle(1.1)
YTM_THROTTLE = Throttle(0.6)


def _throttled(fn, throttle: Throttle, deadline_ref: list):
    def call(*a, **kw):
        throttle.wait(deadline_ref[0])
        return fn(*a, **kw)
    return call


def musicbrainz_fetcher(open_client: Callable, throttle: Throttle = MB_THROTTLE) -> Callable:
    """`open_client()` -> (MusicBrainz, close). Only real calls wait for the throttle: a cached answer is immediate."""
    def fetch(kind, q, artist, deadline):
        client, close = open_client()
        try:
            ref = [deadline]
            client._get = _throttled(client._get, throttle, ref)
            client.interval = 0  # the shared throttle spaces the calls; the client's own pause would double it
            if kind == "artist":
                return [{"name": a["name"], "detail": ", ".join(x for x in (a.get("disambiguation"), a.get("country")) if x)}
                        for a in client.lookup_artists(q) if a.get("score", 0) >= 60]
            hits = client.search_releases(q, artist=artist, album=q if artist else None)
            return [{"title": h["title"], "artist": h["artist"], "year": (h.get("date") or "")[:4], "type": h.get("type")}
                    for h in hits if h.get("score", 0) >= 50]
        finally:
            close()
    return fetch


def ytm_fetcher(open_client: Callable, throttle: Throttle = YTM_THROTTLE) -> Callable:
    """`open_client()` -> (YtmClient, close). Albums only: the album search names each album's artists."""
    def fetch(kind, q, artist, deadline):
        client, close = open_client()
        try:
            client._call = _throttled(client._call, throttle, [deadline])
            client.pause = 0
            hits = client.search_albums(f"{artist} {q}" if artist else q)
            if kind == "artist":
                out, seen = [], set()
                for h in hits:
                    for a in h.get("artists") or []:
                        n = a.get("name") or ""
                        if n and n.casefold() not in seen and sim(q, n) >= 0.6:
                            seen.add(n.casefold())
                            out.append({"name": n, "detail": None})
                return out
            return [{"title": h.get("title"), "artist": ", ".join(a["name"] for a in h.get("artists") or [] if a.get("name")),
                     "year": h.get("year"), "type": h.get("type")} for h in hits]
        finally:
            close()
    return fetch


def tidal_fetcher(open_catalog: Callable) -> Callable:
    """`open_catalog()` -> (TidalCatalog, close), which raises GatePaused while the gate cools down (an error here)."""
    def fetch(kind, q, artist, deadline):
        cat, close = open_catalog()
        try:
            if kind == "artist":
                return [{"name": r.name, "detail": None} for r in cat.search_artists(q)]
            return [{"title": r.title + (f" ({r.version})" if getattr(r, "version", None) else ""),
                     "artist": ", ".join(a.name for a in r.artists), "year": (r.release_date or "")[:4], "type": r.type}
                    for r in cat.search_albums(f"{artist} {q}" if artist else q)]
        finally:
            close()
    return fetch
