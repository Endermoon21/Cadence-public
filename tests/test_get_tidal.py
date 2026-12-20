"""Getting an album from Tidal when Soulseek has no usable copy (fetch/gettidal.py, the server's /find/tidal/* and its
download job). Fakes only: no Tidal, no Soulseek."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from cadence.fetch import gettidal
from cadence.fetch.cancel import Cancelled
from cadence.fetch.getalbum import GetAlbumError
from cadence.gate.bucket import GatePaused
from cadence.inbox import server
from cadence.ledger import db
from cadence.sources.base import ArtistRef, ReleaseDTO, TrackDTO, to_json

ARTIST = ArtistRef(77, "River Master")
TRACKS = [("Wake", 200), ("Drift", 210), ("Lucid", 190)]


def dtos():
    release = ReleaseDTO(5001, "The Angler's Dream", None, "album", "2023-05-05", False, 3, None, True, (ARTIST,))
    tracks = [TrackDTO(9000 + i, f"USX{i:09d}", t, None, s, 1, i + 1, False, True, (ARTIST,)) for i, (t, s) in enumerate(TRACKS)]
    return release, tracks


def tidal_cand(idx=0, tracks=True, score=0.9):
    release, tr = dtos()
    c = {"source": "tidal", "ref": "5001", "title": release.title, "artist": ARTIST.name, "artists": [ARTIST.name],
         "year": "2023", "type": "album", "score": score, "idx": idx,
         "tracks": [{"title": t, "seconds": s, "number": i + 1, "disc": 1} for i, (t, s) in enumerate(TRACKS)] if tracks else []}
    if tracks:
        c["dto"] = {"release": to_json([release]), "tracks": to_json(tr)}
    return c


def result(cands=None, folders=(), state="ok", eligible=None):
    cands = [tidal_cand()] if cands is None else cands
    return {"query": "river master", "artist": None, "album": None, "text": "river master",
            "soulseek": {"state": state, "message": "", "partial": False, "found": 0, "folders": list(folders)},
            "catalog": {"candidates": cands, "sources": {"tidal": {"state": "ok", "message": ""}}, "gate_until": None,
                        "eligible": list(range(len(cands))) if eligible is None else eligible}, "failed": False}


@pytest.fixture
def env(tmp_path):
    lib, stg = tmp_path / "lib", tmp_path / "stg"
    lib.mkdir()
    stg.mkdir()
    conn = db.connect(str(tmp_path / "c.db"))
    db.migrate(conn)
    return NS(conn=conn, lib=lib, stg=stg, path=str(tmp_path / "c.db"))


def test_only_a_tidal_release_with_its_tracklist_is_offered():
    r = result([tidal_cand(0, tracks=False), {**tidal_cand(1), "source": "ytm"}, tidal_cand(2, score=0.5), tidal_cand(3, score=0.8)])
    assert [c["idx"] for c in gettidal.identities(r)] == [3, 2]            # best fit first
    assert not gettidal.available(result([{**tidal_cand(), "source": "musicbrainz"}]))
    with pytest.raises(GetAlbumError, match="did not identify"):
        gettidal.pick_identity(result([]))
    with pytest.raises(GetAlbumError, match="not one of the Tidal releases"):
        gettidal.pick_identity(r, 0)


def test_preview_says_where_the_tracks_go_and_writes_nothing(env):
    pv = gettidal.preview(env.conn, result(), library=env.lib, staging=env.stg)
    assert pv["can_execute"] and pv["refusals"] == [] and pv["files"] == 3
    assert pv["artist"] == {"name": "River Master", "new": True, "tidal": True, "found": "River Master"}
    assert pv["destination"].startswith("River Master/") and [t["status"] for t in pv["tracks"]] == ["download"] * 3
    assert pv["size"] == (200 + 210 + 190) * gettidal.BYTES_PER_SECOND
    assert any("lossy" in w for w in pv["warnings"])
    assert env.conn.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 0   # read-only


def test_preview_refuses_when_there_is_nothing_to_do_or_no_room(env):
    full = gettidal.preview(env.conn, result(), library=env.lib, staging=env.stg, disk_usage=lambda p: NS(free=10))
    assert not full["can_execute"] and any("not enough free space" in x for x in full["refusals"])
    for t in gettidal.preview(env.conn, result(), library=env.lib, staging=env.stg)["tracks"]:   # the files are all there
        p = env.lib / t["target"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    pv = gettidal.preview(env.conn, result(), library=env.lib, staging=env.stg)
    assert not pv["can_execute"] and any("nothing left to do" in x for x in pv["refusals"])


def test_preview_refuses_an_artist_the_ledger_has_with_another_tidal_id(env):
    env.conn.execute("INSERT INTO artist(name, norm_name, tidal_id, tidal_match) VALUES ('River Master', 'river master', 123, 'manual')")
    env.conn.commit()
    pv = gettidal.preview(env.conn, result(), library=env.lib, staging=env.stg)
    assert not pv["can_execute"] and any("another Tidal artist" in x for x in pv["refusals"])


class FakeFetch:
    """What fetch_items does for a Tidal album: says one status line per item and returns the counts."""
    def __init__(self, **res):
        self.res, self.calls = res, []

    def __call__(self, conn, session, gate, items, staging, library, **kw):
        self.calls.append((items, kw))
        for it in items:
            kw["out"](f"  placed     {it.target_rel}")
        return {"placed": len(items), "placed_dirs": [items[0].album_dir], "remaining": [], **self.res}


def setup(conn, quality):
    assert quality == "LOSSLESS"
    return "gate", "session", ["fallbacks"], "STAGING", "LIBRARY"


def test_execute_records_the_album_and_fetches_every_track_from_tidal(env):
    fetch, seen = FakeFetch(), []
    out = gettidal.execute(env.conn, result(), None, library=env.lib, staging=env.stg, setup=setup, fetch=fetch,
                           progress=lambda d, t, c: seen.append((d, t)), out=lambda *a: None)
    items, kw = fetch.calls[0]
    assert [i.title for i in items] == ["Wake", "Drift", "Lucid"] and {i.tidal_track_id for i in items} == {9000, 9001, 9002}
    assert kw["source"] == "tidal" and kw["quality"] == "LOSSLESS" and kw["fallbacks"] == ["fallbacks"] and kw["dry_run"] is False
    assert out["placed"] == 3 and out["missed"] == 0 and out["stopped"] is False and out["to_download"] == 3
    assert seen[0] == (0, 3) and seen[-1] == (3, 3)
    row = env.conn.execute("SELECT a.name, a.tidal_id, a.tidal_match FROM release r JOIN artist a ON a.id = r.artist_id "
                           "WHERE r.id = ?", (out["release_id"],)).fetchone()
    assert tuple(row) == ("River Master", 77, "manual")
    assert env.conn.execute("SELECT COUNT(*) FROM event_log WHERE kind IN ('album.get', 'album.got')").fetchone()[0] == 2


def test_misses_and_a_tidal_pause_are_counted_not_hidden(env):
    fetch = FakeFetch(placed=1, held_lossy=1, failed=1, stopped="paused", until="2026-12-21T00:00:00+00:00",
                      remaining=[NS()])
    out = gettidal.execute(env.conn, result(), None, library=env.lib, staging=env.stg, setup=setup, fetch=fetch, out=lambda *a: None)
    assert (out["placed"], out["held_lossy"], out["failed"], out["missed"]) == (1, 1, 1, 3)
    assert out["stopped"] is True and out["stopped_reason"] == "paused" and server._problem(out, True) == "stopped early"


def test_a_paused_gate_or_a_missing_setting_stops_before_anything_is_written(env):
    def paused(conn, quality):
        raise GatePaused(datetime(2026, 12, 21, tzinfo=timezone.utc), "rate limit")

    def unset(conn, quality):
        raise RuntimeError("set CADENCE_LIBRARY and CADENCE_STAGING on the server")
    for bad, text in ((paused, "Tidal is paused until 2026-12-21"), (unset, "set CADENCE_LIBRARY")):
        fetch = FakeFetch()
        with pytest.raises(GetAlbumError, match=text):
            gettidal.execute(env.conn, result(), None, library=env.lib, staging=env.stg, setup=bad, fetch=fetch, out=lambda *a: None)
        assert not fetch.calls and env.conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 0


def test_a_cancel_keeps_the_record_and_hands_back_the_counts(env):
    def fetch(conn, session, gate, items, *a, **kw):
        raise Cancelled(result={"placed": 1, "placed_dirs": [items[0].album_dir]})
    with pytest.raises(Cancelled) as exc:
        gettidal.execute(env.conn, result(), None, library=env.lib, staging=env.stg, setup=setup, fetch=fetch, out=lambda *a: None)
    assert exc.value.result["placed"] == 1 and exc.value.result["release_id"]
    assert env.conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 1   # (a later get finishes the rest)
    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        gettidal.execute(env.conn, result(), None, library=env.lib, staging=env.stg, setup=setup, cancel=ev, out=lambda *a: None)


# ---------------------------------------------------------------- the server

class FakeFinder:
    def __init__(self, env, summary=None, error=None):
        self.env, self.summary, self.error, self.gets = env, summary, error, []

    def preview_tidal(self, conn, res, cand=None):
        return gettidal.preview(conn, res, cand, library=self.env.lib, staging=self.env.stg)

    def get_tidal(self, conn, res, cand, progress=None, out=print, cancel=None, setup=None):
        self.gets.append(cand)
        if self.error:
            raise self.error
        progress(1, 3, "  placed     River Master/x/01 Wake.flac")
        return self.summary


def inbox_with(env, finder, search=None):
    inbox = server.Inbox(lambda: db.connect(env.path), "k" * 32, run_fetch=lambda *a, **k: None, quality="LOSSLESS",
                         log=lambda m: None, finder=finder)
    inbox.find_jobs[3] = {"id": 3, "kind": "search", "state": "done", "result": search or result(), "finished": inbox.now(),
                          "error": None, "query": "x"}
    inbox.find_jobs[4] = {"id": 4, "kind": "search", "state": "running", "result": None, "finished": 0, "error": None, "query": "x"}
    return inbox


def test_the_server_refuses_what_it_cannot_use_and_previews_the_rest(env):
    inbox = inbox_with(env, FakeFinder(env))
    assert inbox.tidal_preview({"job": "3"})[0] == 400 and inbox.tidal_preview({"job": 3, "candidate": True})[0] == 400
    assert inbox.tidal_preview({"job": 99})[0] == 400 and inbox.tidal_preview({"job": 4})[0] == 400
    code, out = inbox.tidal_preview({"job": 3, "candidate": 9})
    assert code == 400 and "not one of the Tidal releases" in out["error"]
    code, out = inbox.tidal_preview({"job": 3})
    assert code == 200 and out["can_execute"] and out["files"] == 3
    assert inbox.tidal_start({"job": 3})[0] == 400 and inbox.tidal_start({"job": 3, "confirm": "yes"})[0] == 400  # confirm first
    assert inbox.queue_length() == 0 and not [j for j in inbox.find_jobs.values() if j["kind"] == "get"]


def run_job(env, finder):
    inbox = inbox_with(env, finder)
    res = inbox.find_jobs[3]["result"]
    job = {"id": 5, "kind": "get", "query": "x", "state": "queued", "summary": None, "error": None, "waiting": False,
           "progress": {"done": 0, "total": 3, "current": ""}}
    closed = []
    jr = NS(cancel=threading.Event(), stage=lambda t: None, begin=lambda: True,
            close=lambda state, error=None, stage=None: closed.append((state, error, stage)))
    inbox._tidal_work(job, res, 0, jr)
    return job, closed


def test_the_download_job_ends_done_failed_or_cancelled_like_a_soulseek_get(env):
    ok = {"placed": 3, "missed": 0, "failed": 0, "held_lossy": 0, "stopped": False, "to_download": 3}
    job, closed = run_job(env, FakeFinder(env, ok))
    assert job["state"] == "done" and closed == [("done", None, None)] and job["progress"]["done"] == 1
    part = {**ok, "placed": 2, "missed": 1, "held_lossy": 1}
    job, closed = run_job(env, FakeFinder(env, part))
    assert closed == [("done", None, "done, but 1 of 3 track(s) are still missing")]
    none = {**ok, "placed": 0, "missed": 3, "held_lossy": 3}
    job, closed = run_job(env, FakeFinder(env, none))
    assert closed[0][0] == "failed" and "only lossy on Tidal" in closed[0][1]
    paused = {**ok, "placed": 1, "missed": 2, "stopped": True, "stopped_reason": "paused"}
    job, closed = run_job(env, FakeFinder(env, paused))
    assert closed[0][0] == "failed" and "Tidal paused us" in closed[0][1]
    job, closed = run_job(env, FakeFinder(env, error=GetAlbumError("Tidal is paused until later")))
    assert job["state"] == "failed" and closed == [("failed", "Tidal is paused until later", None)]
    job, closed = run_job(env, FakeFinder(env, error=Cancelled(result={"placed": 2})))
    assert job["state"] == "cancelled" and job["kept"] == 2 and closed == [("cancelled", None, None)]


def test_the_web_ui_forwards_the_tidal_ask_with_only_known_fields(tmp_path):
    from fastapi.testclient import TestClient
    from cadence.web.app import create_app
    posts = []

    class Link:
        def post(self, path, body, timeout):
            posts.append((path, body))
            return 200, {"ok": True}
    path = str(tmp_path / "w.db")
    db.migrate(db.connect(path))
    c = TestClient(create_app(path, serve_link=Link()))
    assert c.post("/add/find/tidal-preview", json={"job": 3, "candidate": 1, "folder": 0, "evil": 1}).status_code == 200
    assert c.post("/add/find/tidal-get", json={"job": 3, "candidate": 1, "confirm": True, "path": "/etc"}).status_code == 200
    assert posts == [("/find/tidal/preview", {"job": 3, "candidate": 1}),
                     ("/find/tidal/get", {"job": 3, "candidate": 1, "confirm": True})]
