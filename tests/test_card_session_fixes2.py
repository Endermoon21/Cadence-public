"""Second round of review fixes on the Cadence side of the plug-in-first card sync: a long build is not given up on while it
makes progress, and the album-name allowlist keeps the invisible marks that real names carry. Fakes only."""
import json
import time

import pytest

from cadence.card import session
from cadence.inbox import server
from cadence.ledger import db
from tests.test_card_session import UUID, ledger, plug, site, _until  # noqa: F401  (fixtures)


# ---- 8. progress of the build keeps its 'requested' session alive ----

def _build_while_polling(site, ledger, monkeypatch, builder, seconds):
    """Press Sync with `builder`, then ask the way the Mac helper does for `seconds`; the answers asked for are returned."""
    s, base, gate, built, inbox = site
    monkeypatch.setattr(session, "REQUESTED_S", 2)  # (2 hours in real life)
    monkeypatch.setattr(server, "CARD_TOUCH_S", 0.1)  # (30 s in real life)
    inbox.card_builder = builder
    plug()
    assert s.post(f"{base}/card/sync", json={}).status_code == 202
    conn = db.connect(ledger)
    answers, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        answers.append(session.poll(conn, UUID))
        if answers[-1] != "wait":
            break
        time.sleep(0.2)
    return conn, answers


def test_a_long_build_that_keeps_reporting_is_not_failed_by_poll(site, ledger, monkeypatch):
    s, base, gate, built, inbox = site

    def builder(conn, progress):  # a first build of a big library: far longer than REQUESTED_S, but always at work
        end = time.monotonic() + 4.5
        while time.monotonic() < end:
            progress("made", "Artist/Album/01.flac")
            time.sleep(0.05)
        return {"made": 1, "no_space": 0}
    conn, answers = _build_while_polling(site, ledger, monkeypatch, builder, 4.0)
    assert answers and set(answers) == {"wait"}, answers  # used to turn into 'stop' (state 'failed') after REQUESTED_S
    assert session.current(conn)["state"] == "requested"
    _until(lambda: session.current(conn)["state"] == "ready", 10)  # and its end still sets 'ready': the helper copies
    assert session.poll(conn, UUID) == "go"


def test_a_build_that_stops_reporting_is_still_failed_by_poll(site, ledger, monkeypatch):
    s, base, gate, built, inbox = site

    def builder(conn, progress):  # one sign of life, then hung
        progress("made", "Artist/Album/01.flac")
        gate.wait(8)
        return {"made": 1, "no_space": 0}
    conn, answers = _build_while_polling(site, ledger, monkeypatch, builder, 6.0)
    assert answers[-1] == "stop" and answers[0] == "wait", answers
    row = conn.execute("SELECT state, message FROM card_session").fetchone()
    assert row["state"] == "failed" and "never finished" in row["message"]


def test_touching_a_session_only_moves_updated_at_of_a_requested_one(ledger):
    plug()
    conn = db.connect(ledger)
    old = "datetime('now', '-1 hour')"
    for state in ("waiting", "ready", "copying", "done"):
        session.set_state(conn, UUID, state, "msg")
        conn.execute(f"UPDATE card_session SET updated_at = {old}")
        conn.commit()
        was = conn.execute("SELECT updated_at FROM card_session").fetchone()[0]   # read back: "an hour ago" moves when a second ticks over
        assert session.touch_requested(conn, UUID) is False
        assert conn.execute("SELECT updated_at FROM card_session").fetchone()[0] == was, state
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    conn.execute(f"UPDATE card_session SET updated_at = {old}, wait_until = datetime('now', '-5 minutes')")
    conn.commit()
    before = conn.execute("SELECT wait_until, message FROM card_session").fetchone()
    assert session.touch_requested(conn, UUID) is True
    row = conn.execute("SELECT state, message, wait_until, updated_at > datetime('now', '-1 minute') AS fresh "
                       "FROM card_session").fetchone()
    assert row["fresh"] == 1 and row["state"] == "requested"
    assert (row["wait_until"], row["message"]) == (before["wait_until"], before["message"])  # only the clock moves


def test_the_progress_refresh_is_throttled_and_never_breaks_the_build(site, ledger, monkeypatch):
    s, base, gate, built, inbox = site
    monkeypatch.setattr(server, "CARD_TOUCH_S", 30)
    touched = []
    monkeypatch.setattr(session, "touch_requested", lambda conn, uuid: touched.append(uuid) or True)

    def builder(conn, progress):
        for i in range(500):
            progress("made", f"A/B/{i}.flac")
        return {"made": 500, "no_space": 0}
    inbox.card_builder = builder
    plug()
    assert s.post(f"{base}/card/sync", json={}).status_code == 202
    conn = db.connect(ledger)
    _until(lambda: session.current(conn)["state"] == "ready")
    assert touched == []  # 500 progress calls inside one throttle period: not one write per file

    monkeypatch.setattr(server, "CARD_TOUCH_S", 0)

    def boom(conn, uuid):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(session, "touch_requested", boom)
    session.plugged(conn, UUID, "NO NAME", 1, 1, [])  # waiting again
    assert s.post(f"{base}/card/sync", json={}).status_code == 202
    _until(lambda: session.current(conn)["state"] == "ready")  # the build was not broken by the failed refresh
    assert inbox.card_build_status()["state"] == "done"


# ---- 9. invisible marks that real names carry ----

def _kept(name):
    return [a["path"] for a in session.parse_albums(json.dumps([{"path": name, "files": 1, "bytes": 1}]))]


@pytest.mark.parametrize("ch", ["‎", "‏", "​", "­", "‌", "‍"])
def test_the_four_harmless_marks_and_the_joiners_are_kept(ch):
    assert _kept(f"Artist/Al{ch}bum") == [f"Artist/Al{ch}bum"]
    assert _kept(f"Ar{ch}tist/Album") == [f"Ar{ch}tist/Album"]


@pytest.mark.parametrize("ch", ["‪", "‫", "‬", "‭", "‮", "⁦", "⁧", "⁨", "⁩",
                                "﻿", " ", " ", "\u0000", "\u0007", "\t", "\n", "\x7f", "\x85", "\ud800",
                                "⁠", " ⁢", "", "͸"])
def test_overrides_embeddings_isolates_controls_separators_bom_surrogates_stay_out(ch):
    # (a regression guard for the ones that were already refused; ⁠ word joiner, ⁢ invisible times, private use
    # and unassigned stay out as well: only the four marks above were added)
    assert _kept(f"Artist/Al{ch}bum") == []


def test_a_name_that_only_has_a_mark_is_still_a_name():
    assert _kept("‎Artist/Album‏") == ["‎Artist/Album‏"]
