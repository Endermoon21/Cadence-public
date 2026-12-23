"""Deleted music in the web UI: the Trash page's data (web/trashed.py), what the app forwards to serve, and choosing lossy songs."""
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.ledger import db, trash  # noqa: E402
from cadence.web import data, lossy, trashed  # noqa: E402
from cadence.web.app import at_home, create_app  # noqa: E402

WEB = Path(trashed.__file__).parent


class Link:
    """serve, as far as files go: the real Trash on a folder in tmp_path."""

    def __init__(self, box):
        self.box, self.calls, self.answer = box, [], None

    def get(self, path, params=None, timeout=0):
        self.calls.append((path, params))
        return self.answer or (200, {"rows": [{"id": 1, "path": "Bell/Slow Coast/1.mp3", "title": "Song 1", "size": 5, "twin": True},
                                              {"id": 9, "path": "stray.mp3", "title": "stray", "size": 6, "twin": False}], "truncated": False})

    def post(self, path, body, timeout=0):
        self.calls.append((path, body))
        if self.answer:
            return self.answer
        c, lib, bin_ = db.connect(self.box / "l.db"), str(self.box / "lib"), str(self.box / "bin")
        try:
            if path == "/trash/delete":
                r = trash.move(c, lib, bin_, body["ids"], dry_run=False, lossy_only=False)
                return 200, {"batch": r["batch"], "moved": r["moved"], "bytes": r["bytes"], "failed": r["failed"], "skipped": r["skipped"]}
            if path == "/trash/restore":
                return 200, trash.restore(c, lib, bin_, batch_id=body.get("batch"), item_ids=body.get("items"), dry_run=False)
            if path == "/trash/empty":
                return 200, trash.empty(c, bin_, older_than_days=0, dry_run=False)
        finally:
            c.close()
        return 200, {}


@pytest.fixture
def box(tmp_path):
    (tmp_path / "bin").mkdir()
    c = db.connect(tmp_path / "l.db")
    db.migrate(c)
    c.execute("INSERT INTO artist(id, name, norm_name) VALUES (1, 'Bell <b>wether</b>', 'bell')")
    for rid, title in ((6, "Best of Bell"), (7, "Slow Coast")):
        c.execute("INSERT INTO release(id, artist_id, title, norm_title, type) VALUES (?, 1, ?, lower(?), 'album')", (rid, title, title))
    for i in range(1, 5):
        c.execute("INSERT INTO recording(id, artist_id, title, norm_title) VALUES (?, 1, ?, ?)", (i, f"Song {i}", f"song {i}"))
        for rid in (6, 7):
            c.execute("INSERT INTO track(release_id, recording_id, disc, number, title) VALUES (?, ?, 1, ?, ?)", (rid, i, i, f"Song {i}"))
    for i, (path, rec, title) in enumerate([("Bell/Slow Coast/1.mp3", 1, "Song 1"), ("Bell/Slow Coast/2.mp3", 2, "Song 2"), ("Bell/Slow Coast/3.mp3", 3, "Song 3"),
                                            ("Bell/Demos/1-04 - A demo.m4a", None, None), ("stray.mp3", None, None)], 1):
        c.execute("INSERT INTO file(id, path, lossy, codec, artist_id, recording_id, size, tag_title, seen_at) VALUES (?, ?, 1, 'mp3', 1, ?, ?, ?, datetime('now'))",
                  (i, path, rec, 10 * i, title))
        f = tmp_path / "lib" / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10 * i)
    c.commit(), c.close()
    return tmp_path


@pytest.fixture
def link(box):
    return Link(box)


@pytest.fixture
def web(box, link):
    return TestClient(create_app(box / "l.db", serve_link=link))


def _bin(web):
    return web.get("/api/trash").json()


def test_a_deleted_album_is_named_and_says_what_is_left_of_it(web):
    assert _bin(web) == {"ledger": True, "files": 0, "bytes": 0, "more": 0, "albums": []}
    assert web.post("/trash/delete", json={"ids": [1, 2]}).json()["moved"] == 2
    assert web.post("/trash/delete", json={"ids": [4, 5]}).json()["moved"] == 2
    out = _bin(web)
    assert (out["files"], out["bytes"]) == (4, 10 + 20 + 40 + 50)
    demo, stray, coast = out["albums"]                                          # the last deleted first
    assert (coast["id"], coast["title"], coast["left"]) == (7, "Slow Coast", 1)       # not the best-of that has the same songs
    assert [s[1:] for s in coast["songs"]] == [["Song 1", 10], ["Song 2", 20]]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", coast["at"])
    assert (demo["id"], demo["title"], demo["artist"], demo["songs"][0][1]) == (0, "Demos", "Bell", "A demo")
    assert (stray["title"], stray["artist"]) == ("Loose files", "")


def test_put_back_one_song_then_the_rest(web, box):
    batch = web.post("/trash/delete", json={"ids": [1, 2, 3]}).json()["batch"]
    one = _bin(web)["albums"][0]["songs"][1][0]
    assert web.post("/trash/restore", json={"items": [one], "confirm": True}).json()["restored"] == 1
    assert (box / "lib/Bell/Slow Coast/2.mp3").exists() and not (box / "lib/Bell/Slow Coast/1.mp3").exists()
    assert (_bin(web)["files"], _bin(web)["albums"][0]["left"]) == (2, 1)
    assert web.post("/trash/restore", json={"batch": batch, "confirm": True}).json()["restored"] == 2
    assert _bin(web)["albums"] == []


def test_emptying_needs_the_number_that_was_on_the_page(web, box, link):
    web.post("/trash/delete", json={"ids": [1, 2]})
    for body in ({"confirm": True}, {"confirm": True, "files": 1}, {"confirm": True, "files": "2"}, {"confirm": True, "files": True}):
        assert web.post("/trash/empty", json=body).status_code == 409
    assert _bin(web)["files"] == 2 and all(p != "/trash/empty" for p, _ in link.calls)
    assert web.post("/trash/empty", json={"confirm": True, "files": 2}).json()["files"] == 2
    assert link.calls[-1] == ("/trash/empty", {"confirm": True})                        # serve gets only what it knows
    assert _bin(web)["files"] == 0 and not [p for p in (box / "bin").rglob("*") if p.is_file()]


def test_an_unfinished_batch_is_not_on_the_page(web, box):
    web.post("/trash/delete", json={"ids": [1]})
    c = db.connect(box / "l.db")
    c.execute("UPDATE trash_batch SET n_files = 0"), c.commit(), c.close()
    assert _bin(web)["files"] == 0 and _bin(web)["albums"] == []


def test_more_than_the_page_lists_is_counted(web, monkeypatch):
    monkeypatch.setattr(trashed, "LIMIT", 2)
    web.post("/trash/delete", json={"ids": [1, 2, 3]})
    out = _bin(web)
    assert (out["files"], out["more"], sum(len(a["songs"]) for a in out["albums"])) == (3, 1, 2)


def test_only_a_page_of_this_site_at_a_home_address_may_touch_files(web, link):
    body = {"ids": [1]}
    assert web.post("/trash/delete", data="ids=1").status_code == 415
    assert web.post("/trash/delete", json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert web.post("/trash/delete", json=body, headers={"Host": "evil.example", "Origin": "http://evil.example"}).status_code == 403   # its own name, pointed here
    assert web.post("/trash/plan", json=body).status_code == 404
    assert link.calls == []


@pytest.mark.parametrize("host, ok", [("192.168.1.10:8484", True), ("100.64.0.10:8484", True), ("[fd00::1]:8484", True), ("localhost", True), ("tower:8484", True), ("Tower.local", True),
                                      ("nas.tail1234.ts.net", True), ("music.example.org", True), ("evil.example", False), ("notlocal", True), ("evil.notlocal", False), ("", False), (None, False), ("[bad", False)])
def test_which_addresses_are_home(host, ok):
    assert at_home(host, {"CADENCE_WEB_HOSTS": "other.example, music.example.org"}) is ok


def test_what_serve_says_reaches_the_page(web, link, box):
    link.answer = (409, {"error": "A download for Bell is running"})
    r = web.post("/trash/delete", json={"ids": [1]})
    assert (r.status_code, r.json()["error"]) == (409, "A download for Bell is running")
    link.answer = (503, {"error": "the trash is not set up on this server (CADENCE_TRASH)"})
    for r in (web.post("/trash/delete", json={"ids": [1]}), web.get("/lossy/songs")):
        assert r.status_code == 503 and "does not delete anything" in r.json()["error"]
    alone = TestClient(create_app(box / "l.db", serve_link=None))
    assert alone.post("/trash/delete", json={"ids": [1]}).status_code == 503
    assert "data-c-open" not in alone.get("/lossy").text and "data-t-empty" not in alone.get("/trash").text


def test_the_trash_page_carries_its_data_safely(web):
    web.post("/trash/delete", json={"ids": [1]})
    page = web.get("/trash").text
    raw = re.search(r'<script type="application/json" id="tr-data">(.*?)</script>', page, re.S)[1]
    assert "<b>" not in raw and json.loads(raw)["albums"][0]["artist"] == "Bell <b>wether</b>"
    assert 'href="/trash"' in web.get("/").text                                         # Settings leads to it


def test_the_songs_to_choose_from_match_the_albums_on_the_page(web, box):
    out = web.get("/lossy/songs").json()
    assert out == {"songs": [[1, "Bell/Slow Coast", "Song 1", 5, 1], [9, "stray.mp3", "stray", 6, 0]], "truncated": False}
    keys = {a["key"] for a in lossy.albums(data.open_ro(box / "l.db"))["albums"]}
    assert keys == {"Bell/Slow Coast", "Bell/Demos", "stray.mp3"}
    assert 'data-key="Bell/Slow Coast"' in web.get("/lossy").text and "data-c-open" in web.get("/lossy").text


def test_the_line_is_cleared_through_the_web_app(web, link):
    assert web.post("/add/jobs/clear-queue", json={}).status_code == 200
    assert link.calls == [("/jobs/clear-queue", {})]


def test_no_page_sends_you_to_serves_own_pages():
    for f in [*WEB.glob("templates/*.html"), *WEB.glob("static/*.js")]:
        assert ":8765" not in f.read_text(encoding="utf-8"), f.name


def test_without_a_ledger_the_trash_is_empty(tmp_path):
    page = TestClient(create_app(tmp_path / "none.db", serve_link=None))
    assert page.get("/api/trash").json()["ledger"] is False and page.get("/trash").status_code == 200
    assert trashed.deletions(None)["albums"] == []
