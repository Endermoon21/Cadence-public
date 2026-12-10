"""Third review round, server side: a `stop` must be repeatable. If the reply to `card wait` is lost (ssh drops, exit 255)
the helper asks again; a `none` the second time would make it copy the saved ticks, which is exactly what `stop` is there
to prevent. So a session that ended because its build never finished keeps answering `stop` until the card is plugged in
again; any other 'failed' session still answers `none`."""
from pathlib import Path

import pytest

from cadence.card import session
from cadence.ledger import db
from tests.test_card_session import UUID, ledger, plug, run  # noqa: F401  (fixtures)


def _stuck(conn):
    """A 'requested' session whose build thread is long gone (nothing refreshed it for 3 hours)."""
    session.set_state(conn, UUID, "requested", "preparing the files on the server")
    conn.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")
    conn.commit()


def test_stop_is_repeatable_for_the_same_stuck_session(ledger):
    plug()
    conn = db.connect(ledger)
    _stuck(conn)
    assert [session.poll(conn, UUID) for _ in range(4)] == ["stop"] * 4
    row = conn.execute("SELECT state FROM card_session").fetchone()
    assert row["state"] == "failed"  # still 'failed': no new state, no migration


def test_a_late_card_gone_does_not_turn_a_stop_into_a_none(ledger):
    plug()
    conn = db.connect(ledger)
    _stuck(conn)
    assert session.poll(conn, UUID) == "stop"
    assert run(["card", "gone", f"--uuid={UUID}"]) == 0
    assert session.poll(conn, UUID) == "stop"


def test_an_ordinary_failed_session_answers_none(ledger):
    plug()
    conn = db.connect(ledger)
    assert run(["card", "seen", f"--uuid={UUID}", "--label=NO NAME", "--capacity", "1", "--result", "failed",
                "--copied", "0", "--removed", "0", "--left", "0"]) == 0
    assert session.current(conn)["state"] == "failed"
    assert [session.poll(conn, UUID) for _ in range(3)] == ["none"] * 3


@pytest.mark.parametrize("message", [None, "", "the copy to the card failed; see the log on the Mac",
                                     "preparing the files on the server never finished.",
                                     "Preparing the files on the server never finished",
                                     "could not prepare the files: preparing the files on the server never finished"])
def test_only_the_exact_reserved_message_means_stop(ledger, message):
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, UUID, "failed", message)
    assert session.poll(conn, UUID) == "none"


@pytest.mark.parametrize("state", ["gone", "done", "copying"])
def test_the_reserved_message_on_another_state_is_not_a_stop(ledger, state):
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, UUID, state, session.STOPPED_MESSAGE)
    assert session.poll(conn, UUID) == "none"


def test_plugging_the_card_in_again_starts_a_new_session(ledger):
    plug()
    conn = db.connect(ledger)
    _stuck(conn)
    assert session.poll(conn, UUID) == "stop"
    assert session.poll(conn, UUID) == "stop"
    plug()  # a new `card plugged` resets the session (and its message)
    assert session.poll(conn, UUID) == "wait"
    row = conn.execute("SELECT state, message FROM card_session").fetchone()
    assert row["state"] == "waiting" and row["message"] is None


def test_the_reserved_message_has_no_other_source():
    """Nothing else in the package may write that text: it is what makes a session a 'stop'."""
    text = session.STOPPED_MESSAGE
    root = Path(__file__).resolve().parent.parent / "cadence"
    hits = [p.relative_to(root.parent).as_posix() for p in root.rglob("*.py") if text in p.read_text()]
    assert hits == ["cadence/card/session.py"], hits


def test_cli_wait_says_stop_every_time_for_a_stuck_session(ledger, capsys):
    plug()
    conn = db.connect(ledger)
    _stuck(conn)
    capsys.readouterr()
    for _ in range(3):
        assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 0
        assert capsys.readouterr().out.strip() == "card: stop"
    plug()
    assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 3
    assert capsys.readouterr().out.strip().endswith("card: wait")


def test_cli_wait_says_none_for_a_failed_copy(ledger, capsys):
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, UUID, "failed", "the copy to the card failed; see the log on the Mac")
    capsys.readouterr()
    for _ in range(2):
        assert run(["card", "wait", f"--uuid={UUID}", "--timeout", "0"]) == 0
        assert capsys.readouterr().out.strip() == "card: none"
