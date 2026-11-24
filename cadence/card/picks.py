"""What goes on the FiiO card: checkbox rules per artist and per album, and the plan they make against the budget.

The unit is the library's own folder layout (`Artist/Album/NN - Title.ext`): an artist is the first folder of a file's
path, an album its parent folder. That is what the card scripts copy, and it covers files that were never linked to a
recording. An album rule beats its artist's rule; with neither, the setting card.default decides (exclude unless set,
because the library is bigger than the card).

The plan fills the budget in order: albums checked one by one, then albums checked through their artist, then albums
included only by the default; alphabetical within each. An album that does not fit is listed as "won't fit" and the
smaller ones after it still get their turn. Nothing here touches a card: the plan and its manifest are what a card
agent would copy, and copying never deletes."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from cadence.ledger.db import get_setting, log_event, set_setting

PROFILE = "fiio"
DEFAULT_KEY = "card.default"
BUDGET_KEY = "card.budget"
_RANK = {"album": 0, "artist": 1, "default": 2}
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)(i?B?)?\s*$", re.I)


class PickError(ValueError):
    pass


@dataclass
class Album:
    key: str            # 'Artist/Album' (the folder), or 'Artist' for files directly in an artist folder
    artist: str
    title: str
    files: int
    bytes: int
    lossy: int
    chosen: bool = False
    why: str = "default"   # 'album' | 'artist' | 'default': which rule decided
    fits: bool | None = None
    source_bytes: int = 0  # the library files; `bytes` is the estimated card copy (card/fiio.py)


def split(path: str) -> tuple[str, str]:
    """(artist key, album key) of a library-relative path."""
    parts = path.replace("\\", "/").strip("/").split("/")
    artist = parts[0]
    return artist, ("/".join(parts[:2]) if len(parts) > 2 else artist)


def default_mode(conn) -> str:
    return get_setting(conn, DEFAULT_KEY) or "exclude"


def set_default(conn, mode: str) -> None:
    if mode not in ("include", "exclude"):
        raise PickError("default must be include or exclude")
    set_setting(conn, DEFAULT_KEY, mode)
    log_event(conn, "card.default", None, f"Card default: {mode} anything without a rule", {"mode": mode})
    conn.commit()


def parse_size(text: str) -> int:
    """'110G', '110 GB', '500M', '118GiB' -> bytes (binary units: a card's GiB is what the OS shows)."""
    m = _SIZE.match(text or "")
    if not m:
        raise PickError(f"not a size: {text!r} (try 110G)")
    return int(float(m.group(1)) * 1024 ** " KMGT".index(m.group(2).upper() or " "))


def human(n: int | None) -> str:
    if n is None:
        return "no budget"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TiB"


DEFAULT_BUDGET = 115 * 1024 ** 3  # the owner's 128 GB card shows about 119 GiB on exFAT; ~4 GiB stays free


def budget(conn) -> int | None:
    """Bytes to fill: the setting, else DEFAULT_BUDGET; 'none' means no limit."""
    v = get_setting(conn, BUDGET_KEY)
    if v == "none":
        return None
    return int(v) if v else DEFAULT_BUDGET


def set_budget(conn, size: int | None) -> None:
    if size is None:
        set_setting(conn, BUDGET_KEY, "none")
    else:
        if size <= 0:
            raise PickError("budget must be more than 0")
        set_setting(conn, BUDGET_KEY, str(size))
    log_event(conn, "card.budget", None, f"Card budget: {human(size)}", {"bytes": size})
    conn.commit()


def albums(conn: sqlite3.Connection) -> list[Album]:
    """Every album folder in the ledger with its size, decided by the rules."""
    from cadence.card import fiio
    prof = fiio.profile(conn)
    out: dict[str, Album] = {}
    for r in conn.execute("SELECT path, size, lossy, codec, sample_rate, bit_depth, duration_s FROM file"):
        artist, key = split(r["path"])
        a = out.get(key)
        if a is None:
            title = key.split("/", 1)[1] if "/" in key else "(loose files)"
            a = out[key] = Album(key, artist, title, 0, 0, 0)
        a.files += 1
        a.source_bytes += r["size"] or 0
        a.bytes += fiio.estimate(r["size"], r["codec"], r["lossy"], r["sample_rate"], r["bit_depth"], r["duration_s"],
                                 prof)
        a.lossy += r["lossy"] == 1
    rules = {(r["scope"], r["key"]): r["mode"] for r in conn.execute(
        "SELECT scope, key, mode FROM card_pick WHERE profile = ?", (PROFILE,))}
    default = default_mode(conn)
    for a in out.values():
        for scope, k in (("album", a.key), ("artist", a.artist)):
            if (scope, k) in rules:
                a.chosen, a.why = rules[(scope, k)] == "include", scope
                break
        else:
            a.chosen, a.why = default == "include", "default"
    return sorted(out.values(), key=lambda a: (a.artist.casefold(), a.title.casefold()))


def plan(conn: sqlite3.Connection) -> dict:
    """{albums, chosen, fits, wont_fit, bytes, budget, default}: the chosen albums in fill order, each marked fits."""
    from cadence.card import fiio
    every = albums(conn)
    cap, max_tracks = budget(conn), fiio.profile(conn).max_tracks
    chosen = sorted((a for a in every if a.chosen), key=lambda a: (_RANK[a.why], a.key.casefold()))
    used = tracks = 0
    for a in chosen:  # bytes are the card copy's (estimated); the player's library also stops at max_tracks
        a.fits = (cap is None or used + a.bytes <= cap) and tracks + a.files <= max_tracks
        used += a.bytes if a.fits else 0
        tracks += a.files if a.fits else 0
    return {"albums": every, "chosen": chosen, "fits": [a for a in chosen if a.fits],
            "wont_fit": [a for a in chosen if not a.fits], "bytes": used, "budget": cap, "default": default_mode(conn),
            "tracks": tracks, "max_tracks": max_tracks}


def _known(conn, scope: str, key: str) -> bool:
    keys = {split(r[0])[0 if scope == "artist" else 1] for r in conn.execute("SELECT path FROM file")}
    return key in keys


def pick(conn: sqlite3.Connection, scope: str, key: str, mode: str | None) -> str:
    """Set (include / exclude) or clear (None) one rule; a line saying what changed. Checking or unchecking an artist
    clears the album rules under it, so the artist box means "all of them". A rule that only repeats what the album
    would get anyway is not kept, so the rules stay the ones the owner actually set."""
    if scope not in ("artist", "album"):
        raise PickError("scope must be artist or album")
    if mode not in ("include", "exclude", None):
        raise PickError("mode must be include, exclude or none")
    key = key.strip().strip("/")
    if not _known(conn, scope, key):
        raise PickError(f"no {scope} folder '{key}' in the library (names are folder names: Artist or Artist/Album)")
    if scope == "artist":
        conn.execute("DELETE FROM card_pick WHERE profile = ? AND scope = 'album' AND key LIKE ? ESCAPE '\\'",
                     (PROFILE, key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"))
    conn.execute("DELETE FROM card_pick WHERE profile = ? AND scope = ? AND key = ?", (PROFILE, scope, key))
    if mode is not None:
        inherited = _inherited(conn, key) if scope == "album" else default_mode(conn)
        if not (scope == "album" and inherited == mode):
            conn.execute("INSERT INTO card_pick(profile, scope, key, mode) VALUES (?, ?, ?, ?)",
                         (PROFILE, scope, key, mode))
    text = f"{scope} '{key}': " + ({"include": "on the card", "exclude": "off the card"}.get(mode) or "rule cleared")
    log_event(conn, "card.pick", key, f"Card: {text}", {"scope": scope, "mode": mode})
    conn.commit()
    return text


def _inherited(conn, album_key: str) -> str:
    row = conn.execute("SELECT mode FROM card_pick WHERE profile = ? AND scope = 'artist' AND key = ?",
                       (PROFILE, split(album_key + "/x")[0])).fetchone()
    return row["mode"] if row else default_mode(conn)


def manifest(conn: sqlite3.Connection) -> dict:
    """What a card agent should copy: the files of every album that fits, library-relative, with sizes."""
    p = plan(conn)
    keys = {a.key for a in p["fits"]}
    files = [{"path": r["path"], "size": r["size"]} for r in conn.execute("SELECT path, size FROM file ORDER BY path")
             if split(r["path"])[1] in keys]
    return {"profile": PROFILE, "budget": p["budget"], "bytes": p["bytes"], "albums": sorted(keys), "files": files,
            "wont_fit": [a.key for a in p["wont_fit"]]}
