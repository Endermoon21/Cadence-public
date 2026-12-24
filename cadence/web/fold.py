"""What the Artist and Album pages show: the fold (static/fold.js). It only reads, like data.py.

An artist is their releases side by side, each cut into one fold per song. `artist` carries every release with every song
(what the picture needs). `album` adds, for one release, what a song's row says when it's open: quality, size, where the file
is and which files a Delete would move.

The counting rules are the same as the wall's and the artist report's. A song is a recording cluster on the artist's own,
visible releases, and it's yours when any file is linked to it.
"""
from __future__ import annotations

import json
import sqlite3

from cadence import report
from cadence.web import data
from cadence.web.wall import _CID, _LIVE, MISSING, _owned


def _day(date: str | None) -> str:
    return (date or "")[:10]


def artist(conn: sqlite3.Connection | None, artist_id: int, release_id: int = 0) -> dict | None:
    """{id, name, followed, match, linked, tidal, total, owned, today, jobs, releases}, releases oldest first (undated ones lead), as
    {id, title, type, date, editions, tracks, wait, songs: [[song, title, seconds, state, disc, number]]}. Editions of one album are
    one release, the edition the artist report picks; `release_id` asks for that edition of its album instead, so a link to
    a certain edition opens that one; `total` and `owned` count every edition, as the Library does. `tracks` is how many songs the release says it has, for one without a track list."""
    row = conn.execute("SELECT id, name, followed, tidal_match, tidal_id, date('now') AS today FROM artist WHERE id = ?",
                       (artist_id,)).fetchone() if conn is not None else None
    if row is None:
        return None
    files = _owned(conn)
    own = report._load_own(conn, artist_id)
    yours = own.clusters & set(files)
    picked = [(next((e for e in eds if e.id == release_id), None) or min(eds, key=lambda e: report._edition_rank(e, yours)), len(eds))
              for eds in own.groups.values()]
    picked.sort(key=lambda p: (p[0].date or "", p[0].id))
    says = dict(conn.execute("SELECT id, num_tracks FROM release WHERE artist_id = ?", (artist_id,)).fetchall())
    try:                                          # not out yet, and Cadence gets it that day: the wish is for every edition
        waits = {r[0] for r in conn.execute("SELECT o.id FROM release_wish w JOIN release r ON r.id = w.release_id JOIN release o "
                                            "ON o.artist_id = r.artist_id AND o.norm_title = r.norm_title WHERE r.artist_id = ? AND w.gave_up = 0", (artist_id,))}
    except sqlite3.Error:                         # a ledger from before the table
        waits = set()
    songs: dict[int, dict[int, list]] = {}
    for rid, cid, title, secs, disc, number in conn.execute(
            f"SELECT t.release_id, {_CID}, t.title, COALESCE(t.duration_s, rec.duration_s), t.disc, t.number FROM track t "
            f"JOIN release rel ON rel.id = t.release_id JOIN recording rec ON rec.id = t.recording_id WHERE rel.artist_id = ? AND {_LIVE} "
            "ORDER BY t.release_id, t.disc, t.number, t.id", (artist_id,)):
        songs.setdefault(rid, {}).setdefault(cid, [cid, title, secs or 0, files.get(cid, MISSING), disc or 1, number or 0])
    return {"id": row["id"], "name": row["name"], "followed": bool(row["followed"]), "match": row["tidal_match"],
            "linked": row["tidal_id"] is not None and row["tidal_match"] in ("auto", "manual"), "tidal": row["tidal_id"],
            "total": len(own.clusters), "owned": len(yours), "today": row["today"], "jobs": _jobs(conn, row["name"]),
            "releases": [{"id": e.id, "title": e.title, "type": e.type or "", "date": _day(e.date), "editions": n, "tracks": says.get(e.id) or 0, "wait": e.id in waits,
                          "songs": list(songs.get(e.id, {}).values())} for e, n in picked]}


def _jobs(conn: sqlite3.Connection, name: str) -> list[dict]:
    """This artist's downloads, the running one first: {title, running, done, total, place, songs}. An empty title is a whole
    discography, which names its artist only. `songs` are the recording clusters of a download that is for certain songs, else None."""
    out = []
    for j in data.activity(conn, limit=60)["jobs"]:
        if j["kind"] != "fetch" or not data.fold_eq(j["artist"], name):
            continue
        try:                                      # a hand-picked copy keeps what it was asked for in its row
            only = json.loads(conn.execute("SELECT payload FROM job WHERE id = ?", (j["id"],)).fetchone()[0] or "{}").get("only")
        except (sqlite3.Error, ValueError, AttributeError):
            only = None
        title = j["target"].split(" - ", 1)[-1].strip()
        out.append({"title": "" if title.startswith("discography") else title, "running": j["state"] == "running",
                    "done": j["done"], "total": j["total"], "place": j["place"],
                    "songs": only if isinstance(only, list) else None})
    return out


def _on_card(conn: sqlite3.Connection, ids: list[int]) -> set[int]:
    """Which of these files are in an album folder the player card had when it was last seen."""
    from cadence.card import session
    try:
        row = conn.execute("SELECT uuid FROM card ORDER BY last_seen DESC LIMIT 1").fetchone()
        have = {session._nfc(r[0]) for r in conn.execute("SELECT path FROM card_album WHERE card_uuid = ?", (row["uuid"],))} if row else set()
    except sqlite3.Error:
        return set()
    if not have or not ids:
        return set()
    out = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for fid, path in conn.execute(f"SELECT id, path FROM file WHERE id IN ({','.join('?' * len(part))})", part):
            if session._nfc(path.rsplit("/", 1)[0]) in have:
                out.add(fid)
    return out


def album(conn: sqlite3.Connection | None, release_id: int) -> dict | None:
    """One release's rows: {id, ids, where, bytes, songs: {song: {q, size, ids, lossy, where, card}}}. `ids` are the files a Delete
    moves to the Trash: the release's own, or, when it is yours only as part of other albums, those (then `where` names them)."""
    d = data.album(conn, release_id)
    if d is None:
        return None
    every = [f["id"] for t in d["tracks"] for f in t["files"] + t["elsewhere_files"]]
    card = _on_card(conn, sorted(set(every)))
    songs = {}
    for t in d["tracks"]:
        files = t["files"] or t["elsewhere_files"]
        songs[t["cluster"]] = {"q": t["q_label"] if files else "", "size": sum(f["size"] for f in files), "ids": [f["id"] for f in files],
                               "lossy": t["lossy_ids"] if len(t["lossy_ids"]) < len(t["files"]) else [],
                               "where": [] if t["files"] else list(dict.fromkeys(f["album"] or "another album" for f in files)),
                               "card": any(f["id"] in card for f in files)}
    size = {f["id"]: f["size"] for t in d["tracks"] for f in t["files"] + t["elsewhere_files"]}
    return {"id": d["release"], "ids": d["file_ids"], "where": d["file_where"], "bytes": sum(size.get(i, 0) for i in d["file_ids"]), "songs": songs}


def holds(conn: sqlite3.Connection | None, release_id: int) -> dict | None:
    """{artist, name, title, own} of a release for its page's address; `own` is False for one the fold does not show (hidden,
    or by someone else with this artist on it). None when there is no such release."""
    r = conn.execute("SELECT rel.id, rel.title, rel.role, rel.hidden_reason, a.id AS artist, a.name FROM release rel "
                     "JOIN artist a ON a.id = rel.artist_id WHERE rel.id = ?", (release_id,)).fetchone() if conn is not None else None
    return r and {"artist": r["artist"], "name": r["name"], "title": r["title"], "own": r["role"] == "own" and r["hidden_reason"] is None}
