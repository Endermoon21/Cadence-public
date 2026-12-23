"""Add (the orbit), the picks on Home, and pictures of albums that are not in the ledger."""
import json
import threading

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import ledger_gen  # noqa: E402
from cadence.catalog import foryou  # noqa: E402
from cadence.ledger import db  # noqa: E402
from cadence.web import artwork, orbit  # noqa: E402
from cadence.web.app import create_app  # noqa: E402

UUID = "0f0e0d0c-0b0a-4908-8706-050403020100"
JPEG = b"\xff\xd8\xff" + b"j" * 50


class Serve:
    def __init__(self, rows=(), code=200):
        self.rows, self.code, self.calls = list(rows), code, []

    def get(self, path, params=None, timeout=0):
        self.calls.append((path, params))
        return self.code, {"results": self.rows, "sources": {"tidal": "ok", "musicbrainz": "late"}} if self.code == 200 else {"error": "too busy"}

    def post(self, path, body, timeout=0):
        self.calls.append((path, body))
        return 200, {"releases": 2, "tracks": 9}


@pytest.fixture
def path(tmp_path):
    led = ledger_gen.build(7, str(tmp_path / "cadence.db"))
    led.conn.commit()
    led.conn.close()
    return str(tmp_path / "cadence.db")


def client(path, serve=None, **kw):
    return TestClient(create_app(path, serve_link=serve, **kw))


def pick(path, *rows, ok=True):
    conn = db.connect(path)
    for kind, artist, album, release_id, because in rows:
        conn.execute("INSERT INTO for_you(kind, key, artist, album, year, release_id, art, because, score) VALUES (?,?,?,?,'1999',?,?,?,1)",
                     (kind, f"{kind}:{artist.lower()}:{album.lower() if kind == 'album' else ''}", artist, album, release_id,
                      json.dumps([UUID]), json.dumps([{"name": n, "plays": p} for n, p in because])))
    foryou.set_setting(conn, foryou.STATUS, json.dumps({"ok": ok, "at": "2026-12-23 05:00:00"}))
    conn.commit()
    conn.close()


# ---- the page ----

def test_add_is_the_orbit_and_the_list_is_one_step_away(path):
    c = client(path)
    html = c.get("/add").text
    assert "data-orbit" in html and "/static/orbit.js" in html and 'data-serve="0"' in html and "/add?view=list" in html
    html = client(path, Serve()).get("/add", params={"artist": 'A "B" & <C>', "album": "D"}).text
    assert 'data-serve="1"' in html and 'data-album="D"' in html and "<C>" not in html
    assert "view=list&amp;artist=A%20%22B%22%20%26%20%3CC%3E&amp;album=D" in html
    html = c.get("/add?view=list&q=beta").text
    assert "Results for" in html and "data-orbit" not in html and 'name="view" value="list"' in html
    assert 'name="view"' not in c.get("/add/artist").text


def test_links_from_other_pages_open_the_orbit_at_the_album(path):
    c = client(path)
    rid = c.get("/api/orbit/find", params={"q": "gamma"}).json()["results"][0]["id"]
    assert "/add?artist=" in c.get(f"/album/{rid}?view=list").text
    for js in ("horizon.js", "wall.js", "flaps.js", "fold.js", "orbit.js"):
        assert "/add/album" not in c.get(f"/static/{js}").text
    to = lambda url: c.get(url, follow_redirects=False).headers["location"]  # noqa: E731
    assert to("/add/album?artist=A%26B&album=C%20D") == "/add?artist=A%26B&album=C+D" and to("/add/album?q=x%20y") == "/add?q=x+y"
    assert to("/add/album") == "/add" and "data-orbit" not in c.get("/add/album?view=list&artist=A&album=B").text
    assert "/static/orbit.js" in c.get("/sw.js").text


# ---- the ledger's half ----

def test_find_says_what_you_have_song_by_song(path):
    c = client(path)
    rows = c.get("/api/orbit/find", params={"q": "artist 2"}).json()["results"]
    a = next(r for r in rows if r["kind"] == "artist" and r["name"] == "Artist 2")
    assert 0 <= a["owned"] <= a["total"] and a["total"] > 0 and a["key"] == "artist 2" and type(a["partial"]) is bool
    assert all(got <= n for _, got, n in a["discs"]) and len(a["discs"]) <= orbit.DISCS
    al = next(r for r in rows if r["kind"] == "album")
    assert al["id"] and al["have"] and al["key"].startswith(al["artist"].lower())
    assert c.get("/api/orbit/find", params={"q": "gamma"}).json()["results"]
    assert c.get("/api/orbit/find").json() == {"results": []}


def test_one_artist_and_one_album_by_name(path):
    c = client(path)
    got = c.get("/api/orbit/artist", params={"name": "ARTIST 2"}).json()
    assert got["artist"]["name"] == "Artist 2" and got["albums"] and {a["artist"] for a in got["albums"]} == {"Artist 2"}
    assert c.get("/api/orbit/artist", params={"name": "Nobody"}).json() == {}
    al = next(a for a in got["albums"] if "Deluxe Edition" in a["title"])      # the ledger folds that part of a title away
    assert c.get("/api/orbit/album", params={"artist": "artist 2", "album": al["title"].upper()}).json()["key"] == al["key"]
    assert c.get("/api/orbit/album", params={"artist": "Artist 2", "album": "No Such"}).json() == {}


def test_the_start_offers_albums_you_miss_and_says_the_picks_are_not_set_up(path):
    conn = db.connect(path)
    rec = conn.execute("SELECT t.recording_id FROM track t JOIN release r ON r.id = t.release_id WHERE r.type = 'album' AND r.role = 'own' "
                       "AND r.hidden_reason IS NULL ORDER BY t.id").fetchone()[0]
    conn.execute("INSERT INTO file(path, recording_id, source, lossy) VALUES ('x/one.flac', ?, 'tidal', 0)", (rec,))
    conn.commit()
    conn.close()
    s = client(path).get("/api/orbit/start").json()
    assert s["state"] == "off" and s["picks"] == [] and s["played"] == []
    assert s["gaps"] and all(a["kind"] == "album" and orbit.MISSING in a["have"] for a in s["gaps"])
    assert len({a["key"] for a in s["gaps"]}) == len(s["gaps"])


def test_everything_answers_without_a_ledger(tmp_path):
    c = client(str(tmp_path / "none.db"))
    assert "data-orbit" in c.get("/add").text
    assert c.get("/api/orbit/start").json()["gaps"] == [] and c.get("/api/orbit/find?q=abc").json() == {"results": []}
    assert c.get("/api/orbit/artist?name=a").json() == {} and c.get("/api/orbit/album?artist=a&album=b").json() == {}
    assert c.post("/for-you/dismiss", json={"pick": 1}).status_code == 409
    assert not (tmp_path / "none.db").exists()


# ---- the catalogues' half ----

def test_asking_keeps_only_what_is_safe_to_show_and_knows_what_is_yours(path):
    fake = Serve([{"kind": "artist", "name": "Low Orbit", "tidal_id": 7, "art": [f"t/{UUID}", "javascript:x", "t/../../x", 5], "sources": ["tidal", "<b>"]},
                  {"kind": "artist", "name": "Low Orbit", "tidal_id": 8},
                  {"kind": "album", "title": "Gamma", "artist": "Artist 2", "sources": ["tidal"]},
                  {"kind": "album", "title": "New One", "artist": "Low Orbit", "year": "2001-05-01", "type": "Album", "art": None},
                  {"kind": "album", "title": "No artist"}, "junk", None])
    c = client(path, fake)
    out = c.get("/api/orbit/ask", params={"q": "low", "quick": 1}).json()
    assert fake.calls == [("/suggest", {"kind": "all", "q": "low", "artist": None, "limit": 24, "quick": 1})]
    a, gamma, new = out["results"]
    assert a["art"] == [f"t/{UUID}"] and a["sources"] == ["tidal"] and a["tidal_id"] == 7 and a["id"] == 0
    assert gamma["id"] and gamma["have"]                              # the ledger's own row, not the catalogue's
    assert (new["year"], new["type"], new["art"], new["id"]) == ("2001", "album", [], 0)
    assert out["sources"] == {"tidal": "ok", "musicbrainz": "late"}
    c.get("/api/orbit/ask", params={"q": "Low Orbit", "kind": "releases", "ref": "7"})
    assert fake.calls[-1][1] == {"kind": "releases", "q": "Low Orbit", "artist": "7", "limit": 40, "quick": None}
    c.get("/api/orbit/ask", params={"q": "x", "kind": "artist", "ref": "7;drop"})
    assert fake.calls[-1][1]["kind"] == "all" and fake.calls[-1][1]["artist"] is None


def test_asking_with_no_server_or_a_busy_one(path):
    assert client(path).get("/api/orbit/ask?q=low").json() == {"results": [], "sources": {}, "off": True}
    assert client(path, Serve(code=503)).get("/api/orbit/ask?q=low").json()["error"] == "too busy"


def test_getting_the_rest_of_an_artist_goes_through_serve(path):
    fake = Serve()
    c = client(path, fake)
    assert c.post("/add/artist/preview", json={"artist_id": 2, "types": ["album"]}).json()["tracks"] == 9
    assert fake.calls[-1][0] == "/artist/preview" and fake.calls[-1][1]["artist_id"] == 2
    assert c.post("/add/artist/queue", json={"artist_id": 2, "types": ["album"], "confirm": True}).status_code == 200
    assert fake.calls[-1][0] == "/artist/queue"
    assert c.post("/add/artist/queue", content="artist_id=2", headers={"content-type": "application/x-www-form-urlencoded"}).status_code >= 400


# ---- the picks, here and on Home ----

def test_picks_show_on_add_and_home_and_can_be_sent_away(path):
    conn = db.connect(path)
    rel = conn.execute("SELECT r.id, r.title, a.name FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.role = 'own' AND r.type = 'album' "
                       "AND r.hidden_reason IS NULL AND EXISTS (SELECT 1 FROM track t WHERE t.release_id = r.id) AND NOT EXISTS (SELECT 1 FROM track t JOIN "
                       "recording x ON x.id = t.recording_id JOIN recording y ON COALESCE(y.canon_id, y.id) = COALESCE(x.canon_id, x.id) "
                       "JOIN file f ON f.recording_id = y.id WHERE t.release_id = r.id)").fetchone()
    conn.close()
    rows = [("artist", "Low Orbit", "Golden Hours", None, [("Artist 2", 40), ("Artist 2", 40), ("Elsewhere", 2)])]
    if rel:
        rows.append(("album", rel[2], rel[1], rel[0], [(rel[2], 12)]))
    pick(path, *rows)
    c = client(path)
    s = c.get("/api/orbit/start").json()
    p = next(x for x in s["picks"] if x["kind"] == "artist")
    assert s["state"] == "ok" and p["name"] == "Low Orbit" and p["start"] == "Golden Hours" and p["art"] == [f"m/{UUID}"]
    assert p["why"] == ["Artist 2", "Elsewhere"] and p["from"][0] == "artist 2"
    assert s["played"][0]["name"] == "Artist 2" and s["played"][0]["plays"] == 40 and s["played"][0]["id"]
    assert len(s["picks"]) == len(rows)
    home = c.get("/api/home").json()["for_you"]
    top = next(x for x in home["picks"] if x["artist"] == "Low Orbit")
    assert home["state"] == "ok" and (top["title"], top["id"], top["album"], top["art"]) == ("Golden Hours", 0, True, [f"m/{UUID}"])
    assert ">For you<" in (html := c.get("/").text) and "Golden Hours" in html

    label = c.post("/for-you/dismiss", json={"pick": p["pick"]}).json()["label"]
    assert label == "Low Orbit" and len(c.get("/api/home").json()["for_you"]["picks"]) == len(rows) - 1
    assert c.post("/for-you/restore", json={"label": label}).json() == {"ok": True}
    assert len(c.get("/api/orbit/start").json()["picks"]) == len(rows)
    assert c.post("/for-you/restore", json={"label": label}).status_code == 404
    for bad in ({"pick": 999}, {"pick": "1"}, {"pick": True}, {}):
        assert c.post("/for-you/dismiss", json=bad).status_code == 404
    assert c.post("/for-you/burn", json={}).status_code == 404
    assert c.post("/for-you/dismiss", content=f'{{"pick": {p["pick"]}}}', headers={"content-type": "text/plain"}).status_code >= 400


def test_picks_from_before_are_kept_when_the_last_try_failed_and_none_left_says_so(path):
    pick(path, ("artist", "Low Orbit", None, None, [("Artist 2", 3)]), ok=False)
    c = client(path)
    s = c.get("/api/orbit/start").json()
    assert s["state"] == "old" and len(s["picks"]) == 1
    home = c.get("/api/home").json()["for_you"]
    assert home["picks"][0]["title"] == "Low Orbit" and home["picks"][0]["album"] is False
    c.post("/for-you/dismiss", json={"pick": s["picks"][0]["pick"]})
    assert c.get("/api/orbit/start").json()["state"] == "none" and c.get("/api/home").json()["for_you"] == {"state": "none", "picks": []}


# ---- pictures of what is not in the ledger ----

class Http:
    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    def get(self, url, **kw):
        assert kw["allow_redirects"] is False
        self.urls.append(url)
        code, body = self.answers.pop(0)
        if isinstance(body, Exception):
            raise body

        class R:
            status_code, headers = code, {"Location": body} if isinstance(body, str) else {}

            def iter_content(self, n):
                yield body

            def close(self):
                pass
        return R()


def remote(tmp_path, kind, ref, http, **kw):
    return artwork.remote_art(kind, ref, covers_dir=tmp_path, http=http, sleep=lambda s: None, pacer=artwork.Pacer(gap=0), **kw)


def test_a_picture_is_fetched_once_and_kept(tmp_path):
    http = Http((200, JPEG))
    assert remote(tmp_path, "t", UUID, http) == JPEG and "resources.tidal.com" in http.urls[0]
    assert remote(tmp_path, "t", UUID, http) == JPEG and len(http.urls) == 1


def test_a_picture_that_is_not_there_is_not_asked_for_again_for_a_while(tmp_path):
    http = Http((404, b""), (200, JPEG))
    assert remote(tmp_path, "g", UUID, http, now=lambda: 1e9) is None
    miss = next((tmp_path / "remote").glob("*.miss"))
    import os
    os.utime(miss, (1e9, 1e9))
    assert remote(tmp_path, "g", UUID, http, now=lambda: 1e9 + 3600) is None and len(http.urls) == 1
    assert remote(tmp_path, "g", UUID, http, now=lambda: 1e9 + 2 * 86400) == JPEG


def test_redirects_are_followed_only_to_the_archive(tmp_path):
    http = Http((307, "http://archive.org/download/x.jpg"), (302, "https://ia800.us.archive.org/x.jpg"), (200, JPEG))
    assert remote(tmp_path, "m", UUID, http) == JPEG and http.urls[1].startswith("https://archive.org/")
    for n, where in enumerate(("https://evil.example/x.jpg", "https://archive.org.evil.example/x.jpg", "http://127.0.0.1/x", "https://archive.org:8443/x", "file:///etc/passwd", "")):
        http = Http((302, where), (200, JPEG))
        assert remote(tmp_path, "m", f"{UUID[:-4]}000{n}", http) is None and len(http.urls) == 1, where


def test_only_known_kinds_and_shapes_are_ever_asked_for(tmp_path):
    http = Http()
    for kind, ref in (("x", UUID), ("t", "../../etc/passwd"), ("t", UUID.upper()), ("t", UUID + "/x"), ("y", "a b" * 20), ("y", "..%2f" * 9), ("m", ""), ("g", "1")):
        assert remote(tmp_path, kind, ref, http) is None, (kind, ref)
    assert http.urls == []


def test_a_wrong_or_huge_body_is_no_picture_and_a_full_queue_is_busy(tmp_path):
    assert remote(tmp_path, "t", UUID, Http((200, b"<html>"))) is None
    assert remote(tmp_path, "m", UUID, Http((200, JPEG + b"x" * artwork.MAX_CDN_BYTES))) is None
    assert remote(tmp_path, "g", UUID, Http((0, OSError("no network")))) is None
    full = threading.BoundedSemaphore(1)
    full.acquire()
    assert remote(tmp_path, "m", UUID[:-1] + "1", Http(), slots=full, busy_wait=0.01) is artwork.BUSY


def test_the_oldest_pictures_make_room(tmp_path):
    import os
    folder = tmp_path / "remote"
    folder.mkdir()
    for i in range(20):
        (folder / f"{i}.jpg").write_bytes(JPEG)
        os.utime(folder / f"{i}.jpg", (i, i))
    artwork._prune(folder, 10)
    assert sorted(int(p.stem) for p in folder.iterdir()) == list(range(11, 20))


def test_the_cover_route(path, tmp_path):
    http = Http((200, JPEG), (404, b""))
    c = client(path, covers_dir=str(tmp_path / "covers"), art_http=http)
    r = c.get(f"/cover/t/{UUID}.jpg")
    assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    assert c.get(f"/cover/g/{UUID}.jpg").status_code == 404
    assert c.get(f"/cover/x/{UUID}.jpg").status_code == 404 and len(http.urls) == 2
