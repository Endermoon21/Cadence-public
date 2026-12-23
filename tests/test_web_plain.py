"""The small pages: Held as lossy (web/lossy.py), Diagnostics' lamps and its two weeks, and the pages that say something is not there."""
import datetime as dt
import re
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.ledger import db  # noqa: E402
from cadence.web import data, diagnostics, lossy  # noqa: E402
from cadence.web.app import create_app  # noqa: E402

WEB = Path(lossy.__file__).parent
HTML = {"accept": "text/html"}


def _file(c, path, lossy_=1, bitrate=None, artist=1, rec=None, codec="mp3"):
    c.execute("INSERT INTO file(path, lossy, codec, bitrate, artist_id, recording_id, seen_at) VALUES (?,?,?,?,?,?,datetime('now'))",
              (path, lossy_, codec, bitrate, artist, rec))


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "l.db")
    c = db.connect(p)
    db.migrate(c)
    c.execute("INSERT INTO artist(id, name, norm_name) VALUES (1, 'Bell <b>wether</b>', 'bell')")
    c.execute("INSERT INTO release(id, artist_id, title, norm_title, type) VALUES (7, 1, 'Slow Coast', 'slow coast', 'album')")
    for i in (1, 2, 3):
        c.execute("INSERT INTO recording(id, artist_id, title, norm_title) VALUES (?, 1, ?, ?)", (i, f"Song {i}", f"song {i}"))
        c.execute("INSERT INTO track(release_id, recording_id, disc, number, title) VALUES (7, ?, 1, ?, ?)", (i, i, f"Song {i}"))
    _file(c, "Bell/Slow Coast/1.mp3", bitrate=320000, rec=1)
    _file(c, "Bell/Slow Coast/2.mp3", bitrate=320000, rec=2)
    _file(c, "Bell/Slow Coast/3.flac", 0, rec=3, codec="flac")
    _file(c, "Bell/Demos/a.m4a", bitrate=96000, codec="aac")
    _file(c, "stray.mp3", artist=None)
    c.commit(), c.close()
    return p


@pytest.mark.parametrize("kbps, n", [(None, 12), (0, 12), (64, 8), (109, 8), (128, 10), (160, 12), (192, 12), (256, 15), (320, 20)])
def test_the_lower_the_bitrate_the_fewer_squares(kbps, n):
    assert lossy.blocks(kbps) == n and 120 % n == 0


def test_albums_with_lossy_songs_worst_first(path):
    out = lossy.albums(data.open_ro(path))
    assert (out["ledger"], out["files"]) == (True, 4)
    demos, stray, coast = out["albums"]
    assert (demos["title"], demos["id"], demos["artist_id"], demos["kbps"], demos["blocks"], demos["kind"]) == ("Demos", 0, 1, 96, 8, "AAC")
    assert (stray["artist"], stray["artist_id"], stray["kbps"], stray["blocks"]) == ("Not in a folder", 0, None, 12)
    assert (coast["id"], coast["title"], coast["lossy"], coast["songs"], coast["blocks"]) == (7, "Slow Coast", 2, 3, 20)
    assert out["kinds"] == "MP3 or AAC"


def test_without_a_ledger_or_a_lossy_song(path, tmp_path):
    assert lossy.albums(None) == {"ledger": False, "files": 0, "staged": 0, "kinds": "", "origin": "", "albums": []}
    page = TestClient(create_app(str(tmp_path / "none.db"))).get("/lossy")
    assert page.status_code == 200 and "No library yet" in page.text
    c = sqlite3.connect(path)
    c.execute("UPDATE file SET lossy = 0"), c.commit(), c.close()
    page = TestClient(create_app(path)).get("/lossy").text
    assert "Everything is lossless" in page and "<canvas data-cover" not in page and "data-order" not in page


def test_the_lossy_page_links_what_cadence_knows_and_escapes_names(path):
    page = TestClient(create_app(path)).get("/lossy").text
    main = page[page.index("<main"):page.index("</main>")]
    assert "4 songs on 3 albums are MP3 or AAC." in main
    assert re.findall(r'<a href="([^"]+)" data-jk>', main) == ["/artist/1", "/album/7"]       # the stray file has nowhere to go
    assert "2 of 3 songs, MP3 320" in main and "1 song, AAC 96" in main
    assert "Bell &lt;b&gt;wether&lt;/b&gt;" in main and "<b>wether" not in main
    assert "--execute" not in main and "/lossy?view=list" in main


def test_the_last_two_weeks_count_events_and_failed_jobs(path):
    c = sqlite3.connect(path)
    kind = diagnostics.PROBLEM_KINDS[0].replace("%", "x")
    for ago in (0, 0, 3, 13, 14):
        c.execute("INSERT INTO event_log(at, kind, message) VALUES (datetime('now', ?), ?, 'x')", (f"-{ago} days", kind))
    c.execute("INSERT INTO event_log(kind, message) VALUES ('scan.done', 'fine')")
    c.execute("INSERT INTO job(kind, target, state) VALUES ('fetch', 'x', 'failed')")
    c.commit(), c.close()
    days = diagnostics.problem_days(data.open_ro(path))
    today = dt.datetime.now(dt.timezone.utc).date()
    assert len(days) == 14 and days[-1]["day"] == today.isoformat() and days[0]["day"] == (today - dt.timedelta(13)).isoformat()
    assert [d["n"] for d in days] == [1] + [0] * 9 + [1, 0, 0, 3]
    assert sum(d["n"] for d in diagnostics.problem_days(None)) == 0


def test_the_lamps_say_what_works():
    d = {"ledger": [("Ledger size", "2.0 MB")], "ledger_ok": True, "folders": [
        {"label": "Library", "state": "ok", "free_gb": 1234.5}, {"label": "Staging", "state": "unreachable"}, {"label": "Card", "state": "unset"}]}
    lamp = {h["name"]: h for h in diagnostics.health(d, {"tidal": "cooling", "tidal_words": "Paused, 12 min left"}, True)}
    assert (lamp["Library database"]["state"], lamp["Library database"]["words"]) == ("ok", "Working, 2.0 MB")
    assert lamp["Library folder"]["words"] == "Reachable, 1,234 GB free"
    assert (lamp["Staging folder"]["state"], lamp["Card folder"]["state"], lamp["Tidal"]["state"]) == ("warn", "off", "warn")
    assert (lamp["Soulseek"]["key"], lamp["Soulseek"]["words"]) == ("slskd", "Asking")
    lost = diagnostics.health({"ledger": [("Ledger", "not found or unreadable")], "ledger_ok": False, "folders": []}, {}, False)
    assert lost[0]["state"] == "warn" and lost[1]["key"] == "" and (lost[2]["state"], lost[2]["words"]) == ("off", "Unknown")


def test_diagnostics_draws_the_days_and_counts_what_needs_a_look(path, tmp_path, monkeypatch):
    page = TestClient(create_app(path)).get("/diagnostics").text
    assert 'data-bad="0"' in page and "Everything Cadence can see is fine." in page
    assert page.count('style="--h:') == 14
    gone = TestClient(create_app(str(tmp_path / "none.db"))).get("/diagnostics")
    assert gone.status_code == 200 and "Cannot be read" in gone.text and "1 thing needs a look." in gone.text


@pytest.mark.parametrize("url, kind, words", [("/nope", "gone", "That fish got away"), ("/offline", "flat", "out of reach")])
def test_the_message_pages_draw_what_is_wrong(path, url, kind, words):
    page = TestClient(create_app(path)).get(url, headers=HTML).text
    assert f'data-hush="{kind}"' in page and words in page and "/static/plain.js" in page


def test_a_page_that_breaks_says_so_without_the_details(path, monkeypatch):
    def broken(*a, **k):
        raise ValueError("secret detail")
    monkeypatch.setattr(lossy, "albums", broken)
    r = TestClient(create_app(path), raise_server_exceptions=False).get("/lossy", headers=HTML)
    assert r.status_code == 500 and 'data-hush="skip"' in r.text and "The record skipped" in r.text and "secret detail" not in r.text


def test_the_search_list_names_a_cover_for_each_artist(path):
    c = sqlite3.connect(path)
    get = lambda: TestClient(create_app(path)).get("/api/artists").json()  # noqa: E731
    assert get()[0]["cover"] == 0
    c.execute("UPDATE release SET cover = 'x' WHERE id = 7"), c.commit(), c.close()
    assert get()[0]["cover"] == 7


def test_settings_are_switches_and_rows_and_the_offline_page_keeps_its_drawing(path):
    page = TestClient(create_app(path)).get("/").text
    box = page[page.index('id="settings"'):page.index("</dialog>", page.index('id="settings"'))]
    assert box.count('class="sw"') == 3 and box.count("data-text-size=") == 3 and "data-cycle" not in page
    assert 'data-led="slskd"' in box and 'href="/diagnostics"' in box
    assert "'/static/plain.js'" in (WEB / "static/sw.js").read_text() and "'/static/look.js'" in (WEB / "static/sw.js").read_text()


def _set(path, *sql):
    c = sqlite3.connect(path)
    for q in sql:
        c.execute(q)
    c.commit(), c.close()
    return data.status(data.open_ro(path))


def test_tidal_is_paused_only_while_the_gate_is(path):
    assert (data.status(None)["tidal"], data.status(None)["tidal_words"]) == (None, "Unknown")
    assert _set(path)["tidal_words"] == "Not used yet"
    # the log line of an old pause says nothing about now: it used to read as cooling for ever
    st = _set(path, "INSERT INTO event_log(at, kind, message) VALUES (datetime('now', '-9 days'), 'gate.pause', 'x')",
              "INSERT INTO setting(key, value) VALUES ('gate.tidal.paused_until', strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-9 days'))")
    assert (st["tidal"], st["tidal_words"]) == ("ok", "Ready")
    st = _set(path, "UPDATE setting SET value = strftime('%Y-%m-%dT%H:%M:%S.123456+00:00', 'now', '+14 minutes', '-20 seconds') WHERE key = 'gate.tidal.paused_until'")
    assert (st["tidal"], st["tidal_words"]) == ("cooling", "Paused, 14 min left")
    st = _set(path, "UPDATE setting SET value = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '+4 hours') WHERE key = 'gate.tidal.paused_until'")
    assert st["tidal_words"] == "Paused, 4 hours left"


def test_a_rejected_tidal_login_shows_until_something_works_again(path):
    st = _set(path, "UPDATE artist SET catalog_synced_at = datetime('now', '-1 day')",
              "INSERT INTO event_log(kind, message) VALUES ('fetch.error', 'Tidal rejected our login: 401')")
    assert (st["tidal"], st["tidal_words"]) == ("login", "Login was rejected")
    assert _set(path, "INSERT INTO event_log(kind, message) VALUES ('fetch.placed', 'x')")["tidal"] == "ok"


def test_the_card_is_plugged_in_while_the_helper_says_so(path):
    assert _set(path)["card"] is None
    assert "Never plugged in" in TestClient(create_app(path)).get("/").text
    st = _set(path, "INSERT INTO card(uuid, label, last_seen) VALUES ('u', 'Echo', datetime('now', '-3 hours'))")
    assert (st["card"]["words"], st["card"]["plugged"]) == ("Seen 3 hours ago", False)
    st = _set(path, "INSERT INTO card_session(card_uuid, state, wait_until, updated_at) VALUES ('u', 'waiting', datetime('now', '+9 minutes'), datetime('now'))")
    assert (st["card"]["words"], st["card"]["plugged"]) == ("Plugged in", True)
    assert _set(path, "UPDATE card_session SET state = 'copying'")["card"]["words"] == "Copying"
    assert _set(path, "UPDATE card_session SET updated_at = datetime('now', '-4 hours')")["card"]["plugged"] is False      # the helper went quiet
    live = TestClient(create_app(path)).get("/api/status").json()
    assert live["card"]["words"] == "Seen 3 hours ago" and live["tidal_words"] == "Not used yet"


def test_soulseek_says_why_it_is_unknown(path):
    assert TestClient(create_app(path)).get("/api/slskd").json() == {"state": "unknown", "lamp": "off", "words": "Not set up for this page"}
