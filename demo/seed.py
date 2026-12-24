"""Builds the demo's library: a normal Cadence ledger, filled with the made-up music in data.py.

Dates are worked out from today, so "new this week" and "out in three weeks" stay true however long the demo has been up.
There are no audio files anywhere. The ledger only says there are.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import uuid
from pathlib import Path

from cadence.card import picks
from cadence.catalog.suggest import album_key
from cadence.catalog import foryou
from cadence.identity.normalize import norm_artist, norm_title
from cadence.ledger import db, naming

from demo import art, data

CARD = "DEMO-CARD"
DEVICE = "hiby_r3proii"
CATALOGUE_ARTIST_ID = 500     # ids of catalogue artists and albums are fixed, so a cover file means the same album
CATALOGUE_RELEASE_ID = 1000   # in every visitor's copy


def token(*words: str) -> str:
    """A stable made-up id, in the shape Tidal and MusicBrainz ids have."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "cadence-demo/" + "/".join(words)))


def _rng(*words) -> random.Random:
    return random.Random(hashlib.sha256("|".join(map(str, words)).encode()).digest())


def stamp(seconds_ago: float = 0) -> str:
    """A ledger timestamp (UTC), this many seconds before now."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)).strftime("%Y-%m-%d %H:%M:%S")


def released(artist: str, title: str, when) -> str:
    today = dt.datetime.now(dt.timezone.utc).date()
    if isinstance(when, str):
        return (today + dt.timedelta(days=int(when[:-1]))).isoformat()
    r = _rng(artist, title)
    return f"{when}-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}"


def catalogue() -> dict[tuple[str, str], dict]:
    """{(artist, title): {rid, artist_id, type, year, n}} for every album only the pretend catalogues know."""
    out, rid = {}, CATALOGUE_RELEASE_ID
    for i, (artist, albums) in enumerate(data.CATALOGUE):
        for title, kind, year, n in albums:
            out[(artist, title)] = {"rid": rid, "artist_id": CATALOGUE_ARTIST_ID + i, "type": kind, "year": year, "n": n}
            rid += 1
    return out


def add_artist(conn, name: str, *, artist_id: int | None = None, followed: bool = False) -> int:
    aid = conn.execute("INSERT INTO artist(id, name, norm_name, followed, tidal_match, catalog_synced_at, mbid) "
                       "VALUES (?, ?, ?, ?, 'auto', ?, ?)",
                       (artist_id, name, norm_artist(name), int(followed), stamp(3600), token("artist", name))).lastrowid
    conn.execute("UPDATE artist SET tidal_id = ? WHERE id = ?", (500000 + aid, aid))
    return aid


def add_release(conn, artist_id: int, artist: str, title: str, kind: str, date: str, n: int, *, rid: int | None = None) -> int:
    """One album with its songs. Nothing is owned yet."""
    rid = conn.execute("INSERT INTO release(id, artist_id, title, norm_title, type, release_date, num_tracks, num_volumes, "
                       "available, cover) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?)",
                       (rid, artist_id, title, norm_title(title), kind, date, n, token("cover", artist, title))).lastrowid
    conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, 'tidal', ?)", (rid, str(rid)))
    r = _rng("songs", artist, title)
    for number, song in enumerate(data.song_titles(r, n), 1):
        secs = r.randint(132, 318)
        rec = conn.execute("INSERT INTO recording(isrc, artist_id, title, norm_title, duration_s) VALUES (?, ?, ?, ?, ?)",
                           (f"DEMO{rid:05d}{number:03d}", artist_id, song, norm_title(song), secs)).lastrowid
        conn.execute("INSERT INTO track(release_id, recording_id, tidal_id, number, title, duration_s, available) "
                     "VALUES (?, ?, ?, ?, ?, ?, 1)", (rid, rec, rid * 100 + number, number, song, secs))
    return rid


def songs(conn, release_id: int) -> list[dict]:
    """The songs of an album in order, each with whether you have a file of it and whether that file is lossy."""
    rows = conn.execute(
        "SELECT t.number, t.title, t.duration_s AS seconds, t.recording_id AS rec, r.artist_id, r.isrc, "
        "rel.title AS album, rel.release_date AS date, a.name AS artist, f.id AS file_id, f.lossy "
        "FROM track t JOIN recording r ON r.id = t.recording_id JOIN release rel ON rel.id = t.release_id "
        "JOIN artist a ON a.id = rel.artist_id LEFT JOIN file f ON f.recording_id = t.recording_id "
        "WHERE t.release_id = ? GROUP BY t.id ORDER BY t.number", (release_id,)).fetchall()
    return [dict(x) for x in rows]


def size_of(seconds: int, quality: str) -> int:
    return int(seconds * {"hires": 350_000, "flac": 118_000, "mp3": 24_000, "mp3hi": 40_000}[quality])


def place(conn, song: dict, quality: str, *, ago: float = 0, source: str = "tidal") -> str:
    """Put a file of this song in the library (or swap a lossy one for it). Returns its path."""
    lossy = quality.startswith("mp3")
    ext = ".mp3" if lossy else ".flac"
    path = naming.album_dir(song["artist"], song["album"]) + "/" + naming.track_file(song["number"], song["title"], ext)
    depth, rate = {"hires": (24, 96000), "flac": (16, 44100)}.get(quality, (None, 44100))
    bitrate = {"mp3": 192_000, "mp3hi": 320_000}.get(quality, 2_800_000 if quality == "hires" else 940_000)
    got = {"mp3": "MP3 192", "mp3hi": "MP3 320", "hires": "FLAC 24/96", "flac": "FLAC 16/44.1"}[quality]
    row = {"path": path, "artist_id": song["artist_id"], "recording_id": song["rec"], "match": "isrc", "source": source,
           "codec": ext[1:], "sample_rate": rate, "bit_depth": depth, "bitrate": bitrate, "duration_s": song["seconds"],
           "size": size_of(song["seconds"], quality), "mtime": int(dt.datetime.now(dt.timezone.utc).timestamp() - ago),
           "has_art": 1, "tag_title": song["title"], "tag_artist": song["artist"], "tag_albumartist": song["artist"],
           "tag_album": song["album"], "tag_track": str(song["number"]), "tag_date": (song["date"] or "")[:4],
           "tag_isrc": song["isrc"], "quality_requested": "LOSSLESS", "lossy": int(lossy), "quality_received": got,
           "seen_at": stamp(ago)}
    conn.execute("DELETE FROM file WHERE recording_id = ?", (song["rec"],))
    conn.execute(f"INSERT INTO file({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    return path


def covers(folder: Path) -> None:
    """Draw every picture the demo can ask for, once."""
    (folder / "remote").mkdir(parents=True, exist_ok=True)
    (folder / "podcasts").mkdir(parents=True, exist_ok=True)

    def draw(path: Path, name: str) -> None:
        if not path.exists():
            path.write_bytes(art.cover(name))

    albums = []
    rid = 0
    for artist, _, own in data.LIBRARY:
        for title, *_ in own:
            rid += 1
            albums.append((rid, artist, title))
    albums += [(c["rid"], artist, title) for (artist, title), c in catalogue().items()]
    for rid, artist, title in albums:
        draw(folder / f"{rid}.jpg", f"{artist}/{title}")
        (folder / f"{rid}.src").write_text(f"tidal:{token('cover', artist, title)}\n")
    for (artist, title) in catalogue():
        for kind in ("g", "m"):
            draw(folder / "remote" / f"{kind}-{token('art', artist, title)}.jpg", f"{artist}/{title}")
    for show, *_ in data.PODCASTS:
        draw(folder / "podcasts" / (hashlib.sha1(show.encode()).hexdigest()[:20] + ".jpg"), "podcast/" + show)


def _job(conn, target: str, state: str, ago: float, *, stage: str, error: str | None = None) -> None:
    conn.execute("INSERT INTO job(kind, target, stage, state, attempts, error, created_at, updated_at) "
                 "VALUES ('fetch', ?, ?, ?, 1, ?, ?, ?)", (target, stage, state, error, stamp(ago + 140), stamp(ago)))


def _event(conn, kind: str, subject: str | None, message: str, ago: float, extra: dict | None = None) -> None:
    conn.execute("INSERT INTO event_log(at, kind, subject, message, data_json) VALUES (?, ?, ?, ?, ?)",
                 (stamp(ago), kind, subject, message, json.dumps(extra) if extra else None))


# albums that "came in" lately, with how many hours ago: they're what Home and Activity show
RECENT = [("Dovetail Arcade", "Attract Mode", 170), ("Quillfen", "Reedwork", 130), ("Hollow Kettle Choir", "Porcelain Weather", 98),
          ("Glasshouse Relay", "Tomato Signal", 74), ("Mossweather", "Fern Index", 52), ("Nine Paper Herons", "Estuary", 29),
          ("Yusra Vail", "Small Hours", 19), ("Saltglass Motel", "Room Eleven", 3)]


def build(path: str | Path) -> None:
    """A fresh demo ledger at `path` (which mustn't exist yet)."""
    conn = db.connect(path)
    db.migrate(conn)
    releases: dict[tuple[str, str], int] = {}
    recent = {(a, t): h for a, t, h in RECENT}
    for artist, followed, albums in data.LIBRARY:
        aid = add_artist(conn, artist, followed=followed)
        for title, kind, when, n, state in albums:
            rid = releases[(artist, title)] = add_release(conn, aid, artist, title, kind, released(artist, title, when), n)
            if state == "none":
                continue
            r = _rng("own", artist, title)
            tracks = songs(conn, rid)
            if state == "some":
                gone = set(r.sample(range(len(tracks)), min(len(tracks) - 1, r.randint(2, 4))))
                tracks = [s for i, s in enumerate(tracks) if i not in gone]
            quality = state if state in ("hires", "mp3", "mp3hi") else "flac"
            ago = recent.get((artist, title), r.randint(12, 700) * 24) * 3600
            for s in tracks:
                place(conn, s, quality, ago=ago, source="legacy" if quality.startswith("mp3") else r.choice(["tidal", "soulseek"]))

    for artist, title, hours in RECENT:
        rid = releases[(artist, title)]
        ago = hours * 3600
        _event(conn, "album.get", f"{artist}/{title}", f"Getting {title} by {artist}", ago + 120,
               {"release_id": rid, "peer": "quiet_heron", "source": "soulseek"})
        for i, s in enumerate(x for x in songs(conn, rid) if x["file_id"]):
            file = conn.execute("SELECT path FROM file WHERE id = ?", (s["file_id"],)).fetchone()[0]
            _event(conn, "fetch.placed", file, f"Placed {s['title']}", ago + 100 - i * 8)
        _job(conn, f"{artist} - {title}", "done", ago, stage="done")
    _job(conn, "Copperplate Summer - Blotting Paper", "failed", 46 * 3600, stage="download",
         error="the person sharing it went offline")
    _job(conn, "Dovetail Arcade - Coin Door", "cancelled", 90 * 3600, stage="queued")
    _event(conn, "fetch.error", None, "A Soulseek download failed: the person sharing it went offline", 46 * 3600)
    _event(conn, "catalog.sync", None, "Checked your followed artists for new releases", 3600)

    # one artist Cadence can't tell apart yet, so there's something to decide
    conn.execute("UPDATE artist SET tidal_match = 'ambiguous', tidal_id = NULL, tidal_candidates = ? WHERE name = ?",
                 (json.dumps([{"id": 700001, "name": "Amber Tollbooth"}, {"id": 700002, "name": "Amber Tollbooth"}]),
                  "Amber Tollbooth"))

    _picks_and_wishes(conn, releases)
    _trash(conn, releases)
    _podcasts(conn)
    _card(conn)
    conn.commit()
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()


def _picks_and_wishes(conn, releases) -> None:
    for name, plays in data.PLAYS.items():
        conn.execute("INSERT INTO artist_play(norm_name, name, plays) VALUES (?, ?, ?)", (norm_artist(name), name, plays))
    cat = catalogue()
    for i, (artist, album, seed) in enumerate(data.PICKS_ARTISTS):
        conn.execute("INSERT INTO for_you(kind, key, artist, mbid, album, year, art, because, score) "
                     "VALUES ('artist', ?, ?, ?, ?, ?, ?, ?, ?)",
                     ("artist:" + norm_artist(artist), artist, token("artist", artist), album, str(cat[(artist, album)]["year"]),
                      json.dumps([token("art", a, t) for a, t in cat if a == artist]),
                      json.dumps([{"name": seed, "plays": data.PLAYS[seed]}]), 10 - i))
    for i, (artist, album) in enumerate([("Low Tide Almanac", "Littoral"), ("Hollow Kettle Choir", "Saucer Songs")]):
        key = "album:" + ":".join(album_key(artist, album))
        conn.execute("INSERT INTO for_you(kind, key, artist, album, year, release_id, because, score) "
                     "VALUES ('album', ?, ?, ?, '2023', ?, ?, ?)",
                     (key, artist, album, releases[(artist, album)],
                      json.dumps([{"name": artist, "plays": data.PLAYS[artist]}]), 5 - i))
    db.set_setting(conn, foryou.STATUS, json.dumps({"at": stamp(7200), "ok": True}))
    conn.execute("INSERT INTO release_wish(release_id) VALUES (?)", (releases[("Velka Sundry", "Pressed Flowers")],))


def _trash(conn, releases) -> None:
    """A few lossy songs deleted last week, so the Trash has something to put back."""
    missing = [s for s in songs(conn, releases[("Oddment Harbor", "Bottle Post")]) if not s["file_id"]]
    for s in missing:
        place(conn, s, "mp3", ago=400 * 24 * 3600, source="legacy")
    ids = [s["file_id"] for s in songs(conn, releases[("Oddment Harbor", "Bottle Post")])
           if s["rec"] in {m["rec"] for m in missing}]
    trash(conn, ids, ago=6 * 24 * 3600)


def trash(conn, file_ids: list[int], *, ago: float = 0) -> dict:
    """Move ledger files to the Trash (the ledger side of it: there's nothing on a disk to move)."""
    rows = [dict(r) for i in file_ids for r in conn.execute("SELECT * FROM file WHERE id = ?", (i,))]
    if not rows:
        return {"batch": None, "moved": 0, "bytes": 0}
    total = sum(r["size"] or 0 for r in rows)
    batch = conn.execute("INSERT INTO trash_batch(created_at, note, n_files, bytes) VALUES (?, 'deleted from the web', ?, ?)",
                         (stamp(ago), len(rows), total)).lastrowid
    for r in rows:
        conn.execute("INSERT INTO trash_item(batch_id, path, trash_path, size, file_row) VALUES (?, ?, ?, ?, ?)",
                     (batch, r["path"], f"{batch}/{r['path']}", r["size"] or 0, json.dumps(r)))
        conn.execute("DELETE FROM file WHERE id = ?", (r["id"],))
    return {"batch": batch, "moved": len(rows), "bytes": total}


def _podcasts(conn) -> None:
    for show, count, _, words in data.PODCASTS:
        sid = conn.execute("INSERT INTO podcast_show(name, folder) VALUES (?, ?)", (show, show)).lastrowid
        add_episodes(conn, sid, show, count, words)


def add_episodes(conn, show_id: int, show: str, count: int, words: list[str]) -> None:
    r = _rng("podcast", show)
    today = dt.datetime.now(dt.timezone.utc).date()
    for n in range(1, count + 1):
        word = words[(n - 1) % len(words)]
        title = word if n <= len(words) else f"{word}, Part {(n - 1) // len(words) + 1}"
        secs = r.randint(1100, 3300)
        conn.execute("INSERT INTO podcast_episode(show_id, path, title, season, number, published, duration_s, size, codec, "
                     "added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'mp3', ?)",
                     (show_id, f"{show}/{n:03d} - {title}.mp3", title, 1 + (n - 1) // 20, n,
                      (today - dt.timedelta(days=(count - n) * 7 + 2)).isoformat(), secs, secs * 12_000,
                      stamp((count - n) * 7 * 24 * 3600)))


def _card(conn) -> None:
    """A HiBy card that's plugged in, with most of the picked music already on it."""
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES (?, 'MUSIC', ?, ?)", (CARD, 256_000_000_000, stamp()))
    for artist in ("Saltglass Motel", "Yusra Vail", "Hollow Kettle Choir", "Nine Paper Herons", "Mossweather", "Velka Sundry",
                   "Ferro & the Night Ferries", "Low Tide Almanac", "Quillfen", "Dovetail Arcade", "The Lantern Cartographers"):
        picks.pick(conn, "artist", naming.clean(artist).rstrip(". "), "include")
    for show, _, on, _ in data.PODCASTS:
        if on:
            picks.pick_podcast(conn, None, show, True)
    total = picks.plan(conn)["total_bytes"]
    db.set_setting(conn, f"card.{DEVICE}.budget", str(int(total * 1.22)))
    plan = picks.plan(conn)
    for i, a in enumerate(plan["fits"]):
        if i % 5 != 2:          # the rest is what the next sync copies
            conn.execute("INSERT INTO card_album(card_uuid, path, files, bytes, managed) VALUES (?, ?, ?, ?, 1)",
                         (CARD, a.key, a.files, a.bytes))
    for path, files, size in (("Voice Memos/2024", 14, 180_000_000), ("Field Recordings/Harbour", 6, 420_000_000)):
        conn.execute("INSERT INTO card_album(card_uuid, path, files, bytes, managed) VALUES (?, ?, ?, ?, 0)",
                     (CARD, path, files, size))
    plug_in(conn)


def plug_in(conn) -> None:
    """The card was just put in the Mac: it waits for "Sync to card"."""
    free = 92_000_000_000
    conn.execute("INSERT OR REPLACE INTO card_session(card_uuid, state, wait_until, free, updated_at) "
                 "VALUES (?, 'waiting', datetime('now', '+45 minutes'), ?, datetime('now'))", (CARD, free))
    conn.execute("UPDATE card SET last_seen = ? WHERE uuid = ?", (stamp(), CARD))
