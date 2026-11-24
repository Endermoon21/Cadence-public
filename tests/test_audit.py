import struct

from cadence import cli
from cadence.audit import flac_sig
from cadence.ledger import db
from tests.test_musicbrainz import MBID, FakeOpener, client
from tests.test_cli import env  # noqa: F401  (fixture)


def flac_bytes(rate=44100, channels=2, depth=16, total=441000, md5=b"\x01" * 16):
    bits = (rate << 44) | ((channels - 1) << 41) | ((depth - 1) << 36) | total
    info = b"\x10\x00\x10\x00" + bytes(6) + struct.pack(">Q", bits) + md5
    return b"fLaC" + bytes([0x80, 0, 0, 34]) + info + b"audio-bytes"


def library(tmp_path):
    lib = tmp_path / "lib"
    (lib / "A").mkdir(parents=True)
    (lib / "A" / "good.flac").write_bytes(flac_bytes())
    (lib / "A" / "nosig.flac").write_bytes(flac_bytes(md5=b"\0" * 16))
    (lib / "A" / "fake.flac").write_bytes(b"ID3" + b"\0" * 100)
    (lib / "A" / "short.flac").write_bytes(b"fLaC\x80")
    (lib / "A" / "notes.txt").write_text("x")
    return lib


def test_scan_classifies_and_never_modifies(tmp_path):
    lib = library(tmp_path)
    before = {p: p.read_bytes() for p in lib.rglob("*") if p.is_file()}
    rows = {r.path.rsplit("/", 1)[-1]: r for r in flac_sig.scan(lib)}
    assert {k: v.status for k, v in rows.items()} == {
        "good.flac": "ok", "nosig.flac": "no-signature", "fake.flac": "bad-header", "short.flac": "truncated"}
    g = rows["good.flac"]
    assert (g.sample_rate, g.bit_depth, g.channels, g.seconds) == (44100, 16, 2, 10.0)
    assert {p: p.read_bytes() for p in lib.rglob("*") if p.is_file()} == before


def test_scan_does_not_follow_symlinks(tmp_path):
    lib = library(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.flac").write_bytes(flac_bytes())
    (lib / "link").symlink_to(outside)
    (lib / "A" / "alias.flac").symlink_to(outside / "x.flac")
    assert not any("x.flac" in r.path or "alias" in r.path for r in flac_sig.scan(lib))


def test_cli_flac_check_reports_and_csv_never_overwrites(env, tmp_path, capsys):
    lib = library(tmp_path)
    out = tmp_path / "r.csv"
    assert cli.main(["flac-check", "--library", str(lib), "--csv", str(out)]) == 1
    text = capsys.readouterr().out
    assert "no-signature" in text and "A/nosig.flac" in text and "good.flac" not in text.split("flac-check:")[0]
    rows = out.read_text().splitlines()
    assert rows[0].startswith("path,status") and len(rows) == 5 and str(tmp_path) not in out.read_text()
    out.write_text("keep me")
    assert cli.main(["flac-check", "--library", str(lib), "--csv", str(out)]) == 2
    assert out.read_text() == "keep me"


def test_cli_flac_check_clean_library_exits_zero(env, tmp_path, capsys):
    lib = tmp_path / "l"
    lib.mkdir()
    (lib / "a.flac").write_bytes(flac_bytes())
    assert cli.main(["flac-check", "--library", str(lib)]) == 0
    assert cli.main(["flac-check", "--library", str(tmp_path / "missing")]) == 2


# ---------------------------------------------------------------- mb-gaps

def seed_releases(env, *titles, mbid=None):
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    conn.execute("INSERT INTO artist(name, norm_name, mbid) VALUES ('Arsenal', 'arsenal', ?)", (mbid,))
    aid = conn.execute("SELECT id FROM artist").fetchone()[0]
    for t in titles:
        conn.execute("INSERT INTO release(artist_id, role, title, norm_title, type) VALUES (?, 'own', ?, ?, 'album')",
                     (aid, t, t.lower()))
    conn.commit()
    return conn


def test_gaps_lists_only_what_the_ledger_lacks(env):
    conn = seed_releases(env, "Lock", "Sub Rosa (Deluxe Edition)")
    op = FakeOpener(groups=["Lock", "Sub Rosa", "Heavy"])
    res = __import__("cadence.catalog.mb_gaps", fromlist=["gaps"]).gaps(conn, client(op, conn), "Arsenal")
    assert res["missing"] == ["Heavy"] and res["have"] == 2 and res["via"] == "search" and res["mbid"] == MBID


def test_gaps_needs_a_unique_match_and_writes_no_release_rows(env, tmp_path, capsys):
    from cadence.catalog import mb_gaps
    conn = seed_releases(env, "Lock")
    op = FakeOpener(artists=[{"id": MBID, "name": "Arsenal", "score": 100}, {"id": "2" * 32, "name": "Arsenal", "score": 99}])
    res = mb_gaps.gaps(conn, client(op, conn), "Arsenal")
    assert res["error"] and "--mbid" in res["error"]
    assert conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 1
    assert mb_gaps.gaps(conn, client(FakeOpener(groups=["Lock", "Heavy"]), conn), "Arsenal", MBID)["missing"] == ["Heavy"]
    assert "no artist" in mb_gaps.gaps(conn, client(op, conn), "Nobody")["error"]
    out = tmp_path / "g.csv"
    mb_gaps.write_csv([{"artist": "Arsenal", "mbid": MBID, "missing": ["Heavy"]}], out)
    import pytest
    with pytest.raises(FileExistsError):
        mb_gaps.write_csv([], out)
