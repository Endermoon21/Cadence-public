"""An artist's ids on every platform (Tidal, YouTube Music and MusicBrainz), recorded when you add the artist.

This fixes a real problem. An artist created from an album that one platform listed (a YouTube Music album, a Tidal
release) used to only have that platform's id. So Tidal-only commands skipped it for good (Led Zeppelin), and the other
catalogues were never joined up.

`match_platforms` asks the platforms the artist still lacks, after the add is committed. It never writes a guess:

  * Tidal: an artist with the exact name that has an album the ledger holds. A namesake with none isn't this artist
    ('ambiguous'). It only does this for an artist this add CREATED that has no trusted Tidal id (an existing 'none' can
    be your own choice).
  * YouTube Music: discography.ytm_pin (exact name), only accepted with a shared album (otherwise 'ambiguous').
  * MusicBrainz: artistid.identify (the name or an alias IS exactly the name, and two exact artists means ambiguous).

Every step fails soft. If the gate is paused or a provider is down, you get a warning, the artist stays as it is, and a
later run (`cadence artist match`) can finish it. Each step commits by itself. Text from providers is untrusted, so it's
only ever stored.
"""
from __future__ import annotations

import json
import sqlite3

from cadence.catalog import artistid, discography
from cadence.identity.normalize import norm_artist
from cadence.ledger.db import log_event


def _own_bases(conn: sqlite3.Connection, artist_id: int) -> set[str]:
    return {h.base for h in discography.ledger_haves(conn, artist_id) if h.role == "own" and not h.hidden and h.base}


MAX_TIDAL_CANDIDATES = 4  # exact-name Tidal artists whose catalogue is read to tell them apart (one gated call each)


def tidal_evidence(conn: sqlite3.Connection, tidal, row) -> tuple[str, int | None, list[dict]]:
    """(state, Tidal id, candidates) for a ledger artist with no trusted Tidal id: exact-name Tidal artists, told apart by
    how many of the ledger's own album titles each has (`discography.base_title`). 'auto' only when exactly one exact-name
    artist has an album the ledger holds (a bare name is not proof: a namesake with none of our albums is another act);
    'ambiguous' when several do, or when exact-name artists exist but none can be shown to be this one; 'none' when no
    artist has exactly this name. Reads only (gated Tidal calls)."""
    exact = [r for r in tidal.search_artists(row["name"]) if norm_artist(r.name) == row["norm_name"]][:MAX_TIDAL_CANDIDATES]
    if not exact:
        return "none", None, []
    bases = _own_bases(conn, row["id"])
    cands = []
    for ref in exact:
        shared = len({discography.base_title(r.title) for r in tidal.artist_releases(ref.id)} & bases) if bases else 0
        cands.append({"id": ref.id, "name": ref.name, "overlap": shared})
    proven = [c for c in cands if c["overlap"] > 0]
    if len(proven) == 1:
        taken = conn.execute("SELECT 1 FROM artist WHERE tidal_id = ? AND id != ?", (proven[0]["id"], row["id"])).fetchone()
        return ("ambiguous", None, cands) if taken else ("auto", proven[0]["id"], cands)
    return "ambiguous", None, cands


def match_tidal(conn: sqlite3.Connection, tidal, artist_id: int) -> str | None:
    """Look the artist up on Tidal (tidal_evidence) and record the outcome; the warning says what came of it (None when it
    is matched). Only an artist with no trusted Tidal id is asked about."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or (row["tidal_id"] is not None and row["tidal_match"] in ("auto", "manual")):
        return None
    try:
        state, tid, cands = tidal_evidence(conn, tidal, row)
    except Exception as exc:
        conn.rollback()
        return (f"Tidal could not be asked who {row['name']} is ({type(exc).__name__}): the artist is filed without a "
                "Tidal id; `cadence artist match` can try again")
    conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = ?, tidal_candidates = ? WHERE id = ?",
                 (tid, state, json.dumps([{"id": c["id"], "name": c["name"]} for c in cands]) if cands else None, artist_id))
    log_event(conn, "artist.resolve", row["name"],
              f"Tidal artist search for '{row['name']}': {len(cands)} exact name match(es) -> {state}"
              + (f" (tidal id {tid})" if tid is not None else ""), {"state": state, "tidal_id": tid, "candidates": cands})
    conn.commit()
    if state == "auto":
        return None
    return (f"Tidal has {len(cands)} artist(s) named {row['name']} but none can be shown to be this one (no shared album): "
            "choose with `cadence artist set-tidal`" if state == "ambiguous" else f"Tidal has no artist named {row['name']}")


def ytm_evidence(conn: sqlite3.Connection, ytm, row) -> "discography.Pin":
    """discography.ytm_pin for the artist, but a bare exact name is not accepted: with no album shared with the ledger the
    pin is 'ambiguous' (ytm_pin itself allows a lone namesake when the ledger holds fewer than MIN_OVERLAP albums)."""
    pin = discography.ytm_pin(ytm, row, _own_bases(conn, row["id"]))
    if pin.state == "ok" and pin.how == "search" and not pin.overlap:
        return discography.Pin("ytm", "ambiguous", candidates=[{"id": pin.id, "name": pin.name, "detail": "", "overlap": 0}])
    return pin


def match_ytm(conn: sqlite3.Connection, ytm, artist_id: int) -> str | None:
    """Pin the artist's YouTube Music channel (discography.ytm_pin) and record it; None when recorded or already there."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or row["ytm_channel_id"]:
        return None
    pin = ytm_evidence(conn, ytm, row)
    if pin.state == "error":
        return f"YouTube Music could not be asked who {row['name']} is ({pin.error}): `cadence artist match` can try again"
    if pin.state == "ok" and pin.id:
        conn.execute("UPDATE artist SET ytm_channel_id = ? WHERE id = ? AND (ytm_channel_id IS NULL OR ytm_channel_id = '')",
                     (pin.id, artist_id))
    discography._source(conn, artist_id, "ytm", pin.state, pin.id, pin.how, None, pin.candidates or None)
    log_event(conn, "artist.match", row["name"], f"YouTube Music for '{row['name']}': {pin.state}"
              + (f" (channel {pin.id}, {pin.how})" if pin.id else ""), {"provider": "ytm", "state": pin.state, "id": pin.id})
    conn.commit()
    if pin.state == "ok":
        return None
    return (f"{row['name']} has several channels of that name on YouTube Music: not linked" if pin.state == "ambiguous"
            else f"YouTube Music has no artist named {row['name']}")


def match_mb(conn: sqlite3.Connection, mb, artist_id: int) -> str | None:
    """Record the artist's MusicBrainz id and spellings (artistid.identify / link_identity) when MusicBrainz names exactly
    one artist this one is, and no OTHER ledger artist already is that artist (then they may be duplicates: warning)."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or row["mbid"]:
        return None
    info, warning = artistid.identify(conn, mb, row["name"])
    if warning:
        return warning
    if info is None:
        return f"MusicBrainz has no single artist named exactly {row['name']}: not linked"
    other = conn.execute("SELECT id, name FROM artist WHERE mbid = ? AND id != ?", (info["mbid"], artist_id)).fetchone()
    if other is not None:
        return (f"MusicBrainz says {row['name']} is {info['name']} ({info['mbid']}), which artist {other['id']} "
                f"'{other['name']}' already is: possible duplicates, not linked (see `cadence artist duplicates`)")
    got = artistid.link_identity(conn, artist_id, info)
    log_event(conn, "artist.identify", row["name"], f"'{row['name']}' is MusicBrainz artist {info['mbid']} '{info['name']}': "
              f"{len(got['aliases'])} alias(es) added", {"mbid": info["mbid"], "name": info["name"]})
    conn.commit()
    return None


def match_platforms(conn: sqlite3.Connection, artist_id: int, *, tidal=None, tidal_new: bool = False, ytm=None,
                    mb=None) -> list[str]:
    """Run the matches whose client is given; the warnings say what was not matched. `tidal` is asked only when
    `tidal_new` (the artist was created by this add)."""
    out: list[str] = []
    steps = ((tidal, tidal_new, match_tidal), (ytm, True, match_ytm), (mb, True, match_mb))
    for client, wanted, step in steps:
        if client is None or not wanted:
            continue
        try:
            if warning := step(conn, client, artist_id):
                out.append(warning)
        except Exception as exc:  # (a step that fails must not undo the album already in the ledger)
            conn.rollback()
            out.append(f"{step.__name__.replace('match_', '')} lookup failed ({type(exc).__name__}); "
                       "`cadence artist match` can try again")
    return out
