"""Add from indexers, phase 1: Tidal artist search, add-to-ledger with a catalogue sync, source status chips, and the
/add routes of `serve`. Fakes only: no network, no tidalapi."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
import requests

from cadence.catalog import add
from cadence.gate.bucket import GatePaused
from cadence.inbox import server
from cadence.inbox.server import Inbox, serve
from cadence.ledger import db
from cadence.sources.base import ArtistRef
from tests.fakes import FakeCatalog, fixture_catalog, make_gate
from tests.fetch_fakes import add_artist as ledger_artist

KEY = "k" * 32
WP = ArtistRef(1, "Will Paquin")


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    yield c
    c.close()


def catalog(**search) -> FakeCatalog:
    cat = fixture_catalog(make_gate())
    cat._search.update({k.lower(): v for k, v in search.items()})
    return cat


def events(conn, kind):
    return conn.execute("SELECT * FROM event_log WHERE kind = ?", (kind,)).fetchall()


# ---- cadence/catalog/add.py ---------------------------------------------------------------------------------------

def test_search_caps_results_drops_junk_and_marks_what_is_in_the_ledger(conn):
    refs = [ArtistRef(i, f"Band {i}") for i in range(2, 20)]
    refs[1:1] = [ArtistRef(2, "Band 2 again"), ArtistRef(0, "zero id"), ArtistRef(30, "   "), ArtistRef(31, "\u200b")]  # (a name of only invisible characters; "!!!" and "@" are real artists)
    ledger_artist(conn, "Band 3", tidal_id=3)
    found = add.search(conn, catalog(band=refs), "  band ")
    assert len(found) == add.MAX_RESULTS == 10
    assert [m.tidal_id for m in found][:3] == [2, 3, 4]  # the duplicate id, the zero id and empty names are dropped
    assert found[1].artist_id is not None and found[0].artist_id is None


@pytest.mark.parametrize("q", ["", "   ", None, 5, "x" * 101])
def test_search_refuses_an_empty_or_long_query_without_calling_tidal(conn, q):
    cat = catalog()
    with pytest.raises(add.AddError):
        add.search(conn, cat, q)
    assert cat.gate.calls == 0


def test_add_artist_creates_a_manual_match_and_logs_it(conn):
    aid, how = add.add_artist(conn, 1, "Will Paquin")
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    assert how == "added" and row["tidal_id"] == 1 and row["tidal_match"] == "manual" and row["norm_name"]
    assert row["catalog_synced_at"] is None
    (e,) = events(conn, "artist.add")
    assert "Will Paquin" in e["message"]


def test_add_artist_refuses_a_tidal_id_already_in_the_ledger(conn):
    aid, _ = add.add_artist(conn, 1, "Will Paquin")
    add.sync_added(conn, catalog(), aid)  # with its catalogue: nothing left to finish (no releases: see test_add_fixes)
    with pytest.raises(add.AddError, match="already in the ledger as Will Paquin"):
        add.add_artist(conn, 1, "Someone Else")
    assert conn.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1


@pytest.mark.parametrize("match", ["pending", "none", "ambiguous"])
def test_an_unresolved_artist_of_the_same_name_is_pinned_not_duplicated(conn, match):
    aid = ledger_artist(conn, "Will Paquin")
    conn.execute("UPDATE artist SET tidal_id = NULL, tidal_match = ? WHERE id = ?", (match, aid))
    got, how = add.add_artist(conn, 1, "will paquin")
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    assert (got, how) == (aid, "pinned") and row["tidal_id"] == 1 and row["tidal_match"] == "manual"
    assert row["name"] == "Will Paquin"  # the ledger's spelling stays
    assert conn.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1


def test_an_artist_of_the_same_name_with_another_trusted_id_is_refused(conn):
    ledger_artist(conn, "Will Paquin", tidal_id=99)
    with pytest.raises(add.AddError, match="another Tidal artist"):
        add.add_artist(conn, 1, "Will Paquin")
    assert conn.execute("SELECT tidal_id FROM artist").fetchone()[0] == 99


@pytest.mark.parametrize("tid", [0, -1, True, "1", None])
def test_add_artist_refuses_a_bad_id(conn, tid):
    with pytest.raises(add.AddError):
        add.add_artist(conn, tid, "X")


def test_sync_added_brings_in_the_catalogue_and_releases_lists_it(conn):
    aid, _ = add.add_artist(conn, 1, "Will Paquin")
    stats = add.sync_added(conn, catalog(), aid)
    assert stats["own"] > 0 and stats["tracks"] > 0
    rels = add.releases(conn, aid)
    assert len(rels) == stats["own"] and all(r["owned"] == 0 and r["tracks"] >= 0 for r in rels)
    assert conn.execute("SELECT catalog_synced_at FROM artist WHERE id = ?", (aid,)).fetchone()[0]
    assert not conn.execute("SELECT 1 FROM file").fetchone()  # nothing downloaded or placed


def test_a_pause_during_the_sync_keeps_the_artist_without_a_catalogue(conn):
    aid, _ = add.add_artist(conn, 1, "Will Paquin")
    cat = catalog()
    cat.trip_on_releases = 1
    with pytest.raises(GatePaused):
        add.sync_added(conn, cat, aid)
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    assert row["tidal_id"] == 1 and row["catalog_synced_at"] is None
    assert not conn.execute("SELECT 1 FROM release").fetchone()


# ---- source status -----------------------------------------------------------------------------------------------

def test_sources_not_set_up_name_the_variables_never_values():
    env = {"CADENCE_SLSKD_API_KEY": "SECRET-VALUE-123", "CADENCE_ORPHEUS_MODULE": "qobuz"}
    st = {s["source"]: s for s in add.source_status(env)}
    assert st["soulseek"]["state"] == st["orpheus"]["state"] == "not_set_up"
    assert "CADENCE_SLSKD_URL" in st["soulseek"]["reason"] and "CADENCE_ORPHEUS_DIR" in st["orpheus"]["reason"]
    assert "SECRET-VALUE-123" not in repr(st)


def test_orpheus_installed_without_its_module_then_with_it(tmp_path):
    (tmp_path / "orpheus.py").write_text("")
    env = {"CADENCE_ORPHEUS_DIR": str(tmp_path), "CADENCE_ORPHEUS_MODULE": "qobuz", "CADENCE_ORPHEUS_PYTHON": "sh"}
    (st,) = [s for s in add.source_status(env) if s["source"] == "orpheus"]
    assert st["state"] == "not_ready" and "installed, no module 'qobuz'" in st["reason"]
    (tmp_path / "modules" / "qobuz").mkdir(parents=True)
    (st,) = [s for s in add.source_status(env) if s["source"] == "orpheus"]
    assert st == {"source": "orpheus", "label": "OrpheusDL", "state": "ready", "reason": "ready"}


def _fake_env(fb):
    return lambda names, env: ([fb], None) if names == ["soulseek"] else ([], "fallback orpheus needs X")


@pytest.mark.parametrize("fb, state, reason", [
    (NS(check=lambda: None, disabled=None), "ready", "ready"),
    (NS(check=lambda: "slskd at x is not reachable (ConnectionError)", disabled=None), "not_ready", "not reachable"),
    (NS(check=lambda: None, disabled="VPN is not running (status: stopped)"), "not_ready", "VPN is not running"),
    (NS(check=lambda: 1 / 0, disabled=None), "not_ready", "check failed (ZeroDivisionError)"),
])
def test_soulseek_status_comes_from_its_own_check(fb, state, reason):
    st = add.source_status({}, fallbacks_from_env=_fake_env(fb))[0]
    assert st["source"] == "soulseek" and st["state"] == state and reason in st["reason"]


# ---- the /add routes of serve -------------------------------------------------------------------------------------

class FakeAdder:
    def __init__(self, cat_factory=None):
        self.cat_factory = cat_factory or (lambda: catalog(will=[WP]))
        self.until = None
        self.status_calls = 0

    def paused_until(self, conn):
        return self.until

    def catalog(self, conn):
        return self.cat_factory()

    def status(self):
        self.status_calls += 1
        return [{"source": "soulseek", "label": "Soulseek", "state": "not_set_up",
                 "reason": "<b>fallback soulseek needs CADENCE_SLSKD_URL</b>"},
                {"source": "orpheus", "label": "OrpheusDL", "state": "ready", "reason": "ready"}]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SEARCH_INTERVAL_S", 0.0)
    path = tmp_path / "s.db"
    c = db.connect(path)
    db.migrate(c)
    c.close()
    adder, logs = FakeAdder(), []
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=None, quality="LOSSLESS", log=logs.append, adder=adder)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    s = requests.Session()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    s.get(f"{base}/card?key={KEY}")
    yield NS(base=base, s=s, inbox=inbox, adder=adder, path=path, logs=logs)
    httpd.shutdown()
    inbox.stop()


def wait_job(site, jid, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        j = site.s.get(f"{site.base}/add/job/{jid}").json()
        if j["state"] not in ("starting", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_the_add_routes_need_the_key_and_a_same_site_json_body(site):
    b = site.base
    r = requests.get(f"{b}/add")
    assert r.status_code == 401 and "Enter your Cadence key" in r.text
    assert requests.get(f"{b}/add/sources").status_code == 401
    assert requests.get(f"{b}/add/job/1").status_code == 401
    assert requests.post(f"{b}/add/search", json={"q": "will"}).status_code == 401
    assert requests.post(f"{b}/add/artist", json={"tidal_id": 1}).status_code == 401
    # with the cookie: a plain form, or another site's origin, is refused
    assert site.s.post(f"{b}/add/search", data={"q": "will"}).status_code in (400, 403)
    assert site.s.post(f"{b}/add/search", data='{"q":"will"}',
                       headers={"Content-Type": "text/plain"}).status_code == 403
    assert site.s.post(f"{b}/add/search", json={"q": "will"},
                       headers={"Origin": "https://evil.example"}).status_code == 403
    assert requests.post(f"{b}/add/search", json={"q": "will"}, headers={"Authorization": f"Bearer {KEY}"}).ok


def test_search_add_and_follow_the_job_to_done(site):
    b, s = site.base, site.s
    page = s.get(f"{b}/add").text
    assert "Search Tidal" in page and "innerHTML" not in page and "insertAdjacentHTML" not in page
    r = s.post(f"{b}/add/search", json={"q": "Will"})
    assert r.status_code == 200 and r.json()["results"] == [{"tidal_id": 1, "name": "Will Paquin", "artist_id": None}]
    r = s.post(f"{b}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 202 and r.json()["how"] == "added"
    j = wait_job(site, r.json()["job"])
    assert j["state"] == "done" and "nothing downloaded" in j["summary"] and j["calls"] > 0
    c = db.connect(site.path)
    try:
        assert c.execute("SELECT tidal_match FROM artist WHERE tidal_id = 1").fetchone()[0] == "manual"
        assert c.execute("SELECT COUNT(*) FROM release").fetchone()[0] > 0
        assert not c.execute("SELECT 1 FROM file").fetchone()
    finally:
        c.close()
    # now it shows as in the ledger, and adding it again is refused
    assert s.post(f"{b}/add/search", json={"q": "will"}).json()["results"][0]["artist_id"] is not None
    r = s.post(f"{b}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 409 and "already in the ledger" in r.json()["error"]


@pytest.mark.parametrize("tid", [7, "1", None, True, 1.0])
def test_only_an_id_a_search_listed_can_be_added(site, tid):
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": tid})
    assert r.status_code == 400
    c = db.connect(site.path)
    try:
        assert not c.execute("SELECT 1 FROM artist").fetchone()
    finally:
        c.close()


def test_a_paused_gate_says_tidal_is_cooling_and_touches_nothing(site):
    site.adder.until = datetime(2026, 11, 3, 21, 30, tzinfo=timezone.utc)
    r = site.s.post(f"{site.base}/add/search", json={"q": "will"})
    assert r.status_code == 503 and "Tidal is cooling until 2026-11-03T21:30" in r.json()["error"]
    site.adder.until = None
    site.s.post(f"{site.base}/add/search", json={"q": "will"})
    site.adder.until = datetime.now(timezone.utc) + timedelta(hours=1)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 503 and "cooling" in r.json()["error"]
    c = db.connect(site.path)
    try:
        assert not c.execute("SELECT 1 FROM artist").fetchone()
    finally:
        c.close()
    assert site.inbox.running_add() is None


def test_a_pause_during_the_sync_ends_the_job_as_paused(site):
    def tripping():
        cat = catalog(will=[WP])
        cat.trip_on_releases = 1
        return cat
    site.s.post(f"{site.base}/add/search", json={"q": "will"})
    site.adder.cat_factory = tripping
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    j = wait_job(site, r.json()["job"])
    assert j["state"] == "paused" and j["until"]
    c = db.connect(site.path)
    try:
        assert c.execute("SELECT catalog_synced_at FROM artist WHERE tidal_id = 1").fetchone()[0] is None
    finally:
        c.close()


def test_a_failing_sync_is_reported_and_the_artist_stays(site):
    def broken():
        cat = catalog(will=[WP])
        cat.fail_on_releases = {1: RuntimeError("boom")}
        return cat
    site.s.post(f"{site.base}/add/search", json={"q": "will"})
    site.adder.cat_factory = broken
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()["job"])
    assert j["state"] == "failed" and "RuntimeError: boom" in j["error"]
    deadline = time.monotonic() + 5            # the job says "failed" a moment before its log line is written
    while not any("add Will Paquin: failed" in m for m in site.logs):
        assert time.monotonic() < deadline, site.logs
        time.sleep(0.01)


def test_one_add_at_a_time(site):
    gate_open = threading.Event()

    class Slow(FakeCatalog):
        def artist_releases(self, tid):
            gate_open.wait(10)
            return super().artist_releases(tid)

    def slow():
        base = catalog(will=[WP, ArtistRef(2, "Will Other")])
        return Slow(base.gate, search=base._search, releases=base._releases, tracks=base._tracks)
    site.adder.cat_factory = slow
    site.s.post(f"{site.base}/add/search", json={"q": "will"})
    first = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()["job"]
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 2})
    assert r.status_code == 409 and r.json()["job"] == first and "one at a time" in r.json()["error"]
    assert f"watch({first});" in site.s.get(f"{site.base}/add").text  # a reload follows the running job
    gate_open.set()
    assert wait_job(site, first)["state"] == "done"
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 2})
    assert r.status_code == 202


def test_searches_are_spaced_out(site, monkeypatch):
    monkeypatch.setattr(server, "SEARCH_INTERVAL_S", 60.0)
    assert site.s.post(f"{site.base}/add/search", json={"q": "will"}).status_code == 200
    r = site.s.post(f"{site.base}/add/search", json={"q": "will"})
    assert r.status_code == 429 and "one search every 60 seconds" in r.json()["error"]


def test_the_first_search_is_never_refused_on_a_machine_that_just_booted(site, monkeypatch):
    monkeypatch.setattr(server, "SEARCH_INTERVAL_S", 60.0)
    monkeypatch.setattr(server.time, "monotonic", lambda: 5.0)  # a CI runner's clock counts from its boot, seconds ago
    assert site.s.post(f"{site.base}/add/search", json={"q": "will"}).status_code == 200


@pytest.mark.parametrize("q", ["", "x" * 101, 3])
def test_a_bad_query_is_refused_before_tidal(site, q):
    r = site.s.post(f"{site.base}/add/search", json={"q": q})
    assert r.status_code == 400


def test_untrusted_names_arrive_as_json_text_only(site):
    evil = "<img src=x onerror=alert(1)>"
    site.adder.cat_factory = lambda: catalog(evil=[ArtistRef(5, evil)])
    r = site.s.post(f"{site.base}/add/search", json={"q": "evil"})
    assert r.headers["Content-Type"] == "application/json" and r.json()["results"][0]["name"] == evil
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 5}).json()["job"])
    assert j["name"] == evil  # shown by the page with textContent
    page = site.s.get(f"{site.base}/add").text
    assert evil not in page and "textContent" in page


def test_source_status_is_cached_and_escaped_by_the_page(site):
    r = site.s.get(f"{site.base}/add/sources")
    assert r.status_code == 200 and [s["state"] for s in r.json()["sources"]] == ["not_set_up", "ready"]
    site.s.get(f"{site.base}/add/sources")
    assert site.adder.status_calls == 1


def test_without_an_adder_the_routes_say_not_set_up(tmp_path):
    path = tmp_path / "n.db"
    c = db.connect(path)
    db.migrate(c)
    c.close()
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        h = {"Authorization": f"Bearer {KEY}"}
        assert requests.get(f"{base}/add", headers=h).status_code == 503
        assert requests.post(f"{base}/add/search", json={"q": "x"}, headers=h).status_code == 503
    finally:
        httpd.shutdown()
        inbox.stop()


def test_serve_wires_the_tidal_adder(monkeypatch):
    from cadence import cli
    adder = cli.TidalAdd()
    assert adder.MAX_CALLS >= 100
    seen = []
    monkeypatch.setattr("cadence.catalog.add.source_status", lambda: seen.append(1) or [])
    assert adder.status() == [] and seen == [1]


def test_the_web_ui_add_page_says_how_to_connect_to_serve(tmp_path):
    from fastapi.testclient import TestClient
    from cadence.web.app import create_app
    p = tmp_path / "w.db"
    c = db.connect(p)
    db.migrate(c)
    c.close()
    client = TestClient(create_app(p, serve_link=None))
    assert "Add an artist" in client.get("/add?view=list").text
    page = client.get("/add/artist", params={"q": "Clairo"}).text                      # not connected to serve: it says how
    assert "CADENCE_SERVE_URL" in page and "add-artist.js" not in page



def test_serve_shares_the_web_uis_tokens_and_fonts_and_nothing_else(site):
    b = site.base
    r = requests.get(f"{b}/static/tokens.css")
    assert r.ok and r.headers["Content-Type"].startswith("text/css") and "--pond-base" in r.text
    f = requests.get(f"{b}/static/fonts/pixelify-sans-latin-wght.woff2")
    assert f.ok and f.headers["Content-Type"] == "font/woff2" and f.content[:4] == b"wOF2"
    for bad in ("/static/app.css", "/static/fonts/%2e%2e/tokens.css",
                "/static/fonts/OFL-silkscreen.txt", "/static/fonts/nope.woff2", "/static/../inbox/server.py"):
        assert requests.get(f"{b}{bad}").status_code == 404, bad
    for page_path in ("/card", "/add", "/search"):
        assert "href='/static/tokens.css'" in site.s.get(f"{b}{page_path}").text.replace('"', "'")
    assert "Enter your Cadence key" in (k := requests.get(f"{b}/add").text) and 'href="/static/tokens.css"' in k
