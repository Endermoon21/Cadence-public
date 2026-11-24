import subprocess

import pytest

from cadence import cli
from cadence.ledger import db, dynamic
from tests.fetch_fakes import FFMPEG, add_artist, add_recording

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")


def tone(path, dynamic_: bool, seconds=30):
    """Pink noise as it is (dynamic: peaks well above its RMS) or squashed by a hard limiter after +20 dB of gain."""
    chain = "volume=0.5" if dynamic_ else "volume=20dB,alimiter=limit=0.5:attack=0.1:release=1,volume=1.8"
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"anoisesrc=color=pink:duration={seconds}:amplitude=0.3:seed=3", "-af", chain, "-ac", "2",
                    "-c:a", "flac", str(path)], check=True)


def add(conn, path, artist, rec=None, lossy=0):
    conn.execute("INSERT INTO file(path, artist_id, recording_id, codec, lossy) VALUES (?, ?, ?, 'flac', ?)",
                 (path, artist, rec, lossy))


@needs_ffmpeg
def test_dr_from_blocks_follows_the_meter():
    # 10 blocks: second-highest peak -1 dB, loudest 20% RMS -13 dB -> DR = -1 - (-13 + 3.01) = 9.0
    peaks = [-1.0, -0.5, -3, -3, -4, -4, -5, -5, -6, -6]
    rms = [-13.0, -13.0, -20, -20, -20, -20, -20, -20, -20, -20]
    assert dynamic.dr_from_blocks(peaks, rms) == 9.0
    assert dynamic.dr_from_blocks(peaks[:4], rms[:4]) is None  # too short
    assert dynamic.dr_from_blocks([float("-inf")] * 6, [float("-inf")] * 6) is None  # silence


@needs_ffmpeg
def test_raw_noise_measures_more_dynamic_than_the_same_noise_limited(tmp_path):
    tone(tmp_path / "d.flac", True)
    tone(tmp_path / "f.flac", False)
    d, f = dynamic.measure(tmp_path / "d.flac", FFMPEG), dynamic.measure(tmp_path / "f.flac", FFMPEG)
    assert d is not None and f is not None and d > f + 3


@needs_ffmpeg
def test_scan_reads_files_records_dr_and_reports_worst_first(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    a = add_artist(conn)
    rec = add_recording(conn, a, "Song")
    lib = tmp_path / "lib"
    tone(lib / "NY/Original/01 - Song.flac", True)
    tone(lib / "NY/Remaster/01 - Song.flac", False)
    add(conn, "NY/Original/01 - Song.flac", a, rec)
    add(conn, "NY/Remaster/01 - Song.flac", a, rec)
    add(conn, "NY/Gone/01 - Gone.flac", a)  # in the ledger, not on disk
    add(conn, "NY/Lossy/01 - X.m4a", a, lossy=1)  # lossy files are not measured
    conn.commit()
    before = {p: p.read_bytes() for p in lib.rglob("*.flac")}
    res = dynamic.scan(conn, lib, FFMPEG)
    assert res == {"measured": 2, "unmeasurable": 0, "missing": 1}
    assert {p: p.read_bytes() for p in lib.rglob("*.flac")} == before  # files are only read
    report = dynamic.album_report(conn)
    assert [r["album"] for r in report] == ["NY/Remaster", "NY/Original"] and report[0]["brickwalled"]
    [ed] = dynamic.edition_report(conn)
    assert ed["files"][0][0] == "NY/Original/01 - Song.flac" and ed["spread"] > 3
    assert dynamic.scan(conn, lib, FFMPEG)["measured"] == 0  # measured once unless --remeasure


@needs_ffmpeg
def test_cli_dr_measures_then_reports(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    conn = db.connect(path)
    db.migrate(conn)
    a = add_artist(conn)
    tone(tmp_path / "lib/NY/Loud/01 - A.flac", False)
    add(conn, "NY/Loud/01 - A.flac", a)
    conn.commit()
    conn.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    assert cli.main(["dr"]) == 0
    out = capsys.readouterr().out
    assert "1 measured" in out and "brick-walled  NY/Loud" in out
    assert cli.main(["dr", "--report"]) == 0 and "NY/Loud" in capsys.readouterr().out
