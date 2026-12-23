"""What the Trash page shows: the deleted songs that can still be put back, by album, the last deleted first. Read-only.

It reads the ledger, so the page also opens while `cadence serve` is away; deleting, putting back and emptying are serve's
work (app.py forwards them). What each entry was comes from the snapshot taken when it was deleted (ledger/trash.py)."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter

from cadence.card.picks import split
from cadence.identity.normalize import norm_title

LIMIT = 10_000                                  # songs on the page; older ones show up once these are gone
_LIVE = "i.state = 'trashed' AND b.n_files > 0"      # the same as serve's totals: a batch still being written does not count
_NUMBER = re.compile(r"^(\d+[-.])?\d+\s*[-.]\s*")


def totals(conn: sqlite3.Connection) -> tuple[int, int]:
    """(songs, bytes) that emptying the Trash would delete for good."""
    return tuple(conn.execute(f"SELECT COUNT(*), COALESCE(SUM(i.size), 0) FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id WHERE {_LIVE}").fetchone())


def _snapshot(raw: str) -> dict:
    try:
        row = json.loads(raw)
    except ValueError:
        return {}
    return row if isinstance(row, dict) else {}


def _releases(conn: sqlite3.Connection, recordings: set[int]) -> dict[int, list]:
    """{recording id: [(release id, title, artist id, artist)]} for the ones that are still in the ledger."""
    out: dict[int, list] = {}
    ids = sorted(recordings)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for rec, *rel in conn.execute(
                "SELECT t.recording_id, rel.id, rel.title, a.id, a.name FROM track t JOIN release rel ON rel.id = t.release_id "
                f"JOIN artist a ON a.id = rel.artist_id WHERE t.recording_id IN ({','.join('?' * len(part))})", part):
            out.setdefault(rec, []).append(tuple(rel))
    return out


def deletions(conn: sqlite3.Connection | None) -> dict:
    """{ledger, files, bytes, more, albums: [{id, title, artist, at, left, songs: [[trash item id, title, bytes]]}]}: one entry per
    deletion and album folder. `left` is how many songs of that folder are still in the library, `more` how many deleted songs
    are not listed, and `id` is 0 when Cadence does not know the album."""
    out = {"ledger": conn is not None, "files": 0, "bytes": 0, "more": 0, "albums": []}
    if conn is None:
        return out
    try:
        out["files"], out["bytes"] = totals(conn)
        rows = conn.execute("SELECT i.id, i.batch_id, i.path, i.size, i.file_row, b.created_at FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                            f"WHERE {_LIVE} ORDER BY b.created_at DESC, i.batch_id DESC, i.path LIMIT ?", (LIMIT,)).fetchall()
        if not rows:
            return out
        left = Counter(split(r[0])[1] for r in conn.execute("SELECT path FROM file"))
        snaps = {r["id"]: _snapshot(r["file_row"]) for r in rows}
        known = _releases(conn, {s["recording_id"] for s in snaps.values() if type(s.get("recording_id")) is int})
    except sqlite3.Error:                           # a ledger from before the Trash
        return out
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r["batch_id"], split(r["path"])[1]), []).append(r)
    for (_, key), mine in groups.items():
        folder = key.rsplit("/", 1)[-1] if "/" in key else ""
        votes = Counter(rel for r in mine for rel in known.get(snaps[r["id"]].get("recording_id"), ()))
        want = norm_title(folder)
        best = min(votes, key=lambda rel: (norm_title(rel[1]) != want, -votes[rel], rel[0]), default=None)
        first = snaps[mine[0]["id"]]
        out["albums"].append({
            "id": best[0] if best else 0, "title": best[1] if best else first.get("tag_album") or folder or "Loose files",
            "artist": best[3] if best else first.get("tag_albumartist") or first.get("tag_artist") or (key.split("/", 1)[0] if folder else ""),
            "at": mine[0]["created_at"].replace(" ", "T") + "Z", "left": left[key],
            "songs": [[r["id"], snaps[r["id"]].get("tag_title") or _NUMBER.sub("", r["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]), r["size"]] for r in mine]})
    out["more"] = out["files"] - len(rows)
    return out
