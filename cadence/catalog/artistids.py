"""An artist's ids on every platform: Tidal, YouTube Music and MusicBrainz, recorded when the artist is added.

An artist created from an album one platform listed (a YouTube Music album, a Tidal release) used to carry only that
platform's id, so Tidal-only commands skipped it for good (Led Zeppelin) and the other catalogues were never joined.
`match_platforms` asks the platforms the artist still lacks, after the add is committed, and never writes a guess:

  * Tidal: sync.resolve_artist (one exact name match is trusted, several are 'ambiguous', none stays 'none'), only for an
    artist this add CREATED and that has no trusted Tidal id (an existing 'none' can be the owner's choice);
  * YouTube Music: discography.ytm_pin (exact name, told apart by the albums the ledger already has);
  * MusicBrainz: artistid.identify (the name or an alias IS exactly the name; two exact artists is ambiguous).

Every step fails soft: a paused gate or a provider down is a warning, the artist is kept as it is and a later run
(`cadence artist match`) can finish it. Each step commits by itself. Providers' text is untrusted: it is only stored."""
from __future__ import annotations

import sqlite3

from cadence.catalog import artistid, discography, sync
from cadence.ledger.db import log_event


def _own_bases(conn: sqlite3.Connection, artist_id: int) -> set[str]:
    return {h.base for h in discography.ledger_haves(conn, artist_id) if h.role == "own" and not h.hidden and h.base}


def match_tidal(conn: sqlite3.Connection, tidal, artist_id: int) -> str | None:
    """Look the artist up on Tidal by name; the warning says what came of it (None when it is matched or needs no
    saying). Only an artist with no trusted Tidal id is asked about."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or (row["tidal_id"] is not None and row["tidal_match"] in ("auto", "manual")):
        return None
    try:
        sync.resolve_artist(conn, tidal, row)
    except Exception as exc:
        conn.rollback()
        return (f"Tidal could not be asked who {row['name']} is ({type(exc).__name__}): the artist is filed without a "
                "Tidal id; `cadence artist match` can try again")
    state = conn.execute("SELECT tidal_match FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
    if state == "auto":
        return None
    return (f"{row['name']} has several artists of that name on Tidal: choose one with `cadence artist set-tidal`"
            if state == "ambiguous" else f"Tidal has no artist named {row['name']}")


def match_ytm(conn: sqlite3.Connection, ytm, artist_id: int) -> str | None:
    """Pin the artist's YouTube Music channel (discography.ytm_pin) and record it; None when recorded or already there."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or row["ytm_channel_id"]:
        return None
    pin = discography.ytm_pin(ytm, row, _own_bases(conn, artist_id))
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
