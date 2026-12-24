"""Spaces out the tries for tracks that had no lossless copy anywhere (ledger table lossless_wait, migration 013).

When Tidal only serves a track lossy and every fallback misses, the fetch saves nothing (`no_lossless`) and the track stays
missing. Asking Tidal and Soulseek / OrpheusDL again on every run rarely finds anything new. So the track waits: a plain
fetch leaves it out until `lossless.retry_days` (default 14) have passed since the last try, and tells you so. Once a
lossless copy of the recording is placed, the wait ends. Ledger only.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from cadence.ledger.db import get_setting

DAYS_KEY = "lossless.retry_days"
DEFAULT_DAYS = 14
_FMT = "%Y-%m-%d %H:%M:%S"


def retry_days(conn) -> int:
    try:
        return max(0, int(get_setting(conn, DAYS_KEY) or DEFAULT_DAYS))
    except ValueError:
        return DEFAULT_DAYS


def record(conn: sqlite3.Connection, item, kind: str | None = None) -> None:
    """One more try without a lossless copy (the caller commits). kind defaults to 'upgrade' when a file of the
    recording's cluster is already in the library, else 'missing'."""
    if kind is None:
        owned = conn.execute("SELECT 1 FROM file f JOIN recording r ON r.id = f.recording_id WHERE "
                             "COALESCE(r.canon_id, r.id) = (SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?)",
                             (item.recording_id,)).fetchone()
        kind = "upgrade" if owned else "missing"
    conn.execute(
        "INSERT INTO lossless_wait(tidal_track_id, recording_id, kind, path) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(tidal_track_id) DO UPDATE SET tries = tries + 1, last_at = datetime('now'), path = excluded.path",
        (item.tidal_track_id, item.recording_id, kind, item.target_rel))


def clear(conn: sqlite3.Connection, recording_id: int | None) -> None:
    """A lossless copy of the recording is in the library (or its cluster): stop waiting for it."""
    if recording_id is None:
        return
    conn.execute("DELETE FROM lossless_wait WHERE recording_id IN (SELECT r.id FROM recording r WHERE "
                 "COALESCE(r.canon_id, r.id) = (SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?))",
                 (recording_id,))


def waiting(conn: sqlite3.Connection, now: datetime | None = None) -> dict[int, str]:
    """{tidal_track_id: when the next try is due} for the tracks still inside their wait."""
    now = now or datetime.now(timezone.utc)
    days = retry_days(conn)
    out = {}
    for r in conn.execute("SELECT tidal_track_id, last_at FROM lossless_wait"):
        due = datetime.strptime(r["last_at"], _FMT).replace(tzinfo=timezone.utc) + timedelta(days=days)
        if due > now:
            out[r["tidal_track_id"]] = due.strftime("%Y-%m-%d")
    return out


def split_due(conn: sqlite3.Connection, items: list, now: datetime | None = None) -> tuple[list, list[tuple]]:
    """(items to try now, [(item, due date)] still waiting)."""
    w = waiting(conn, now)
    return [i for i in items if i.tidal_track_id not in w], [(i, w[i.tidal_track_id]) for i in items
                                                              if i.tidal_track_id in w]
