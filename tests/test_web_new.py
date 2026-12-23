"""New releases: the page's data and routes, "Get it" and "Get it that day" (inbox/wish.py and serve's side of it)."""
import json
import threading

import pytest

pytest.importorskip("fastapi")
import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cadence import cli  # noqa: E402
from cadence.catalog import add  # noqa: E402
from cadence.fetch.cancel import Cancelled  # noqa: E402
from cadence.inbox import watch, wish  # noqa: E402
from cadence.inbox.server import Inbox, serve  # noqa: E402
from cadence.ledger import db  # noqa: E402
from cadence.sources.base import ArtistRef  # noqa: E402
from cadence.web import data, fold, news, orbit, wall  # noqa: E402
from cadence.web.app import create_app  # noqa: E402
from tests.fakes import FakeCatalog, make_gate, trk  # noqa: E402
from tests.fetch_fakes import add_artist, add_recording, add_release, add_track  # noqa: E402

KEY = "k" * 32
BO = ArtistRef(11, "Bo")


def day(c, n):
    return c.execute("SELECT date('now', ?)", (f"{n:+d} days",)).fetchone()[0]


def songs(c, artist, release, n, first=1):
    out = []
    for i in range(first, first + n):
        rec = add_recording(c, artist, f"Song {release}-{i}")
        add_track(c, release, rec, i, f"Song {release}-{i}", release * 100 + i)
        out.append(rec)
    return out


def own(c, artist, recs):
    for r in recs:
        c.execute("INSERT INTO file(path, source, codec, lossy, artist_id, recording_id, match, bit_depth) VALUES (?, 'tidal', 'flac', 0, ?, ?, 'isrc', 16)",
                  (f"Bo/x/{r}.flac", artist, r))


@pytest.fixture
def path(tmp_path):
    """Bo (followed): 1 Out (2 songs, one yours), 2 Mine (yours), 3 Soon (5 days ahead, no songs listed of 9). Cy (not followed): 4 Other."""
    p = str(tmp_path / "cadence.db")
    c = db.connect(p)
    db.migrate(c)
    bo, cy = add_artist(c, "Bo", 11), add_artist(c, "Cy", 12)
    c.execute("UPDATE artist SET followed = 1 WHERE id = ?", (bo,))
    for title, who, ref, off in (("Out", bo, 101, -3), ("Mine", bo, 102, -20), ("Soon", bo, 103, 5), ("Other", cy, 104, -1)):
        add_release(c, who, title, ref, "album", day(c, off))
    c.execute("UPDATE release SET num_tracks = 9 WHERE id = 3")
    own(c, bo, songs(c, bo, 1, 2)[:1] + songs(c, bo, 2, 1))
    songs(c, cy, 4, 1)
    c.commit()
    c.close()
    return p


@pytest.fixture
def conn(path):
    c = db.connect(path)
    yield c
    c.close()


# ---- the page's data ----

def test_the_feed_is_oldest_first_and_says_what_is_yours(conn):
    f = news.feed(conn)
    assert (f["ledger"], f["scope"], f["fell_back"], f["today"]) == (True, "followed", False, day(conn, 0))
    assert [(r["title"], r["own"], r["songs"], r["wait"], r["job"], r["tidal"]) for r in f["releases"]] == [
        ("Mine", 1, 1, None, None, True), ("Out", 1, 2, None, None, True), ("Soon", 0, 9, None, None, True)]
    assert f["releases"][0]["q"] == "lossless" and f["releases"][2]["q"] is None
    assert [r["title"] for r in news.feed(conn, "all")["releases"]] == ["Mine", "Out", "Other", "Soon"]


def test_the_feed_without_a_ledger_and_when_nobody_is_followed(conn):
    assert news.feed(None) == {"ledger": False, "today": "", "scope": "followed", "fell_back": False, "releases": []}
    conn.execute("UPDATE artist SET followed = 0")
    f = news.feed(conn)
    assert f["fell_back"] and len(f["releases"]) == 4


def test_the_feed_shows_the_download_and_why_the_last_one_failed(conn):
    pay = json.dumps({"kind": "release", "release_id": 1})
    conn.execute("INSERT INTO job(kind, target, stage, state, error, payload) VALUES ('fetch', 'Bo - Out', 'failed', 'failed', 'no lossless copy was found', ?)", (pay,))
    one = lambda: next(r for r in news.feed(conn)["releases"] if r["id"] == 1)  # noqa: E731
    assert one()["why"] == "no lossless copy was found" and one()["job"] is None
    conn.execute("INSERT INTO job(kind, target, stage, state, payload) VALUES ('fetch', 'Bo - Out', 'downloading 1/2', 'running', ?)", (pay,))
    r = one()
    assert r["why"] is None and (r["job"]["running"], r["job"]["done"], r["job"]["total"]) == (True, 1, 2)
    conn.execute("UPDATE job SET state = 'cancelled' WHERE state = 'running'")
    assert one()["why"] is None                                       # the newest one counts


def test_a_release_tidal_does_not_have_has_to_be_looked_for(conn):
    conn.execute("DELETE FROM release_source WHERE release_id = 1")
    conn.execute("UPDATE artist SET tidal_match = 'ambiguous' WHERE id = 2")
    assert {r["title"]: r["tidal"] for r in news.feed(conn, "all")["releases"]} == {"Mine": True, "Out": False, "Other": False, "Soon": True}


# ---- wishes ----

def test_a_wish_is_due_on_its_day_and_again_until_it_gives_up(conn):
    assert wish.ask(conn, 3) and wish.ask(conn, 3) and not wish.ask(conn, 99)
    assert wish.due(conn) == []
    conn.execute("UPDATE release SET release_date = date('now') WHERE id = 3")
    assert wish.due(conn) == [3]
    assert wish.ended(conn, 3, 9, "nothing yet") == "again" and wish.due(conn) == []
    for n in range(wish.TRIES_MAX - 1):
        conn.execute("UPDATE release_wish SET tried_at = datetime('now', '-7 hours')")
        assert wish.due(conn) == [3]
        how = wish.ended(conn, 3, 9, "nothing yet")
    conn.execute("UPDATE release_wish SET tried_at = datetime('now', '-7 hours')")
    assert how == "gave up" and wish.due(conn) == []
    assert news.feed(conn)["releases"][-1]["wait"] == {"tries": wish.TRIES_MAX, "note": "nothing yet", "gave_up": True}
    assert wish.ask(conn, 3) and wish.due(conn) == [3]                # asked again: it starts over
    assert wish.ended(conn, 3, 0, "") == "done" and not conn.execute("SELECT 1 FROM release_wish").fetchone()


def test_a_wish_is_for_the_album_whatever_its_edition(conn):
    other = add_release(conn, 1, "Soon", 109, "album", day(conn, 5))
    wish.ask(conn, 3)
    assert next(r for r in news.feed(conn)["releases"] if r["title"] == "Soon")["wait"]["tries"] == 0
    wish.ask(conn, other, False)
    assert not conn.execute("SELECT 1 FROM release_wish").fetchone()


def test_the_other_pages_know_about_the_wish(conn):
    soon = lambda: (next(r for r in wall.home(conn)["releases"] if r["title"] == "Soon")["wait"],  # noqa: E731
                    next(r for r in fold.artist(conn, 1)["releases"] if r["title"] == "Soon")["wait"])
    assert soon() == (False, False)
    wish.ask(conn, 3)
    assert soon() == (True, True)


def test_what_is_not_out_yet_is_not_a_gap_on_add(conn):
    songs(conn, 1, 3, 2)
    assert [r["title"] for r in orbit.gaps(conn)] == ["Out"]


def test_the_watch_does_not_ask_again_about_a_wanted_release(conn):
    since = "2000-01-01 00:00:00"
    from datetime import datetime, timezone
    ids = lambda: {r["id"] for r in watch.new_releases(conn, since, datetime.now(timezone.utc))}  # noqa: E731
    assert 3 in ids()
    wish.ask(conn, 3)
    assert 3 not in ids() and 1 in ids()


# ---- the web side ----

class Link:
    def __init__(self):
        self.posts = []

    def get(self, path, params=None, timeout=0):
        return 200, {}

    def post(self, path, body, timeout=0):
        self.posts.append((path, body))
        return 202, {"position": 0}


def test_the_page_its_list_and_its_data(path):
    cl = TestClient(create_app(path))
    page = cl.get("/new?show=upcoming&scope=all").text
    assert 'data-scope="all"' in page and 'data-show="upcoming"' in page and "focus.js" in page and 'href="/new?view=list"' in page
    assert 'data-scope="followed"' in cl.get("/new?scope=<b>").text
    assert "Soon" in cl.get("/new?view=list").text and "data-focus" not in cl.get("/new?view=list").text
    assert len(cl.get("/api/new").json()["releases"]) == 3 and len(cl.get("/api/new?scope=all").json()["releases"]) == 4


def test_the_page_without_a_ledger(tmp_path):
    cl = TestClient(create_app(tmp_path / "none.db"))
    assert "No ledger yet" in cl.get("/new").text and cl.get("/api/new").json()["ledger"] is False
    assert cl.post("/new/1/wait", json={"on": True}).status_code == 409


def test_asking_for_the_day_writes_the_wish(path, conn):
    cl = TestClient(create_app(path))
    assert cl.post("/new/3/wait", json={"on": True}).json() == {"wait": True}
    assert conn.execute("SELECT release_id FROM release_wish").fetchone()[0] == 3
    assert cl.post("/new/3/wait", json={"on": False}).json() == {"wait": False}
    assert conn.execute("SELECT COUNT(*) FROM release_wish").fetchone()[0] == 0
    assert cl.post("/new/99/wait", json={"on": True}).status_code == 404
    assert cl.post("/new/3/wait", json={"on": 1}).status_code == 400
    assert cl.post("/new/3/wait", content="on=1").status_code == 415
    assert cl.post("/new/3/wait", json={"on": True}, headers={"Origin": "http://elsewhere"}).status_code == 403


def test_getting_one_goes_to_the_server(path):
    link = Link()
    cl = TestClient(create_app(path, serve_link=link))
    assert cl.post("/new/1/get", json={}).status_code == 202 and link.posts == [("/release/get", {"release_id": 1})]
    assert cl.post("/new/1/get", json={}, headers={"Origin": "http://elsewhere"}).status_code == 403 and len(link.posts) == 1
    assert TestClient(create_app(path)).post("/new/1/get", json={}).status_code == 503


# ---- the server side ----

class Adder:
    def __init__(self, cat):
        self.cat = cat

    def paused_until(self, conn):
        return None

    def catalog(self, conn):
        return self.cat


class Bell:
    def __init__(self):
        self.sent = []

    def send(self, title, message, actions=(), tags=()):
        self.sent.append(title)


class Fetch:
    """A run_fetch that places every song, or nothing; `hold` keeps it busy until it is set."""
    def __init__(self, places=True):
        self.places, self.asked, self.hold, self.started = places, [], None, threading.Event()

    def __call__(self, conn, items, *, cancel=None, out=print, artists=None):
        self.asked.append(([i.title for i in items], artists))
        self.started.set()
        if self.hold is not None:
            for _ in range(200):
                if cancel.is_set():
                    raise Cancelled(result={"placed": 0})
                if self.hold.wait(0.05):
                    break
        for i in items:
            if self.places:
                own(conn, i.artist_id, [i.recording_id])
                conn.commit()                                         # like fetch_items: a placed song is written before it is said
            out(f"  {'placed' if self.places else 'no_lossless'}  {i.target_rel}")
        return {"placed": len(items) if self.places else 0, "no_lossless": 0 if self.places else len(items)}


@pytest.fixture
def box(path, monkeypatch):
    monkeypatch.setenv("CADENCE_LIBRARY", "/nowhere/library")
    monkeypatch.setenv("CADENCE_STAGING", "/nowhere/staging")
    made = []

    def make(places=True, cat=None):
        fetch, bell = Fetch(places), Bell()
        b = Inbox(lambda: db.connect(path), KEY, run_fetch=fetch, notifier=bell, quality="LOSSLESS", log=lambda *_: None,
                  adder=Adder(cat or FakeCatalog(make_gate())))
        b.fetch, b.bell = fetch, bell
        made.append(b)
        return b
    yield make
    for b in made:
        b.stop()


def test_get_it_fetches_only_what_is_missing(box, conn):
    b = box()
    code, out = b.release_get({"release_id": 1})
    assert code == 202 and out["position"] == 0 and b.wait_downloads(10)
    assert b.fetch.asked == [(["Song 1-2"], {1})]
    job = conn.execute("SELECT target, state, stage, payload FROM job").fetchone()
    assert tuple(job) == ("Bo - Out", "done", "done, 1 placed", '{"kind": "release", "release_id": 1}')
    assert b.release_get({"release_id": 1}) == (400, {"error": "nothing is missing"}) and b.bell.sent == []
    assert b.release_get({"release_id": 99})[0] == 400 and b.release_get({"release_id": True})[0] == 400


def test_get_it_says_when_nothing_was_found(box, conn):
    b = box(places=False)
    b.release_get({"release_id": 1})
    assert b.wait_downloads(10)
    assert tuple(conn.execute("SELECT state, error FROM job").fetchone()) == ("failed", "no lossless copy was found")


def test_the_same_release_is_not_queued_twice(box):
    b = box()
    b.fetch.hold = threading.Event()
    assert b.release_get({"release_id": 1})[0] == 202 and b.fetch.started.wait(10)
    assert b.release_get({"release_id": 1})[0] == 409 and b.release_get({"release_id": 4})[0] == 202
    b.fetch.hold.set()
    assert b.wait_downloads(10) and len(b.fetch.asked) == 2


def out_now(conn):
    wish.ask(conn, 3)
    conn.execute("UPDATE release SET release_date = date('now') WHERE id = 3")
    conn.commit()


def test_on_the_day_the_song_list_is_looked_up_and_it_comes_in(box, conn):
    cat = FakeCatalog(make_gate(), tracks={103: [trk(1, "One", 100, number=1, artists=[BO]), trk(2, "Two", 100, number=2, artists=[BO])]})
    b = box(cat=cat)
    assert wish.ask(conn, 3) and b.wishes() == []                     # not out yet
    out_now(conn)
    assert b.wishes() == [3] and b.wait_downloads(10)
    assert b.fetch.asked == [(["One", "Two"], {1})] and b.bell.sent == ["New music is here"]
    assert not conn.execute("SELECT 1 FROM release_wish").fetchone()
    assert conn.execute("SELECT num_tracks FROM release WHERE id = 3").fetchone()[0] == 2                 # nine were announced, two came out
    assert b.wishes() == []


def test_a_day_with_nothing_to_get_is_tried_again_and_then_said(box, conn):
    b = box(cat=FakeCatalog(make_gate(), tracks={103: []}))
    out_now(conn)
    assert b.wishes() == [3] and b.wait_downloads(10)
    assert b.fetch.asked == [] and b.bell.sent == [] and b.wishes() == []
    assert tuple(conn.execute("SELECT tries, note, gave_up FROM release_wish").fetchone()) == (1, "no lossless copy was found", 0)
    conn.execute("UPDATE release_wish SET tries = ?, tried_at = datetime('now', '-7 hours')", (wish.TRIES_MAX - 1,))
    conn.commit()
    assert b.wishes() == [3] and b.wait_downloads(10) and b.bell.sent == ["A new release did not come in"]


def test_a_failing_run_is_written_on_the_wish(box, conn):
    b = box()
    b.run_fetch = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Tidal gate paused"))
    songs(conn, 1, 3, 9)
    out_now(conn)
    b.wishes()
    assert b.wait_downloads(10) and "Tidal gate paused" in conn.execute("SELECT note FROM release_wish").fetchone()[0]


def test_one_that_came_in_some_other_way_needs_no_download(box, conn):
    b = box()
    own(conn, 1, songs(conn, 1, 3, 9))
    out_now(conn)
    assert b.wishes() == [] and not conn.execute("SELECT 1 FROM release_wish").fetchone() and b.bell.sent == []


@pytest.mark.parametrize("running", [True, False])
def test_cancelling_the_download_takes_the_wish_back(box, conn, running):
    b = box()
    songs(conn, 1, 3, 9)
    out_now(conn)
    b.fetch.hold = threading.Event()
    if not running:                                                   # something else is on, so it waits in line
        assert b.release_get({"release_id": 4})[0] == 202 and b.fetch.started.wait(10)
    assert b.wishes() == [3]
    if running:
        assert b.fetch.started.wait(10)
    assert b.job_cancel(conn.execute("SELECT id FROM job WHERE target = 'Bo - Soon'").fetchone()[0])[0] == 200
    b.fetch.hold.set() if not running else None
    assert b.wait_downloads(10) and not conn.execute("SELECT 1 FROM release_wish").fetchone() and b.wishes() == []
    assert conn.execute("SELECT state FROM job WHERE target = 'Bo - Soon'").fetchone()[0] == "cancelled"


def test_a_queued_release_survives_a_restart(box, conn):
    pay = lambda n: json.dumps({"kind": "release", "release_id": n})  # noqa: E731
    conn.execute("INSERT INTO job(kind, target, stage, state, payload, seq) VALUES ('fetch', 'Bo - Out', 'waiting', 'queued', ?, 1)", (pay(1),))
    conn.execute("INSERT INTO job(kind, target, stage, state, payload, seq) VALUES ('fetch', 'Bo - Gone', 'waiting', 'queued', ?, 2)", (pay(77),))
    conn.commit()
    b = box()
    b.resume()
    assert b.wait_downloads(10) and b.fetch.asked == [(["Song 1-2"], {1})]
    assert [r[0] for r in conn.execute("SELECT state FROM job ORDER BY id")] == ["done", "failed"]


def test_watching_looks_at_once_and_stops_with_the_server(box, conn):
    b = box()
    songs(conn, 1, 3, 9)
    out_now(conn)
    over = b.watch_wishes(every_s=3600)
    assert b.fetch.started.wait(10) and b.wait_downloads(10)
    b.stop()
    assert over.is_set()


def test_the_route_needs_the_key_and_the_same_site(box):
    b = box()
    httpd = serve(b, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/release/get"
    try:
        assert requests.post(url, json={"release_id": 1}, timeout=10).status_code == 401
        auth = {"Authorization": f"Bearer {KEY}"}
        assert requests.post(url, json={"release_id": 1}, headers={**auth, "Origin": "http://elsewhere"}, timeout=10).status_code == 403
        assert requests.post(url, json={"release_id": 1}, headers=auth, timeout=10).status_code == 202
        assert b.wait_downloads(10)
    finally:
        httpd.shutdown()


def test_without_the_folders_it_says_so(box, monkeypatch):
    b = box()
    monkeypatch.delenv("CADENCE_STAGING")
    assert b.release_get({"release_id": 1})[0] == 503


def test_look_again_asks_even_with_a_list_when_told_to(conn):
    cat = FakeCatalog(make_gate(), tracks={101: [trk(9, "Nine", 100, number=9, artists=[BO])]})
    assert add.look_again(conn, cat, 1) == 2 and cat.track_calls == []
    assert add.look_again(conn, cat, 1, fresh=True) == 2 and cat.track_calls == [101]


def test_the_real_runner_passes_the_cancel_and_the_output_on(monkeypatch, tmp_path, conn):
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    monkeypatch.setenv("CADENCE_STAGING", str(tmp_path / "staging"))
    monkeypatch.setenv("CADENCE_SOURCE", "tidal")
    monkeypatch.delenv("CADENCE_FALLBACKS", raising=False)
    seen = {}
    monkeypatch.setattr(cli, "_gate", lambda c: make_gate())
    monkeypatch.setattr(cli, "_login", lambda gate, token: "session")
    monkeypatch.setattr(cli, "_announce", lambda *a, **k: None)
    monkeypatch.setattr(cli, "fetch_items", lambda *a, **k: seen.update(k) or {"placed": 0})
    run, err = cli._request_runner("LOSSLESS")
    stop, said = threading.Event(), []
    assert err is None and run(conn, [], cancel=stop, out=said.append, artists={1}) == {"placed": 0}
    assert seen["cancel"] is stop and seen["out"] == said.append
    assert run(conn, []) == {"placed": 0} and seen["cancel"] is None   # as an approved request calls it
    assert data.new_releases(conn)["count"] == 3
