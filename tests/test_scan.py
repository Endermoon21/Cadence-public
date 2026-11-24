"""`cadence scan`: new, changed and gone files found by walking the library; the library is only read."""
import os
import shutil
import subprocess

import mutagen
import pytest

from cadence import cli
from cadence.ledger import db, scan

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")


def make(path, *args):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=2", *args, str(path)], check=True)


@pytest.fixture
def lib(tmp_path):
    lib = tmp_path / "lib"
    make(lib / "Clairo/Charm/01 - Nomad.flac", "-sample_fmt", "s16", "-metadata", "title=Nomad", "-metadata",
         "artist=Clairo", "-metadata", "album=Charm", "-metadata", "track=1", "-metadata", "ISRC=USXX1")
    make(lib / "Clairo/Charm/02 - Sexy to Someone.m4a", "-c:a", "aac", "-metadata", "title=Sexy to Someone",
         "-metadata", "artist=Clairo", "-metadata", "album=Charm")
    make(lib / "Mitski/Laurel Hell/01 - Valentine.mp3", "-c:a", "libmp3lame", "-metadata", "title=Valentine",
         "-metadata", "artist=Mitski")
    make(lib / "Mitski/x.opus", "-c:a", "libopus", "-metadata", "title=Opus", "-metadata", "artist=Mitski")
    (lib / "Mitski/._01 - Valentine.mp3").write_bytes(b"mac junk")
    (lib / ".fallback").mkdir()
    make(lib / ".fallback/in-progress.flac")
    (lib / "Mitski/notes.txt").write_text("not audio")
    return lib


def test_scan_finds_new_changed_and_gone_and_only_reads_the_library(tmp_path, lib):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    dry = scan.scan(conn, lib)
    assert (dry["new"], dry["gone"]) == (4, 0) and conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 0
    os.system(f"chmod -R a-w '{lib}'")
    try:
        res = scan.scan(conn, lib, execute=True)
    finally:
        os.system(f"chmod -R u+w '{lib}'")
    assert res["imported"]["files_new"] == 4 and res["unreadable"] == 0
    rows = {r["path"]: r for r in conn.execute("SELECT * FROM file")}
    flac, m4a = rows["Clairo/Charm/01 - Nomad.flac"], rows["Clairo/Charm/02 - Sexy to Someone.m4a"]
    assert (flac["codec"], flac["lossy"], flac["tag_isrc"], flac["tag_title"]) == ("flac", 0, "USXX1", "Nomad")
    assert m4a["lossy"] == 1 and m4a["tag_album"] == "Charm"
    assert rows["Mitski/x.opus"]["codec"] == "opus" and rows["Mitski/x.opus"]["lossy"] == 1
    assert rows["Mitski/Laurel Hell/01 - Valentine.mp3"]["quality_received"].startswith("MP3")
    assert {r["name"] for r in conn.execute("SELECT name FROM artist")} == {"Clairo", "Mitski"}

    again = scan.scan(conn, lib, execute=True)
    assert (again["new"], again["changed"], again["unchanged"]) == (0, 0, 4)

    f = mutagen.File(lib / "Clairo/Charm/01 - Nomad.flac")
    f["title"] = "Nomad (Edit)"
    f.save()
    os.utime(lib / "Clairo/Charm/01 - Nomad.flac", (1, 1))
    (lib / "Mitski/x.opus").unlink()
    res = scan.scan(conn, lib, execute=True)
    assert (res["changed"], res["gone"], res["forgotten"]) == (1, 1, 0)
    assert conn.execute("SELECT tag_title FROM file WHERE path LIKE '%Nomad%'").fetchone()[0] == "Nomad (Edit)"
    assert conn.execute("SELECT COUNT(*) FROM file WHERE path = 'Mitski/x.opus'").fetchone()[0] == 1  # row kept
    res = scan.scan(conn, lib, execute=True, forget_missing=True)
    assert res["forgotten"] == 1 and conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 3


def test_cli_scan(tmp_path, lib, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    monkeypatch.setenv("CADENCE_LIBRARY", str(lib))
    assert cli.main(["scan"]) == 0
    out = capsys.readouterr().out
    assert "4 new" in out and "dry run" in out
    assert cli.main(["scan", "--execute"]) == 0
    assert "recorded 4 new" in capsys.readouterr().out
    assert cli.main(["scan", "--library", str(tmp_path / "nope")]) == 2
