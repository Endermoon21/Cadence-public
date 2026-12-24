"""What goes on your player's card: the checkbox rules per artist and per album, and the plan they make against the budget.

The card is the one for the current device (cadence/card/devices.py). The unit is your library's own folder layout
(`Artist/Album/NN - Title.ext`): an artist is the first folder of a file's path, and an album is its parent folder. That's
what the card scripts copy, and it covers files that were never linked to a recording.

An album rule beats its artist's rule. If there's neither, the setting card.default decides. It's "exclude" unless you set
it, because the library is bigger than the card.

The plan fills the budget in this order: albums you checked one by one, then albums checked through their artist, then
albums that are only in because of the default. It's alphabetical within each. An album that doesn't fit is listed as
"won't fit", and the smaller ones after it still get their turn. Nothing here touches a card. The plan and its manifest
are what a card agent would copy, and copying never deletes.

Podcasts ride along (cadence/podcasts.py). You tick a registered show per player, and only as a whole show. It's filled
into the budget AFTER the music, so podcasts never change the music plan. card_pick's CHECK only allows the scopes artist
and album (there's no migration for this), so a ticked show is the setting `card.<device>.podcast.<folder>` = '1'.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from cadence.card import devices
from cadence.ledger.db import get_setting, log_event, set_setting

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


def _profile(conn) -> str:
    """The ledger profile of card_pick rows: the current device's id."""
    return devices.device(conn).id


def _key(conn, name: str) -> str:
    return devices.setting_key(devices.device(conn), name)


def default_mode(conn) -> str:
    return get_setting(conn, _key(conn, "default")) or "exclude"


def set_default(conn, mode: str) -> None:
    if mode not in ("include", "exclude"):
        raise PickError("default must be include or exclude")
    set_setting(conn, _key(conn, "default"), mode)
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


DEFAULT_BUDGET = devices.DEVICES["fiio"].default_budget  # the FiiO's (128 GB card); each device has its own default


def budget(conn) -> int | None:
    """Bytes to fill: the device's setting, else the device's default_budget; 'none' means no limit."""
    v = get_setting(conn, _key(conn, "budget"))
    if v == "none":
        return None
    return int(v) if v else devices.device(conn).default_budget


def set_budget(conn, size: int | None) -> None:
    if size is None:
        set_setting(conn, _key(conn, "budget"), "none")
    else:
        if size <= 0:
            raise PickError("budget must be more than 0")
        set_setting(conn, _key(conn, "budget"), str(size))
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
        "SELECT scope, key, mode FROM card_pick WHERE profile = ?", (_profile(conn),))}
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
    """{albums, chosen, fits, wont_fit, bytes, budget, default, tracks, max_tracks, device, label, track_warn, warn,
    podcasts, podcasts_wont_fit, podcast_bytes, podcast_files, total_bytes}: the chosen albums in fill order, each marked
    fits. Ticked podcast shows come after the albums (a show is whole or not at all). `bytes` is the music's alone (what
    'N albums, X bytes' shows), `podcast_bytes` the shows', `total_bytes` their sum (what the budget is checked against);
    tracks include the shows that fit."""
    from cadence.card import fiio
    every = albums(conn)
    dev = devices.device(conn)
    cap, max_tracks = budget(conn), fiio.profile(conn).max_tracks
    chosen = sorted((a for a in every if a.chosen), key=lambda a: (_RANK[a.why], a.key.casefold()))
    used = tracks = 0
    for a in chosen:  # bytes are the card copy's (estimated); the player's library also stops at max_tracks
        a.fits = (cap is None or used + a.bytes <= cap) and tracks + a.files <= max_tracks
        used += a.bytes if a.fits else 0
        tracks += a.files if a.fits else 0
    music_bytes = used
    pods, pods_wont, pod_bytes, pod_files = [], [], 0, 0
    for s in (s for s in podcast_shows(conn) if s["included"]):  # after the music: what is left of the budget
        s["fits"] = cap is None or used + s["bytes"] <= cap
        (pods if s["fits"] else pods_wont).append(s)
        if s["fits"]:
            used, tracks, pod_bytes, pod_files = used + s["bytes"], tracks + s["episodes"], pod_bytes + s["bytes"], \
                pod_files + s["episodes"]
    warn = (f"The {dev.label} FAQ gives {dev.track_warn:,} tracks for the library database; check albums still all "
            "show on the player" if dev.track_warn and tracks > dev.track_warn else None)
    return {"albums": every, "chosen": chosen, "fits": [a for a in chosen if a.fits],
            "wont_fit": [a for a in chosen if not a.fits], "bytes": music_bytes, "total_bytes": used, "budget": cap, "default": default_mode(conn),
            "tracks": tracks, "max_tracks": max_tracks, "device": dev.id, "label": dev.label,
            "track_warn": dev.track_warn, "warn": warn, "podcasts": pods, "podcasts_wont_fit": pods_wont,
            "podcast_bytes": pod_bytes, "podcast_files": pod_files}


# ---- podcasts (the shows registered in cadence/podcasts.py) ----

def _device(conn, device) -> devices.Device:
    """The player a podcast tick belongs to: None is the current one, else a Device or its id."""
    if device is None:
        return devices.device(conn)
    if isinstance(device, devices.Device):
        return device
    if device not in devices.DEVICES:
        raise PickError(f"unknown player '{device}'")
    return devices.DEVICES[device]


def _podcast_key(dev: devices.Device, folder: str) -> str:
    return devices.setting_key(dev, "podcast." + folder)


# an episode counts only when its path really is under its show's folder (the card path is built from that)
_SHOW_EPISODES = "e.show_id = s.id AND substr(e.path, 1, length(s.folder) + 1) = s.folder || '/'"


def podcast_shows(conn: sqlite3.Connection, device=None) -> list[dict]:
    """[{folder, name, episodes, bytes, included}] of every registered show, by name: `included` is the player's tick
    (default: not on the card). `bytes` is the episodes' size on disk: they are copied as they are, never transcoded."""
    dev = _device(conn, device)
    return [{"folder": r["folder"], "name": r["name"], "episodes": r["episodes"], "bytes": r["bytes"],
             "included": get_setting(conn, _podcast_key(dev, r["folder"])) == "1"}
            for r in conn.execute(
                "SELECT s.folder, s.name, COUNT(e.id) AS episodes, COALESCE(SUM(e.size), 0) AS bytes FROM podcast_show s "
                f"LEFT JOIN podcast_episode e ON {_SHOW_EPISODES} GROUP BY s.id ORDER BY lower(s.name), s.id")]


def _podcast_rule(conn, dev: devices.Device, folder: str, include: bool) -> None:
    key = _podcast_key(dev, folder)
    if include:
        set_setting(conn, key, "1")
    else:
        conn.execute("DELETE FROM setting WHERE key = ?", (key,))


def pick_podcast(conn: sqlite3.Connection, device, folder: str, include: bool) -> str:
    """Put a registered show on the player's card (include) or take it off; a line saying what changed. The folder
    must be a registered show's folder name; logged like the album picks (event card.pick)."""
    dev = _device(conn, device)
    if not isinstance(folder, str) or not conn.execute("SELECT 1 FROM podcast_show WHERE folder = ?", (folder,)).fetchone():
        raise PickError(f"no podcast show with the folder '{folder}' (register it on the Podcasts page first)")
    _podcast_rule(conn, dev, folder, include)
    text = f"podcast '{folder}': " + ("on the card" if include else "off the card")
    log_event(conn, "card.pick", folder, f"Card: {text}",
              {"scope": "podcast", "mode": "include" if include else "exclude", "device": dev.id})
    conn.commit()
    return text


def _known(conn, scope: str, key: str) -> bool:
    keys = {split(r[0])[0 if scope == "artist" else 1] for r in conn.execute("SELECT path FROM file")}
    return key in keys


def pick(conn: sqlite3.Connection, scope: str, key: str, mode: str | None) -> str:
    """Set (include / exclude) or clear (None) one rule; a line saying what changed. Checking or unchecking an artist
    clears the album rules under it, so the artist box means "all of them". A rule that only repeats what the album
    would get anyway is not kept, so the rules stay the ones the owner actually set."""
    if scope not in ("artist", "album", "podcast"):
        raise PickError("scope must be artist, album or podcast")
    if mode not in ("include", "exclude", None):
        raise PickError("mode must be include, exclude or none")
    if scope == "podcast":  # a show is whole or not at all: anything but include takes it off
        return pick_podcast(conn, None, key, mode == "include")
    key = key.strip().strip("/")
    if not _known(conn, scope, key):
        raise PickError(f"no {scope} folder '{key}' in the library (names are folder names: Artist or Artist/Album)")
    _rule(conn, scope, key, mode)
    text = f"{scope} '{key}': " + ({"include": "on the card", "exclude": "off the card"}.get(mode) or "rule cleared")
    log_event(conn, "card.pick", key, f"Card: {text}", {"scope": scope, "mode": mode})
    conn.commit()
    return text


def _rule(conn, scope: str, key: str, mode: str | None) -> None:
    if scope == "artist":
        conn.execute("DELETE FROM card_pick WHERE profile = ? AND scope = 'album' AND (key = ? OR key LIKE ? ESCAPE '\\')",
                     (_profile(conn), key, key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"))
    conn.execute("DELETE FROM card_pick WHERE profile = ? AND scope = ? AND key = ?", (_profile(conn), scope, key))
    if mode is not None:
        inherited = _inherited(conn, key) if scope == "album" else default_mode(conn)
        if not (scope == "album" and inherited == mode):
            conn.execute("INSERT INTO card_pick(profile, scope, key, mode) VALUES (?, ?, ?, ?)",
                         (_profile(conn), scope, key, mode))


MAX_CHANGES = 20000


def pick_many(conn: sqlite3.Connection, changes: list[tuple[str, str, str]]) -> list[list[str]]:
    """Several picks at once, all or none: [(scope, key, include | exclude), ...]. Returns the rules every touched artist
    and show had before, which `restore` puts back (Undo). Logged as one event."""
    if not changes or len(changes) > MAX_CHANGES:
        raise PickError(f"between 1 and {MAX_CHANGES} changes at a time")
    known = {"artist": set(), "album": set(), "podcast": {r[0] for r in conn.execute("SELECT folder FROM podcast_show")}}
    for r in conn.execute("SELECT path FROM file"):
        artist, album = split(r[0])
        known["artist"].add(artist)
        known["album"].add(album)
    for scope, key, mode in changes:
        if scope not in known or mode not in ("include", "exclude"):
            raise PickError("each change needs a scope (artist, album or podcast) and a mode (include or exclude)")
        if key not in known[scope]:
            raise PickError(f"no {scope} folder '{key}' in the library")
    before = _rules(conn, {split(k + "/x")[0] for s, k, _ in changes if s != "podcast"}, {k for s, k, _ in changes if s == "podcast"})
    dev = devices.device(conn)
    for scope, key, mode in changes:
        if scope == "podcast":
            _podcast_rule(conn, dev, key, mode == "include")
        else:
            _rule(conn, scope, key, mode)
    on = sum(m == "include" for _, _, m in changes)
    what = [f"{n} {w} the card" for n, w in ((on, "put on"), (len(changes) - on, "taken off")) if n]
    log_event(conn, "card.pick", changes[0][1] if len(changes) == 1 else None, "Card: " + ", ".join(what),
              {"changes": [list(c) for c in changes[:200]], "count": len(changes)})
    conn.commit()
    return before


def _rules(conn, artists: set[str], shows: set[str]) -> list[list[str]]:
    """[[scope, key, mode]] as they stand; an artist or show with no rule is there with mode '' so that `restore` knows
    it had none."""
    out = [["artist", a, ""] for a in sorted(artists)]
    out += [[r["scope"], r["key"], r["mode"]] for r in conn.execute(
        "SELECT scope, key, mode FROM card_pick WHERE profile = ? ORDER BY scope = 'album', key", (_profile(conn),))
            if split(r["key"] + "/x")[0] in artists]
    dev = devices.device(conn)
    return out + [["podcast", f, "include" if get_setting(conn, _podcast_key(dev, f)) == "1" else ""] for f in sorted(shows)]


def restore(conn: sqlite3.Connection, rules: list) -> None:
    """Put back what `pick_many` returned."""
    if not isinstance(rules, list) or len(rules) > 2 * MAX_CHANGES or not all(
            isinstance(r, list) and len(r) == 3 and all(isinstance(v, str) for v in r)
            and r[0] in ("artist", "album", "podcast") and r[2] in ("include", "exclude", "") for r in rules):
        raise PickError("that is not a list of rules")
    dev, prof = devices.device(conn), _profile(conn)
    shows = {r[0] for r in conn.execute("SELECT folder FROM podcast_show")}
    for scope, key, mode in rules:
        if scope == "podcast":
            if key in shows:
                _podcast_rule(conn, dev, key, mode == "include")
        elif not mode:
            _rule(conn, "artist", split(key + "/x")[0], None)
    for scope, key, mode in rules:
        if scope != "podcast" and mode:
            conn.execute("INSERT OR REPLACE INTO card_pick(profile, scope, key, mode) VALUES (?, ?, ?, ?)", (prof, scope, key, mode))
    log_event(conn, "card.pick", None, "Card: the last change was undone", {"rules": len(rules)})
    conn.commit()


def _inherited(conn, album_key: str) -> str:
    row = conn.execute("SELECT mode FROM card_pick WHERE profile = ? AND scope = 'artist' AND key = ?",
                       (_profile(conn), split(album_key + "/x")[0])).fetchone()
    return row["mode"] if row else default_mode(conn)


def manifest(conn: sqlite3.Connection) -> dict:
    """What a card agent should copy: the files of every album that fits, library-relative, with sizes. `podcasts` are
    the episodes of the ticked shows that fit (never in `files`: they are copied as they are, not transcoded): `path` is
    where they go under the card copy, `src` where they are under the podcasts folder."""
    p = plan(conn)
    keys = {a.key for a in p["fits"]}
    files = [{"path": r["path"], "size": r["size"]} for r in conn.execute("SELECT path, size FROM file ORDER BY path")
             if split(r["path"])[1] in keys]
    podcasts = [{"show": s["folder"], "path": f"Podcasts/{s['folder']}/{r['path'][len(s['folder']) + 1:]}",
                 "src": r["path"], "size": r["size"]}
                for s in p["podcasts"] for r in conn.execute(
                    "SELECT e.path, e.size FROM podcast_episode e JOIN podcast_show s ON s.folder = ? "
                    f"WHERE {_SHOW_EPISODES} ORDER BY e.path", (s["folder"],))]
    return {"profile": _profile(conn), "budget": p["budget"], "bytes": p["bytes"], "albums": sorted(keys), "files": files,
            "wont_fit": [a.key for a in p["wont_fit"]], "podcasts": podcasts}
