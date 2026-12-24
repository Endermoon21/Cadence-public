"""`cadence metadata audit` and `metadata fill`: the audit counts, the Cover Art Archive client, the additive tag writer, and the
fill planning / writing against a real (tiny, ffmpeg-made) library with a fake MusicBrainz and a fake archive. No network."""
import json
import shutil
import subprocess
import urllib.error
from pathlib import Path

import mutagen.flac
import mutagen.id3
import mutagen.mp4
import pytest

from cadence import cli
from cadence.catalog import metadata
from cadence.ledger import db
from cadence.sources.coverart import CoverArt, image_kind
from cadence.sources.musicbrainz import MusicBrainz
from cadence.tags import embed

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg" * 50
PNG = b"\x89PNG\r\n\x1a\n" + b"png" * 50
GROUP = "11111111-2222-3333-4444-555555555555"
GROUP2 = "66666666-2222-3333-4444-555555555555"
ARTIST_MBID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    return tmp_path


def make_audio(path: Path, codec="flac", **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "0.2"]
    for k, v in tags.items():
        args += ["-metadata", f"{k}={v}"]
    subprocess.run([*args, "-c:a", codec, str(path)], check=True)
    return path


class FakeMB:
    """Stands in for MusicBrainz: canned release search hits and release group info; counts the calls."""

    def __init__(self, hits=None, info=None):
        self.hits, self.info, self.searches, self.lookups = hits or [], info, 0, 0

    def search_releases(self, query, *, artist=None, album=None):
        self.searches += 1
        return self.hits

    def release_group(self, mbid):
        self.lookups += 1
        return self.info


class FakeArchive:
    def __init__(self, data=JPEG):
        self.data, self.asked = data, []

    def front(self, group, size=500):
        self.asked.append(group)
        return self.data


def hit(title="Harvest", artist="Neil Young", group=GROUP, score=100, ids=(ARTIST_MBID,)):
    return {"mbid": "9" * 8 + "-0000-0000-0000-000000000000", "title": title, "artist": artist, "artists": [artist],
            "artist_ids": list(ids), "group": group, "score": score, "date": "1972", "type": "Album", "track_count": 2}


INFO = {"mbid": GROUP, "title": "Harvest", "first_release_date": "1972-02-14",
        "genres": [{"name": "folk rock", "count": 9}, {"name": "country rock", "count": 3}]}


def seed_library(tmp_path, conn, n=2, album="Harvest", artist="Neil Young", link=True, **tags):
    """n FLAC files in <lib>/Neil Young/Harvest with ledger rows (and, with link, one release the tracks belong to)."""
    lib = tmp_path / "lib"
    conn.execute("INSERT OR IGNORE INTO artist(name, norm_name) VALUES (?, ?)", (artist, artist.lower()))
    aid = conn.execute("SELECT id FROM artist WHERE name = ?", (artist,)).fetchone()[0]
    rid = None
    if link:
        rid = conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, ?, ?, 'album')",
                           (aid, album, album.lower())).lastrowid
    for i in range(n):
        rel = f"{artist}/{album}/{i + 1:02d}.flac"
        make_audio(lib / rel, title=f"T{i}", album=album, artist=artist, **tags)
        rec = conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, ?, ?)",
                           (aid, f"T{i}", f"t{i}")).lastrowid
        conn.execute("INSERT INTO file(path, artist_id, recording_id, tag_album, has_art) VALUES (?, ?, ?, ?, 0)",
                     (rel, aid, rec, album))
        if rid:
            conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, ?, ?)",
                         (rid, rec, i + 1, f"T{i}"))
    conn.commit()
    return lib, aid, rid


def fresh():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


# ---- the Cover Art Archive client ----

class Resp:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]


def opener_for(*answers):
    seen = []

    def opener(req, timeout=None):
        seen.append(req)
        a = answers[min(len(seen), len(answers)) - 1]
        if isinstance(a, Exception):
            raise a
        return Resp(a)
    opener.seen = seen
    return opener


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "x", {}, None)


def client(*answers):
    sleeps = []
    c = CoverArt(opener=opener_for(*answers), sleep=sleeps.append, clock=lambda: 0.0)
    c.sleeps = sleeps
    return c


def test_front_returns_a_jpeg_and_asks_the_release_group_url_with_the_program_name():
    c = client(JPEG)
    assert c.front(GROUP, 500) == JPEG
    req = c._opener.seen[0]
    assert req.full_url == f"https://coverartarchive.org/release-group/{GROUP}/front-500"
    assert req.get_header("User-agent").startswith("Cadence/")


def test_front_is_none_for_a_404_and_for_anything_that_is_not_a_picture_or_is_too_big(monkeypatch):
    assert client(http_error(404)).front(GROUP) is None
    assert client(b"<html>not a picture</html>").front(GROUP) is None
    monkeypatch.setattr("cadence.sources.coverart.MAX_BYTES", 100)
    assert client(JPEG + b"x" * 500).front(GROUP) is None


def test_front_retries_a_transient_error_then_gives_up_with_the_error():
    c = client(http_error(503), PNG)
    assert c.front(GROUP) == PNG and c.requests == 2 and c.sleeps
    with pytest.raises(urllib.error.HTTPError):
        client(http_error(503), http_error(503), http_error(503)).front(GROUP)
    with pytest.raises(urllib.error.HTTPError):
        client(http_error(403)).front(GROUP)


def test_front_rejects_a_bad_id_or_size_without_asking():
    c = client(JPEG)
    for args in (("../etc/passwd",), (GROUP, 999)):
        with pytest.raises(ValueError):
            c.front(*args)
    assert c.requests == 0 and image_kind(PNG) == "png" and image_kind(b"GIF8") is None


def test_front_keeps_a_pace_between_requests():
    t = [0.0]
    sleeps = []
    c = CoverArt(opener=opener_for(JPEG), sleep=sleeps.append, clock=lambda: t[0], interval=1.0)
    c.front(GROUP)
    c.front(GROUP)
    assert sleeps == [1.0]


# ---- the tag writer ----

@needs_ffmpeg
def test_embed_fill_adds_only_what_is_missing_flac(tmp_path):
    f = make_audio(tmp_path / "a.flac", date="1999", title="Keep")
    assert embed.probe(f) == {"date": "1999", "genre": None, "art": False}
    added = embed.fill(f, date="2020", genre="Rock", cover=JPEG)
    assert added == {"genre": "Rock", "art": True}                 # the year was there: not touched
    t = mutagen.flac.FLAC(f)
    assert t["date"] == ["1999"] and t["genre"] == ["Rock"] and t["title"] == ["Keep"]
    assert len(t.pictures) == 1 and t.pictures[0].type == 3 and t.pictures[0].data == JPEG
    before = f.read_bytes()
    assert embed.fill(f, date="2020", genre="Pop", cover=PNG) == {} and f.read_bytes() == before   # nothing missing: untouched


@needs_ffmpeg
def test_embed_fill_writes_mp3_and_m4a(tmp_path):
    mp3 = make_audio(tmp_path / "a.mp3", codec="libmp3lame")
    assert embed.fill(mp3, date="1972-02-14", genre="Folk Rock", cover=JPEG) == {"date": "1972-02-14", "genre": "Folk Rock", "art": True}
    id3 = mutagen.id3.ID3(mp3)
    assert str(id3["TCON"].text[0]) == "Folk Rock" and id3.getall("APIC")[0].data == JPEG
    assert embed.probe(mp3) == {"date": "1972-02-14", "genre": "Folk Rock", "art": True}
    m4a = make_audio(tmp_path / "a.m4a", codec="aac")
    assert embed.fill(m4a, date="1972", genre="Folk", cover=PNG, cover_kind="png") == {"date": "1972", "genre": "Folk", "art": True}
    assert embed.probe(m4a) == {"date": "1972", "genre": "Folk", "art": True}


def test_embed_reports_a_format_it_does_not_write_and_a_damaged_file(tmp_path):
    (tmp_path / "a.opus").write_bytes(b"x")
    (tmp_path / "b.flac").write_bytes(b"not a flac")
    for name in ("a.opus", "b.flac"):
        with pytest.raises(embed.Unsupported):
            embed.fill(tmp_path / name, genre="Rock")


# ---- the audit ----

def test_audit_counts_artists_releases_files_and_folders_from_the_ledger_alone():
    conn = fresh()
    a = conn.execute("INSERT INTO artist(name, norm_name, mbid, tidal_match) VALUES ('Linked', 'linked', ?, 'auto')", (ARTIST_MBID,)).lastrowid
    b = conn.execute("INSERT INTO artist(name, norm_name, tidal_match) VALUES ('Bare', 'bare', 'none')").lastrowid
    v = conn.execute("INSERT INTO artist(name, norm_name) VALUES ('Various Artists', 'various artists')").lastrowid
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('Nobody Owned', 'nobody owned')")
    r1 = conn.execute("INSERT INTO release(artist_id, title, norm_title, type, release_date, cover) VALUES (?, 'One', 'one', 'album', '2000-01-01', 'u')", (a,)).lastrowid
    r2 = conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, 'Two', 'two', 'album')", (b,)).lastrowid
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, 'Unowned', 'unowned', 'album')", (b,))
    conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, 'mb', ?)", (r1, GROUP))
    for aid, rid, path, art, date in ((a, r1, "Linked/One/1.flac", 1, "2000"), (b, r2, "Bare/Two/1.flac", 0, ""),
                                      (b, r2, "Bare/Two/2.flac", 0, "")):
        rec = conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, 't', 't')", (aid,)).lastrowid
        conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, ?, 't')", (rid, rec, path[-6]))
        conn.execute("INSERT INTO file(path, artist_id, recording_id, tag_album, tag_date, has_art) VALUES (?, ?, ?, 'x', ?, ?)",
                     (path, aid, rec, date, art))
    conn.execute("INSERT INTO file(path, artist_id) VALUES ('Various/Mix/1.flac', ?)", (v,))
    conn.commit()
    res = metadata.audit(conn)
    assert res["artists"]["owned"] == 2 and res["artists"]["no_mbid"] == 1
    assert res["artists"]["no_mbid_by_tidal_match"] == {"none": 1} and res["artists"]["no_mbid_examples"] == ["Bare"]
    assert res["releases"] == {"owned": 2, "no_date": 1, "no_tidal_cover": 1, "no_mb": 1, "no_cover_at_all": 1}
    assert res["files"]["total"] == 4 and res["files"]["unlinked"] == 1 and res["files"]["no_art"] == 3
    assert res["folders"]["total"] == 3 and res["folders"]["skipped"] == 1 and res["folders"]["no_embedded_art"] == 1
    assert res["folders"]["no_embedded_art_examples"] == ["Bare / x"]
    assert "Bare" in metadata.format_audit(res)


@needs_ffmpeg
def test_audit_folders_reads_the_disk_and_writes_a_csv_that_never_replaces(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn, n=2, genre="Rock", date="1972")
    seed_library(tmp_path, conn, album="Bare", n=1)
    (lib / "Neil Young" / "Bare" / "Cover.JPG").write_bytes(JPEG)
    rows = {r["album"]: r for r in metadata.audit_folders(conn, lib)}
    assert rows["Harvest"]["year"] == "1972" and rows["Harvest"]["genre"] == "Rock" and not rows["Harvest"]["folder_picture"]
    assert rows["Bare"]["folder_picture"] and not rows["Bare"]["embedded_art"] and rows["Bare"]["year"] == ""
    sm = metadata.summarize_folders(list(rows.values()))
    assert sm["no_cover"] == 1 and sm["picture_but_no_embedded"] == 1 and sm["no_year"] == 1 and sm["no_genre"] == 1
    out = tmp_path / "r.csv"
    metadata.write_csv(list(rows.values()), out)
    assert out.read_text().splitlines()[0].startswith("artist,album,dir")
    with pytest.raises(FileExistsError):
        metadata.write_csv([], out)


# ---- folders ----

def test_folders_group_by_directory_name_the_release_and_skip_mixed_or_various_ones(tmp_path):
    conn = fresh()
    aid = conn.execute("INSERT INTO artist(name, norm_name) VALUES ('Neil Young', 'neil young')").lastrowid
    vid = conn.execute("INSERT INTO artist(name, norm_name) VALUES ('Various Artists', 'various artists')").lastrowid
    rid = conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, 'Harvest', 'harvest', 'album')", (aid,)).lastrowid
    single = conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, 'Single', 'single', 'single')", (aid,)).lastrowid
    for i in range(4):
        rec = conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, 't', 't')", (aid,)).lastrowid
        conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, ?, 't')", (rid, rec, i))
        if i == 0:
            conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, 1, 't')", (single, rec))
        conn.execute("INSERT INTO file(path, artist_id, recording_id, tag_album) VALUES (?, ?, ?, 'Harvest (Remastered)')",
                     (f"Neil Young/Harvest/{i}.flac", aid, rec))
    for i, alb in enumerate(["A", "B", "C", "D"]):
        conn.execute("INSERT INTO file(path, artist_id, tag_album) VALUES (?, ?, ?)", (f"Neil Young/Dump/{i}.flac", aid, alb))
    conn.execute("INSERT INTO file(path, artist_id, tag_album) VALUES ('Va/Mix/1.flac', ?, 'Mix')", (vid,))
    conn.execute("INSERT INTO file(path, artist_id) VALUES ('Neil Young/Untitled/1.flac', ?)", (aid,))
    conn.commit()
    by = {f.dir: f for f in metadata.folders(conn)}
    h = by["Neil Young/Harvest"]
    assert h.release_id == rid and h.title == "Harvest (Remastered)" and not h.skip      # the album, not the single
    assert by["Neil Young/Dump"].skip == "several albums in one folder"
    assert by["Va/Mix"].skip == "Various Artists" and by["Neil Young/Untitled"].skip == "no album title"
    assert [f.dir for f in metadata.folders(conn, "NEIL young") if not f.skip] == ["Neil Young/Harvest"]


# ---- planning and writing ----

def plan(conn, lib, mb, caa, **opts):
    f = next(f for f in metadata.folders(conn) if f.title == "Harvest")
    return metadata.plan_folder(conn, lib, f, metadata.Options(**opts), mb, caa)


@needs_ffmpeg
def test_a_dry_run_plans_the_cover_and_writes_nothing(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    before = {p: p.read_bytes() for p in lib.rglob("*.flac")}
    mb, caa = FakeMB([hit()], INFO), FakeArchive()
    p = plan(conn, lib, mb, caa, tags=True, embed=True)
    assert p.status == "matched" and p.group == GROUP and p.cover == JPEG and p.cover_source == "archive"
    assert p.need == {"cover", "embed", "date", "genre", "release_date"}
    assert p.date == "1972-02-14" and p.genre == "Folk Rock" and p.release_date == "1972-02-14" and p.write_group
    assert any("cover.jpg" in a for a in p.actions()) and any("genre Folk Rock in 2 file" in a for a in p.actions())
    assert {p: p.read_bytes() for p in lib.rglob("*.flac")} == before and not (lib / "Neil Young" / "Harvest" / "cover.jpg").exists()
    assert conn.execute("SELECT release_date FROM release").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM release_source").fetchone()[0] == 0


@needs_ffmpeg
def test_execute_writes_cover_tags_and_ledger_and_a_second_run_finds_nothing(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    log = []
    p = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(), tags=True, embed=True)
    res = metadata.apply_folder(conn, lib, p, log.append)
    d = lib / "Neil Young" / "Harvest"
    assert res["cover"] and (d / "cover.jpg").read_bytes() == JPEG and len(res["files"]) == 2 and not res["errors"]
    for f in sorted(d.glob("*.flac")):
        t = mutagen.flac.FLAC(f)
        assert t["date"] == ["1972-02-14"] and t["genre"] == ["Folk Rock"] and t["title"] and t.pictures[0].data == JPEG
    assert conn.execute("SELECT release_date FROM release").fetchone()[0] == "1972-02-14"
    assert conn.execute("SELECT provider, provider_ref FROM release_source").fetchall()[0][:] == ("mb", GROUP)
    assert {r["has_art"] for r in conn.execute("SELECT has_art FROM file")} == {1}        # the ledger followed the files
    assert {r["tag_date"] for r in conn.execute("SELECT tag_date FROM file")} == {"1972-02-14"}
    assert len(log) == 3 and {e["field"] if isinstance(e["field"], str) else tuple(e["field"]) for e in log} >= {"cover"}
    mb2, caa2 = FakeMB([hit()], INFO), FakeArchive()
    again = plan(conn, lib, mb2, caa2, tags=True, embed=True)
    assert again.status == "complete" and not again.actions() and mb2.searches == 0 and caa2.asked == []   # no network when complete


@needs_ffmpeg
def test_nothing_that_is_already_there_is_changed(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn, date="1971", genre="Mine")
    d = lib / "Neil Young" / "Harvest"
    (d / "folder.png").write_bytes(PNG)
    conn.execute("UPDATE release SET release_date = '1972-02-01' WHERE id = ?", (rid,))
    before = {p: p.read_bytes() for p in d.glob("*.flac")}
    mb, caa = FakeMB([hit()], INFO), FakeArchive()
    p = plan(conn, lib, mb, caa, tags=True)
    assert p.status == "complete" and not p.actions() and mb.searches == 0 and caa.asked == []
    p = plan(conn, lib, mb, caa, tags=True, embed=True)       # the picture exists: embed it from the folder, no network
    assert p.need == {"embed"} and p.cover == PNG and p.cover_source == "folder" and caa.asked == [] and mb.searches == 0
    metadata.apply_folder(conn, lib, p)
    t = mutagen.flac.FLAC(next(d.glob("*.flac")))
    assert t["date"] == ["1971"] and t["genre"] == ["Mine"] and t.pictures[0].mime == "image/png"
    assert conn.execute("SELECT release_date FROM release").fetchone()[0] == "1972-02-01"
    assert [p.name for p in d.iterdir() if p.suffix != ".flac"] == ["folder.png"]       # no cover.jpg beside the folder.png


@needs_ffmpeg
def test_an_existing_cover_file_is_never_replaced(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "cover.jpg").write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        metadata.write_new(d / "cover.jpg", JPEG)
    assert (d / "cover.jpg").read_bytes() == b"mine" and [p.name for p in d.iterdir()] == ["cover.jpg"]


@needs_ffmpeg
@pytest.mark.parametrize("hits, status", [
    ([], "no-match"),
    ([hit(score=70)], "no-match"),                                   # too weak
    ([hit(title="Harvest Moon")], "no-match"),                       # another album
    ([hit(artist="Neil Diamond", ids=("x",))], "no-match"),          # another artist
    ([hit(group=GROUP), hit(group=GROUP2)], "ambiguous"),            # two release groups fit: never a guess
])
def test_a_doubtful_musicbrainz_match_writes_nothing(tmp_path, hits, status):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    caa = FakeArchive()
    p = plan(conn, lib, FakeMB(hits, INFO), caa, tags=True)
    assert p.status == status and not p.actions() and caa.asked == [] and p.group is None


@needs_ffmpeg
def test_the_same_release_group_listed_twice_is_one_match_and_an_artist_alias_counts(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    conn.execute("INSERT INTO artist_alias(alias_norm, artist_id) VALUES ('neil young & crazy horse', ?)", (aid,))
    p = plan(conn, lib, FakeMB([hit(), hit(), hit(artist="Neil Young & Crazy Horse", ids=())], INFO), FakeArchive())
    assert p.status == "matched" and p.group == GROUP


@needs_ffmpeg
def test_the_ledgers_own_musicbrainz_link_is_used_without_a_search(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, 'mb', ?)", (rid, GROUP2))
    mb = FakeMB([], INFO)
    p = plan(conn, lib, mb, FakeArchive())
    assert p.group == GROUP2 and mb.searches == 0 and not p.write_group


@needs_ffmpeg
def test_no_front_cover_at_the_archive_keeps_the_tags_and_says_so(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    p = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(None), tags=True, embed=True)
    assert "cover" not in p.need and "embed" not in p.need and "no front cover" in p.note
    assert p.date == "1972-02-14" and any("genre" in a for a in p.actions()) and not any("cover" in a for a in p.actions())


@needs_ffmpeg
def test_a_folder_with_no_linked_release_still_gets_its_cover_and_tags(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn, link=False)
    p = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(), tags=True)
    assert p.folder.release_id is None and p.cover and p.date and not p.write_group and "release_date" not in p.need
    res = metadata.apply_folder(conn, lib, p)
    assert res["cover"] and len(res["files"]) == 2 and res["ledger"] == []


@needs_ffmpeg
def test_a_file_that_cannot_be_written_is_reported_and_the_others_go_on(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    p = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(), tags=True)
    bad = lib / "Neil Young" / "Harvest" / "01.flac"
    bad.write_bytes(b"gone bad since the plan")
    res = metadata.apply_folder(conn, lib, p)
    assert res["files"] == ["Neil Young/Harvest/02.flac"] and len(res["errors"]) == 1 and res["cover"]


# ---- the commands ----

@needs_ffmpeg
def test_cli_audit_prints_counts_and_the_csv(env, capsys):
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    lib, aid, rid = seed_library(env, conn)
    conn.close()
    assert cli.main(["metadata", "audit", "--library", str(lib), "--csv", str(env / "o.csv")]) == 0
    out = capsys.readouterr().out
    assert "Artists: 1 with files; 1 have no MusicBrainz id" in out and "On disk (1 folders" in out and (env / "o.csv").exists()
    assert cli.main(["metadata", "audit", "--library", str(lib), "--csv", str(env / "o.csv")]) == 2     # never replaced
    assert cli.main(["metadata", "audit", "--csv", str(env / "n.csv")]) == 2                              # a csv needs the library


@needs_ffmpeg
def test_cli_fill_dry_run_then_execute_with_backup_and_log(env, capsys, monkeypatch):
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    lib, aid, rid = seed_library(env, conn)
    conn.close()
    monkeypatch.setenv("CADENCE_BACKUP_DIR", str(env / "bk"))
    monkeypatch.setattr(MusicBrainz, "search_releases", lambda self, q, **kw: [hit()])
    monkeypatch.setattr(MusicBrainz, "release_group", lambda self, mbid: INFO)
    monkeypatch.setattr(CoverArt, "front", lambda self, group, size=500: JPEG)
    assert cli.main(["metadata", "fill", "--library", str(lib), "--tags"]) == 0
    out = capsys.readouterr().out
    assert "(dry run)" in out and "would cover.jpg" in out and "add --execute" in out
    assert not (lib / "Neil Young" / "Harvest" / "cover.jpg").exists() and not (env / "bk").exists()
    assert cli.main(["metadata", "fill", "--library", str(lib), "--tags", "--embed", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "ledger backed up to" in out and "covers written 1" in out and "files changed 2" in out
    assert (lib / "Neil Young" / "Harvest" / "cover.jpg").read_bytes() == JPEG
    backups = sorted(p.name for p in (env / "bk").iterdir())
    assert any(n.startswith("metadata-fill-") and n.endswith(".db") for n in backups) and any(n.endswith(".jsonl") for n in backups)
    journal = next((env / "bk").glob("*.jsonl")).read_text().splitlines()
    assert json.loads(journal[0])["field"] == "cover" and len(journal) == 3
    conn = db.connect(env / "c.db")
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'metadata.fill'").fetchone()[0] == 1
    conn.close()
    assert cli.main(["metadata", "fill", "--library", str(lib), "--tags", "--embed", "--execute"]) == 0
    assert "complete 1" in capsys.readouterr().out          # a second run finds the folder complete


def test_cli_fill_needs_a_library_and_something_to_do(env, capsys):
    assert cli.main(["metadata", "fill"]) == 2
    assert cli.main(["metadata", "fill", "--library", str(env), "--no-covers"]) == 2


@needs_ffmpeg
def test_cli_fill_waits_and_retries_when_musicbrainz_is_busy_and_limit_counts_only_real_lookups(env, capsys, monkeypatch):
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    lib, aid, rid = seed_library(env, conn, album="Harvest")
    seed_library(env, conn, album="Complete", link=False)
    seed_library(env, conn, album="Second", link=False)
    d = lib / "Neil Young" / "Complete"
    (d / "cover.jpg").write_bytes(JPEG)                    # nothing to fetch: must not use up --limit
    conn.close()
    calls = {"n": 0}

    def search(self, q, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_error(503)
        return [hit(title=kw["album"])]
    monkeypatch.setattr(MusicBrainz, "search_releases", search)
    monkeypatch.setattr(MusicBrainz, "release_group", lambda self, mbid: INFO)
    monkeypatch.setattr(CoverArt, "front", lambda self, group, size=500: JPEG)
    slept = []
    monkeypatch.setattr(cli.time, "sleep", slept.append)
    assert cli.main(["metadata", "fill", "--library", str(lib), "--limit", "1"]) == 0
    out = capsys.readouterr().out
    assert "MusicBrainz is busy (HTTP 503)" in out and slept == [cli.MB_BUSY_WAIT]
    assert calls["n"] == 2 and "would cover.jpg" in out and "error" not in out.splitlines()[-1]     # retried, then stopped at the limit


@needs_ffmpeg
def test_audit_on_a_ledger_with_clustered_recordings_counts_owned_releases_once(tmp_path):
    conn = fresh()
    aid = conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')").lastrowid
    canon = conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, 't', 't')", (aid,)).lastrowid
    dup = conn.execute("INSERT INTO recording(artist_id, title, norm_title, canon_id) VALUES (?, 't', 't', ?)", (aid, canon)).lastrowid
    albums = [conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (?, ?, ?, 'album')", (aid, n, n)).lastrowid
              for n in ("X", "Y")]
    conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, 1, 't')", (albums[0], canon))
    conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, 1, 't')", (albums[1], dup))
    conn.execute("INSERT INTO file(path, artist_id, recording_id, tag_album) VALUES ('A/X/1.flac', ?, ?, 'X')", (aid, canon))
    conn.commit()
    assert metadata.audit(conn)["releases"]["owned"] == 2     # the same song on a second release counts as owned there too
    assert conn.execute("SELECT COUNT(*) FROM sqlite_temp_master WHERE name = 'owned_rel'").fetchone()[0] == 0


@needs_ffmpeg
def test_no_ledger_leaves_release_dates_and_links_alone_and_only_covers_remain(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)                 # no folder picture, release has no date
    p = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(), ledger=False)
    assert p.need == {"cover"} and not p.write_group and p.release_date is None
    metadata.apply_folder(conn, lib, p)
    assert (lib / "Neil Young" / "Harvest" / "cover.jpg").exists()
    assert conn.execute("SELECT release_date FROM release").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM release_source").fetchone()[0] == 0
    assert all(not mutagen.flac.FLAC(f).pictures for f in (lib / "Neil Young" / "Harvest").glob("*.flac"))   # no embed, no tags
    done = plan(conn, lib, FakeMB([hit()], INFO), FakeArchive(), ledger=False)
    assert done.status == "complete"                              # with the cover there, nothing is left to fetch


@needs_ffmpeg
def test_audit_folders_counts_a_folder_as_covered_when_any_file_has_art_not_just_the_first(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn, n=3)
    f = embed.fill(lib / "Neil Young" / "Harvest" / "03.flac", cover=JPEG)       # only the LAST file carries a picture
    assert f == {"art": True}
    row = metadata.audit_folders(conn, lib)[0]
    assert row["embedded_art"] is True and row["year"] == ""


@needs_ffmpeg
def test_cli_fill_falls_back_to_the_ledgers_tidal_cover_when_musicbrainz_has_no_match(env, capsys, monkeypatch):
    from cadence.catalog import onadd
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    lib, aid, rid = seed_library(env, conn)
    conn.close()
    monkeypatch.setattr(MusicBrainz, "search_releases", lambda self, q, **kw: [])          # MusicBrainz does not know it
    monkeypatch.setattr(onadd, "tidal_cover", lambda conn, opener=None: lambda folder: JPEG)
    assert cli.main(["metadata", "fill", "--library", str(lib), "--no-ledger"]) == 0
    assert "would cover.jpg from Tidal" in capsys.readouterr().out
