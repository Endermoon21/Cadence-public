"""What the Held as lossy page draws: the albums with lossy songs in them, worst first. It only reads.

A cover is printed in squares, and the lower the bitrate, the fewer of them there are (`blocks`). The page only shows what's
there. You ask for a lossless copy on the album's own page, and what you delete here goes to the Trash (`songs`). For the
file by file view, with the fallback log, see data.held (?view=list).
"""
from __future__ import annotations

import sqlite3
from collections import Counter

from cadence.card.picks import split
from cadence.web import data
from cadence.web.isles import _releases

_STEPS = ((300, 20), (220, 15), (150, 12), (110, 10), (1, 8))     # from so many kbit/s on: squares across the cover (they divide 120)
UNKNOWN = 12


def blocks(kbps: int | None) -> int:
    return next((n for least, n in _STEPS if (kbps or 0) >= least), UNKNOWN)


def albums(conn: sqlite3.Connection | None, keep: dict | None = None) -> dict:
    """{ledger, files, staged, kinds, origin, albums: [{key, id, artist_id, title, artist, lossy, songs, kind, kbps, blocks}]}. `lossy` of the
    `songs` you have in the album's folder (`key`); id and artist_id are 0 when Cadence does not know which they are."""
    out = {"ledger": conn is not None, "files": 0, "staged": 0, "kinds": "", "origin": "", "albums": []}
    if conn is None:
        return out
    try:
        rows = conn.execute("SELECT f.path, f.lossy, f.codec, f.quality_received AS got, f.bitrate, f.artist_id, a.name AS artist "
                            "FROM file f LEFT JOIN artist a ON a.id = f.artist_id").fetchall()
        rel = _releases(conn, {} if keep is None else keep)
        names = {r["id"]: (r["title"], r["artist_id"], r["name"]) for r in conn.execute(
            "SELECT rel.id, rel.title, rel.artist_id, a.name FROM release rel JOIN artist a ON a.id = rel.artist_id")}
    except sqlite3.Error:
        return out
    songs: Counter = Counter()
    by: dict[str, list] = {}
    for r in rows:
        key = split(r["path"])[1]
        songs[key] += 1
        if r["lossy"]:
            by.setdefault(key, []).append(r)
    kinds: Counter = Counter()
    for key, mine in by.items():
        codec = Counter((r["got"] or r["codec"] or "lossy").upper().split()[0] for r in mine)
        kinds.update(codec)
        rates = sorted(r["bitrate"] for r in mine if r["bitrate"])
        kbps = round(rates[len(rates) // 2] / 1000) if rates else None
        rid = rel.get(key, 0)
        folder = key.rsplit("/", 1)[-1] or "Loose files"
        title, aid, artist = names.get(rid) or (folder, mine[0]["artist_id"] or 0, mine[0]["artist"] or (key.split("/", 1)[0] if "/" in key else "Not in a folder"))
        out["albums"].append({"key": key, "id": rid if rid in names else 0, "artist_id": aid, "title": title, "artist": artist, "lossy": len(mine), "songs": songs[key],
                              "kind": codec.most_common(1)[0][0], "kbps": kbps, "blocks": blocks(kbps)})
    out["albums"].sort(key=lambda a: (a["blocks"], a["kbps"] or 0, -a["lossy"], a["artist"].casefold(), a["title"].casefold()))
    names3 = [k for k, _ in kinds.most_common(3)]
    out.update(files=sum(a["lossy"] for a in out["albums"]), staged=data.held_in_staging(conn), origin=data.lossy_origin(data.lossy_sources(conn)),
               kinds=" or ".join([", ".join(names3[:-1]), names3[-1]] if len(names3) > 1 else names3))
    return out


def songs(answer: dict) -> dict:
    """serve's list of lossy files as the page needs it: {songs: [[file id, album folder, title, bytes, 1 when there is a lossless copy on
    the disk too]], truncated}."""
    return {"songs": [[r["id"], split(r["path"])[1], r["title"], r["size"], int(bool(r["twin"]))] for r in answer.get("rows", [])],
            "truncated": bool(answer.get("truncated"))}
