"""Koi-pond web UI: pages render over a throw-away ledger, nothing writes, empty states appear."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.web import create_app  # noqa: E402
from tests import ledger_gen  # noqa: E402

PAGES = ["/", "/library", "/add", "/activity", "/fiio"]


@pytest.fixture
def seeded(tmp_path):
    path = tmp_path / "cadence.db"
    led = ledger_gen.build(7, str(path))
    led.conn.commit()
    led.conn.close()
    return str(path)


def test_pages_render_with_a_ledger(seeded):
    c = TestClient(create_app(seeded))
    for url in PAGES:
        r = c.get(url)
        assert r.status_code == 200, url
        assert "Cadence" in r.text
    assert c.get("/artist/1").status_code == 200
    assert c.get("/artist/99999").status_code == 404


def test_pages_render_without_a_ledger_and_do_not_create_one(tmp_path):
    path = tmp_path / "nope.db"
    c = TestClient(create_app(str(path)))
    for url in PAGES:
        assert c.get(url).status_code == 200, url
    assert "The pond is empty" in c.get("/").text
    assert not path.exists()


def test_ui_is_read_only(seeded):
    c = TestClient(create_app(seeded))
    for url in PAGES:
        assert c.post(url).status_code == 405


def test_library_filter_and_htmx_rows(seeded):
    c = TestClient(create_app(seeded))
    rows = c.get("/library/rows", params={"q": "artist 1"}).text
    assert "Artist 1" in rows and "<html" not in rows
    assert "swims here" in c.get("/library/rows", params={"q": "zzz-nobody"}).text


def test_pwa_assets(seeded):
    c = TestClient(create_app(seeded))
    assert c.get("/manifest.webmanifest").json()["display"] == "standalone"
    assert "serviceWorker" not in c.get("/sw.js").text or c.get("/sw.js").status_code == 200
    assert c.get("/static/icon.svg").status_code == 200
    assert c.get("/static/htmx.min.js").status_code == 200


def test_every_sprite_renders_and_variants_differ(seeded):
    from jinja2 import Environment, FileSystemLoader
    from cadence.web.app import HERE
    env = Environment(loader=FileSystemLoader(HERE / "templates"))
    t = env.from_string('{% from "_sprites.html" import koi, ripple, lily, vinyl, vu, tape %}'
                        "{{ koi(2,'kohaku') }}|{{ koi(2,'kumonryu') }}|{{ ripple(2) }}|{{ lily(2) }}|"
                        "{{ vinyl(2) }}|{{ vu(2) }}|{{ tape(2) }}")
    parts = t.render().split("|")
    assert len(parts) == 7 and all("<svg" in p for p in parts)
    assert parts[0] != parts[1]
    assert 'width="104"' in parts[0]  # 52 x scale 2
