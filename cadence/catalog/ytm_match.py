"""Recognises library files the ledger couldn't match (file.match = 'unmatched') by their album on YouTube Music.

`plan` is read-only. It groups the unmatched files by (album artist or else artist, album), asks YouTube Music for the
album (read-only metadata, see sources/ytm.py) and scores how many files each candidate album explains.

`apply` records the YouTube album as a release (`release_source` provider 'ytm') with a track and a recording per YouTube
track, and links the explained files to those recordings as match='fuzzy'. `undo` reverses a batch exactly. Audio files
and Tidal are never touched.

The scoring is the prototype's (ported as is): greedy one-to-one matching in tiers.
  strict   title close (>= 0.85) and length within 3 s
  renamed  same track number, length within 3 s, title sim >= 0.4          (kana vs romaji titles, renamed tracks)
  nodur    file has no length (0 / NULL) and title sim >= 0.95
  loose    title sim >= 0.95, same track number, length within 12 s        (another remaster)
  sequence positional: real track numbers on every file, equal track counts (off by one)
A file is only ever linked through one of these tiers. Albums whose files sit across several YouTube editions are reported
as 'editions' and never applied, and so are 'partial' and 'none' verdicts.

The helpers here never commit, except `apply` / `undo`, which commit once per album (batch event).
"""
from __future__ import annotations

import csv
import difflib
import functools
import json
import math
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cadence.catalog.groups import _remasters, regroup_artist
from cadence.identity.normalize import norm_artist, norm_title, split_title
from cadence.ledger.db import backup as db_backup, log_event
from cadence.sources.ytm import YtmClient, YtmError, YtmUnavailable

TIER_SCORE = {"strict": 0.80, "nodur": 0.70, "renamed": 0.70, "loose": 0.65, "sequence": 0.60}
VARIOUS = {"various artists", "various", "va", "v.a.", "v a", ""}   # "v a" is what norm() makes of "V.A."
SEARCH_LIMIT = 6
BUSY_TIMEOUT_MS = 30_000          # `--execute` waits this long for another writer (a running fetch) before 'locked'
LOCK_RETRIES = 3                  # an album whose transaction hits 'database is locked' is retried this often ...
LOCK_BACKOFF_S = (0.5, 1.0, 2.0)  # ... after these pauses, then reported as an error (rolled back)
APPLY_VERDICTS = ("recognized", "base")
_TYPES = {"album": "album", "ep": "ep", "single": "single"}


# ---------------------------------------------------------------- scoring (the prototype, unchanged)

def norm(s):
    s = unicodedata.normalize("NFKC", s or "").casefold()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)            # (Remastered 2009), [Live], (feat. X)
    s = re.sub(r"\b(feat|ft)\b\.?.*$", " ", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def tn(x):
    """Track number as int: the ledger holds '1', '10', '1/4' (strings)."""
    try:
        return int(str(x).split("/")[0])
    except (TypeError, ValueError):
        return None


def contains(a, b):
    a, b = norm(a), norm(b)
    return len(a) >= 3 and len(b) >= 3 and (a in b or b in a)


# ---------------------------------------------------------------- variants (instrumental, live, remix ...)
# norm() drops bracketed text, so "Song (instrumental)" and "Song" look identical to the scorer. The variant words of the
# raw title are compared as well: a file and a YouTube track / album match only when they carry the same ones. Edition
# words (remaster, deluxe, expanded, bonus, anniversary, version, explicit, a year) are not variants and are ignored.
# The vocabulary is identity/normalize.VARIANT_WORDS plus fetch/fallback._EXTRA_VARIANTS, with plural / tense folded.
_VARIANT_PATTERNS = (
    ("instrumental", r"instrumentals?|inst|off ?vocals?|インスト(?:ゥルメンタル)?|オフボーカル"),
    ("live", r"live|concert|ライブ|ライヴ"),
    ("remix", r"remix(?:es|ed)?|rmx"),
    ("mix", r"mix(?:es)?"),
    ("extended", r"extended"),
    ("edit", r"edit(?:s|ed)?"),
    ("demo", r"demos?"),
    ("acoustic", r"acoustic"),
    ("karaoke", r"karaoke|カラオケ"),
    ("slowed", r"slowed"),
    ("sped up", r"sped(?: up)?|speed(?:ed)? up"),
    ("reverb", r"reverb(?:ed)?"),
    ("nightcore", r"nightcore"),
    ("cover", r"covers?"),
    ("tribute", r"tribute"),
    ("unplugged", r"unplugged"),
    ("session", r"sessions?"),
    ("stripped", r"stripped"),
    ("orchestral", r"orchestral"),
    ("rework", r"rework(?:ed)?"),
    ("bootleg", r"bootleg"),
    ("a cappella", r"a cappella|a capella|acapella"),
    ("piano", r"piano version"),
    ("12inch", r"12 ?inch"),
    ("7inch", r"7 ?inch"),
)
_VARIANT_RES = [(name, re.compile(r"(?<!\w)(?:" + pat + r")(?!\w)")) for name, pat in _VARIANT_PATTERNS]
_NEUTRAL = re.compile(r"(?<!\w)(?:original (?:mix|version)|(?:album|single|mono|stereo) version)(?!\w)")


@functools.lru_cache(maxsize=8192)
def _variant_set(text: str) -> frozenset:
    t = " ".join(re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", text).casefold()).split())
    t = _NEUTRAL.sub(" ", t)
    return frozenset(name for name, rx in _VARIANT_RES if rx.search(t))


def variant_set(text) -> frozenset:
    """The variant words in the raw (unstripped) title: {'instrumental'}, {'slowed', 'reverb'}, frozenset() for none."""
    return _variant_set(text if isinstance(text, str) else "")


def _label(v) -> str:
    return "[" + ", ".join(sorted(v)) + "]"


def match_files(files, yt_tracks, tol=3):
    """Greedy one-to-one matching in tiers: (tier counts, [(file index, track index, tier)])."""
    used = set()
    info = {"strict": 0, "nodur": 0, "renamed": 0, "loose": 0}
    links = []
    for fi, f in enumerate(files):
        fn = tn(f.get("n"))
        fs = f["s"] if f.get("s") else None          # 0 means unknown
        best = None
        for i, t in enumerate(yt_tracks):
            if i in used or variant_set(f["t"]) != variant_set(t.get("title")):
                continue
            d = t.get("duration_seconds")
            ts = sim(f["t"], t.get("title"))
            if contains(f["t"], t.get("title") or ""):
                ts = max(ts, 0.9)
            diff = abs(int(fs) - int(d)) if (fs is not None and d is not None) else None
            same_no = fn is not None and t.get("trackNumber") == fn
            if ts >= 0.85 and diff is not None and diff <= tol:
                cand = (4, ts, i, "strict")
            elif diff is not None and diff <= tol and same_no and ts >= 0.4:
                cand = (3, ts, i, "renamed")
            elif diff is None and ts >= 0.95:
                cand = (2, ts, i, "nodur")
            elif diff is not None and ts >= 0.95 and same_no and diff <= 12:
                cand = (1, ts, i, "loose")
            else:
                continue
            if best is None or cand[:2] > best[:2]:
                best = cand
        if best:
            used.add(best[2])
            info[best[3]] += 1
            links.append((fi, best[2], best[3]))
    return info, links


def score_group(files, yt_tracks, tol=3):
    """(matched, tier counts)."""
    info, _ = match_files(files, yt_tracks, tol)
    return sum(info.values()), info


def sequence_pairs(files, yt_tracks, tol=3):
    """[(file index, track index)] explained by position. Needs real track numbers on every file and equal counts
    (off by at most one); a pair counts when the lengths agree."""
    if not files or abs(len(files) - len(yt_tracks)) > 1 or any(tn(f.get("n")) is None for f in files):
        return []
    fs = sorted(range(len(files)), key=lambda i: (tn(files[i].get("d")) or 1, tn(files[i].get("n"))))
    ts = sorted(range(len(yt_tracks)), key=lambda i: yt_tracks[i].get("trackNumber") or 0)
    out = []
    for fi, ti in zip(fs, ts):
        d = yt_tracks[ti].get("duration_seconds")
        if variant_set(files[fi]["t"]) != variant_set(yt_tracks[ti].get("title")):
            continue
        if d is not None and files[fi]["s"] and abs(int(files[fi]["s"]) - int(d)) <= tol:
            out.append((fi, ti))
    return out


def sequence_match(files, yt_tracks, tol=3):
    return len(sequence_pairs(files, yt_tracks, tol))


def verdict(matched, n_files, n_yt, album_sim):
    cov = matched / float(n_files) if n_files else 0.0
    ycov = matched / float(n_yt) if n_yt else 0.0
    if cov >= 0.8 and (album_sim >= 0.6 or (ycov >= 0.6 and n_yt >= 3)):   # a 1-2 track release needs the title
        return "recognized"
    if ycov >= 0.9 and matched >= 5 and album_sim >= 0.6:
        return "base"          # the standard album is fully there; the rest of the files are bonus discs
    if cov >= 0.4:
        return "partial"
    return "none"


# ---------------------------------------------------------------- proposals

@dataclass
class Proposal:
    artist: str                      # album artist tag, else artist tag
    album: str
    query: str
    file_ids: list[int]
    files: list[dict]                # {id, n, d, t, s}
    artist_id: int | None = None     # ledger artist the files belong to (majority of the files)
    verdict: str = "none"            # recognized | base | partial | none | nohit | error
    mode: str = "title"              # title | sequence | editions
    matched: int = 0
    tiers: dict = field(default_factory=dict)
    album_sim: float = 0.0
    artist_sim: float = 0.0
    browse_id: str | None = None
    yt_title: str | None = None
    yt_year: str | None = None
    yt_type: str | None = None
    yt_tracks: list[dict] = field(default_factory=list)
    links: list[tuple[int, int, str]] = field(default_factory=list)   # (file id, index into yt_tracks, tier)
    error: str | None = None
    variant_note: str | None = None  # the file album and the YouTube album differ in variant words (instrumental, live ...)
    conflict: str | None = None      # another artist already owns / is matched to this YouTube album
    non_latin: bool = False          # the artist's names (tag, ledger, aliases) use a non-Latin script
    tidal_pending: bool = False      # the ledger artist's Tidal catalog is not synced yet (tidal_match = 'pending')
    foreign: list[int] = field(default_factory=list)   # explained files of another ledger artist: never linked

    @property
    def label(self) -> str:
        return f"{self.artist or '(no artist)'} / {self.album}"

    @property
    def sound(self) -> bool:
        """Evidence of the files alone: a verdict that may be applied, a ledger artist, no error, no conflict."""
        return (self.verdict in APPLY_VERDICTS and self.mode in ("title", "sequence") and bool(self.links)
                and self.artist_id is not None and self.browse_id is not None and self.error is None
                and self.conflict is None)

    @property
    def doubt(self) -> str | None:
        """Why a sound proposal is still not applied: the artist does not fit, or too few files vouch for the album."""
        n = len(self.links)
        if self.mode == "sequence" and n < 4:
            return f"only {n} file(s) explained by position (needs 4)"
        if n < 3 and self.album_sim < 0.6:
            return f"{n} file(s) and album title similarity {self.album_sim:.2f}"
        if self.artist_sim >= 0.5:
            return None
        # a name in another script (kana / kanji vs romaji) can differ completely: then the files must vouch for it
        if (n >= 4 and n >= 0.9 * len(self.file_ids) and abs(len(self.yt_tracks) - len(self.file_ids)) <= 1
                and self.non_latin):
            return None
        return f"artist similarity {self.artist_sim:.2f}"

    @property
    def applicable(self) -> bool:
        return self.sound and self.doubt is None

    @property
    def note(self) -> str:
        if self.applicable:
            return "apply"
        if self.error:
            return f"error: {self.error}"
        if self.conflict:
            return f"conflict: {self.conflict}; not applied"
        if self.variant_note:
            return self.variant_note
        if self.sound and self.doubt:
            return f"not applied: {self.doubt}"
        if self.verdict == "nohit":
            return "no YouTube Music album found"
        if self.mode == "editions" and self.verdict in APPLY_VERDICTS:
            return "editions: the files sit across several YouTube editions; reported, not applied"
        if self.verdict in APPLY_VERDICTS and self.artist_id is None:
            return "no ledger artist for these files; not applied"
        return "not applied"


def _seconds(v) -> int:
    return int(math.floor(v + 0.5)) if v else 0      # as SQLite's ROUND; 0 = unknown


_OTHER_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO", "CYRILLIC", "GREEK", "ARABIC", "HEBREW",
                  "THAI", "LAO", "KHMER", "MYANMAR", "TIBETAN", "DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "TAMIL",
                  "TELUGU", "KANNADA", "MALAYALAM", "SINHALA", "GEORGIAN", "ARMENIAN", "ETHIOPIC", "MONGOLIAN", "YI ")


def _non_latin(s) -> bool:
    """Any letter of a script other than Latin (Latin Extended, Vietnamese and fullwidth Latin all count as Latin)."""
    return any(c.isalpha() and unicodedata.name(c, "").startswith(_OTHER_SCRIPTS) for c in (s or ""))


# 4. artist similarity with compound names
_SPLIT = re.compile(r"\s*[,;&/]\s*|\s+(?:and|x|with|feat\.?|ft\.?|featuring)\s+", re.I)


def artist_similarity(mine, theirs) -> float:
    """Best similarity between any of our names (and each part of a compound one: 'A, B', 'A & B', 'A feat. B') and
    any YouTube credit; a name that contains / is contained in a credit counts as at least 0.9 ('Hall' in
    'Daryl Hall & John Oates')."""
    best = 0.0
    for name in mine:
        for part in dict.fromkeys([name, *(x.strip() for x in _SPLIT.split(name or "") if x and x.strip())]):
            for t in theirs:
                s = sim(part, t)
                if contains(part, t or ""):
                    s = max(s, 0.9)
                best = max(best, s)
    return best


def _unmatched_groups(conn: sqlite3.Connection, artist: str | None, album: str | None,
                      held: bool = False) -> list[dict]:
    """Groups of unmatched files that `cadence link` has no open question about; `held`: the ones it does (a
    link_review row), which are left out of every plan."""
    rows = conn.execute(
        "SELECT f.id, f.artist_id, COALESCE(NULLIF(TRIM(f.tag_albumartist), ''), TRIM(f.tag_artist), '') AS artist, "
        "TRIM(f.tag_album) AS album, f.tag_track, f.tag_disc, f.tag_title, f.duration_s FROM file f "
        "WHERE f.match = 'unmatched' AND f.recording_id IS NULL AND f.tag_album IS NOT NULL "
        "AND TRIM(f.tag_album) != '' AND " + ("EXISTS" if held else "NOT EXISTS")
        + " (SELECT 1 FROM link_review lr WHERE lr.file_id = f.id) ORDER BY f.id").fetchall()
    groups: dict[tuple[str, str], dict] = {}
    for r in rows:
        g = groups.setdefault((r["artist"], r["album"]), {"artist": r["artist"], "album": r["album"], "files": [],
                                                           "artist_ids": Counter()})
        g["files"].append({"id": r["id"], "n": r["tag_track"], "d": r["tag_disc"], "t": r["tag_title"] or "",
                           "s": _seconds(r["duration_s"]), "a": r["artist_id"]})
        if r["artist_id"] is not None:
            g["artist_ids"][r["artist_id"]] += 1
    out = []
    for g in sorted(groups.values(), key=lambda g: (g["artist"].casefold(), g["album"].casefold(), g["artist"])):
        ids = g["artist_ids"].most_common()
        g["artist_id"] = min(i for i, n in ids if n == ids[0][1]) if ids else None
        g["names"] = []                      # the ledger artist's name and aliases, to compare with YouTube's
        g["pending"], g["ledger_name"] = False, None
        if g["artist_id"] is not None:
            row = conn.execute("SELECT name, tidal_match FROM artist WHERE id = ?", (g["artist_id"],)).fetchone()
            g["pending"], g["ledger_name"] = row["tidal_match"] == "pending", row["name"]
            g["names"] = [row["name"],
                          *(r[0] for r in conn.execute("SELECT alias_norm FROM artist_alias WHERE artist_id = ? "
                                                       "ORDER BY alias_norm", (g["artist_id"],)))]
        if artist:
            wanted = {norm_artist(g["artist"]), *(norm_artist(n) for n in g["names"])}
            if norm_artist(artist) not in wanted:
                continue
        if album and norm(album) not in norm(g["album"]):
            continue
        out.append(g)
    return out


def _evaluate(files, alb) -> tuple[int, dict, str, list]:
    """(matched, tiers, mode, [(file index, track index, tier)]) for one YouTube album: title tiers, or the
    positional rule when that explains more and covers at least 80% of the files."""
    tracks = alb["tracks"]
    info, links = match_files(files, tracks)
    m = sum(info.values())
    pairs = sequence_pairs(files, tracks)
    if len(pairs) > m and len(pairs) >= 0.8 * len(files):
        return len(pairs), {"sequence": len(pairs)}, "sequence", [(fi, ti, "sequence") for fi, ti in pairs]
    return m, info, "title", links


def _new_proposal(g: dict) -> Proposal:
    files, artist, album = g["files"], g["artist"], g["album"]
    query = album if norm(artist) in VARIOUS else f"{artist} {album}"
    return Proposal(artist, album, query, [f["id"] for f in files], files, g["artist_id"],
                    tidal_pending=g["pending"], non_latin=any(_non_latin(x) for x in (artist, *g["names"])))


def _plan_group(conn: sqlite3.Connection, client: YtmClient, g: dict) -> Proposal:
    """One album's proposal. Whatever goes wrong with this album (bad answer, odd data) is its `error`; only a
    missing ytmusicapi stops the run."""
    p = _new_proposal(g)
    try:
        return _fill(conn, client, g, p)
    except YtmUnavailable:
        raise
    except Exception as exc:
        p = _new_proposal(g)
        p.verdict, p.error = "error", f"{type(exc).__name__}: {str(exc)[:160]}"
        return p


def _fill(conn: sqlite3.Connection, client: YtmClient, g: dict, p: Proposal) -> Proposal:
    files, artist, album, query = g["files"], g["artist"], g["album"], p.query
    try:
        hits = client.search_albums(query, limit=SEARCH_LIMIT)
    except YtmUnavailable:
        raise
    except YtmError as exc:
        p.verdict, p.error = "error", str(exc)
        return p
    if not hits:
        p.verdict = "nohit"
        return p
    best = None
    pool = []
    errors = []
    for h in hits[:SEARCH_LIMIT]:
        try:
            bid = h.get("browseId")
            if not bid:
                continue
            alb = client.get_album(bid)
            tracks = alb.get("tracks") or []
            m, info, mode, links = _evaluate(files, {**alb, "tracks": tracks})
            a_sim = sim(album, alb.get("title"))
            mine, theirs = variant_set(album), variant_set(alb.get("title"))
            note = None
            if mine != theirs:          # an instrumentals album is not the vocal album, a live album not the studio one
                m, info, mode, links = 0, {}, "title", []
                note = f"variant mismatch: file album is {_label(mine)}, YouTube album is {_label(theirs)}"
            names = [x.get("name") for x in (alb.get("artists") or h.get("artists") or [])]
            ar_sim = artist_similarity([artist, *g["names"]], names) \
                if norm(artist) not in VARIOUS else 1.0     # the best of the tag, the ledger name and its aliases
        except YtmUnavailable:
            raise
        except Exception as exc:                            # this candidate is unusable; the others still count
            errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
            continue
        if note is None:
            pool.append((a_sim, tracks))
        cand = {"note": note, "matched": m, "album_sim": a_sim, "tiers": info, "mode": mode, "links": links, "alb": alb,
                "ar_sim": ar_sim, "n_yt": len(tracks), "bid": bid, "type": alb.get("type") or h.get("type")}
        if best is None or (cand["matched"], cand["album_sim"]) > (best["matched"], best["album_sim"]):
            best = cand
    if best is None:
        p.verdict, p.error = "error", "; ".join(errors[:2]) or "no usable album in the search results"
        return p
    alb = best["alb"]
    p.browse_id, p.yt_title, p.yt_year, p.yt_type = best["bid"], alb.get("title"), alb.get("year"), best["type"]
    p.yt_tracks = alb.get("tracks") or []
    p.matched, p.tiers, p.mode, p.album_sim, p.artist_sim = (best["matched"], best["tiers"], best["mode"],
                                                              best["album_sim"], best["ar_sim"])
    p.variant_note = best["note"]
    p.links = [(files[fi]["id"], ti, tier) for fi, ti, tier in best["links"]
               if files[fi]["a"] in (None, g["artist_id"])]
    p.foreign = [files[fi]["id"] for fi, _, _ in best["links"] if files[fi]["a"] not in (None, g["artist_id"])]
    p.verdict = verdict(p.matched, len(files), best["n_yt"], best["album_sim"])
    owner = conn.execute("SELECT r.artist_id, a.name FROM release_source s JOIN release r ON r.id = s.release_id "
                         "JOIN artist a ON a.id = r.artist_id WHERE s.provider = 'ytm' AND s.provider_ref = ?",
                         (p.browse_id,)).fetchone()
    if owner and owner["artist_id"] != p.artist_id:
        p.conflict = f"the ledger already has this YouTube album under {owner['name']}"
    # editions: the files may sit across several YouTube editions of the album (standard + deluxe). Reported only.
    ed = [x for x in pool if x[0] >= 0.6]
    if len(ed) >= 2:
        union = [t for x in ed for t in x[1]]
        mu, infou = score_group(files, union)
        if mu > p.matched:
            a_best = max(x[0] for x in ed)
            p.matched, p.tiers, p.mode, p.album_sim = mu, infou, "editions", a_best
            p.verdict = verdict(mu, len(files), len(union), a_best)
            p.links = []
    return p


def plan(conn: sqlite3.Connection, client: YtmClient, artist: str | None = None, album: str | None = None,
         limit: int | None = None, skip_pending: bool = False) -> list[Proposal]:
    """One Proposal per album of unmatched files (at most `limit`, in artist / album order). Reads the ledger and
    asks `client`; writes nothing (the client may fill `catalog_cache`). A YouTube error becomes that album's
    `error`; a missing ytmusicapi (YtmUnavailable) stops the run. `skip_pending` leaves out the albums of artists whose
    Tidal catalog is not synced yet (before `limit` is counted); `pending_left_out` lists them."""
    groups = _unmatched_groups(conn, artist, album)
    if skip_pending:
        groups = [g for g in groups if not g["pending"]]
    if limit is not None:
        groups = groups[:limit]
    out = [_plan_group(conn, client, g) for g in groups]
    # a YouTube album belongs to one artist: the best fit keeps it (artist similarity, then more files), the others
    # are conflicts. Not the alphabetical first.
    best: dict[str, Proposal] = {}
    for p in out:
        if p.sound and p.doubt is None:
            keep = best.get(p.browse_id)
            if keep is None or (p.artist_sim, len(p.links)) > (keep.artist_sim, len(keep.links)):
                best[p.browse_id] = p
    for p in out:
        keep = best.get(p.browse_id)
        if p.sound and p.doubt is None and keep is not p and keep.artist_id != p.artist_id:
            p.conflict = f"the same YouTube album is already matched to {keep.label}"
    return out


def pending_left_out(conn: sqlite3.Connection, artist: str | None = None, album: str | None = None) -> list[dict]:
    """The albums `plan(skip_pending=True)` leaves out: [{artist (ledger name), tag_artist, album, files}]."""
    return [{"artist": g["ledger_name"], "tag_artist": g["artist"], "album": g["album"], "files": len(g["files"])}
            for g in _unmatched_groups(conn, artist, album) if g["pending"]]


def format_pending(items: list[dict]) -> str:
    per: dict[str, list[int]] = {}
    for it in items:
        c = per.setdefault(it["artist"], [0, 0])
        c[0] += 1
        c[1] += it["files"]
    who = ", ".join(f"{a} ({n} album{'s' * (n != 1)}, {f} file{'s' * (f != 1)})" for a, (n, f) in sorted(per.items()))
    return (f"skipped {len(per)} artist(s) whose Tidal catalog is not synced yet: {who}" if per else
            "skipped no artist whose Tidal catalog is not synced yet")


def review_held(conn: sqlite3.Connection, artist: str | None = None, album: str | None = None) -> int:
    """Unmatched files with an album tag that plan() leaves out because `cadence link` queued them for review."""
    return sum(len(g["files"]) for g in _unmatched_groups(conn, artist, album, held=True))


# ---------------------------------------------------------------- output

def format_proposal(p: Proposal) -> str:
    if p.error or p.verdict == "nohit":
        return f"{'error' if p.error else 'nohit':<10} {p.label}  ({p.note})"
    tiers = " ".join(f"{k} {v}" for k, v in p.tiers.items() if v) or "-"
    yt = f"{p.yt_title} ({p.yt_year or '?'}, {p.yt_type or '?'}, {len(p.yt_tracks)} tracks)"
    tag = p.verdict if p.mode in ("title", "sequence") else f"{p.verdict}*"
    return (f"{tag:<10} {p.label}  ->  {yt}  {p.matched}/{len(p.file_ids)} files  [{tiers}]"
            f"{'  <' + p.mode + '>' if p.mode != 'title' else ''}  {p.note if not p.applicable else '[apply]'}"
            + (f"  (+{len(p.foreign)} explained file(s) skipped: different ledger artist)" if p.foreign else ""))


def summarize(proposals: list[Proposal]) -> dict:
    s = {"albums": len(proposals), "files": sum(len(p.file_ids) for p in proposals), "errors": 0, "editions": 0,
         "apply_albums": 0, "apply_files": 0, "conflicts": 0}
    for v in ("recognized", "base", "partial", "none", "nohit"):
        s[v] = sum(len(p.file_ids) for p in proposals if p.verdict == v and not p.error)
    for p in proposals:
        s["errors"] += p.error is not None
        s["conflicts"] += p.conflict is not None
        s["editions"] += p.mode == "editions" and p.verdict in APPLY_VERDICTS
        if p.applicable:
            s["apply_albums"] += 1
            s["apply_files"] += len(p.links)
    return s


def format_summary(proposals: list[Proposal]) -> str:
    s = summarize(proposals)
    return (f"ytm-match: {s['albums']} album(s), {s['files']} unmatched file(s); files by verdict: "
            f"recognized {s['recognized']}, base {s['base']}, partial {s['partial']}, none {s['none']}, "
            f"no hit {s['nohit']}; {s['editions']} album(s) need several editions (reported, never applied); "
            f"{s['conflicts']} conflict(s); {s['errors']} error(s); apply-able: {s['apply_files']} file(s) in {s['apply_albums']} album(s)")


def write_csv(proposals: list[Proposal], dest: Path, skipped: list[dict] | None = None) -> None:
    with open(dest, "x", newline="", encoding="utf-8") as f:  # never replaces an existing file
        w = csv.writer(f)
        w.writerow(["artist", "album", "query", "verdict", "mode", "yt_title", "yt_year", "yt_type", "browse_id",
                    "files", "matched", "strict", "nodur", "renamed", "loose", "sequence", "album_sim",
                    "artist_sim", "apply", "note", "tidal_pending"])
        for p in proposals:
            w.writerow([p.artist, p.album, p.query, p.verdict, p.mode, p.yt_title or "", p.yt_year or "",
                        p.yt_type or "", p.browse_id or "", len(p.file_ids), p.matched,
                        *(p.tiers.get(k, 0) for k in ("strict", "nodur", "renamed", "loose", "sequence")),
                        round(p.album_sim, 2), round(p.artist_sim, 2), int(p.applicable), p.note,
                        int(p.tidal_pending)])
        for it in skipped or ():     # --skip-pending: one marker row per album left out
            w.writerow([it["tag_artist"], it["album"], "", "skipped", "", "", "", "", "", it["files"], 0, 0, 0, 0, 0, 0,
                        0, 0, 0, "skipped: the artist's Tidal catalog is not synced yet", 1])


# ---------------------------------------------------------------- apply

def make_backup(conn: sqlite3.Connection, folder, now: datetime | None = None, prefix: str = "ytm-match") -> Path:
    """A consistent, integrity-checked copy of the ledger named <prefix>-<UTC time>.db in `folder`. Not a name
    `cadence backup` rotates away. Raises OSError / RuntimeError when it cannot be made."""
    now = now or datetime.now(timezone.utc)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = db_backup(conn, folder / f"{prefix}-{now.strftime('%Y%m%dT%H%M%SZ')}.db")
    check = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        verdict_ = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if verdict_ != "ok":
        raise RuntimeError(f"the backup {path.name} failed its integrity check: {verdict_}")
    return path


def _events(conn: sqlite3.Connection, kind: str) -> list[tuple[int, dict]]:
    out = []
    for r in conn.execute("SELECT id, data_json FROM event_log WHERE kind = ? ORDER BY id", (kind,)):
        try:
            out.append((r["id"], json.loads(r["data_json"] or "{}")))
        except ValueError:
            continue
    return out


def _next_batch(conn: sqlite3.Connection) -> int:
    return max((d.get("batch") or 0 for _, d in _events(conn, "ytm.match")), default=0) + 1


def _numbers(tracks: list[dict]) -> list[int]:
    """Track numbers for the ledger: YouTube's own when they are positive and unique, else the next free one."""
    used: set[int] = set()
    out: list[int | None] = []
    for t in tracks:
        n = t.get("trackNumber")
        n = n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 and n not in used else None
        if n is not None:
            used.add(n)
        out.append(n)
    nxt = max(used, default=0)
    for i, n in enumerate(out):
        if n is None:
            nxt += 1
            out[i] = nxt
    return out  # type: ignore[return-value]


def _release_type(yt_type) -> str:
    return _TYPES.get((yt_type or "").strip().lower(), "other")


class _Conflict(Exception):
    pass


def _apply_one(conn: sqlite3.Connection, p: Proposal, batch: int, now: datetime) -> dict | None:
    """Everything for one album in the caller's transaction. None: no file was still unmatched (nothing written)."""
    src = conn.execute("SELECT release_id FROM release_source WHERE provider = 'ytm' AND provider_ref = ?",
                       (p.browse_id,)).fetchone()
    release_created = src is None
    if release_created:
        # available = 0: this release has no Tidal id and is not something `fetch` / `request` can get
        release_id = conn.execute(
            "INSERT INTO release(artist_id, role, title, norm_title, version, type, release_date, num_tracks, "
            "available) VALUES (?, 'own', ?, ?, NULL, ?, NULL, ?, 0)",   # no date: a ytm release never wins a cluster
            (p.artist_id, p.yt_title, norm_title(p.yt_title or ""), _release_type(p.yt_type),
             len(p.yt_tracks))).lastrowid
        conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, 'ytm', ?)",
                     (release_id, p.browse_id))
    else:
        release_id = src["release_id"]
        owner = conn.execute("SELECT artist_id FROM release WHERE id = ?", (release_id,)).fetchone()[0]
        if owner != p.artist_id:
            raise _Conflict(f"release {release_id} for {p.browse_id} belongs to artist {owner}, not {p.artist_id}")
    artist_id = p.artist_id

    rec_for: dict[int, int] = {}
    new_tracks, new_recs = [], []
    for i, (t, number) in enumerate(zip(p.yt_tracks, _numbers(p.yt_tracks))):
        have = conn.execute("SELECT id, recording_id FROM track WHERE release_id = ? AND disc = 1 AND number = ?",
                            (release_id, number)).fetchone()
        if have:
            rec_for[i] = have["recording_id"]
            continue
        title = t.get("title") or ""
        dur = t.get("duration_seconds")
        rid = conn.execute(   # always a fresh recording: a later Tidal sync merges by its own rules
            "INSERT INTO recording(isrc, artist_id, title, norm_title, version, variant, duration_s) "
            "VALUES (NULL, ?, ?, ?, NULL, ?, ?)",
            (artist_id, title, norm_title(title), split_title(title).variant, dur)).lastrowid
        new_recs.append(rid)
        new_tracks.append(conn.execute(
            "INSERT INTO track(release_id, recording_id, tidal_id, disc, number, title, version, duration_s, "
            "explicit, available) VALUES (?, ?, NULL, 1, ?, ?, NULL, ?, NULL, 0)",
            (release_id, rid, number, title, dur)).lastrowid)
        rec_for[i] = rid

    links, prev, tiers, foreign = [], {}, Counter(), 0
    for fid, ti, tier in p.links:
        row = conn.execute("SELECT match_score, artist_id FROM file WHERE id = ?", (fid,)).fetchone()
        n = conn.execute(
            "UPDATE file SET recording_id = ?, match = 'fuzzy', match_score = ? WHERE id = ? "
            "AND match = 'unmatched' AND recording_id IS NULL AND match != 'manual' "
            "AND (artist_id IS NULL OR artist_id = ?)",
            (rec_for[ti], TIER_SCORE[tier], fid, p.artist_id)).rowcount
        if not n and row is not None and row["artist_id"] not in (None, p.artist_id):
            foreign += 1
        if n:
            links.append([fid, rec_for[ti]])
            prev[str(fid)] = row["match_score"]
            tiers[tier] += 1
    if not links:
        return None
    data = {"batch": batch, "release_id": release_id, "browse_id": p.browse_id, "artist_id": artist_id,
            "release_created": release_created, "yt_year": p.yt_year, "file_ids": [f for f, _ in links],
            "recording_ids": new_recs, "created_track_ids": new_tracks, "links": links, "prev_scores": prev,
            "tiers": dict(tiers), "foreign_skipped": foreign, "at": now.isoformat(timespec="seconds")}
    name = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
    log_event(conn, "ytm.match", name,
              f"YouTube Music match: {len(links)} of {len(p.file_ids)} unmatched file(s) of '{p.label}' linked "
              f"(fuzzy) to '{p.yt_title}' ({p.browse_id}); " + ", ".join(f"{k} {v}" for k, v in tiers.items())
              + (f"; {len(new_tracks)} track(s) recorded" if new_tracks else "; release already known"), data)
    return data


def widen_busy_timeout(conn: sqlite3.Connection, ms: int = BUSY_TIMEOUT_MS) -> int:
    """At least `ms` of SQLite busy wait on this connection (db.connect sets 5 s). Returns the timeout in force."""
    cur = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    if cur < ms:
        conn.execute(f"PRAGMA busy_timeout={int(ms)}")
        return ms
    return cur


def _is_locked(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and any(
        w in str(exc).lower() for w in ("database is locked", "database table is locked", "database is busy"))


def _with_lock_retries(conn: sqlite3.Connection, work, sleep):
    """work() in its own transaction: BEGIN IMMEDIATE (so the write lock is waited for up front, up to the busy
    timeout), the work, COMMIT (a work() that returns None is rolled back instead: nothing to keep). A 'database is locked' error rolls everything back and tries again after a pause,
    LOCK_RETRIES times; any other error, or the last lock error, is raised after the rollback."""
    for attempt in range(LOCK_RETRIES + 1):
        try:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            out = work()
            if out is None:
                conn.rollback()
            else:
                conn.commit()
            return out
        except Exception as exc:
            conn.rollback()
            if not _is_locked(exc) or attempt == LOCK_RETRIES:
                raise
            sleep(LOCK_BACKOFF_S[min(attempt, len(LOCK_BACKOFF_S) - 1)])


def apply(conn: sqlite3.Connection, proposals: list[Proposal], now: datetime | None = None,
          sleep=time.sleep) -> dict:
    """Record the applicable proposals, one transaction per album (a failing album is rolled back alone and listed
    in `errors`), then regroup the touched artists. Never touches a file row that is not still unmatched and
    unlinked. 'editions', 'partial', 'none' and unanswered albums are not applied."""
    now = now or datetime.now(timezone.utc)
    batch = _next_batch(conn)
    res = {"batch": batch, "albums": 0, "files": 0, "releases_created": 0, "releases_reused": 0,
           "tracks_created": 0, "foreign_files": 0, "editions_skipped": [], "stale": [], "conflicts": [], "errors": [], "regroup_error": None}
    touched: set[int] = set()
    for p in proposals:
        if p.mode == "editions" and p.verdict in APPLY_VERDICTS:
            res["editions_skipped"].append(p.label)
            continue
        if not p.applicable:
            continue
        try:
            data = _with_lock_retries(conn, lambda: _apply_one(conn, p, batch, now), sleep)
            if data is None:
                res["stale"].append(p.label)
                continue
        except _Conflict as exc:
            conn.rollback()
            res["conflicts"].append((p.label, str(exc)))
            continue
        except Exception as exc:
            conn.rollback()
            res["errors"].append((p.label, f"{type(exc).__name__}: {str(exc)[:200]}"))
            continue
        res["albums"] += 1
        res["files"] += len(data["file_ids"])
        res["releases_created" if data["release_created"] else "releases_reused"] += 1
        res["tracks_created"] += len(data["created_track_ids"])
        res["foreign_files"] += data["foreign_skipped"]
        touched.add(data["artist_id"])
    res["regroup_error"] = _regroup(conn, touched, sleep)
    return res


def _prefer_tidal_canon(conn: sqlite3.Connection, artist_id: int) -> int:
    """After a regroup: in every cluster that has a member with a Tidal track, the canonical recording is such a member
    (the one the regroup rules pick among them: latest remaster, else earliest release), never a ytm-only twin. Clusters
    without a Tidal member are left as they are. Returns the clusters changed."""
    rows = conn.execute(
        "SELECT rec.id, COALESCE(rec.canon_id, rec.id) AS head, "
        "(SELECT MIN(rel.release_date) FROM track t JOIN release rel ON rel.id = t.release_id "
        " WHERE t.recording_id = rec.id) AS first_date, "
        "EXISTS (SELECT 1 FROM track t WHERE t.recording_id = rec.id AND t.tidal_id IS NOT NULL) AS tidal "
        "FROM recording rec WHERE rec.artist_id = ?", (artist_id,)).fetchall()
    clusters: dict[int, list] = {}
    for r in rows:
        clusters.setdefault(r["head"], []).append(r)
    remasters = _remasters(conn, artist_id)
    changed = 0
    for head, members in clusters.items():
        tidal = [m for m in members if m["tidal"]]
        if not tidal or any(m["id"] == head for m in tidal):
            continue
        rem = [m for m in tidal if m["id"] in remasters]
        pick = max(rem, key=lambda m: (remasters[m["id"]][0] or 0, remasters[m["id"]][1] or "", m["id"])) if rem \
            else min(tidal, key=lambda m: (m["first_date"] or "9999-99-99", m["id"]))
        conn.executemany("UPDATE recording SET canon_id = ? WHERE id = ?", [(pick["id"], m["id"]) for m in members])
        changed += 1
    return changed


def _regroup_artist(conn: sqlite3.Connection, artist_id: int) -> None:
    regroup_artist(conn, artist_id)
    _prefer_tidal_canon(conn, artist_id)


def _regroup(conn: sqlite3.Connection, artist_ids, sleep=time.sleep) -> str | None:
    def work():
        for a in sorted(artist_ids):
            _regroup_artist(conn, a)
        return True
    if not artist_ids:
        return None
    try:
        _with_lock_retries(conn, work, sleep)
    except Exception as exc:
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    return None


# ---------------------------------------------------------------- undo

def _delete_quietly(conn: sqlite3.Connection, sql: str, args: tuple, before: str | None = None) -> bool:
    """`before` (a clean-up) then the DELETE, inside a savepoint; False (and nothing changed) when a foreign key
    still points at the row. Always called inside the caller's transaction."""
    if not conn.in_transaction:   # a SAVEPOINT outside a transaction is one, and its RELEASE would commit
        conn.execute("BEGIN")
    conn.execute("SAVEPOINT ytm_del")
    try:
        if before:
            conn.execute(before, args)
        conn.execute(sql, args)
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK TO ytm_del")
        conn.execute("RELEASE ytm_del")
        return False
    conn.execute("RELEASE ytm_del")
    return True


def _undo_event(conn: sqlite3.Connection, event_id: int, d: dict) -> dict:
    out = {"files": 0, "tracks": 0, "recordings": 0, "releases": 0, "review_rows": 0, "kept": []}
    for fid, rid in d.get("links", []):
        prev = (d.get("prev_scores") or {}).get(str(fid))
        n = conn.execute(
            "UPDATE file SET recording_id = NULL, match = 'unmatched', match_score = ? "
            "WHERE id = ? AND recording_id = ? AND match = 'fuzzy'", (prev, fid, rid)).rowcount
        out["files"] += n
        if n:   # plan() skips files with a review row, so any row on a restored file was queued after the match
            out["review_rows"] += conn.execute("DELETE FROM link_review WHERE file_id = ?", (fid,)).rowcount
    mine = list(d.get("created_track_ids", []))
    for tid in mine:
        row = conn.execute("SELECT recording_id FROM track WHERE id = ?", (tid,)).fetchone()
        if row is None:
            continue
        rid = row["recording_id"]
        in_use = conn.execute("SELECT 1 FROM file WHERE recording_id = ?", (rid,)).fetchone() or conn.execute(
            f"SELECT 1 FROM track WHERE recording_id = ? AND id NOT IN ({','.join('?' * len(mine))})",
            (rid, *mine)).fetchone()
        if in_use:
            out["kept"].append(f"track {tid} (its recording {rid} is still used)")
            continue
        conn.execute("DELETE FROM track WHERE id = ?", (tid,))
        out["tracks"] += 1
        if rid in d.get("recording_ids", []):   # a recording another one names as canonical is let go of first
            if _delete_quietly(conn, "DELETE FROM recording WHERE id = ?", (rid,),
                               before="UPDATE recording SET canon_id = NULL WHERE canon_id = ?"):
                out["recordings"] += 1
            else:
                out["kept"].append(f"recording {rid} (still referenced)")
    rel = d.get("release_id")
    if d.get("release_created") and rel is not None \
            and not conn.execute("SELECT 1 FROM track WHERE release_id = ?", (rel,)).fetchone():
        if _delete_quietly(conn, "DELETE FROM release WHERE id = ?", (rel,)):   # cascades release_source
            out["releases"] += 1
        else:
            out["kept"].append(f"release {rel} (still referenced)")
    name = conn.execute("SELECT name FROM artist WHERE id = ?", (d.get("artist_id"),)).fetchone()
    log_event(conn, "ytm.undo", name[0] if name else None,
              f"Undid YouTube Music match event {event_id} (batch {d.get('batch')}): {out['files']} file(s) back to "
              f"unmatched, {out['tracks']} track(s), {out['recordings']} recording(s), {out['releases']} release(s) "
              "removed", {"batch": d.get("batch"), "match_event_id": event_id, "release_id": rel,
                          **{k: v for k, v in out.items() if k != "kept"}})
    return out


def undo(conn: sqlite3.Connection, batch_id: int | None = None, dry_run: bool = False) -> dict:
    """Reverse the 'ytm.match' events of one batch (all not-yet-undone ones without `batch_id`), newest first: files go
    back to unmatched only while they still point at the recording this run gave them and are 'fuzzy'; the batch's
    tracks, recordings and release are deleted only when nothing else uses them. `dry_run` does all of it and rolls it
    back, so the counts are exact and nothing is written."""
    done = {d.get("match_event_id") for _, d in _events(conn, "ytm.undo")}
    todo = [(i, d) for i, d in _events(conn, "ytm.match")
            if i not in done and (batch_id is None or d.get("batch") == batch_id)]
    res = {"events": len(todo), "batches": sorted({d.get("batch") for _, d in todo}), "files": 0, "tracks": 0,
           "recordings": 0, "releases": 0, "review_rows": 0, "kept": [], "errors": [], "regroup_error": None, "dry_run": dry_run}
    touched: set[int] = set()
    if dry_run and not conn.in_transaction:
        conn.execute("BEGIN")        # everything a dry run does stays inside one transaction that is rolled back
    for i, d in reversed(todo):
        try:
            out = _undo_event(conn, i, d)
            if not dry_run:
                conn.commit()
        except Exception as exc:
            conn.rollback()
            res["errors"].append((i, f"{type(exc).__name__}: {str(exc)[:200]}"))
            continue
        for k in ("files", "tracks", "recordings", "releases", "review_rows"):
            res[k] += out[k]
        res["kept"] += out["kept"]
        if d.get("artist_id") is not None:
            touched.add(d["artist_id"])
    if dry_run:
        for a in sorted(touched):
            _regroup_artist(conn, a)
        conn.rollback()
    else:
        res["regroup_error"] = _regroup(conn, touched)
    return res
