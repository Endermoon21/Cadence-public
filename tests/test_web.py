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


def test_api_artists_and_surprise(seeded):
    c = TestClient(create_app(seeded))
    rows = c.get("/api/artists").json()
    assert rows and {"id", "name", "owned", "total", "missing"} <= set(rows[0])
    r = c.get("/surprise", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/artist/")
    empty = TestClient(create_app(seeded + ".none"))
    assert empty.get("/api/artists").json() == []
    assert empty.get("/surprise", follow_redirects=False).headers["location"] == "/library"


def test_activity_live_fragment_polls_only_while_busy(tmp_path):
    from cadence.ledger import db
    path = tmp_path / "c.db"
    conn = db.connect(path); db.migrate(conn)
    c = TestClient(create_app(str(path)))
    assert "hx-trigger" not in c.get("/activity/live").text          # idle: no polling, parked record
    conn.execute("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', 'x', 'verify', 'running')")
    conn.commit(); conn.close()
    frag = c.get("/activity/live").text
    assert "hx-trigger" in frag and "<html" not in frag


def test_pixel_cover_is_deterministic_and_fills_from_the_bottom():
    from cadence.web.covers import cover
    assert cover("Alpha", 1, 2) == cover("alpha", 1, 2)            # same title (case-insensitive), same sprite
    assert cover("Alpha", 0, 4) != cover("Beta", 0, 4)
    lit = lambda svg: svg.count("#1F5560")
    assert lit(cover("Alpha", 4, 4)) == 0 and lit(cover("Alpha", 0, 4)) == str(cover("Alpha", 0, 4)).count("<rect")
    assert 0 < lit(cover("Alpha", 1, 2)) < lit(cover("Alpha", 0, 2))


def test_artist_page_has_filters_why_and_copy_actions(seeded):
    html = TestClient(create_app(seeded)).get("/artist/1").text
    assert 'data-filter="all"' in html and "Why?" in html and "cadence fetch --artist" in html
    assert "--execute" not in html                                     # the UI only ever offers the dry run
    assert "/static/ux.js" in html and 'id="palette"' in html


def test_pond_markup_and_engine_assets(seeded):
    c = TestClient(create_app(seeded))
    html = c.get("/").text
    assert "<canvas" in html and 'data-pond' in html and 'data-koi="kohaku:3:0.1:' in html
    assert 'id="sprite-defs"' in html and 'id="koir-kohaku"' in html and 'id="koift-showa"' in html and 'id="koifb-kumonryu"' in html
    assert 'id="lily-tpl"' in html and "pond-engine.js" in html
    eng = c.get("/static/pond-engine.js")
    assert eng.status_code == 200 and "CadencePond" in eng.text
    assert "Light:" in html                                           # the pond-light chip is in the footer


def _pond_ledger(path, rows):
    import sqlite3
    led = ledger_gen.build(7, str(path))
    c = led.conn
    for src, lossy, age in rows:
        c.execute("INSERT INTO file(path, source, lossy, seen_at) VALUES (?, ?, ?, datetime('now', ?))",
                  (f"pond/{src}{age}{lossy}.flac", src, lossy, age))
    c.commit()
    c.close()
    return str(path)


def test_pond_follows_the_ledger(tmp_path):
    from cadence.web import data
    # no ledger: a lone kohaku and no fry
    st = data.pond_state(None)
    assert [k["v"] for k in st["koi"]] == ["kohaku"] and st["fry"] == []
    path = _pond_ledger(tmp_path / "p.db", [("orpheus", 0, "-1 hours"), ("soulseek", 0, "-3 days"), ("soulseek", 1, "-20 days")])
    conn = data.open_ro(path)
    try:
        st = data.pond_state(conn)
    finally:
        conn.close()
    names = [k["v"] for k in st["koi"]]
    assert names[0] == "kohaku" and {"yamabuki", "kumonryu", "showa"} <= set(names)     # a source koi each, gold showa for lossy
    assert [k for k in st["koi"] if k["v"] == "showa"][0]["alert"] == 1
    assert len(st["fry"]) == 2 and all(0 <= a <= 1 for a in st["fry"])                     # only this week's non-legacy files
    html = TestClient(create_app(path)).get("/").text
    assert "showa:" in html and 'data-fry="' in html and "gold showa" in html


def test_pond_engine_has_the_fry_layer(seeded):
    js = TestClient(create_app(seeded)).get("/static/pond-engine.js").text
    assert "data-fry" in js and "drawFry" in js


def test_library_sorts_aligns_and_adds_chips(seeded):
    c = TestClient(create_app(seeded))
    html = c.get("/library?sort=lossy").text
    assert 'aria-sort="descending"' in html and 'class="pct"' in html and 'data-label="Lossy"' in html
    assert c.get("/library/rows?sort=unmatched").status_code == 200
    assert 'href="/library?filter=lossy"' in c.get("/").text and 'class="tile' in c.get("/").text    # inbox tiles are links
    assert "Already swimming here" in c.get("/add").text and "Already swimming here" not in c.get("/add?q=a").text


def test_activity_stages_held_page_and_helpers(tmp_path):
    from cadence.web import data
    path = _pond_ledger(tmp_path / "q.db", [("tidal", 1, "-2 days")])
    import sqlite3
    c = sqlite3.connect(path)
    c.execute("INSERT INTO job(kind,target,stage,state) VALUES ('fetch','Ann - Song','verify','running')")
    c.execute("INSERT INTO job(kind,target,stage,state,attempts,error) VALUES ('fetch','Bo - Tune','download','failed',2,'timeout')")
    c.execute("INSERT INTO job(kind,target,stage,state) VALUES ('fallback','Ann - Song','search','done')")
    c.commit()
    c.close()
    cl = TestClient(create_app(path))
    act = cl.get("/activity").text
    assert 'class="steps"' in act and "Copy retry" in act and 'data-copy="cadence fetch --artist &#39;Bo&#39;"' in act
    assert "--execute" not in act
    held = cl.get("/lossy")
    assert held.status_code == 200 and "Held as lossy" in held.text and "--fallback orpheus" in held.text and "--execute" not in held.text
    st = cl.get("/api/status").json()
    assert st["running"] == 1 and "attention" in st
    assert cl.get("/library.csv").headers["content-type"].startswith("text/csv")
    assert "artist,owned,total" in cl.get("/library.csv").text
    assert "text" in cl.get("/api/missing?ids=1,2").json()
    assert "out of reach" in cl.get("/offline").text.lower()
    assert data.held(None)["artists"] == [] and data.live_status(None)["attention"] == 0
    sw = cl.get("/sw.js").text
    assert "/offline" in sw and "qol.js" in sw
    assert "/static/qol.js" in cl.get("/").text and "Command shelf" in cl.get("/").text
    # read-only: nothing here accepts writes
    for url in ("/lossy", "/api/status", "/library.csv", "/api/missing", "/offline"):
        assert cl.post(url).status_code == 405, url


def test_new_feed_dots_and_missing_reports(tmp_path):
    import sqlite3
    path = _pond_ledger(tmp_path / "n.db", [("tidal", 1, "-2 days")])
    c = sqlite3.connect(path)
    c.execute("UPDATE artist SET followed = 1")
    c.execute("UPDATE release SET release_date = date('now', '-3 days')")
    c.execute("INSERT INTO job(kind,target,stage,state,attempts,error) VALUES ('fetch','Bo - Tune','download','failed',2,'timeout')")
    c.commit()
    c.close()
    cl = TestClient(create_app(path))
    new = cl.get("/new")
    assert new.status_code == 200 and "NEW" in new.text and "--execute" not in new.text
    assert cl.get("/new?scope=all&show=missing").status_code == 200
    assert cl.get("/artist/1").status_code == 200 and "dots" in cl.get("/artist/1").text
    m = cl.get("/missing.csv")
    assert m.headers["content-type"].startswith("text/csv") and m.text.splitlines()[0].startswith("artist")
    assert cl.get("/activity.csv").text.splitlines()[0]
    act = cl.get("/activity").text
    assert "Copy retry for all failed" in act and "meter" in act and "--execute" not in act
    for url in ("/new", "/missing.csv", "/activity.csv", "/diagnostics", "/diagnostics.txt"):
        assert cl.post(url).status_code == 405, url


def test_diagnostics_scrubs_and_flags_an_unreachable_folder(tmp_path, monkeypatch):
    from cadence.web import diagnostics
    path = _pond_ledger(tmp_path / "d.db", [("tidal", 1, "-2 days")])
    secret = "Bearer abcdefghijklmnopqrstuvwxyz0123456789ABCD"
    out = diagnostics.scrub(f"{tmp_path}/d.db failed for me@example.com {secret} https://x.test/a?token=zzz", path)
    assert str(tmp_path) not in out and "me@example.com" not in out and "abcdefghij" not in out
    assert "token=zzz" not in out and "<ledger" in out
    gone = tmp_path / "gone"
    monkeypatch.setenv("CADENCE_LIBRARY", str(gone))
    diagnostics._CACHE.clear()
    assert diagnostics.check_folder(str(gone), ttl=0)["state"] == "unreachable"
    cl = TestClient(create_app(path))
    home = cl.get("/")
    assert 'role="alert"' in home.text and "library folder" in home.text
    txt = cl.get("/diagnostics.txt")
    assert txt.status_code == 200 and str(tmp_path) not in txt.text
    assert cl.get("/diagnostics").status_code == 200
    monkeypatch.delenv("CADENCE_LIBRARY")
    diagnostics._CACHE.clear()
    assert diagnostics.check_folder(None)["state"] == "unset"


def test_server_errors_show_a_friendly_page_without_details(seeded, monkeypatch):
    from cadence.web import data
    def boom(*a, **k):
        raise RuntimeError("secret detail /home/me/token")
    monkeypatch.setattr(data, "library", boom)
    r = TestClient(create_app(seeded), raise_server_exceptions=False).get("/library")
    assert r.status_code == 500 and "secret detail" not in r.text and "/home/me" not in r.text
    assert "RuntimeError" in r.text


def _seed_card(path, label="NO NAME"):
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES ('AB-12', ?, ?, datetime('now', '-2 hours'))",
                 (label, 128 * 1024**3))
    conn.execute("INSERT INTO event_log(kind, subject, message, data_json) VALUES ('card.sync', 'AB-12', 'x', ?)",
                 ('{"result": "ok", "free": %d, "copied": 12, "removed": 3, "left": 1}' % (40 * 1024**3),))
    conn.commit()
    conn.close()


def test_fiio_page_shows_a_registered_card(seeded):
    _seed_card(seeded)
    c = TestClient(create_app(seeded))
    r = c.get("/fiio")
    assert r.status_code == 200
    assert "NO NAME" in r.text and "128.0 GiB card, 40.0 GiB free" in r.text
    assert "last seen 2 h ago" in r.text
    assert "last sync: ok, 12 copied, 3 removed, 1 left alone" in r.text
    assert ":8765/card" in r.text and "Choose what goes on the card" in r.text
    assert "No card in the pond" not in r.text
    assert "NO NAME" in c.get("/").text  # the rail
    assert c.get("/api/status").json()["card"]["label"] == "NO NAME"


def test_fiio_page_without_a_card_and_with_an_unsafe_label(seeded):
    c = TestClient(create_app(seeded))
    assert "No card in the pond" in c.get("/fiio").text and "not built yet" not in c.get("/fiio").text
    assert c.get("/api/status").json()["card"] is None
    _seed_card(seeded, "<script>alert(1)</script>")
    r = c.get("/fiio")
    assert "<script>alert(1)" not in r.text and "&lt;script&gt;alert(1)" in r.text


def test_fiio_page_card_never_seen(seeded):
    import sqlite3
    conn = sqlite3.connect(seeded)
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES ('NV-1', 'Fresh', NULL, NULL)")
    conn.commit()
    conn.close()
    r = TestClient(create_app(seeded)).get("/fiio")
    assert r.status_code == 200 and "Fresh" in r.text and "under a minute" not in r.text and "never seen" in r.text
