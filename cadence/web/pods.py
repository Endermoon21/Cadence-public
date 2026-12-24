"""What the Podcasts page draws: every show with all its episodes, and where each one stands on your player's card. It only
reads.

Only the ledger is read. Anything that needs the podcasts folder itself (folders that aren't shows yet, a rescan, an upload,
a picture inside a file) is `cadence serve`'s job, and it's asked for when somebody wants it (web/app.py, /podcasts/*).
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from cadence import podcast_art
from cadence.web import artwork
from cadence.web.serve_link import ServeError

_DATE = re.compile(r"(\d{4})(?:-(\d\d)(?:-(\d\d))?)?")
_DIGITS = re.compile(r"(\d+)")
ART_TTL_S = 30 * 86400         # a picture found inside a file is looked for again after this long
_ART_TURN = threading.BoundedSemaphore(1)
WIDE = "wave.png"              # a picture drawn at the wave's own shape, kept in the show's art folder (podcast_art)


def _when(text) -> str:
    """'2024', '2024-01' or '2024-01-09' out of whatever a tag holds, '' when it does not start like a date."""
    m = _DATE.match(str(text or "").strip())
    if not m or not 1900 <= int(m[1]) <= 2200 or (m[2] and not 1 <= int(m[2]) <= 12) or (m[3] and not 1 <= int(m[3]) <= 31):
        return ""
    return m[0]


def _natural(path: str) -> list:
    """Sorts 'e2' before 'e10'."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.casefold()) for p in _DIGITS.split(path) if p]


def _order(e) -> tuple:
    """Season, then number, then date, then name; what has no season or number comes after what has."""
    return (e["season"] is None, e["season"] or 0, e["number"] is None, e["number"] or 0, _when(e["published"]) or "9999", _natural(e["path"]))


def _card(conn: sqlite3.Connection) -> tuple[str, dict[str, str]]:
    """(the player's name, {folder: state}): on (there now), todo (goes on), leaving (there now, comes off), wont (picked, no
    room), off (not picked, would fit), full (not picked, would not fit)."""
    from cadence.card import picks, session
    from cadence.web.isles import _on_card
    p, (_, there) = picks.plan(conn), _on_card(conn)
    fits, out = {s["folder"] for s in p["podcasts"]}, {}
    for s in picks.podcast_shows(conn):
        here = there.get(session._nfc("Podcasts/" + s["folder"]))
        if s["included"]:
            out[s["folder"]] = "wont" if s["folder"] not in fits else "on" if here is not None else "todo"
        elif here:                                # Cadence put it there, so Cadence takes it off
            out[s["folder"]] = "leaving"
        else:
            out[s["folder"]] = "off" if p["budget"] is None or p["total_bytes"] + s["bytes"] <= p["budget"] else "full"
    return p["label"], out


def _wide(db_path, folder: str) -> str | None:
    """A show's own wide picture, when somebody has put one in its art folder."""
    if not db_path or folder.startswith(".") or "/" in folder:
        return None
    path = os.path.join(podcast_art.default_art_root(str(db_path)), folder, WIDE)
    return path if os.path.isfile(path) and not os.path.islink(path) else None


def _changed(path: str | None) -> int:
    try:
        return int(os.path.getmtime(path)) if path else 0
    except OSError:
        return 0


def feed(conn: sqlite3.Connection | None, db_path=None) -> dict:
    """{ledger, device, shows: [{id, folder, name, bytes, card, added, wide, eps: [[title, season, number, date, seconds, bytes]]}]},
    shows by name, episodes in listening order. Seconds are 0 when the file did not say; wide is when the show's wide
    picture last changed, 0 when it has none."""
    if conn is None:
        return {"ledger": False, "device": "", "shows": []}
    try:
        shows = conn.execute("SELECT id, folder, name FROM podcast_show ORDER BY lower(name), id").fetchall()
        eps: dict[int, list] = {}
        for e in conn.execute("SELECT show_id, path, title, season, number, published, duration_s, size, added_at FROM podcast_episode"):
            eps.setdefault(e["show_id"], []).append(e)
        device, card = _card(conn) if shows else ("", {})
    except sqlite3.Error:                         # a ledger from before the tables
        return {"ledger": True, "device": "", "shows": []}
    out = []
    for s in shows:
        mine = sorted(eps.get(s["id"], []), key=_order)
        out.append({"id": s["id"], "folder": s["folder"], "name": s["name"], "bytes": sum(e["size"] for e in mine), "card": card.get(s["folder"], "off"),
                    "added": max((e["added_at"] for e in mine), default="")[:10], "wide": _changed(_wide(db_path, s["folder"])),
                    "eps": [[e["title"], e["season"], e["number"], _when(e["published"]), e["duration_s"] or 0, e["size"]] for e in mine]})
    return {"ledger": True, "device": device, "shows": out}


# ---- the pictures ----

def _file(path) -> bytes | None:
    try:
        if os.path.getsize(path) > podcast_art.IMAGE_MAX:
            return None
        data = Path(path).read_bytes()
    except OSError:
        return None
    return data if artwork._is_image(data) else None


def wide_art(conn: sqlite3.Connection | None, show_id: int, *, db_path) -> bytes | None:
    """The show's wide picture for the wave, None when it has none. It is beside the ledger, so no disk is woken."""
    try:
        row = conn and conn.execute("SELECT folder FROM podcast_show WHERE id = ?", (show_id,)).fetchone()
    except sqlite3.Error:
        row = None
    path = _wide(db_path, row["folder"]) if row else None
    return _file(path) if path else None


def art(conn: sqlite3.Connection | None, show_id: int, *, db_path, covers_dir: Path, link, now=time.time):
    """A show's picture, None when it has none, or artwork.BUSY. `serve` finds and shrinks it (podcast_art.show_picture: it
    has the podcasts folder), and it is kept in covers_dir/podcasts, so a page view does not wake a disk. An imported poster
    newer than the kept picture is asked for again."""
    try:
        row = conn and conn.execute("SELECT folder FROM podcast_show WHERE id = ?", (show_id,)).fetchone()
    except sqlite3.Error:
        row = None
    if not row:
        return None
    folder, name = covers_dir / "podcasts", hashlib.sha1(row["folder"].encode()).hexdigest()[:20]
    poster = podcast_art.show_poster(podcast_art.default_art_root(str(db_path)), row["folder"])
    try:
        fresh = os.path.getmtime(poster) if poster else 0.0
    except OSError:
        fresh = 0.0
    kept, miss = folder / f"{name}.jpg", folder / f"{name}.miss"
    old = _file(kept)

    def settled():
        try:
            at = kept.stat().st_mtime
            if old and at >= fresh and now() - at < ART_TTL_S:
                return True
        except OSError:
            pass
        lines = artwork._lines(folder, miss.name)
        try:
            return bool(lines) and artwork._young(folder, miss.name, float(lines[0]), now) and miss.stat().st_mtime >= fresh
        except (OSError, ValueError):
            return False
    if settled():
        return old
    if link is None:
        return old or (_file(poster) if poster else None)
    if not _ART_TURN.acquire(timeout=1.5):
        return old or artwork.BUSY
    try:
        old = _file(kept)
        if settled():                             # another request settled it while this one waited
            return old
        try:
            code, data = link.raw("/podcasts/art", {"show": row["folder"]}, 40)
        except ServeError:
            code, data = 0, b""
        if code == 200 and artwork._is_image(data):
            artwork._put(folder, kept.name, data)
            return data
        artwork._put(folder, miss.name, f"{artwork.MISS_DEFINITIVE_S if code == 404 else artwork.MISS_SOFT_S}\n".encode())
        return old or (_file(poster) if poster else None)
    finally:
        _ART_TURN.release()
