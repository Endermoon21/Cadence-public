"""The Activity wall: what /api/activity says about each album, and that every lit square is a song in the ledger."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.ledger import db  # noqa: E402
from cadence.web import create_app, data, feed  # noqa: E402


@pytest.fixture
def led(tmp_path):
    """Ann's "Blue" (4 songs, 2 owned) and "Red" (3 songs, none owned)."""
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    conn.execute("INSERT INTO artist(id, name, norm_name) VALUES (1, 'Ann', 'ann')")
    for rid, title, n in ((1, "Blue", 4), (2, "Red", 3)):
        conn.execute("INSERT INTO release(id, artist_id, title, norm_title, type, num_tracks, cover) VALUES (?, 1, ?, ?, 'album', ?, 'x')",
                     (rid, title, title.lower(), n))
        for k in range(1, n + 1):
            rec = rid * 10 + k
            conn.execute("INSERT INTO recording(id, artist_id, title, norm_title) VALUES (?, 1, ?, ?)", (rec, f"{title} {k}", f"{title} {k}".lower()))
            conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, ?, ?)", (rid, rec, k, f"{title} {k}"))
    own(conn, 11)
    own(conn, 13, lossy=1)
    conn.commit()
    yield conn
    conn.close()


def own(conn, rec, lossy=0, at="-1 minutes"):
    path = f"Ann/{'Blue' if rec < 20 else 'Red'}/{rec}.flac"
    conn.execute("INSERT INTO file(path, artist_id, recording_id, source, lossy) VALUES (?, 1, ?, 'tidal', ?)", (path, rec, lossy))
    conn.execute("INSERT INTO event_log(at, kind, subject, message) VALUES (datetime('now', ?), 'fetch.placed', ?, ?)",
                 (at, path, f"Placed '{rec}' by Ann as FLAC"))


def job(conn, target, stage, state, error=None, start="-10 minutes", end="-0 minutes"):
    return conn.execute("INSERT INTO job(kind, target, stage, state, error, created_at, updated_at) VALUES ('fetch', ?, ?, ?, ?, "
                        "datetime('now', ?), datetime('now', ?))", (target, stage, state, error, start, end)).lastrowid


def begin(conn, at="-3 minutes", rid=1, title="Blue", peer="tapehiss"):
    conn.execute("INSERT INTO event_log(at, kind, subject, message, data_json) VALUES (datetime('now', ?), 'album.get', ?, ?, ?)",
                 (at, f"Ann/{title}", f"Get '{title}' by Ann from {peer}", f'{{"release_id": {rid}, "peer": "{peer}"}}'))


def test_a_running_download_lights_the_songs_that_are_in_the_ledger(led):
    begin(led)
    own(led, 12)
    job(led, "Ann - Blue", "downloading 2/4 - 03 Blue.flac", "running")
    job(led, "Ann - Red (Tidal)", "waiting in line (#1)", "queued")
    out = feed.activity(led)
    run, wait = out["items"]                             # its own placed songs are not a second, finished album
    assert (run["st"], run["phase"], run["done"], run["total"], run["peer"]) == ("run", "in", 2, 4, "tapehiss")
    assert run["have"] == "aacb" and run["songs"][1] == "Blue 2" and run["release"] == 1
    assert 235 <= run["eta"] <= 245                      # one song took two minutes, and two are to go
    assert (wait["title"], wait["st"], wait["have"], wait["can_cancel"], out["waiting"]) == ("Red", "wait", "bbb", True, 1)


@pytest.mark.parametrize("stage, phase, done", [
    ("starting", "starting", None), ("copy 1 refused, trying another source (peer 2 of 3)", "looking", None),
    ("peer 2: downloading 1/11 - x.flac", "in", 1), ("downloading 3/12 from Tidal", "in", 3), ("cancelling...", "stopping", None),
    ("waiting for the scheduled fetch to finish", "waiting", None), ("album 2/9: Blue (3 of 14 tracks)", "in", 2), ("verify", "checking", None)])
def test_stages_in_plain_phases(led, stage, phase, done):
    job(led, "Ann - Blue", stage, "running")
    it = feed.activity(led)["items"][0]
    assert (it["phase"], it["done"]) == (phase, done)


def test_the_list_does_not_read_a_peer_number_as_progress():
    assert data._STAGE_COUNT.search("copy 1 refused, trying another source (peer 2 of 3)") is None
    assert data._STAGE_COUNT.search("peer 2: downloading 1/11 - x.flac").groups() == ("1", "11")


def test_finished_downloads_and_what_the_scheduled_fetch_placed(led):
    own(led, 21, at="-2 days")
    job(led, "Ann - Blue", "done, but 2 of 4 file(s) are still missing", "done", start="-5 minutes")
    items = feed.activity(led)["items"]
    assert [(i["title"], i["job"] > 0, i["left"], i["have"]) for i in items] == [("Blue", True, 2, "abcb"), ("Red", False, 0, "abb")]
    assert items[1]["folder"] == "Ann/Red"


def test_a_failure_goes_away_when_the_album_was_asked_for_again(led):
    job(led, "Ann - Red", "failed", "failed", "nothing usable", end="-9 minutes")
    assert [i["error"] for i in feed.activity(led)["items"] if i["st"] == "fail"] == ["nothing usable"]
    job(led, "Ann - Red", "starting", "running")
    assert not [i for i in feed.activity(led)["items"] if i["st"] == "fail"]


def test_a_name_only_means_a_release_with_that_very_title(led):
    job(led, "Ann - Blu", "done", "done")
    job(led, "Ann - discography (12 albums, 140 tracks)", "waiting in line", "queued")
    items = {i["title"]: i for i in feed.activity(led)["items"]}
    assert items["Blu"]["release"] == 0 and items["Blu"]["songs"] == []
    d = items["Discography"]
    assert (d["note"], d["artist_id"], d["art"], d["release"]) == ("12 albums, 140 tracks", 1, 2, 0)


def test_what_happened(led):
    begin(led)
    led.execute("INSERT INTO event_log(at, kind, subject, message) VALUES (datetime('now', '-2 minutes'), 'fetch.placed', 'Bo/X/1.flac', 'Placed ''X'' by Bo')")
    n = job(led, "Ann - Blue", "failed", "failed", "stopped early")
    lines = [e["message"] for e in feed.log(led, job=n)]
    assert lines[0] == "You asked for it." and lines[-1] == "It stopped: stopped early." and any("tapehiss" in m for m in lines)
    assert not any("Bo" in m for m in lines)
    assert len(feed.log(led, folder="Ann/Blue")) == 2 and feed.log(led, folder="Ann/Blu") == [] and feed.log(led, job=999) == [] == feed.log(None)


def test_the_page_its_data_and_the_plain_list(led, tmp_path):
    job(led, "Ann - </script><b>", "starting", "running")
    led.commit()
    cl = TestClient(create_app(str(tmp_path / "c.db")))
    page = cl.get("/activity").text
    assert "data-flaps" in page and "</script><b>" not in page and "/activity?view=list" in page
    plain = cl.get("/activity?view=list").text
    assert "Show the wall" in plain and "<h2>History</h2>" in plain and "data-flaps" not in plain
    r = cl.get("/api/activity")
    assert r.json()["items"][0]["artist"] == "Ann" and r.json()["card"] is None
    assert cl.get("/api/activity", headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert cl.get("/api/activity/log?folder=Ann/Blue").json()[0]["message"].startswith("Placed")
    assert cl.post("/api/activity").status_code == 405
    none = TestClient(create_app(str(tmp_path / "nope.db")))
    assert none.get("/api/activity").json() == {"items": [], "waiting": 0, "card": None} and none.get("/activity").status_code == 200


def test_the_card_is_on_the_wall_while_it_is_in(led):
    from cadence.card import session
    led.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES ('u', 'HIBY', 128000000000, datetime('now'))")
    led.execute("INSERT INTO card_session(card_uuid, state, free, progress_done, progress_total, progress_bytes, progress_bytes_total, progress_at) "
                "VALUES ('u', 'copying', 5000000000, 5, 20, 100, 400, datetime('now'))")
    assert session.current(led)["plugged"]
    card = feed.activity(led)["card"]
    assert (card["state"], card["label"], card["pct"], card["done"], card["total"], card["albums"]) == ("copying", "HIBY", 25, 5, 20, [])
