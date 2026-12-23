"""Plug in first, end to end: the real Mac helper under /bin/bash, with a fake ssh that runs the real `cadence card ...`
commands against a test ledger (instead of cadence-job.sh on Unraid). The test plays the FiiO page through the ledger."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cadence.card import session
from cadence.ledger import db
from tests.test_card_sync_script import SCRIPT, UUID, Rig, set_source

pytestmark = pytest.mark.skipif(not os.path.exists("/bin/bash") or shutil.which("rsync") is None,
                                reason="needs /bin/bash and rsync")
ROOT = Path(__file__).resolve().parent.parent

FAKE_SSH = """#!{py}
import os, shlex, subprocess, sys
words = shlex.split(sys.argv[-1])
with open(os.environ["FAKE_SSH_CALLS"], "a") as f:
    f.write(" ".join(words[1:3]) + "\\n")
if os.environ.get("FAKE_SSH_DOWN"):
    sys.exit(255)
sys.exit(subprocess.run([sys.executable, "-m", "cadence", *words[1:]], cwd=os.environ["FAKE_SSH_ROOT"]).returncode)
"""


class WaitRig(Rig):
    def __init__(self, tmp: Path):
        super().__init__(tmp)
        self.db = tmp / "ledger.db"
        c = db.connect(self.db)
        db.migrate(c)
        c.close()
        ssh = tmp / "bin" / "ssh"
        ssh.write_text(FAKE_SSH.format(py=sys.executable))
        ssh.chmod(0o755)
        mine = self.vols / "NO NAME" / "Music" / "Mine" / "Song"
        mine.mkdir(parents=True)
        (mine / "x.mp3").write_bytes(b"m" * 7)
        self.set_config("WAIT_MIN=30\n")

    def set_config(self, extra="", src=None):
        self.config.write_text(f'CARD_SRC="{src or str(self.src) + "/"}"\nCARD_HOST="root@fake-unraid"\n{extra}')

    def start(self, **env):
        e = {"PATH": self.path, "HOME": str(self.home), "CADENCE_VOLUMES": str(self.vols),
             "CADENCE_CARD_LOG": str(self.tmp / "card.log"), "CADENCE_CARD_CONFIG": str(self.config),
             "FAKE_SSH_CALLS": str(self.calls), "FAKE_SSH_ROOT": str(ROOT), "CADENCE_DB": str(self.db),
             "CADENCE_WAIT_POLL_S": "0.3", "CADENCE_WAIT_RETRY_S": "0",
             "CADENCE_CARD_RERUN": "1", **env}   # one pass: a failed one would otherwise start again after RERUN_SETTLE_S
        return subprocess.Popen(["/bin/bash", str(SCRIPT)], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)

    def conn(self):
        return db.connect(self.db)

    def until(self, fn, timeout=30.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            c = self.conn()
            try:
                if v := fn(c):
                    return v
            finally:
                c.close()
            time.sleep(0.05)
        raise AssertionError(f"timed out; log:\n{self.log if (self.tmp / 'card.log').exists() else ''}")

    @property
    def remote(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []


@pytest.fixture
def wrig(tmp_path):
    return WaitRig(tmp_path)


def _waiting(c):
    cur = session.current(c)
    return cur if cur and cur["state"] == "waiting" else None


def test_plug_in_shows_the_card_waits_for_sync_then_copies_and_reports(wrig):
    p = wrig.start()
    cur = wrig.until(_waiting)
    assert cur["label"] == "NO NAME" and cur["albums"] == {"Mine/Song": {"bytes": 7, "files": 1, "managed": False}}
    time.sleep(0.8)
    assert p.poll() is None  # still waiting: nothing copied before Sync to card
    assert not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    c = wrig.conn()
    session.set_state(c, UUID, "ready")  # what a good build after "Sync to card" does
    c.close()
    assert p.wait(30) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "02.flac").exists()
    assert (wrig.vols / "NO NAME" / "Music" / "Mine" / "Song" / "x.mp3").read_bytes() == b"m" * 7
    done = wrig.until(lambda c: (cur := session.current(c))["state"] == "done" and cur)
    assert done["albums"] == {"Artist/Album": {"bytes": 20, "files": 2, "managed": True},
                              "Mine/Song": {"bytes": 7, "files": 1, "managed": False}}
    assert wrig.remote[0] == "card plugged" and wrig.remote[-2:] == ["card seen", "card albums"]
    assert "Sync to card was pressed; copying" in wrig.log


def test_no_answer_in_time_copies_the_saved_ticks(wrig):
    p = wrig.start()
    wrig.until(_waiting)
    c = wrig.conn()
    c.execute("UPDATE card_session SET wait_until = datetime('now', '-1 minute')")
    c.commit()
    c.close()
    assert p.wait(30) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "01.flac").exists()
    assert "no answer from the card page in 30 min" in wrig.log


def test_removing_the_card_while_it_waits_does_nothing_and_says_so(wrig):
    p = wrig.start()
    wrig.until(_waiting)
    (wrig.vols / "NO NAME" / ".cadence-card").unlink()
    assert p.wait(30) == 0
    assert "removed before it was synced" in wrig.log
    assert not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    assert wrig.until(lambda c: session.current(c)["state"] == "gone")
    assert "card seen" not in wrig.remote


def test_an_unreachable_server_copies_at_once_as_before(wrig):
    p = wrig.start(FAKE_SSH_DOWN="1")
    assert p.wait(30) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "01.flac").exists()
    assert "could not tell Cadence the card is plugged in" in wrig.log
    assert wrig.remote[0] == "card plugged"


def test_wait_min_zero_skips_the_page(wrig):
    wrig.set_config("WAIT_MIN=0\n")
    assert wrig.start().wait(30) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "01.flac").exists()
    assert wrig.remote == ["card seen"]


def test_the_album_list_marks_cadences_files_from_the_trusted_state(wrig):
    wrig.set_config("WAIT_MIN=0\n")
    assert wrig.start().wait(30) == 0  # a first pass: Artist/Album is now Cadence's, in state-last.json
    wrig.set_config("WAIT_MIN=30\n")
    p = wrig.start()
    cur = wrig.until(_waiting)
    assert cur["albums"]["Artist/Album"]["managed"] and not cur["albums"]["Mine/Song"]["managed"]
    (wrig.vols / "NO NAME" / ".cadence-card").unlink()
    p.wait(30)


# ---- fourth review: the wait must not be ended by noise, a blip or another card, and must end ---------------------

MARK = ".cadence-card"


def wrap_ssh(w, snippet):
    """Put a shell snippet in front of the fake ssh. In it `$last` is the remote command; it may print and exit itself."""
    real, inner = w.tmp / "bin" / "ssh", w.tmp / "bin" / "ssh-real"
    if not inner.exists():
        shutil.move(real, inner)
    real.write_text(f'#!/bin/sh\nfor a in "$@"; do last=$a; done\n{snippet}\nexec {inner} "$@"\n')
    real.chmod(0o755)


def prime_then_replace_source(w):
    """A first good pass makes Artist/Album Cadence's (a trusted saved state); the server then chooses something else,
    so a pass that goes on would remove Artist/Album and copy Other/Album."""
    w.set_config("WAIT_MIN=0\n")
    assert w.start().wait(60) == 0
    assert (w.vols / "NO NAME" / "Music" / "Artist" / "Album" / "01.flac").exists()
    set_source(w, {"Other/Album/01.flac": b"o" * 10})
    w.set_config("WAIT_MIN=30\n")


def untouched(w):
    music = w.vols / "NO NAME" / "Music"
    return (music / "Artist" / "Album" / "01.flac").exists() and not (music / "Other").exists()


def finish(p, timeout=30):
    try:
        return p.wait(timeout)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_another_marked_card_swapped_in_while_it_waits_is_not_copied_to_or_pruned(wrig):
    prime_then_replace_source(wrig)
    p = wrig.start()
    wrig.until(_waiting)
    (wrig.vols / "NO NAME" / MARK).write_text("SOME-OTHER-CARD\n")  # another card, same volume name, an old mark
    time.sleep(1.0)
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p) == 0
    assert untouched(wrig)
    assert "card gone" in wrig.remote and "card seen" not in wrig.remote[1:]  # no report of a pass that did not run


def test_a_card_swapped_just_as_go_arrives_is_not_copied_to_or_pruned(wrig):
    prime_then_replace_source(wrig)
    mark = wrig.vols / "NO NAME" / MARK
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) printf "SOME-OTHER-CARD\\n" > "{mark}"; echo "card: go"; exit 0 ;; esac')
    assert finish(wrig.start()) == 0
    assert untouched(wrig)
    assert "card seen" not in wrig.remote[1:] and "card gone" in wrig.remote
    assert mark.read_text() == "SOME-OTHER-CARD\n"


def test_a_card_pulled_just_as_go_arrives_is_not_recreated_by_the_copy(wrig):
    vol = wrig.vols / "NO NAME"
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) rm -rf "{vol}"; echo "card: go"; exit 0 ;; esac')
    assert finish(wrig.start()) == 0
    assert not vol.exists()


def test_ssh_noise_on_stderr_with_go_in_it_does_not_end_the_wait(wrig):
    """OpenSSH warns "connection is not using a post-quantum key exchange algorithm": "algorithm" contains "go"."""
    wrap_ssh(wrig, 'echo "** WARNING: connection is not using a post-quantum key exchange algorithm." >&2')
    p = wrig.start()
    wrig.until(_waiting)
    time.sleep(1.0)
    assert p.poll() is None  # still waiting, nothing copied
    assert not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "02.flac").exists()
    assert "Sync to card was pressed; copying" in wrig.log
    assert "post-quantum" in wrig.log  # the diagnostic is kept, in the log


def test_ssh_noise_on_stderr_does_not_change_what_the_answer_is_called(wrig):
    """"card: none" (no session) with a warning that contains "go" was logged as "Sync to card was pressed"."""
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "** WARNING: not using a post-quantum key exchange algorithm." >&2; '
                   'echo "card: none"; exit 0 ;; esac')
    assert finish(wrig.start()) == 0
    assert "Cadence has no session for this card" in wrig.log and "Sync to card was pressed" not in wrig.log


def test_ssh_noise_on_stderr_with_timeout_in_it_does_not_end_the_wait(wrig):
    wrap_ssh(wrig, 'echo "warning: the connection timeout is long" >&2')
    p = wrig.start()
    wrig.until(_waiting)
    time.sleep(1.0)
    assert p.poll() is None
    p.kill()
    p.wait()


def test_an_answer_that_is_not_exactly_go_does_not_start_the_copy(wrig):
    """A stdout that merely contains go (a banner, a longer sentence) is not the answer."""
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "card: gone fishing, algorithm"; exit 0 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    end = time.monotonic() + 20  # what the helper decided (its log), not what is true after a sleep: a copy may take longer than that
    while time.monotonic() < end and not any(m in wrig.log for m in ("no usable answer", "Sync to card was pressed")):
        time.sleep(0.05)
    try:
        assert "no usable answer from Cadence while waiting" in wrig.log, wrig.log
        assert "Sync to card was pressed" not in wrig.log and "copying the saved ticks" not in wrig.log
        assert p.poll() is None and not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    finally:
        p.kill()
        p.wait()


def test_a_wifi_blip_while_waiting_does_not_start_the_copy(wrig):
    down = wrig.tmp / "wait-down"
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) [ -e "{down}" ] && exit 255 ;; esac')
    p = wrig.start()
    wrig.until(_waiting)
    down.write_text("")
    time.sleep(2.0)  # many failed `card wait` calls (the retry sleep is 0 here); three used to end the wait
    assert p.poll() is None
    assert not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    down.unlink()  # the network is back
    c = wrig.conn()
    session.set_state(c, UUID, "ready")
    c.close()
    assert finish(p) == 0
    assert (wrig.vols / "NO NAME" / "Music" / "Artist" / "Album" / "02.flac").exists()
    assert "lost touch" not in wrig.log


def test_a_network_that_stays_down_for_the_whole_cap_copies_nothing(wrig):
    """Changed in the second review round: a failed `card wait` cannot tell a 'waiting' session from a 'requested' one (a
    build still running), so after the window it no longer copies the saved ticks; only the server's `timeout` does. A
    network that never comes back ends at the cap, without a copy or a removal."""
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) exit 255 ;; esac')
    t0 = time.monotonic()
    assert finish(wrig.start(CADENCE_WAIT_MAX_S="3", CADENCE_WAIT_RETRY_S="0.2")) == 0
    # it kept trying until the cap, not for three tries (0.2 s apart). The script counts whole seconds (`date +%s`), so a 3 s cap
    # can end a little over 2 s after it began: that is what the test allows.
    assert time.monotonic() - t0 >= 2
    assert "waited too long" in wrig.log and "nothing was copied or removed" in wrig.log
    assert "copying the saved ticks" not in wrig.log
    assert not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    assert "card seen" not in wrig.remote[1:]


def test_a_session_stuck_at_requested_ends_the_wait_without_copying_or_pruning(wrig):
    """The server answers 'wait' for ever (a fresh 'requested' session whose build never ends), so only the cap can end it.
    The state matters: the wait window has run out, so a 'waiting' session would answer `timeout` and copy."""
    prime_then_replace_source(wrig)
    p = wrig.start(CADENCE_WAIT_MAX_S="2")
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "requested")  # the build never finishes (serve restarted)
    c.execute("UPDATE card_session SET wait_until = datetime('now', '-1 minute')")  # updated_at is fresh: not yet a 'stop'
    c.commit()
    c.close()
    assert finish(p) == 0  # it used to poll until the card was pulled
    assert untouched(wrig)
    assert "waited too long" in wrig.log and "nothing was copied or removed" in wrig.log
    assert "never finished" not in wrig.log and "copying the saved ticks" not in wrig.log  # the cap ended it, not the server
    assert "card seen" not in wrig.remote[1:]
    assert wrig.until(lambda c: session.current(c)["state"] == "requested")  # nobody moved the session on


def test_a_build_that_never_finished_stops_the_helper_without_copying_pruning_or_card_gone(wrig):
    """poll() says "stop" for a 'requested' session that is overdue: the helper must not take it for "none" (copy the
    saved ticks) nor for "gone" (the card was pulled). prime_then_replace_source makes a wrongly applied pass visible:
    it would remove Artist/Album and copy Other/Album."""
    prime_then_replace_source(wrig)
    p = wrig.start(CADENCE_WAIT_MAX_S="600")  # far longer than this test: only the server's `stop` can end it
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "requested", "preparing the files on the server")
    c.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")  # the build thread is long gone
    c.commit()
    c.close()
    assert finish(p) == 0  # the helper moved on from this card (like a removed card); nothing else was done
    assert untouched(wrig)
    assert "never finished" in wrig.log and "nothing was copied or removed" in wrig.log
    assert "waited too long" not in wrig.log  # the server's stop, not the cap
    assert "Plug the card in again to retry" in wrig.log
    assert "Cadence has no session" not in wrig.log and "Sync to card was pressed" not in wrig.log
    assert "card seen" not in wrig.remote[1:] and "card albums" not in wrig.remote and "card gone" not in wrig.remote
    assert wrig.until(lambda c: session.current(c)["state"] == "failed")


@pytest.mark.parametrize("answer", ["card: stop", "stop"])
def test_both_exact_forms_of_stop_end_the_pass_untouched(wrig, answer):
    prime_then_replace_source(wrig)
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) echo "{answer}"; exit 0 ;; esac')
    assert finish(wrig.start()) == 0
    assert untouched(wrig)
    assert "never finished" in wrig.log
    assert "card gone" not in wrig.remote and "card seen" not in wrig.remote[1:]


def test_an_answer_that_only_contains_stop_is_not_a_stop_nor_a_go(wrig):
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) echo "card: stop, but not really"; exit 0 ;; esac')
    p = wrig.start(CADENCE_WAIT_RETRY_S="0.2")  # (a flat-out retry would reach the 20-failure give-up within a second)
    wrig.until(_waiting)
    end = time.monotonic() + 20
    while time.monotonic() < end and not any(m in wrig.log for m in ("no usable answer", "Sync to card was pressed")):
        time.sleep(0.05)
    try:
        assert "no usable answer from Cadence while waiting" in wrig.log  # a failed call: asked again, nothing copied
        assert "Sync to card was pressed" not in wrig.log and "never finished" not in wrig.log
        assert p.poll() is None and not (wrig.vols / "NO NAME" / "Music" / "Artist").exists()
    finally:
        p.kill()
        p.wait()
