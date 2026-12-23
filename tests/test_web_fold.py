"""Artist and Album (the fold), what the Library passes on to them, and serve's half: which artist, and looking a track list up again."""
import sqlite3
import threading

import pytest

pytest.importorskip("fastapi")
import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import ledger_gen  # noqa: E402
from cadence.catalog import add  # noqa: E402
from cadence.inbox import server  # noqa: E402
from cadence.inbox.server import Inbox, serve  # noqa: E402
from cadence.ledger import db  # noqa: E402
from cadence.sources.base import ArtistRef  # noqa: E402
from cadence.web import data, fold, wall  # noqa: E402
from cadence.web.app import create_app  # noqa: E402
from tests.fakes import FakeCatalog, make_gate, rel, trk  # noqa: E402
from tests.fetch_fakes import add_artist, add_release  # noqa: E402

KEY = "k" * 32
BO, OTHER = ArtistRef(11, "Bo"), ArtistRef(12, "Bo")


class Serve:
    def __init__(self):
        self.posts, self.gets = [], []

    def get(self, path, params=None, timeout=0):
        self.gets.append(path)
        return 200, {}

    def post(self, path, body, timeout=0):
        self.posts.append((path, body))
        return 200, {"ok": True}


def song(c, artist, release, title, number, disc=1, secs=200, rec=None):
    """A track (on a recording of its own unless `rec` is given); returns the recording."""
    if rec is None:
        rec = c.execute("INSERT INTO recording(artist_id, title, norm_title, duration_s) VALUES (?, ?, ?, ?)", (artist, title, title.lower(), secs)).lastrowid
    c.execute("INSERT INTO track(release_id, recording_id, disc, number, title, duration_s) VALUES (?, ?, ?, ?, ?, ?)", (release, rec, disc, number, title, secs))
    return rec


def own(c, artist, rec, path, lossy=0, size=1000, mtime=0):
    return c.execute("INSERT INTO file(path, source, codec, lossy, artist_id, recording_id, match, size, mtime) VALUES (?, 'tidal', ?, ?, ?, ?, 'isrc', ?, ?)",
                     (path, "mp3" if lossy else "flac", lossy, artist, rec, size, mtime)).lastrowid


@pytest.fixture
def path(tmp_path):
    """Bo: First Light (2001, two discs, one song missing, one lossy), its deluxe edition, Later (2010, none owned) and a hidden one."""
    p = str(tmp_path / "cadence.db")
    c = db.connect(p)
    db.migrate(c)
    bo = add_artist(c, "Bo", 11)
    later, first, deluxe, hidden = (add_release(c, bo, t, ref, k, d) for t, ref, k, d in (
        ("Later", 101, "single", "2010-05-01"), ("First Light", 102, "album", "2001-02-03"),
        ("First Light (Deluxe)", 103, "album", "2003-01-01"), ("Junk", 104, "album", "1999-01-01")))
    c.execute("UPDATE release SET group_key = 'first' WHERE id IN (?, ?)", (first, deluxe))
    c.execute("UPDATE release SET hidden_reason = 'user' WHERE id = ?", (hidden,))
    a, b, d = (song(c, bo, first, t, n, disc) for t, n, disc in (("One", 1, 1), ("Two", 2, 1), ("Three", 1, 2)))
    for n, r in enumerate((a, b, d), 1):
        song(c, bo, deluxe, "Again", n, rec=r)
    song(c, bo, deluxe, "Bonus", 4)
    song(c, bo, later, "Later", 1)
    song(c, bo, hidden, "Nope", 1)
    own(c, bo, a, "Bo/First Light/01 One.flac", mtime=500)
    own(c, bo, b, "Bo/First Light/02 Two.mp3", lossy=1, size=300, mtime=900)
    c.commit()
    c.close()
    return p


def ids(path):
    c = sqlite3.connect(path)
    out = dict(c.execute("SELECT title, id FROM release"))
    c.close()
    return out


def client(path, serve_link=None):
    return TestClient(create_app(path, serve_link=serve_link))


# ---- what the page draws ----

def test_the_fold_has_every_release_oldest_first_with_one_entry_per_song(path):
    d = client(path).get("/api/fold/1").json()
    assert [r["title"] for r in d["releases"]] == ["First Light", "Later"]                 # editions are one release, hidden ones are left out
    first = d["releases"][0]
    assert first["editions"] == 2 and first["date"] == "2001-02-03" and first["type"] == "album"
    assert [(s[1], s[2], s[3], s[4], s[5]) for s in first["songs"]] == [("One", 200, "a", 1, 1), ("Two", 200, "c", 1, 2), ("Three", 200, "b", 2, 1)]
    assert (d["owned"], d["total"]) == (2, 5)                                              # with the bonus song of the other edition
    w = client(path).get("/api/wall").json()[0]
    assert (w[4], w[5], w[6]) == (d["total"], d["owned"], 1)                               # the Library says the same
    assert d["linked"] is True and d["followed"] is False


def test_a_link_to_one_edition_opens_that_edition(path):
    i = ids(path)
    d = client(path).get("/api/fold/1", params={"release": i["First Light (Deluxe)"]}).json()
    assert [r["title"] for r in d["releases"]] == ["First Light (Deluxe)", "Later"] and len(d["releases"][0]["songs"]) == 4


@pytest.mark.parametrize("seed", range(12))
def test_the_fold_and_the_library_agree_on_any_ledger(tmp_path, seed):
    p = str(tmp_path / "r.db")
    led = ledger_gen.build(seed, p)
    led.conn.commit()
    led.conn.close()
    conn = data.open_ro(p)
    try:
        for row in wall.artists(conn):
            d = fold.artist(conn, row[0])
            assert (len(d["releases"]), d["total"], d["owned"]) == (row[3], row[4], row[5])
            for r in d["releases"]:
                assert len({s[0] for s in r["songs"]}) == len(r["songs"])
                assert set(fold.album(conn, r["id"])["songs"]) == {s[0] for s in r["songs"]}
    finally:
        conn.close()


def test_an_open_album_says_what_each_song_is_on_disk(path):
    i = ids(path)
    c = client(path)
    d = c.get(f"/api/fold/album/{i['First Light']}").json()
    songs = [d["songs"][str(s[0])] for s in c.get("/api/fold/1").json()["releases"][0]["songs"]]
    assert [s["size"] for s in songs] == [1000, 300, 0] and songs[2]["ids"] == [] and songs[2]["q"] == ""
    assert "MP3" in songs[1]["q"] and d["bytes"] == 1300 and sorted(d["ids"]) == sorted(songs[0]["ids"] + songs[1]["ids"])
    assert not any(s["card"] for s in songs)
    assert c.get("/api/fold/album/99999").status_code == 404 and c.get("/api/fold/99999").status_code == 404


def test_a_song_on_the_player_card_says_so(path):
    c = sqlite3.connect(path)
    c.execute("INSERT INTO card(uuid, last_seen) VALUES ('U1', '2026-12-01 10:00:00')")
    c.execute("INSERT INTO card_album(card_uuid, path, files, bytes) VALUES ('U1', 'Bo/First Light', 2, 1300)")
    c.commit()
    c.close()
    songs = client(path).get(f"/api/fold/album/{ids(path)['First Light']}").json()["songs"].values()
    assert [s["card"] for s in songs] == [True, True, False]


def test_only_this_artists_downloads_are_listed(path):
    c = sqlite3.connect(path)
    for target, state in (("Bo - Later", "queued"), ("Bo - discography (album)", "running"), ("Someone - Else", "queued")):
        c.execute("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', ?, 'download', ?)", (target, state))
    c.commit()
    c.close()
    jobs = client(path).get("/api/fold/1").json()["jobs"]
    assert [(j["title"], j["running"]) for j in jobs] == [("", True), ("Later", False)]


# ---- the pages ----

def test_artist_and_album_are_the_fold_and_the_lists_are_one_step_away(path):
    i, c = ids(path), client(path)
    html = c.get("/artist/1").text
    assert "/static/fold.js" in html and 'data-artist="1"' in html and "<title>Bo" in html
    html = c.get(f"/album/{i['Later']}").text
    assert "/static/fold.js" in html and f'data-album="{i["Later"]}"' in html and "<title>Later" in html
    for url in ("/artist/1?view=list", f"/album/{i['Later']}?view=list", f"/album/{i['Junk']}"):       # a hidden release is not in the fold
        r = c.get(url)
        assert r.status_code == 200 and "/static/fold.js" not in r.text, url
    assert c.get("/artist/99").status_code == 404 and c.get("/album/99999").status_code == 404
    lib = c.get("/library").text
    assert "/static/fold.js" in lib and "/static/wall.js" in lib and "/static/fold.js" in c.get("/sw.js").text


def test_names_are_escaped_in_the_page(path):
    c = sqlite3.connect(path)
    c.execute("UPDATE artist SET name = '<i>\"Bo\"' WHERE id = 1")
    c.commit()
    c.close()
    html = client(path).get("/artist/1").text
    assert '<i>"' not in html and "&lt;i&gt;" in html
    js = client(path).get("/static/fold.js").text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


# ---- the Library's side ----

def test_library_search_finds_albums_by_their_name(path):
    c = client(path)
    r, = c.get("/api/wall/find", params={"q": "later"}).json()
    assert (r["title"], r["artist"], r["artist_id"], r["year"]) == ("Later", "Bo", 1, "2010") and r["runs"]
    assert c.get("/api/wall/find", params={"q": "bo"}).json() == []                         # an artist who matches is on the wall already
    assert c.get("/api/wall/find", params={"q": "  "}).json() == [] and "Junk" not in c.get("/api/wall/find", params={"q": "junk"}).text


def test_library_orders_by_what_came_in_last_and_by_plays(path):
    c = db.connect(path)
    al = add_artist(c, "Al", 13)
    r = add_release(c, al, "Old", 105)
    own(c, al, song(c, al, r, "Old", 1), "Al/Old/01.flac", mtime=700)
    c.execute("INSERT INTO artist_play(norm_name, name, plays) VALUES ('al', 'Al', 40)")
    c.commit()
    c.close()
    conn = data.open_ro(path)
    try:
        assert [r["artist"] for r in data.library(conn, sort="added")] == ["Bo", "Al"]
        assert [r["artist"] for r in data.library(conn, sort="played")] == ["Al", "Bo"]
        assert {a[1]: (a[9], a[10]) for a in wall.artists(conn)} == {"Al": (700, 40), "Bo": (900, 0)}
    finally:
        conn.close()


# ---- actions from the page ----

def test_follow_and_stop_following(path):
    c = client(path)
    assert c.post("/artist/1/follow", json={"on": True}).json() == {"followed": True}
    assert c.get("/api/fold/1").json()["followed"] is True
    assert c.post("/artist/1/follow", json={"on": False}).json() == {"followed": False} and c.get("/api/fold/1").json()["followed"] is False
    assert c.post("/artist/1/follow", json={"on": 1}).status_code == 400 and c.post("/artist/99/follow", json={"on": True}).status_code == 404
    assert c.post("/artist/1/follow", json={"on": True}, headers={"origin": "http://evil.example"}).status_code == 403


def test_the_page_forwards_only_what_serve_knows(path):
    s = Serve()
    c = client(path, s)
    c.post("/add/tracks/7", json={"evil": 1})
    c.post("/add/artist/candidates", json={"artist_id": 1, "evil": 1})
    c.post("/add/artist/start", json={"tidal_id": 5, "artist_id": 1, "evil": 1})
    assert s.posts == [("/release/tracks", {"release_id": 7}), ("/artist/candidates", {"artist_id": 1}), ("/add/artist", {"tidal_id": 5, "artist_id": 1})]
    for url in ("/add/tracks/7", "/add/artist/candidates"):
        assert c.post(url, json={}, headers={"origin": "http://evil.example"}).status_code == 403
        assert client(path).post(url, json={}).status_code == 503


# ---- choosing a copy of what is missing ----

def test_every_get_stays_in_the_app(path):
    i, c = ids(path), client(path, Serve())
    first = c.get(f"/album/{i['First Light']}?view=list").text
    assert f"/album/{i['First Light']}?get=" in first and f"/album/{i['First Light']}?get=all" in first
    assert "?get=" not in c.get(f"/album/{i['Junk']}").text and "/add?artist=Bo&amp;album=Junk" in c.get(f"/album/{i['Junk']}").text      # the fold does not show it
    for html in (first, c.get("/artist/1").text, c.get(f"/album/{i['Later']}").text, c.get("/static/fold.js").text, c.get("/static/ux.js").text):
        assert "8765/search" not in html and "data-grab" not in html and "/search/'" not in html


def test_looking_for_copies_is_forwarded(path):
    s = Serve()
    c = client(path, s)
    assert c.get("/add/copies/7").status_code == 200 and s.gets == ["/search/7/data?kind=flac"]
    assert c.post("/add/copies/7/look", json={"evil": 1}).json() == {"ok": True} and s.posts == [("/search/7/run", {})]
    assert c.post("/add/copies/7/look", json={}, headers={"origin": "http://evil.example"}).status_code == 403
    assert client(path).get("/add/copies/7").status_code == 503 and len(s.posts) == 1


def test_a_download_of_certain_songs_says_which(path):
    c = db.connect(path)
    for target, payload in (("Bo - First Light", '{"kind": "grab", "rid": 1, "only": [3]}'), ("Bo - Later", '{"kind": "grab", "rid": 2, "only": null}'),
                            ("Bo - Quay", None), ("Bo - Odd", "not json")):
        c.execute("INSERT INTO job(kind, target, state, payload) VALUES ('fetch', ?, 'queued', ?)", (target, payload))
    c.commit()
    c.close()
    assert [(j["title"], j["songs"]) for j in client(path).get("/api/fold/1").json()["jobs"]] == [("First Light", [3]), ("Later", None), ("Quay", None), ("Odd", None)]


# ---- serve: which artist is it ----

@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    yield c
    c.close()


def test_pin_says_which_artist_one_of_yours_is(conn):
    bo = add_artist(conn, "Bo", None, "ambiguous")
    conn.execute("UPDATE artist SET tidal_candidates = '[]' WHERE id = ?", (bo,))
    assert add.pin(conn, bo, 11, "Bo") == "pinned"
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (bo,)).fetchone()
    assert (row["name"], row["tidal_id"], row["tidal_match"], row["tidal_candidates"]) == ("Bo", 11, "manual", None)
    assert add.pin(conn, bo, 11, "Bo") == "resumed"                                          # its releases never came: that may be tried again
    with pytest.raises(add.AddError, match="already another"):
        add.pin(conn, bo, 12, "Bo")
    add_release(conn, bo, "First", 1)
    with pytest.raises(add.AddError, match="already has"):
        add.pin(conn, bo, 11, "Bo")


def test_pin_refuses_an_artist_you_already_have_and_nonsense(conn):
    add_artist(conn, "Bo Diddley", 11)
    bo = add_artist(conn, "Bo", None, "ambiguous")
    with pytest.raises(add.AddError, match="Bo Diddley"):
        add.pin(conn, bo, 11, "Bo")
    for artist, tidal in ((99, 12), (bo, 0), (bo, True), (bo, "12")):
        with pytest.raises(add.AddError):
            add.pin(conn, artist, tidal, "Bo")
    assert conn.execute("SELECT tidal_match FROM artist WHERE id = ?", (bo,)).fetchone()[0] == "ambiguous"


class NotThere(Exception):
    pass


NotThere.__name__ = "ObjectNotFound"


def test_look_again_brings_the_track_list_in_once(conn):
    bo = add_artist(conn, "Bo", 11)
    r = add_release(conn, bo, "Soon", 500)
    cat = FakeCatalog(make_gate(), fail_on_tracks={500: NotThere("gone")})
    assert add.look_again(conn, cat, r) == 0 and cat.use_cache is False                       # an old answer would say the same
    cat.fail_on_tracks, cat._tracks = {}, {500: [trk(1, "One", 100, number=1, artists=[BO]), trk(2, "Two", 100, number=2, artists=[BO])]}
    assert add.look_again(conn, cat, r) == 2 and cat.track_calls == [500, 500]
    assert [t for t, in conn.execute("SELECT title FROM track WHERE release_id = ? ORDER BY number", (r,))] == ["One", "Two"]
    assert add.look_again(conn, cat, r) == 2 and cat.track_calls == [500, 500]                # it has them: Tidal is not asked
    with pytest.raises(add.AddError):
        add.look_again(conn, cat, 999)


def test_look_again_does_not_swallow_other_errors(conn):
    r = add_release(conn, add_artist(conn, "Bo", 11), "Soon", 500)
    with pytest.raises(ConnectionError):
        add.look_again(conn, FakeCatalog(make_gate(), fail_on_tracks={500: ConnectionError("down")}), r)
    assert not conn.execute("SELECT 1 FROM track").fetchone()


class Adder:
    def __init__(self, cat):
        self.cat, self.until = cat, None

    def paused_until(self, conn):
        return self.until

    def catalog(self, conn):
        return self.cat

    def status(self):
        return []


@pytest.fixture
def site(tmp_path):
    p = tmp_path / "s.db"
    c = db.connect(p)
    db.migrate(c)
    bo = add_artist(c, "Bo", None, "ambiguous")
    own(c, bo, None, "Bo/Harbour/01 One.flac")
    c.execute("UPDATE file SET tag_album = 'Harbour'")
    c.commit()
    c.close()
    cat = FakeCatalog(make_gate(), search={"bo": [OTHER, BO]},
                      releases={11: [rel(500, "Harbour", [BO], "album", "2001-01-01"), rel(501, "Quay", [BO], "album", "2004-01-01")],
                                12: [rel(600, "Techno", [OTHER], "album", "2019-01-01")]},
                      tracks={500: [trk(1, "One", 100, artists=[BO])], 501: [trk(2, "Two", 100, artists=[BO])]})
    inbox = Inbox(lambda: db.connect(p), KEY, run_fetch=None, quality="LOSSLESS", log=lambda *_: None, adder=Adder(cat))
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(where, body, **headers):
        return requests.post(base + where, json=body, headers={"Authorization": f"Bearer {KEY}", **headers}, timeout=10)
    post.base, post.inbox, post.cat, post.path = base, inbox, cat, p
    yield post
    httpd.shutdown()
    inbox.stop()


def test_which_artist_lists_them_with_what_you_own_and_choosing_brings_their_albums(site):
    assert site("/add/artist", {"tidal_id": 11, "artist_id": 1}).status_code == 400           # only one that was offered can be chosen
    d = site("/artist/candidates", {"artist_id": 1}).json()
    best, other = d["candidates"]
    assert (best["id"], best["releases"], best["first_year"], best["last_year"], best["matched"]) == (11, 2, 2001, 2004, 1)
    assert "Harbour" in best["titles"] and other["matched"] == 0 and other["titles"] == ["Techno"] and d["recommendation"] == 11
    r = site("/add/artist", {"tidal_id": 11, "artist_id": 1})
    assert r.status_code == 202 and r.json()["how"] == "pinned"
    for t in threading.enumerate():
        if t.name.startswith("add"):
            t.join(10)
    for _ in range(100):
        j = requests.get(f"{site.base}/add/job/{r.json()['job']}", headers={"Authorization": f"Bearer {KEY}"}, timeout=10).json()
        if j["state"] not in ("starting", "running"):
            break
        threading.Event().wait(0.05)
    assert j["state"] == "done"
    d = fold.artist(data.open_ro(site.path), 1)
    assert d["linked"] and [x["title"] for x in d["releases"]] == ["Harbour", "Quay"]
    c = sqlite3.connect(site.path)
    assert c.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1                         # yours, not a second one of the same name
    c.close()


def test_the_new_routes_need_the_key_json_and_the_same_site(site):
    for where, body in (("/artist/candidates", {"artist_id": 1}), ("/release/tracks", {"release_id": 1})):
        assert requests.post(site.base + where, json=body, timeout=10).status_code == 401
        assert site(where, body, Origin="https://evil.example").status_code == 403
        for bad in ("1", None, 0, True, 10**16):
            assert site(where, {next(iter(body)): bad}).status_code == 400
    assert site("/artist/candidates", {"artist_id": 99}).status_code == 400 and site("/release/tracks", {"release_id": 99}).status_code == 400


def test_tidal_trouble_is_said_plainly(site):
    c = db.connect(site.path)
    r = add_release(c, 1, "Soon", 700)
    c.commit()
    c.close()
    site.cat.fail_on_tracks[700] = ConnectionError("secret-host refused")
    a = site("/release/tracks", {"release_id": r})
    assert a.status_code == 502 and "Tidal did not answer" in a.text and "secret-host" not in a.text
    site.cat.fail_on_releases = {11: ConnectionError("secret-host"), 12: ConnectionError("secret-host")}
    a = site("/artist/candidates", {"artist_id": 1})
    assert a.status_code == 502 and "secret-host" not in a.text
    from datetime import datetime, timedelta, timezone
    site.inbox.adder.until = datetime.now(timezone.utc) + timedelta(hours=1)
    assert site("/release/tracks", {"release_id": r}).status_code == 503 and site("/artist/candidates", {"artist_id": 1}).status_code == 503
