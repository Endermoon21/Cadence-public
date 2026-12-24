"""What the Player card page draws: every album as a piece of land, as big as the space it takes on the card. It only reads.

The albums themselves hardly ever change, so they're sent once (`albums`, with a version `v`). What changes while the page is
open (what's picked, what's on the card, how far a copy is) is one letter per album and a few numbers.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from cadence.web import data
from cadence.web.wall import _LIVE

SHOW = "podcast:"      # the key of a podcast show; every other key is an album folder


def _releases(conn: sqlite3.Connection, keep: dict) -> dict[str, int]:
    """{album folder: release id}: the release titled like the folder, else the one most of its files are on. Kept in
    `keep` until files are added, removed or linked."""
    from cadence.card.picks import split
    from cadence.identity.normalize import norm_title
    stamp = tuple(conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0), COUNT(recording_id), COALESCE(SUM(recording_id), 0) FROM file").fetchone())
    if keep.get("stamp") != stamp:
        count: dict[str, dict[int, int]] = {}
        names, tracks = {}, {}
        for path, rid, title, n in conn.execute(
                "SELECT f.path, rel.id, rel.title, COALESCE(rel.num_tracks, 0) FROM file f JOIN track t ON t.recording_id = f.recording_id "
                f"JOIN release rel ON rel.id = t.release_id WHERE {_LIVE}"):
            c = count.setdefault(split(path)[1], {})
            c[rid] = c.get(rid, 0) + 1
            names[rid], tracks[rid] = title, n
        norm = {rid: norm_title(t) for rid, t in names.items()}
        out = {}
        for key, c in count.items():
            order = sorted(c, key=lambda r: (-c[r], tracks[r], r))
            want = norm_title(key.rsplit("/", 1)[-1])
            out[key] = next((r for r in order if norm[r] == want), order[0])
        keep.update(stamp=stamp, map=out)
    return keep["map"]


def _on_card(conn: sqlite3.Connection) -> tuple[bool, dict[str, bool]]:
    """(a card was ever seen, {album folder on it: Cadence put it there}) for the card seen last."""
    from cadence.card import session
    row = conn.execute("SELECT uuid FROM card ORDER BY last_seen DESC LIMIT 1").fetchone()
    if row is None:
        return False, {}
    return True, {session._nfc(r["path"]): bool(r["managed"]) for r in conn.execute(
        "SELECT path, managed FROM card_album WHERE card_uuid = ?", (row["uuid"],))}


def _copied(conn: sqlite3.Connection, todo: list[tuple[int, str, int]]) -> dict[int, float]:
    """How much of each album in `todo` [(index, folder, bytes)] is on the card, while a copy runs. The Mac reports how many
    bytes are over and which file it is on, and it copies in path order: albums before that file's are done."""
    from cadence.card import picks, session
    c = session.current(conn)
    p = c["progress"] if c and c["state"] == "copying" else None
    if not p or not p["total"]:
        return {}
    here = session._nfc(picks.split(p["file"])[1]) if p["file"] else None
    todo = sorted(todo, key=lambda a: a[1].encode())
    at = next((k for k, a in enumerate(todo) if session._nfc(a[1]) == here), None)
    out, left = {}, p["bytes"] or 0
    for k, (i, key, size) in enumerate(todo):
        if at is None:             # no name to go by (or a file of an album that was there already): by size alone
            f = max(0.0, min(1.0, left / size)) if size else 1.0
            done = k < len(todo) - 1 and f >= 1
        else:
            f, done = max(0.0, min(1.0, left / size)) if size else 1.0, k < at
            if k > at:
                f = 0.0
        out[i] = 1.0 if done else min(f, .97)
        left -= size
    if p["done"] and p["done"] >= p["total"]:
        out = dict.fromkeys(out, 1.0)
    return {i: round(f, 2) for i, f in out.items() if f}


def _plays(conn: sqlite3.Connection) -> dict[str, int]:
    try:
        return dict(conn.execute("SELECT norm_name, plays FROM artist_play").fetchall())
    except sqlite3.Error:          # a ledger that has not been upgraded yet
        return {}


def card(conn: sqlite3.Connection | None, keep: dict, have: str = "") -> dict | None:
    """The page's data; None when there is no usable ledger. `have` is the version of the albums the page already holds:
    when it is still the right one, `albums` is left out.

    albums: [key, title, artist, files, bytes, bit depth, lossy files, release id or 0, when it arrived, plays of its artist]
    state:  one letter per album: o picked and it fits, w picked but there is no room, - not picked; a capital (O, W, X)
            when it is on the card now and Cadence may take it off or keep it; the owner's own files never show as X."""
    if conn is None:
        return None
    from cadence.card import picks, session
    from cadence.identity.normalize import norm_artist
    try:
        p = picks.plan(conn)
        known, there = _on_card(conn)
        rel = _releases(conn, keep)
        plays = _plays(conn)
        shows = picks.podcast_shows(conn)
        more: dict[str, list] = {}
        for path, depth, at in conn.execute("SELECT path, bit_depth, COALESCE(NULLIF(mtime, 0), CAST(strftime('%s', seen_at) AS INTEGER)) FROM file"):
            m = more.setdefault(picks.split(path)[1], [0, 0])
            m[0], m[1] = max(m[0], depth or 0), max(m[1], int(at or 0))
    except sqlite3.Error:
        return None
    names: dict[str, int] = {}
    for a in p["albums"]:
        if a.artist not in names:
            names[a.artist] = plays.get(norm_artist(a.artist), 0)
    albums, state, todo, mine = [], [], [], set()
    ruled = []
    for i, a in enumerate(p["albums"]):
        k, nfc = more.get(a.key, [0, 0]), session._nfc(a.key)
        albums.append([a.key, a.title, a.artist, a.files, a.bytes, k[0], a.lossy, rel.get(a.key, 0), k[1], names[a.artist]])
        s = "-" if not a.chosen else "o" if a.fits else "w"
        if nfc in there and (a.chosen or there[nfc]):
            s = {"o": "O", "w": "W", "-": "X"}[s]
            mine.add(nfc)
        elif s == "o":
            todo.append((i, a.key, a.bytes))
        if a.why == "artist" and a.chosen:
            ruled.append(i)
        state.append(s)
    fit = {s["folder"] for s in p["podcasts"]}
    for s in shows:
        nfc = session._nfc("Podcasts/" + s["folder"])
        albums.append([SHOW + s["folder"], s["name"], "Podcasts", s["episodes"], s["bytes"], 0, 0, 0, 0, 0])
        c = "-" if not s["included"] else "o" if s["folder"] in fit else "w"
        if nfc in there and (s["included"] or there[nfc]):
            c = {"o": "O", "w": "W", "-": "X"}[c]
            mine.add(nfc)
        elif c == "o":
            todo.append((len(albums) - 1, "Podcasts/" + s["folder"], s["bytes"]))
        state.append(c)
    v = hashlib.sha1(json.dumps(albums, ensure_ascii=False).encode()).hexdigest()[:12]
    cs = data.card_session(conn) or {"state": "none"}
    cs = {k: cs.get(k) for k in ("state", "status", "can_sync", "note", "wait_min", "progress")}
    out = {"v": v, "device": p["label"], "cap": p["budget"], "used": p["total_bytes"], "files": p["tracks"], "max_files": p["max_tracks"],
           "known": known, "state": "".join(state), "ruled": ruled, "own": len([k for k in there if k not in mine]),
           "copied": _copied(conn, todo), "card": cs, "played": any(names.values())}
    if have != v:
        out["albums"] = albums
    return out
