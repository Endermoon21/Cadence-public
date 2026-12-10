"""DSD (.dsf/.dff): the format helpers, the library scan and card, and the DSD copy for the HiBy (Soulseek search and
grab into CADENCE_DSD_DIR, apart from the library)."""
import shutil
import subprocess
from pathlib import Path

import pytest

from cadence import cli, dsd
from cadence.card import fiio
from cadence.fetch import dsd_copy, manual
from cadence.fetch.fallback import _usable
from cadence.fetch.plan import FetchItem
from cadence.ledger import db, quality, scan
from tests.dsd_fakes import write_dff, write_dsf
from tests.test_manual_search import FakeSoulseek, fill

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


# ---- the format ----

@pytest.mark.parametrize("rate,want", [(2822400, "DSD64"), (5644800, "DSD128"), (11289600, "DSD256"),
                                       (3072000, "DSD64"), (None, "DSD"), (1000, "DSD")])
def test_label_names_the_rate(rate, want):
    assert dsd.label(rate) == want


def test_is_dsd_takes_soulseek_paths_and_any_case():
    assert dsd.is_dsd("Music\\A\\01 - x.DSF") and dsd.is_dsd("a/b.dff")
    assert not dsd.is_dsd("a/b.flac") and not dsd.is_dsd("disc.iso")


@pytest.mark.parametrize("write,ext", [(write_dsf, ".dsf"), (write_dff, ".dff")])
def test_tags_round_trip_and_keep_other_frames(tmp_path, write, ext):
    import mutagen.id3
    p = write(tmp_path / f"x{ext}", 1)
    a = dsd.open_file(p)
    dsd.set_tags(a, {"title": "Old", "artist": "Someone"})
    a.tags.add(mutagen.id3.APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=b"jpg"))
    a.save()
    a = dsd.open_file(p)
    dsd.set_tags(a, {"title": "New", "tracknumber": "3", "isrc": "USABC1234567"})
    a.save()
    a = dsd.open_file(p)
    assert dsd.easy_tags(a.tags) == {"title": ["New"], "artist": ["Someone"], "tracknumber": ["3"],
                                     "isrc": ["USABC1234567"]}
    assert a.tags.getall("APIC")[0].data == b"jpg"  # the cover is kept
    assert dsd.easy_tags(None) == {}


def test_quality_calls_dsd_lossless():
    assert quality.facts("dsd", 2822400, 1, None) == (0, "DSD64")
    assert quality.describe("DSD", 5644800, 1, 11289600) == "DSD128"


def test_scan_reads_a_dsf(tmp_path):
    p = write_dsf(tmp_path / "A" / "B" / "01 - T.dsf", 2)
    a = dsd.open_file(p)
    dsd.set_tags(a, {"title": "T", "artist": "A", "album": "B", "tracknumber": "1", "isrc": "X"})
    a.save()
    assert "A/B/01 - T.dsf" in list(scan.walk(tmp_path))
    r = scan.read(p, "A/B/01 - T.dsf")
    assert "error" not in r
    assert (r["codec"], r["sr"], r["bits"], r["dur"]) == ("dsd", 2822400, 1, 2.0)
    assert (r["title"], r["artist"], r["album"], r["track"], r["isrc"]) == ("T", "A", "B", "1", "X")


def test_card_turns_a_dsd_file_into_flac_with_its_tags(tmp_path):
    p = write_dsf(tmp_path / "x.dsf", 1)
    a = dsd.open_file(p)
    dsd.set_tags(a, {"title": "T", "artist": "A", "tracknumber": "2/9"})
    a.save()
    assert fiio.action("dsd", 0, 2822400, 1, fiio.Profile()) == "flac"
    assert fiio.action("dsd", None, 2822400, 1, fiio.Profile()) == "flac"
    assert fiio.clean_tags(p) == {"title": "T", "artist": "A", "albumartist": "A", "tracknumber": "2"}


@needs_ffmpeg
def test_card_transcode_of_a_dsf_is_16_44(tmp_path):
    import mutagen.flac
    src = write_dsf(tmp_path / "x.dsf", 2)
    out = tmp_path / "x.flac"
    fiio._transcode(src, out, "flac", 2822400, fiio.Profile(), "ffmpeg", subprocess.run)
    info = mutagen.flac.FLAC(out).info
    assert (info.sample_rate, info.bits_per_sample, round(info.length)) == (44100, 16, 2)


# ---- Soulseek matching ----

ITEMS = [FetchItem(1, "Will Paquin", 1, 200, "Wonderful Life", "Will Paquin/Wonderful Life", 1, n, t, tid, n, d,
                   None, None, "server", f"Will Paquin/Wonderful Life/0{n} - {t}.dsf")
         for n, t, tid, d in ((1, "Wonderful Life", 11, 200), (2, "Swimming", 180, 180))]


def f(folder, name, length, ext, rate=2822400, size=150_000_000):
    return {"filename": f"{folder}\\{name}.{ext}", "size": size, "length": length, "sampleRate": rate,
            "bitDepth": 1 if ext in ("dsf", "dff") else 16, "isLocked": False}


def test_usable_takes_dsd_only_when_asked():
    want = (["wonderful", "life"], ["will", "paquin"])
    dsf = f("Will Paquin\\Wonderful Life", "01 - Wonderful Life", 200, "dsf")
    assert not _usable(ITEMS[0], dsf, *want)  # the FLAC fallback never takes DSD
    assert _usable(ITEMS[0], dsf, *want, exts=dsd.EXTENSIONS)
    no_len = {**dsf, "length": None}
    assert not _usable(ITEMS[0], no_len, *want, exts=dsd.EXTENSIONS)
    assert _usable(ITEMS[0], no_len, *want, exts=dsd.EXTENSIONS, length_optional=True)
    assert not _usable(ITEMS[0], {**dsf, "length": 260}, *want, exts=dsd.EXTENSIONS, length_optional=True)


DSD_RESPONSES = [
    {"username": "erin", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 3_000_000, "files": [
        f("Will Paquin\\Wonderful Life [DSD]", "01 - Wonderful Life", 200, "dsf"),
        f("Will Paquin\\Wonderful Life [DSD]", "01 - Wonderful Life", 200, "dsf", rate=5644800),  # two rates
        f("Will Paquin\\Wonderful Life [DSD]", "02 - Swimming", None, "dff")]},
    {"username": "alice", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 2_000_000, "files": [
        f("Will Paquin - Wonderful Life", "01 - Wonderful Life", 200, "flac"),
        f("Will Paquin - Wonderful Life", "02 - Swimming", 180, "flac")]},
]
DSD_RESPONSES[0]["files"][1]["filename"] = DSD_RESPONSES[0]["files"][1]["filename"].replace("01 -", "01.")


def test_dsd_results_pick_dsd_files_and_ignore_flac():
    rs = manual.soulseek_results(ITEMS, DSD_RESPONSES, lambda i: i.recording_id, kind="dsd")
    assert [(r.label, r.covers, r.kind) for r in rs] == [("[DSD] erin: Wonderful Life [DSD]", 2, "dsd")]
    files = rs[0].picks["files"]
    assert files["1"]["filename"].endswith("01. Wonderful Life.dsf")  # DSD128 over DSD64
    assert files["2"]["filename"].endswith("02 - Swimming.dff")
    assert rs[0].quality.startswith("DSD") and "1 file(s) without a length" in rs[0].rejections[0]
    flac_rs = manual.soulseek_results(ITEMS, DSD_RESPONSES, lambda i: i.recording_id)
    assert [r.label for r in flac_rs] == ["alice: Will Paquin - Wonderful Life"]  # FLAC search ignores DSD


# ---- the DSD folder ----

def test_dsd_dir_must_be_set_exist_and_be_outside_the_library(tmp_path):
    lib = tmp_path / "lib"
    (lib / "dsd").mkdir(parents=True)
    (tmp_path / "dsd").mkdir()
    with pytest.raises(dsd_copy.DsdSetupError, match="set CADENCE_DSD_DIR"):
        dsd_copy.dsd_dir({})
    with pytest.raises(dsd_copy.DsdSetupError, match="does not exist"):
        dsd_copy.dsd_dir({"CADENCE_DSD_DIR": str(tmp_path / "nope")})
    for inside in (lib, lib / "dsd"):
        with pytest.raises(dsd_copy.DsdSetupError, match="outside the library"):
            dsd_copy.dsd_dir({"CADENCE_DSD_DIR": str(inside), "CADENCE_LIBRARY": str(lib)})
    assert dsd_copy.dsd_dir({"CADENCE_DSD_DIR": str(tmp_path / "dsd"), "CADENCE_LIBRARY": str(lib)}) == tmp_path / "dsd"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    fill(c)
    yield c
    c.close()


def _main(conn):
    return conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]


def _own(conn, title):
    """Link a FLAC to the recording of this title, as if the library had it."""
    rec = conn.execute("SELECT id, artist_id FROM recording WHERE title = ?", (title,)).fetchone()
    conn.execute("INSERT INTO file(path, artist_id, recording_id, codec, lossy) VALUES (?, ?, ?, 'flac', 0)",
                 (f"Will Paquin/Wonderful Life/{title}.flac", rec["artist_id"], rec["id"]))
    conn.commit()


def test_wanted_ignores_flac_ownership_and_skips_existing_dsd(conn, tmp_path):
    root = tmp_path / "dsd"
    _own(conn, "Wonderful Life")
    assert [i.title for i in manual.missing_items(conn, _main(conn), "LOSSLESS")] == ["Swimming"]
    items = dsd_copy.wanted(conn, _main(conn), root)
    assert [i.title for i in items] == ["Wonderful Life", "Swimming"]  # owned in FLAC, still wanted in DSD
    write_dff(root / items[1].target(".dff"), 0.1)
    assert [i.title for i in dsd_copy.wanted(conn, _main(conn), root)] == ["Wonderful Life"]


class DsdSoulseek(FakeSoulseek):
    """Downloads are real DSD files of the planned length, made in a fake slskd downloads folder."""

    def __init__(self, downloads: Path, seconds=None, **kw):
        super().__init__(DSD_RESPONSES, **kw)
        self.dl, self.seconds = downloads, seconds or {}

    def _locate(self, filename, size):
        name = filename.rsplit("\\", 1)[-1]
        secs = self.seconds.get(name, 200 if "Wonderful" in name else 180)
        return (write_dsf if name.endswith(".dsf") else write_dff)(self.dl / name, secs)


@needs_ffmpeg
def test_a_dsd_search_and_grab_fill_the_dsd_folder_and_leave_the_library_alone(conn, tmp_path, monkeypatch):
    monkeypatch.setattr("cadence.fetch.run._spectral_miss", lambda *a: None)  # 7 ffmpeg passes per 3-minute file
    root, lib, staging = tmp_path / "dsd", tmp_path / "lib", tmp_path / "staging"
    for d in (root, lib, staging):
        d.mkdir()
    _own(conn, "Wonderful Life")
    main = _main(conn)
    manual.search(conn, main, quality="LOSSLESS", soulseek=FakeSoulseek())  # the FLAC results
    flac_ids = [r.id for r in manual.stored(conn, main)]
    sk = DsdSoulseek(tmp_path / "slskd")
    res = manual.search(conn, main, quality="LOSSLESS", soulseek=sk, dsd_dir=root)
    assert sk.searched == ["Will Paquin Wonderful Life dsf"] and res["kind"] == "dsd" and len(res["items"]) == 2
    stored = manual.stored(conn, main)
    assert [r.id for r in stored if r.kind == "flac"] == flac_ids  # a DSD search keeps the FLAC results
    erin = next(r for r in stored if r.kind == "dsd")
    files_before = conn.execute("SELECT COUNT(*) FROM file").fetchone()[0]
    out = manual.grab(conn, erin.id, quality="LOSSLESS", staging=staging, library=lib, gate=None, soulseek=sk,
                      dsd_dir=root, out=lambda m: None)
    assert out == {"placed": 2}
    a = dsd.open_file(root / "Will Paquin/Wonderful Life/01 - Wonderful Life.dsf")
    assert dsd.easy_tags(a.tags)["albumartist"] == ["Will Paquin"] and dsd.easy_tags(a.tags)["tracknumber"] == ["1"]
    assert (root / "Will Paquin/Wonderful Life/02 - Swimming.dff").is_file()
    assert list(lib.iterdir()) == [] and conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == files_before
    assert not list((staging / ".dsd").rglob("*.*"))  # nothing left in staging
    assert (tmp_path / "slskd" / "02 - Swimming.dff").is_file()  # slskd's own file is never touched
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'dsd.placed'").fetchone()[0] == 2
    assert manual.grab_items(conn, erin.id, "LOSSLESS", dsd_dir=root)[1] == []  # both have a DSD copy now
    with pytest.raises(manual.SearchError, match="CADENCE_DSD_DIR"):
        manual.grab_items(conn, erin.id, "LOSSLESS")


@needs_ffmpeg
def test_a_wrong_length_or_not_a_dsd_file_is_a_miss(conn, tmp_path, monkeypatch):
    monkeypatch.setattr("cadence.fetch.run._spectral_miss", lambda *a: None)
    root, staging = tmp_path / "dsd", tmp_path / "staging"
    root.mkdir()
    sk = DsdSoulseek(tmp_path / "slskd", seconds={"02 - Swimming.dff": 60})
    erin = next(r for r in manual.search(conn, _main(conn), quality="LOSSLESS", soulseek=sk, dsd_dir=root)["results"])
    lines = []
    out = manual.grab(conn, erin.id, quality="LOSSLESS", staging=staging, library=tmp_path, gate=None, soulseek=sk,
                      dsd_dir=root, out=lines.append)
    assert out == {"placed": 1, "missed": 1} and any("duration" in m for m in lines)
    assert not (root / "Will Paquin/Wonderful Life/02 - Swimming.dff").exists()
    item = dsd_copy.wanted(conn, _main(conn), root)[0]
    with pytest.raises(manual.FallbackMiss, match="not DSD"):
        dsd_copy.accept(item, tmp_path / "x.flac", staging, "ffmpeg")


def test_a_vpn_outage_stops_a_dsd_grab(conn, tmp_path):
    root = tmp_path / "dsd"
    root.mkdir()
    sk = DsdSoulseek(tmp_path / "slskd")
    erin = manual.search(conn, _main(conn), quality="LOSSLESS", soulseek=sk, dsd_dir=root)["results"][0]
    sk.vpn = "tunnel down"
    out = manual.grab(conn, erin.id, quality="LOSSLESS", staging=tmp_path / "s", library=tmp_path, gate=None,
                      soulseek=sk, dsd_dir=root, out=lambda m: None)
    assert out == {"stopped": 1} and sk.downloads == []


def test_cli_dsd_search_needs_the_dsd_folder(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    db.migrate(c)
    fill(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    monkeypatch.delenv("CADENCE_DSD_DIR", raising=False)
    assert cli.main(["search", "Will Paquin", "Wonderful Life", "--dsd"]) == 1
    assert "set CADENCE_DSD_DIR" in capsys.readouterr().err
    assert cli.main(["search", "Will Paquin", "Wonderful Life", "--dsd", "--no-soulseek"]) == 2
    (tmp_path / "dsd").mkdir()
    monkeypatch.setenv("CADENCE_DSD_DIR", str(tmp_path / "dsd"))
    for v in [v for v in __import__("os").environ if v.startswith(("CADENCE_SLSKD", "CADENCE_GLUETUN"))]:
        monkeypatch.delenv(v)
    assert cli.main(["search", "Will Paquin", "Wonderful Life", "--dsd"]) == 0
    out = capsys.readouterr().out
    assert "2 track(s) without a DSD copy" in out and "Soulseek not searched" in out


def test_the_search_page_offers_a_dsd_search_only_when_the_folder_is_set(conn, tmp_path, monkeypatch):
    from cadence.inbox import search_page
    monkeypatch.delenv("CADENCE_DSD_DIR", raising=False)
    assert "Look for DSD" not in search_page.release_page(conn, _main(conn))
    (tmp_path / "dsd").mkdir()
    monkeypatch.setenv("CADENCE_DSD_DIR", str(tmp_path / "dsd"))
    monkeypatch.delenv("CADENCE_LIBRARY", raising=False)
    page = search_page.release_page(conn, _main(conn))
    assert "Look for DSD" in page and "2 tracks without a DSD copy" in page
    monkeypatch.setenv("CADENCE_DSD_DIR", str(tmp_path / "missing"))
    assert "does not exist" in search_page.release_page(conn, _main(conn))


def test_release_data_lists_dsd_results_with_their_tracks_for_the_koi_page(conn, tmp_path, monkeypatch):
    from cadence.inbox import search_page
    root = tmp_path / "dsd"
    root.mkdir()
    main = _main(conn)
    monkeypatch.delenv("CADENCE_DSD_DIR", raising=False)
    out = search_page.release_data(conn, main)
    assert out["dsd"] == {"enabled": False, "error": "DSD is not set up on this server (CADENCE_DSD_DIR)", "wanted": 0}
    manual.search(conn, main, quality="LOSSLESS", soulseek=DsdSoulseek(tmp_path / "slskd"), dsd_dir=root)
    monkeypatch.setenv("CADENCE_DSD_DIR", str(root))
    out = search_page.release_data(conn, main, "dsd")
    assert out["release"]["title"] == "Wonderful Life" and out["dsd"] == {"enabled": True, "error": None, "wanted": 2}
    r = out["results"][0]
    assert r["kind"] == "dsd" and r["grabbable"] and [t["title"] for t in r["tracks"]] == ["Wonderful Life", "Swimming"]
    assert search_page.release_data(conn, main, "flac")["results"] == []
    assert search_page.release_data(conn, 99999) is None
