"""Album art for the web UI: the Tidal CDN and local files, a disk cache, load limits, the route and the pages. Real
ffmpeg for the resize (tests that need it are marked), a fake http and fake clocks; no network."""
import datetime as dt
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path

import mutagen.flac
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
from fastapi.testclient import TestClient  # noqa: E402

from cadence.card.fiio import is_baseline_jpeg  # noqa: E402
from cadence.ledger import db  # noqa: E402
from cadence.web import artwork, create_app  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
UUID = "ab12cd34-ef56-7890-abcd-ef1234567890"
UUID2 = "00000000-1111-2222-3333-444444444444"
URL = "https://resources.tidal.com/images/ab12cd34/ef56/7890/abcd/ef1234567890/320x320.jpg"
CDN_JPEG = b"\xff\xd8\xff" + b"cdn" * 40


def sh(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


def make_jpeg(path: Path, size="500x500"):
    sh("-f", "lavfi", "-i", f"testsrc=size={size}", "-frames:v", "1", "-q:v", "5", str(path))
    return path.read_bytes()


def dims(data: bytes, tmp: Path) -> str:
    (tmp / "probe.jpg").write_bytes(data)
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                           "-of", "csv=p=0", str(tmp / "probe.jpg")], capture_output=True, text=True).stdout.strip()


class Resp:
    def __init__(self, status=200, body=CDN_JPEG, on_chunk=None):
        self.status_code, self.body, self.closed, self.on_chunk = status, body, False, on_chunk

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            if self.on_chunk:
                self.on_chunk()
            yield self.body[i:i + n]

    def close(self):
        self.closed = True


class Http:
    """requests-like `get` that records every call and answers from a script (the last answer repeats)."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers or [Resp()]), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


class Clock:
    """Wall clock (miss and marker ages) and a separate monotonic clock (the CDN gap); sleeping moves both."""

    def __init__(self):
        self.t, self.m, self.sleeps = 1_800_000_000.0, 100.0, []

    def now(self):
        return self.t

    def mono(self):
        return self.m

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s
        self.m += s

    def advance(self, s):
        self.t += s
        self.m += s


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture(autouse=True)
def fresh_warning_flag(monkeypatch):
    monkeypatch.setattr(artwork, "_WARNED", False)


def ledger(path=":memory:", cover=UUID, files=(), num_tracks=None, tracks=1):
    """One artist and release 1 (cover uuid, `tracks` tracks on recordings 1..tracks); the files are linked to those
    recordings in turn."""
    conn = db.connect(str(path))
    db.migrate(conn)
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type, cover, num_tracks) "
                 "VALUES (1, 'R', 'r', 'album', ?, ?)", (cover, num_tracks))
    for i in range(1, tracks + 1):
        conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (1, ?, ?)", (f"T{i}", f"t{i}"))
        conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (1, ?, ?, ?)", (i, i, f"T{i}"))
    for n, f in enumerate(files):
        conn.execute("INSERT INTO file(path, recording_id, match) VALUES (?, ?, 'isrc')", (f, n % tracks + 1))
    conn.commit()
    return conn


def art(conn, tmp, http=None, clock=None, pacer=None, rid=1, library="UNSET", **kw):
    clock = clock or Clock()
    return artwork.release_art(conn, rid, library=tmp / "lib" if library == "UNSET" else library,
                               covers_dir=tmp / "covers", ffmpeg=FFMPEG, http=http or Http(), now=clock.now,
                               sleep=clock.sleep, pacer=pacer or artwork.Pacer(mono=clock.mono), **kw)


def album(tmp, name="Artist/Album", cover=True, flac=True):
    d = tmp / "lib" / name
    d.mkdir(parents=True)
    if flac:
        sh("-f", "lavfi", "-i", "sine=duration=1", "-c:a", "flac", str(d / "01 - Song.flac"))
    if cover:
        make_jpeg(d / "cover.jpg", "600x400")
    return d


def stamp(tmp, name, clock):
    """Marker files carry the real mtime; the tests' clock is fake, so line them up."""
    os.utime(tmp / "covers" / name, (clock.t, clock.t))


def names(tmp):
    return sorted(p.name for p in (tmp / "covers").iterdir()) if (tmp / "covers").exists() else []


# ---- local art ----

@needs_ffmpeg
def test_a_folder_cover_is_found_and_resized_to_a_square_baseline_320(tmp_path):
    album(tmp_path)
    http = Http()
    out = art(ledger(cover=None, files=["Artist/Album/01 - Song.flac"]), tmp_path, http)
    assert is_baseline_jpeg(out) and dims(out, tmp_path) == "320,320"
    assert http.calls == []                                      # no uuid: nothing to ask the CDN
    assert (tmp_path / "covers" / "1.jpg").read_bytes() == out
    assert (tmp_path / "covers" / "1.src").read_text() == "local\n"
    assert oct((tmp_path / "covers").stat().st_mode & 0o777) == oct(0o755)
    assert names(tmp_path) == ["1.jpg", "1.src"]                 # no temp file left behind


@needs_ffmpeg
def test_embedded_flac_art_is_used_when_the_folder_has_no_cover(tmp_path):
    d = album(tmp_path, cover=False)
    pic = mutagen.flac.Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", make_jpeg(tmp_path / "e.jpg", "400x400")
    f = mutagen.flac.FLAC(d / "01 - Song.flac")
    f.add_picture(pic)
    f.save()
    out = art(ledger(cover=None, files=["Artist/Album/01 - Song.flac"]), tmp_path)
    assert is_baseline_jpeg(out) and dims(out, tmp_path) == "320,320"


@needs_ffmpeg
def test_a_file_linked_through_a_recording_cluster_counts_as_owned(tmp_path):
    album(tmp_path)
    conn = ledger(cover=None)
    conn.execute("INSERT INTO recording(artist_id, title, norm_title, canon_id) VALUES (1, 'T (remaster)', 't', 1)")
    conn.execute("INSERT INTO file(path, recording_id, match) VALUES ('Artist/Album/01 - Song.flac', 2, 'isrc')")
    assert art(conn, tmp_path) is not None


@needs_ffmpeg
def test_owned_files_without_art_are_not_retried_for_10_minutes_but_files_added_later_work(tmp_path, clock, monkeypatch):
    conn = ledger(cover=None, files=["Artist/Album/01 - Song.flac"])
    album(tmp_path, cover=False)
    assert art(conn, tmp_path, clock=clock) is None
    assert names(tmp_path) == ["1.nolocal"]
    stamp(tmp_path, "1.nolocal", clock)
    monkeypatch.setattr(artwork, "_local_art", lambda *a: pytest.fail("looked for local art again"))
    clock.advance(9 * 60)
    assert art(conn, tmp_path, clock=clock) is None
    monkeypatch.undo()
    make_jpeg(tmp_path / "lib/Artist/Album/cover.jpg")
    clock.advance(2 * 60)
    assert art(conn, tmp_path, clock=clock) is not None


def test_a_release_with_no_owned_files_leaves_no_marker_and_no_cache_dir(tmp_path):
    (tmp_path / "lib").mkdir()
    assert art(ledger(cover=None), tmp_path) is None
    assert not (tmp_path / "covers").exists()


@needs_ffmpeg
def test_paths_that_leave_the_library_are_never_read(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    make_jpeg(outside / "cover.jpg")
    sh("-f", "lavfi", "-i", "sine=duration=1", "-c:a", "flac", str(outside / "s.flac"))
    pic = mutagen.flac.Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", (outside / "cover.jpg").read_bytes()
    f = mutagen.flac.FLAC(outside / "s.flac")
    f.add_picture(pic)                                           # embedded art, so only the path check can stop it
    f.save()
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "link").symlink_to(outside)              # a folder that is a symlink out of the library
    album(tmp_path, "Real", cover=False)
    (tmp_path / "lib" / "Real" / "cover.jpg").symlink_to(outside / "cover.jpg")      # and a picture that is one
    for rel in ("../outside/s.flac", str(outside / "s.flac"), "link/s.flac", "Real/01 - Song.flac"):
        http = Http()
        assert art(ledger(cover=None, files=[rel]), tmp_path, http) is None, rel
        assert http.calls == []
        assert "1.jpg" not in names(tmp_path)


@needs_ffmpeg
def test_a_folder_needs_half_of_the_releases_own_files(tmp_path):
    d = album(tmp_path)
    (d / "02 - B.flac").write_bytes(b"")
    two = ["Artist/Album/01 - Song.flac", "Artist/Album/02 - B.flac"]
    assert art(ledger(cover=None, files=two, num_tracks=4, tracks=2), tmp_path) is not None       # 2 of 4: enough
    shutil.rmtree(tmp_path / "covers")
    for tracks, n_files, want in ((4, 1, False), (2, 1, True), (3, 1, False), (1, 1, True)):     # 1 of 4, 1 of 2, 1 of 3 ...
        shutil.rmtree(tmp_path / "covers", ignore_errors=True)
        got = art(ledger(cover=None, files=two[:n_files], num_tracks=tracks, tracks=2), tmp_path)
        assert (got is not None) == want, (tracks, n_files)


@needs_ffmpeg
def test_a_flat_folder_of_several_albums_does_not_lend_its_cover_to_one_release(tmp_path):
    d = album(tmp_path, "Misc")
    for i in range(9):
        (d / f"{i:02d} - Other.flac").write_bytes(b"")
    assert art(ledger(cover=None, files=["Misc/01 - Song.flac"], num_tracks=10), tmp_path) is None


@needs_ffmpeg
def test_folder_and_embedded_pictures_must_start_with_image_magic_and_be_small(tmp_path, monkeypatch):
    d = album(tmp_path, cover=False)
    (d / "cover.jpg").write_text("this is not a picture")
    conn = ledger(cover=None, files=["Artist/Album/01 - Song.flac"])
    monkeypatch.setattr(artwork, "card_cover", lambda *a, **k: pytest.fail("junk was handed to ffmpeg"))
    assert art(conn, tmp_path) is None
    f = mutagen.flac.FLAC(d / "01 - Song.flac")
    pic = mutagen.flac.Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", b"<html>not an image</html>"
    f.add_picture(pic)
    f.save()
    assert art(conn, tmp_path) is None
    make_jpeg(d / "cover.jpg")
    monkeypatch.setattr(artwork, "MAX_IMAGE_BYTES", 100)         # now a real picture, but too big to decode
    shutil.rmtree(tmp_path / "covers")
    assert art(conn, tmp_path) is None
    monkeypatch.undo()
    shutil.rmtree(tmp_path / "covers")
    assert art(conn, tmp_path) is not None


@needs_ffmpeg
def test_the_local_art_slots_limit_extraction_and_answer_busy(tmp_path):
    album(tmp_path)
    conn = ledger(cover=None, files=["Artist/Album/01 - Song.flac"])
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    assert art(conn, tmp_path, local_slots=slots, busy_wait=0.01) is artwork.BUSY
    assert names(tmp_path) == []                                 # busy is not a miss
    slots.release()
    assert art(conn, tmp_path, local_slots=slots, busy_wait=0.01) is not None
    assert slots.acquire(blocking=False)                         # the slot was given back


# ---- Tidal's CDN, first when the ledger has the uuid ----

@needs_ffmpeg
def test_the_cdn_comes_first_and_local_art_is_the_fallback(tmp_path, clock):
    album(tmp_path)
    conn = ledger(files=["Artist/Album/01 - Song.flac"])
    http = Http(Resp(404), Resp())
    local = art(conn, tmp_path, http, clock)                     # CDN says 404: the files give the art
    assert is_baseline_jpeg(local) and len(http.calls) == 1
    assert (tmp_path / "covers" / "1.src").read_text() == "local\n"
    assert (tmp_path / "covers" / "1.miss").read_text() == f"{UUID}\n86400\n"
    stamp(tmp_path, "1.miss", clock)
    assert art(conn, tmp_path, http, clock) == local and len(http.calls) == 1      # cached; the miss holds the CDN off
    shutil.rmtree(tmp_path / "covers")
    assert art(conn, tmp_path, http, clock) == CDN_JPEG          # the CDN has it now: exact art wins over the files
    assert (tmp_path / "covers" / "1.src").read_text() == f"tidal:{UUID}\n"


@needs_ffmpeg
def test_a_release_that_gets_a_uuid_later_switches_from_local_art_to_the_exact_art(tmp_path, clock):
    album(tmp_path)
    conn = ledger(cover=None, files=["Artist/Album/01 - Song.flac"])
    http = Http()
    local = art(conn, tmp_path, http, clock)
    assert local != CDN_JPEG and http.calls == []
    conn.execute("UPDATE release SET cover = ?", (UUID,))
    assert art(conn, tmp_path, http, clock) == CDN_JPEG and len(http.calls) == 1
    assert art(conn, tmp_path, http, clock) == CDN_JPEG and len(http.calls) == 1   # and then it is just cached


def test_the_cdn_url_comes_only_from_the_uuid_and_the_request_is_polite(tmp_path):
    http = Http(Resp())
    assert art(ledger(), tmp_path, http, library=None) == CDN_JPEG
    ((url, kw),) = http.calls
    assert url == URL
    assert kw == {"headers": {"User-Agent": "Cadence/0.1 (personal use)"}, "timeout": (5, 15),
                  "allow_redirects": False, "stream": True}
    assert http.answers[0].closed
    assert (tmp_path / "covers" / "1.jpg").read_bytes() == CDN_JPEG


@pytest.mark.parametrize("bad", ["../../etc/passwd", UUID.upper(), UUID + "/..", "x" * 36, "ab12cd34/ef56/7890/abcd/ef12"])
def test_a_tampered_cover_value_in_the_ledger_never_reaches_the_network(tmp_path, bad):
    http = Http()
    assert art(ledger(cover=bad), tmp_path, http, library=None) is None
    assert http.calls == []


DAY, SOON = 86400, 300


@pytest.mark.parametrize("answer, ttl", [
    (Resp(404), DAY), (Resp(403), DAY), (Resp(410), DAY),
    (Resp(500), SOON), (Resp(503), SOON), (Resp(302), SOON), (Resp(200, b"\x89PNG" + b"x" * 50), SOON), (Resp(200, b""), SOON),
    (Resp(200, b"\xff\xd8\xff" + b"x" * (2 * 1024 ** 2)), SOON), (ConnectionError("down"), SOON), (TimeoutError(), SOON)])
def test_only_definitive_cdn_answers_are_remembered_for_a_day(tmp_path, clock, answer, ttl):
    http, conn = Http(answer, Resp()), ledger()
    assert art(conn, tmp_path, http, clock, library=None) is None
    assert (tmp_path / "covers" / "1.miss").read_text() == f"{UUID}\n{ttl}\n"
    assert "1.jpg" not in names(tmp_path)
    os.utime(tmp_path / "covers" / "1.miss", (clock.t, clock.t))
    clock.advance(ttl - 60)
    assert art(conn, tmp_path, http, clock, library=None) is None
    assert len(http.calls) == 1                                  # still fresh: the CDN is not asked
    clock.advance(120)
    assert art(conn, tmp_path, http, clock, library=None) == CDN_JPEG
    assert len(http.calls) == 2


def test_a_miss_is_stale_once_the_ledger_has_a_different_uuid(tmp_path, clock):
    http, conn = Http(Resp(404), Resp()), ledger()
    assert art(conn, tmp_path, http, clock, library=None) is None
    conn.execute("UPDATE release SET cover = ?", (UUID2,))
    assert art(conn, tmp_path, http, clock, library=None) == CDN_JPEG
    assert http.calls[1][0].endswith("/00000000/1111/2222/3333/444444444444/320x320.jpg")
    assert not (tmp_path / "covers" / "1.miss").exists()         # a hit clears the old miss


def test_exactly_the_size_limit_is_accepted(tmp_path):
    body = b"\xff\xd8\xff" + b"x" * (2 * 1024 ** 2 - 3)
    assert art(ledger(), tmp_path, Http(Resp(body=body)), library=None) == body


def test_a_slow_cdn_body_is_cut_off_after_20_seconds(tmp_path, clock):
    slow = Resp(body=CDN_JPEG * 2000, on_chunk=lambda: clock.advance(9))      # 64 KiB chunks, 9 s each
    http = Http(slow)
    assert art(ledger(), tmp_path, http, clock, library=None) is None
    assert slow.closed and (tmp_path / "covers" / "1.miss").read_text() == f"{UUID}\n300\n"


def test_uncached_cdn_requests_are_spaced_by_at_least_0_3_seconds(tmp_path, clock):
    conn = ledger()
    for i, u in ((2, UUID2), (3, "11111111-1111-1111-1111-111111111111")):
        conn.execute("INSERT INTO release(artist_id, title, norm_title, type, cover) VALUES (1, 'S', 's', 'single', ?)", (u,))
    http, pacer = Http(), artwork.Pacer(mono=clock.mono)
    for rid in (1, 2, 2):
        art(conn, tmp_path, http, clock, pacer, rid=rid, library=None)
    assert len(http.calls) == 2                                  # the third is cached
    assert clock.sleeps == [pytest.approx(0.3)]                  # the first needs no wait, the second waits the gap
    clock.advance(5)                                             # a long pause: no wait at all
    art(conn, tmp_path, http, clock, pacer, rid=3, library=None)
    assert len(http.calls) == 3 and clock.sleeps == [pytest.approx(0.3)]


def test_the_gap_survives_a_clock_stepping_backwards(tmp_path, clock):
    conn = ledger()
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type, cover) VALUES (1, 'S', 's', 'single', ?)", (UUID2,))
    pacer = artwork.Pacer(mono=clock.mono)
    art(conn, tmp_path, Http(), clock, pacer, rid=1, library=None)
    clock.m -= 10_000                                            # a step back: the naive wait would be hours
    art(conn, tmp_path, Http(), clock, pacer, rid=2, library=None)
    assert clock.sleeps and max(clock.sleeps) <= 0.3


def test_a_request_that_cannot_get_the_cdn_turn_in_time_is_busy_not_a_miss(tmp_path):
    pacer, http = artwork.Pacer(), Http()
    go, release = threading.Event(), threading.Event()

    def holder():
        with pacer.lock:
            go.set()
            release.wait(5)
    t = threading.Thread(target=holder)
    t.start()
    go.wait(5)
    try:
        assert art(ledger(), tmp_path, http, pacer=pacer, library=None, busy_wait=0.02) is artwork.BUSY
    finally:
        release.set()
        t.join()
    assert http.calls == [] and names(tmp_path) == []            # nothing recorded: the next request tries again
    assert art(ledger(), tmp_path, http, pacer=pacer, library=None, busy_wait=0.02) == CDN_JPEG
    assert pacer.lock.acquire(blocking=False)                    # the lock was given back


def test_a_request_beyond_the_queue_is_busy_at_once_and_a_served_one_gives_its_place_back(tmp_path):
    pacer, http = artwork.Pacer(), Http()
    taken = [pacer.waiters.acquire(blocking=False) for _ in range(artwork.MAX_CDN_WAITERS)]
    assert all(taken)                                            # eight are already queued: the queue is full
    assert art(ledger(), tmp_path, http, pacer=pacer, library=None, busy_wait=5) is artwork.BUSY  # no waiting at all
    assert http.calls == [] and names(tmp_path) == []
    for _ in taken:
        pacer.waiters.release()
    assert art(ledger(), tmp_path, http, pacer=pacer, library=None, busy_wait=5) == CDN_JPEG
    assert pacer.waiters.acquire(blocking=False)                 # the served request returned its place
    pacer.waiters.release()


# ---- the cache ----

def test_a_cached_hit_takes_no_lock_no_ledger_and_no_http_and_a_non_jpeg_is_not_served(tmp_path):
    (tmp_path / "covers").mkdir()
    (tmp_path / "covers" / "7.jpg").write_bytes(b"\xff\xd8\xff cached")
    (tmp_path / "covers" / "8.jpg").write_bytes(b"<html>not a jpeg</html>")
    pacer, http = artwork.Pacer(), Http()
    with pacer.lock:                                             # even with the CDN lock held, a hit is served
        assert art(None, tmp_path, http, pacer=pacer, rid=7) == b"\xff\xd8\xff cached"
    assert art(None, tmp_path, http, rid=8) is None and art(None, tmp_path, http, rid=9) is None
    assert http.calls == []


def test_the_default_cache_dir_sits_beside_the_ledger_unless_overridden(tmp_path, monkeypatch):
    monkeypatch.delenv("CADENCE_COVERS", raising=False)
    assert artwork.covers_dir_default(tmp_path / "data" / "cadence.db") == tmp_path / "data" / "covers"
    monkeypatch.setenv("CADENCE_COVERS", str(tmp_path / "elsewhere"))
    assert artwork.covers_dir_default(tmp_path / "data" / "cadence.db") == tmp_path / "elsewhere"


def test_an_unwritable_cache_still_serves_the_art_and_warns_once(tmp_path, caplog):
    (tmp_path / "blocker").write_text("a file where the cache dir should go")
    conn = ledger()
    with caplog.at_level(logging.WARNING, logger="cadence.web"):
        for _ in range(2):
            assert artwork.release_art(conn, 1, library=None, covers_dir=tmp_path / "blocker" / "covers", ffmpeg=None,
                                       http=Http(), pacer=artwork.Pacer()) == CDN_JPEG
    assert [r.message for r in caplog.records if "cannot write" in r.message].__len__() == 1
    with caplog.at_level(logging.WARNING, logger="cadence.web"):
        create_app(str(tmp_path / "x.db"), covers_dir=tmp_path / "blocker" / "covers")
    assert any("not writable" in r.message for r in caplog.records)


# ---- the route and the pages ----

@pytest.fixture
def web(tmp_path):
    """Release 1 is owned (art in its folder), release 2 owns nothing; both are new, so they are on /new."""
    album(tmp_path)
    path = tmp_path / "cadence.db"
    conn = ledger(path, cover=None, files=["Artist/Album/01 - Song.flac"])
    today = dt.date.today().isoformat()
    conn.execute("UPDATE release SET release_date = ?, role = 'own'", (today,))
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type, cover, release_date) "
                 "VALUES (1, 'Nothing', 'nothing', 'album', NULL, ?)", (today,))
    conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (1, 'U', 'u')")
    conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (2, 2, 1, 'U')")
    conn.commit()
    conn.close()
    http = Http()
    app = create_app(str(path), library_dir=tmp_path / "lib", covers_dir=tmp_path / "covers", art_http=http)
    return TestClient(app), http


@needs_ffmpeg
def test_cover_route_serves_a_jpeg_with_cache_headers_and_an_etag(web):
    c, http = web
    r = c.get("/cover/1.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and is_baseline_jpeg(r.content)
    assert r.headers["cache-control"] == "public, max-age=604800"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["etag"].startswith('"')
    again = c.get("/cover/1.jpg")                                # from the disk cache now
    assert again.content == r.content and again.headers["etag"] == r.headers["etag"]
    assert c.get("/cover/1.jpg", headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert http.calls == []


@needs_ffmpeg
def test_the_web_app_reads_the_library_for_art_only_when_asked(tmp_path, monkeypatch):
    album(tmp_path)
    path = tmp_path / "cadence.db"
    ledger(path, cover=None, files=["Artist/Album/01 - Song.flac"]).close()
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    monkeypatch.delenv("CADENCE_COVERS_LOCAL", raising=False)
    off = TestClient(create_app(str(path), covers_dir=tmp_path / "c1", art_http=Http()))
    assert off.get("/cover/1.jpg").status_code == 404           # the library is set but not read: no disk spin-ups
    monkeypatch.setenv("CADENCE_COVERS_LOCAL", "1")
    on = TestClient(create_app(str(path), covers_dir=tmp_path / "c2", art_http=Http()))
    assert on.get("/cover/1.jpg").status_code == 200


@needs_ffmpeg
def test_cover_route_never_serves_a_cached_file_that_is_not_a_jpeg(web, tmp_path):
    c, _ = web
    (tmp_path / "covers").mkdir()
    (tmp_path / "covers" / "1.jpg").write_text("<script>alert(1)</script>")
    r = c.get("/cover/1.jpg")
    assert r.status_code == 200 and r.content.startswith(b"\xff\xd8\xff")      # rebuilt from the files, not the junk


@needs_ffmpeg
def test_cover_route_404s_without_art_for_unknown_releases_and_for_bad_ids(web):
    c, http = web
    for url in ("/cover/2.jpg", "/cover/999.jpg", "/cover/abc.jpg", "/cover/1x.jpg", "/cover/-1.jpg", "/cover/1.5.jpg",
                "/cover/%C2%B2.jpg", "/cover/" + "9" * 40 + ".jpg"):
        r = c.get(url)
        assert r.status_code == 404, url
        assert r.headers["cache-control"] == "max-age=300" and len(r.content) < 20
    assert http.calls == []


def test_cover_route_without_a_ledger_is_a_404_not_a_crash(tmp_path):
    c = TestClient(create_app(str(tmp_path / "none.db"), covers_dir=tmp_path / "covers"))
    assert c.get("/cover/1.jpg").status_code == 404
    assert not (tmp_path / "none.db").exists()


def test_cover_route_answers_503_with_retry_headers_when_the_cdn_turn_is_taken(tmp_path, monkeypatch):
    path = tmp_path / "cadence.db"
    ledger(path).close()
    c = TestClient(create_app(str(path), covers_dir=tmp_path / "covers", art_http=Http()))
    monkeypatch.setattr(artwork, "BUSY_WAIT_S", 0.02)
    with artwork.PACER.lock:                                     # another request is in the middle of a CDN fetch
        r = c.get("/cover/1.jpg")
    assert r.status_code == 503 and len(r.content) < 30
    assert r.headers["cache-control"] == "no-store" and r.headers["retry-after"] == "5"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert c.get("/cover/1.jpg").status_code == 200              # free again


def test_a_ledger_from_before_schema_15_gives_404_covers_and_pages_that_render(tmp_path):
    old = tmp_path / "old-migrations"
    old.mkdir()
    for f in db.MIGRATIONS_DIR.glob("0*.sql"):
        if int(f.name[:3]) <= 14:
            shutil.copy(f, old / f.name)
    path = tmp_path / "cadence.db"
    conn = db.connect(str(path))
    db.migrate(conn, old)
    today = dt.date.today().isoformat()
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type, release_date) VALUES (1, 'R', 'r', 'album', ?)",
                 (today,))
    conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (1, 'T', 't')")
    conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (1, 1, 1, 'T')")
    conn.commit()
    conn.close()
    c = TestClient(create_app(str(path), covers_dir=tmp_path / "covers", art_http=Http()))
    assert c.get("/cover/1.jpg").status_code == 404
    for url in ("/new?view=list&scope=all", "/artist/1?view=list"):
        r = c.get(url)
        assert r.status_code == 200 and '<img class="art" src="/cover/1.jpg"' in r.text, url
    assert c.get("/artist/1").status_code == 200 and c.get("/api/fold/1").json()["releases"][0]["title"] == "R"
    assert c.get("/api/fold/album/1").status_code == 200


@needs_ffmpeg
def test_release_cards_carry_the_art_over_the_sprite_and_unowned_ones_are_dimmed(web):
    c, _ = web
    for url in ("/new?view=list&scope=all", "/artist/1?view=list"):
        html = c.get(url).text
        assert '<img class="art" src="/cover/1.jpg" alt="" loading="lazy" decoding="async" onerror="this.remove()">' in html, url
        assert '<img class="art" src="/cover/2.jpg"' in html, url
        assert "cover-svg" in html                               # the sprite stays underneath as the fallback
        assert html.count('cover notch unowned') == 1, url       # release 2 owns nothing; release 1 is owned
    assert ".cover .art" in c.get("/static/app.css").text


@needs_ffmpeg
def test_the_library_is_never_written(web, tmp_path):
    c, _ = web
    before = sorted(str(p) for p in (tmp_path / "lib").rglob("*"))
    c.get("/cover/1.jpg")
    assert sorted(str(p) for p in (tmp_path / "lib").rglob("*")) == before
