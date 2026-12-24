"""What the two drawn pages show: the Library's wall of covers and the Home record. It only reads, like data.py.

The wall draws one tile per artist and cuts its cover into one square per song, so it needs every artist's songs at once.
`report.library_summary` asks the ledger several questions per artist. Here it's a few set-based queries for all of them, and
each artist's songs travel as runs ("a12b4c" = 12 owned, 4 missing, 1 owned only as a lossy file). The counting rules are the
report's: a song is a recording cluster on the artist's own, visible releases, and it's owned when any file is linked to it.
"""
from __future__ import annotations

import json
import sqlite3
from itertools import groupby

from cadence.web import data

_CID = "COALESCE(rec.canon_id, rec.id)"
_LIVE = "rel.role = 'own' AND rel.hidden_reason IS NULL"
HAVE, MISSING, LOSSY = "a", "b", "c"
HOME_MAX = 15          # sleeves on the Home record, per group


def _owned(conn: sqlite3.Connection) -> dict[int, str]:
    """{song: HAVE, or LOSSY when no lossless file of it exists} for every song with a file."""
    return {r[0]: LOSSY if r[1] else HAVE for r in conn.execute(
        f"SELECT {_CID}, MIN(COALESCE(f.lossy, 0)) FROM file f JOIN recording rec ON rec.id = f.recording_id GROUP BY 1")}


def _runs(states: str) -> str:
    out = []
    for k, g in groupby(states):
        n = sum(1 for _ in g)
        out.append(k if n == 1 else f"{k}{n}")
    return "".join(out)


def _letter(norm_name: str, name: str) -> str:
    """The letter an artist is filed under ("The Beatles" may be filed under B); '#' for anything that is not A to Z."""
    import unicodedata
    for ch in unicodedata.normalize("NFKD", norm_name or name or ""):
        if ch.isalnum():
            return ch.upper() if ch.isascii() and ch.isalpha() else "#"
    return "#"


def artists(conn: sqlite3.Connection | None, photos: bool = False) -> list[list]:
    """Every artist, A to Z: [id, name, letter, releases, songs, owned, lossy, runs, cover release id or 0, when their newest
    file arrived, plays in the last year, 1 when Cadence does not know which Tidal artist they are or 2 when it found none]. With `photos` on, an artist with a MusicBrainz id gets "artist/<id>" instead of the release id, so
    the page asks for their photo."""
    if conn is None:
        return []
    own = _owned(conn)
    songs: dict[int, dict[int, None]] = {}            # artist -> songs, in the order they came out
    for aid, cid in conn.execute(
            f"SELECT rel.artist_id, {_CID} FROM track t JOIN release rel ON rel.id = t.release_id "
            f"JOIN recording rec ON rec.id = t.recording_id WHERE {_LIVE} "
            "ORDER BY rel.artist_id, rel.release_date IS NULL, rel.release_date, rel.id, t.disc, t.number"):
        songs.setdefault(aid, {}).setdefault(cid)
    releases = dict(conn.execute(f"SELECT rel.artist_id, COUNT(DISTINCT COALESCE(rel.group_key, rel.id)) FROM release rel WHERE {_LIVE} GROUP BY 1").fetchall())
    art = dict(conn.execute(f"SELECT rel.artist_id, MAX(rel.id) FROM release rel WHERE {_LIVE} AND rel.cover IS NOT NULL GROUP BY 1").fetchall())
    art.update(data.artist_art(conn))                 # better: the release you own most of
    added, plays = data.artist_added(conn), data.artist_plays(conn)
    out = []
    for a in conn.execute("SELECT id, name, norm_name, tidal_match, mbid FROM artist ORDER BY norm_name"):
        s = "".join(own.get(c, MISSING) for c in songs.get(a["id"], ()))
        lossy = s.count(LOSSY)
        out.append([a["id"], a["name"], _letter(a["norm_name"], a["name"]), releases.get(a["id"], 0), len(s), s.count(HAVE) + lossy,
                    lossy, _runs(s), f"artist/{a['id']}" if photos and a["mbid"] else art.get(a["id"], 0), added.get(a["id"], 0), plays.get(a["id"], 0),
                    {"ambiguous": 1, "none": 2}.get(a["tidal_match"], 0)])
    return out


def find(conn: sqlite3.Connection | None, q: str, limit: int = 24) -> list[dict]:
    """Albums for the Library's search: {id, title, artist, artist_id, year, type, runs}, best match first. A word of `q` has to
    be in the title: an artist who only matches by name is on the wall already."""
    from cadence.identity.normalize import fold
    words = fold(q).split()
    if conn is None or not words:
        return []
    rows = [r for r in data.find_releases(conn, q, limit=limit * 4) if any(t.startswith(w) for t in fold(r["title"]).split() for w in words)
            and not all(any(t.startswith(w) for t in fold(r["artist"]).split()) for w in words)][:limit]
    if not rows:
        return []
    marks = ",".join("?" * len(rows))
    songs: dict[int, dict[int, None]] = {}
    for rid, cid in conn.execute(f"SELECT t.release_id, {_CID} FROM track t JOIN recording rec ON rec.id = t.recording_id "
                                 f"WHERE t.release_id IN ({marks}) ORDER BY t.release_id, t.disc, t.number, t.id", [r["id"] for r in rows]):
        songs.setdefault(rid, {}).setdefault(cid)
    own = _owned(conn)
    return [{"id": r["id"], "title": r["title"], "artist": r["artist"], "artist_id": r["artist_id"], "year": r["year"] or "", "type": r["type"] or "",
             "runs": _runs("".join(own.get(c, MISSING) for c in songs.get(r["id"], ())))} for r in rows]


# ---- Home ----------------------------------------------------------------------------------------------------------

def _folder(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _release_of(conn: sqlite3.Connection, folder: str) -> sqlite3.Row | None:
    """The release an album folder holds: the one whose title is the folder's, else the one most of its files are on."""
    from cadence.identity.normalize import norm_title
    if not folder:
        return None
    rows = conn.execute(
        "SELECT rel.id, rel.title, a.name AS artist, COUNT(*) AS n FROM file f JOIN track t ON t.recording_id = f.recording_id "
        f"JOIN release rel ON rel.id = t.release_id JOIN artist a ON a.id = rel.artist_id WHERE {_LIVE} AND f.path > ? AND f.path < ? "
        "GROUP BY rel.id ORDER BY n DESC, COALESCE(rel.num_tracks, 0), rel.id", (folder + "/", folder + "0")).fetchall()
    want = norm_title(folder.rsplit("/", 1)[-1])
    return next((r for r in rows if norm_title(r["title"]) == want), rows[0] if rows else None)


def _landed(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """[(album folder, when its newest song arrived)], newest first. Downloads are in the event log; a library that never
    downloaded anything falls back to the dates of its files."""
    seen: dict[str, str] = {}
    for sql in ("SELECT subject, at FROM event_log WHERE kind = 'fetch.placed' ORDER BY at DESC, id DESC LIMIT 1500",
                "SELECT path, datetime(mtime, 'unixepoch') FROM file WHERE mtime > 0 ORDER BY mtime DESC LIMIT 1500"):
        for path, at in conn.execute(sql):
            if path and _folder(path):
                seen.setdefault(_folder(path), at)
        if seen:
            break
    return list(seen.items())


def _new(conn: sqlite3.Connection) -> list[dict]:
    out, seen = [], set()
    for folder, at in _landed(conn):
        r = _release_of(conn, folder)
        if r is None or r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append({"id": r["id"], "title": r["title"], "artist": r["artist"], "at": at})
        if len(out) == HOME_MAX:
            break
    return out


def _releases(conn: sqlite3.Connection) -> list[dict]:
    """New releases you do not have all of: what is out first, then what is coming."""
    feed = data.new_releases(conn, days=30, show="missing", limit=60)
    rows = [r for g in feed["groups"] for r in g["items"]]
    rows.sort(key=lambda r: r["upcoming"])
    waits = {r[0] for r in conn.execute("SELECT o.id FROM release_wish w JOIN release r ON r.id = w.release_id JOIN release o "
                                        "ON o.artist_id = r.artist_id AND o.norm_title = r.norm_title WHERE w.gave_up = 0")}
    return [{"id": r["id"], "title": r["title"], "artist": r["artist"], "date": r["date"][:10], "upcoming": r["upcoming"],
             "owned": r["owned"], "total": r["total"], "wait": r["id"] in waits} for r in rows[:HOME_MAX]]


def _coming(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for j in data.activity(conn, limit=60)["jobs"]:
        if j["kind"] != "fetch" or len(out) == HOME_MAX:
            continue
        name, title = j["artist"], j["target"].split(" - ", 1)[-1].strip()
        found = data.find_releases(conn, artist=name, album=title, limit=1) if name and title else []
        out.append({"id": found[0]["id"] if found else 0, "title": title or j["target"], "artist": name, "running": j["state"] == "running",
                    "done": j["done"], "total": j["total"], "place": j["place"], "stalled": j["stalled"]})
    return out


def _card(conn: sqlite3.Connection) -> dict:
    """What the player card is waiting for: ticked albums that fit and are not on it yet (as of the last time it was in)."""
    from cadence.card import picks, session
    cs = data.card_session(conn) or {"state": "none", "active": False}
    row = conn.execute("SELECT uuid, CAST((julianday('now') - julianday(last_seen)) * 86400 AS INTEGER) AS age FROM card "
                       "ORDER BY last_seen DESC LIMIT 1").fetchone()
    out = {"known": row is not None, "age": row["age"] if row else None, "state": cs["state"], "in": bool(cs["active"]),
           "free": cs.get("free"), "progress": cs.get("progress"), "count": 0, "albums": []}
    if row is None:
        return out
    have = {session._nfc(r[0]) for r in conn.execute("SELECT path FROM card_album WHERE card_uuid = ?", (row["uuid"],))}
    todo = [a for a in picks.plan(conn)["fits"] if session._nfc(a.key) not in have]
    out["count"] = len(todo)
    for a in todo[:HOME_MAX]:
        r = _release_of(conn, a.key)
        out["albums"].append({"id": r["id"] if r else 0, "title": r["title"] if r else a.title, "artist": r["artist"] if r else a.artist})
    return out


def _for_you(conn) -> dict:
    """What ListenBrainz suggests from what you play, an album each: an artist's pick is the album to start with."""
    from cadence.web import orbit
    p = orbit.picks(conn)
    out = []
    for r in p["picks"][:HOME_MAX]:
        album = r["kind"] == "album"
        out.append({"pick": r["pick"], "id": r["id"] if album else 0, "title": r["title"] if album else r["start"] or r["name"],
                    "artist": r["artist"] if album else r["name"], "album": bool(album or r["start"]), "art": r.get("art", []), "why": r["why"][:2]})
    return {"state": p["state"], "picks": out}


def home(conn: sqlite3.Connection | None) -> dict | None:
    """The five groups on the Home record. A group that cannot be read is empty, never an error page."""
    if conn is None:
        return None
    out = {}
    for key, fn, empty in (("new", _new, []), ("for_you", _for_you, {"state": "off", "picks": []}), ("releases", _releases, []), ("coming", _coming, []),
                           ("card", _card, {"known": False, "state": "none", "in": False, "count": 0, "albums": []})):
        try:
            out[key] = fn(conn)
        except (sqlite3.Error, json.JSONDecodeError):
            out[key] = empty
    return out
