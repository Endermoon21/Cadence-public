"""Music picked for you: artists you don't have, and albums you're missing by artists you play (`cadence for-you`).

It works like this:

  1. Seeds: the artists you played most in the last year (catalog/listening.py), topped up from your library by how many
     songs you own, so there are picks before there's any history.
  2. ListenBrainz says who gets played in the same sittings as each seed.
  3. An artist that several seeds lead to beats one only a single seed leads to. An artist everybody plays counts for
     less. Without that, the same few famous names follow from almost anything.
  4. Out go artists your library already has, artists you follow, and everything you said "Not for me" to.
  5. No seed gives more than PER_SEED picks. Each new artist comes with their most played album.

A refresh only replaces the picks if it found some. When ListenBrainz is down, yesterday's stay. Names from the providers
are untrusted text: they're stored and shown, never run or used as paths.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone

from cadence.catalog import listening
from cadence.identity.normalize import is_various, norm_artist, norm_title
from cadence.ledger.db import get_setting, log_event, set_setting
from cadence.sources.listenbrainz import ListenBrainzError, TokenRefused

SEEDS = 25
ARTISTS, ALBUMS = 12, 4
PER_SEED = 2
STATUS = "for_you.status"


def artist_key(name: str) -> str:
    return f"artist:{norm_artist(name)}"


def album_key(artist: str, title: str) -> str:
    return f"album:{norm_artist(artist)}:{norm_title(title)}"


def _library(conn: sqlite3.Connection) -> dict[str, dict]:
    """{norm name: {id, name, mbid, owned}} of every artist with a file."""
    return {r["norm_name"]: dict(r) for r in conn.execute(
        "SELECT a.id, a.name, a.norm_name, a.mbid, COUNT(DISTINCT COALESCE(rec.canon_id, rec.id)) AS owned "
        "FROM file f JOIN recording rec ON rec.id = f.recording_id JOIN artist a ON a.id = rec.artist_id "
        "GROUP BY a.id")}


def _songs(conn: sqlite3.Connection, artist_id: int, n: int = 3) -> list[str]:
    """Titles of a few owned songs to recognise the artist by, plain ones first."""
    return [r[0] for r in conn.execute(
        "SELECT rec.title FROM recording rec JOIN file f ON f.recording_id = rec.id WHERE rec.artist_id = ? GROUP BY rec.norm_title "
        "ORDER BY MIN(rec.variant IS NOT NULL OR rec.title LIKE '%(%' OR rec.title LIKE '%feat%'), MIN(rec.id) LIMIT ?", (artist_id, n))]


def _known(conn: sqlite3.Connection, library: dict[str, dict]) -> tuple[set[str], set[str]]:
    """(norm names, mbids) that are not new to the owner: in the library, followed, or another name of one of those."""
    names, ids = set(library), {a["mbid"] for a in library.values() if a["mbid"]}
    for r in conn.execute("SELECT norm_name, mbid FROM artist WHERE followed = 1"):
        names.add(r["norm_name"])
        ids.add(r["mbid"])
    have = {a["id"] for a in library.values()}
    names |= {r[0] for r in conn.execute("SELECT alias_norm, artist_id FROM artist_alias") if r[1] in have}
    return names, ids


def seeds(library: dict[str, dict], plays: dict[str, dict], limit: int = SEEDS) -> list[dict]:
    """[{norm, name, mbid, plays, weight, id}], the strongest first. A played artist always outweighs one that only
    sits in the library."""
    out = []
    for n in set(library) | set(plays):
        lib, p = library.get(n), plays.get(n)
        if is_various((p or lib)["name"]):
            continue
        weight = (1 + math.log1p(p["plays"]) if p else 0) + (0.1 * math.log1p(lib["owned"]) if lib else 0)
        out.append({"norm": n, "name": (lib or p)["name"], "mbid": (p or {}).get("mbid") or (lib or {}).get("mbid"),
                    "plays": p["plays"] if p else None, "weight": weight, "id": lib["id"] if lib else None})
    out.sort(key=lambda s: (-s["weight"], s["norm"]))
    return out[:limit]


def _fame(listeners: int) -> float:
    """What a pick's score is divided by: 1 for an artist few have played, about 2 at 10,000 listeners, 3 at 100,000."""
    return 1 + math.log10(1 + listeners / 1000)


def rank(found: dict[str, dict], listeners: dict[str, int], limit: int = ARTISTS) -> list[dict]:
    """The best `limit` of {mbid: {name, mbid, seeds}}, each seed standing for at most PER_SEED of them. A pick counts
    against its strongest seed that still has room, and that seed is named first."""
    for c in found.values():
        c["seeds"].sort(key=lambda s: -s["weight"])
        c["score"] = sum(s["weight"] for s in c["seeds"]) / _fame(listeners.get(c["mbid"], 0))
    used: dict[str, int] = {}
    out = []
    for c in sorted(found.values(), key=lambda c: (-c["score"], c["name"])):
        lead = next((s for s in c["seeds"] if used.get(s["norm"], 0) < PER_SEED), None)
        if lead is None:
            continue
        used[lead["norm"]] = used.get(lead["norm"], 0) + 1
        out.append({**c, "seeds": [lead] + [s for s in c["seeds"] if s is not lead]})
        if len(out) == limit:
            break
    return out


def _because(found: list[dict]) -> list[dict]:
    return [{"name": s["name"], "plays": s["plays"]} for s in found[:3]]


def _missing_albums(conn: sqlite3.Connection, seeds_: list[dict], gone: set[str]) -> list[dict]:
    """One album per played artist, newest first, that is out, wanted and not owned at all."""
    out = []
    for s in seeds_:
        if s["id"] is None or not s["plays"] or len(out) == ALBUMS:
            continue
        rows = conn.execute(
            "SELECT rel.id, rel.title, substr(rel.release_date, 1, 4) AS year FROM release rel WHERE rel.artist_id = ? "
            "AND rel.type = 'album' AND rel.role = 'own' AND rel.hidden_reason IS NULL AND COALESCE(rel.available, 1) = 1 "
            "AND rel.release_date <= date('now') AND EXISTS (SELECT 1 FROM track t WHERE t.release_id = rel.id) "
            "AND NOT EXISTS (SELECT 1 FROM track t JOIN recording rec ON rec.id = t.recording_id "
            "  JOIN recording r2 ON COALESCE(r2.canon_id, r2.id) = COALESCE(rec.canon_id, rec.id) "
            "  JOIN file f ON f.recording_id = r2.id WHERE t.release_id = rel.id) "
            "ORDER BY rel.release_date DESC, rel.id", (s["id"],)).fetchall()
        for r in rows:
            key = album_key(s["name"], r["title"])
            if key not in gone:
                out.append({"kind": "album", "key": key, "artist": s["name"], "mbid": s["mbid"], "album": r["title"],
                            "year": r["year"], "release_id": r["id"], "art": [], "because": _because([s]), "score": s["weight"]})
                break
    return out


def pick(conn: sqlite3.Connection, lb, plays: dict[str, dict]) -> list[dict]:
    """The picks, best first. Reads the ledger and asks ListenBrainz; writes nothing but its cache."""
    library = _library(conn)
    names, ids = _known(conn, library)
    gone = {r[0] for r in conn.execute("SELECT key FROM for_you_dismissed")}
    chosen = seeds(library, plays)
    found: dict[str, dict] = {}
    for s in chosen:
        mbid = s["mbid"] or (lb.find_artist(s["name"], _songs(conn, s["id"])) if s["id"] else None)
        if not mbid:
            continue
        ids.add(mbid)
        for a in lb.similar(mbid):
            n = norm_artist(a["name"])
            if n and n not in names and artist_key(a["name"]) not in gone and not is_various(a["name"]):
                found.setdefault(a["mbid"], {**a, "seeds": []})["seeds"].append(s)
    played = {s["norm"] for s in chosen if s["plays"]}  # played but not in the library: known to the owner all the same
    found = {m: c for m, c in found.items() if m not in ids and norm_artist(c["name"]) not in played}
    out = []
    for c in rank(found, lb.listeners(sorted(found)), limit=2 * ARTISTS):  # some have no album of their own
        albums = [a for a in lb.albums(c["mbid"]) if a["type"] in ("album", "ep")]
        if not albums:
            continue
        first = next((a for a in albums if a["type"] == "album"), albums[0])
        out.append({"kind": "artist", "key": artist_key(c["name"]), "artist": c["name"], "mbid": c["mbid"],
                    "album": first["title"], "year": first["year"], "release_id": None,
                    "art": [a["art"] for a in [first] + [a for a in albums if a is not first] if a["art"]][:5],
                    "because": _because(c["seeds"]), "score": c["score"]})
        if len(out) == ARTISTS:
            break
    return out + _missing_albums(conn, chosen, gone)


def refresh(conn: sqlite3.Connection, lb, *, http=None, env=None) -> dict:
    """Pick again and keep the result: {ok, error, count, sources}. Raises TokenRefused only; anything else that goes wrong
    keeps the picks there are and is recorded for the page."""
    kw = {} if env is None else {"env": env}
    status = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": False, "error": None, "sources": {}}
    picks: list[dict] = []
    try:
        plays, status["sources"] = listening.top_artists(lb, http=http, **kw)
        if plays:  # what is known stays when every place is quiet
            conn.execute("DELETE FROM artist_play")
            conn.executemany("INSERT INTO artist_play(norm_name, name, plays) VALUES (?, ?, ?)",
                             [(n, p["name"], p["plays"]) for n, p in plays.items()])
        picks = pick(conn, lb, plays)
        status["ok"] = bool(picks)
        if not picks:
            status["error"] = "ListenBrainz knows no one new for what you play yet"
    except TokenRefused as exc:
        status["error"] = str(exc)
        set_setting(conn, STATUS, json.dumps(status))
        conn.commit()
        raise
    except ListenBrainzError as exc:
        status["error"] = str(exc)
    if status["ok"]:
        conn.execute("DELETE FROM for_you")
        conn.executemany(
            "INSERT OR IGNORE INTO for_you(kind, key, artist, mbid, album, year, release_id, art, because, score) "
            "VALUES (:kind, :key, :artist, :mbid, :album, :year, :release_id, :art, :because, :score)",
            [{**p, "art": json.dumps(p["art"]), "because": json.dumps(p["because"])} for p in picks])
        log_event(conn, "for_you.picked", None, f"{len(picks)} picks from what you play", {"sources": status["sources"]})
    status["count"] = conn.execute("SELECT COUNT(*) FROM for_you").fetchone()[0]
    set_setting(conn, STATUS, json.dumps(status))
    conn.commit()
    return status


def current(conn: sqlite3.Connection) -> dict:
    """{picks, status}: what the pages show. A dismissed pick is left out at once, and so is an artist who has arrived in
    the library since. status is None until the first refresh."""
    names, _ = _known(conn, _library(conn))
    picks = []
    for r in conn.execute("SELECT * FROM for_you WHERE key NOT IN (SELECT key FROM for_you_dismissed) "
                          "ORDER BY kind = 'album', score DESC, id"):
        if r["kind"] == "artist" and norm_artist(r["artist"]) in names:
            continue
        picks.append({**dict(r), "art": json.loads(r["art"]), "because": json.loads(r["because"])})
    raw = get_setting(conn, STATUS)
    return {"picks": picks, "status": json.loads(raw) if raw else None}


def dismiss(conn: sqlite3.Connection, pick_id: int) -> str | None:
    """ "Not for me": the pick goes and never comes back. Its label, or None when there is no such pick."""
    r = conn.execute("SELECT key, kind, artist, album FROM for_you WHERE id = ?", (pick_id,)).fetchone()
    if r is None:
        return None
    label = r["artist"] if r["kind"] == "artist" else f"{r['artist']} - {r['album']}"
    conn.execute("INSERT OR IGNORE INTO for_you_dismissed(key, label) VALUES (?, ?)", (r["key"], label))
    log_event(conn, "for_you.dismissed", label, f"not for me: {label}")
    conn.commit()
    return label


def restore(conn: sqlite3.Connection, name: str) -> int:
    """Take a "Not for me" back by the label `dismiss` gave. How many were."""
    n = conn.execute("DELETE FROM for_you_dismissed WHERE label = ? COLLATE NOCASE", (name,)).rowcount
    conn.commit()
    return n
