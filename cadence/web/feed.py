"""What the Activity wall shows: one entry per album, newest first, with every song and whether it's in your library. It only
reads, like data.py.

An entry is a download (`job` row), or an album whose songs were placed without one (the scheduled fetch), found through the
`fetch.placed` lines of the event log. A placed song is committed to the ledger one at a time, so a square that's lit on the
wall is a song that's really there.

The page asks again every couple of seconds while something is coming in. So the slow part (which release a name or a folder
is) gets remembered in `memo`, a dict the app keeps.
"""
from __future__ import annotations

import json
import re
import sqlite3

from cadence.web import data, wall

HISTORY_MAX = 60        # finished albums on the wall
LINE_MAX = 60           # albums shown waiting; the whole number is sent as well
LOG_MAX = 40            # lines of "What happened"
_DISCOGRAPHY = re.compile(r"^discography \((.*)\)$")
_STILL_MISSING = re.compile(r"done, but (\d+) of")
_COUNTED = re.compile(r"\b(?:downloading|album) (\d+)/(\d+)")
_PHASES = {"queued": "waiting", "search": "looking", "download": "in", "verify": "checking", "tag": "landing", "place": "landing",
           "starting": "starting"}


def _phase(stage: str) -> str:
    """What a running download is doing, from its free-text stage (see inbox/server.py _Job)."""
    if stage in _PHASES:
        return _PHASES[stage]
    if stage.startswith("cancelling"):
        return "stopping"
    if stage.startswith("waiting"):
        return "waiting"
    if "trying another source" in stage:
        return "looking"
    return "in" if "downloading" in stage or stage.startswith("album ") else "starting"


def _names(target: str) -> tuple[str, str, str]:
    """A job's target as (artist, title, note): "Ann - Blue (Tidal)" is Ann's Blue."""
    artist, title = (x.strip() for x in target.split(" - ", 1)) if " - " in target else ("", target)
    if m := _DISCOGRAPHY.match(title):
        return artist, "Discography", m[1]
    return artist, title.removesuffix(" (Tidal)"), ""


def _find(conn: sqlite3.Connection, artist: str, title: str, memo: dict) -> int:
    """The release a job's names mean, or 0. Only an equal title counts: a near miss would show another album's songs."""
    from cadence.identity.normalize import norm_title
    if not artist or not title:
        return 0
    key = ("name", artist, title)
    found = memo.get(key)
    if found is None:
        hits = data.find_releases(conn, artist=artist, album=title, limit=5)
        found = memo[key] = next((h["id"] for h in hits if norm_title(h["title"]) == norm_title(title)), 0)
    return found


def _starts(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """The `album.get` lines (a download that began, with its release and where it comes from) by "artist/title"."""
    out: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT id, at, subject, data_json FROM event_log WHERE kind = 'album.get' ORDER BY id DESC LIMIT 300"):
        try:
            d = json.loads(r["data_json"] or "{}")
        except ValueError:
            d = {}
        if isinstance(d, dict):
            out.setdefault((r["subject"] or "").casefold(), []).append(
                {"event": r["id"], "at": r["at"], "release": d.get("release_id") or 0, "peer": d.get("peer") or "", "source": d.get("source") or ""})
    return out


def _jobs(conn: sqlite3.Connection, memo: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """(running, waiting, finished) downloads. A finished one is left out when the same album was asked for again."""
    starts = _starts(conn)
    cols = f"id, kind, target, stage, state, error, created_at, updated_at, {data._AGE.format(c='updated_at')} AS idle"
    rows = conn.execute(f"SELECT {cols} FROM job WHERE state = 'running' ORDER BY id").fetchall()
    rows += conn.execute(f"SELECT {cols} FROM job WHERE state = 'queued' ORDER BY COALESCE(seq, id), id LIMIT ?", (LINE_MAX,)).fetchall()
    rows += conn.execute(f"SELECT {cols} FROM job WHERE state IN ('done', 'failed', 'cancelled') ORDER BY updated_at DESC, id DESC LIMIT ?",
                         (HISTORY_MAX * 2,)).fetchall()
    run, line, past, seen = [], [], [], set()
    for r in rows:
        artist, title, note = _names(r["target"])
        same = (artist.casefold(), title.casefold())
        if r["state"] in ("done", "failed", "cancelled"):
            if same in seen or len(past) == HISTORY_MAX:
                continue
        seen.add(same)
        stage = r["stage"] or ""
        began = next((s for s in starts.get(f"{artist}/{title}".casefold(), ()) if r["created_at"] <= s["at"] <= r["updated_at"]), None)
        count = _COUNTED.search(stage)
        done, total = (int(count[1]), int(count[2])) if count and int(count[2]) else (None, None)
        left = _STILL_MISSING.search(stage)
        it = {"key": f"j{r['id']}", "job": r["id"], "st": {"running": "run", "queued": "wait", "failed": "fail", "cancelled": "cancel"}.get(r["state"], "done"),
              "title": title or "A download", "artist": artist, "note": note, "at": r["updated_at"], "from": r["created_at"],
              "release": (began and began["release"]) or _find(conn, artist, title, memo), "can_cancel": r["kind"] == "fetch" and r["state"] in ("running", "queued")}
        if note:                                               # a whole discography has no cover of its own: borrow one of theirs
            it["artist_id"], it["art"] = _artist(conn, artist)
        if it["st"] == "run":
            it.update(phase=_phase(stage), done=done, total=total, stalled=r["idle"] if r["idle"] > 600 else 0, tidal="Tidal" in stage or "(Tidal)" in r["target"],
                      peer=_peer(conn, began), eta=_eta(conn, began, done, total))
            run.append(it)
        elif it["st"] == "wait":
            line.append(it)
        else:
            it.update(error=r["error"] or "", left=int(left[1]) if left else 0)
            past.append(it)
    return run, line, past


def _artist(conn: sqlite3.Connection, name: str) -> tuple[int, int]:
    """(artist id, a release of theirs that has a cover), 0 for what is not there."""
    row = conn.execute("SELECT a.id, MAX(rel.id) FROM artist a LEFT JOIN release rel ON rel.artist_id = a.id AND rel.cover IS NOT NULL "
                       f"AND {wall._LIVE} WHERE a.name = ? GROUP BY a.id", (name,)).fetchone()
    return (row[0], row[1] or 0) if row else (0, 0)


def _peer(conn: sqlite3.Connection, began: dict | None) -> str:
    """Who the songs come from right now: the first peer, or the one it moved on to."""
    if not began or not began["peer"]:
        return ""
    row = conn.execute("SELECT data_json FROM event_log WHERE id > ? AND kind = 'album.retry' ORDER BY id DESC LIMIT 1", (began["event"],)).fetchone()
    try:
        return str(json.loads(row[0])["to"]) if row else began["peer"]
    except (ValueError, KeyError, TypeError):
        return began["peer"]


def _eta(conn: sqlite3.Connection, began: dict | None, done: int | None, total: int | None) -> int | None:
    """Seconds left, at the pace of the songs that have landed so far; None until one has."""
    if not began or done is None or not total:
        return None
    n, spent = conn.execute("SELECT COUNT(*), CAST((julianday(MAX(at)) - julianday(?)) * 86400 AS INTEGER) FROM event_log "
                            "WHERE id > ? AND kind = 'fetch.placed'", (began["at"], began["event"])).fetchone()
    return round(spent / n * max(0, total - done)) if n and spent and spent > 0 else None


def _landed(conn: sqlite3.Connection, memo: dict, jobs: list[dict]) -> list[dict]:
    """Albums that got songs without a download of their own on the wall: what the scheduled fetch placed."""
    out: dict[int, dict] = {}
    for folder, at in _folders(conn):
        key = ("folder", folder)
        r = memo.get(key)
        if r is None:
            row = wall._release_of(conn, folder)
            r = memo[key] = (row["id"], row["title"], row["artist"]) if row else (0, "", "")
        if not r[0] or r[0] in out:
            continue
        if any(j["release"] == r[0] and j["from"] <= at and (j["st"] == "run" or at <= j["at"]) for j in jobs):
            continue
        out[r[0]] = {"key": f"r{r[0]}", "job": 0, "st": "done", "title": r[1], "artist": r[2], "note": "", "at": at, "from": at, "release": r[0],
                     "can_cancel": False, "error": "", "left": 0, "folder": folder}
        if len(out) == HISTORY_MAX:
            break
    return list(out.values())


def _folders(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for path, at in conn.execute("SELECT subject, at FROM event_log WHERE kind = 'fetch.placed' ORDER BY id DESC LIMIT 1500"):
        if path and (folder := wall._folder(path)):
            seen.setdefault(folder, at)
    return list(seen.items())


def _songs(conn: sqlite3.Connection, releases: set[int]) -> dict[int, dict]:
    """{release: {"songs": [titles], "have": "aab..."}} in track order, with wall.py's letters."""
    out: dict[int, dict] = {}
    ids = sorted(r for r in releases if r)
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT t.release_id AS rid, {wall._CID} AS cid, t.title FROM track t JOIN recording rec ON rec.id = t.recording_id "
                        f"WHERE t.release_id IN ({marks}) ORDER BY t.release_id, t.disc, t.number, t.id", ids).fetchall()
    owned = {r[0]: wall.LOSSY if r[1] else wall.HAVE for r in conn.execute(
        f"SELECT {wall._CID}, MIN(COALESCE(f.lossy, 0)) FROM file f JOIN recording rec ON rec.id = f.recording_id WHERE {wall._CID} IN "
        f"(SELECT {wall._CID} FROM track t JOIN recording rec ON rec.id = t.recording_id WHERE t.release_id IN ({marks})) GROUP BY 1", ids)}
    for r in rows:
        it = out.setdefault(r["rid"], {"songs": [], "have": ""})
        it["songs"].append(r["title"])
        it["have"] += owned.get(r["cid"], wall.MISSING)
    return out


def _card(conn: sqlite3.Connection) -> dict | None:
    """The player card while it is in (or just was), or None when there is nothing to say about it."""
    cs = data.card_session(conn)
    if not cs or not cs["show"]:
        return None
    pr = cs["progress"] or {}
    out = {k: cs[k] for k in ("state", "title", "status", "label", "free", "note", "can_sync")}
    out.update(pct=pr.get("pct"), done=pr.get("done"), total=pr.get("total"), bytes=pr.get("bytes"), bytes_total=pr.get("bytes_total"),
               stale=bool(pr.get("stale")), albums=[])
    if cs["state"] in ("waiting", "requested", "ready", "copying"):
        out["albums"] = [a["id"] for a in wall._card(conn)["albums"] if a["id"]]
    return out


def activity(conn: sqlite3.Connection | None, memo: dict | None = None) -> dict:
    """{items, waiting, card}: what is coming in, the line, then what came before, newest first."""
    out: dict = {"items": [], "waiting": 0, "card": None}
    if conn is None:
        return out
    memo = {} if memo is None else memo
    top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM release").fetchone()[0]
    if memo.get("releases") != top or len(memo) > 5000:       # a new release may be the one a name meant
        memo.clear()
        memo["releases"] = top
    run, line, past = _jobs(conn, memo)
    past = sorted(past + _landed(conn, memo, run + past), key=lambda i: i["at"], reverse=True)[:HISTORY_MAX]
    items = run + line + past
    songs = _songs(conn, {i["release"] for i in items})
    for i in items:
        i.update(songs.get(i["release"], {"songs": [], "have": ""}))
    out.update(items=items, waiting=conn.execute("SELECT COUNT(*) FROM job WHERE state = 'queued'").fetchone()[0])
    try:
        out["card"] = _card(conn)
    except (sqlite3.Error, json.JSONDecodeError):
        pass                                                   # the card is an extra: the downloads still show
    return out


def log(conn: sqlite3.Connection | None, job: int = 0, folder: str = "") -> list[dict]:
    """The event log's own lines about one download, or about one album folder, oldest first."""
    if conn is None:
        return []
    kinds = "(kind LIKE 'fetch.%' OR kind LIKE 'album.%' OR kind LIKE 'search.%' OR kind LIKE 'dsd.%')"
    if folder:
        rows = conn.execute(f"SELECT at, message FROM event_log WHERE {kinds} AND subject > ? AND subject < ? ORDER BY id DESC LIMIT ?",
                            (folder + "/", folder + "0", LOG_MAX)).fetchall()
        return [dict(r) for r in reversed(rows)]
    j = conn.execute("SELECT target, state, error, created_at, updated_at FROM job WHERE id = ?", (job,)).fetchone()
    if j is None:
        return []
    artist, title, _ = _names(j["target"])
    out = [{"at": j["created_at"], "message": "You asked for it."}]
    if j["state"] == "queued":
        return out
    named = [n.casefold() for n in (artist, title) if n]
    # one download runs at a time, but others may have run while this one waited: keep the lines that name it
    rows = conn.execute(f"SELECT at, kind, subject, message FROM event_log WHERE {kinds} AND at BETWEEN ? AND datetime(?, '+5 seconds') "
                        "ORDER BY id DESC LIMIT 400", (j["created_at"], j["updated_at"])).fetchall()
    about = [{"at": r["at"], "message": r["message"]} for r in rows
             if r["kind"] == "album.retry" or any(n in f"{r['subject'] or ''} {r['message']}".casefold() for n in named)]
    out += reversed(about[:LOG_MAX])
    if j["state"] == "failed" and j["error"]:
        out.append({"at": j["updated_at"], "message": f"It stopped: {j['error']}."})
    elif j["state"] == "cancelled":
        out.append({"at": j["updated_at"], "message": "You cancelled it."})
    return out
