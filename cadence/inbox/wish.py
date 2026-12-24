"""Releases you want before they're out: "Get it that day" on the New releases page.

The tap is the approval, so you aren't asked again on the day. `due` names what `serve` should download now: from the release
date on, and again every RETRY_HOURS while songs are missing (a release can reach Tidal or Soulseek hours late), TRIES_MAX
times at most. `ended` writes down how a try went. A release that's all here leaves the table. One that never came stays with
a note, so the page can say so. If the date moves, the day moves with it, and nothing is due before it.
"""
from __future__ import annotations

import sqlite3

from cadence.ledger.db import log_event

RETRY_HOURS = 6
TRIES_MAX = 8                                     # two days


def _name(conn: sqlite3.Connection, release_id: int) -> str | None:
    row = conn.execute("SELECT r.title, a.name FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.id = ?", (release_id,)).fetchone()
    return f"{row[0]} by {row[1]}" if row else None


def ask(conn: sqlite3.Connection, release_id: int, on: bool = True) -> bool:
    """Want this release on its day, or no longer. Other editions of the same album are the same wish. False: no such release."""
    name = _name(conn, release_id)
    if name is None:
        return False
    had = conn.execute(f"DELETE FROM release_wish WHERE release_id IN ({_EDITIONS})", (release_id,)).rowcount
    if on:
        conn.execute("INSERT INTO release_wish(release_id) VALUES (?)", (release_id,))
    if on or had:
        log_event(conn, "wish.asked" if on else "wish.dropped", name, f"{name}: Cadence gets it on the day" if on else f"{name}: no longer wanted on the day",
                  {"release_id": release_id})
    conn.commit()
    return True


_EDITIONS = ("SELECT o.id FROM release o JOIN release r ON o.artist_id = r.artist_id AND o.norm_title = r.norm_title WHERE r.id = ?")


def due(conn: sqlite3.Connection) -> list[int]:
    """The releases to get now, the longest wanted first."""
    return [r[0] for r in conn.execute(
        "SELECT w.release_id FROM release_wish w JOIN release r ON r.id = w.release_id WHERE w.gave_up = 0 "
        "AND length(r.release_date) >= 10 AND substr(r.release_date, 1, 10) <= date('now') "
        "AND (w.tried_at IS NULL OR w.tried_at <= datetime('now', ?)) ORDER BY w.asked_at, w.release_id", (f"-{RETRY_HOURS} hours",))]


def ended(conn: sqlite3.Connection, release_id: int, missing: int, note: str) -> str:
    """A try is over with `missing` songs still not here: 'done', 'again' (it will be tried again) or 'gave up'."""
    row = conn.execute("SELECT tries FROM release_wish WHERE release_id = ?", (release_id,)).fetchone()
    if row is None:                               # taken back meanwhile
        return "done" if not missing else "gave up"
    name = _name(conn, release_id)
    if not missing:
        conn.execute("DELETE FROM release_wish WHERE release_id = ?", (release_id,))
        log_event(conn, "wish.done", name, f"{name} is here", {"release_id": release_id})
        conn.commit()
        return "done"
    last = row[0] + 1 >= TRIES_MAX
    conn.execute("UPDATE release_wish SET tries = tries + 1, tried_at = datetime('now'), note = ?, gave_up = ? WHERE release_id = ?",
                 (note[:300], int(last), release_id))
    log_event(conn, "wish.gave_up" if last else "wish.tried", name, f"{name}: {note}" + (f". Stopped after {TRIES_MAX} tries" if last else ""),
              {"release_id": release_id, "missing": missing})
    conn.commit()
    return "gave up" if last else "again"
