"""A stand-in for `cadence serve`, so the demo's buttons do something without reaching anything real.

The web UI asks serve for searches, downloads, deletes and the rest. This class answers the same questions from the
made-up catalogue, and writes to one visitor's copy of the library. A "download" is a timer: every few seconds another
song turns up in the ledger, the way a real one would. No file is ever fetched, moved or deleted.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from cadence.card import session
from cadence.catalog.suggest import album_key
from cadence.identity.normalize import fold, norm_artist
from cadence.ledger import db

from demo import data, seed

PER_SONG_S = 1.8       # how long one pretend song takes to arrive
LINE_MAX = 12          # downloads waiting at once
SEARCH_S = 1.6         # how long a pretend Soulseek search takes
KEEP = 40              # finished searches remembered

PEERS = [("quiet_heron", "flac", True, 0, 4_600_000, 0), ("cassette_attic", "hires", False, 3, 9_200_000, 0),
         ("moth_library", "flac", True, 0, 1_300_000, 2), ("dialup_dan", "mp3", True, 0, 700_000, 0)]


class Pretend:
    """One visitor's serve. `covers` is the shared picture folder."""

    def __init__(self, path: str | Path, covers: Path, *, now=time.monotonic):
        self.path, self.covers, self.now = str(path), Path(covers), now
        self.lock = threading.RLock()
        self.line: list[dict] = []        # downloads, the running one first
        self.searches: dict[int, dict] = {}
        self.adds: dict[int, dict] = {}
        self.card_at: float | None = None
        self.scanned = False

    def connect(self):
        return db.connect(self.path)

    # ---- time passing ------------------------------------------------------------------------------------------------

    def tick(self) -> None:
        """Let the downloads and the card copy move on to where they'd be by now."""
        with self.lock:
            if not self.line and self.card_at is None:
                return
            conn = self.connect()
            try:
                self._downloads(conn)
                self._copy(conn)
                conn.commit()
            finally:
                conn.close()

    def _downloads(self, conn) -> None:
        now = self.now()
        while self.line:
            item = self.line[0]
            if item["started"] is None:
                item["started"] = now
                conn.execute("UPDATE job SET state = 'running', stage = 'search', created_at = datetime('now'), "
                             "updated_at = datetime('now') WHERE id = ?", (item["row"],))
                if item["release"]:
                    db.log_event(conn, "album.get", f"{item['artist']}/{item['title']}", f"Getting {item['title']} by {item['artist']}",
                                 {"release_id": item["release"], "peer": item["peer"], "source": item["source"]})
            songs = item["songs"]
            due = min(len(songs), max(0, int((now - item["started"]) / item["per"])))
            while item["placed"] < due:
                self._place(conn, item, songs[item["placed"]])
                item["placed"] += 1
            if item["placed"] >= len(songs):
                conn.execute("UPDATE job SET state = 'done', stage = 'done', updated_at = datetime('now') WHERE id = ?", (item["row"],))
                conn.execute("DELETE FROM release_wish WHERE release_id = ?", (item["release"],))
                self.line.pop(0)
                if self.line:
                    now = self.now()
                continue
            stage = (f"downloading {item['placed']}/{len(songs)} - {songs[item['placed']]['title']}"
                     if now - item["started"] >= 1 else "search")
            conn.execute("UPDATE job SET stage = ?, updated_at = datetime('now') WHERE id = ?", (stage, item["row"]))
            break

    def _place(self, conn, item: dict, song: dict) -> None:
        have = conn.execute("SELECT lossy FROM file WHERE recording_id = ?", (song["rec"],)).fetchone()
        if have is not None and not have["lossy"]:
            return
        path = seed.place(conn, song, item["quality"], source=item["source"])
        db.log_event(conn, "fetch.placed", path, f"Placed {song['title']}")

    def _copy(self, conn) -> None:
        if self.card_at is None:
            return
        row = conn.execute("SELECT state FROM card_session WHERE card_uuid = ?", (seed.CARD,)).fetchone()
        if row is None or row["state"] not in ("requested", "ready", "copying"):
            self.card_at = None
            return
        from cadence.card import picks
        on = {r[0] for r in conn.execute("SELECT path FROM card_album WHERE card_uuid = ?", (seed.CARD,))}
        plan = picks.plan(conn)
        todo = [(a.key, a.files, a.bytes) for a in plan["fits"]]
        todo += [("Podcasts/" + s["folder"], s["episodes"], s["bytes"]) for s in plan["podcasts"]]
        todo = [t for t in todo if t[0] not in on]
        files = sorted(((key, size // max(1, n)) for key, n, size in todo for _ in range(n)), key=lambda f: f[0].encode())
        total, size = len(files), sum(f[1] for f in files)
        spent = self.now() - self.card_at
        length = max(12.0, min(40.0, total * 0.4))
        if spent < 2.5:
            return
        k = min(1.0, (spent - 2.5) / length)
        done = int(total * k)
        if k < 1:
            session.set_state(conn, seed.CARD, "copying", None)
            name = files[min(done, total - 1)][0] + "/song.flac" if total else ""
            session.progress(conn, seed.CARD, done, total, int(size * k), size, name)
            return
        for key, n, size_on in todo:
            conn.execute("INSERT OR REPLACE INTO card_album(card_uuid, path, files, bytes, managed) VALUES (?, ?, ?, ?, 1)",
                         (seed.CARD, key, n, size_on))
        session.set_state(conn, seed.CARD, "done", f"{total} files copied" if total else "Nothing new to copy")
        self.card_at = None

    def sync(self) -> tuple[int, dict]:
        """The demo's "Sync to card"."""
        with self.lock:
            conn = self.connect()
            try:
                if not session.set_state(conn, seed.CARD, "requested", "preparing the files on the server", only_from=("waiting",)):
                    return 409, {"ok": False, "error": "The card is not waiting for Sync to card any more.",
                                 "message": "The card is not waiting for Sync to card any more."}
            finally:
                conn.close()
            self.card_at = self.now()
        words = "Building the files on the server. The card copies when they are ready."
        return 202, {"ok": True, "message": words}

    # ---- the download line -------------------------------------------------------------------------------------------

    def queue(self, conn, release_id: int, *, only: set | None = None, quality: str = "flac", source: str = "soulseek",
              peer: str = "quiet_heron", suffix: str = "", per: float = PER_SONG_S, upgrade: bool = False) -> tuple[int, int]:
        """Put one album's songs in line. (job row, downloads ahead of it). Raises ValueError with words for the page."""
        rel = conn.execute("SELECT r.title, a.name AS artist FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.id = ?",
                           (release_id,)).fetchone()
        if rel is None:
            raise ValueError("no such album")
        if any(i["release"] == release_id for i in self.line):
            raise ValueError("it is already queued or downloading")
        if len(self.line) >= LINE_MAX:
            raise ValueError("the download line is full")
        songs = [s for s in seed.songs(conn, release_id)
                 if (only is None or s["rec"] in only) and (not s["file_id"] or (s["lossy"] and (upgrade or only is not None)))]
        if not songs:
            raise ValueError("nothing is missing")
        row = conn.execute("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', ?, 'queued', 'queued')",
                           (f"{rel['artist']} - {rel['title']}{suffix}",)).lastrowid
        ahead = len(self.line)
        self.line.append({"row": row, "release": release_id, "artist": rel["artist"], "title": rel["title"], "songs": songs,
                          "placed": 0, "started": None, "quality": quality, "source": source, "peer": peer, "per": per})
        return row, ahead

    def _position(self, row: int) -> int:
        return next((i for i, x in enumerate(self.line) if x["row"] == row), 0)

    def _job(self, row: int) -> dict | None:
        conn = self.connect()
        try:
            r = conn.execute("SELECT id, target, stage, state, error, updated_at FROM job WHERE id = ?", (row,)).fetchone()
        finally:
            conn.close()
        if r is None:
            return None
        item = next((i for i in self.line if i["row"] == row), None)
        return {**dict(r), "done": item["placed"] if item else None, "total": len(item["songs"]) if item else None,
                "queue_length": len(self.line), "position": self._position(row)}

    def _cancel(self, conn, row: int) -> bool:
        item = next((i for i in self.line if i["row"] == row), None)
        if item is None:
            return False
        conn.execute("UPDATE job SET state = 'cancelled', updated_at = datetime('now') WHERE id = ?", (row,))
        item_was_first = self.line[0] is item
        self.line.remove(item)
        if item_was_first and self.line:
            self.line[0]["started"] = None
        return True

    # ---- the catalogues ----------------------------------------------------------------------------------------------

    def _album_row(self, artist: str, title: str, year, kind: str) -> dict:
        return {"kind": "album", "title": title, "artist": artist, "year": str(year or "")[:4], "type": kind,
                "art": ["g/" + seed.token("art", artist, title)], "sources": ["tidal", "musicbrainz"]}

    def _everything(self, conn) -> list[dict]:
        """Every album the pretend catalogues list: the ones in the library and the ones only they know."""
        out = [self._album_row(r["artist"], r["title"], r["date"], r["type"]) for r in conn.execute(
            "SELECT r.title, r.release_date AS date, r.type, a.name AS artist FROM release r JOIN artist a ON a.id = r.artist_id")]
        have = {(r["artist"], r["title"]) for r in out}
        out += [self._album_row(a, t, c["year"], c["type"]) for (a, t), c in seed.catalogue().items() if (a, t) not in have]
        return out

    def _artist_row(self, conn, name: str) -> dict:
        row = conn.execute("SELECT id, tidal_id FROM artist WHERE name = ?", (name,)).fetchone()
        ids = {a: 500000 + seed.CATALOGUE_ARTIST_ID + i for i, (a, _) in enumerate(data.CATALOGUE)}
        first = next((t for a, t in seed.catalogue() if a == name), None)
        return {"kind": "artist", "name": name, "tidal_id": (row and row["tidal_id"]) or ids.get(name, 0),
                "detail": None if row else "On Tidal", "art": ["g/" + seed.token("art", name, first)] if first else [],
                "sources": ["tidal", "musicbrainz", "ytm"]}

    def suggest(self, q: str, kind: str, limit: int) -> dict:
        words = fold(q).split()
        conn = self.connect()
        try:
            albums = self._everything(conn)
            names = sorted({a["artist"] for a in albums})
            if kind == "releases":
                rows = sorted((a for a in albums if norm_artist(a["artist"]) == norm_artist(q)), key=lambda a: a["year"])
            else:
                def hit(text):
                    have = fold(text).split()
                    return bool(words) and all(any(h.startswith(w) for h in have) for w in words)
                found = [a for a in albums if hit(f"{a['artist']} {a['title']}")]
                who = [self._artist_row(conn, n) for n in names if hit(n)]
                rows = who if kind == "artist" else found if kind == "album" else who + found
        finally:
            conn.close()
        return {"results": rows[:limit], "sources": {"tidal": "ok", "musicbrainz": "ok", "ytm": "ok"}}

    def _ledger_album(self, conn, artist: str, title: str) -> int | None:
        want = album_key(artist, title)
        for r in conn.execute("SELECT r.id, r.title, a.name FROM release r JOIN artist a ON a.id = r.artist_id"):
            if album_key(r["name"], r["title"]) == want:
                return r["id"]
        return None

    def _ensure_artist(self, conn, name: str) -> int:
        """The artist's id, adding them and everything the catalogues list for them when they're new."""
        row = conn.execute("SELECT id FROM artist WHERE norm_name = ?", (norm_artist(name),)).fetchone()
        cat = seed.catalogue()
        mine = {t: c for (a, t), c in cat.items() if a == name}
        if row is None and not mine:
            raise ValueError("search for the artist first")
        aid = row["id"] if row else seed.add_artist(conn, name, artist_id=next(iter(mine.values()))["artist_id"])
        for title, c in mine.items():
            if self._ledger_album(conn, name, title) is None:
                seed.add_release(conn, aid, name, title, c["type"], seed.released(name, title, c["year"]), c["n"], rid=c["rid"])
        return aid

    # ---- searching Soulseek ------------------------------------------------------------------------------------------

    def _find_album(self, artist: str, album: str) -> dict:
        """The pretend search result for one album, in the shape the real finder answers."""
        conn = self.connect()
        try:
            rid = self._ledger_album(conn, artist, album)
            if rid is not None:
                songs = [{"number": s["number"], "title": s["title"], "seconds": s["seconds"]} for s in seed.songs(conn, rid)]
                rel = conn.execute("SELECT r.title, r.release_date AS date, r.type, a.name AS artist FROM release r "
                                   "JOIN artist a ON a.id = r.artist_id WHERE r.id = ?", (rid,)).fetchone()
                artist, album, year, kind = rel["artist"], rel["title"], (rel["date"] or "")[:4], rel["type"]
            else:
                want = album_key(artist, album)
                found = next(((a, t, c) for (a, t), c in seed.catalogue().items() if album_key(a, t) == want), None)
                if found is None:
                    songs, year, kind = [], "", "album"
                else:
                    artist, album, c = found
                    r = seed._rng("songs", artist, album)
                    titles = data.song_titles(r, c["n"])
                    songs = [{"number": n, "title": t, "seconds": r.randint(132, 318)} for n, t in enumerate(titles, 1)]
                    year, kind = str(c["year"]), c["type"]
        finally:
            conn.close()
        n = len(songs)
        folders = []
        if n and (artist, album) != data.TIDAL_ONLY:
            for peer, quality, free, waiting, speed, short in PEERS:
                have = n - min(short, n - 1)
                lossless = quality != "mp3"
                folders.append({
                    "peer": peer, "folder": f"music\\{artist}\\{album}", "files": have, "free_slot": free, "queue": waiting,
                    "speed": speed, "bit_depth": 24 if quality == "hires" else 16 if lossless else None,
                    "sample_rate": 96000 if quality == "hires" else 44100, "lossless": lossless, "flac": lossless,
                    "extensions": ["flac" if lossless else "mp3"], "size": sum(seed.size_of(s["seconds"], quality) for s in songs[:have]),
                    "matched": have, "total": n, "candidate": 0, "links": [[i, i, 1.0] for i in range(have)],
                    "quality": quality})
        cand = {"source": "tidal", "idx": 0, "ref": "demo", "title": album, "artist": artist, "year": year, "type": kind,
                "tracks": songs, "score": 0.98, "dto": {"demo": True}}
        return {"artist": artist, "album": album, "query": f"{artist} {album}",
                "soulseek": {"state": "ok", "folders": folders},
                "catalog": {"candidates": [cand] if n else [], "eligible": [0] if n else []}}

    def _preview(self, result: dict, folder: dict | None) -> dict:
        cand = result["catalog"]["candidates"][0]
        conn = self.connect()
        try:
            rid = self._ledger_album(conn, cand["artist"], cand["title"])
            owned = {s["number"] for s in seed.songs(conn, rid) if s["file_id"] and not s["lossy"]} if rid else set()
            new = conn.execute("SELECT 1 FROM artist WHERE norm_name = ?", (norm_artist(cand["artist"]),)).fetchone() is None
        finally:
            conn.close()
        tracks, size, get = [], 0, 0
        quality = folder["quality"] if folder else "flac"
        for i, s in enumerate(cand["tracks"]):
            status = "owned" if s["number"] in owned else "download" if folder is None or i < folder["matched"] else "missing"
            if status == "download":
                get, size = get + 1, size + seed.size_of(s["seconds"], quality)
            tracks.append({"disc": 1, "number": s["number"], "title": s["title"], "status": status,
                           "file": f"{s['number']:02d} - {s['title']}.flac" if status != "missing" else None})
        missing = sum(t["status"] == "missing" for t in tracks)
        ident = {"idx": 0, "source": "tidal", "title": cand["title"], "artist": cand["artist"], "year": cand["year"],
                 "tracks": len(tracks), "score": cand["score"]}
        refusals = [] if get else ["nothing left to do: every matched track already has a file in your library"]
        return {"identity": {**ident, "ref": "demo", "type": cand["type"], "tracklist": f"tidal: {cand['title']}"},
                "identities": [ident], "artist": {"name": cand["artist"], "new": new, "tidal": True, "found": cand["artist"]},
                "destination": f"{cand['artist']}/{cand['title']}", "tracks": tracks, "unmatched_files": [], "files": get,
                "downloads": get, "size": size, "free": 1_800_000_000_000, "enough_space": True,
                "folder": {"peer": folder["peer"], "path": folder["folder"], "files": folder["files"]} if folder else None,
                "warnings": [f"{missing} track(s) are not in this folder and stay missing"] if missing else [],
                "refusals": refusals, "can_execute": not refusals}

    def _get(self, result: dict, folder: dict | None, suffix: str = "") -> tuple[int, dict]:
        cand = result["catalog"]["candidates"][0]
        conn = self.connect()
        try:
            rid = self._ledger_album(conn, cand["artist"], cand["title"])
            if rid is None:
                self._ensure_artist(conn, cand["artist"])
                rid = self._ledger_album(conn, cand["artist"], cand["title"])
            only = {s["rec"] for s in seed.songs(conn, rid)[:folder["matched"]]} if folder else None
            row, ahead = self.queue(conn, rid, only=only, quality=folder["quality"] if folder else "flac",
                                    source="soulseek" if folder else "tidal", peer=folder["peer"] if folder else "", suffix=suffix)
            conn.commit()
        except ValueError as exc:
            return 400, {"error": str(exc)}
        finally:
            conn.close()
        jid = max(self.searches, default=0) + 1
        self.searches[jid] = {"kind": "get", "row": row}
        return 202, {"job": jid, "job_row": row, "position": ahead}

    def _find_job(self, jid: int) -> tuple[int, dict]:
        job = self.searches.get(jid)
        if job is None:
            return 404, {"error": "no such job"}
        if job["kind"] == "search":
            if self.now() - job["at"] < SEARCH_S:
                return 200, {"id": jid, "kind": "search", "state": "running", "result": None, "partial": None, "error": None}
            return 200, {"id": jid, "kind": "search", "state": "done", "result": job["result"], "partial": None, "error": None}
        row = self._job(job["row"])
        item = next((i for i in self.line if i["row"] == job["row"]), None)
        total = len(item["songs"]) if item else 0
        done = item["placed"] if item else 0
        if item is None:
            conn = self.connect()
            try:
                done = total = self._done_songs(conn, job["row"])
            finally:
                conn.close()
        out = {"id": jid, "kind": "get", "state": row["state"], "error": row["error"], "job_row": job["row"],
               "position": row["position"], "queue_length": len(self.line), "waiting": False,
               "progress": {"done": done, "total": total, "current": ""}, "kept": done}
        if row["state"] == "done":
            out["summary"] = {"placed": total, "to_download": total, "failed": 0, "held_lossy": 0}
        return 200, out

    def _done_songs(self, conn, row: int) -> int:
        r = conn.execute("SELECT target FROM job WHERE id = ?", (row,)).fetchone()
        artist, _, title = r["target"].partition(" - ") if r else ("", "", "")
        rid = self._ledger_album(conn, artist, title.removesuffix(" (Tidal)"))
        return sum(1 for s in seed.songs(conn, rid) if s["file_id"]) if rid else 0

    # ---- the copies of one album's missing songs (the Album page) ----------------------------------------------------

    def _copies(self, release_id: int, kind: str) -> tuple[int, dict]:
        conn = self.connect()
        try:
            songs = seed.songs(conn, release_id)
        finally:
            conn.close()
        want = [s for s in songs if not s["file_id"] or s["lossy"]]
        if kind == "dsd":
            return 200, {"results": [], "dsd": {"wanted": len(songs)}}
        results = []
        for i, (peer, quality, free, waiting, speed, short) in enumerate(PEERS):
            have = want[:max(1, len(want) - short)] if want else []
            lossy = quality == "mp3"
            results.append({"id": release_id * 10 + i, "source": "soulseek", "peer": peer, "label": peer,
                            "bits": 24 if quality == "hires" else None if lossy else 16, "khz": 96 if quality == "hires" else 44.1,
                            "quality": "MP3" if lossy else "LOSSLESS", "queue": waiting, "speed": speed, "lossy": lossy,
                            "refused": False, "rejections": [], "folder": "music\\shared", "grabbable": not lossy,
                            "tracks": [{"id": s["rec"], "number": s["number"], "disc": 1,
                                        "size": seed.size_of(s["seconds"], quality)} for s in have]})
        results.append({"id": release_id * 10 + 9, "source": "tidal", "peer": "", "label": "", "bits": 16, "khz": 44.1,
                        "quality": "LOSSLESS", "queue": 0, "speed": 0, "lossy": False, "refused": False, "rejections": [],
                        "grabbable": True, "tracks": [{"id": s["rec"], "number": s["number"], "disc": 1,
                                                       "size": seed.size_of(s["seconds"], "flac")} for s in want]})
        return 200, {"results": results if want else [], "missing": len(want), "age": 0}

    def _grab(self, result_id: int, tracks) -> tuple[int, dict]:
        release_id, i = divmod(result_id, 10)
        peer, quality = (PEERS[i][0], PEERS[i][1]) if i < len(PEERS) else ("", "flac")
        conn = self.connect()
        try:
            only = {s["rec"] for s in seed.songs(conn, release_id)}
            if tracks:
                only &= set(tracks)
            row, ahead = self.queue(conn, release_id, only=only, quality=quality, peer=peer,
                                    source="soulseek" if peer else "tidal")
            conn.commit()
        except ValueError as exc:
            return 409, {"error": str(exc)}
        finally:
            conn.close()
        return 202, {"job_row": row, "position": ahead}

    # ---- artists -----------------------------------------------------------------------------------------------------

    def _plan(self, conn, artist_id: int, types: list) -> dict:
        """What getting an artist's missing songs would queue."""
        by: dict[str, dict] = {}
        albums = []
        for r in conn.execute("SELECT id, type FROM release WHERE artist_id = ? AND release_date <= date('now') "
                              "ORDER BY release_date", (artist_id,)).fetchall():
            gone = sum(1 for s in seed.songs(conn, r["id"]) if not s["file_id"])
            if gone and r["type"] in types and not any(i["release"] == r["id"] for i in self.line):
                t = by.setdefault(r["type"], {"releases": 0, "tracks": 0})
                t["releases"] += 1
                t["tracks"] += gone
                albums.append(r["id"])
        name = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()
        return {"artist": name["name"] if name else "", "by_type": by, "albums": albums, "per_run_cap": 0,
                "releases": sum(t["releases"] for t in by.values()), "tracks": sum(t["tracks"] for t in by.values())}

    def _artist_get(self, conn, plan: dict) -> int:
        ahead = len(self.line)
        for rid in plan["albums"][:LINE_MAX - len(self.line)]:
            self.queue(conn, rid, source="tidal", peer="", per=PER_SONG_S / 2)
        return ahead

    def _add(self, body: dict) -> tuple[int, dict]:
        tidal_id, types = body.get("tidal_id"), body.get("types") or ["album", "ep"]
        conn = self.connect()
        try:
            names = {a: self._artist_row(conn, a)["tidal_id"] for a, _ in data.CATALOGUE}
            name = next((a for a, i in names.items() if i == tidal_id), None)
            mine = body.get("artist_id")
            if mine:
                conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = 'manual', tidal_candidates = NULL WHERE id = ?",
                             (tidal_id, mine))
                aid = mine
            elif name:
                aid = self._ensure_artist(conn, name)
            else:
                return 400, {"error": "search for the artist first"}
            total = conn.execute("SELECT COUNT(*) FROM release WHERE artist_id = ?", (aid,)).fetchone()[0]
            disco = None
            if body.get("discography"):
                plan = self._plan(conn, aid, types)
                ahead = self._artist_get(conn, plan)
                disco = {"state": "queued", "types": types, "releases": plan["releases"], "tracks": plan["tracks"],
                         "position": ahead}
            conn.commit()
        finally:
            conn.close()
        jid = max(self.adds, default=0) + 1
        self.adds[jid] = {"artist_id": aid, "at": self.now(), "releases": total, "discography": disco}
        return 202, {"job": jid, "artist_id": aid, "how": "added"}

    def _add_job(self, jid: int) -> tuple[int, dict]:
        job = self.adds.get(jid)
        if job is None:
            return 404, {"error": "no such job"}
        done = self.now() - job["at"] > 3
        lane = {"state": "ok" if done else "running", "count": job["releases"] if done else None, "error": None}
        return 200, {"id": jid, "artist_id": job["artist_id"], "state": "done" if done else "running",
                     "lanes": {"tidal": lane, "mb": lane, "ytm": lane}, "merge": None, "error": None,
                     "discography": job["discography"]}

    # ---- the Trash and lossy songs -----------------------------------------------------------------------------------

    def _restore(self, conn, batch, items) -> int:
        sql, args = "SELECT * FROM trash_item WHERE state = 'trashed'", []
        if batch is not None:
            sql, args = sql + " AND batch_id = ?", [batch]
        elif items:
            sql, args = sql + f" AND id IN ({','.join('?' * len(items))})", list(items)
        else:
            return 0
        n = 0
        for it in conn.execute(sql, args).fetchall():
            row = json.loads(it["file_row"])
            if conn.execute("SELECT 1 FROM file WHERE recording_id = ? OR path = ?", (row["recording_id"], row["path"])).fetchone():
                continue
            row.pop("id", None)
            conn.execute(f"INSERT INTO file({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
            conn.execute("UPDATE trash_item SET state = 'restored', restored_at = datetime('now') WHERE id = ?", (it["id"],))
            conn.execute("UPDATE trash_batch SET state = 'restored' WHERE id = ? AND NOT EXISTS "
                         "(SELECT 1 FROM trash_item WHERE batch_id = ? AND state = 'trashed')", (it["batch_id"], it["batch_id"]))
            n += 1
        return n

    def _trash(self, action: str, body: dict) -> tuple[int, dict]:
        def ids(key):
            v = body.get(key)
            return [i for i in v if type(i) is int][:500] if isinstance(v, list) else []
        conn = self.connect()
        try:
            if action == "delete":
                out = seed.trash(conn, ids("ids"))
                out = {**out, "failed": [], "skipped": [], "forgotten": 0, "no_lossless": 0}
            elif action == "restore":
                batch = body.get("batch") if type(body.get("batch")) is int else None
                out = {"restored": self._restore(conn, batch, ids("items")), "skipped": [], "failed": []}
            else:
                n, size = conn.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM trash_item WHERE state = 'trashed'").fetchone()
                conn.execute("UPDATE trash_item SET state = 'emptied', emptied_at = datetime('now') WHERE state = 'trashed'")
                conn.execute("UPDATE trash_batch SET state = 'emptied' WHERE state != 'restored'")
                out = {"files": n, "bytes": size}
            conn.commit()
        finally:
            conn.close()
        return 200, out

    def _lossy(self) -> dict:
        conn = self.connect()
        try:
            rows = [{"id": r["id"], "path": r["path"], "artist": r["tag_artist"], "album": r["tag_album"], "title": r["tag_title"],
                     "codec": r["codec"], "bitrate": r["bitrate"], "size": r["size"] or 0, "twin": False}
                    for r in conn.execute("SELECT * FROM file WHERE lossy = 1 ORDER BY path")]
        finally:
            conn.close()
        return {"rows": rows, "truncated": False}

    # ---- what the web UI calls (the same four methods as cadence.web.serve_link.ServeLink) ---------------------------

    def get(self, path: str, params: dict | None = None, timeout: float = 10) -> tuple[int, dict]:
        p = dict(params or {})
        path, _, query = path.partition("?")
        p |= dict(x.split("=", 1) for x in query.split("&") if "=" in x)
        with self.lock:
            parts = path.strip("/").split("/")
            if path == "/suggest":
                q = str(p.get("q") or p.get("artist") or "")
                return 200, self.suggest(q, str(p.get("kind") or "all"), int(p.get("limit") or 24))
            if path == "/add/sources":
                return 200, {"sources": [{"source": "soulseek", "state": "ready"}]}
            if parts[:2] == ["find", "job"]:
                return self._find_job(int(parts[2]))
            if parts[:2] == ["add", "job"]:
                return self._add_job(int(parts[2]))
            if parts[0] == "jobs":
                row = self._job(int(parts[1]))
                return (200, row) if row else (404, {"error": "no such job"})
            if parts[0] == "search" and parts[-1] == "data":
                return self._copies(int(parts[1]), str(p.get("kind") or "flac"))
            if path == "/lossy/data":
                return 200, self._lossy()
            if path == "/podcasts/data":
                conn = self.connect()
                try:
                    have = {r[0] for r in conn.execute("SELECT folder FROM podcast_show")}
                finally:
                    conn.close()
                return 200, {"enabled": True, "unregistered": [
                    {"name": n, "files": f, "bytes": b, "capped": False} for n, f, b in data.PODCAST_FOLDERS if n not in have]}
        return 404, {"error": "not in the demo"}

    def post(self, path: str, body: dict, timeout: float = 150) -> tuple[int, dict]:
        body = body if isinstance(body, dict) else {}
        with self.lock:
            try:
                return self._post(path, body)
            except (ValueError, KeyError, TypeError, IndexError):
                return 400, {"error": "the demo didn't understand that one"}

    def _post(self, path: str, body: dict) -> tuple[int, dict]:
        parts = path.strip("/").split("/")
        if path == "/find/search":
            artist, album = str(body.get("artist") or ""), str(body.get("album") or "")
            if not (artist and album):
                hit = next((r for r in self.suggest(str(body.get("q") or ""), "album", 1)["results"]), None)
                if hit:
                    artist, album = hit["artist"], hit["title"]
            jid = max(self.searches, default=0) + 1
            self.searches[jid] = {"kind": "search", "at": self.now(), "result": self._find_album(artist, album)}
            for old in sorted(self.searches)[:-KEEP]:
                del self.searches[old]
            return 202, {"job": jid}
        if parts[0] == "find":
            job = self.searches.get(body.get("job"))
            if not job or job["kind"] != "search":
                return 400, {"error": "search first: that search is gone or has no results"}
            result = job["result"]
            if path == "/find/candidate":
                return 200, {"result": result}
            tidal = path.startswith("/find/tidal/")
            folder = None if tidal else result["soulseek"]["folders"][int(body.get("folder"))]
            if folder and not folder["lossless"]:
                return 400, {"error": "this folder has lossy files: only lossless is taken"}
            if path.endswith("preview"):
                return 200, self._preview(result, folder)
            if body.get("confirm") is not True:
                return 400, {"error": "confirm first: nothing is written before you do"}
            return self._get(result, folder, " (Tidal)" if tidal else "")
        if path == "/add/search":
            found = self.suggest(str(body.get("q") or ""), "artist", 12)["results"]
            conn = self.connect()
            try:
                out = []
                for r in found:
                    mine = conn.execute("SELECT id FROM artist WHERE name = ?", (r["name"],)).fetchone()
                    out.append({"tidal_id": r["tidal_id"], "name": r["name"], "artist_id": mine["id"] if mine else None,
                                "needs_sync": False, "in_ledger": bool(mine)})
            finally:
                conn.close()
            return 200, {"results": out}
        if path == "/add/artist":
            return self._add(body)
        if path == "/artist/candidates":
            return 200, {"candidates": [
                {"id": 700001, "name": "Amber Tollbooth", "releases": 2, "first_year": 2012, "last_year": 2016, "matched": 2,
                 "titles": ["Exact Change", "Carpool Lane"], "taken_by": None},
                {"id": 700002, "name": "Amber Tollbooth", "releases": 1, "first_year": 2003, "last_year": 2003, "matched": 0,
                 "titles": ["Basement Tapes"], "taken_by": None}], "recommendation": 700001, "stopped": False}
        if path in ("/artist/preview", "/artist/queue"):
            types = body.get("types") or ["album", "ep"]
            conn = self.connect()
            try:
                plan = self._plan(conn, int(body["artist_id"]), types)
                busy = any(i["artist"] == plan["artist"] for i in self.line)
                if path == "/artist/preview":
                    return 200, {**plan, "already_queued": busy, **({} if plan["tracks"] else {"reason": "Nothing of theirs is missing."})}
                if body.get("confirm") is not True:
                    return 400, {"error": "confirm first"}
                if busy:
                    return 409, {"error": f"{plan['artist']} is already queued or downloading"}
                if not plan["tracks"]:
                    return 400, {"error": "Nothing of theirs is missing."}
                ahead = self._artist_get(conn, plan)
                conn.commit()
                return 202, {**plan, "position": ahead}
            finally:
                conn.close()
        if parts[0] == "search" and parts[-1] == "run":
            return 200, {"errors": []}
        if parts[:2] == ["search", "grab"]:
            return self._grab(int(parts[2]), body.get("tracks"))
        if path == "/release/get":
            conn = self.connect()
            try:
                row, ahead = self.queue(conn, int(body["release_id"]), source="tidal", peer="")
                conn.commit()
            except ValueError as exc:
                return 409, {"error": str(exc)}
            finally:
                conn.close()
            return 202, {"job_row": row, "position": ahead}
        if path == "/release/tracks":
            conn = self.connect()
            try:
                return 200, {"tracks": len(seed.songs(conn, int(body["release_id"])))}
            finally:
                conn.close()
        if path in ("/jobs/cancel", "/jobs/clear-queue"):
            conn = self.connect()
            try:
                if path == "/jobs/cancel":
                    ok = self._cancel(conn, int(body["job"]))
                    out = (200, {"ok": True}) if ok else (404, {"error": "that download has already finished"})
                else:
                    waiting = [i["row"] for i in self.line[1:]]
                    for row in waiting:
                        self._cancel(conn, row)
                    out = (200, {"cleared": len(waiting)})
                conn.commit()
                return out
            finally:
                conn.close()
        if parts[0] == "trash" and parts[-1] in ("delete", "restore", "empty"):
            return self._trash(parts[-1], body)
        if path == "/podcasts/add":
            found = next((f for f in data.PODCAST_FOLDERS if f[0] == body.get("folder")), None)
            if found is None:
                return 400, {"error": "no such folder"}
            conn = self.connect()
            try:
                sid = conn.execute("INSERT INTO podcast_show(name, folder) VALUES (?, ?)", (found[0], found[0])).lastrowid
                seed.add_episodes(conn, sid, found[0], found[1], ["Lamp Oil", "The Long Stairs", "Weather Log", "Gulls",
                                                                  "A Visitor", "Night Shift"])
                conn.commit()
            finally:
                conn.close()
            return 200, {"show": found[0], "added": found[1], "truncated": False}
        if path == "/podcasts/scan":
            return 200, {"added": 0}
        return 404, {"error": "not in the demo"}

    def raw(self, path: str, params: dict, timeout: float = 30, limit: int = 8 * 1024 ** 2) -> tuple[int, bytes]:
        """A podcast show's picture, from the ones drawn when the demo started."""
        import hashlib
        if path == "/podcasts/art":
            kept = self.covers / "podcasts" / (hashlib.sha1(str(params.get("show")).encode()).hexdigest()[:20] + ".jpg")
            if kept.is_file():
                return 200, kept.read_bytes()
        return 404, b""

    def send(self, path: str, headers: dict, length: int, chunks, timeout: float = 120) -> tuple[int, dict]:
        return 403, {"error": "Uploads are off in the demo."}
