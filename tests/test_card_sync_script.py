"""The Mac card helper reports the card to Cadence over ssh: run the real script under /bin/bash with a fake ssh."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "mac" / "cadence-card-sync.sh"
pytestmark = pytest.mark.skipif(not os.path.exists("/bin/bash") or shutil.which("rsync") is None,
                                reason="needs /bin/bash and rsync")
UUID = "1234-ABCD-5678"


def _opts(words):
    """The options of a recorded command: `--k=v` words and `--k v` pairs."""
    out, rest = {}, words[3:]
    while rest:
        k, eq, v = rest.pop(0).partition("=")
        out[k] = v if eq else rest.pop(0)
    return out


class Rig:
    def __init__(self, tmp: Path):
        self.tmp, self.home = tmp, tmp / "home"
        self.vols, self.src = tmp / "Volumes", tmp / "src"
        bin_dir = tmp / "bin"
        for d in (self.home, self.vols / "NO NAME", self.src / "Artist" / "Album", bin_dir):
            d.mkdir(parents=True)
        (self.vols / "NO NAME" / ".cadence-card").write_text(UUID + "\n")
        for n in (1, 2):
            (self.src / "Artist" / "Album" / f"0{n}.flac").write_bytes(b"x" * 10)
        (self.src / ".cadence-card.json").write_text(json.dumps({"Artist/Album/01.flac": {"size": 10},
                                                                 "Artist/Album/02.flac": {"size": 10}}))
        (self.home / ".config" / "cadence-card").mkdir(parents=True)
        (self.home / ".config" / "cadence-card" / "card-id").write_text(UUID + "\n")
        self.calls = tmp / "ssh-calls"
        self.config = tmp / "config"
        self.set_config()
        # a fake ssh that only records its arguments, and a silent osascript, so nothing real is contacted or shown
        (bin_dir / "ssh").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done >> "$FAKE_SSH_CALLS"\n'
                                     'echo "--" >> "$FAKE_SSH_CALLS"\nexit "${FAKE_SSH_RC:-0}"\n')
        (bin_dir / "osascript").write_text("#!/bin/sh\nexit 0\n")
        # a df that can be told what the card has free (FAKE_DF=small|odd|marker|kb with FAKE_DF_KB), else the real one
        (bin_dir / "df").write_text(
            '#!/bin/sh\ncase "${FAKE_DF:-}" in\n'
            '  small) echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; echo "x 100000 0 51200 0% /" ;;\n'
            '  odd) echo "Filesystem"; echo "garbage" ;;\n'
            '  marker) echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
            '          if [ -e "$FAKE_DF_MARK" ]; then echo "x 100000 0 51200 0% /"; else echo "x 99999999 0 99999999 0% /"; fi ;;\n'
            '  kb) echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; echo "x 99999999 0 $FAKE_DF_KB 0% /" ;;\n'
            '  *) exec /bin/df "$@" ;;\nesac\n')
        for f in ("ssh", "osascript", "df"):
            (bin_dir / f).chmod(0o755)
        self.path = os.pathsep.join([str(bin_dir), str(Path(sys.executable).parent), "/usr/bin", "/bin", "/usr/sbin",
                                     "/sbin", "/opt/homebrew/bin", "/usr/local/bin"])

    def set_config(self, extra="", src=None):
        # WAIT_MIN=0: these tests cover the copy itself; test_card_sync_wait.py covers the plug-in-first wait
        self.config.write_text(f'CARD_SRC="{src or str(self.src) + "/"}"\nCARD_HOST="root@fake-unraid"\nWAIT_MIN=0\n{extra}')

    def run(self, *args, ssh_rc=0, env_extra=None):
        env = {"PATH": self.path, "HOME": str(self.home), "CADENCE_VOLUMES": str(self.vols),
               "CADENCE_CARD_LOG": str(self.tmp / "card.log"), "CADENCE_CARD_CONFIG": str(self.config),
               "FAKE_SSH_CALLS": str(self.calls), "FAKE_SSH_RC": str(ssh_rc),
               # a pass that fails or loses the card looks once more after RERUN_SETTLE_S (5 s) and starts again; these tests
               # are about one pass, so that is off unless a test turns it on (see the rerun tests at the end)
               "CADENCE_CARD_RERUN": "1", **(env_extra or {})}
        return subprocess.run(["/bin/bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)

    def ssh_calls(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        calls, cur = [], []
        for line in self.calls.read_text().splitlines():
            if line == "--":
                calls.append(cur)
                cur = []
            else:
                cur.append(line)
        return calls

    @property
    def log(self) -> str:
        return (self.tmp / "card.log").read_text()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_real_pass_reports_the_card(rig):
    rig.set_config('CARD_DEST=""\n')
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert (rig.vols / "NO NAME" / "Artist" / "Album" / "02.flac").exists()
    (call,) = rig.ssh_calls()
    assert call[:-2] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10",
                         "-o", "ServerAliveCountMax=3"]
    assert call[-2] == "root@fake-unraid"
    remote = call[-1]
    assert "card seen" in remote and "NO\\ NAME" in remote  # the label with a space is quoted for the remote shell
    words = shlex.split(remote)
    assert words[0].endswith("cadence-job.sh") and words[1:3] == ["card", "seen"]
    opts = _opts(words)
    assert opts["--uuid"] == UUID and opts["--label"] == "NO NAME"
    assert opts["--capacity"].isdigit() and int(opts["--capacity"]) > 0 and opts["--free"].isdigit()
    assert int(opts["--free"]) <= int(opts["--capacity"])
    assert opts["--result"] == "ok" and opts["--copied"] == "2"
    assert opts["--removed"] == "0" and opts["--left"] == "0"


def test_a_failed_copy_is_reported_as_failed(rig):
    rig.set_config(src=str(rig.tmp / "no-such-source") + "/")
    assert rig.run().returncode == 0
    (call,) = rig.ssh_calls()
    words = shlex.split(call[-1])
    opts = _opts(words)
    assert opts["--result"] == "failed" and opts["--copied"] == "0"


def test_dry_run_and_report_off_make_no_call(rig):
    rig.set_config('CARD_DEST=""\n')
    assert rig.run("--dry-run").returncode == 0
    assert rig.ssh_calls() == []
    rig.set_config('CARD_DEST=""\nREPORT=0\n')
    assert rig.run().returncode == 0
    assert rig.ssh_calls() == []
    assert (rig.vols / "NO NAME" / "Artist" / "Album" / "01.flac").exists()


def test_a_failing_ssh_never_fails_the_sync(rig):
    rig.set_config('CARD_DEST=""\n')
    r = rig.run(ssh_rc=255)
    assert r.returncode == 0
    assert len(rig.ssh_calls()) == 1
    assert "could not report the card to Cadence" in rig.log
    assert (rig.vols / "NO NAME" / "Artist" / "Album" / "02.flac").exists()
    assert "Card synced" in rig.log


HOSTILE = ["NO NAME", "it's", "$(id)", "back`id`tick", "-backup", "café ☃", 'say "hi" \\ *', "two\nlines", "  padded  "]


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_volume_name_arrives_as_one_label_argument(rig, name):
    (rig.vols / "NO NAME").rename(rig.vols / name)
    assert rig.run().returncode == 0
    (call,) = rig.ssh_calls()
    # the remote shell re-parses the command; a stub that only prints its argv stands in for the job wrapper
    stub = rig.tmp / "stub.sh"
    stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done\n')
    stub.chmod(0o755)
    remote = call[-1].replace(shlex.split(call[-1])[0], str(stub), 1)
    out = subprocess.run(["/bin/bash", "-c", remote], capture_output=True, timeout=30).stdout
    argv = out.decode().split("\0")[:-1]
    assert argv[:2] == ["card", "seen"]
    assert f"--label={name}" in argv and sum(a.startswith("--label") for a in argv) == 1
    assert f"--uuid={UUID}" in argv


# ---- the Music/ destination, foreign files, free space, migrate, legacy list -------------------------------------

def set_source(rig, files, unlisted=(), ghosts=()):
    """Replace the fake source dir (and its state file) with `files`: {relative path: bytes}. `unlisted` files are in
    the source but not in the state; `ghosts` are in the state but not in the source."""
    shutil.rmtree(rig.src)
    rig.src.mkdir()
    for rel, data in files.items():
        f = rig.src / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    state = {rel: {"size": len(d)} for rel, d in files.items() if rel not in unlisted}
    state.update({rel: {"size": 10} for rel in ghosts})
    (rig.src / ".cadence-card.json").write_text(json.dumps(state))


def card(rig) -> Path:
    return rig.vols / "NO NAME"


def snapshot(root: Path) -> dict:
    return {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("*")) if f.is_file()}


def state_dir(rig) -> Path:
    return rig.home / ".config" / "cadence-card"


def last_state(rig) -> dict:
    return json.loads((state_dir(rig) / "state-last.json").read_text())


def test_the_default_destination_is_music_and_the_card_root_stays_clean(rig):
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").read_bytes() == b"x" * 10
    assert not (card(rig) / "Artist").exists()
    assert sorted(p.name for p in card(rig).iterdir()) == [".cadence-card", "Music"]
    assert "Music" in rig.log


@pytest.mark.parametrize("bad", ["../x", "/abs", "a/../b", "a\\b", "a//b", "./a"])
def test_a_bad_card_dest_does_nothing(rig, bad):
    before = snapshot(rig.vols)
    rig.set_config(f'CARD_DEST="{bad}"\n')
    r = rig.run()
    assert r.returncode == 0
    assert snapshot(rig.vols) == before and sorted(p.name for p in rig.vols.iterdir()) == ["NO NAME"]
    assert rig.ssh_calls() == []
    assert "CARD_DEST" in rig.log and "error" in rig.log
    assert not (state_dir(rig) / "state-last.json").exists()


def test_a_trailing_slash_in_card_dest_is_fine(rig):
    rig.set_config('CARD_DEST="Sub/Music/"\n')
    assert rig.run().returncode == 0
    assert (card(rig) / "Sub" / "Music" / "Artist" / "Album" / "01.flac").exists()


def test_a_file_of_yours_at_a_target_path_is_kept(rig):
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MY OWN FILE, A DIFFERENT SIZE")
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MY OWN FILE, A DIFFERENT SIZE"
    assert (mine.parent / "02.flac").read_bytes() == b"x" * 10
    assert "kept 1 file(s) that are already on the card and were not made by Cadence (yours)" in rig.log
    assert "Artist/Album/01.flac" in rig.log
    assert set(last_state(rig)) == {"Artist/Album/02.flac"}  # the kept file is not recorded as Cadence's


def test_a_file_cadence_made_earlier_is_updated(rig):
    set_source(rig, {"Artist/Album/01.flac": b"v1" * 5})
    assert rig.run().returncode == 0
    set_source(rig, {"Artist/Album/01.flac": b"version two"})
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / "Artist" / "Album" / "01.flac").read_bytes() == b"version two"
    assert "were not made by Cadence (yours)" not in rig.log


def test_a_kept_file_of_yours_is_never_removed_later(rig):
    set_source(rig, {"Artist/Album/01.flac": b"c" * 10, "Artist/Album/02.flac": b"d" * 10})
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"m" * 10)  # same size as Cadence's, so it would pass the size check if it were recorded
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"m" * 10
    set_source(rig, {"Other/Album/01.flac": b"e" * 10})  # the first album is no longer chosen
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"m" * 10
    assert not (mine.parent / "02.flac").exists()  # Cadence's own file did go
    assert rig.run("--prune-all").returncode == 0
    assert mine.read_bytes() == b"m" * 10


def test_a_name_with_spaces_stars_and_brackets_is_protected_exactly(rig):
    odd = "Artist/My Album/01 - a*b [x] \\ ?.flac"
    sibling = "Artist/My Album/01 - aZb x \\ Q.flac"  # what the unescaped pattern would also have matched
    trailing = "Artist/My Album/trailing space .flac "
    set_source(rig, {odd: b"new", sibling: b"new", trailing: b"new", "Artist/My Album/plain.flac": b"new"})
    folder = card(rig) / "Music" / "Artist" / "My Album"
    folder.mkdir(parents=True)
    (card(rig) / "Music" / odd).write_bytes(b"mine")
    (card(rig) / "Music" / trailing).write_bytes(b"mine")
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / odd).read_bytes() == b"mine"
    assert (card(rig) / "Music" / trailing).read_bytes() == b"mine"
    assert (card(rig) / "Music" / sibling).read_bytes() == b"new"
    assert (folder / "plain.flac").read_bytes() == b"new"
    assert "kept 2 file(s)" in rig.log


def test_the_free_space_check_refuses_and_reports_failed(rig):
    rig.set_config("RESERVE_MB=99999999\n")
    r = rig.run()
    assert r.returncode == 0
    assert not (card(rig) / "Music").exists()
    assert "more than free" in rig.log and "Card is too full for this copy" in rig.log
    assert not (state_dir(rig) / "state-last.json").exists()
    (call,) = rig.ssh_calls()
    opts = _opts(shlex.split(call[-1]))
    assert opts["--result"] == "failed" and opts["--copied"] == "0"
    assert opts["--removed"] == "0" and opts["--left"] == "0"


def test_the_free_space_check_passes_with_room(rig):
    rig.set_config("RESERVE_MB=1\n")
    assert rig.run().returncode == 0
    assert "more than free" not in rig.log and (card(rig) / "Music" / "Artist" / "Album" / "01.flac").exists()


def test_migrate_without_execute_changes_nothing(rig):
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MY OWN FILE")
    legacy = card(rig) / "Music" / "Old" / "Album" / "song.flac"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy!")
    before = snapshot(card(rig))
    r = rig.run("--migrate")
    assert r.returncode == 0, r.stderr
    assert snapshot(card(rig)) == before
    assert not (state_dir(rig) / "migrated.log").exists() and not (state_dir(rig) / "state-last.json").exists()
    assert rig.ssh_calls() == []
    assert "1 existing file(s) not made by Cadence would be replaced" in r.stdout
    assert "1 new file(s) would be added" in r.stdout
    assert "free-space check: would pass" in r.stdout
    assert "1 legacy file(s)" in r.stdout
    assert not (state_dir(rig) / "legacy-not-chosen.txt").exists()  # the report writes nothing but the lock


def test_migrate_reports_a_refusal_for_a_full_card(rig):
    rig.set_config("RESERVE_MB=99999999\n")
    r = rig.run("--migrate")
    assert "free-space check: would refuse" in r.stdout and not (card(rig) / "Music").exists()


def test_migrate_execute_replaces_logs_and_deletes_nothing(rig):
    music = card(rig) / "Music"
    mine = music / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MY OWN FILE")
    legacy = music / "Old" / "Album" / "song.flac"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy!")
    r = rig.run("--migrate", "--execute")
    assert r.returncode == 0, r.stderr
    assert mine.read_bytes() == b"x" * 10 and (mine.parent / "02.flac").exists()
    assert legacy.read_bytes() == b"legacy!"
    lines = (state_dir(rig) / "migrated.log").read_text().splitlines()
    assert len(lines) == 1
    stamp, verb, path, old, new = lines[0].split("\t")
    assert verb == "replaced" and path == "Artist/Album/01.flac" and (old, new) == ("11", "10") and stamp
    assert (state_dir(rig) / "legacy-not-chosen.txt").read_text() == "Old/Album/song.flac\t7\n"
    assert set(last_state(rig)) == {"Artist/Album/01.flac", "Artist/Album/02.flac"}  # now Cadence's
    assert opts_of(rig)["--legacy"] == "7"
    assert rig.run("--migrate", "--execute").returncode == 0  # nothing foreign any more: no new lines
    assert len((state_dir(rig) / "migrated.log").read_text().splitlines()) == 1


def test_migrate_never_removes_even_what_cadence_made(rig):
    assert rig.run().returncode == 0
    set_source(rig, {"Other/Album/01.flac": b"e" * 10})
    assert rig.run("--migrate", "--execute").returncode == 0
    assert (card(rig) / "Music" / "Artist" / "Album" / "01.flac").exists()


def test_execute_alone_is_refused(rig):
    r = rig.run("--execute")
    assert r.returncode == 2 and not (card(rig) / "Music").exists()


def opts_of(rig):
    (call,) = rig.ssh_calls()
    return _opts(shlex.split(call[-1]))


def test_the_report_carries_the_legacy_byte_count(rig):
    for name, size in (("a.flac", 5), ("b/c.flac", 11), (".hidden", 100), ("._junk", 100)):
        f = card(rig) / "Music" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"l" * size)
    assert rig.run().returncode == 0
    assert opts_of(rig)["--legacy"] == "16"
    assert "2 legacy file(s)" in rig.log and "not managed by Cadence" in rig.log
    assert (state_dir(rig) / "legacy-not-chosen.txt").read_text() == "a.flac\t5\nb/c.flac\t11\n"


def test_a_dry_run_writes_no_legacy_list_or_state(rig):
    assert rig.run("--dry-run").returncode == 0
    assert not (card(rig) / "Music").exists()
    assert not (state_dir(rig) / "legacy-not-chosen.txt").exists() and not (state_dir(rig) / "state-last.json").exists()


# ---- review fixes: stale state, what rsync really transfers, failed passes, removal before the check ----------------

def write_state(rig, entries, card_id=UUID, dest="Music", meta=True):
    (state_dir(rig) / "state-last.json").write_text(json.dumps(entries))
    if meta:
        (state_dir(rig) / "state-last.meta").write_text(f"{card_id}\n{dest}\n")


BOTH = {"Artist/Album/01.flac": {"size": 10}, "Artist/Album/02.flac": {"size": 10}}


def test_a_saved_state_without_a_matching_sidecar_is_ignored(rig):
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"m" * 10)
    other = card(rig) / "Music" / "Gone" / "song.flac"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"o" * 10)
    write_state(rig, {**BOTH, "Gone/song.flac": {"size": 10}}, meta=False)  # e.g. left by an old dry run
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"m" * 10 and other.read_bytes() == b"o" * 10  # kept, and not removed
    assert "state from an older version of this script: treating every file already on the card as yours" in rig.log
    assert "run --migrate to review, then --migrate --execute to let Cadence manage them" in rig.log
    assert "kept 1 file(s)" in rig.log
    assert (state_dir(rig) / "state-last.meta").read_text() == f"{UUID}\nMusic\n"
    assert set(last_state(rig)) == {"Artist/Album/02.flac"}


def test_a_sidecar_for_another_card_is_ignored(rig):
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"m" * 10)
    write_state(rig, BOTH, card_id="SOME-OTHER-CARD")
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"m" * 10


def test_a_matching_sidecar_is_believed(rig):
    assert rig.run().returncode == 0
    assert (state_dir(rig) / "state-last.meta").read_text() == f"{UUID}\nMusic\n"
    set_source(rig, {"Artist/Album/01.flac": b"version two", "Artist/Album/02.flac": b"y" * 10})
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / "Artist" / "Album" / "01.flac").read_bytes() == b"version two"


def test_init_forgets_the_saved_state(rig):
    other = rig.vols / "OTHER"
    other.mkdir()
    write_state(rig, BOTH)
    for name in ("no-longer-chosen.txt", "legacy-not-chosen.txt"):
        (state_dir(rig) / name).write_text("x\t1\n")
    (state_dir(rig) / "migrated.log").write_text("keep me\n")
    r = subprocess.run(["/bin/bash", str(SCRIPT), "--init", str(other)], capture_output=True, text=True, timeout=60,
                       env={"PATH": rig.path, "HOME": str(rig.home), "CADENCE_VOLUMES": str(rig.vols),
                            "CADENCE_CARD_LOG": str(rig.tmp / "card.log")})
    assert r.returncode == 0, r.stderr
    for name in ("state-last.json", "state-last.meta", "no-longer-chosen.txt", "legacy-not-chosen.txt"):
        assert not (state_dir(rig) / name).exists(), name
    assert (state_dir(rig) / "migrated.log").read_text() == "keep me\n"


def test_another_card_dest_ignores_the_state_of_the_first(rig):
    assert rig.run().returncode == 0  # into Music/
    mine = card(rig) / "Other" / "Artist" / "Album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"m" * 10)
    rig.set_config('CARD_DEST="Other"\n')
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"m" * 10
    assert (card(rig) / "Other" / "Artist" / "Album" / "02.flac").exists()
    assert (card(rig) / "Music" / "Artist" / "Album" / "01.flac").exists()  # the first folder is untouched
    assert (state_dir(rig) / "state-last.meta").read_text() == f"{UUID}\nOther\n"


def test_a_dry_run_never_creates_the_saved_state(rig):
    assert rig.run("--dry-run").returncode == 0
    assert not (state_dir(rig) / "state-last.json").exists() and not (state_dir(rig) / "state-last.meta").exists()


@pytest.mark.parametrize("name", ["03.flac", "Caf\u00e9 03.flac"])
def test_a_source_file_the_state_does_not_list_is_protected_too(rig, name):
    (rig.src / "Artist" / "Album" / name).write_bytes(b"new from the source")  # built after the state was last saved
    mine = card(rig) / "Music" / "Artist" / "Album" / name
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"mine")
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"mine"
    assert (mine.parent / "01.flac").exists()
    assert "kept 1 file(s)" in rig.log


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_a_file_of_yours_where_a_folder_is_needed_is_kept(rig, kind):
    music = card(rig) / "Music"
    music.mkdir()
    if kind == "file":
        (music / "Artist").write_bytes(b"i am a file, not a folder")
    else:
        (rig.tmp / "elsewhere").mkdir()
        (music / "Artist").symlink_to(rig.tmp / "elsewhere")
    assert rig.run().returncode == 0
    assert (music / "Artist").is_symlink() == (kind == "symlink") and not (music / "Artist").is_dir() == (kind == "file")
    if kind == "file":
        assert (music / "Artist").read_bytes() == b"i am a file, not a folder"
    assert list((rig.tmp / "elsewhere").glob("**/*")) == []  # nothing went through the link
    assert "yours is a file where Cadence needs a folder: Artist" in rig.log
    assert last_state(rig) == {}
    assert "Card synced" in rig.log


def test_migrate_does_not_turn_a_file_of_yours_into_a_folder(rig):
    music = card(rig) / "Music"
    music.mkdir()
    (music / "Artist").write_bytes(b"i am a file")
    r = rig.run("--migrate")
    assert "yours is a file where Cadence needs a folder: Artist" in r.stdout
    assert rig.run("--migrate", "--execute").returncode == 0
    assert (music / "Artist").read_bytes() == b"i am a file"


def test_a_failed_rsync_records_the_files_it_did_copy(rig):
    real = shutil.which("rsync")
    wrapper = rig.tmp / "rsync-wrapper"
    wrapper.write_text(f'#!/bin/bash\ncase " $* " in\n  *" --dry-run "*) exec {real} "$@" ;;\n  *--files-from*) ;;\n  *) exec {real} "$@" ;;\nesac\n'
                       'a=("$@"); k=${#a[@]}\n'
                       f'{real} "${{a[@]:0:k-2}}" --exclude 02.flac "${{a[@]:k-2}}"\nexit 23\n')
    wrapper.chmod(0o755)
    r = rig.run(env_extra={"CADENCE_RSYNC": str(wrapper)})
    assert r.returncode == 0
    album = card(rig) / "Music" / "Artist" / "Album"
    assert (album / "01.flac").exists() and not (album / "02.flac").exists()
    assert set(last_state(rig)) == {"Artist/Album/01.flac"}
    assert (state_dir(rig) / "state-last.meta").read_text() == f"{UUID}\nMusic\n"
    assert opts_of(rig)["--result"] == "failed"
    # the next pass treats the copied file as Cadence's: it is updated, not kept as yours
    set_source(rig, {"Artist/Album/01.flac": b"version two", "Artist/Album/02.flac": b"y" * 10})
    assert rig.run().returncode == 0
    assert (album / "01.flac").read_bytes() == b"version two" and (album / "02.flac").exists()
    assert "were not made by Cadence (yours)" not in rig.log


def two_passes_old_then_new(rig, env_extra, config=""):
    """Pass 1 puts Old/ on the card; the source then swaps it for Newer/ (a longer name, so the small state file differs in size too). Returns the second run's result."""
    set_source(rig, {"Old/Album/01.flac": b"o" * 10})
    assert rig.run().returncode == 0
    rig.calls.unlink()
    rig.set_config(config)
    set_source(rig, {"Newer/Album/01.flac": b"n" * 10})
    return rig.run(env_extra=env_extra)


def test_the_removal_runs_before_the_space_check_so_it_can_pass(rig):
    old = card(rig) / "Music" / "Old" / "Album" / "01.flac"
    env = {"FAKE_DF": "marker", "FAKE_DF_MARK": str(old)}  # 50 MiB free while the old file is there, plenty after
    r = two_passes_old_then_new(rig, env, "RESERVE_MB=1000\n")
    assert r.returncode == 0
    assert not old.exists() and (card(rig) / "Music" / "Newer" / "Album" / "01.flac").exists()
    assert "more than free" not in rig.log
    assert rig.log.rindex("removed\tOld/Album/01.flac") < rig.log.rindex("Newer/Album/01.flac")  # removal, then copy
    opts = opts_of(rig)
    assert opts["--result"] == "ok" and opts["--removed"] == "1"


def test_without_the_removal_the_same_pass_would_have_been_refused(rig):
    old = card(rig) / "Music" / "Old" / "Album" / "01.flac"
    env = {"FAKE_DF": "marker", "FAKE_DF_MARK": str(old)}
    r = two_passes_old_then_new(rig, env, "RESERVE_MB=1000\nPRUNE=0\n")
    assert r.returncode == 0
    assert old.exists() and not (card(rig) / "Music" / "Newer").exists()
    assert "more than free" in rig.log and opts_of(rig)["--result"] == "failed"


def test_a_refusal_after_a_removal_keeps_the_removal_and_says_so(rig):
    old = card(rig) / "Music" / "Old" / "Album" / "01.flac"
    r = two_passes_old_then_new(rig, {"FAKE_DF": "small"}, "RESERVE_MB=1000\n")
    assert r.returncode == 0
    assert not old.exists() and not (card(rig) / "Music" / "Newer").exists()
    assert "removed before this stay removed" in rig.log
    opts = opts_of(rig)
    assert opts["--result"] == "failed" and opts["--copied"] == "0" and opts["--removed"] == "1"


def test_a_file_left_instead_of_removed_is_not_legacy(rig):
    set_source(rig, {"Old/Album/01.flac": b"o" * 10})
    assert rig.run().returncode == 0
    old = card(rig) / "Music" / "Old" / "Album" / "01.flac"
    old.write_bytes(b"changed on the card, other size")  # no longer the size Cadence made it: left, not removed
    set_source(rig, {"Newer/Album/01.flac": b"n" * 10})
    rig.calls.unlink()
    assert rig.run().returncode == 0
    assert old.exists()
    assert opts_of(rig)["--legacy"] == "0" and opts_of(rig)["--left"] == "1"
    assert (state_dir(rig) / "legacy-not-chosen.txt").read_text() == ""


def test_unreadable_free_space_refuses_the_pass_and_is_reported_failed(rig):
    """Free space that cannot be read used to skip the check and copy anyway; now the pass refuses (fails closed)."""
    assert rig.run(env_extra={"FAKE_DF": "odd"}).returncode == 0
    assert "cannot read free space" in rig.log and "nothing removed or copied" in rig.log
    assert not (card(rig) / "Music").exists()
    assert opts_of(rig)["--result"] == "failed" and opts_of(rig)["--copied"] == "0"
    r = rig.run("--migrate", env_extra={"FAKE_DF": "odd"})  # the report only says it could not check
    assert "could not be done" in r.stdout and "MiB spare" not in r.stdout
    assert not (card(rig) / "Music").exists()


def test_unreadable_free_space_removes_nothing_either(rig):
    """The removal of no-longer-chosen files runs before the space check, so it must not run when the space is unknown."""
    old = card(rig) / "Music" / "Old" / "Album" / "01.flac"
    r = two_passes_old_then_new(rig, {"FAKE_DF": "odd"})
    assert r.returncode == 0
    assert old.exists() and not (card(rig) / "Music" / "Newer").exists()
    assert "cannot read free space" in rig.log and "removed\tOld/Album/01.flac" not in rig.log
    assert opts_of(rig)["--result"] == "failed" and opts_of(rig)["--removed"] == "0"
    assert set(last_state(rig)) == {"Old/Album/01.flac"}  # the saved state of the last good pass is untouched


def test_migrate_execute_with_unreadable_free_space_replaces_nothing(rig):
    mine = card(rig) / "Music" / "A" / "a.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"A/a.flac": b"1" * 10})
    assert rig.run("--migrate", "--execute", env_extra={"FAKE_DF": "odd"}).returncode == 0
    assert mine.read_bytes() == b"MINE" and not (state_dir(rig) / "migrated.log").exists()


# ---- second review: phantom entries, plan/copy race, changed files, unlisted files, bad state files, stale lock -----

def late_writer(rig, late_files):
    """A rsync wrapper that, just before the real copy (after the dry run planned it), makes the source grow."""
    real = shutil.which("rsync")
    wrapper = rig.tmp / "rsync-late"
    writes = "".join(f'printf %s {shlex.quote(data)} > "{rig.src}/{rel}"\n' for rel, data in late_files.items())
    wrapper.write_text('#!/bin/bash\ncase " $* " in\n  *" --dry-run "*) exec ' + real + ' "$@" ;;\n  *--files-from*) ;;\n'
                       '  *) exec ' + real + ' "$@" ;;\nesac\n' + writes + 'exec ' + real + ' "$@"\n')
    wrapper.chmod(0o755)
    return {"CADENCE_RSYNC": str(wrapper)}


def test_a_name_the_state_lists_but_the_source_lacks_is_never_recorded(rig):
    set_source(rig, {"A/real.flac": b"r" * 10}, ghosts=["A/ghost.flac"])
    assert rig.run().returncode == 0
    assert set(last_state(rig)) == {"A/real.flac"}
    # later the owner puts a file of their own there, and the source has one too
    mine = card(rig) / "Music" / "A" / "ghost.flac"
    mine.write_bytes(b"MINE, ten!")
    set_source(rig, {"A/real.flac": b"r" * 10, "A/ghost.flac": b"g" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE, ten!"
    assert "kept 1 file(s)" in rig.log


def test_an_entry_whose_file_is_gone_from_the_card_is_dropped(rig):
    set_source(rig, {"A/x.flac": b"x" * 10, "A/y.flac": b"y" * 10})
    assert rig.run().returncode == 0
    (card(rig) / "Music" / "A" / "x.flac").unlink()  # you deleted it, and the source no longer has it
    set_source(rig, {"A/y.flac": b"y" * 10}, ghosts=["A/x.flac"])
    assert rig.run().returncode == 0
    assert set(last_state(rig)) == {"A/y.flac"}


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads a mode-0 file, so it cannot be unreadable")
def test_one_unreadable_source_file_does_not_stop_the_others_or_get_recorded(rig):
    set_source(rig, {"A/a.flac": b"1" * 10, "A/b.flac": b"2" * 10, "A/c.flac": b"3" * 10})
    (rig.src / "A" / "b.flac").chmod(0)
    try:
        assert rig.run().returncode == 0
    finally:
        (rig.src / "A" / "b.flac").chmod(0o644)
    album = card(rig) / "Music" / "A"
    assert (album / "a.flac").exists() and (album / "c.flac").exists() and not (album / "b.flac").exists()
    assert "A/b.flac" not in last_state(rig) and "A/a.flac" in last_state(rig)
    # what could be planned was copied, but the pass is not reported as a success
    if sys.platform == "darwin":  # macOS's rsync opens files even in a dry run, so the plan is what notices the unreadable one
        assert "plan was incomplete (rsync exit 23); some source files could not be read" in rig.log
        assert "Card copied, but some files could not be read: see the log" in rig.log
    else:  # rsync 3.x on Linux plans it fine and only the real copy fails (exit 23): reported as a failed copy
        assert "Copy to the card failed" in rig.log
    assert "Card synced" not in rig.log
    opts = opts_of(rig)
    assert opts["--result"] == "failed" and opts["--copied"] == "2"


def test_a_failed_pass_does_not_record_a_name_that_was_never_copied(rig):
    set_source(rig, {"Artist/Album/01.flac": b"x" * 10, "Artist/Album/02.flac": b"x" * 10}, ghosts=["Artist/Album/09.flac"])
    real = shutil.which("rsync")
    wrapper = rig.tmp / "rsync-wrapper"
    wrapper.write_text(f'#!/bin/bash\ncase " $* " in\n  *" --dry-run "*) exec {real} "$@" ;;\n  *--files-from*) ;;\n'
                       f'  *) exec {real} "$@" ;;\nesac\na=("$@"); k=${{#a[@]}}\n'
                       f'{real} "${{a[@]:0:k-2}}" --exclude 02.flac "${{a[@]:k-2}}"\nexit 23\n')
    wrapper.chmod(0o755)
    assert rig.run(env_extra={"CADENCE_RSYNC": str(wrapper)}).returncode == 0
    assert opts_of(rig)["--result"] == "failed"
    assert set(last_state(rig)) == {"Artist/Album/01.flac"}


def test_a_file_that_appears_in_the_source_after_the_plan_cannot_overwrite_yours(rig):
    mine = card(rig) / "Music" / "A" / "late.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"OWNER-FILE")
    set_source(rig, {"A/a.flac": b"1" * 10})
    r = rig.run(env_extra=late_writer(rig, {"A/late.flac": "LATE-CADENCE", "A/late2.flac": "LATE-TWO"}))
    assert r.returncode == 0
    assert mine.read_bytes() == b"OWNER-FILE"
    assert (mine.parent / "a.flac").exists()
    assert not (mine.parent / "late2.flac").exists()  # not planned, so not copied this pass (the next one will)
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"OWNER-FILE" and (mine.parent / "late2.flac").read_bytes() == b"LATE-TWO"


def test_a_file_you_changed_on_the_card_is_kept_not_reverted(rig):
    set_source(rig, {"A/t.flac": b"C" * 10, "A/u.flac": b"U" * 10})
    assert rig.run().returncode == 0
    f = card(rig) / "Music" / "A" / "t.flac"
    f.write_bytes(b"OWNER RETAGGED, LONGER")
    assert rig.run().returncode == 0
    assert f.read_bytes() == b"OWNER RETAGGED, LONGER"
    assert "changed on the card, kept: A/t.flac" in rig.log
    assert set(last_state(rig)) == {"A/u.flac"}  # not recorded as Cadence's again
    assert rig.run().returncode == 0 and f.read_bytes() == b"OWNER RETAGGED, LONGER"
    set_source(rig, {"Elsewhere/x.flac": b"E" * 10})  # the album is dropped: still not removed
    assert rig.run().returncode == 0
    assert f.read_bytes() == b"OWNER RETAGGED, LONGER"
    set_source(rig, {"A/t.flac": b"C" * 10, "A/u.flac": b"U" * 10})


def test_migrate_execute_replaces_a_file_you_changed_and_takes_it_over(rig):
    set_source(rig, {"A/t.flac": b"C" * 10})
    assert rig.run().returncode == 0
    f = card(rig) / "Music" / "A" / "t.flac"
    f.write_bytes(b"OWNER RETAGGED, LONGER")
    r = rig.run("--migrate")
    assert f.read_bytes() == b"OWNER RETAGGED, LONGER" and "would be replaced" in r.stdout
    assert rig.run("--migrate", "--execute").returncode == 0
    assert f.read_bytes() == b"C" * 10
    assert "A/t.flac\t22\t10" in (state_dir(rig) / "migrated.log").read_text()
    assert set(last_state(rig)) == {"A/t.flac"}


def test_a_file_the_state_does_not_list_is_recorded_updated_and_not_removed(rig):
    set_source(rig, {"A/listed.flac": b"L" * 10, "A/unlisted.flac": b"U" * 10}, unlisted=["A/unlisted.flac"])
    assert rig.run().returncode == 0
    album = card(rig) / "Music" / "A"
    assert (album / "unlisted.flac").exists() and last_state(rig)["A/unlisted.flac"]["size"] == 10
    assert rig.run().returncode == 0  # the source still has it, the state still does not list it: it stays
    assert (album / "unlisted.flac").read_bytes() == b"U" * 10
    set_source(rig, {"A/listed.flac": b"M" * 12, "A/unlisted.flac": b"V" * 12}, unlisted=["A/unlisted.flac"])
    assert rig.run().returncode == 0
    assert (album / "unlisted.flac").read_bytes() == b"V" * 12 and (album / "listed.flac").read_bytes() == b"M" * 12
    assert "were not made by Cadence (yours)" not in rig.log
    set_source(rig, {"A/listed.flac": b"M" * 12, "A/unlisted.flac": b"V" * 12})  # the state catches up
    assert rig.run().returncode == 0
    assert last_state(rig)["A/unlisted.flac"] == {"size": 12}
    set_source(rig, {"B/other.flac": b"O" * 10})  # now it is listed once, dropping it removes it like any other
    assert rig.run().returncode == 0
    assert not (album / "unlisted.flac").exists()


def test_a_corrupt_saved_state_is_logged_and_everything_counts_as_yours(rig):
    assert rig.run().returncode == 0
    (state_dir(rig) / "state-last.json").write_text('{"Artist/Album/01.fl')
    mine = card(rig) / "Music" / "Artist" / "Album" / "01.flac"
    mine.write_bytes(b"mine, not 10")
    r = rig.run()
    assert r.returncode == 0 and "Traceback" not in r.stderr
    assert "state-last.json is unreadable" in rig.log
    assert "until it is deleted or --migrate --execute is run" in rig.log
    assert mine.read_bytes() == b"mine, not 10"
    assert json.loads((state_dir(rig) / "state-last.json").read_text()) is not None  # rewritten, readable again


def test_a_corrupt_fetched_state_fails_the_pass_cleanly(rig):
    (rig.src / ".cadence-card.json").write_text('{"Artist/Album/01.fl')
    r = rig.run()
    assert r.returncode == 0 and "Traceback" not in r.stderr
    assert "state-new.json" in rig.log and "unreadable" in rig.log
    assert not (card(rig) / "Music").exists()
    assert opts_of(rig)["--result"] == "failed"


def test_a_stale_lock_is_removed(rig):
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    lock = state_dir(rig) / "lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{dead.pid}\n")
    assert rig.run().returncode == 0
    assert "removing a stale lock" in rig.log
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").exists()
    assert not lock.exists()


def test_a_lock_from_the_older_script_without_a_pid_is_removed(rig):
    (state_dir(rig) / "lock").mkdir()
    assert rig.run().returncode == 0
    assert "removing a stale lock" in rig.log and (card(rig) / "Music" / "Artist").exists()


def fake_old_copy(rig):
    """A live process whose command line names this script, like a copy run by an older version of it."""
    script = rig.tmp / "cadence-card-sync.sh"
    script.write_text("sleep 30\n")
    return subprocess.Popen(["/bin/bash", str(script)])


def test_a_live_lock_stops_the_pass(rig):
    proc = fake_old_copy(rig)
    try:
        lock = state_dir(rig) / "lock"
        lock.mkdir()
        (lock / "pid").write_text(f"{proc.pid}\n")
        assert rig.run().returncode == 0
        assert f"another copy is running (pid {proc.pid})" in rig.log
        assert not (card(rig) / "Music").exists() and lock.exists()
    finally:
        proc.kill()
        proc.wait()


def test_a_lock_whose_pid_was_reused_by_another_program_is_stale(rig):
    """After a reboot the old pid can belong to anything: alive, but not this script, is not a running copy."""
    lock = state_dir(rig) / "lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n")  # alive, but it is pytest
    assert rig.run().returncode == 0
    assert "removing a stale lock" in rig.log and not lock.exists()
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").exists()


def test_a_held_kernel_lock_stops_the_pass_and_is_never_stale(rig):
    import fcntl
    (state_dir(rig) / "lock.pid").write_text("4242\n")
    with open(state_dir(rig) / "lock.flock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert rig.run().returncode == 0
    assert "another copy is running (pid 4242)" in rig.log
    assert not (card(rig) / "Music").exists()
    assert rig.run().returncode == 0  # released with the holder: the next launch runs
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").exists()


def test_a_killed_copy_leaves_no_lock_behind(rig):
    slow = rig.tmp / "rsync-slow"
    slow.write_text("#!/bin/bash\nexec sleep 30\n")
    slow.chmod(0o755)
    env = {"PATH": rig.path, "HOME": str(rig.home), "CADENCE_VOLUMES": str(rig.vols), "CADENCE_RSYNC": str(slow),
           "CADENCE_CARD_LOG": str(rig.tmp / "card.log"), "CADENCE_CARD_CONFIG": str(rig.config),
           "FAKE_SSH_CALLS": str(rig.calls)}
    p = subprocess.Popen(["/bin/bash", str(SCRIPT)], env=env, start_new_session=True)
    try:
        for _ in range(100):
            if (state_dir(rig) / "lock.pid").exists():
                break
            subprocess.run(["sleep", "0.05"])
    finally:
        os.killpg(p.pid, 9)  # like a power loss: no trap runs
        p.wait()
    assert rig.run().returncode == 0
    assert "another copy is running" not in rig.log
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").exists()


def test_two_launches_at_once_over_a_stale_lock_make_one_copy(rig):
    """Both see the same dead lock; only one may take over and copy."""
    real = shutil.which("rsync")
    slow = rig.tmp / "rsync-slow"
    slow.write_text("#!/bin/bash\nsleep 1\nexec " + real + ' "$@"\n')
    slow.chmod(0o755)
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    lock = state_dir(rig) / "lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{dead.pid}\n")
    env = {"PATH": rig.path, "HOME": str(rig.home), "CADENCE_VOLUMES": str(rig.vols), "CADENCE_RSYNC": str(slow),
           "CADENCE_CARD_LOG": str(rig.tmp / "card.log"), "CADENCE_CARD_CONFIG": str(rig.config),
           "FAKE_SSH_CALLS": str(rig.calls)}
    procs = [subprocess.Popen(["/bin/bash", str(SCRIPT)], env=env) for _ in range(3)]
    for p in procs:
        assert p.wait(timeout=60) == 0
    assert rig.log.count("card found at") == 1
    assert rig.log.count("another copy is running") == 2
    assert len(rig.ssh_calls()) == 1


@pytest.mark.parametrize("total, keep, refused", [(100, 51, False), (100, 1, True), (25, 1, False), (30, 1, True), (100, 0, True)])
def test_the_removal_guard_is_more_than_half_and_more_than_25_files(rig, total, keep, refused):
    files = {f"A/{i:03}.flac": b"x" * 10 for i in range(total)}
    set_source(rig, files)
    assert rig.run().returncode == 0
    kept = {k: v for k, v in sorted(files.items())[:keep]}
    set_source(rig, kept or {"Z/z.flac": b"z" * 10}) if keep else (rig.src / ".cadence-card.json").write_text("{}")
    assert rig.run().returncode == 0
    left = len(list((card(rig) / "Music" / "A").glob("*.flac")))
    assert ("refused" in rig.log) == refused
    assert left == (total if refused else keep)


def test_the_header_states_the_removal_guard_exactly():
    assert "more than half and more than 25 files" in SCRIPT.read_text()


# ---- third review: sizes come from the card, folders where files are needed, untrusted entries -----------------------

def test_a_file_that_could_not_be_replaced_keeps_its_old_entry_and_is_updated_later(rig):
    set_source(rig, {"A/a.flac": b"V1" * 5, "B/b.flac": b"V1" * 5})
    assert rig.run().returncode == 0
    set_source(rig, {"A/a.flac": b"V2" * 20, "B/b.flac": b"V2" * 20})
    real = shutil.which("rsync")
    wrapper = rig.tmp / "rsync-wrapper"  # the real copy replaces b.flac but a.flac stays as it was, then exit 23
    wrapper.write_text(f'#!/bin/bash\ncase " $* " in\n  *" --dry-run "*) exec {real} "$@" ;;\n  *--files-from*) ;;\n'
                       f'  *) exec {real} "$@" ;;\nesac\na=("$@"); k=${{#a[@]}}\n'
                       f'{real} "${{a[@]:0:k-2}}" --exclude a.flac "${{a[@]:k-2}}"\nexit 23\n')
    wrapper.chmod(0o755)
    assert rig.run(env_extra={"CADENCE_RSYNC": str(wrapper)}).returncode == 0
    folder = card(rig) / "Music" / "A"
    assert _opts(shlex.split(rig.ssh_calls()[-1][-1]))["--result"] == "failed"
    assert (folder / "a.flac").read_bytes() == b"V1" * 5
    assert last_state(rig)["A/a.flac"]["size"] == 10  # the old entry, not the server's 40
    assert last_state(rig)["B/b.flac"]["size"] == 40
    assert rig.run().returncode == 0
    assert (folder / "a.flac").read_bytes() == b"V2" * 20  # still Cadence's, so updated, not kept as changed
    assert "changed on the card, kept" not in rig.log


def test_the_recorded_size_is_the_cards_when_the_source_was_rebuilt_after_the_state(rig):
    set_source(rig, {"A/a.flac": b"V1" * 5})
    assert rig.run().returncode == 0
    (rig.src / "A" / "a.flac").write_bytes(b"R" * 25)  # rebuilt; the server's state file still says 10
    os.utime(rig.src / "A" / "a.flac", (2000000000, 2000000000))
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / "A" / "a.flac").read_bytes() == b"R" * 25
    assert last_state(rig)["A/a.flac"]["size"] == 25
    (rig.src / "A" / "a.flac").write_bytes(b"S" * 30)  # the state catches up with a still newer build
    os.utime(rig.src / "A" / "a.flac", (2000000100, 2000000100))
    (rig.src / ".cadence-card.json").write_text(json.dumps({"A/a.flac": {"size": 30}}))
    assert rig.run().returncode == 0
    assert (card(rig) / "Music" / "A" / "a.flac").read_bytes() == b"S" * 30
    assert "changed on the card, kept" not in rig.log and last_state(rig)["A/a.flac"]["size"] == 30


def test_a_folder_of_yours_where_a_file_is_needed_is_kept_and_the_pass_is_ok(rig):
    album = card(rig) / "Music" / "A"
    (album / "b.flac").mkdir(parents=True)
    (album / "b.flac" / "song.mp3").write_bytes(b"OWNER")
    (album / "empty.flac").mkdir()
    set_source(rig, {"A/a.flac": b"1" * 10, "A/b.flac": b"2" * 10, "A/empty.flac": b"3" * 10, "A/z.flac": b"4" * 10})
    assert rig.run().returncode == 0
    assert (album / "b.flac" / "song.mp3").read_bytes() == b"OWNER" and (album / "empty.flac").is_dir()
    assert (album / "a.flac").is_file() and (album / "z.flac").is_file()
    assert "yours is a folder where Cadence needs a file: A/b.flac" in rig.log
    assert "yours is a folder where Cadence needs a file: A/empty.flac" in rig.log
    assert set(last_state(rig)) == {"A/a.flac", "A/z.flac"}
    assert opts_of(rig)["--result"] == "ok"


@pytest.mark.parametrize("entry", [{}, {"size": None}, {"size": "10"}, "oops", None])
def test_a_saved_entry_without_a_usable_size_means_the_file_is_yours(rig, entry):
    set_source(rig, {"A/a.flac": b"C" * 10})
    assert rig.run().returncode == 0
    write_state(rig, {"A/a.flac": entry})
    f = card(rig) / "Music" / "A" / "a.flac"
    f.write_bytes(b"OWNER RETAGGED, MUCH LONGER")
    set_source(rig, {"A/a.flac": b"N" * 14})
    r = rig.run()
    assert r.returncode == 0 and "Traceback" not in r.stderr
    assert f.read_bytes() == b"OWNER RETAGGED, MUCH LONGER"
    assert "kept 1 file(s)" in rig.log
    assert "A/a.flac" not in last_state(rig)


# ---- third review: the free-space check counts what rsync would really copy -----------------------------------------

def test_a_phantom_state_entry_does_not_make_a_small_copy_refuse(rig):
    """A state entry whose file the source lacks used to count in full: a 10^12-byte ghost refused a 10-byte copy."""
    set_source(rig, {"A/real.flac": b"r" * 10})
    (rig.src / ".cadence-card.json").write_text(json.dumps({"A/real.flac": {"size": 10},
                                                            "A/ghost.flac": {"size": 10 ** 12}}))
    rig.set_config("RESERVE_MB=1\n")
    assert rig.run().returncode == 0
    assert "more than free" not in rig.log
    assert (card(rig) / "Music" / "A" / "real.flac").read_bytes() == b"r" * 10
    assert opts_of(rig)["--result"] == "ok"


def test_a_source_file_the_state_does_not_list_counts_against_free_space(rig):
    """A file rsync would copy that the state does not list used to add nothing to the need."""
    set_source(rig, {"A/listed.flac": b"l" * 10, "A/big.flac": b"b" * 40 * 1024}, unlisted=["A/big.flac"])
    rig.set_config("RESERVE_MB=0\n")
    rig.run(env_extra={"FAKE_DF": "kb", "FAKE_DF_KB": "20"})  # 20 KiB free, the copy needs 40 KiB and 10 bytes
    assert "more than free" in rig.log and "Card is too full for this copy" in rig.log
    assert not (card(rig) / "Music").exists()
    assert opts_of(rig)["--result"] == "failed"


def test_the_need_is_the_growth_of_what_rsync_replaces_not_the_state_figure(rig):
    """A file Cadence made that grows: the need is the growth, from rsync's size, even when the state says less."""
    set_source(rig, {"A/a.flac": b"1" * 10})
    assert rig.run().returncode == 0
    set_source(rig, {"A/a.flac": b"2" * 30 * 1024})
    (rig.src / ".cadence-card.json").write_text(json.dumps({"A/a.flac": {"size": 10}}))  # an older state
    rig.set_config("RESERVE_MB=0\n")
    rig.run(env_extra={"FAKE_DF": "kb", "FAKE_DF_KB": "20"})
    assert "more than free" in rig.log
    assert (card(rig) / "Music" / "A" / "a.flac").read_bytes() == b"1" * 10


def old_rsync(rig):
    """A wrapper for an rsync that rejects --out-format (like a very old one): exit 1, then the real rsync otherwise."""
    wrapper = rig.tmp / "rsync-old"
    wrapper.write_text('#!/bin/bash\nfor a in "$@"; do case $a in --out-format*) echo "rsync: unknown option" >&2; '
                       'exit 1 ;; esac; done\nexec ' + shutil.which("rsync") + ' "$@"\n')
    wrapper.chmod(0o755)
    return {"CADENCE_RSYNC": str(wrapper)}


def test_an_rsync_that_cannot_list_sizes_falls_back_to_the_state_when_every_planned_file_is_listed(rig):
    set_source(rig, {"A/a.flac": b"1" * 10})
    assert rig.run(env_extra=old_rsync(rig)).returncode == 0
    assert "cannot list sizes in a dry run" in rig.log
    assert (card(rig) / "Music" / "A" / "a.flac").exists() and opts_of(rig)["--result"] == "ok"
    assert set(last_state(rig)) == {"A/a.flac"}


def test_a_fallback_rsync_still_checks_free_space_for_listed_files(rig):
    set_source(rig, {"A/big.flac": b"b" * 40 * 1024})
    rig.set_config("RESERVE_MB=0\n")
    rig.run(env_extra={**old_rsync(rig), "FAKE_DF": "kb", "FAKE_DF_KB": "20"})
    assert "more than free" in rig.log and not (card(rig) / "Music").exists()


def test_a_fallback_rsync_refuses_a_planned_file_the_state_does_not_list(rig):
    """The fallback only knew the state's sizes, so an unlisted 40 KiB file got into a card with 20 KiB free."""
    set_source(rig, {"A/listed.flac": b"l" * 10, "A/big.flac": b"b" * 40 * 1024}, unlisted=["A/big.flac"])
    rig.set_config("RESERVE_MB=0\n")
    rig.run(env_extra={**old_rsync(rig), "FAKE_DF": "kb", "FAKE_DF_KB": "20"})
    assert "cannot report sizes" in rig.log and "A/big.flac" in rig.log
    assert not (card(rig) / "Music").exists()  # nothing copied, not even the listed file
    assert opts_of(rig)["--result"] == "failed" and opts_of(rig)["--copied"] == "0"


def test_a_fallback_rsync_refuses_an_unlisted_file_even_when_there_is_room(rig):
    set_source(rig, {"A/big.flac": b"b" * 40 * 1024}, unlisted=["A/big.flac"])
    rig.run(env_extra=old_rsync(rig))  # the real free space of the test machine: plenty
    assert "cannot report sizes" in rig.log and not (card(rig) / "Music").exists()


def test_a_fallback_migrate_report_says_the_check_cannot_be_done(rig):
    set_source(rig, {"A/big.flac": b"b" * 40 * 1024}, unlisted=["A/big.flac"])
    r = rig.run("--migrate", env_extra=old_rsync(rig))
    assert "free-space check: could not be done" in r.stdout and "would pass" not in r.stdout


def test_a_migrate_report_counts_with_rsync_sizes(rig):
    mine = card(rig) / "Music" / "A" / "a.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"A/a.flac": b"1" * 10, "A/new.flac": b"2" * 10})
    r = rig.run("--migrate")
    assert r.returncode == 0
    assert "1 existing file(s) not made by Cadence would be replaced" in r.stdout
    assert "1 new file(s) would be added" in r.stdout
    assert mine.read_bytes() == b"MINE"


def test_a_new_state_of_the_same_size_and_time_is_still_fetched(rig):
    """The server's state is fetched afresh every pass, even when it has the size and mtime of the last one."""
    set_source(rig, {"A/x.flac": b"a" * 10})
    assert rig.run().returncode == 0
    stamp = (rig.src / ".cadence-card.json").stat().st_mtime
    set_source(rig, {"B/x.flac": b"b" * 10})  # a state file of exactly the same length
    os.utime(rig.src / ".cadence-card.json", (stamp, stamp))
    assert rig.run().returncode == 0
    assert set(last_state(rig)) == {"B/x.flac"}
    assert not (card(rig) / "Music" / "A" / "x.flac").exists()  # Cadence's, no longer chosen: removed
    assert (card(rig) / "Music" / "B" / "x.flac").read_bytes() == b"b" * 10


@pytest.mark.skipif(sys.platform == "darwin", reason="APFS refuses names that are not UTF-8")
def test_names_that_are_not_utf8_are_protected_copied_and_recorded(rig):
    raw_mine, raw_new = b"A/\xff mine.flac", b"A/\xfe new.flac"
    src, dst = os.fsencode(rig.src), os.fsencode(card(rig) / "Music")
    set_source(rig, {})
    os.makedirs(os.path.join(src, b"A"))
    for raw, data in ((raw_mine, b"S" * 10), (raw_new, b"N" * 10)):
        with open(os.path.join(src, raw), "wb") as f:
            f.write(data)
    state = {os.fsdecode(raw_mine): {"size": 10}, os.fsdecode(raw_new): {"size": 10}}
    (rig.src / ".cadence-card.json").write_text(json.dumps(state))
    os.makedirs(os.path.join(dst, b"A"))
    with open(os.path.join(dst, raw_mine), "wb") as f:
        f.write(b"MINE")
    assert rig.run().returncode == 0
    with open(os.path.join(dst, raw_mine), "rb") as f:
        assert f.read() == b"MINE"
    with open(os.path.join(dst, raw_new), "rb") as f:
        assert f.read() == b"N" * 10
    assert set(last_state(rig)) == {os.fsdecode(raw_new)}
    assert opts_of(rig)["--result"] == "ok"


# ---- fourth review: python3 that is present but broken ------------------------------------------------------------

def test_a_python3_that_cannot_run_is_not_reported_as_another_copy_running(rig):
    """The Xcode command-line-tools stub is on PATH but exits non-zero: the lock cannot be taken, and that is not a rival."""
    fake = rig.tmp / "bin" / "python3"
    fake.write_text("#!/bin/sh\necho 'xcode-select: note: no developer tools were found' >&2\nexit 1\n")
    fake.chmod(0o755)
    assert rig.run().returncode == 0
    assert "python3 is not usable" in rig.log and "cannot take the lock" in rig.log
    assert "another copy is running" not in rig.log
    assert not (card(rig) / "Music").exists()


def test_the_volume_is_never_recreated_when_the_card_vanishes_before_the_copy(rig):
    """With a df that still answers, only the mark and folder check stands between a pulled card and `mkdir -p`."""
    vol = card(rig)
    wrapper = rig.tmp / "rsync-pull"
    wrapper.write_text(f'#!/bin/bash\n{shutil.which("rsync")} "$@"; rc=$?\n'
                       f'case " $* " in *" --dry-run "*) rm -rf "{vol}" ;; esac\nexit $rc\n')  # the card is pulled after the plan
    wrapper.chmod(0o755)
    assert rig.run(env_extra={"CADENCE_RSYNC": str(wrapper), "FAKE_DF": "kb", "FAKE_DF_KB": "99999999"}).returncode == 0
    assert not vol.exists()
    assert opts_of(rig)["--result"] == "failed"


def test_a_failed_pass_starts_again_once_when_the_card_is_still_there(rig):
    """The card may have been pulled and put back while the pass ran (launchd does not start a job that is running)."""
    rig.set_config(src=str(rig.tmp / "no-such-source") + "/")
    r = rig.run(env_extra={"CADENCE_CARD_RERUN": "", "RERUN_SETTLE_S": "0"})
    assert r.returncode == 0
    assert "the card is mounted again" in rig.log
    assert len(rig.ssh_calls()) == 2                     # two passes, each reporting the failure; never a third
    assert rig.log.count("Copy to the card failed") == 2


def test_a_good_pass_is_not_run_twice(rig):
    assert rig.run(env_extra={"CADENCE_CARD_RERUN": "", "RERUN_SETTLE_S": "0"}).returncode == 0
    assert "the card is mounted again" not in rig.log and len(rig.ssh_calls()) == 1
