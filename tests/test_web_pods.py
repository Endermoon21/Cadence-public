"""The Podcasts page: what it draws (web/pods.py), its pictures, and what it asks `cadence serve` to do. The files are real
small WAVs in a temporary podcasts folder, and the two servers really talk to each other."""
import os
import threading
import wave
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from cadence import podcast_art, podcasts  # noqa: E402
from cadence.card import picks  # noqa: E402
from cadence.inbox.server import Inbox, serve  # noqa: E402
from cadence.ledger import db  # noqa: E402
from cadence.web import artwork, pods  # noqa: E402
from cadence.web.app import create_app  # noqa: E402
from cadence.web.serve_link import ServeError, ServeLink  # noqa: E402

KEY = "k" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"p" * 200


def wav(path, seconds=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"\0\0" * 8000 * seconds)
    return path


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "podcasts"
    wav(r / "Moss" / "Season 1" / "S01E10 Ten.wav"), wav(r / "Moss" / "Season 1" / "S01E02 Two.wav")
    wav(r / "Tides" / "one.wav", 5)
    (r / "Empty").mkdir()
    monkeypatch.setenv("CADENCE_PODCASTS", str(r))
    return r


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "cadence.db")
    c = db.connect(p)
    db.migrate(c)
    c.close()
    return p


@pytest.fixture
def conn(path):
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def web(path, root, tmp_path):
    srv = serve(Inbox(lambda: db.connect(path), KEY, run_fetch=lambda *a, **k: None, quality="HI_RES_LOSSLESS", log=lambda m: None), "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    link = ServeLink(f"http://127.0.0.1:{srv.server_address[1]}", KEY)
    with TestClient(create_app(path, covers_dir=tmp_path / "covers", serve_link=link)) as c:
        c.serve = link
        yield c
    srv.shutdown()
    srv.server_close()


def show(c, name, eps=()):
    i = c.execute("INSERT INTO podcast_show(name, folder) VALUES (?, ?)", (name, name)).lastrowid
    for e in eps:
        c.execute("INSERT INTO podcast_episode(show_id, path, title, season, number, published, duration_s, size) VALUES (?,?,?,?,?,?,?,?)",
                  (i, f"{name}/{e[0]}", *e))
    c.commit()
    return i


def upload(web, data, name="new.wav", to="Moss", **headers):
    return web.post("/podcasts/upload", content=data, headers={"X-Cadence-Upload": "1", "X-Filename": name, "X-Show": to, **headers})


# ---- what it draws ----

def test_episodes_come_in_listening_order(conn):
    show(conn, "b", [("e10", None, None, None, 60, 1), ("e2", None, None, "2024-05-01T10:00", None, 1), ("extra", 2, None, None, 60, 1),
                     ("s2", 2, 1, "12 May", 60, 1), ("s1b", 1, 2, "2023", 60, 1), ("s1a", 1, 1, "2024-13-01", 60, 1), ("e9", None, None, None, 60, 1)])
    show(conn, "A", [])
    d = pods.feed(conn)
    assert [s["name"] for s in d["shows"]] == ["A", "b"]
    eps = d["shows"][1]["eps"]
    assert [e[0] for e in eps] == ["s1a", "s1b", "s2", "extra", "e2", "e9", "e10"]
    assert [e[3] for e in eps] == ["", "2023", "", "", "2024-05-01", "", ""]      # only what is really a date
    assert eps[4][4] == 0 and d["shows"][1]["bytes"] == 7 and d["shows"][0]["eps"] == []


def test_where_a_show_stands_on_the_card(conn, monkeypatch):
    for n in ("off", "todo", "on", "leaving", "own"):
        show(conn, n, [("e", None, 1, None, 60, 10)])
    show(conn, "huge", [("e", None, 1, None, 60, 10 ** 15)])
    show(conn, "wont", [("e", None, 1, None, 60, 10 ** 15)])
    for n in ("todo", "on", "wont"):
        picks.pick_podcast(conn, None, n, True)
    monkeypatch.setattr("cadence.web.isles._on_card", lambda c: (True, {"Podcasts/on": True, "Podcasts/leaving": True, "Podcasts/own": False}))
    d = pods.feed(conn)
    got = {s["name"]: s["card"] for s in d["shows"]}
    assert got == {"off": "off", "todo": "todo", "on": "on", "leaving": "leaving", "own": "off", "huge": "full", "wont": "wont"}
    assert d["device"]


def test_without_a_ledger_or_its_tables(tmp_path):
    assert pods.feed(None) == {"ledger": False, "device": "", "shows": []}
    assert pods.feed(db.connect(str(tmp_path / "bare.db")))["shows"] == []
    with TestClient(create_app(tmp_path / "none.db")) as c:
        assert c.get("/podcasts").status_code == 200 and c.get("/podcasts?view=list").status_code == 200
        assert c.get("/api/podcasts").json()["ledger"] is False


def test_pages(web, conn):
    show(conn, "<b>Moss</b>", [("<i>One", 1, 1, "2024-01-02", 90, 3_000_000)])
    page = web.get("/podcasts").text
    assert "wave.js" in page and 'href="/podcasts" aria-current="page"' in page
    plain = web.get("/podcasts?view=list").text
    assert "&lt;b&gt;Moss" in plain and "&lt;i&gt;One" in plain and "<b>Moss" not in plain and "3 MB" in plain
    r = web.get("/api/podcasts")
    assert r.json()["shows"][0]["eps"] == [["<i>One", 1, 1, "2024-01-02", 90, 3_000_000]]
    assert web.get("/api/podcasts", headers={"If-None-Match": r.headers["etag"]}).status_code == 304


def test_wide_picture(web, conn, path):
    sid = show(conn, "Moss", [("One", 1, 1, "2024-01-02", 90, 3_000_000)])
    assert web.get("/api/podcasts").json()["shows"][0]["wide"] == 0
    assert web.get(f"/cover/podcast/{sid}/wave.png").status_code == 404
    art = Path(podcast_art.default_art_root(str(path))) / "Moss"
    art.mkdir(parents=True)
    (art / "wave.png").write_bytes(b"not a picture")
    assert web.get(f"/cover/podcast/{sid}/wave.png").status_code == 404
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    (art / "wave.png").write_bytes(png)
    assert web.get("/api/podcasts").json()["shows"][0]["wide"] > 0
    r = web.get(f"/cover/podcast/{sid}/wave.png")
    assert r.content == png and r.headers["content-type"] == "image/png"
    assert web.get(f"/cover/podcast/{sid + 1}/wave.png").status_code == 404


# ---- adding ----

def test_add_a_folder_and_look_for_new_episodes(web, root, conn):
    left = web.get("/api/podcasts/folders").json()
    assert left["enabled"] and {d["name"]: d["files"] for d in left["unregistered"]} == {"Moss": 2, "Tides": 1, "Empty": 0}
    assert web.get("/api/podcasts").json()["shows"] == []                     # looking adds nothing
    assert web.post("/podcasts/add", json={"folder": "Moss"}).status_code == 200
    s, = web.get("/api/podcasts").json()["shows"]
    assert [(e[1], e[2], e[4]) for e in s["eps"]] == [(1, 2, 2), (1, 10, 2)] and s["card"] == "off"
    wav(root / "Moss" / "Season 1" / "S01E03 Three.wav")
    assert web.post("/podcasts/scan", json={}).status_code == 200
    assert len(web.get("/api/podcasts").json()["shows"][0]["eps"]) == 3
    assert web.post("/podcasts/add", json={"folder": "../"}).status_code >= 400
    assert web.post("/podcasts/add", json={}).status_code >= 400


def test_writes_only_from_this_site(web, conn):
    assert web.post("/podcasts/add", content="folder=Moss").status_code == 415
    assert web.post("/podcasts/add", json={"folder": "Moss"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert web.post("/podcasts/burn", json={}).status_code == 404
    assert upload(web, b"x", **{"X-Cadence-Upload": "0"}).status_code == 403
    assert upload(web, b"x", Origin="http://evil.example").status_code == 403
    assert conn.execute("SELECT COUNT(*) FROM podcast_show").fetchone()[0] == 0


def test_send_one_file(web, root, tmp_path):
    data = wav(tmp_path / "x.wav", 3).read_bytes()
    r = upload(web, data, name="Caf%C3%A9.wav", to="New%20Show")
    assert r.status_code == 200, r.text
    assert (root / "New Show" / "Café.wav").read_bytes() == data
    s, = web.get("/api/podcasts").json()["shows"]
    assert s["name"] == "New Show" and s["eps"][0][4] == 3
    again = upload(web, data, name="Caf%C3%A9.wav", to="New%20Show")
    assert again.status_code == 409 and "exists" in again.json()["error"]
    assert upload(web, b"not sound" * 50).status_code >= 400 and not (root / "Moss" / "new.wav").exists()
    left = {p.name for p in root.rglob("*") if p.is_file()}
    assert left == {"S01E10 Ten.wav", "S01E02 Two.wav", "one.wav", "Café.wav"}     # no half files stay behind


def test_a_file_that_is_too_big_is_refused_before_it_is_sent(web, monkeypatch):
    monkeypatch.setattr(podcasts, "UPLOAD_MAX", 1000)
    r = upload(web, b"a" * 3_000_000)
    assert r.status_code in (413, 502) and r.json()["error"]


def test_a_body_that_ends_early_is_an_error_and_leaves_nothing(web, root, monkeypatch):
    real, ended = podcasts.receive_upload, threading.Event()

    def receive(*args, **kw):
        try:
            return real(*args, **kw)
        finally:
            ended.set()
    monkeypatch.setattr(podcasts, "receive_upload", receive)

    def gone():
        yield b"a" * 100
        raise ConnectionAbortedError
    with pytest.raises(ConnectionAbortedError):
        web.serve.send("/podcasts/upload", {"X-Cadence-Upload": "1", "X-Filename": "a.wav", "X-Show": "Moss"}, 5000, gone())
    assert ended.wait(10)                                            # serve notices on its own thread, a moment after the sender is gone
    assert not [p for p in root.rglob("*") if p.is_file() and p.suffix != ".wav"]


def test_serve_is_away_or_not_set_up(path):
    with TestClient(create_app(path, serve_link=ServeLink("http://127.0.0.1:9", KEY))) as c:
        for r in (upload(c, b"x"), c.post("/podcasts/scan", json={}), c.get("/api/podcasts/folders")):
            assert r.status_code == 502 and "Could not reach" in r.json()["error"]
    with TestClient(create_app(path, serve_link=None)) as c:
        assert upload(c, b"x").status_code == 503 and c.get("/podcasts").status_code == 200


def test_no_podcasts_folder(path, web, monkeypatch):
    monkeypatch.delenv("CADENCE_PODCASTS")
    d = web.get("/api/podcasts/folders").json()
    assert not d["enabled"] and "CADENCE_PODCASTS" in d["message"]
    assert upload(web, b"x" * 10).status_code == 503


# ---- the pictures ----

@pytest.fixture
def drawn(monkeypatch):
    """card_cover without ffmpeg: it "shrinks" by adding a mark, and cannot read what says bad."""
    def cover(data, px, ffmpeg, run):
        if b"bad" in data:
            raise OSError("no picture")
        return b"\xff\xd8" + data
    monkeypatch.setattr("cadence.card.fiio.card_cover", cover)


def picture(conn, root, art, folder="Moss"):
    return podcast_art.show_picture(conn, str(art), str(root), folder, ffmpeg="ffmpeg")


def test_where_a_picture_comes_from(conn, root, tmp_path, drawn, monkeypatch):
    art = tmp_path / "art"
    assert picture(conn, root, art) is None                                   # not a show
    podcasts.add_show(conn, str(root), "Moss")
    assert picture(conn, root, art) is None                                   # nothing anywhere
    monkeypatch.setattr("cadence.card.fiio._embedded_art", lambda f: b"inside")
    assert picture(conn, root, art) == b"\xff\xd8inside"
    (root / "Moss" / "Folder.JPG").write_bytes(b"folder")
    assert picture(conn, root, art) == b"\xff\xd8folder"
    (root / "Moss" / "cover.png").write_bytes(b"bad")
    assert picture(conn, root, art) == b"\xff\xd8folder"                      # one that cannot be read is passed over
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"poster")
    monkeypatch.setattr(podcast_art, "show_poster", lambda a, f: str(poster))
    assert picture(conn, root, art) == b"\xff\xd8poster"


def test_a_picture_is_never_read_through_a_link(conn, root, tmp_path, drawn):
    podcasts.add_show(conn, str(root), "Moss")
    (tmp_path / "secret.jpg").write_bytes(b"secret")
    os.symlink(tmp_path / "secret.jpg", root / "Moss" / "cover.jpg")
    assert picture(conn, root, tmp_path / "art") is None


def test_the_picture_goes_through_serve_and_is_kept(web, conn, monkeypatch, tmp_path):
    i, asked = show(conn, "Moss"), []
    monkeypatch.setattr(podcast_art, "show_picture", lambda c, art, root, folder: asked.append(folder) or JPEG)
    for _ in range(2):
        r = web.get(f"/cover/podcast/{i}.jpg")
        assert r.status_code == 200 and r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    assert asked == ["Moss"]
    assert web.get("/cover/podcast/99.jpg").status_code == 404


class Link:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    def raw(self, path, params, timeout):
        self.asked += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_no_picture_is_remembered(conn, path, tmp_path, monkeypatch):
    i, link, t = show(conn, "Moss"), Link((404, b""), (200, JPEG), ServeError("away", 502), (200, JPEG + b"2")), [Path(path).stat().st_mtime]

    def art():
        return pods.art(conn, i, db_path=path, covers_dir=tmp_path / "covers", link=link, now=lambda: t[0])
    assert art() is None and art() is None and link.asked == 1
    t[0] += artwork.MISS_DEFINITIVE_S + 60
    for f in (tmp_path / "covers" / "podcasts").iterdir():
        os.utime(f, (t[0] - artwork.MISS_DEFINITIVE_S - 60,) * 2)
    assert art() == JPEG and art() == JPEG and link.asked == 2
    t[0] += pods.ART_TTL_S + artwork.MISS_DEFINITIVE_S
    assert art() == JPEG and link.asked == 3                                  # serve is away: the old one stays
    assert pods.art(conn, i, db_path=path, covers_dir=tmp_path / "other", link=None) is None


def test_serves_picture_needs_the_key(web, conn):
    show(conn, "Moss")
    assert web.serve.raw("/podcasts/art", {"show": "Moss"}) == (404, b"")
    assert ServeLink(web.serve.url, "x" * 32).raw("/podcasts/art", {"show": "Moss"}) == (401, b"")
