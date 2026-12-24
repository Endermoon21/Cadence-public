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


def test_activity_live_fragment_keeps_polling_so_a_new_job_shows_up(tmp_path):
    from cadence.ledger import db
    path = tmp_path / "c.db"
    conn = db.connect(path); db.migrate(conn)
    c = TestClient(create_app(str(path)))
    idle = c.get("/activity/live").text
    assert 'hx-trigger="every 4s"' in idle and "Nothing is downloading" in idle  # idle: parked record, still polling for a job started elsewhere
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


def test_artist_page_has_filters_and_copy_actions(seeded):
    html = TestClient(create_app(seeded)).get("/artist/1?view=list").text
    assert 'data-filter="all"' in html and "cadence fetch --artist" in html
    assert html.count('data-queue-discography') == 1 and 'data-discography-type="album"' in html   # one way to get what is missing
    assert '<h3 class="group" data-group="' in html and 'data-in="' in html                         # releases are grouped by type
    assert "--execute" not in html                                     # the UI only ever offers the dry run
    assert "/static/ux.js" in html and 'id="palette"' in html


def test_pond_markup_and_engine_assets(seeded):
    c = TestClient(create_app(seeded))
    html = c.get("/artist/1?view=list").text
    assert "<canvas" in html and 'data-pond' in html and 'data-koi="kohaku:3:0.1:' in html
    assert 'id="sprite-defs"' in html and 'id="koir-kohaku"' in html and 'id="koift-showa"' in html and 'id="koifb-kumonryu"' in html
    assert 'id="lily-tpl"' in html and "pond-engine.js" in html
    eng = c.get("/static/pond-engine.js")
    assert eng.status_code == 200 and "CadencePond" in eng.text
    assert 'id="settings"' in html and "hourNow" in eng.text          # the light on the pond follows the clock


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
    html = TestClient(create_app(path)).get("/artist/1?view=list").text
    assert "showa:" in html and 'data-fry="' in html and "gold showa" in html


def test_pond_engine_has_the_fry_layer(seeded):
    js = TestClient(create_app(seeded)).get("/static/pond-engine.js").text
    assert "data-fry" in js and "drawFry" in js


def test_library_sorts_aligns_and_adds_chips(seeded):
    c = TestClient(create_app(seeded))
    html = c.get("/library?sort=lossy").text
    assert 'aria-sort="descending"' in html and 'class="pct"' in html and 'data-label="Lossy"' in html
    assert c.get("/library/rows?sort=unmatched").status_code == 200
    assert "Cast a line" in c.get("/add?view=list").text and "Cast a line" not in c.get("/add?view=list&q=a").text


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
    act = cl.get("/activity?view=list").text
    assert 'class="steps"' in act and "Copy retry" in act and 'data-copy="cadence fetch --artist &#39;Bo&#39;"' in act
    assert "--execute" not in act
    held = cl.get("/lossy?view=list")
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
    new = cl.get("/new?view=list")
    assert new.status_code == 200 and "NEW" in new.text and "--execute" not in new.text
    assert cl.get("/new?view=list&scope=all&show=missing").status_code == 200 and "data-focus" in cl.get("/new").text
    assert cl.get("/artist/1").status_code == 200 and 'class="badge b-' in cl.get("/artist/1?view=list").text
    m = cl.get("/missing.csv")
    assert m.headers["content-type"].startswith("text/csv") and m.text.splitlines()[0].startswith("artist")
    assert cl.get("/activity.csv").text.splitlines()[0]
    act = cl.get("/activity?view=list").text
    assert "Copy retry for all failed" in act and "--execute" not in act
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
    r = TestClient(create_app(seeded), raise_server_exceptions=False).get("/library?view=table")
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


def test_player_page_shows_a_registered_card(seeded):
    _seed_card(seeded)
    c = TestClient(create_app(seeded))
    r = c.get("/player?view=list")
    assert r.status_code == 200
    assert "NO NAME" in r.text and "128 GiB" in r.text and "last seen" in r.text
    assert "No card registered yet" not in r.text
    assert "NO NAME" in c.get("/").text  # the rail
    assert c.get("/api/status").json()["card"]["label"] == "NO NAME"


def test_fiio_address_goes_to_the_player_page(seeded):
    r = TestClient(create_app(seeded)).get("/fiio", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/player"


def test_player_page_without_a_card_and_with_an_unsafe_label(seeded):
    c = TestClient(create_app(seeded))
    assert "No card registered yet" in c.get("/player?view=list").text
    assert c.get("/api/status").json()["card"] is None
    _seed_card(seeded, "<script>alert(1)</script>")
    r = c.get("/player?view=list")
    assert "<script>alert(1)" not in r.text and "&lt;script&gt;alert(1)" in r.text


def test_player_page_card_never_seen(seeded):
    import sqlite3
    conn = sqlite3.connect(seeded)
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES ('NV-1', 'Fresh', NULL, NULL)")
    conn.commit()
    conn.close()
    r = TestClient(create_app(seeded)).get("/player?view=list")
    assert r.status_code == 200 and "Fresh" in r.text and "last seen" not in r.text


class _FakeServe:
    """Stands in for cadence serve's GET /suggest (serve_link.ServeLink)."""

    def __init__(self, results=None, code=200, error=None):
        self.calls, self.results, self.code, self.error = [], results or [], code, error

    def get(self, path, params=None, timeout=10):
        from cadence.web.serve_link import ServeError
        self.calls.append((path, dict(params or {})))
        if self.error:
            raise ServeError(self.error)
        return self.code, ({"results": self.results, "sources": {"musicbrainz": "ok", "ytm": "late"}} if self.code == 200
                           else {"error": "too busy"})


def test_find_an_album_is_the_first_page_of_add_with_library_groups(seeded):
    c = TestClient(create_app(seeded, serve_link=None))
    html = c.get("/add?view=list").text
    assert 'aria-current="page">' in html and "Find an album" in html and "Add an artist" in html
    assert 'role="combobox"' in html and 'data-suggest="album"' in html and "/static/add.js" in html
    html = c.get("/add", params={"view": "list", "q": "beta"}).text
    assert "Results for" in html and "Beta" in html and 'href="/album/' in html
    assert "1 editions" not in html                                   # editions fold into one card per artist
    html = c.get("/add", params={"view": "list", "artist": "Artist 2", "album": "Gamma"}).text
    assert "Artist 2 – Gamma" in html and "exact album" in html and "Beta" not in html.split("Results for")[1]
    html = c.get("/add", params={"view": "list", "artist": "Artist 2"}).text          # an artist pick: their albums and their page
    assert "Open artist page" in html and "Alpha" in html
    html = c.get("/add", params={"view": "list", "artist": "Nobody Here"}).text
    assert "NOT IN YOUR LIBRARY YET" in html and "/add/artist?q=Nobody%20Here" in html
    assert "cannot ask the catalogues yet" in c.get("/add", params={"view": "list", "q": "zzzz-nothing"}).text


def test_library_suggestions_are_instant_and_read_only(seeded):
    import os
    before = os.path.getmtime(seeded)
    c = TestClient(create_app(seeded, serve_link=None))
    rows = c.get("/api/suggest/library", params={"q": "gam"}).json()["results"]
    albums = [r for r in rows if r["kind"] == "album"]
    assert albums and all("Gamma" in r["title"] for r in albums) and {"own", "id", "key", "artist"} <= set(albums[0])
    rows = c.get("/api/suggest/library", params={"q": "artist 2"}).json()["results"]
    assert any(r["kind"] == "artist" and r["name"] == "Artist 2" for r in rows)
    assert c.get("/api/suggest/library", params={"q": "  "}).json() == {"results": []}
    assert c.get("/api/suggest/catalog", params={"q": "gamma"}).json() == {"results": [], "off": True}
    assert os.path.getmtime(seeded) == before


def test_catalogue_suggestions_go_through_serve_and_add_artists_from_the_credits(seeded):
    fake = _FakeServe([{"kind": "album", "title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "album",
                        "sources": ["tidal", "musicbrainz", "<b>"], "score": 1.2}])
    c = TestClient(create_app(seeded, serve_link=fake))
    assert c.get("/api/suggest/catalog", params={"q": "ne"}).json()["results"] == []     # under 3 characters: not asked
    assert fake.calls == []
    out = c.get("/api/suggest/catalog", params={"q": "neil yo"}).json()
    assert fake.calls == [("/suggest", {"kind": "album", "q": "neil yo", "limit": 8})]
    assert out["results"][0]["title"] == "Harvest" and out["results"][0]["key"] == "neil young|harvest"
    assert {"kind": "artist", "name": "Neil Young", "detail": None, "sources": ["tidal", "musicbrainz", "<b>"], "art": []} in out["results"]
    assert "error" in TestClient(create_app(seeded, serve_link=_FakeServe(error="Could not reach"))).get(
        "/api/suggest/catalog", params={"q": "harvest"}).json()


def test_search_results_carry_cover_art(seeded):
    """The type-ahead and the results list show covers: library albums by release id, library artists by one of their releases,
    catalogue rows by the pictures serve names (only ones of a fixed shape get through, because they end up in an address)."""
    good, odd = "t/0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9", "g/11111111-2222-3333-4444-555555555555"
    fake = _FakeServe([{"kind": "album", "title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "album", "sources": ["tidal"],
                        "art": [good, odd, "../../etc/passwd", "t/<script>", 5, "x/short"]},
                       {"title": "Zuma", "artist": "Neil Young", "sources": ["ytm"], "art": "not a list"}])
    c = TestClient(create_app(seeded, serve_link=fake))
    rows = c.get("/api/suggest/catalog", params={"q": "neil yo"}).json()["results"]
    harvest = next(r for r in rows if r["kind"] == "album" and r["title"] == "Harvest")
    assert harvest["art"] == [good, odd] and next(r for r in rows if r.get("title") == "Zuma")["art"] == []
    assert next(r for r in rows if r["kind"] == "artist")["art"] == [good]          # the artist is drawn from their album
    html = c.get("/add/catalog", params={"q": "neil"}).text
    harvest_card = html.split("Harvest")[0].rsplit("<article", 1)[1]
    assert harvest_card.index(odd) < harvest_card.index(good)                       # the first picture is the one on top (last in the markup)
    assert f'src="/cover/{good}.jpg"' in html and "passwd" not in html and "<script>" not in html
    assert 'class="cover notch unowned found"' in html
    lib = c.get("/api/suggest/library", params={"q": "artist 2"}).json()["results"]
    assert next(r for r in lib if r["kind"] == "artist")["art_id"]
    assert all(r["id"] for r in c.get("/api/suggest/library", params={"q": "gam"}).json()["results"] if r["kind"] == "album")


def test_catalogue_results_drop_albums_the_ledger_has_and_say_which_source_was_slow(seeded):
    fake = _FakeServe([{"title": "Gamma", "artist": "Artist 2", "sources": ["ytm"]},
                       {"title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "album", "sources": ["tidal", "ytm"]}])
    c = TestClient(create_app(seeded, serve_link=fake))
    html = c.get("/add/catalog", params={"q": "gamma"}).text
    assert "Harvest" in html and "Gamma" not in html.split("From the catalogues")[1].split("Harvest")[0]
    assert "YouTube Music was slow" in html and "/add/album?view=list&amp;artist=Neil%20Young&amp;album=Harvest" in html
    assert fake.calls[-1] == ("/suggest", {"kind": "album", "limit": 24, "q": "gamma", "artist": None})
    c.get("/add/catalog", params={"artist": "Neil Young", "album": "Harvest"})
    assert fake.calls[-1][1] == {"kind": "album", "limit": 24, "q": "Harvest", "artist": "Neil Young"}
    html = c.get("/add/catalog", params={"artist": "Neil Young"}).text   # an artist: only that artist's albums
    assert "Harvest" in html
    html = c.get("/add/catalog", params={"artist": "Someone Else"}).text
    assert "Harvest" not in html
    assert "too busy" in TestClient(create_app(seeded, serve_link=_FakeServe(code=503))).get("/add/catalog?q=x").text
    html = TestClient(create_app(seeded, serve_link=None)).get("/add/catalog?q=x").text
    assert "CADENCE_SERVE_URL" in html and "<html" not in html


def test_add_downloads_strip_shows_the_download_line(tmp_path):
    from cadence.ledger import db
    path = tmp_path / "c.db"
    conn = db.connect(path); db.migrate(conn)
    c = TestClient(create_app(str(path), serve_link=None))
    assert 'id="dlstrip" hidden' in c.get("/add/downloads").text
    conn.execute("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', 'Neil Young - Harvest', 'downloading 3/10', 'running')")
    conn.execute("INSERT INTO job(kind, target, stage, state) VALUES ('fetch', 'Joni Mitchell - Blue', 'waiting in line (#1)', 'queued')")
    conn.commit()
    html = c.get("/add?view=list").text
    assert "DOWNLOADS" in html and "1 running" in html and "1 waiting" in html and "Neil Young - Harvest" in html
    assert 'aria-valuenow="30"' in html and 'data-cancel-job="' in html and 'hx-trigger="every 4s"' in html


def test_add_an_artist_tab(seeded):
    c = TestClient(create_app(seeded, serve_link=None))
    html = c.get("/add/artist").text
    assert 'data-suggest="artist"' in html and "Who should swim here?" in html
    html = c.get("/add/artist", params={"q": "artist"}).text
    assert "Already in your library" in html and 'href="/artist/' in html
    assert "CADENCE_SERVE_URL" in html and "add-artist.js" not in html                  # not connected to serve: says so


def test_serve_link_keeps_the_key_out_of_errors_and_refuses_redirects(monkeypatch):
    import http.server
    import threading
    from cadence.web.serve_link import ServeError, ServeLink

    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/go"):
                self.send_response(302); self.send_header("Location", "http://example.invalid/"); self.end_headers(); return
            body = b'{"results": []}'
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        link = ServeLink(f"http://127.0.0.1:{httpd.server_address[1]}", "secret-key-123")
        assert link.get("/suggest", {"q": "a b", "artist": None}) == (200, {"results": []})
        assert seen[-1] == ("/suggest?q=a+b", "Bearer secret-key-123")
        code, _ = link.get("/go")
        assert code == 302 and len(seen) == 2                       # not followed
        with pytest.raises(ServeError) as e:
            ServeLink("http://127.0.0.1:9", "secret-key-123").get("/suggest")
        assert "secret" not in str(e.value) and "127.0.0.1" not in str(e.value)
    finally:
        httpd.shutdown()
    assert ServeLink.from_env({"CADENCE_SERVE_URL": "ftp://x", "CADENCE_API_KEY": "k"}) is None
    assert ServeLink.from_env({"CADENCE_SERVE_URL": "http://x:8765"}) is None


class _FakeServePost(_FakeServe):
    def __init__(self):
        super().__init__()
        self.posts = []

    def post(self, path, body, timeout=150):
        self.posts.append((path, body))
        if path == "/find/search":
            return 202, {"job": 7}
        if path == "/jobs/cancel":
            return 200, {"cancelled": body["job"]}
        return 400, {"error": "search first"}

    def get(self, path, params=None, timeout=10):
        self.calls.append((path, params))
        return 200, {"id": 7, "kind": "search", "state": "running", "partial": None}


def test_album_page_shows_what_the_ledger_has_and_loads_the_finder(seeded):
    c = TestClient(create_app(seeded, serve_link=_FakeServePost()))
    html = c.get("/add/album", params={"view": "list", "artist": "Artist 2", "album": "Gamma"}).text
    assert "GET AN ALBUM" in html and "/static/add-album.js" in html and 'data-artist="Artist 2"' in html
    assert 'href="/album/' in html and "All results for Artist 2" in html
    assert c.get("/add/album", follow_redirects=False).status_code == 303
    html = TestClient(create_app(seeded, serve_link=None)).get("/add/album?view=list&artist=A&album=B").text
    assert "CADENCE_SERVE_URL" in html and "add-album.js" not in html


def test_album_forwards_carry_only_known_fields_and_refuse_other_sites(seeded):
    fake = _FakeServePost()
    c = TestClient(create_app(seeded, serve_link=fake))
    r = c.post("/add/find/search", json={"artist": "Neil Young", "album": "Harvest", "evil": 1})
    assert r.status_code == 202 and r.json() == {"job": 7}
    assert fake.posts[-1] == ("/find/search", {"artist": "Neil Young", "album": "Harvest"})
    assert c.get("/add/find/job/7").json()["state"] == "running" and fake.calls[-1] == ("/find/job/7", None)
    r = c.post("/add/find/get", json={"job": 7, "folder": 0, "confirm": True, "path": "/etc"})
    assert r.status_code == 400 and fake.posts[-1] == ("/find/get", {"job": 7, "folder": 0, "confirm": True})
    assert c.post("/add/find/delete", json={}).status_code == 404
    assert c.post("/add/find/search", content=b"q=x", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415
    assert c.post("/add/find/search", json={"q": "x"}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/add/jobs/cancel", json={"job": "1"}).status_code == 400
    assert c.post("/add/jobs/cancel", json={"job": 12}).json() == {"cancelled": 12}
    off = TestClient(create_app(seeded, serve_link=None)).post("/add/find/search", json={"q": "x"})
    assert off.status_code == 503 and "CADENCE_SERVE_URL" in off.json()["error"]


class _FakeServeDsd(_FakeServePost):
    def get(self, path, params=None, timeout=10):
        self.calls.append((path, params))
        if path.startswith("/search/"):
            return 200, {"release": {"id": 3}, "missing": 0, "dsd": {"enabled": True, "error": None, "wanted": 2}, "results": []}
        return 200, {"id": 9, "state": "running", "done": 1, "total": 2}

    def post(self, path, body, timeout=150):
        self.posts.append((path, body))
        if path.startswith("/search/grab/"):
            return 202, {"queued": 4, "job_row": 9, "position": 0}
        return 200, {"results": 1, "errors": []}


def test_dsd_panel_on_the_album_page_and_its_forwards(seeded):
    fake = _FakeServeDsd()
    c = TestClient(create_app(seeded, serve_link=fake))
    html = c.get("/add/album", params={"view": "list", "artist": "Artist 2", "album": "Gamma"}).text
    assert "DSD copy for the HiBy" in html and 'data-release="' in html and "/static/add-dsd.js" in html
    html = c.get("/add/album", params={"view": "list", "artist": "Nobody", "album": "Nothing"}).text
    assert "Needs the album in your library" in html and "add-dsd.js" not in html
    assert c.get("/add/dsd/3").json()["dsd"]["wanted"] == 2 and fake.calls[-1] == ("/search/3/data?kind=dsd", None)
    assert c.post("/add/dsd/3/run", json={"x": 1}).json() == {"results": 1, "errors": []}
    assert fake.posts[-1] == ("/search/3/run", {"dsd": True})
    assert c.post("/add/grab/4", json={}).json()["job_row"] == 9 and fake.posts[-1] == ("/search/grab/4", {})
    assert c.post("/add/grab/4", json={"tracks": [5, 6]}).status_code == 202 and fake.posts[-1][1] == {"tracks": [5, 6]}
    assert c.post("/add/grab/4", json={"tracks": ["5"]}).status_code == 400
    assert c.post("/add/grab/4", json={"tracks": []}).status_code == 400
    assert c.get("/add/jobs/9").json()["done"] == 1 and fake.calls[-1] == ("/jobs/9", None)
    assert c.post("/add/dsd/3/run", json={}, headers={"origin": "http://evil.example"}).status_code == 403


def test_find_candidate_forward_passes_only_the_job_and_the_release(seeded):
    fake = _FakeServeDsd()
    c = TestClient(create_app(seeded, serve_link=fake))
    assert c.post("/add/find/candidate", json={"job": 3, "candidate": 1, "evil": "x"}).status_code == 200
    assert fake.posts[-1] == ("/find/candidate", {"job": 3, "candidate": 1})
    assert c.post("/add/find/candidate", json={"job": 3, "candidate": 1},
                  headers={"origin": "http://evil.example"}).status_code == 403
    js = c.get("/static/add-album.js").text
    assert "/add/find/candidate" in js and "Check the folders against this release" in js


def test_catalogue_note_says_why_a_source_did_not_answer(seeded):
    class Why(_FakeServe):
        def get(self, path, params=None, timeout=10):
            self.calls.append((path, dict(params or {})))
            return 200, {"results": [], "sources": {"musicbrainz": "error", "ytm": "error", "tidal": "ok"},
                         "why": {"musicbrainz": "HTTP 503", "ytm": "<script>x</script>"}}
    c = TestClient(create_app(seeded, serve_link=Why()))
    html = c.get("/add/catalog", params={"q": "harvest"}).text
    assert "MusicBrainz did not answer (HTTP 503)" in html and "<script>x" not in html
    assert "YouTube Music did not answer (&lt;script&gt;x&lt;/script&gt;)" in html
    old = _FakeServe()                                                   # a serve without `why` reads as before
    html = TestClient(create_app(seeded, serve_link=old)).get("/add/catalog", params={"q": "harvest"}).text
    assert "YouTube Music was slow." in html


def test_add_artist_forwards_pass_only_known_fields_and_the_page_loads_its_script(seeded):
    fake = _FakeServeDsd()
    c = TestClient(create_app(seeded, serve_link=fake))
    html = c.get("/add/artist", params={"q": "Nobody At All"}).text
    assert 'id="artist-out"' in html and "/static/add-artist.js" in html and 'data-q="Nobody At All"' in html
    assert "add-artist.js" not in c.get("/add/artist").text                       # no search yet: nothing to load
    assert c.post("/add/artist/find", json={"q": "will", "evil": 1}).status_code == 200
    assert fake.posts[-1] == ("/add/search", {"q": "will"})
    c.post("/add/artist/start", json={"tidal_id": 5, "discography": True, "types": ["album", "ep"], "providers": False,
                                      "path": "/etc"})
    assert fake.posts[-1] == ("/add/artist", {"tidal_id": 5, "discography": True, "types": ["album", "ep"]})
    c.post("/add/artist/start", json={"tidal_id": 5})
    assert fake.posts[-1] == ("/add/artist", {"tidal_id": 5})                     # no box: nothing queued
    assert c.get("/add/artist/job/4").status_code == 200 and fake.calls[-1] == ("/add/job/4", None)
    assert c.post("/add/artist/start", json={"tidal_id": 5}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/add/artist/find", content=b"q=x", headers={"content-type": "text/plain"}).status_code == 415
    js = c.get("/static/add-artist.js").text
    assert "Start getting their discography" in js and "/add/artist/start" in js and "textContent" in js
    assert "innerHTML" not in js                                                   # provider text is never put in as HTML
    off = TestClient(create_app(seeded, serve_link=None)).post("/add/artist/find", json={"q": "x"})
    assert off.status_code == 503 and "CADENCE_SERVE_URL" in off.json()["error"]
