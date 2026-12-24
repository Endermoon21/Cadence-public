"""The duplicate finder: recordings your library holds more than once, and which copy to keep. It only reads.

A duplicate is two or more linked files of one recording cluster (`COALESCE(canon_id, id)`, which is the planner's idea of
"the same song"). Unlinked files aren't compared, because `cadence link` is the only thing that resolves identity.

There are three kinds:
  lossy_twin:  a lossless copy sits beside a lossy one (usually after `cadence upgrade`). The lossy one can go.
  same_album:  two files of the cluster in one album folder (a re-rip, or a second download under another name).
  editions:    files on different releases (the single and the album, an original and a remaster). You often want both, so
               these are only listed with everything=True.

The keeper is the best file: lossless over lossy over unknown, then bit depth, sample rate, a Tidal / tagged source, then
size. Nothing is deleted, moved or renamed here. The report just says which paths could go.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

_SOURCE_RANK = {"tidal": 3, "orpheus": 2, "soulseek": 2, "legacy": 1, "ytm": 0}


@dataclass
class Group:
    cluster: int
    artist: str
    title: str
    kind: str
    keep: dict
    extra: list[dict]

    @property
    def reclaim(self) -> int:
        return sum(f["size"] or 0 for f in self.extra)


def _rank(f) -> tuple:
    lossless = {0: 2, None: 1, 1: 0}[f["lossy"]]
    return (lossless, f["bit_depth"] or 0, f["sample_rate"] or 0, _SOURCE_RANK.get(f["source"], 1), f["size"] or 0,
            -f["id"])


def _album(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def find(conn: sqlite3.Connection, artist_id: int | None = None, everything: bool = False) -> list[Group]:
    rows = conn.execute(
        "SELECT f.id, f.path, f.size, f.lossy, f.codec, f.bit_depth, f.sample_rate, f.source, f.quality_received, "
        "COALESCE(rec.canon_id, rec.id) AS cid, rec.title AS rec_title, a.name AS artist "
        "FROM file f JOIN recording rec ON rec.id = f.recording_id JOIN artist a ON a.id = rec.artist_id "
        "WHERE (?1 IS NULL OR rec.artist_id = ?1) ORDER BY f.path", (artist_id,)).fetchall()
    by: dict[int, list] = {}
    for r in rows:
        by.setdefault(r["cid"], []).append(dict(r))
    out = []
    for cid, files in by.items():
        if len(files) < 2:
            continue
        files.sort(key=_rank, reverse=True)
        keep, rest = files[0], files[1:]
        if keep["lossy"] == 0 and any(f["lossy"] == 1 for f in rest):
            kind, extra = "lossy_twin", [f for f in rest if f["lossy"] == 1]
        elif same := [f for f in rest if _album(f["path"]) == _album(keep["path"])]:
            kind, extra = "same_album", same
        elif everything:
            kind, extra = "editions", rest
        else:
            continue
        out.append(Group(cid, keep["artist"], keep["rec_title"], kind, keep, extra))
    order = {"lossy_twin": 0, "same_album": 1, "editions": 2}
    return sorted(out, key=lambda g: (order[g.kind], g.artist.casefold(), g.title.casefold()))


def describe(f: dict) -> str:
    return f["quality_received"] or f["codec"] or "unknown"
