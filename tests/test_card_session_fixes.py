"""Review fixes for the plug-in-first card sync: a stuck 'requested', one odd folder name, the ordering gaps around a
failed or overlapping build, and a few smaller robustness holes. Fakes only (see test_card_session.py)."""
import json
import sqlite3
import threading
import time

import pytest
import requests

from cadence.card import page, session
from cadence.inbox.server import Inbox
from cadence.ledger import db
from tests.test_card import KEY
from tests.test_card_session import ON_CARD, UUID, _until, ledger, plug, run, site  # noqa: F401  (fixtures)


def _conn(ledger):
    return db.connect(ledger)


def _album(path, files=1, size=10):
    return {"path": path, "files": files, "bytes": size, "managed": 0}


# ---- 1. 'requested' has a way out ----

def test_a_restart_puts_a_requested_card_back_to_waiting(ledger):
    plug(wait=0)
    conn = _conn(ledger)
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    inbox = Inbox(lambda: db.connect(ledger), KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None)
    try:
        inbox.resume()  # what `cadence serve` runs at start: the build thread of the old server is gone
    finally:
        inbox.stop()
    c = session.current(conn)
    assert c["state"] == "waiting" and "server restarted" in c["message"] and "Press Sync to card again" in c["message"]
    assert c["wait_left"] > 1500  # the wait window starts again: the helper must not copy the saved ticks at once
    assert session.poll(conn, UUID) == "wait"


def test_a_restart_leaves_the_other_states_alone(ledger):
    plug()
    conn = _conn(ledger)
    session.set_state(conn, UUID, "copying", "copying to the card")
    inbox = Inbox(lambda: db.connect(ledger), KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None)
    try:
        inbox.resume()
    finally:
        inbox.stop()
    assert session.current(conn)["state"] == "copying"


def test_a_request_nobody_is_building_ends_as_failed(ledger):
    plug()
    conn = _conn(ledger)
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    assert session.poll(conn, UUID) == "wait"  # fresh: the build may be running
    conn.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")
    conn.commit()
    assert session.poll(conn, UUID) == "stop"  # not "none": "none" means copy the saved ticks, which a dead build must not
    row = conn.execute("SELECT state, message FROM card_session").fetchone()
    assert row["state"] == "failed" and "never finished" in row["message"]


@pytest.mark.parametrize("state, answer", [("waiting", "wait"), ("requested", "wait"), ("ready", "go"),
                                           ("copying", "none"), ("failed", "none"), ("gone", "none"),
                                           ("done", "none")])
def test_every_other_state_still_answers_what_it_did(ledger, state, answer):
    plug(wait=1800)
    conn = _conn(ledger)
    session.set_state(conn, UUID, state)
    assert session.poll(conn, UUID) == answer


def test_waiting_past_its_deadline_still_answers_timeout_and_no_session_none(ledger):
    plug(wait=0)
    conn = _conn(ledger)
    assert session.poll(conn, UUID) == "timeout"
    assert session.poll(conn, "NEVER-SEEN") == "none"


def test_an_overdue_waiting_card_is_not_a_stop(ledger):
    """Only 'requested' (a build that never finished) stops the helper; an old 'waiting' row is the plain timeout."""
    plug(wait=1800)
    conn = _conn(ledger)
    conn.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")
    conn.commit()
    assert session.poll(conn, UUID) == "wait"


def test_card_wait_prints_stop_for_a_build_that_never_finished_and_exits_zero(ledger, capsys):
    plug()
    conn = _conn(ledger)
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    conn.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")
    conn.commit()
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 0  # 0: not an alert in cadence-job.sh
    assert capsys.readouterr().out.strip().splitlines()[-1] == "card: stop"
    assert session.current(conn)["state"] == "failed"


# ---- 2. one odd folder name does not drop the flow ----

def test_a_bad_album_is_skipped_and_the_rest_kept(ledger, capsys):
    albums = [_album("Good/One"), _album("Mine/a\tb"), _album("Mine/Caf e"), _album("Mine/Fam‍ily"),
              _album("Mine/‮evil"), _album("Mine/line sep"), _album("Mine/lone\ud800"),
              _album("Long/" + "x" * 1100), _album("Up/../Out"), _album("Good/Two")]
    assert run(["card", "plugged", f"--uuid={UUID}", "--label=X", "--capacity", "1"], json.dumps(albums)) == 0
    assert "skipped 6 album folder(s)" in capsys.readouterr().err
    c = session.current(_conn(ledger))
    assert set(c["albums"]) == {"Good/One", "Mine/Caf e", "Mine/Fam‍ily", "Good/Two"}
    assert c["state"] == "waiting"


@pytest.mark.parametrize("bad", ["../etc", "A//B", "A/\u0007B", "/", "..", "A/../B", "A/B\t"])
def test_a_folder_that_is_not_a_plain_artist_album_path_is_skipped_never_stored(ledger, bad):
    assert run(["card", "plugged", f"--uuid={UUID}", "--label=X", "--capacity", "1"],
               json.dumps([_album(bad), _album("Ok/Fine")])) == 0
    assert list(session.current(_conn(ledger))["albums"]) == ["Ok/Fine"]


def test_skipped_albums_are_counted_and_the_good_ones_are_not_changed():
    skipped = []
    out = session.parse_albums(json.dumps([_album("A/B", 2, 5), _album("A/\tC"), _album("B/C/", 1, 1)]), skipped)
    assert [a["path"] for a in out] == ["A/B", "B/C"] and skipped == ["A/\tC"]
    assert session.parse_albums(json.dumps([_album("A/\tC")])) == []


def test_a_name_with_nbsp_and_a_zwj_emoji_sequence_is_kept_in_nfc():
    (a, b) = session.parse_albums(json.dumps([_album("Caf e/Résumé"),
                                              _album("Band/\U0001f468‍\U0001f469‍\U0001f467 Family")]))
    assert a["path"] == "Caf e/Résumé" and "‍" in b["path"]


# ---- 3a. a failed build keeps the owner's message and a fresh wait window ----

def test_a_failed_build_extends_the_wait_so_the_message_survives(site, ledger):
    s, base, gate, built, inbox = site
    plug(wait=0)  # the deadline has already passed

    def broken(conn, progress):
        raise RuntimeError("ffmpeg is needed to build the card copy")
    inbox.card_builder = broken
    assert s.post(f"{base}/card/sync", json={}).status_code == 202
    conn = _conn(ledger)
    c = _until(lambda: (c := session.current(conn))["state"] == "waiting" and c["message"] and c)
    assert "ffmpeg" in c["message"] and c["wait_left"] > 1500
    assert session.poll(conn, UUID) == "wait"  # not 'timeout': the stale ticks are not copied over the message
    assert "ffmpeg" in session.current(conn)["message"]


# ---- 3b. a Sync pressed while an old build runs is not claimed as started ----

def test_sync_during_an_old_build_says_so_and_does_not_claim_success(site, ledger):
    s, base, gate, built, inbox = site
    assert s.post(f"{base}/card/build", json={}).status_code == 202  # an older build, held open by the gate
    _until(lambda: built)
    plug()
    r = s.post(f"{base}/card/sync", json={})
    assert r.status_code == 409 and "still being prepared" in r.json()["error"]
    assert r.json().get("requested") is False
    assert session.current(_conn(ledger))["state"] == "waiting"  # nothing was requested


def test_the_page_only_treats_a_409_as_started_when_the_session_is_requested(site, ledger):
    s, base, gate, built, inbox = site
    plug()
    html = s.get(f"{base}/card").text
    assert "j.state==='running'" not in html and "j.requested" in html
    assert s.post(f"{base}/card/sync", json={}).status_code == 202  # now really requested and building
    r = s.post(f"{base}/card/sync", json={})  # a second press
    assert r.status_code == 409 and r.json()["requested"] is True


# ---- 3c. Sync cannot overwrite what the helper has moved on to ----

def test_sync_does_not_overwrite_a_copying_session(site, ledger, monkeypatch):
    s, base, gate, built, inbox = site
    plug()
    conn = _conn(ledger)
    session.set_state(conn, UUID, "copying", "copying to the card")
    monkeypatch.setattr(session, "waiting_card", lambda c: UUID)  # the helper moved on right after this check
    r = s.post(f"{base}/card/sync", json={})
    assert r.status_code == 409 and built == []
    assert session.current(conn)["state"] == "copying"
    assert inbox.card_build_status()["state"] == "idle"


# ---- 4. a connect failure or a thread that will not start ends the build and the session ----

def _job():
    return {"state": "running", "started": time.time(), "done": 0, "current": None, "summary": None, "error": None,
            "counts": None, "_sync": UUID}


def test_a_connect_failure_ends_the_build_and_resets_the_session(ledger):
    plug()
    conn = _conn(ledger)
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    calls = []

    def connect():
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("unable to open database file")
        return db.connect(ledger)
    inbox = Inbox(connect, KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None,
                  card_builder=lambda c, p: {"made": 1})
    try:
        job = _job()
        inbox.card_job = job
        inbox._card_work(job)
    finally:
        inbox.stop()
    assert job["state"] == "failed" and "unable to open" in job["error"]
    c = session.current(conn)
    assert c["state"] == "waiting" and "could not prepare" in c["message"]


def test_a_connect_that_keeps_failing_still_ends_the_job(ledger):
    plug()

    def connect():
        raise sqlite3.OperationalError("unable to open database file")
    inbox = Inbox(connect, KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None,
                  card_builder=lambda c, p: {"made": 1})
    try:
        job = _job()
        inbox.card_job = job
        inbox._card_work(job)
    finally:
        inbox.stop()
    assert job["state"] == "failed"


def test_a_build_thread_that_cannot_start_does_not_wedge_sync(site, ledger, monkeypatch):
    s, base, gate, built, inbox = site
    plug()
    real = threading.Thread.start

    def start(self):
        if self.name == "cadence-card-build":
            raise RuntimeError("can't start new thread")
        return real(self)
    monkeypatch.setattr(threading.Thread, "start", start)
    r = s.post(f"{base}/card/sync", json={})
    assert r.status_code == 503 and "can't start" in r.json()["error"]
    assert session.current(_conn(ledger))["state"] == "waiting"
    monkeypatch.setattr(threading.Thread, "start", real)
    assert s.post(f"{base}/card/sync", json={}).status_code == 202  # not blocked by a ghost 'running' job


def test_a_name_with_html_comment_or_script_cannot_break_out_of_the_inline_data(ledger):
    plug([_album("Evil/<!-- <script>alert(1)</script> -->"), _album("Ok/Fine")])
    html = page.render(_conn(ledger))
    data = html.split("let S=", 1)[1].split(",B=", 1)[0]
    assert "<" not in data and "<!--" not in data and "<script" not in data.lower()
    assert "\\u003c!-- \\u003cscript" in data  # still the same text once the browser parses the JSON
