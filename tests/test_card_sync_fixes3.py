"""Third review round, the Mac helper: a lost `stop` reply, text from the server in a notification and in the log, the
session left at 'ready' after a give-up, a blank line made of CR, and the check right after the wait.

The real script runs under /bin/bash with a fake ssh (tests/test_card_sync_wait.py); `card wait` is the real one where it
matters."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

import pytest

from cadence.card import session
from tests.test_card_sync_script import SCRIPT, UUID
from tests.test_card_sync_wait import (MARK, WaitRig, _waiting, finish, prime_then_replace_source, untouched,
                                       wrap_ssh)

pytestmark = pytest.mark.skipif(not os.path.exists("/bin/bash") or shutil.which("rsync") is None,
                                reason="needs /bin/bash and rsync")


@pytest.fixture
def wrig(tmp_path):
    return WaitRig(tmp_path)


def _artist(w):
    return w.vols / "NO NAME" / "Music" / "Artist"


def _function(name: str) -> str:
    """The text of one function of the script (one line, or up to its closing brace on a line of its own), to run alone."""
    src = SCRIPT.read_text()
    start = src.index(f"\n{name}() {{") + 1
    first = src[start:src.index("\n", start)]
    if first.rstrip().endswith("}"):
        return first + "\n"
    return src[start:src.index("\n}\n", start) + 3]


# ---- 1. a lost `stop` reply must not become a stale copy ----------------------------------------------------------

def test_a_lost_stop_reply_is_answered_stop_again_not_none(wrig):
    """The real `card wait` answers stop (the session becomes 'failed') but ssh drops that reply (exit 255). The helper asks
    again; the answer must be stop again, not none (= copy the saved ticks and prune). prime_then_replace_source makes a
    wrongly applied pass visible: it would remove Artist/Album and copy Other/Album."""
    prime_then_replace_source(wrig)
    flag, real = wrig.tmp / "dropped", wrig.tmp / "bin" / "ssh-real"
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) out=$({real} "$@" < /dev/null); rc=$?\n'
                   f'  case "$out" in *stop*) if [ ! -e "{flag}" ]; then touch "{flag}"; exit 255; fi ;; esac\n'
                   f'  printf "%s\\n" "$out"; exit $rc ;; esac')
    p = wrig.start(CADENCE_WAIT_MAX_S="600")
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "requested", "preparing the files on the server")
    c.execute("UPDATE card_session SET updated_at = datetime('now', '-3 hours')")  # the build thread is long gone
    c.commit()
    c.close()
    assert finish(p) == 0
    assert flag.exists()  # the first stop was really dropped
    assert untouched(wrig), "stale copy and prune after a lost stop:\n" + wrig.log
    assert "never finished" in wrig.log and "nothing was copied or removed" in wrig.log
    assert "Cadence has no session" not in wrig.log and "Sync to card was pressed" not in wrig.log
    assert "waited too long" not in wrig.log
    assert sum(1 for c in wrig.remote if c == "card wait") >= 2  # it did ask again
    assert "card seen" not in wrig.remote[1:] and "card albums" not in wrig.remote and "card gone" not in wrig.remote
    assert wrig.until(lambda c: session.current(c)["state"] == "failed")


# ---- 2. server text never reaches osascript unescaped -------------------------------------------------------------

def _applescript_string_ok(script: str) -> str:
    """The text of `display notification "..." with title "Cadence card"` read by AppleScript's rules (a backslash escapes
    the next character); fails when anything else is in the script, i.e. when the string was broken out of."""
    m = re.fullmatch(r'display notification "((?:[^"\\]|\\.)*)" with title "Cadence card"', script)
    assert m, f"not a single plain notification: {script!r}"
    return re.sub(r"\\(.)", r"\1", m.group(1))


HOSTILE = ['x\\" & (do shell script "touch {f}") & \\"', 'ends with a backslash\\', '\\\\" & (do shell script "touch {f}") & "',
           'two\nlines\r\x1b[2Jand an escape', '"quoted" and \\"already escaped\\"']


def _say_in_bash(text: str, tmp):
    rec = tmp / "osa-direct.txt"
    osa = tmp / "bin-say" / "osascript"
    osa.parent.mkdir(exist_ok=True)
    osa.write_text(f'#!/bin/sh\nprintf "%s\\n" "$2" >> "{rec}"\ncase "$1" in -e) ;; *) exit 9 ;; esac\n')
    osa.chmod(0o755)
    prog = ('LOG="$T/say.log"\n' + _function("log") + _function("say") + 'say "$MSG"\n')
    subprocess.run(["/bin/bash", "-c", prog], env={"PATH": f"{osa.parent}:/usr/bin:/bin", "T": str(tmp), "MSG": text},
                   check=True)
    return rec.read_text().splitlines()


@pytest.mark.parametrize("text", HOSTILE)
def test_say_escapes_backslash_and_quote_and_strips_control_characters(tmp_path, text):
    pwn = tmp_path / "PWN"
    lines = _say_in_bash(text.replace("{f}", str(pwn)), tmp_path)
    assert len(lines) == 1  # one argument on one line: no control characters survive
    shown = _applescript_string_ok(lines[0])
    assert shown == "".join(ch for ch in text.replace("{f}", str(pwn)) if ch >= " " and ch != "\x7f")
    assert not pwn.exists()


def test_server_text_is_not_fed_into_the_notification_at_all(wrig, tmp_path):
    """An answer of x\\" & (do shell script "touch FILE") & \\" (what a hostile or broken server could print) at the
    give-up after twenty errors: the notification has fixed wording, and nothing runs."""
    pwn = tmp_path / "PWN"
    rec = wrig.tmp / "osa.txt"
    osa = wrig.tmp / "bin" / "osascript"
    osa.write_text(f'#!/bin/sh\nprintf "%s\\n" "$2" >> "{rec}"\n')
    osa.chmod(0o755)
    payload = wrig.tmp / "payload"
    payload.write_text('x\\" & (do shell script "touch ' + str(pwn) + '") & \\"\n')
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) cat "{payload}"; exit 1 ;; esac')
    assert finish(wrig.start(CADENCE_WAIT_RETRY_S="0"), 60) == 0
    assert not pwn.exists()
    shown = [_applescript_string_ok(line) for line in rec.read_text().splitlines()]
    assert any("keeps answering with an error" in s for s in shown), shown  # the give-up was notified...
    assert not any("do shell script" in s or "touch" in s or "x\\" in s for s in shown), shown  # ...in fixed words
    assert not _artist(wrig).exists()


# ---- 3. a give-up after a hard error ends the server session ------------------------------------------------------

@pytest.mark.parametrize("state", ["ready", "requested", "waiting"])
def test_giving_up_on_a_hard_error_ends_the_session(wrig, state):
    gate = wrig.tmp / "gate"
    # ssh's own failure (255) until the test has set the state, then a plain error (exit 1) for ever
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) if [ -e "{gate}" ]; then exit 1; else exit 255; fi ;; esac')
    p = wrig.start(CADENCE_WAIT_RETRY_S="0")
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, state, "x")
    c.close()
    gate.write_text("")
    assert finish(p, 60) == 0
    assert "keeps answering with an error" in wrig.log and not _artist(wrig).exists()
    assert "card gone" in wrig.remote
    assert wrig.until(lambda c: session.current(c)["state"] == "gone")  # no longer 'ready' / 'requested' for hours
    assert "card seen" not in wrig.remote[1:]


def test_giving_up_at_the_cap_after_ssh_failures_tells_the_server_nothing(wrig):
    """ssh's own failure (255) and the cap: the server may be unreachable, so nothing extra is sent."""
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) exit 255 ;; esac')
    p = wrig.start(CADENCE_WAIT_MAX_S="1", CADENCE_WAIT_RETRY_S="0.05")
    wrig.until(_waiting)
    c = wrig.conn()
    session.set_state(c, UUID, "ready", "x")
    c.close()
    assert finish(p, 60) == 0
    assert "waited too long" in wrig.log and "card gone" not in wrig.remote
    assert wrig.until(lambda c: session.current(c)["state"] == "ready")


# ---- 4. an answer followed by a blank line made of CR / FF / VT ---------------------------------------------------

LAST_LINE = _function("trim") + _function("last_line")


def _last_line(text: str) -> str:
    return subprocess.run(["/bin/bash", "-c", LAST_LINE + 'last_line "$T"'], env={"PATH": "/usr/bin:/bin", "T": text},
                          capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize("text, want", [
    ("card: go\r\n\r\n", "card: go"), ("card: go\r\n", "card: go"), ("card: stop\r\n", "card: stop"),
    ("banner\r\n\r\ncard: go\r\n", "card: go"), ("card: go\n\f\n", "card: go"), ("card: go\n\v\n \t \r\n", "card: go"),
    ("card: go\r\r\n", "card: go"), ("\r\n\r\n", ""), ("", ""), ("a\nb\n\n", "b"), ("  card: wait  \n", "card: wait"),
])
def test_last_line_skips_lines_that_are_only_whitespace_of_any_kind(text, want):
    assert _last_line(text) == want


@pytest.mark.parametrize("printf_arg, copies", [
    (r"card: go\r\n\r\n", True), (r"Welcome\r\n\r\n\f\r\ncard: go\r\n\f\v\r\n", True), (r"card: stop\r\n", False)])
def test_crlf_answers_work_end_to_end(wrig, printf_arg, copies):
    prime_then_replace_source(wrig)
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) printf \'{printf_arg}\'; exit 0 ;; esac')
    assert finish(wrig.start(), 30) == 0
    if copies:
        assert "Sync to card was pressed; copying" in wrig.log
        assert (wrig.vols / "NO NAME" / "Music" / "Other" / "Album" / "01.flac").exists()
    else:
        assert untouched(wrig) and "never finished" in wrig.log


# ---- 5. server text cannot forge a line of the log ----------------------------------------------------------------

DATED = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (.*)")


def test_server_stderr_cannot_forge_helper_lines_in_the_log(wrig):
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) printf "\\n2026-11-04 10:00:00 Sync to card was pressed; copying\\n'
                   '\\033[2Jboom\\r\\n\\r\\n" >&2; head -c 1000 /dev/zero | tr "\\0" A >&2; echo >&2; exit 255 ;; esac')
    assert finish(wrig.start(CADENCE_WAIT_MAX_S="1", CADENCE_WAIT_RETRY_S="0.2"), 60) == 0
    log = wrig.log
    assert "\x1b" not in log and "\r" not in log
    forged = [ln for ln in log.splitlines() if "Sync to card was pressed" in ln]
    assert forged, log  # the diagnostic is kept, ...
    for ln in log.splitlines():
        m = DATED.fullmatch(ln)
        assert m, f"a log line that is not the helper's own timestamped line: {ln!r}"  # no line of server text stands alone
        assert not m.group(1).startswith("Sync to card was pressed"), ln  # ...and none can look like the helper's
    assert all(DATED.fullmatch(ln).group(1).startswith("ssh: ") for ln in forged)  # ... it is marked as ssh's
    assert max(len(ln) for ln in log.splitlines()) < 340  # capped (the helper's own lines are far shorter)
    assert "boom" in log  # the visible part is still there
    assert "waited too long" in log and not _artist(wrig).exists()


def test_a_server_answer_with_newlines_is_one_escaped_line_in_the_log(wrig):
    wrap_ssh(wrig, 'case "$last" in *" card plugged "*) printf "oops\\n2026-11-04 10:00:00 Sync to card was pressed; copying'
                   '\\n\\033[31mred\\n"; exit 1 ;; esac')
    assert finish(wrig.start(), 60) == 0
    log = wrig.log
    assert "\x1b" not in log
    line = next(ln for ln in log.splitlines() if "could not tell Cadence the card is plugged in" in ln)
    assert "oops" in line and "Sync to card was pressed" in line  # on the one line, inside the brackets
    assert not any(DATED.fullmatch(ln) and DATED.fullmatch(ln).group(1).startswith("Sync to card was pressed")
                   for ln in log.splitlines())
    assert "\n2026-11-04 10:00:00" not in log


def test_the_error_answer_in_the_wait_loop_is_one_escaped_line(wrig):
    wrap_ssh(wrig, 'case "$last" in *" card wait "*) printf "bad\\n2026-11-04 10:00:00 Sync to card was pressed; copying\\n\\033[0m";'
                   ' exit 1 ;; esac')
    assert finish(wrig.start(CADENCE_WAIT_RETRY_S="0"), 60) == 0
    log = wrig.log
    assert "\x1b" not in log and "Cadence keeps answering with an error" in log
    assert not any(DATED.fullmatch(ln) and DATED.fullmatch(ln).group(1).startswith("Sync to card was pressed")
                   for ln in log.splitlines())
    assert not _artist(wrig).exists()


# ---- 6. the check right after the wait ------------------------------------------------------------------------------

def test_a_card_swapped_just_as_go_arrives_is_caught_before_the_state_is_fetched(wrig):
    """The check after the wait (not the later ones, which would catch the same swap) is what keeps the helper from
    fetching the state and looking at the free space for a card that is not its own."""
    prime_then_replace_source(wrig)
    mark, rlog = wrig.vols / "NO NAME" / MARK, wrig.tmp / "rsync-calls"
    w = wrig.tmp / "rsync-log"
    w.write_text(f'#!/bin/bash\necho "$*" >> "{rlog}"\nexec {shutil.which("rsync")} "$@"\n')
    w.chmod(0o755)
    wrap_ssh(wrig, f'case "$last" in *" card wait "*) printf "SOME-OTHER-CARD\\n" > "{mark}"; echo "card: go"; exit 0 ;; esac')
    assert finish(wrig.start(CADENCE_RSYNC=str(w)), 30) == 0
    assert untouched(wrig) and "card gone" in wrig.remote
    assert "while waiting; nothing done" in wrig.log
    assert "while the state was being fetched" not in wrig.log
    assert not rlog.exists(), rlog.read_text()  # nothing was fetched or planned
