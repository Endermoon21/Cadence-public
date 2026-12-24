"""Metadata when an album is added: the folders a grab placed get a cover, year, genre and release date (catalog/onadd.py),
and the Add page's artists without a photo borrow their albums' covers (catalog/suggest.py). No network, a tiny ffmpeg-made
library, a fake MusicBrainz and a fake archive."""
import urllib.error

import mutagen.flac
import pytest

from cadence import cli
from cadence.catalog import metadata, onadd
from cadence.catalog.suggest import merge
from cadence.fetch import lock
from tests.test_metadata import (GROUP, INFO, JPEG, PNG, FakeArchive, FakeMB, fresh, hit, needs_ffmpeg, seed_library)

TIDAL_UUID = "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9"


class Reply:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]


def tidal(data=JPEG):
    asked = []

    def opener(req, timeout=None):
        asked.append(req.full_url)
        if isinstance(data, Exception):
            raise data
        return Reply(data)
    opener.asked = asked
    return opener


def run(conn, lib, mb, caa, dirs=("Neil Young/Harvest",), **kw):
    out = []
    res = onadd.fill_placed(conn, lib, list(dirs), mb=mb, caa=caa, out=out.append, sleep=lambda s: None, **kw)
    return res, out


@needs_ffmpeg
def test_a_placed_album_gets_cover_year_genre_and_ledger_date(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    res, out = run(conn, lib, FakeMB([hit()], INFO), FakeArchive())
    d = lib / "Neil Young" / "Harvest"
    assert (d / "cover.jpg").read_bytes() == JPEG
    for f in d.glob("*.flac"):
        t = mutagen.flac.FLAC(f)
        assert t["date"] == ["1972-02-14"] and t["genre"] == ["Folk Rock"] and not t.pictures     # embedding is off by default
    assert conn.execute("SELECT release_date FROM release").fetchone()[0] == "1972-02-14"
    assert (res["folders"], res["covers"], res["tags"], res["ledger"], res["errors"]) == (1, 1, 2, 2, [])
    assert any("Neil Young / Harvest" in line and "cover.jpg from the Cover Art Archive" in line for line in out)


@needs_ffmpeg
def test_embedding_the_cover_is_a_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("CADENCE_FILL_ON_ADD_EMBED", "1")
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    run(conn, lib, FakeMB([hit()], INFO), FakeArchive())
    assert all(mutagen.flac.FLAC(f).pictures[0].data == JPEG for f in (lib / "Neil Young" / "Harvest").glob("*.flac"))


@needs_ffmpeg
def test_an_album_the_archive_lacks_gets_its_tidal_cover_and_the_tags_still_go_in(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    conn.execute("UPDATE release SET cover = ? WHERE id = ?", (TIDAL_UUID, rid))
    conn.commit()
    caa, opener = FakeArchive(None), tidal(PNG)
    res, out = run(conn, lib, FakeMB([hit()], INFO), caa, opener=opener)
    d = lib / "Neil Young" / "Harvest"
    assert (d / "cover.png").read_bytes() == PNG and not (d / "cover.jpg").exists()
    assert opener.asked == ["https://resources.tidal.com/images/0a1b2c3d/4e5f/6071/8293/a4b5c6d7e8f9/640x640.jpg"]
    assert mutagen.flac.FLAC(next(d.glob("*.flac")))["genre"] == ["Folk Rock"]
    assert any("cover.png from Tidal" in line for line in out)


@needs_ffmpeg
def test_an_album_musicbrainz_does_not_know_still_gets_the_tidal_cover(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    conn.execute("UPDATE release SET cover = ? WHERE id = ?", (TIDAL_UUID, rid))
    conn.commit()
    res, _ = run(conn, lib, FakeMB([], None), FakeArchive(), opener=tidal())
    assert (lib / "Neil Young" / "Harvest" / "cover.jpg").read_bytes() == JPEG and res["covers"] == 1 and res["tags"] == 0


@needs_ffmpeg
def test_a_tidal_cover_that_is_not_a_picture_or_will_not_load_is_ignored(tmp_path):
    for bad in (b"<html>nope</html>", urllib.error.URLError("down")):
        conn = fresh()
        lib, aid, rid = seed_library(tmp_path / str(type(bad)), conn)
        conn.execute("UPDATE release SET cover = ? WHERE id = ?", (TIDAL_UUID, rid))
        conn.commit()
        res, _ = run(conn, lib, FakeMB([], None), FakeArchive(), opener=tidal(bad))
        assert not (lib / "Neil Young" / "Harvest" / "cover.jpg").exists() and res["covers"] == 0 and res["errors"] == []


@needs_ffmpeg
def test_nothing_already_there_is_overwritten_and_only_the_placed_folders_are_touched(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    other, _, _ = seed_library(tmp_path / "o", conn, album="After the Gold Rush")
    (lib / "Neil Young" / "Harvest" / "cover.jpg").write_bytes(b"mine")
    mb = FakeMB([hit()], INFO)
    run(conn, lib, mb, FakeArchive())
    assert (lib / "Neil Young" / "Harvest" / "cover.jpg").read_bytes() == b"mine"
    assert not any((other / "Neil Young" / "After the Gold Rush").glob("cover.*"))
    assert mb.searches == 1                          # one album asked, the other left alone


@needs_ffmpeg
def test_a_busy_musicbrainz_is_retried_once_then_reported_without_failing(tmp_path):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)

    class Busy(FakeMB):
        def search_releases(self, *a, **k):
            self.searches += 1
            raise urllib.error.HTTPError("https://x", 503, "busy", {}, None)
    mb = Busy()
    res, out = run(conn, lib, mb, FakeArchive())
    assert mb.searches == 2 and res["errors"] and "HTTPError" in res["errors"][0]
    assert not (lib / "Neil Young" / "Harvest" / "cover.jpg").exists()
    assert any(line.startswith("metadata: ") for line in out)


@needs_ffmpeg
def test_a_held_fetch_lock_leaves_the_album_for_a_later_fill(tmp_path, monkeypatch):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)

    def never(conn, **kw):
        raise lock.Busy("held")
    monkeypatch.setattr(lock, "held", never)
    clock = iter(range(0, 10_000, 40)).__next__
    res = onadd.fill_placed(conn, lib, ["Neil Young/Harvest"], mb=FakeMB([hit()], INFO), caa=FakeArchive(),
                            out=lambda *_: None, sleep=lambda s: None, clock=clock)
    assert res["covers"] == 0 and "metadata fill" in res["errors"][0]


def test_unknown_folders_and_an_empty_list_are_quiet(tmp_path):
    conn = fresh()
    res, _ = run(conn, tmp_path, FakeMB(), FakeArchive(), dirs=["Nobody/Nothing"])
    assert res["folders"] == 0 and res["skipped"] == ["Nobody/Nothing: not in the ledger"]
    assert run(conn, tmp_path, FakeMB(), FakeArchive(), dirs=[])[0]["folders"] == 0


def test_it_is_on_unless_switched_off():
    assert onadd.enabled({}) and onadd.enabled({"CADENCE_FILL_ON_ADD": "1"})
    assert not onadd.enabled({"CADENCE_FILL_ON_ADD": "0"}) and not onadd.enabled({"CADENCE_FILL_ON_ADD": "Off"})
    assert not onadd.options({}).embed and onadd.options({"CADENCE_FILL_ON_ADD_EMBED": "1"}).embed


@needs_ffmpeg
def test_the_grab_hook_fills_logs_and_can_be_turned_off(tmp_path, monkeypatch):
    conn = fresh()
    lib, aid, rid = seed_library(tmp_path, conn)
    monkeypatch.setenv("CADENCE_LIBRARY", str(lib))
    monkeypatch.setattr(cli.MusicBrainz, "search_releases", lambda self, q, **kw: [hit()])
    monkeypatch.setattr(cli.MusicBrainz, "release_group", lambda self, mbid: INFO)
    from cadence.sources import coverart
    monkeypatch.setattr(coverart.CoverArt, "front", lambda self, group, size=500: JPEG)
    monkeypatch.setenv("CADENCE_FILL_ON_ADD", "0")
    assert cli._fill_placed(conn, ["Neil Young/Harvest"], out=lambda *_: None) is None
    assert not (lib / "Neil Young" / "Harvest" / "cover.jpg").exists()
    monkeypatch.delenv("CADENCE_FILL_ON_ADD")
    res = cli._fill_placed(conn, ["Neil Young/Harvest"], out=lambda *_: None)
    assert res["covers"] == 1 and (lib / "Neil Young" / "Harvest" / "cover.jpg").exists()
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'album.metadata'").fetchone()[0] == 1
    assert cli._fill_placed(conn, [], out=lambda *_: None) is None


# ---- the Add page's search answer ----

def test_an_artist_nobody_has_a_photo_of_is_drawn_from_their_albums_covers():
    people = {"musicbrainz": [{"name": "Neil Young", "detail": "CA"}, {"name": "Neil Photo", "detail": None, "art": "t/" + TIDAL_UUID}]}
    albums = {"musicbrainz": [{"title": "Harvest", "artist": "Neil Young", "year": "1972", "art": "g/" + GROUP},
                              {"title": "Zuma", "artist": "Neil Young & Crazy Horse", "year": "1975", "art": "g/" + GROUP[::-1]}],
              "tidal": [{"title": "Harvest", "artist": "Neil Young", "art": "t/" + TIDAL_UUID}]}
    rows = merge("all", "neil", {s: people.get(s, []) + albums.get(s, []) for s in set(people) | set(albums)})
    neil = next(r for r in rows if r["kind"] == "artist" and r["name"] == "Neil Young")
    assert neil["art"] and all(a[0] in "tg" for a in neil["art"]) and len(neil["art"]) <= 3
    assert next(r for r in rows if r["kind"] == "artist" and r["name"] == "Neil Photo")["art"] == ["t/" + TIDAL_UUID]


def test_an_artist_with_no_matching_albums_stays_without_art():
    rows = merge("all", "low", {"musicbrainz": [{"name": "Low", "detail": None}, {"title": "Harvest", "artist": "Neil Young", "art": "g/" + GROUP}]})
    assert "art" not in next(r for r in rows if r["kind"] == "artist")
