"""What the Add page's orbit shows from the ledger: what you have by a name, one artist's albums, and what to look at before you
type anything (the picks, and albums you're missing). It only reads, like data.py.

A thing on a ring is an artist or an album. An album carries one letter per song (wall.py's: owned, missing, lossy), so the
page can cut the gaps into its cover. An artist carries a few of their albums, and those covers make the record that stands
for them. `key` names a thing the same way whether the ledger or a catalogue found it, so the two answers fold into one.
"""
from __future__ import annotations

import re
import sqlite3

from cadence.web import data, feed
from cadence.web.wall import _CID, _LIVE, MISSING

_ART = re.compile(r"[a-z]/[A-Za-z0-9_-]{16,250}")
ARTISTS_MAX, ALBUMS_MAX = 10, 30
DISCS = 5              # covers in an artist's record
GAPS_STARTED, GAPS_NEW = 9, 16
PLAYED = 8             # artists you play, on the inner ring


def _key(artist: str, title: str = "") -> str:
    from cadence.catalog.suggest import album_key
    return "|".join(album_key(artist, title)) if title else album_key(artist, "")[0]


def _albums(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    """Album things for rows of {id, title, artist, artist_id, year, type}."""
    songs = feed._songs(conn, {r["id"] for r in rows})
    return [{"kind": "album", "key": _key(r["artist"], r["title"]), "id": r["id"], "title": r["title"], "artist": r["artist"],
             "artist_id": r["artist_id"], "year": r["year"] or "", "type": r["type"] or "", "have": songs.get(r["id"], {}).get("have", "")}
            for r in rows]


def _artists(conn: sqlite3.Connection, ids: list[int]) -> list[dict]:
    """Artist things for ledger artists, in the order asked: songs owned and in all, and the albums their record is made of,
    the one you have most of first. `partial`: not followed, so there may be albums Cadence was never told about."""
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    owned = {r[0] for r in conn.execute(
        f"SELECT DISTINCT {_CID} FROM file f JOIN recording rec ON rec.id = f.recording_id JOIN track t ON t.recording_id = rec.id "
        f"JOIN release rel ON rel.id = t.release_id WHERE rel.artist_id IN ({marks})", ids)}
    songs: dict[int, set[int]] = {i: set() for i in ids}
    albums: dict[int, dict[int, list]] = {i: {} for i in ids}
    for aid, rid, cid, title, cover, kind in conn.execute(
            f"SELECT rel.artist_id, rel.id, {_CID}, rel.title, rel.cover IS NOT NULL, rel.type FROM track t JOIN release rel ON rel.id = t.release_id "
            f"JOIN recording rec ON rec.id = t.recording_id WHERE {_LIVE} AND rel.artist_id IN ({marks})", ids):
        songs[aid].add(cid)
        a = albums[aid].setdefault(rid, [rid, 0, 0, title, cover, kind])
        a[1] += cid in owned
        a[2] += 1
    names = {r["id"]: r for r in conn.execute(f"SELECT id, name, followed FROM artist WHERE id IN ({marks})", ids)}
    out = []
    for i in ids:
        if i not in names:
            continue
        best: dict[str, list] = {}                      # one edition of each album
        for a in sorted(albums[i].values(), key=lambda a: (-a[1], -a[4], a[0])):
            best.setdefault(_key(names[i]["name"], a[3]), a)
        top = sorted(best.values(), key=lambda a: (-a[4], a[5] != "album", -a[1] / a[2], -a[2], a[0]))[:DISCS]
        out.append({"kind": "artist", "key": _key(names[i]["name"]), "id": i, "name": names[i]["name"], "partial": not names[i]["followed"], "owned": len(songs[i] & owned), "total": len(songs[i]),
                    "albums": len(best), "discs": [a[:3] for a in top]})
    return out


def find(conn: sqlite3.Connection | None, q: str) -> list[dict]:
    """Artists, then albums, of yours that have every word of `q`."""
    if conn is None or not q:
        return []
    return _artists(conn, [a["id"] for a in data.find_artists(conn, q, ARTISTS_MAX)]) + _albums(conn, data.find_releases(conn, q, limit=ALBUMS_MAX))


def album(conn: sqlite3.Connection | None, artist: str, title: str) -> dict | None:
    """The one album of yours (owned or only known) with this name."""
    if conn is None or not artist or not title:
        return None
    want = _key(artist, title)                          # not by the title's words: the ledger folds "(Deluxe Edition)" away
    return next(iter(_albums(conn, [r for r in data.find_releases(conn, artist=artist, limit=500) if r["key"] == want][:1])), None)


def artist(conn: sqlite3.Connection | None, name: str) -> dict | None:
    """The artist of yours with this name, and all their albums."""
    if conn is None or not name:
        return None
    hit = next((a for a in data.find_artists(conn, name, 5) if data.fold_eq(a["name"], name)), None)
    if hit is None:
        return None
    return {"artist": _artists(conn, [hit["id"]])[0], "albums": _albums(conn, data.find_releases(conn, artist=hit["name"], limit=120))}


def things(rows) -> list[dict]:
    """The catalogues' suggestions (catalog/suggest.py, read from serve) as things on a ring. They are strangers' words: only
    known fields of the right kind get through."""
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name, title, by = (_text(r.get(k)) for k in ("name", "title", "artist"))
        album_ = r.get("kind") == "album"
        if not ((title and by) if album_ else name):
            continue
        key = _key(by, title) if album_ else _key(name)
        if (album_, key) in seen:
            continue
        seen.add((album_, key))
        more = {"art": [a for a in r.get("art") or [] if isinstance(a, str) and _ART.fullmatch(a)][:4],
                "sources": [x for x in r.get("sources") or [] if x in ("tidal", "musicbrainz", "ytm")]}
        out.append({"kind": "album", "key": key, "id": 0, "title": title, "artist": by, "artist_id": 0, "year": _text(r.get("year"))[:4],
                    "type": _text(r.get("type"))[:20].lower(), "have": "", **more} if album_ else
                   {"kind": "artist", "key": key, "id": 0, "name": name, "owned": 0, "total": 0, "albums": 0, "discs": [], "detail": _text(r.get("detail")),
                    "tidal_id": r["tidal_id"] if type(r.get("tidal_id")) is int else 0, **more})
    return out


def _text(v) -> str:
    return " ".join(str(v).split())[:200] if isinstance(v, (str, int)) and not isinstance(v, bool) else ""


def known(conn: sqlite3.Connection | None, rows: list[dict]) -> dict[str, dict]:
    """{key: thing} for the catalogues' rows that are in the ledger after all, so the page shows them as yours."""
    out: dict[str, dict] = {}
    if conn is None:
        return out
    names: dict[str, dict | None] = {}
    for r in rows:
        name = r["artist"] if r["kind"] == "album" else r["name"]
        who = _key(name)
        if who not in names:
            names[who] = next((a for a in data.find_artists(conn, name, 3) if _key(a["name"]) == who), None)
        hit = names[who]
        if hit is None:
            continue
        if r["kind"] == "artist":
            out[r["key"]] = _artists(conn, [hit["id"]])[0]
        elif mine := album(conn, hit["name"], r["title"]):
            out[r["key"]] = mine
    return out


def gaps(conn: sqlite3.Connection | None) -> list[dict]:
    """Albums by your artists with songs missing: ones you have begun, the nearest to whole first, then ones you have nothing
    of, by the artists you have most of. No artist takes more than two places in a row of either."""
    if conn is None:
        return []
    owned = {r[0] for r in conn.execute(f"SELECT DISTINCT {_CID} FROM file f JOIN recording rec ON rec.id = f.recording_id")}
    rel: dict[int, dict] = {}
    for r in conn.execute(f"SELECT rel.id, rel.title, rel.type, substr(rel.release_date, 1, 4) AS year, a.id AS artist_id, a.name AS artist, {_CID} AS cid "
                          "FROM track t JOIN release rel ON rel.id = t.release_id JOIN artist a ON a.id = rel.artist_id "
                          f"JOIN recording rec ON rec.id = t.recording_id WHERE {_LIVE} AND rel.type IN ('album', 'ep') "
                          "AND (rel.release_date IS NULL OR rel.release_date <= date('now'))"):       # what is not out yet is not missing: see New releases
        a = rel.setdefault(r["id"], {**dict(r), "n": 0, "got": 0})
        a["n"] += 1
        a["got"] += r["cid"] in owned
    best: dict[tuple, dict] = {}
    for a in rel.values():
        k = (a["artist_id"], _key(a["artist"], a["title"]))
        if k not in best or (a["got"], a["n"]) > (best[k]["got"], best[k]["n"]):
            best[k] = a
    have: dict[int, int] = {}
    for a in best.values():
        have[a["artist_id"]] = have.get(a["artist_id"], 0) + a["got"]

    def take(rows: list[dict], n: int) -> list[dict]:
        seen: dict[int, int] = {}
        out = []
        for a in rows:
            seen[a["artist_id"]] = seen.get(a["artist_id"], 0) + 1
            if seen[a["artist_id"]] <= 2:
                out.append(a)
        return out[:n]
    begun = sorted((a for a in best.values() if 0 < a["got"] < a["n"]), key=lambda a: (a["n"] - a["got"], -a["n"], a["id"]))
    fresh = sorted((a for a in best.values() if not a["got"] and have[a["artist_id"]]), key=lambda a: (-have[a["artist_id"]], a["type"] != "album", -a["n"], a["id"]))
    return _albums(conn, take(begun, GAPS_STARTED) + take(fresh, GAPS_NEW))


def picks(conn: sqlite3.Connection | None) -> dict:
    """{played, picks, state, at}: the artists the picks come from, and the picks. A pick is an artist or album thing with
    `pick` (its number, for "Not for me") and `why` (keys of the artists it comes from, the strongest first); an artist's says
    which album to `start` with and has pictures of their albums in `art`.
    state: off (never asked: nothing is set up), old (the last try failed; these are the ones from before), none (every pick
    is used up) or ok."""
    from cadence.catalog import foryou
    from cadence.identity.normalize import norm_artist
    out: dict = {"played": [], "picks": [], "state": "off", "at": None}
    if conn is None:
        return out
    try:
        now = foryou.current(conn)
    except sqlite3.OperationalError:                    # a ledger from before the picks
        return out
    st = now["status"]
    if st is None:
        return out
    seeds: dict[str, dict] = {}
    for p in now["picks"]:
        for b in p["because"]:
            seeds.setdefault(norm_artist(b["name"]), b)
    ids = dict(conn.execute(f"SELECT norm_name, id FROM artist WHERE norm_name IN ({','.join('?' * len(seeds))})", list(seeds)).fetchall()) if seeds else {}
    mine = {a["id"]: a for a in _artists(conn, list(ids.values()))}
    order = sorted(seeds, key=lambda n: -(seeds[n]["plays"] or 0))
    for n in order[:PLAYED]:
        a = mine.get(ids.get(n)) or {"kind": "artist", "key": _key(seeds[n]["name"]), "id": 0, "name": seeds[n]["name"], "owned": 0, "total": 0, "albums": 0, "discs": []}
        out["played"].append({**a, "plays": seeds[n]["plays"]})
    shown = {a["key"] for a in out["played"]}
    owned = {r["id"]: r for r in _albums(conn, [{"id": p["release_id"], "title": p["album"], "artist": p["artist"], "artist_id": ids.get(norm_artist(p["artist"]), 0),
                                                 "year": p["year"], "type": "album"} for p in now["picks"] if p["kind"] == "album" and p["release_id"]])}
    for p in now["picks"]:
        why = list(dict.fromkeys(b["name"] for b in p["because"]))
        more = {"pick": p["id"], "why": why, "from": [k for k in map(_key, why) if k in shown]}
        if p["kind"] == "album":
            if (a := owned.get(p["release_id"])) and not a["have"].strip(MISSING):
                out["picks"].append({**a, **more})
        else:
            out["picks"].append({"kind": "artist", "key": _key(p["artist"]), "id": 0, "name": p["artist"], "owned": 0, "total": 0, "albums": 0, "discs": [],
                                 "art": [f"m/{m}" for m in p["art"]], "start": p["album"], "year": p["year"] or "", **more})
    out["at"] = st.get("at")
    out["state"] = "none" if not out["picks"] else "ok" if st.get("ok") else "old"
    return out

