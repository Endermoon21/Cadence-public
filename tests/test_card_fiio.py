"""The Echo Mini card copy: transcoding, tags, covers, lyrics, the build's bookkeeping. Real ffmpeg, no network."""
import json
import shutil
import subprocess

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp4
import pytest

from cadence import cli
from cadence.card import devices, fiio, picks
from cadence.ledger import db

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
P = fiio.Profile()


def sh(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


@pytest.mark.parametrize("codec, lossy, rate, bits, want", [
    ("flac", 0, 44100, 16, "copy"), ("flac", 0, 48000, 16, "copy"), ("flac", 0, 96000, 24, "flac"),
    ("flac", 0, 44100, 24, "flac"), ("alac", 0, 44100, 16, "flac"), ("mp3", 1, 44100, None, "copy"),
    ("aac", 1, 44100, None, "copy"), ("flac", None, 44100, 16, "copy")])
def test_action(codec, lossy, rate, bits, want):
    assert fiio.action(codec, lossy, rate, bits, P) == want
    assert fiio.action(codec, lossy, rate, bits, fiio.Profile(format="mp3")) == ("mp3" if lossy != 1 else "copy")


@pytest.mark.parametrize("rate, out", [(44100, 44100), (48000, 48000), (88200, 44100), (96000, 48000),
                                       (176400, 44100), (192000, 48000), (None, None)])
def test_target_rate(rate, out):
    assert fiio.target_rate(rate, 48000) == out


def test_estimates():
    c = fiio.COVER_BYTES
    assert fiio.estimate(300, "flac", 0, 96000, 24, 10, P) == 100 + c   # 16x48 / 24x96 = 1/3
    assert fiio.estimate(300, "flac", 0, 44100, 16, 10, P) == 300 + c
    assert fiio.estimate(300, "flac", 0, 44100, 16, 8, fiio.Profile(format="mp3")) == 245_000 + c


@needs_ffmpeg
def test_cover_is_a_square_baseline_jpeg(tmp_path):
    sh("-f", "lavfi", "-i", "testsrc=size=800x500", "-frames:v", "1", str(tmp_path / "c.png"))
    out = fiio.card_cover((tmp_path / "c.png").read_bytes(), 600, FFMPEG)
    assert fiio.is_baseline_jpeg(out)
    (tmp_path / "o.jpg").write_bytes(out)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(tmp_path / "o.jpg")], capture_output=True, text=True).stdout.strip()
    assert probe == "600,600"


def test_progressive_jpeg_is_recognised():
    assert not fiio.is_baseline_jpeg(b"\xff\xd8\xff\xc2\x00\x02")
    assert fiio.is_baseline_jpeg(b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x02")
    assert not fiio.is_baseline_jpeg(b"PNG")


def library(tmp_path):
    """Will Paquin/Hi (one 24/96 FLAC with junk tags, a non-square embedded PNG and synced lyrics in a tag) and
    Will Paquin/Low (a 16/44.1 FLAC with a folder cover and a cp1252 .lrc, plus an MP3)."""
    lib = tmp_path / "lib"
    (lib / "Will Paquin/Hi").mkdir(parents=True)
    (lib / "Will Paquin/Low").mkdir(parents=True)
    hi = lib / "Will Paquin/Hi/01 - Song.flac"
    sh("-f", "lavfi", "-i", "sine=frequency=440:duration=3:sample_rate=96000", "-sample_fmt", "s32", "-c:a", "flac",
       str(hi))
    sh("-f", "lavfi", "-i", "testsrc=size=900x700", "-frames:v", "1", str(tmp_path / "art.png"))
    f = mutagen.flac.FLAC(hi)
    f.update({"TITLE": "Song", "ARTIST": "Will Paquin", "ALBUM": "Hi", "TRACKNUMBER": "1/9", "DISCNUMBER": "1/1",
              "DATE": "2023-09-01", "COMMENT": "ripped by x", "REPLAYGAIN_TRACK_GAIN": "-7 dB",
              "SYNCEDLYRICS": "[00:01.00]hello\n[00:02.00]world"})
    pic = mutagen.flac.Picture()
    pic.type, pic.mime, pic.data = 3, "image/png", (tmp_path / "art.png").read_bytes()
    f.add_picture(pic)
    f.save()
    low = lib / "Will Paquin/Low/01 - Other.flac"
    sh("-f", "lavfi", "-i", "sine=frequency=300:duration=3:sample_rate=44100", "-sample_fmt", "s16", "-c:a", "flac",
       "-metadata", "title=Other", "-metadata", "artist=Will Paquin", "-metadata", "album=Low", str(low))
    sh("-f", "lavfi", "-i", "testsrc=size=300x300", "-frames:v", "1", str(lib / "Will Paquin/Low/cover.jpg"))
    (lib / "Will Paquin/Low/01 - Other.lrc").write_bytes("[00:01.00]caf\xe9\n".encode("cp1252"))
    mp3 = lib / "Will Paquin/Low/02 - Lossy.mp3"
    sh("-f", "lavfi", "-i", "sine=frequency=500:duration=3", "-c:a", "libmp3lame", "-b:a", "128k",
       "-metadata", "title=Lossy", str(mp3))
    return lib, [("Will Paquin/Hi/01 - Song.flac", "flac", 0, 96000, 24, hi),
                 ("Will Paquin/Low/01 - Other.flac", "flac", 0, 44100, 16, low),
                 ("Will Paquin/Low/02 - Lossy.mp3", "mp3", 1, 44100, None, mp3)]


def ledger(path, files):
    conn = db.connect(path)
    db.migrate(conn)
    devices.set_device(conn, "fiio")  # the default player is the HiBy, which keeps hi-res FLAC as it is
    for rel, codec, lossy, rate, bits, p in files:
        conn.execute("INSERT INTO file(path, codec, lossy, sample_rate, bit_depth, duration_s, size) VALUES "
                     "(?, ?, ?, ?, ?, 3, ?)", (rel, codec, lossy, rate, bits, p.stat().st_size))
    conn.commit()
    picks.pick(conn, "artist", "Will Paquin", "include")
    return conn


@needs_ffmpeg
def test_build_makes_an_echo_mini_copy_and_keeps_its_hands_off_other_files(tmp_path):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    out = tmp_path / "card"
    dry = fiio.build(conn, lib, out)
    assert dry["would_make"] == 3 and not out.exists()  # a dry run writes nothing
    res = fiio.build(conn, lib, out, execute=True)
    assert (res["made"], res["transcoded"], res["failed"], res["lyrics"]) == (3, 1, 0, 2)

    hi = mutagen.flac.FLAC(out / "Will Paquin/Hi/01 - Song.flac")
    assert (hi.info.sample_rate, hi.info.bits_per_sample) == (48000, 16)
    assert {k.upper(): v for k, v in hi.tags.items()} == {
        "TITLE": ["Song"], "ARTIST": ["Will Paquin"], "ALBUM": ["Hi"], "ALBUMARTIST": ["Will Paquin"],
        "TRACKNUMBER": ["1"], "DISCNUMBER": ["1"], "DATE": ["2023"]}  # comment, replaygain, lyrics tags dropped
    [pic] = hi.pictures
    assert (pic.type, pic.mime, pic.width) == (3, "image/jpeg", 600) and fiio.is_baseline_jpeg(pic.data)
    assert (out / "Will Paquin/Hi/01 - Song.lrc").read_text() == "[00:01.00]hello\n[00:02.00]world"
    assert fiio.is_baseline_jpeg((out / "Will Paquin/Hi/cover.jpg").read_bytes())

    low = mutagen.flac.FLAC(out / "Will Paquin/Low/01 - Other.flac")
    assert low.info.sample_rate == 44100 and low.pictures[0].width == 600  # the folder cover, embedded
    assert (out / "Will Paquin/Low/01 - Other.lrc").read_text(encoding="utf-8") == "[00:01.00]caf\xe9\n"
    assert (out / "Will Paquin/Low/02 - Lossy.mp3").is_file()
    assert (lib / "Will Paquin/Hi/01 - Song.flac").stat().st_size > 0  # the library is only read
    assert not list(out.rglob("*.part*"))

    again = fiio.build(conn, lib, out, execute=True)
    assert (again["up_to_date"], again["made"]) == (3, 0)
    picks.pick(conn, "album", "Will Paquin/Low", "exclude")
    (out / "Will Paquin/Hi/notes.txt").write_text("mine")
    stale = fiio.build(conn, lib, out, execute=True)
    assert stale["stale"] == 4 and (out / "Will Paquin/Low/02 - Lossy.mp3").exists()  # reported, not removed
    pruned = fiio.build(conn, lib, out, execute=True, prune=True)
    assert pruned["pruned"] == 4 and not (out / "Will Paquin/Low/02 - Lossy.mp3").exists()
    assert (out / "Will Paquin/Hi/notes.txt").read_text() == "mine"
    state = json.loads((out / fiio.STATE).read_text())
    assert all(not k.startswith("Will Paquin/Low") for k in state)


@needs_ffmpeg
def test_a_file_cadence_did_not_make_is_never_overwritten(tmp_path):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    out = tmp_path / "card"
    (out / "Will Paquin/Hi").mkdir(parents=True)
    (out / "Will Paquin/Hi/01 - Song.flac").write_bytes(b"the owner's own file")
    res = fiio.build(conn, lib, out, execute=True)
    assert res["foreign"] == 1 and (out / "Will Paquin/Hi/01 - Song.flac").read_bytes() == b"the owner's own file"


@needs_ffmpeg
def test_mp3_space_mode_writes_id3v23(tmp_path):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    fiio.set_format(conn, "mp3")
    res = fiio.build(conn, lib, tmp_path / "card", execute=True)
    assert res["failed"] == 0
    mp3 = tmp_path / "card/Will Paquin/Hi/01 - Song.mp3"
    tags = mutagen.id3.ID3(mp3)
    assert tags.version[:2] == (2, 3) and str(tags["TIT2"]) == "Song" and tags.getall("APIC")[0].mime == "image/jpeg"
    assert not tags.getall("PRIV") and not tags.getall("GEOB")


def test_track_limit_and_card_estimate_in_the_plan(tmp_path):
    conn = db.connect(":memory:")
    db.migrate(conn)
    devices.set_device(conn, "fiio")
    for i in range(3):
        conn.execute("INSERT INTO file(path, codec, lossy, sample_rate, bit_depth, size) VALUES (?, 'flac', 0, 96000, "
                     "24, 300)", (f"A/Album {i}/01.flac",))
    conn.commit()
    picks.pick(conn, "artist", "A", "include")
    db.set_setting(conn, "card.fiio.max_tracks", "2")
    p = picks.plan(conn)
    assert [a.key for a in p["fits"]] == ["A/Album 0", "A/Album 1"] and p["tracks"] == 2
    assert p["fits"][0].bytes == 100 + fiio.COVER_BYTES and p["fits"][0].source_bytes == 300
    assert picks.budget(conn) == picks.DEFAULT_BUDGET
    picks.set_budget(conn, None)
    assert picks.budget(conn) is None


def test_cli_build_refuses_a_card_dir_inside_the_library(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    (tmp_path / "lib").mkdir()
    assert cli.main(["card", "build", "--out", str(tmp_path / "lib" / "card")]) == 2
    assert "outside the library" in capsys.readouterr().err
    assert cli.main(["card", "format", "mp3"]) == 0 and "MP3 V0" in capsys.readouterr().out


@needs_ffmpeg
def test_a_dotdot_path_in_the_ledger_never_leaves_the_card_dir(tmp_path):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    conn.execute("INSERT INTO file(path, codec, lossy, sample_rate, bit_depth, duration_s, size) VALUES "
                 "('Will Paquin/Hi/../../../escape.mp3', 'mp3', 1, 44100, NULL, 3, 10)")
    conn.commit()
    res = fiio.build(conn, lib, tmp_path / "card", execute=True)
    assert res["failed"] == 1 and res["made"] == 3 and not (tmp_path / "escape.mp3").exists()


@needs_ffmpeg
def test_a_nearly_full_disk_stops_the_build_and_keeps_what_was_made(tmp_path, monkeypatch):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    real, calls = shutil.disk_usage, [0]

    def usage(path):
        calls[0] += 1
        u = real(path)
        return u._replace(free=u.free if calls[0] == 1 else 1000)
    monkeypatch.setattr(fiio.shutil, "disk_usage", usage)
    res = fiio.build(conn, lib, tmp_path / "card", execute=True, prune=True)
    assert (res["made"], res["no_space"], res["pruned"]) == (1, 1, 0)
    assert len([k for k in json.loads((tmp_path / "card" / fiio.STATE).read_text()) if not k.endswith(
        (".jpg", ".lrc"))]) == 1


@needs_ffmpeg
def test_an_interrupted_build_leaves_no_part_file_and_saves_its_state(tmp_path):
    lib, files = library(tmp_path)
    conn = ledger(tmp_path / "c.db", files)
    seen = []

    def progress(what, rel):
        seen.append(rel)
        if len(seen) == 1:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        fiio.build(conn, lib, tmp_path / "card", execute=True, progress=progress)
    assert not list((tmp_path / "card").rglob(".*.part*"))
    assert seen[0] in json.loads((tmp_path / "card" / fiio.STATE).read_text())


@needs_ffmpeg
def test_m4a_gets_clean_tags_and_a_baseline_cover(tmp_path):
    lib, _ = library(tmp_path)
    m4a = lib / "Will Paquin/Low/03 - Aac.m4a"
    sh("-f", "lavfi", "-i", "sine=frequency=600:duration=3", "-c:a", "aac", "-b:a", "96k", "-metadata", "title=Aac",
       "-metadata", "comment=junk", str(m4a))
    conn = ledger(tmp_path / "c.db", [("Will Paquin/Low/03 - Aac.m4a", "aac", 1, 44100, None, m4a)])
    res = fiio.build(conn, lib, tmp_path / "card", execute=True)
    assert res["made"] == 1 and res["failed"] == 0
    tags = mutagen.mp4.MP4(tmp_path / "card/Will Paquin/Low/03 - Aac.m4a").tags
    assert tags["\xa9nam"] == ["Aac"] and "\xa9cmt" not in tags and fiio.is_baseline_jpeg(bytes(tags["covr"][0]))


def test_cli_build_refuses_a_card_dir_that_holds_the_library(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    (tmp_path / "lib").mkdir()
    assert cli.main(["card", "build", "--out", str(tmp_path)]) == 2
    assert "outside the library" in capsys.readouterr().err
