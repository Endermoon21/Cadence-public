"""The Mac card helper on a real exFAT filesystem (case-insensitive names), which a normal test run does not have.

Opt-in: set CADENCE_TEST_EXFAT to a writable folder on a mounted exFAT volume (on Linux, for example, `mkfs.exfat` an
image, `losetup -f --show` it and mount it with `mount.exfat-fuse`). Each test works in its own subfolder there.
Unicode normalisation is not covered: Linux's exFAT keeps NFC and NFD names apart, unlike macOS. Nor is writing one
file through two spellings: exfat-fuse gives each spelling its own inode and cache, macOS's driver does not.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

from tests.test_card_sync_script import UUID, Rig, last_state, set_source

EXFAT = os.environ.get("CADENCE_TEST_EXFAT")


def _case_insensitive(d: Path) -> bool:
    probe = d / f"Case-{uuid.uuid4().hex}"
    probe.write_text("x")
    try:
        return Path(str(probe).lower()).exists()
    finally:
        probe.unlink()


pytestmark = pytest.mark.skipif(not EXFAT or not Path(EXFAT).is_dir() or not _case_insensitive(Path(EXFAT)),
                                reason="needs CADENCE_TEST_EXFAT on a mounted case-insensitive volume")


@pytest.fixture
def rig(tmp_path, request):
    r = Rig(tmp_path)
    vols = Path(EXFAT) / f"{request.node.name[:40]}-{uuid.uuid4().hex[:8]}"
    (vols / "NO NAME").mkdir(parents=True)
    (vols / "NO NAME" / ".cadence-card").write_text(UUID + "\n")
    r.vols = vols
    r.set_config("RESERVE_MB=1\n")  # a test image is small
    return r


def card(rig) -> Path:
    return rig.vols / "NO NAME"


def test_a_file_of_yours_differing_only_in_case_is_kept(rig):
    mine = card(rig) / "Music" / "artist" / "album" / "01.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"Artist/Album/01.flac": b"c" * 10, "Artist/Album/02.flac": b"d" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"  # the same file as Music/Artist/Album/01.flac on exFAT
    assert (card(rig) / "Music" / "Artist" / "Album" / "02.flac").read_bytes() == b"d" * 10
    assert "kept 1 file(s)" in rig.log
    assert set(last_state(rig)) == {"Artist/Album/02.flac"}
    # and later passes never take it over or remove it
    set_source(rig, {"Artist/Album/02.flac": b"d" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"
    set_source(rig, {"Artist/Album/01.flac": b"e" * 10, "Artist/Album/02.flac": b"d" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"


def test_a_folder_of_yours_differing_only_in_case_is_shared_not_replaced(rig):
    mine = card(rig) / "Music" / "artist" / "album" / "09 - mine.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"Artist/Album/01.flac": b"c" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"
    names = {p.name for p in mine.parent.iterdir()}
    assert names == {"09 - mine.flac", "01.flac"}
    legacy = (rig.home / ".config" / "cadence-card" / "legacy-not-chosen.txt").read_text()
    assert legacy.count("09 - mine.flac") == 1 and "01.flac" not in legacy


def test_a_case_only_rename_in_the_source_ends_with_the_file_and_touches_nothing_of_yours(rig):
    mine = card(rig) / "Music" / "Other" / "x.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"Artist/Album/01.flac": b"c" * 10})
    assert rig.run().returncode == 0
    set_source(rig, {"ARTIST/Album/01.flac": b"c" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"
    found = [p for p in (card(rig) / "Music").rglob("01.flac")]
    assert len(found) == 1 and found[0].read_bytes() == b"c" * 10
    assert "ARTIST/Album/01.flac" in last_state(rig)


def test_two_source_names_that_fold_together_never_overwrite_each_other_silently(rig):
    """Two names exFAT cannot tell apart: whichever lands, the pass finishes and nothing of yours is touched."""
    mine = card(rig) / "Music" / "keep.flac"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MINE")
    set_source(rig, {"A/Song.flac": b"1" * 10, "A/song.flac": b"2" * 10})
    assert rig.run().returncode == 0
    assert mine.read_bytes() == b"MINE"
    assert len(list((card(rig) / "Music" / "A").iterdir())) == 1
    assert json.loads((rig.home / ".config" / "cadence-card" / "state-last.json").read_text())
