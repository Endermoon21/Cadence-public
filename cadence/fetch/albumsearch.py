"""Search for one album, with Soulseek as the main source (phase 1: read-only, so nothing gets downloaded or written).

You type "artist album". Soulseek folders are searched first and listed as the main results. YouTube Music, MusicBrainz
and Tidal are only asked to identify the album and give its expected tracklist, so each folder can be scored on how
complete it is ("12 of 12 tracks matched").

  1. One slskd search, behind the VPN like the fallback (`_require_vpn` first; if the VPN is down, Soulseek is reported
     off and the catalogue part still runs). Responses are grouped by (peer, folder). Locked files and non-audio files are
     dropped. So are folders with fewer than 3 audio files, unless a catalogue candidate says the album is a single or an
     EP, or the folder is named for what you asked (every significant word of the artist and title is in the folder path
     or the file names: `small_by_name`, shown as "small release, matched by name").
  2. Catalogue candidates, best effort and independent. A source that fails is reported and the others carry on. They're
     ranked by how well title and artist fit what you asked.
  3. Completeness: a folder's files are matched one-to-one to the tracks of each top candidate (the tiers of
     catalog/ytm_match.match_files: title and length within 3 s, ...), and the candidate that explains the most is used.
     With no catalogue answer, completeness is "unknown" and the folder is still listed.
  4. Folders are ranked by completeness, then lossless, then exact file count (a folder with more audio files than the
     tracklist has tracks, so bonus tracks, comes after the exact ones: the structure gate), bit depth, a free upload
     slot, a short queue and speed.

Every name that comes from a peer or a catalogue is untrusted. Control characters are removed and lengths are capped here,
and the pages only ever show them as text. Everything can be injected (no network in tests).
"""
from __future__ import annotations

import copy
import queue
import re
import threading
import time
import unicodedata
from typing import Any

from cadence.catalog.ytm_match import contains, match_files, norm, sim
from cadence.fetch.fallback import FallbackMiss, VpnDown
from cadence.gate.bucket import GatePaused
from cadence.identity.normalize import norm_artist
from cadence.sources.base import to_json

MIN_FILES = 3
MAX_FOLDERS = 15
TOP_PER_SOURCE = 3
MIN_CANDIDATE_SCORE = 0.45  # a candidate that fits the question worse than this is listed but never used for scoring
ARTIST_ALBUM_MIN_SCORE = 0.6  # with --artist and --album the artist alone (weight 0.4) must not be enough
SCORE_DELTA = 0.1           # folders are scored against candidates this close to the best fit (editions), no others
MAX_SCORED = 40             # folders scored, the best guesses by a cheap look at the path; the rest stay "not scored"
MAX_FILES_SCORED = 150      # a folder with more audio files than this is "too large to score"
SCORE_BUDGET_S = 20.0       # scoring stops after about this long (checked inside the matching, file by file)
MAX_CANDIDATES_SCORED = 3   # tracklists a folder is scored against, the best fits (the others are still listed)
LONG_TRACKLIST = 80         # a candidate with more tracks than this (a box set, a compilation) is used only for ...
LONG_TRACKLIST_MIN_FILES = 40  # ... a folder with more files than this
FIRST_WAVE = 2              # tracklists fetched per catalogue source at first (the best fits above the threshold)
WELL_EXPLAINED = 0.8        # a folder that matches this share of a tracklist is explained: no more tracklists are needed
SOURCE_BUDGET_S = 15.0      # a catalogue source that has not answered after this long is reported timed out
CLOSE_WAIT_S = 1.0          # at the end, how long the workers get to close their clients
STREAM_SCORE_BUDGET_S = 3.0  # the intermediate scores shown while a search runs (in all); the final pass has its own budget
SMALL_RELEASE_SCORE = 0.7   # a single / EP candidate at least this good lets folders with 1-2 files through
LENGTH_TOLERANCE_S = 3
LOSSLESS_EXT = frozenset({"flac", "alac", "wav", "ape", "wv", "aiff", "aif"})
LOSSY_EXT = frozenset({"mp3", "m4a", "aac", "ogg", "opus", "wma"})
CATALOG_SOURCES = ("tidal", "ytm", "musicbrainz")
ALT_GRACE_S = 10.0          # after the main Soulseek search is done, how long the alternate-name search may still take


def clean(value: Any, limit: int = 300, tail: bool = False) -> str:
    """Text from outside, safe to show or print: control, format (bidi marks, tag characters ...) and separator characters
    are dropped, and it is cut to `limit` characters (`tail`: the last ones are kept, as for a path, whose end is the name)."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" and unicodedata.category(ch) not in ("Zl", "Zp"))
    return text[-limit:] if tail and limit else text[:limit]


def _int(value, lo: int = 0, hi: int = 2**62) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi else None


# ---------------------------------------------------------------- Soulseek folders

def _ext(name: str) -> str:
    base = re.split(r"[\\/]", name)[-1]
    return base.rsplit(".", 1)[1].lower() if "." in base else ""


_DISC = re.compile(r"^(?:cd|disc|disk)[\s._-]*0*(\d{1,2})(?!\d)|^side[\s._-]*([a-d])(?![a-z])", re.I)


def disc_number(component: str) -> int | None:
    """The disc a folder name stands for ("CD1", "CD 2", "Disc 1", "Disk 2", "Disc.1", "CD1 - name", "Side B"), else None."""
    m = _DISC.match(component.strip())
    if not m:
        return None
    return int(m.group(1)) if m.group(1) else ord(m.group(2).lower()) - 96


def group_folders(responses: list) -> list[dict]:
    """Audio folders from slskd's responses, one per (peer, folder): the facts of the folder and of the peer. The disc
    folders of one upload (".../Album/CD1", ".../Album/CD2") are ONE folder, keyed on their parent, with the files of all
    discs. Locked files, anything that is not audio and anything malformed is skipped, never an error."""
    folders: dict[tuple, dict] = {}
    for resp in responses if isinstance(responses, list) else []:
        if not isinstance(resp, dict) or not isinstance(resp.get("files"), list):
            continue
        user = clean(resp.get("username") or "?", 80) or "?"
        peer = {"free_slot": bool(resp.get("hasFreeUploadSlot")), "queue": _int(resp.get("queueLength")) or 0,
                "speed": _int(resp.get("uploadSpeed")) or 0}
        for f in resp["files"]:
            if not isinstance(f, dict) or f.get("isLocked") or not isinstance(f.get("filename"), str):
                continue
            ext = _ext(f["filename"])
            if ext not in LOSSLESS_EXT and ext not in LOSSY_EXT:
                continue
            parts = re.split(r"[\\/]", f["filename"])
            dirs, base = parts[:-1], parts[-1]
            disc = disc_number(dirs[-1]) if dirs else None
            folder = "/".join(dirs[:-1] if disc else dirs)  # a disc folder belongs to its parent
            entry = folders.setdefault((user, folder), {"peer": user, "folder": clean(folder, 300, tail=True), **peer,
                                                        "_files": {}})
            entry["_files"][f["filename"]] = {"name": clean(base), "ext": ext, "length": _int(f.get("length"), 0, 86400),
                                              "size": _int(f.get("size")) or 0, "bit_depth": _int(f.get("bitDepth"), 1, 64),
                                              "sample_rate": _int(f.get("sampleRate"), 1, 10_000_000),
                                              "bitrate": _int(f.get("bitRate"), 1, 100_000), "disc": disc,
                                              "filename": f["filename"][:1000],  # as slskd named it: only for downloading
                                              "lossless": ext in LOSSLESS_EXT or (ext == "m4a" and bool(f.get("bitDepth")))}
    out = []
    for e in folders.values():
        files = sorted(e.pop("_files").values(), key=lambda x: (x["disc"] or 0, x["name"].casefold()))
        depths, rates, bitrates = ([x[k] for x in files if x[k]] for k in ("bit_depth", "sample_rate", "bitrate"))
        out.append({**e, "files": len(files), "extensions": sorted({x["ext"] for x in files}),
                    "discs": sorted({x["disc"] for x in files if x["disc"]}),
                    "lossless": all(x["lossless"] for x in files), "flac": all(x["ext"] == "flac" for x in files),
                    "bit_depth": max(depths, default=None),
                    "sample_rate": max(rates, default=None), "bitrate": max(bitrates, default=None),
                    "size": sum(x["size"] for x in files),
                    "tracks": [{"name": x["name"], "length": x["length"], "disc": x["disc"], "size": x["size"],
                                "filename": x["filename"]} for x in files],
                    "matched": None, "total": None, "catalog": None, "candidate": None, "links": [], "score_note": None,
                    "unmatched_tracks": [], "unmatched_files": [],
                    "small_by_name": False})  # set by find_album: under MIN_FILES files, kept because its name fits the question
    return out


# ---------------------------------------------------------------- completeness

_NUMBER = re.compile(r"^\s*(?:\d{1,2}\s*[-.]\s*)?(\d{1,3})(?:[\s._)-]+|$)")


def _file_title(name: str, artists: set[str]) -> tuple[str, int | None]:
    """(title, track number) as a file name says them: the extension, a leading track (or disc-track) number and a leading
    "<artist> - " are taken off."""
    stem = name.rsplit(".", 1)[0] if "." in name else name
    number = None
    if m := _NUMBER.match(stem):
        number, stem = int(m.group(1)), stem[m.end():]
    parts = re.split(r"\s+-\s+", stem)
    if len(parts) > 1 and any(sim(parts[0], a) >= 0.8 or contains(parts[0], a) for a in artists if a):
        stem = " - ".join(parts[1:])
    return stem.strip(), number


def _track_dicts(tracks: list[dict]) -> list[dict]:
    return [{"title": t["title"], "duration_seconds": t.get("seconds"), "trackNumber": t.get("number")} for t in tracks]


def eligible_candidates(cands: list[dict], min_score: float = MIN_CANDIDATE_SCORE) -> list[dict]:
    """The candidates a folder may be scored against: those with a tracklist that fit the question at least `min_score`, and
    of those only the ones within SCORE_DELTA of the best fit (editions of the album, not a loosely related EP). Which of
    them a folder is scored against is decided by the folder, among these only."""
    usable = [c for c in cands if c["tracks"] and c["score"] >= min_score]
    if not usable:
        return []
    best = max(c["score"] for c in usable)
    return [c for c in usable if c["score"] >= best - SCORE_DELTA]


def prefilter(folder: dict, words: set[str], small_ok: bool = False) -> float:
    """A cheap guess whether the folder is the album: the share of the asked words in its path, and a plausible file count."""
    share = len(words & set(norm(folder["folder"]).split())) / len(words) if words else 0.0
    return share + (0.2 if (1 if small_ok else MIN_FILES) <= folder["files"] <= 60 else 0.0)


NAME_FILLER = frozenset({"the", "a", "an", "and", "of", "ep", "single", "lp", "ost"})
MIN_NAME_WORDS = 2  # a question with fewer significant words (one word: an artist OR a title) cannot name both, so no exception
_YEAR = re.compile(r"(?:19|20)\d\d")
_FEAT = re.compile(r"\b(?:feat|ft)\b\.?", re.I)


def name_words(text: str, *, question: bool = False) -> frozenset[str]:
    """The significant words of a name or a path: case, accents and punctuation folded (an underscore is a separator too:
    "Ramper-Dos_Criaturas"), bracketed tags dropped (norm() drops them), and the filler a release name carries anyway (the, a,
    ep, single ... and a year) left out. A "feat. X" in the QUESTION ends it there (as norm() does: folders rarely list the
    featured artists, so they are not required); in a path or file name only the marker goes, the words after it stay."""
    flat = "".join(ch for ch in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(ch)).replace("_", " ")
    words = norm(flat if question else _FEAT.sub(" ", flat)).split()
    return frozenset(w for w in words if w not in NAME_FILLER and not _YEAR.fullmatch(w))


def small_by_name(folder: dict, words: frozenset[str]) -> bool:
    """A folder of 1 or 2 audio files (under MIN_FILES) that is named for the question: every significant word of it (the
    artist's AND the title's) is in the folder path or in the file names. A single or a two-track EP is a real release this
    small, and the catalogue does not always say so (SMALL_RELEASE_SCORE); the name does. Needs MIN_NAME_WORDS words."""
    if len(words) < MIN_NAME_WORDS or not 1 <= folder["files"] < MIN_FILES:
        return False
    have = name_words(folder["folder"]).union(*(name_words(t["name"]) for t in folder.get("tracks") or ()))
    return words <= have


def keep_folder(folder: dict, small_ok: bool, words: frozenset[str]) -> bool:
    """The minimum-files rule: MIN_FILES audio files, or one when a single / EP in the catalogue fits the question
    (`small_ok`), or fewer than that when the folder is named for the question (`small_by_name`)."""
    return folder["files"] >= (1 if small_ok else MIN_FILES) or small_by_name(folder, words)


class ScoreTimeout(Exception):
    """The scoring time budget ran out in the middle of matching a folder."""


class _Guarded(list):
    """The files of one folder as match_files loops over them: past the deadline the next file raises ScoreTimeout, so the
    budget is a hard bound inside the matching (a heavy folder cannot overrun it by more than one file's work)."""

    def __init__(self, items, deadline: float | None, clock):
        super().__init__(items)
        self._deadline, self._clock = deadline, clock

    def __iter__(self):
        for item in list.__iter__(self):
            if self._deadline is not None and self._clock() > self._deadline:
                raise ScoreTimeout()
            yield item


def match_folder(folder: dict, c: dict, artists: set[str], *, deadline: float | None = None, clock=time.monotonic) -> list:
    """[(file index, track index, tier)] of the folder's files against the candidate's tracklist: one file per track and one
    track per file (match_files keeps a used-set). A multi-disc folder is matched by title and length alone: track numbers
    restart on each disc and match_files has no disc to compare, so they are not used there. Raises ScoreTimeout when
    `clock()` passes `deadline`."""
    multi = len(folder.get("discs") or []) > 1
    files = []
    for t in folder["tracks"]:
        title, number = _file_title(t["name"], artists)
        files.append({"t": title, "n": None if multi else number, "s": t["length"] or 0})
    return match_files(_Guarded(files, deadline, clock), _track_dicts(c["tracks"]), LENGTH_TOLERANCE_S)[1]


def score_folder(folder: dict, candidates: list[dict], artists: set[str], *, deadline: float | None = None,
                 clock=time.monotonic) -> None:
    """Fill matched / total / catalog / candidate / links / unmatched_* of the folder from the candidate (of `candidates`,
    see eligible_candidates; at most MAX_CANDIDATES_SCORED of them, and one with more than LONG_TRACKLIST tracks only for a
    folder of more than LONG_TRACKLIST_MIN_FILES files) whose tracklist explains most of it. Without a usable candidate the
    fields stay None. Raises ScoreTimeout when `clock()` passes `deadline` (nothing is filled in then)."""
    best = None
    for c in candidates[:MAX_CANDIDATES_SCORED]:
        if not c["tracks"] or (len(c["tracks"]) > LONG_TRACKLIST and folder["files"] <= LONG_TRACKLIST_MIN_FILES):
            continue
        links = match_folder(folder, c, artists, deadline=deadline, clock=clock)
        key = (len(links) / len(c["tracks"]), len(links), c["score"])
        if best is None or key > best[0]:
            best = (key, c, links)
    if best is None:
        return
    _, c, links = best
    used_files, used_tracks = {fi for fi, _, _ in links}, {ti for _, ti, _ in links}
    folder.update(matched=len(links), total=len(c["tracks"]), catalog=f"{c['source']}: {c['title']}", candidate=c["idx"],
                  links=[[fi, ti] for fi, ti, _ in links],
                  unmatched_tracks=[t["title"] for i, t in enumerate(c["tracks"]) if i not in used_tracks],
                  unmatched_files=[t["name"] for i, t in enumerate(folder["tracks"]) if i not in used_files])


# ---------------------------------------------------------------- catalogue candidates

def _candidate(source: str, ref: Any, title: Any, artist: Any, year: Any, kind: Any, tracks: list[dict],
               artists: list | None = None) -> dict:
    """`artist` is the credit as one string (for scoring and display); `artists` the credited artists one by one, as the
    catalogue gives them (so "Simon & Garfunkel" is one name, and the first is the one the album is filed under)."""
    return {"source": source, "ref": clean(str(ref), 80), "title": clean(title, 200), "artist": clean(artist, 200),
            "artists": [n for n in (clean(a, 200).strip() for a in (artists or [])) if n],
            "year": clean(str(year), 10) if year else None, "type": clean(kind, 20).lower() or None, "tracks": tracks,
            "score": 0.0}


def _track(title: Any, seconds: Any, number: Any, disc: Any = None) -> dict:
    return {"title": clean(title, 200), "seconds": _int(seconds, 0, 86400), "number": _int(number, 1, 999),
            "disc": _int(disc, 1, 99)}


def candidate_score(c: dict, query: str, artist: str | None, album: str | None) -> float:
    """How well the candidate fits the question, 0..1. With an artist and an album given: title against the album, artist
    against the artist. With free text: the text against "artist title", and the share of the asked words it has."""
    if artist and album:
        a = max(sim(artist, c["artist"]), 0.9 if contains(artist, c["artist"]) else 0.0)
        return round(0.6 * max(sim(album, c["title"]), 0.9 if norm(album) == norm(c["title"]) else 0.0) + 0.4 * a, 3)
    text = f"{c['artist']} {c['title']}"
    asked, have = set(norm(query).split()), set(norm(text).split())
    if not asked or not have:
        return 0.0
    covered, extra = len(asked & have) / len(asked), len(have - asked) / len(have)
    return round(max(sim(query, text), 0.75 * covered + 0.25 * (1 - extra)), 3)


def _status(done: int, wanted: int, errors: list[str]) -> dict:
    """ok (nothing went wrong, even with no hits), partial (some albums could not be read) or error (none could)."""
    if not errors:
        return {"state": "ok", "message": ""}
    return {"state": "partial" if done else "error", "message": (f"{done} of {wanted} read; " if done else "") + errors[-1]}


class Lazy:
    """A client built, and closed, in the thread that uses it (a sqlite connection belongs to the thread that opened it, so
    every worker opens its own): `factory()` runs on first use, `close(client)` when the worker is done."""

    def __init__(self, factory, close=None):
        self.factory, self._close, self.obj = factory, close, None

    def get(self):
        if self.obj is None:
            self.obj = self.factory()
        return self.obj

    def close(self) -> None:
        if self.obj is not None and self._close is not None:
            try:
                self._close(self.obj)
            except Exception:
                pass


def _open(client):
    return client.get() if isinstance(client, Lazy) else client


def _release(client) -> None:
    if isinstance(client, Lazy):
        client.close()


# A source is an adapter: search() -> stub candidates (title, artist, year, type from the search hit; no tracklist yet) and
# fetch(stub) -> the candidate with its tracklist. Both run in the source's own worker thread.

def _ytm_adapter(client, q: str, artist, album):
    def search() -> list[dict]:
        return [_candidate("ytm", h["browseId"], h.get("title"), ", ".join(x["name"] for x in h.get("artists") or []),
                           h.get("year"), h.get("type"), [], [x["name"] for x in h.get("artists") or []])
                for h in client.search_albums(q)[:TOP_PER_SOURCE]]

    def fetch(stub: dict) -> dict:
        a = client.get_album(stub["ref"])
        return _candidate("ytm", a["browseId"], a.get("title"), ", ".join(x["name"] for x in a.get("artists") or []),
                          a.get("year"), a.get("type"), [_track(t.get("title"), t.get("duration_seconds"), t.get("trackNumber"))
                                                         for t in a.get("tracks") or []], [x["name"] for x in a.get("artists") or []])
    return search, fetch


def _musicbrainz_adapter(client, q: str, artist, album):
    def search() -> list[dict]:
        seen: set = set()
        out = []
        for h in client.search_releases(q, artist=artist, album=album):
            key = (norm(h.get("title")), norm(h.get("artist")))
            if key not in seen:
                seen.add(key)
                out.append(_candidate("musicbrainz", h["mbid"], h.get("title"), h.get("artist"), (h.get("date") or "")[:4],
                                      h.get("type"), [], h.get("artists")))
        return out[:TOP_PER_SOURCE]

    def fetch(stub: dict) -> dict:
        tracks = client.release_tracks(stub["ref"])
        return {**stub, "tracks": [_track(t.get("title"), t.get("duration_seconds"), t.get("trackNumber"), t.get("disc"))
                                   for t in tracks]}
    return search, fetch


def _tidal_adapter(client, q: str, artist, album):
    hits: dict[str, Any] = {}

    def search() -> list[dict]:
        out = []
        for r in client.search_albums(q)[:TOP_PER_SOURCE]:
            hits[str(r.tidal_id)] = r
            out.append(_candidate("tidal", r.tidal_id, r.title + (f" ({r.version})" if r.version else ""),
                                  ", ".join(a.name for a in r.artists), (r.release_date or "")[:4], r.type, [],
                                  [a.name for a in r.artists]))
        return out

    def fetch(stub: dict) -> dict:
        r = hits[stub["ref"]]
        tracks = client.release_tracks(r.tidal_id)
        c = {**stub, "tracks": [_track(t.title + (f" ({t.version})" if t.version else ""), t.duration_s, t.number, t.disc)
                                for t in tracks]}
        if tracks:  # what adding the album to the ledger needs (the DTOs as JSON): kept here, never taken from the browser
            c["dto"] = {"release": to_json([r]), "tracks": to_json(list(tracks))}
        return c
    return search, fetch


ADAPTERS = {"tidal": _tidal_adapter, "ytm": _ytm_adapter, "musicbrainz": _musicbrainz_adapter}


def _source_worker(name, client, q, artist, album, min_fit, emit, commands, wall) -> None:
    """One catalogue source in its own thread, with its own client: search, then the tracklists of the best fits (the first
    FIRST_WAVE above `min_fit`), reporting each as it arrives; then it waits for the coordinator, which may ask for one more
    (`more`) or ends it (`stop`). It never raises: what goes wrong is an event."""
    t0 = wall()
    try:
        search, fetch = ADAPTERS[name](_open(client), q, artist, album)
        stubs = search()
        for c in stubs:
            c["score"] = candidate_score(c, q, artist, album)
        stubs.sort(key=lambda c: -c["score"])
        emit(("hits", name, stubs))
        todo = [c for c in stubs if c["score"] >= min_fit]
        tally = {"attempted": 0, "done": 0, "errors": []}

        def take(n: int) -> None:
            for _ in range(n):
                if not todo:
                    return
                stub = todo.pop(0)
                tally["attempted"] += 1
                try:
                    full = fetch(stub)
                    full["score"] = candidate_score(full, q, artist, album)
                    full["fetched"] = True
                    tally["done"] += 1
                    emit(("cand", name, stub["ref"], full))
                except GatePaused:
                    raise
                except Exception as exc:
                    tally["errors"].append(f"{type(exc).__name__}: {clean(exc, 120)}")

        take(FIRST_WAVE)
        emit(("wave", name, _status(tally["done"], tally["attempted"], tally["errors"]), len(todo), wall() - t0))
        while commands.get() != "stop":
            take(1)
            emit(("wave", name, _status(tally["done"], tally["attempted"], tally["errors"]), len(todo), wall() - t0))
    except GatePaused as p:
        emit(("gate", name, p.until.isoformat(timespec="minutes"), wall() - t0))
    except Exception as exc:
        emit(("failed", name, f"{type(exc).__name__}: {clean(exc, 160)}", wall() - t0))
    finally:
        _release(client)


_CJK = re.compile("[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")


def _match_artist(conn, text: str):
    """(the artist's id, its matched norm, the rest of the folded text) for the artist whose norm_name or alias is the longest
    whole-word prefix of `text`; None when none is, or when two artists tie for the longest (a guess is not searched)."""
    q = norm_artist(text or "")
    if not q:
        return None
    names = [(r[0], r[1]) for r in conn.execute("SELECT norm_name, id FROM artist")]
    names += [(r[0], r[1]) for r in conn.execute("SELECT alias_norm, artist_id FROM artist_alias")]
    hits = [(n, i) for n, i in names if n and (q == n or q.startswith(n + " "))]
    if not hits:
        return None
    longest = max(len(n) for n, _ in hits)
    best = {(n, i) for n, i in hits if len(n) == longest}
    if len({i for _, i in best}) != 1:
        return None
    n, i = next(iter(best))
    return i, n, q[len(n):].strip()


def _other_names(conn, artist_id: int, matched: str) -> list[str]:
    """Every other name the ledger has for the artist (its own, then its aliases), the ones in another script than the
    matched one first (a native spelling is what a search for the Latin one cannot find)."""
    row = conn.execute("SELECT name, norm_name FROM artist WHERE id = ?", (artist_id,)).fetchone()
    out: dict[str, str] = {}
    for name in [row["name"]] + [r[0] for r in conn.execute(
            "SELECT alias_norm FROM artist_alias WHERE artist_id = ? ORDER BY alias_norm", (artist_id,))]:
        if norm_artist(name) != matched:
            out.setdefault(norm_artist(name), name)
    native = bool(_CJK.search(matched))
    return sorted(out.values(), key=lambda n: bool(_CJK.search(n)) == native)  # (stable: the others keep their order)


def alt_artist_names(conn, text: str) -> list[str]:
    """The other names the ledger knows for the artist `text` starts with (an artist whose name or alias is a whole-word
    prefix of it, the longest one; none when two tie): "tatsuro yamashita for you" -> ["山下達郎"]. Offline: only reads the
    ledger. [] when there is nobody, or nothing else to call them."""
    found = _match_artist(conn, text)
    return _other_names(conn, found[0], found[1]) if found else []


def alt_search_text(conn, text: str, artist: str | None = None, album: str | None = None) -> str | None:
    """What the one extra Soulseek search is asked: the first alternate name of the artist, then the album part when it is
    known ("山下達郎 for you"), else None. With an `artist` that one is matched and the rest is `album`; else the artist is
    the start of `text` and the rest of it (folded: case and punctuation do not matter to Soulseek) is the album part."""
    if conn is None:
        return None
    if artist:
        found = _match_artist(conn, artist)
        rest = " ".join(x for x in (norm_artist(artist)[len(found[1]):].strip() if found else "", album or "") if x)
    else:
        found = _match_artist(conn, text)
        rest = found[2] if found else ""
    names = _other_names(conn, found[0], found[1]) if found else []
    return f"{names[0]} {rest}".strip() if names else None


def _merge_responses(main, extra) -> list:
    """slskd's responses of both searches as one list: `group_folders` keys a folder on (peer, path) and a file on its name,
    so a folder both searches found is ONE folder (and the files each search saw are all kept)."""
    return [r for part in (main, extra) for r in (part if isinstance(part, list) else [])]


class _AltSearch:
    """The extra Soulseek search, run in a thread of its own while the main one runs. Never raises: a failure is a note."""

    def __init__(self, client, text: str, wall):
        self.text, self.responses, self.note, self.capped = text, [], None, False
        self._wall, self._t0, self.seconds = wall, wall(), None
        self._done = threading.Event()
        threading.Thread(target=self._run, args=(client,), daemon=True).start()

    def _run(self, client) -> None:
        try:
            self.responses = client.search_text(self.text)
            self.capped = bool(getattr(client, "last_search_capped", False))  # (shared with the main search: a cap seen by either marks both)
        except Exception as exc:
            self.note = f"failed: {type(exc).__name__}: {clean(exc, 120)}"
        finally:
            self.seconds = round(self._wall() - self._t0, 2)
            self._done.set()

    def result(self, grace_s: float) -> list:
        if not self._done.wait(grace_s):
            self.note = f"not finished {grace_s:g} s after the main search: its results are left out"
            return []
        return self.responses


def _soulseek_worker(soulseek, text, use_catalog, emit, wall, alt=None) -> None:
    t0 = wall()
    try:
        client = _open(soulseek)
        client._require_vpn()
        extra = _AltSearch(client, alt, wall) if alt else None  # concurrent: the total stays about the slower of the two
        main = (getattr(client, "search_text_fb", None) or client.search_text)(text)
        capped = bool(getattr(client, "last_search_capped", False))
        info_alt = None
        if extra is not None:
            more = extra.result(ALT_GRACE_S)
            capped = capped or extra.capped or (extra.note or "").startswith("not finished")
            info_alt = {"text": alt, "seconds": extra.seconds, "note": extra.note}
            folders = group_folders(_merge_responses(main, more))
        else:
            folders = group_folders(main)
        info = {"state": "ok", "message": None, "found": len(folders), "partial": capped}
        retried = getattr(client, "last_search_fallback", None)
        if retried:
            info["fallback"] = {"text": retried, "note": f"Soulseek had nothing for {text!r}, so it was searched again as {retried!r}"}
        if info_alt:
            info["alt"] = info_alt
        emit(("soulseek", info, folders, wall() - t0))
    except VpnDown as exc:
        emit(("soulseek", {"state": "off", "message": f"Soulseek is off: {clean(exc, 200)}." + (
            " The catalogue was still searched." if use_catalog else "")}, [], wall() - t0))
    except FallbackMiss as exc:
        emit(("soulseek", {"state": "error", "message": f"Soulseek search failed: {clean(exc, 200)}"}, [], wall() - t0))
    except Exception as exc:
        emit(("soulseek", {"state": "error", "message": f"Soulseek search failed: {type(exc).__name__}: {clean(exc, 160)}"},
                           [], wall() - t0))
    finally:
        _release(soulseek)


# ---------------------------------------------------------------- the search

def has_extra_files(f: dict) -> bool:
    """The structure gate (Soularr's): the folder has more audio files than the tracklist it was scored against has tracks
    (bonus tracks, a second edition's extras, loose singles). The tracklist is the one that explained the folder best among
    the editions of the album, so a deluxe folder is exact against the deluxe tracklist. Such a folder is not dropped, only
    ranked below the exact-count ones. Not judged: a folder that was not scored, and a mixed-format folder (its count mixes
    formats, and it is ranked down for that already)."""
    return bool(f["total"]) and len(f.get("extensions") or ()) == 1 and f["files"] > f["total"]


def rank_key(f: dict) -> tuple:
    """Completeness first, then lossless, then exact file count (no extras) before extras, then bit depth, a free upload slot,
    a short queue and speed."""
    done = -1.0 if f["total"] is None else f["matched"] / f["total"] if f["total"] else 0.0
    return (-done, not f["lossless"], has_extra_files(f), -(f["bit_depth"] or 0), not f["free_slot"], f["queue"], -f["speed"])


def _reset(f: dict) -> None:
    f.update(matched=None, total=None, catalog=None, candidate=None, links=[], score_note=None, unmatched_tracks=[],
             unmatched_files=[])


def _score_all(folders: list[dict], eligible: list[dict], names: set[str], text: str, small_ok: bool, clock,
               budget_s: float) -> None:
    """The bounded scoring pass (see the module docstring): the MAX_SCORED likeliest folders by their path, none over
    MAX_FILES_SCORED files, about `budget_s` seconds in all (checked file by file)."""
    words = set(norm(text).split())
    deadline, out_of_time = clock() + budget_s, False
    for i, f in enumerate(sorted(folders, key=lambda f: -prefilter(f, words, small_ok))):  # stable: ties keep slskd's order
        _reset(f)
        if i >= MAX_SCORED:
            f["score_note"] = f"not scored (outside the {MAX_SCORED} likeliest folders)"
        elif f["files"] > MAX_FILES_SCORED:
            f["score_note"] = f"too large to score ({f['files']} files)"
        elif out_of_time or clock() > deadline:
            f["score_note"] = "not scored (time budget used up)"
        else:
            try:
                score_folder(f, eligible, names, deadline=deadline, clock=clock)
            except ScoreTimeout:
                out_of_time = True
                f["score_note"] = "not scored (time budget used up)"


def pin_candidate(result: dict, idx: int, fetch, *, clock=time.monotonic, budget_s: float = SCORE_BUDGET_S) -> dict:
    """Compare every folder of a finished search against ONE catalogue candidate the owner chose (`idx`, its place in
    `result["catalog"]["candidates"]`), whatever its fit to the question was. The search only reads the tracklists of the best
    fits, so the release the owner means can be a stub with no tracklist ("tracklist not fetched"), and a folder of that album
    then matches nothing of the one it was scored against. `fetch(stub)` reads the stub's tracklist (see `ADAPTERS`); a
    candidate that has one already is not fetched again. The candidate is kept (tracks, `fetched`) and offered as an identity
    (`catalog.eligible`), `catalog.pinned` names it, and every folder is scored against it alone. The order of the folders is
    kept: the page and a running download name a folder by its place in the list. Mutates and returns `result`; raises
    ValueError for an idx that is not a candidate or a release that has no tracklist."""
    cat = result.get("catalog") or {}
    cands = cat.get("candidates") or []
    if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(cands):
        raise ValueError("that release is not in this search")
    c = cands[idx]
    if not c["tracks"]:
        full = fetch(c)
        if not full.get("tracks"):
            raise ValueError(f"{c['source']} has no tracklist for '{c['title']}'")
        cands[idx] = c = {**c, **full, "idx": c["idx"], "score": c["score"], "fetched": True}
    cat["eligible"] = sorted({*(cat.get("eligible") or []), c["idx"]})
    cat["pinned"] = c["idx"]
    names = {x for x in [result.get("artist"), c["artist"], *c.get("artists", [])] if x}
    folders = (result.get("soulseek") or {}).get("folders") or []
    _score_all(folders, [c], names, result.get("text") or "", False, clock, budget_s)
    return result


def _explained(folders: list[dict]) -> bool:
    """Some folder is well explained by what was scored: most of its tracklist is there."""
    return any(f["total"] and f["matched"] / f["total"] >= WELL_EXPLAINED for f in folders)


def find_album(query: str, *, artist: str | None = None, album: str | None = None, soulseek=None, tidal=None, ytm=None,
               musicbrainz=None, use_soulseek: bool = True, use_catalog: bool = True, limit: int = MAX_FOLDERS,
               soulseek_problem: str | None = None, clock=time.monotonic, score_budget_s: float = SCORE_BUDGET_S,
               on_update=None, wall=time.monotonic, source_budget_s: float = SOURCE_BUDGET_S, conn=None) -> dict:
    """Search for one album. `soulseek` is a SoulseekFallback (or anything with `_require_vpn()` and `search_text(text)`),
    `tidal` something with `search_albums(text)` and `release_tracks(id)` (TidalCatalog), `ytm` a YtmClient, `musicbrainz` a
    MusicBrainz; any of them may be None (not configured; `soulseek_problem` says why Soulseek is) or a `Lazy` (built in its
    own thread). Soulseek and the catalogues are searched CONCURRENTLY, each in its own thread with its own client, so the
    total is about the slowest source, not the sum; a source that raises or runs past `source_budget_s` (`wall` is the
    injectable real clock) is reported and never holds up or fails the others. From each catalogue source only the
    tracklists of the best fits are fetched (FIRST_WAVE of them above the fit threshold; one more per source only when no
    folder is well explained). Scoring is bounded: the MAX_SCORED best guesses by the folder path, at most MAX_FILES_SCORED
    files per folder, about `score_budget_s` seconds (`clock` is injectable); folders left out are listed with completeness
    unknown and a `score_note`. `on_update(snapshot)` is called, from this thread, as results arrive (Soulseek's folders
    first, scores filled in as tracklists come); the snapshot has the shape of the result plus `progress`. With a ledger `conn`
    and an artist the ledger knows by another name too (a native spelling), ONE extra Soulseek search for that name runs
    alongside the main one and its folders are merged in (`soulseek.alt`, timing `soulseek_alt`); without `conn`, or when
    there is no other name, nothing changes. Returns a plain,
    JSON-ready dict:
      query, artist, album, text (what Soulseek was asked), limit,
      soulseek: {state: ok | off | error | skipped, message, partial (the search hit its time cap), found (folders before the
                 filters), folders: [...]},
      catalog: {candidates, sources, gate_until, eligible}, failed (every source that was asked failed),
      timings: seconds per source, for scoring and in all."""
    artist, album = clean(artist or "", 200).strip() or None, clean(album or "", 200).strip() or None
    query = clean(query or "", 300).strip()
    text = f"{artist} {album}" if artist and album else (query or " ".join(x for x in (artist, album) if x))
    min_fit = ARTIST_ALBUM_MIN_SCORE if artist and album else MIN_CANDIDATE_SCORE
    words = name_words(text, question=True)  # what a 1-2 file folder must carry to pass the minimum-files filter by its name
    started = wall()
    out: dict = {"query": query, "artist": artist, "album": album, "text": text, "limit": limit,
                 "soulseek": {"state": "skipped", "message": "not searched (--no-soulseek)", "partial": False, "found": 0,
                              "folders": []},
                 "catalog": {"candidates": [], "sources": {}, "gate_until": None}, "failed": False}
    sl, timings = out["soulseek"], {}
    events: queue.Queue = queue.Queue()
    folders: list[dict] = []
    stubs: dict[str, dict[str, dict]] = {}   # source -> ref -> candidate (a stub until its tracklist arrives)
    commands: dict[str, queue.Queue] = {}
    status: dict[str, str] = {}              # source (and soulseek) -> waiting | running | done | failed | timed out
    sources = out["catalog"]["sources"]
    threads: list[threading.Thread] = []

    def start(target, *args) -> None:
        t = threading.Thread(target=target, args=args, daemon=True)
        threads.append(t)
        t.start()

    if use_soulseek:
        if soulseek is None:
            sl.update(state="skipped", message="Soulseek is not set up" + (f": {clean(soulseek_problem, 200)}"
                                                                           if soulseek_problem else " on this server"))
        else:
            status["soulseek"] = "running"
            sl["message"] = "searching Soulseek…"  # not "not searched": the first streamed snapshots show this until folders arrive
            alt = alt_search_text(conn, text, artist, album)  # (offline, on the caller's connection: before any thread starts)
            start(_soulseek_worker, soulseek, text, use_catalog, events.put, wall, alt)  # first: it matters most
    if use_catalog:
        for name, client in (("tidal", tidal), ("ytm", ytm), ("musicbrainz", musicbrainz)):
            if client is None:
                sources[name] = {"state": "not configured", "message": ""}
                continue
            status[name] = "running"
            commands[name] = queue.Queue()
            start(_source_worker, name, client, text, artist, album, min_fit, events.put, commands[name], wall)

    def candidates() -> list[dict]:
        cands = [c for per in stubs.values() for c in per.values()]
        order = {n: i for i, n in enumerate(("tidal", "ytm", "musicbrainz"))}
        cands.sort(key=lambda c: (-c["score"], order.get(c["source"], 9)))  # equal fits keep the source order
        for i, c in enumerate(cands):
            c["idx"] = i  # the candidate's place in the list: how a folder, a preview and a "get" name it
        return cands

    def eligible_now(cands: list[dict]) -> list[dict]:
        return eligible_candidates(cands, min_fit)

    def snapshot(final: bool = False) -> dict:
        cands = candidates()
        elig = eligible_now(cands)
        shown = sorted((f for f in folders if keep_folder(f, False, words)), key=rank_key)[:max(1, int(limit))]
        snap = {**out, "soulseek": {**sl, "folders": shown},
                "catalog": {**out["catalog"], "candidates": cands, "eligible": [c["idx"] for c in elig]},
                "progress": {"final": final, "sources": dict(status), "elapsed": round(wall() - started, 2)}}
        return copy.deepcopy(snap)

    def update() -> None:
        if on_update is not None:
            on_update(snapshot())

    scored_spent = 0.0

    def stream_score() -> None:  # intermediate scores for the page: cheap, bounded, thrown away by the final pass
        nonlocal scored_spent
        elig = eligible_now(candidates())
        if not elig or not folders or scored_spent > STREAM_SCORE_BUDGET_S:
            return
        t = wall()
        _score_all([f for f in folders if keep_folder(f, False, words)], elig,
                   {x for x in [artist] + [c["artist"] for c in elig] if x}, text, False, wall, STREAM_SCORE_BUDGET_S - scored_spent)
        scored_spent += wall() - t

    def handle(ev) -> None:
        kind = ev[0]
        if kind != "soulseek" and status.get(ev[1]) == "timed out":
            return  # a source that was given up on: what it says now is ignored
        if kind == "soulseek":
            _, info, found, secs = ev
            sl.update(info)
            folders[:] = found
            for f in folders:
                f["checking"] = True
                f["small_by_name"] = small_by_name(f, words)
            timings["soulseek"] = round(secs, 2)
            if (info.get("alt") or {}).get("seconds") is not None:
                timings["soulseek_alt"] = info["alt"]["seconds"]
            status["soulseek"] = "done" if info["state"] == "ok" else "failed"
        elif kind == "hits":
            _, name, found = ev
            stubs[name] = {c["ref"]: c for c in found}
        elif kind == "cand":
            _, name, ref, full = ev
            stubs.setdefault(name, {})[ref] = full
        elif kind == "wave":
            _, name, st, remaining, secs = ev
            sources[name] = st
            timings[name] = round(secs, 2)
            status[name] = "done" if st["state"] != "error" else "failed"
            waves[name] = remaining
        elif kind == "gate":
            _, name, until, secs = ev
            out["catalog"]["gate_until"] = until
            sources[name] = {"state": "skipped", "message": f"the Tidal gate is paused until {until}"}
            timings[name], status[name] = round(secs, 2), "done"
            waves[name] = 0
        elif kind == "failed":
            _, name, msg, secs = ev
            sources[name] = {"state": "error", "message": msg}
            timings[name], status[name] = round(secs, 2), "failed"
            waves[name] = 0

    waves: dict[str, int] = {}  # source -> tracklists still unfetched above the fit threshold

    def pump(deadline: float) -> None:
        """Handle events until nothing more is expected (every worker of this round has spoken) or the deadline passes: the
        catalogue sources still running then are marked timed out (their late events are ignored). Soulseek has no deadline
        here: its own search cap bounds it."""
        while any(s == "running" for s in status.values()):
            running = [n for n, s in status.items() if s == "running" and n != "soulseek"]
            now = wall()
            if running and now >= deadline:
                for n in running:
                    status[n] = "timed out"
                    sources[n] = {"state": "error", "message": f"no answer after {source_budget_s:g} s"}
                    timings[n] = round(now - started, 2)
                continue
            try:
                ev = events.get(timeout=min(0.25, deadline - now) if running else None)
            except queue.Empty:
                continue
            handle(ev)
            while True:  # coalesce what is already queued, then publish one update
                try:
                    handle(events.get_nowait())
                except queue.Empty:
                    break
            if on_update is not None:
                stream_score()
                for f in folders:
                    f["checking"] = f.get("total") is None and any(s == "running" for s in status.values())
                update()

    pump(started + source_budget_s)
    cands = candidates()
    eligible = eligible_now(cands)
    names = {x for x in [artist] + [c["artist"] for c in eligible] if x}
    small_ok = any(c["type"] in ("single", "ep") and c["score"] >= SMALL_RELEASE_SCORE for c in eligible)
    folders[:] = [f for f in folders if keep_folder(f, small_ok, words)]
    t_score = wall()
    if eligible:
        _score_all(folders, eligible, names, text, small_ok, clock, score_budget_s)
        more = [n for n, left in waves.items() if left and status.get(n) == "done"]
        if more and folders and not _explained(folders) and wall() - started < source_budget_s:
            for n in more:  # no folder is well explained by the first fits: one more tracklist from each source that has one
                status[n] = "running"
                commands[n].put("more")
            pump(started + source_budget_s)
            cands = candidates()
            eligible = eligible_now(cands)
            names = {x for x in [artist] + [c["artist"] for c in eligible] if x}
            small_ok = any(c["type"] in ("single", "ep") and c["score"] >= SMALL_RELEASE_SCORE for c in eligible)
            _score_all(folders, eligible, names, text, small_ok, clock, score_budget_s)
    for q_ in commands.values():
        q_.put("stop")  # (a worker that timed out is still parked or busy: it ends when it gets here)
    closing = wall() + CLOSE_WAIT_S  # let the workers that are fine close their clients (and ledger connections) first
    for t in threads:
        if t.is_alive() and not any(v == "timed out" for v in status.values()):
            t.join(max(0.0, closing - wall()))
    for f in folders:
        f.pop("checking", None)
        f["small_by_name"] = 0 < f["files"] < MIN_FILES and not small_ok  # a catalogue single / EP is the better reason: no note
    folders.sort(key=rank_key)
    sl["folders"] = folders[:max(1, int(limit))]
    out["catalog"]["candidates"] = candidates()
    if use_catalog:
        out["catalog"]["eligible"] = [c["idx"] for c in eligible_now(out["catalog"]["candidates"])]
    for c in out["catalog"]["candidates"]:
        c.setdefault("fetched", bool(c["tracks"]))
    timings["scoring"] = round(wall() - t_score, 2)
    timings["total"] = round(wall() - started, 2)
    out["timings"] = timings
    # failed: something was asked and every source that was asked failed (a search with no hits is not a failure)
    states = ([sl["state"] in ("off", "error")] if use_soulseek and soulseek is not None else []) + [
        v["state"] == "error" for v in sources.values() if v["state"] in ("ok", "partial", "error")]
    out["failed"] = bool(states) and all(states)
    return out


# ---------------------------------------------------------------- text for the command line

def _size(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def quality_label(f: dict) -> str:
    if f["lossless"] and f["bit_depth"]:
        return f"{'/'.join(f['extensions']).upper()} {f['bit_depth']}/{(f['sample_rate'] or 0) / 1000:g}"
    if f["bitrate"]:
        return f"{'/'.join(f['extensions']).upper()} {f['bitrate']}k"
    return "/".join(f["extensions"]).upper()


def format_text(res: dict) -> str:
    """The plain-text report: Soulseek folders first, then the catalogue candidates. Every name was cleaned on the way in."""
    lines = [f"find-album: {res['text']!r}  (search only; nothing is downloaded)"]
    if res.get("cached"):
        lines.append(f"  from {max(1, res['cached']['age_s'] // 60)} minute(s) ago: the same search was kept; search again for fresh results")
    sl = res["soulseek"]
    lines.append("")
    lines.append(f"Soulseek ({sl['state']}): " + (sl["message"] or f"{len(sl['folders'])} folder(s) shown of {sl['found']} found"))
    if sl.get("alt"):
        lines.append(f"  also searched for {sl['alt']['text']!r} (another name of the artist)" + (f": {sl['alt']['note']}" if sl["alt"]["note"] else ""))
    if sl.get("partial"):
        lines.append("  partial results: the Soulseek search hit its time cap before it was complete")
    for i, f in enumerate(sl["folders"], 1):
        done = (f"completeness unknown ({f['score_note'] or 'no catalogue answered'})" if f["total"] is None
                else f"{f['matched']} of {f['total']} tracks")
        slot = "free slot" if f["free_slot"] else f"queue {f['queue']}"
        lines.append(f"{i:>3}. {f['peer']}: {f['folder']}")
        lines.append(f"     {done} · {f['files']} file(s) · {quality_label(f)} · {_size(f['size'])} · {slot} · "
                     f"{f['speed'] // 1024} KiB/s" + (f" · vs {f['catalog']}" if f["catalog"] else "")
                     + (" · small release, matched by name" if f.get("small_by_name") else ""))
        if f["total"] is not None and f["matched"] < f["total"]:
            lines.append("     missing: " + "; ".join(f["unmatched_tracks"][:8]) + (" …" if len(f["unmatched_tracks"]) > 8 else ""))
    cat = res["catalog"]
    lines.append("")
    lines.append("Catalogue: " + (", ".join(f"{k} {v['state']}" + (f" ({v['message']})" if v["message"] else "")
                                           for k, v in cat["sources"].items()) or "not searched"))
    for c in cat["candidates"]:
        lines.append(f"  [{c['source']}] {c['artist']} - {c['title']}" + (f" ({c['year']})" if c["year"] else "")
                     + f"  {len(c['tracks'])} track(s)  fit {c['score']:.2f}")
    if res.get("timings"):
        lines.append("")
        lines.append("timings: " + timings_text(res["timings"]))
    return "\n".join(lines)


def timings_text(t: dict) -> str:
    """Seconds per source, for the end of the output and the page footer: where the time went."""
    order = ("soulseek", "soulseek_alt", "tidal", "ytm", "musicbrainz", "scoring", "total")
    return " · ".join(f"{k} {t[k]:.1f} s" for k in order if k in t)
