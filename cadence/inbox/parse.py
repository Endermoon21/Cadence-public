"""Turns a spoken or typed request ("get the new Will Paquin album") into a fetch scope.

It's deterministic on purpose. The artist has to be one the ledger knows (by name or alias), and the album has to be one of
that artist's releases in the ledger. Anything it can't pin down is an error with a reason, never a guess. The scope it
returns is only ever planned as a dry run, and fetching needs your approval of that plan.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from cadence.identity.normalize import fold, norm_title

_LEAD = re.compile(r"^(?:hey |ok |okay )?(?:cadence )?(?:please |can you |could you |would you )*"
                   r"(?:get|grab|download|fetch|add|find|queue)(?: me| us)?(?: please)? ")
_LATEST = re.compile(r"^(?:the )?(?:new|newest|latest|most recent)\b")
_KIND = r"(?:album|record|lp|ep|single|release|songs?|tracks?|music)"
_REST = re.compile(r"^(?:the )?(?:rest of|missing (?:songs|tracks) (?:by|from|of)|gaps in)\b")
_ALL = re.compile(r"^(?:everything|all|the whole discography|the discography|discography|all the music)"
                  r"(?: (?:by|from|of))?\b")


class RequestError(ValueError):
    """The request could not be pinned to an artist (and album) in the ledger; the message says why."""


@dataclass(frozen=True)
class Intent:
    artist_id: int
    artist: str
    scope: str  # 'release' (one release), 'partial' (fill in releases already owned), 'all'
    release_id: int | None = None
    release: str | None = None
    via: str | None = None  # set when the local model read the request (shown to the owner before approval)

    def label(self) -> str:
        if self.scope == "release":
            return f"{self.release} by {self.artist}"
        return f"everything missing by {self.artist}" if self.scope == "all" else \
            f"the missing tracks of {self.artist}'s releases you already own some of"


def _artists(conn: sqlite3.Connection) -> list[tuple[str, int, str]]:
    """(folded name, artist id, display name), longest first, aliases included; only artists matched to Tidal."""
    rows = [(r["norm_name"], r["id"], r["name"]) for r in conn.execute(
        "SELECT id, name, norm_name FROM artist WHERE tidal_match IN ('auto', 'manual')")]
    rows += [(r["alias_norm"], r["id"], r["name"]) for r in conn.execute(
        "SELECT a.alias_norm, ar.id, ar.name FROM artist_alias a JOIN artist ar ON ar.id = a.artist_id "
        "WHERE ar.tidal_match IN ('auto', 'manual')")]
    return sorted({(n, i, name) for n, i, name in rows if n}, key=lambda r: -len(r[0]))


def _find_artist(conn, text: str) -> tuple[int, str, str, str]:
    """(artist id, display name, text before the name, text after it): the longest ledger artist named as whole words."""
    padded = f" {text} "
    for norm, aid, name in _artists(conn):
        for form in {norm, f"the {norm}"}:
            i = padded.find(f" {form} ")
            if i >= 0:
                return aid, name, padded[:i].strip(), padded[i + len(form) + 2:].strip()
    raise RequestError("no artist in the ledger is named in the request (sync-catalog the artist first, or add an "
                       "alias)")


def _releases(conn, artist_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, title, version, type, release_date FROM release WHERE artist_id = ? AND role = 'own' "
                        "AND hidden_reason IS NULL AND available IS NOT 0", (artist_id,)).fetchall()


def _latest(conn, artist_id: int, kind: str | None) -> sqlite3.Row:
    types = {"album": ("album",), "record": ("album",), "lp": ("album",), "ep": ("ep",), "single": ("single",)}
    want = types.get(kind or "", ("album", "ep"))
    rows = [r for r in _releases(conn, artist_id) if r["type"] in want and r["release_date"]]
    if not rows:
        raise RequestError(f"the ledger has no dated {'/'.join(want)} for this artist (run sync-catalog for them)")
    return max(rows, key=lambda r: (r["release_date"], r["type"] == "album", r["id"]))


def _named(conn, artist_id: int, title: str) -> sqlite3.Row:
    want = norm_title(title)
    hits = [r for r in _releases(conn, artist_id) if norm_title(r["title"]) == want]
    if not hits:
        raise RequestError(f"no release called '{title}' by this artist in the ledger")
    return max(hits, key=lambda r: (r["type"] == "album", r["release_date"] or "", r["id"]))  # latest edition


def parse_request(conn: sqlite3.Connection, text: str) -> Intent:
    t = fold(re.sub(r"['’]s\b", " s", text))  # keep the possessive apart: "Paquin's" -> "paquin s"
    t = _LEAD.sub("", t + " ").strip()
    if not t:
        raise RequestError("the request is empty")
    aid, name, before, after = _find_artist(conn, t)
    raw_before, before = before, re.sub(r"\b(?:by|from|of)$", "", before).strip()
    after_kind = re.match(rf"^(?:s )?({_KIND})\b", after)  # "will paquin's new album" folds to "will paquin s ..."
    if _ALL.match(raw_before):
        return Intent(aid, name, "all")
    if _REST.match(raw_before):
        return Intent(aid, name, "partial")
    if _LATEST.match(before) or re.match(rf"^(?:s )?(?:new|newest|latest)(?: ({_KIND}))?\b", after):
        kind = re.search(rf"\b({_KIND})\b", before + " " + after)
        r = _latest(conn, aid, kind.group(1) if kind else None)
        return Intent(aid, name, "release", r["id"], r["title"])
    title = before if before else re.sub(r"^(?:s )?", "", after)  # "<album> by <artist>" or "<artist>'s <album>"
    title = re.sub(rf"^(?:the )?{_KIND} ", "", re.sub(rf" {_KIND}$", "", title)).strip()
    if not title or (after_kind and not before):
        raise RequestError(f"which release by {name}? Say 'the new {name} album', '<album> by {name}' or "
                           f"'the rest of {name}'")
    r = _named(conn, aid, title)
    return Intent(aid, name, "release", r["id"], r["title"])
