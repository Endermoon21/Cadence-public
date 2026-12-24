"""What the New releases page shows: every release of the last 90 days and the next 60, oldest first (static/focus.js). It only
reads, like data.py. Which releases those are comes from `data.new_releases`, the same list the plain page shows.

On top of that list, each one says whether Cadence gets it on its day (`release_wish`), how its download is doing, and why
the last one failed if it did.
"""
from __future__ import annotations

import json
import sqlite3

from cadence.web import data

LIMIT = 240
_WORDS = {"lossy": "lossy", "lossless": "lossless", "hires": "hi-res"}


def _jobs(conn: sqlite3.Connection) -> list[tuple[str, str, dict]]:
    """The downloads that run or wait: (artist, title, {running, done, total, place})."""
    out = []
    for j in data.activity(conn, limit=100)["jobs"]:
        if j["kind"] == "fetch" and j["artist"]:
            title = j["target"].split(" - ", 1)[-1].strip().removesuffix(" (Tidal)")
            out.append((j["artist"], title, {"id": j["id"], "running": j["state"] == "running", "done": j["done"], "total": j["total"], "place": j["place"]}))
    return out


def _failed(conn: sqlite3.Connection) -> dict[int, str]:
    """{release: why} for the releases whose last download here, in the last week, brought nothing."""
    out: dict[int, str] = {}
    for payload, state, error in conn.execute(
            "SELECT payload, state, error FROM job WHERE kind = 'fetch' AND payload LIKE '{\"kind\": \"release\"%' "
            "AND state IN ('done', 'failed', 'cancelled') AND updated_at > datetime('now', '-7 days') ORDER BY id"):
        try:
            rid = json.loads(payload)["release_id"]
        except (ValueError, KeyError, TypeError):
            continue
        out.pop(rid, None)
        if state == "failed":
            out[rid] = error or "it failed"
    return out


def feed(conn: sqlite3.Connection | None, scope: str = "followed") -> dict:
    """{ledger, today, scope, fell_back, releases: [{id, title, artist, artist_id, type, date, songs, own, q, wait, tidal, job, why}]}.
    `own` and `songs` count songs; `wait` is None or {"tries", "note", "gave_up"}; `tidal` false: Cadence knows it from
    elsewhere, so it has to be looked for by name."""
    got = data.new_releases(conn, scope=scope, limit=LIMIT)
    out = {"ledger": got["ledger"], "today": "", "scope": got["scope"], "fell_back": got["fell_back"], "releases": []}
    if not got["ledger"]:
        return out
    out["today"] = conn.execute("SELECT date('now')").fetchone()[0]
    rows = sorted((r for g in got["groups"] for r in g["items"]), key=lambda r: (r["date"][:10], r["id"]))
    try:                                          # an edition of the same album counts: the wish is for the album
        waits = {(a, t): {"tries": n, "note": note, "gave_up": bool(gone)} for a, t, n, note, gone in conn.execute(
            "SELECT r.artist_id, r.norm_title, w.tries, w.note, w.gave_up FROM release_wish w JOIN release r ON r.id = w.release_id")}
    except sqlite3.Error:                         # a ledger from before the table
        waits = {}
    jobs, failed = _jobs(conn), _failed(conn)
    tidal = {r[0] for r in conn.execute(
        "SELECT s.release_id FROM release_source s JOIN release r ON r.id = s.release_id JOIN artist a ON a.id = r.artist_id "
        "WHERE s.provider = 'tidal' AND a.tidal_match IN ('auto', 'manual') AND a.tidal_id IS NOT NULL")} if rows else set()
    for r in rows:
        songs = r["total"] or r["num_tracks"] or 0
        if r["upcoming"]:                         # announced with a few songs, more to come
            songs = max(songs, r["num_tracks"] or 0)
        job = next((j for who, title, j in jobs if title == r["title"] and data.fold_eq(who, r["artist"])), None)
        out["releases"].append({
            "id": r["id"], "title": r["title"], "artist": r["artist"], "artist_id": r["artist_id"], "type": r["type"] or "", "date": r["date"][:10],
            "songs": songs, "own": r["owned"], "q": _WORDS.get(r["q"]), "wait": waits.get((r["artist_id"], r["norm_title"])),
            "tidal": r["id"] in tidal, "job": job, "why": None if job or r["own"] == "all" else failed.get(r["id"])})
    return out
