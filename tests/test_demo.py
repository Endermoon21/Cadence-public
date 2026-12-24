"""The public demo: every page renders, visitors can't touch each other, and nothing reaches the network."""
from __future__ import annotations

import socket

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
pytest.importorskip("PIL")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.web import diagnostics  # noqa: E402
from demo.app import ARRIVING, Demo  # noqa: E402

PAGES = ["/", "/library", "/add", "/activity", "/player", "/podcasts", "/new", "/lossy", "/trash", "/diagnostics",
         "/artist/1", "/album/1"]
HTML = {"accept": "text/html"}
ENV = ["CADENCE_API_KEY", "CADENCE_SERVE_URL", "CADENCE_PODCAST_ART", "CADENCE_WEB_HOSTS", "CADENCE_LIBRARY",
       "CADENCE_STAGING"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def demo(tmp_path, monkeypatch):
    # the demo changes the environment and what Diagnostics reads; put both back afterwards
    for key in ENV:
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    monkeypatch.setenv("CADENCE_WEB_HOSTS", "testserver")
    monkeypatch.setattr(diagnostics, "platform", diagnostics.platform)
    monkeypatch.setattr(diagnostics, "check_folder", diagnostics.check_folder)

    def refuse(*args, **kwargs):
        raise AssertionError("the demo tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    clock = Clock()
    app = Demo(tmp_path / "demo", now=clock)
    app.clock = clock
    return app


def visitor(app) -> TestClient:
    c = TestClient(app)
    assert c.get("/", headers=HTML).status_code == 200
    return c


def lossy_ids(c) -> list[int]:
    return [r["id"] for r in c.app.visitors[c.cookies["cadence_demo"]].serve.get("/lossy/data")[1]["rows"]]


def test_every_page_renders_with_the_tag(demo):
    c = visitor(demo)
    for url in PAGES:
        r = c.get(url, headers=HTML)
        assert r.status_code == 200, url
        assert "demo-chip" in r.text and "noindex" in r.text, url


def test_one_visitor_cannot_change_another(demo):
    a, b = visitor(demo), visitor(demo)
    before = len(lossy_ids(b))
    r = a.post("/trash/delete", json={"ids": lossy_ids(a)})
    assert r.status_code == 200
    assert lossy_ids(a) == []
    assert len(lossy_ids(b)) == before > 0
    a.get("/demo/reset", follow_redirects=False)
    assert len(lossy_ids(visitor(demo))) == before


def test_albums_arrive_over_time(demo):
    c = visitor(demo)
    serve = demo.visitors[c.cookies["cadence_demo"]].serve
    assert len(serve.line) == len(ARRIVING)
    demo.clock.t += 600
    for _ in ARRIVING:
        c.get("/activity", headers=HTML)
        demo.clock.t += 600
    c.get("/activity", headers=HTML)
    assert serve.line == []


@pytest.mark.parametrize("artist, album", [("Tadpole Senate", "Order in the Pond"), ("Iris Meridian", "Aperture")])
def test_search_and_get_an_album_the_library_does_not_have(demo, artist, album):
    c = visitor(demo)
    job = c.post("/add/find/search", json={"artist": artist, "album": album}).json()["job"]
    demo.clock.t += 5
    found = c.get(f"/add/find/job/{job}").json()["result"]
    assert found["catalog"]["candidates"][0]["tracks"]
    r = c.post("/add/find/tidal-get", json={"job": job, "candidate": 0, "confirm": True})
    assert r.status_code == 202, r.text
    for _ in range(6):
        demo.clock.t += 600
        c.get("/activity", headers=HTML)
    conn = demo.visitors[c.cookies["cadence_demo"]].serve.connect()
    try:
        have = conn.execute("SELECT COUNT(*) FROM file WHERE tag_artist = ? AND tag_album = ?", (artist, album)).fetchone()[0]
    finally:
        conn.close()
    assert have > 0


def test_uploads_and_big_bodies_are_refused(demo):
    c = visitor(demo)
    assert c.post("/podcasts/upload", content=b"x").status_code == 403
    assert c.post("/player/picks", content=b"x" * 70_000, headers={"content-type": "application/json"}).status_code == 413
    assert c.post("/player/sync", json={}, headers={"origin": "https://elsewhere.example"}).status_code == 403


def test_a_flood_of_newcomers_gets_no_more_copies(demo):
    for _ in range(70):
        TestClient(demo).get("/", headers=HTML)
    assert len(demo.visitors) == 60
    assert TestClient(demo).post("/trash/empty", json={}).status_code == 429
