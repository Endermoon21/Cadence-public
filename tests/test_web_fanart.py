"""Artist photos from fanart.tv: when fanart.tv is asked, what's kept, and what the pages show without it. A fake http; no
network."""
import json
import logging

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.ledger import db  # noqa: E402
from cadence.web import artwork, create_app, data, fanart, wall  # noqa: E402
from tests.fetch_fakes import add_artist, add_release  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
MBID = "a74b1b7f-71a5-4011-9441-d0b5e4122711"
PHOTO = b"\xff\xd8\xff" + b"photo" * 20
COVER = b"\xff\xd8\xff" + b"cover" * 20
BIG = "https://assets.fanart.tv/fanart/two.jpg"
ANSWER = {"name": "Bo", "mbid_id": MBID, "artistthumb": [
    {"url": "https://assets.fanart.tv/fanart/one.jpg", "likes": "1"}, {"url": BIG, "likes": "7"},
    {"url": "https://elsewhere.example/fanart/three.jpg", "likes": "99"}]}


class Resp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def iter_content(self, n):
        yield self.body

    def close(self):
        pass


class Http:
    def __init__(self, api=None, picture=None):
        self.api = api if api is not None else Resp(200, json.dumps(ANSWER).encode())
        self.picture, self.calls = picture or Resp(200, PHOTO), []

    def get(self, url, **kw):
        self.calls.append((url, kw.get("params")))
        answer = self.api if url.startswith("https://webservice.fanart.tv/") else self.picture
        if isinstance(answer, Exception):
            raise answer
        return answer


def ask(tmp_path, http, state=None, **kw):
    return fanart.photo(MBID, covers_dir=tmp_path, api_key=KEY, http=http, state=state or fanart.State(), sleep=lambda s: None, **kw)


def test_the_most_liked_photo_in_its_400px_size_and_only_from_fanart(tmp_path):
    http = Http()
    assert ask(tmp_path, http) == PHOTO
    assert http.calls == [(f"https://webservice.fanart.tv/v3.2/music/{MBID}", {"api_key": KEY}),
                          ("https://assets.fanart.tv/bigpreview/two.jpg", None)]
    assert ask(tmp_path, http) == PHOTO and len(http.calls) == 2                      # saved: not asked again


@pytest.mark.parametrize("api", [Resp(404), Resp(200, b'{"name": "Bo"}')])
def test_no_photo_is_remembered_for_a_week(tmp_path, api):
    http = Http(api)
    assert ask(tmp_path, http) is None and ask(tmp_path, http) is None and len(http.calls) == 1
    later = (tmp_path / "artist" / f"{MBID}.miss").stat().st_mtime + fanart.NONE_S + 1
    assert ask(tmp_path, http, now=lambda: later) is None and len(http.calls) == 2


@pytest.mark.parametrize("api, seconds", [(Resp(500), fanart.PAUSE_S), (Resp(401), fanart.KEY_PAUSE_S),
                                          (Resp(429, headers={"Retry-After": "120"}), 120), (Resp(200, b"not json"), fanart.PAUSE_S),
                                          (OSError(f"https://webservice.fanart.tv/?api_key={KEY}"), fanart.PAUSE_S)])
def test_a_bad_answer_pauses_everything_and_never_logs_the_key(tmp_path, caplog, api, seconds):
    clock = [1000.0]
    state, http = fanart.State(mono=lambda: clock[0]), Http(api)
    with caplog.at_level(logging.WARNING):
        assert ask(tmp_path, http, state) is None
    assert KEY not in caplog.text and not (tmp_path / "artist").exists()              # nothing is remembered as "no photo"
    clock[0] += seconds - 1
    assert ask(tmp_path, http, state) is None and len(http.calls) == 1
    clock[0] += 2
    http.api = Resp(200, json.dumps(ANSWER).encode())
    assert ask(tmp_path, http, state) == PHOTO


def test_the_key_comes_from_the_environment_or_the_secrets_folder(tmp_path):
    ledger = tmp_path / "data" / "cadence.db"
    assert fanart.key(ledger, {}) is None
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "fanart.key").write_text(KEY + "\n")
    assert fanart.key(ledger, {}) == KEY
    assert fanart.key(ledger, {"CADENCE_FANART_KEY": "f" * 32}) == "f" * 32
    assert fanart.key(ledger, {"CADENCE_FANART_KEY": "no spaces allowed"}) is None


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    """Bo has a MusicBrainz id, Cy doesn't. Each has one album with a cover, already in the covers cache."""
    monkeypatch.delenv("CADENCE_FANART_KEY", raising=False)
    monkeypatch.setattr(fanart, "STATE", fanart.State())
    path = tmp_path / "data" / "cadence.db"
    path.parent.mkdir()
    c = db.connect(str(path))
    db.migrate(c)
    bo, cy = add_artist(c, "Bo", 11), add_artist(c, "Cy", 12)
    c.execute("UPDATE artist SET mbid = ? WHERE id = ?", (MBID, bo))
    covers = tmp_path / "covers"
    covers.mkdir()
    ids = {"Bo": bo, "Cy": cy}
    for who, artist in ids.items():
        release = add_release(c, artist, f"{who} First", 100 + artist, "album", "2001-01-01")
        (covers / f"{release}.jpg").write_bytes(COVER)
    c.commit()
    yield str(path), covers, ids, c
    c.close()


def client(ledger, http):
    path, covers, _, _ = ledger
    return TestClient(create_app(path, covers_dir=covers, art_http=http, serve_link=None))


def test_without_a_key_the_pages_are_as_before(ledger):
    _, _, ids, conn = ledger
    http = Http()
    web = client(ledger, http)
    assert all(isinstance(row[8], int) for row in web.get("/api/wall").json())
    assert web.get(f"/cover/artist/{ids['Bo']}.jpg").content == COVER and http.calls == []
    assert all(isinstance(r["art_id"], int) for r in data.add_suggest_library(conn, "bo") if r["kind"] == "artist")
    assert all(isinstance(r[8], int) for r in wall.artists(conn))


def test_with_a_key_an_artist_with_an_mbid_gets_their_photo(ledger, monkeypatch):
    _, _, ids, _ = ledger
    http = Http()
    web = client(ledger, http)
    web.get("/api/wall")
    monkeypatch.setenv("CADENCE_FANART_KEY", KEY)                                    # no restart, and the kept wall is redrawn
    wall_art = {row[1]: row[8] for row in web.get("/api/wall").json()}
    assert wall_art["Bo"] == f"artist/{ids['Bo']}" and isinstance(wall_art["Cy"], int)
    found = [r for r in web.get("/api/suggest/library?q=bo").json()["results"] if r["kind"] == "artist"]
    assert found[0]["art_id"] == f"artist/{ids['Bo']}"
    assert f"/cover/artist/{ids['Bo']}.jpg" in web.get(f"/artist/{ids['Bo']}?view=list").text
    shot = web.get(f"/cover/artist/{ids['Bo']}.jpg")
    assert shot.content == PHOTO and shot.headers["cache-control"] == "public, max-age=86400"
    stand_in = web.get(f"/cover/artist/{ids['Cy']}.jpg")
    assert stand_in.content == COVER and stand_in.headers["cache-control"] == "public, max-age=300"
    assert web.get("/cover/artist/999.jpg").status_code == 404


def test_no_photo_shows_the_album_cover(ledger, monkeypatch):
    _, _, ids, _ = ledger
    monkeypatch.setenv("CADENCE_FANART_KEY", KEY)
    got = client(ledger, Http(Resp(404))).get(f"/cover/artist/{ids['Bo']}.jpg")
    assert got.content == COVER and got.headers["cache-control"] == "public, max-age=300"
