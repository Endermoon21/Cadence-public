"""Adds an artist to the ledger from a Tidal search (phase 1 of docs/ADD_FROM_INDEXERS_PLAN.md).

Tidal is the only indexer that can create an artist. `search` lists Tidal's matches, and `add_artist` puts the one you
chose in the ledger with a trusted Tidal id (`tidal_match = 'manual'`) and syncs its catalogue. Adding only writes the
ledger. Nothing gets downloaded.

Soulseek and OrpheusDL only supply files for releases the ledger already knows. So for them there's just a status
(`source_status`): ready, or why not.

Everything Tidal returns is untrusted text, so whoever calls this has to escape it (the /add page builds its DOM with
textContent).
"""
from __future__ import annotations

import os
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from cadence.catalog.groups import regroup_artist
from cadence.catalog.sync import _is_not_found, _upsert_recording, _upsert_track, sync_artist
from cadence.identity.normalize import norm_artist
from cadence.ledger.db import log_event
from cadence.sources.base import CatalogSource

MAX_QUERY = 100  # characters of a search
MAX_RESULTS = 10  # Tidal artists shown for one search
MAX_NAME = 200  # characters of an artist name Tidal gives (longer is cut, never stored whole)
MAX_TIDAL_ID = 2**63 - 1  # what SQLite can hold; a larger id is no Tidal id


class AddError(Exception):
    """A refusal with a message for the owner (a duplicate, an empty query, a name clash)."""


@dataclass(frozen=True)
class Match:
    tidal_id: int
    name: str
    artist_id: int | None  # the ledger artist that already has this Tidal id, if any
    needs_sync: bool = False  # that artist has no releases (a sync was paused or failed): Add can finish it


def clean_query(q) -> str:
    if not isinstance(q, str):
        raise AddError("type an artist name")
    q = " ".join(q.split())
    if not q:
        raise AddError("type an artist name")
    if len(q) > MAX_QUERY:
        raise AddError(f"at most {MAX_QUERY} characters")
    return q


def clean_name(name) -> str:
    """A Tidal name as one line of text: spaces collapsed, no control characters, line separators, bidi overrides,
    other invisible format characters, private-use or unassigned characters (the zero-width joiners some scripts need
    stay), cut to MAX_NAME."""
    name = " ".join(str(name).split())
    keep = (ch for ch in name
            if ch in "\u200c\u200d" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
    return "".join(keep)[:MAX_NAME].strip()


def search(conn: sqlite3.Connection, catalog: CatalogSource, q) -> list[Match]:
    """Tidal's artists for q (at most MAX_RESULTS), each with the ledger artist it already is, if any. One gated call
    (or none: the catalogue cache keeps a search for a week)."""
    q = clean_query(q)
    out, seen = [], set()
    for ref in catalog.search_artists(q):
        if (not isinstance(ref.id, int) or not 0 < ref.id <= MAX_TIDAL_ID or ref.id in seen
                or not isinstance(ref.name, str)):
            continue
        name = clean_name(ref.name)
        if not name or not norm_artist(name):
            continue
        seen.add(ref.id)
        row = conn.execute("SELECT id FROM artist WHERE tidal_id = ?", (ref.id,)).fetchone()
        bare = bool(row) and not _has_releases(conn, row["id"])
        out.append(Match(ref.id, name, row["id"] if row else None, bare))
        if len(out) == MAX_RESULTS:
            break
    return out


def _has_releases(conn: sqlite3.Connection, artist_id: int) -> bool:
    return conn.execute("SELECT 1 FROM release WHERE artist_id = ? LIMIT 1", (artist_id,)).fetchone() is not None


def add_artist(conn: sqlite3.Connection, tidal_id: int, name: str) -> tuple[int, str]:
    """Put the chosen Tidal artist in the ledger (no catalogue yet; see `sync_added`). Returns (artist id, what was
    done: "added", "pinned", or "resumed").

    - A Tidal id already in the ledger is refused, unless that artist has no releases at all (a sync that was paused
      or failed after the artist was committed): then it is "resumed", the same artist, for `sync_added` to finish.
    - An artist of the same name already in the ledger without a trusted Tidal id (pending, none or ambiguous, for
      example from the legacy import) is pinned to this id, as `cadence artist set-tidal` would: that is the owner
      choosing its match. One with a trusted, different id is refused (the ledger keeps one artist per name)."""
    if not isinstance(tidal_id, int) or isinstance(tidal_id, bool) or not 0 < tidal_id <= MAX_TIDAL_ID:
        raise AddError("not a Tidal artist id")
    name = clean_name(name)
    norm = norm_artist(name)
    if not norm:
        raise AddError("that artist has no usable name")
    if row := conn.execute("SELECT id, name FROM artist WHERE tidal_id = ?", (tidal_id,)).fetchone():
        if not _has_releases(conn, row["id"]):
            return row["id"], "resumed"
        raise AddError(f"already in the ledger as {row['name']}")
    same = conn.execute("SELECT * FROM artist WHERE norm_name = ?", (norm,)).fetchone()
    if same is not None:
        if same["tidal_match"] in ("auto", "manual") and same["tidal_id"] is not None:
            raise AddError(f"{same['name']} is already in the ledger with another Tidal artist "
                           f"({same['tidal_id']}); change it with `cadence artist set-tidal`")
        conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = 'manual', tidal_candidates = NULL WHERE id = ?",
                     (tidal_id, same["id"]))
        log_event(conn, "artist.add", same["name"],
                  f"'{same['name']}' (already in the ledger, {same['tidal_match']}) pinned to Tidal artist {tidal_id} "
                  "from the Add page", {"tidal_id": tidal_id, "artist_id": same["id"], "pinned": True})
        conn.commit()
        return same["id"], "pinned"
    cur = conn.execute("INSERT INTO artist(name, norm_name, tidal_id, tidal_match) VALUES (?, ?, ?, 'manual')",
                       (name, norm, tidal_id))
    log_event(conn, "artist.add", name, f"Added '{name}' (Tidal artist {tidal_id}) from the Add page",
              {"tidal_id": tidal_id, "artist_id": cur.lastrowid})
    conn.commit()
    return cur.lastrowid, "added"


def pin(conn: sqlite3.Connection, artist_id: int, tidal_id: int, name: str) -> str:
    """The owner chose which Tidal artist one of theirs is (the artist page's "Which artist?"), whatever Tidal spells the
    name like. "pinned", or "resumed" when it was that one already and only its releases are missing. An artist whose match
    is trusted and different is left alone, and so is a Tidal artist that another one here already is."""
    if not isinstance(tidal_id, int) or isinstance(tidal_id, bool) or not 0 < tidal_id <= MAX_TIDAL_ID:
        raise AddError("not a Tidal artist id")
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None:
        raise AddError("no such artist")
    trusted = row["tidal_match"] in ("auto", "manual") and row["tidal_id"] is not None
    if trusted and row["tidal_id"] == tidal_id:
        if _has_releases(conn, artist_id):
            raise AddError(f"{row['name']} already has their albums here")
        return "resumed"
    if trusted:
        raise AddError(f"{row['name']} is already another Tidal artist ({row['tidal_id']}); change it with `cadence artist set-tidal`")
    if other := conn.execute("SELECT name FROM artist WHERE tidal_id = ? AND id != ?", (tidal_id, artist_id)).fetchone():
        raise AddError(f"that one is already in your library as {other['name']}")
    conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = 'manual', tidal_candidates = NULL WHERE id = ?", (tidal_id, artist_id))
    log_event(conn, "artist.add", row["name"], f"'{row['name']}' ({row['tidal_match']}) pinned to Tidal artist {tidal_id} ({clean_name(name)}) "
              "from the artist page", {"tidal_id": tidal_id, "artist_id": artist_id, "pinned": True})
    conn.commit()
    return "pinned"


def sync_added(conn: sqlite3.Connection, catalog: CatalogSource, artist_id: int) -> dict:
    """The catalogue sync of an added artist: sync_catalog's own `sync_artist` (fetch first, one commit). A GatePaused
    or BudgetExceeded propagates and leaves the artist without a catalogue; the next `sync-catalog` picks it up."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or row["tidal_id"] is None:
        raise AddError("that artist is not in the ledger with a Tidal id")
    return sync_artist(conn, catalog, row)


def look_again(conn: sqlite3.Connection, catalog: CatalogSource, release_id: int, fresh: bool = False) -> int:
    """Ask Tidal once more for the track list of one release that came without (a 404 at the time, or announced before its
    songs were). One gated call, never from the cache. Returns how many songs it has now; 0 when Tidal still has none.
    `fresh`: ask even when there is a track list (on its release day: songs were added, or can be played now)."""
    rel = conn.execute("SELECT r.id, r.title, r.artist_id, a.name FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.id = ?",
                       (release_id,)).fetchone()
    if rel is None:
        raise AddError("no such album")
    have = conn.execute("SELECT COUNT(*) FROM track WHERE release_id = ?", (release_id,)).fetchone()[0]
    if have and not fresh:
        return have
    ref = conn.execute("SELECT provider_ref FROM release_source WHERE release_id = ? AND provider = 'tidal'", (release_id,)).fetchone()
    if ref is None:
        raise AddError("Tidal does not have this album, so Cadence cannot look up its songs")
    catalog.use_cache = False
    try:
        tracks = catalog.release_tracks(int(ref["provider_ref"]))
    except Exception as exc:
        if not _is_not_found(exc):
            raise
        tracks = []
    stats = {"recordings_new": 0}
    for t in tracks:
        _upsert_track(conn, release_id, _upsert_recording(conn, rel["artist_id"], t, stats), t)
    if tracks:
        if fresh:                                 # what was announced may not be what came out
            conn.execute("UPDATE release SET num_tracks = ? WHERE id = ?", (len(tracks), release_id))
        regroup_artist(conn, rel["artist_id"])
    log_event(conn, "catalog.look_again", rel["name"], f"Looked for the track list of '{rel['title']}' again: {len(tracks)} track(s)",
              {"release_id": release_id, "tracks": len(tracks)})
    conn.commit()
    return max(have, len(tracks))


def releases(conn: sqlite3.Connection, artist_id: int) -> list[dict]:
    """The artist's own releases with how many of their tracks are owned (what "find files" will start from)."""
    rows = conn.execute(
        "SELECT rel.id, rel.title, rel.type, rel.release_date, "
        "(SELECT COUNT(*) FROM track t WHERE t.release_id = rel.id) AS tracks, "
        "(SELECT COUNT(*) FROM track t JOIN recording rc ON rc.id = t.recording_id WHERE t.release_id = rel.id AND "
        " EXISTS (SELECT 1 FROM file f JOIN recording r2 ON r2.id = f.recording_id "
        "         WHERE COALESCE(r2.canon_id, r2.id) = COALESCE(rc.canon_id, rc.id))) AS owned "
        "FROM release rel WHERE rel.artist_id = ? AND rel.role = 'own' AND rel.hidden_reason IS NULL "
        "ORDER BY rel.release_date DESC, rel.id", (artist_id,)).fetchall()
    return [dict(r) for r in rows]


# ---- Soulseek and OrpheusDL: ready, or why not ------------------------------------------------------------------

def source_status(env=os.environ, *, fallbacks_from_env=None) -> list[dict]:
    """[{"source", "label", "state": ready | not_set_up | not_ready, "reason"}] for Soulseek and OrpheusDL.

    Uses each fallback's own `check()` (the Soulseek one asks gluetun whether the VPN runs and whether slskd answers,
    with timeouts). Reasons name variables, never their values."""
    if fallbacks_from_env is None:
        from cadence.fetch.fallback import fallbacks_from_env
    out = []
    for name, label in (("soulseek", "Soulseek"), ("orpheus", "OrpheusDL")):
        fbs, err = fallbacks_from_env([name], env)
        if err:
            out.append({"source": name, "label": label, "state": "not_set_up", "reason": err})
            continue
        fb = fbs[0]
        try:
            problem = fb.check()
        except Exception as exc:  # a check must never break the page
            problem = f"check failed ({type(exc).__name__})"
        if problem is None and getattr(fb, "disabled", None):
            problem = fb.disabled  # Soulseek: the VPN is down, so it stays off
        if problem is None and name == "orpheus" and not _orpheus_module(fb):
            problem = f"installed, no module '{fb.module}' (put it in modules/ of CADENCE_ORPHEUS_DIR)"
        out.append({"source": name, "label": label, "state": "not_ready" if problem else "ready",
                    "reason": problem or "ready"})
    return out


def _orpheus_module(fb) -> bool:
    return (Path(fb.dir) / "modules" / fb.module).is_dir()


def to_json(matches: list[Match]) -> list[dict]:
    return [{"tidal_id": m.tidal_id, "name": m.name, "artist_id": m.artist_id,
             **({"needs_sync": True} if m.needs_sync else {})} for m in matches]

