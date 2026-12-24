"""New releases from artists you follow, each one offered as a request to approve (ntfy Approve / Reject, like voice
requests). Nothing gets fetched without that approval.

`cadence watch` first syncs your followed artists' Tidal catalogues (metadata only). Then it looks in the ledger for their
own, visible releases that first appeared after the last watch and came out recently (`recent_days`, default 60, so a newly
followed artist's back catalogue isn't "new"). Each one you don't own, and that has never been requested before, becomes one
pending request. The first watch only sets the starting point.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from cadence.identity.normalize import split_title
from cadence.inbox import flow
from cadence.inbox.parse import Intent
from cadence.ledger.db import get_setting, log_event, set_setting

LAST_KEY = "watch.last_at"
RECENT_DAYS = 60
_FMT = "%Y-%m-%d %H:%M:%S"


def follow(conn: sqlite3.Connection, artist_id: int, on: bool = True) -> None:
    conn.execute("UPDATE artist SET followed = ? WHERE id = ?", (int(on), artist_id))
    name = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
    log_event(conn, "watch.follow" if on else "watch.unfollow", name,
              f"{'Following' if on else 'No longer following'} {name}", {"artist_id": artist_id})
    conn.commit()


def followed(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM artist WHERE followed = 1 ORDER BY norm_name").fetchall()


def new_releases(conn: sqlite3.Connection, since: str, now: datetime, recent_days: int = RECENT_DAYS,
                 include_variants: bool = False) -> list[sqlite3.Row]:
    oldest = (now - timedelta(days=recent_days)).strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT rel.*, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
        "WHERE a.followed = 1 AND a.tidal_match IN ('auto', 'manual') AND rel.role = 'own' "
        "AND rel.hidden_reason IS NULL AND rel.available IS NOT 0 AND rel.created_at > ? AND (rel.release_date IS NULL OR rel.release_date >= ?) "
        "AND NOT EXISTS (SELECT 1 FROM request q WHERE q.release_id = rel.id) "
        "AND NOT EXISTS (SELECT 1 FROM release_wish w WHERE w.release_id = rel.id) "        # approved already: wish.py gets it
        "ORDER BY rel.release_date, rel.id", (since, oldest)).fetchall()
    return [r for r in rows if include_variants or split_title(r["title"], r["version"], release=True).variant is None]


def check(conn: sqlite3.Connection, *, quality: str, notifier=None, public_url: str | None = None,
          include_variants: bool = False, recent_days: int = RECENT_DAYS, now: datetime | None = None) -> dict:
    """Offer each new release as a request. {first_run, since, offered: [...], owned: [...], until}."""
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime(_FMT)
    since = get_setting(conn, LAST_KEY)
    if since is None:
        set_setting(conn, LAST_KEY, stamp)
        log_event(conn, "watch.start", None, "Release watch started: releases that appear from now on are offered")
        conn.commit()
        return {"first_run": True, "since": stamp, "offered": [], "owned": [], "until": stamp}
    out = {"first_run": False, "since": since, "offered": [], "owned": [], "until": stamp}
    for r in new_releases(conn, since, now, recent_days, include_variants):
        intent = Intent(r["artist_id"], r["artist"], "release", r["id"], r["title"])
        text = f"new release: {r['title']} by {r['artist']}"
        res = flow.propose(conn, intent, text, source="watch", notifier=notifier, public_url=public_url,
                           quality=quality, include_variants=include_variants,
                           title=f"New from {r['artist']}: {r['title']}")
        entry = {"release_id": r["id"], "artist": r["artist"], "title": r["title"], "date": r["release_date"], **res}
        out["offered" if res["status"] == "pending" else "owned"].append(entry)
    set_setting(conn, LAST_KEY, stamp)
    log_event(conn, "watch.checked", None, f"Release watch: {len(out['offered'])} new release(s) offered",
              {"since": since, "offered": [e["release_id"] for e in out["offered"]]})
    conn.commit()
    return out
