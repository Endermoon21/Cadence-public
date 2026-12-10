"""Second round of review fixes for deploy/mac/cadence-card-sync.sh: the data-loss window between the last mark check and
the prune, a failed `card wait` after the window, leading-zero numbers, noisy stdout, the retry flood, and the Cadence
side that ends a session whose card left during the copy. The real script under /bin/bash with fake ssh/rsync/grep."""
from __future__ import annotations

import os
import shutil
import time

import pytest

from cadence.ledger import db
from tests.test_card_session import ledger, plug, run  # noqa: F401  (fixtures)
from tests.test_card_session import UUID as LEDGER_UUID
from tests.test_card_sync_script import Rig, UUID, card, set_source
from tests.test_card_sync_wait import WaitRig, _waiting, finish, prime_then_replace_source, untouched, wrap_ssh
from cadence.card import session

pytestmark = pytest.mark.skipif(not os.path.exists("/bin/bash") or shutil.which("rsync") is None,
                                reason="needs /bin/bash and rsync")
MARK = ".cadence-card"


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.fixture
def wrig(tmp_path):
    return WaitRig(tmp_path)


def _rsync_wrapper(rig, swap_when: str, log) -> str:
    """An rsync that runs the real one, notes every call in `log`, and (after the call whose argument list matches the shell
    glob `swap_when`) puts another card's mark on the volume."""
    mark = card(rig) / MARK
    w = rig.tmp / "rsync-swap"
    w.write_text(f'#!/bin/bash\necho "$*" >> "{log}"\n{shutil.which("rsync")} "$@"; rc=$?\n'
                 f'case " $* " in {swap_when}) printf "OTHER-CARD\\n" > "{mark}" ;; esac\nexit $rc\n')
    w.chmod(0o755)
    return str(w)


def _primed(rig):
    """A first good pass: Artist/Album is Cadence's (a trusted state). The server then chooses something else, so a pass that
    goes on would remove Artist/Album and copy Newer/Album."""
    assert rig.run().returncode == 0
    old = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    assert old.exists()
    set_source(rig, {"Newer/Album/01.flac": b"n" * 10})
    return old


# ---- 1. the mark is checked again right before the prune, the plan and the copy ----

def test_a_card_swapped_during_the_state_fetch_is_not_pruned_or_copied_to(rig):
    old = _primed(rig)
    log = rig.tmp / "rsync-calls"
    w = _rsync_wrapper(rig, '*"/.cadence-card.json "*', log)  # the state fetch (not the plan's --exclude .cadence-card.json)
    rig.run(env_extra={"CADENCE_RSYNC": w})
    assert old.exists(), "pruned a file on a card that was swapped after the last mark check:\n" + rig.log[-900:]
    assert not (card(rig) / "Music" / "Newer").exists()
    assert "--dry-run" not in log.read_text()  # not even planned
    assert "nothing" in rig.log and "another card put in" in rig.log


def test_a_card_swapped_between_the_prune_and_the_plan_is_not_planned_or_copied_to(rig, tmp_path):
    """A grep that swaps the mark stands in for the moment right after the prune (the script counts its 'removed' lines)."""
    old = _primed(rig)
    mark = card(rig) / MARK
    g = rig.tmp / "bin" / "grep"
    g.write_text(f'#!/bin/sh\ncase "$*" in *"^removed"*) printf "OTHER-CARD\\n" > "{mark}" ;; esac\nexec /usr/bin/grep "$@"\n')
    g.chmod(0o755)
    log = rig.tmp / "rsync-calls"
    w = _rsync_wrapper(rig, "*NEVER-MATCHES*", log)
    rig.run(env_extra={"CADENCE_RSYNC": w})
    assert not old.exists()  # the prune ran while the card was still the marked one: that is allowed
    assert not (card(rig) / "Music" / "Newer").exists()
    assert "--dry-run" not in log.read_text(), "went on to plan against a card that was swapped"
    assert "card gone" in [" ".join(c[-1].split()[1:3]) for c in rig.ssh_calls()]  # the session must not stay 'copying'


def test_a_card_swapped_during_the_plan_is_not_copied_to(rig):
    # (a regression guard: the check right before the copy was already there)
    _primed(rig)
    log = rig.tmp / "rsync-calls"
    w = _rsync_wrapper(rig, "*--dry-run*", log)
    rig.run(env_extra={"CADENCE_RSYNC": w})
    assert not (card(rig) / "Music" / "Newer").exists()


# ---- 2. a failed `card wait` never starts the copy, not even after the window; only the server's `timeout` does ----

def _wait_for_log(w, *needles, timeout=20.0):
    """Block until the helper's log has one of the needles; the log is what the helper decided, not a guess after a sleep."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        text = (w.tmp / "card.log").read_text() if (w.tmp / "card.log").exists() else ""
        if any(n in text for n in needles):
            return text
        time.sleep(0.05)
    raise AssertionError(f"none of {needles} in the log:\n{text}")


def _artist(w):
    return w.vols / "NO NAME" / "Music" / "Artist"


def test_a_blip_after_the_window_does_not_copy_while_the_build_runs(wrig):
    """The wait window (30 min in real life) is over (wait_until is in the past) and the session is 'requested': a failed
    call cannot tell that from 'waiting', so it must not start a copy of a half-built source."""
    down = wrig.tmp / "down"
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) [ -e "{down}" ] && exit 255 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "requested", "preparing the files on the server")
    c.execute("UPDATE card_session SET wait_until = datetime('now', '-1 minute')")  # the window is over
    c.commit()
    c.close()
    down.write_text("")
    _wait_for_log(wrig, "no usable answer", "copying the saved ticks")
    time.sleep(1.0)  # many failed calls after the window (the retry sleep is 0 here)
    assert p.poll() is None and not _artist(wrig).exists(), "copied on a failed call:\n" + wrig.log
    assert "copying the saved ticks" not in wrig.log
    down.unlink()
    c = wrig.conn()
    session.set_state(c, UUID, "ready")  # the build finished: now it is a real go
    c.close()
    assert finish(p) == 0
    assert (_artist(wrig) / "Album" / "02.flac").exists() and "Sync to card was pressed; copying" in wrig.log


# ---- 6. a persistent error is not retried flat out for the whole wait ----

def _count_calls(w, snippet_when_failing: str):
    n = w.tmp / "wait-calls"
    wrap_ssh(w, f'case "$last" in *" card wait "*) echo x >> "{n}"; {snippet_when_failing} ;; esac')
    return n


def _count(n):
    return len(n.read_text().splitlines()) if n.exists() else 0


def test_a_server_error_is_given_up_on_after_twenty_calls_without_copying(wrig):
    n = _count_calls(wrig, "exit 1")
    t0 = time.monotonic()
    assert finish(wrig.start(CADENCE_WAIT_RETRY_S="0.02"), 60) == 0
    assert _count(n) == 20, _count(n)
    assert time.monotonic() - t0 >= 3.0  # the sleep grew by the base each time (0.02 * (1 + ... + 19) = 3.8 s), not flat
    assert not _artist(wrig).exists() and "copying the saved ticks" not in wrig.log
    assert "Cadence keeps answering with an error" in wrig.log and "exit 1" in wrig.log
    assert not any(c.startswith("card seen") for c in wrig.remote)


def test_the_retry_sleep_is_capped_at_a_minute():
    import subprocess
    from tests.test_card_sync_script import SCRIPT
    # the function is pure: pull it out of the script and run it
    src = SCRIPT.read_text()
    fn = src[src.index("retry_delay() {"):].split("\n}\n", 1)[0] + "\n}\n"
    out = subprocess.run(["/bin/bash", "-c", fn + 'retry_delay 5 1; retry_delay 5 4; retry_delay 5 40; retry_delay 0 9; retry_delay 0.2 3'],
                         capture_output=True, text=True).stdout.split()
    assert [float(x) for x in out] == [5, 20, 60, 0, 0.6]


def test_ssh_failing_to_connect_keeps_retrying_until_the_cap(wrig):
    # (a regression guard: the old script retried everything; this pins that 255 is exempt from the new give-up)
    n = _count_calls(wrig, "exit 255")
    assert finish(wrig.start(CADENCE_WAIT_MAX_S="2", CADENCE_WAIT_RETRY_S="0"), 60) == 0
    assert _count(n) >= 3  # asked again and again (how many times depends on the machine's speed)
    # not given up after 20 errors (ssh's own failure is the network, which comes back): the cap ended it, nothing copied
    assert "waited too long" in wrig.log and "keeps answering with an error" not in wrig.log
    assert not _artist(wrig).exists() and "card seen" not in wrig.remote[1:]


def test_a_good_answer_resets_the_failure_count(wrig):
    # (a regression guard: it passes on the old script, which never gave up; it pins the reset of the new counter)
    """15 failures, one real 'still waiting', 15 more, ...: 30 failures in all but never 20 in a row."""
    n = wrig.tmp / "wait-calls"
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) echo x >> "{n}"; [ $(( $(wc -l < "{n}") % 16 )) -ne 0 ] && exit 1 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    end = time.monotonic() + 30
    while _count(n) < 36 and time.monotonic() < end:
        assert p.poll() is None, wrig.log  # it did not give up
        time.sleep(0.05)
    assert _count(n) >= 36
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p, 30) == 0
    assert "keeps answering with an error" not in wrig.log
    assert (_artist(wrig) / "Album" / "02.flac").exists()


# ---- 5. the answer is the last non-empty line of stdout ----

def test_a_banner_line_before_the_answer_does_not_hide_go(wrig):
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "Welcome to Unraid"; echo; echo "  card: go  "; exit 0 ;; esac')
    assert finish(wrig.start(), 20) == 0
    assert "Sync to card was pressed; copying" in wrig.log
    assert (_artist(wrig) / "Album" / "02.flac").exists()


def test_a_banner_line_before_stop_does_not_hide_stop(wrig):
    prime_then_replace_source(wrig)
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "last login: today"; echo "stop"; exit 0 ;; esac')
    assert finish(wrig.start(), 20) == 0
    assert untouched(wrig) and "never finished" in wrig.log


@pytest.mark.parametrize("tail", ["card: go\nbye", "card: go\ncard: wait", "go\nsee you"])
def test_a_line_after_the_answer_makes_it_a_failed_call(wrig, tail):
    # (a regression guard: whole-answer matching already refused these; the last-line rule must keep refusing them)
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) printf \'%s\\n\' "' + tail.replace("\n", '" "') + '"; exit 0 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    log = _wait_for_log(wrig, "no usable answer", "Sync to card was pressed")
    assert "Sync to card was pressed" not in log and not _artist(wrig).exists()
    p.kill()
    p.wait()


def test_an_answer_that_only_starts_with_go_is_not_go(wrig):
    # (a regression guard: see above)
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "card: go and then some"; exit 0 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    log = _wait_for_log(wrig, "no usable answer", "Sync to card was pressed")
    assert "Sync to card was pressed" not in log and not _artist(wrig).exists()
    p.kill()
    p.wait()


# ---- 4. a number with a leading zero is a decimal number, not octal ----

@pytest.mark.parametrize("wm, minutes", [("08", 8), ("09", 9), ("030", 30), ("0010", 10)])
def test_wait_min_with_a_leading_zero_is_decimal(wrig, wm, minutes):
    wrig.set_config(f"WAIT_MIN={wm}\n")  # 08 and 09 used to be an arithmetic error, 030 silently 24 minutes
    p = wrig.start()
    try:
        cur = wrig.until(_waiting)
        assert minutes * 60 - 20 < cur["wait_left"] <= minutes * 60
        _wait_for_log(wrig, f"waiting up to {minutes} min")
    finally:
        p.kill()
        p.wait()
    assert "value too great" not in p.stderr.read()


def test_wait_max_min_with_a_leading_zero_is_decimal(wrig):
    wrig.set_config("WAIT_MIN=30\nWAIT_MAX_MIN=030\n")  # used to fall back to the 180 minute default
    p = wrig.start()
    try:
        wrig.until(_waiting)
        assert "at most 30 min in all" in _wait_for_log(wrig, "at most")
    finally:
        p.kill()
        p.wait()


def test_reserve_mb_with_a_leading_zero_is_decimal(rig):
    rig.set_config("RESERVE_MB=08\n")
    r = rig.run()
    assert r.returncode == 0 and "value too great" not in r.stderr
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").exists()
    # and eight MiB is what is kept spare: 9 MiB free is not enough for 20 bytes + 8 MiB... but 8 MiB + 1 is
    set_source(rig, {"B/x.flac": b"x" * 10})
    r = rig.run(env_extra={"FAKE_DF": "kb", "FAKE_DF_KB": str(8 * 1024 - 1)})
    assert not (card(rig) / "Music" / "B").exists() and "needs" in rig.log
    r = rig.run(env_extra={"FAKE_DF": "kb", "FAKE_DF_KB": str(9 * 1024)})
    assert (card(rig) / "Music" / "B" / "x.flac").exists()


# ---- 3. `card gone` after `go`: the session is 'copying', and a pulled or swapped card must end it ----

def test_card_gone_ends_a_copying_session(ledger):
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, LEDGER_UUID, "copying", "copying to the card")
    assert run(["card", "gone", f"--uuid={LEDGER_UUID}"]) == 0
    c = session.current(conn)
    assert c["state"] == "gone" and not c["plugged"] and "during the copy" in c["message"]


@pytest.mark.parametrize("state", ["waiting", "requested", "ready"])
def test_card_gone_still_ends_the_waiting_states(ledger, state):
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, LEDGER_UUID, state)
    assert run(["card", "gone", f"--uuid={LEDGER_UUID}"]) == 0
    c = session.current(conn)
    assert c["state"] == "gone" and "before it was synced" in c["message"]


@pytest.mark.parametrize("state", ["done", "failed"])
def test_card_gone_does_not_rewrite_a_finished_session(ledger, state):
    # (a regression guard: a late `card gone` must not undo the helper's own closing report)
    plug()
    conn = db.connect(ledger)
    session.set_state(conn, LEDGER_UUID, state, "the result")
    assert run(["card", "gone", f"--uuid={LEDGER_UUID}"]) == 0
    assert session.current(conn)["state"] == state


def test_a_card_pulled_right_after_go_ends_the_session_as_gone_not_copying(wrig):
    prime_then_replace_source(wrig)
    mark, real = wrig.vols / "NO NAME" / MARK, wrig.tmp / "bin" / "ssh-real"
    # the real `card wait` runs (it answers go and makes the session 'copying'); then the card is pulled
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) {real} "$@"; rc=$?; rm -f "{mark}"; exit $rc ;; esac')
    wrap_ssh_real = wrig.tmp / "bin" / "ssh"  # wrap_ssh moves the fake to ssh-real on its first call
    assert wrap_ssh_real.exists()
    p = wrig.start()
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p) == 0
    assert untouched(wrig)
    assert wrig.until(lambda c: session.current(c)["state"] == "gone"), "the page would say Copying for hours"
    assert "card seen" not in wrig.remote[1:]


def test_a_refusal_after_go_reports_failed_not_copying(wrig):
    """A go, then the helper refuses (the card is too full): the report is what ends 'copying'."""
    wrig.set_config("WAIT_MIN=30\nRESERVE_MB=0\n")
    p = wrig.start(FAKE_DF="kb", FAKE_DF_KB="0")
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p) == 0
    assert not _artist(wrig).exists()
    assert wrig.until(lambda c: session.current(c)["state"] == "failed")
