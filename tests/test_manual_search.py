"""Manual search: Tidal editions and Soulseek folders for one release, stored results, grabbing one."""
import threading
import time
from types import SimpleNamespace as NS

import pytest
import requests

from cadence import cli
from cadence.fetch import manual
from cadence.fetch.fallback import FallbackMiss
from cadence.fetch.stream import StreamRefused
from cadence.inbox.server import Inbox, serve
from cadence.ledger import db
from tests.fetch_fakes import add_artist, add_recording, add_release, add_track

KEY = "k" * 32


def fill(conn):
    """Will Paquin / Wonderful Life (tracks 11, 12) and its deluxe edition (21, 22 + a bonus 23), same group."""
    a = add_artist(conn, "Will Paquin", tidal_id=10)
    main = add_release(conn, a, "Wonderful Life", 200, date="2023-09-01")
    deluxe = add_release(conn, a, "Wonderful Life (Deluxe)", 201, date="2024-01-01")
    conn.execute("UPDATE release SET group_key = 'g1'")
    for n, (title, dur) in enumerate((("Wonderful Life", 200), ("Swimming", 180)), 1):
        rec = add_recording(conn, a, title, dur=dur)
        add_track(conn, main, rec, n, title, 10 + n, dur=dur)
        add_track(conn, deluxe, rec, n, title, 20 + n, dur=dur)
    add_track(conn, deluxe, add_recording(conn, a, "Bonus", dur=150), 3, "Bonus", 23, dur=150)
    conn.commit()
    return main, deluxe


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    fill(c)
    yield c
    c.close()


def flac(user_dir, name, length, bits=16, rate=44100, size=30_000_000, ext="flac", locked=False):
    return {"filename": f"{user_dir}\\{name}.{ext}", "size": size, "length": length, "bitDepth": bits,
            "sampleRate": rate, "bitRate": 320 if ext == "mp3" else None, "isLocked": locked}


RESPONSES = [
    {"username": "alice", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 2_000_000, "files": [
        flac("Music\\Will Paquin - Wonderful Life", "01 - Wonderful Life", 201),
        flac("Music\\Will Paquin - Wonderful Life", "02 - Swimming", 180, bits=24, rate=96000)]},
    {"username": "bob", "hasFreeUploadSlot": False, "queueLength": 9, "uploadSpeed": 100_000, "files": [
        flac("Will Paquin\\Wonderful Life", "01 Wonderful Life", 200, ext="mp3"),
        flac("Will Paquin\\Wonderful Life", "02 Swimming", 180, ext="mp3")]},
    {"username": "carol", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 1, "files": [
        flac("Will Paquin\\Live", "01 - Wonderful Life (Live)", 260)]},  # wrong length and a live version
    {"username": "dave", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 1, "files": [
        flac("Will Paquin - Wonderful Life", "02 - Swimming", 181)]},
]


class FakeSoulseek:
    def __init__(self, responses=RESPONSES, vpn=None):
        self.responses, self.vpn, self.searched, self.disabled = responses, vpn, [], None
        self.spectral_check, self.downloads = True, []

    def _require_vpn(self):
        if self.vpn:
            from cadence.fetch.fallback import VpnDown
            raise VpnDown(self.vpn)

    def search_text(self, text):
        self.searched.append(text)
        return self.responses

    def check(self):
        return None

    def _download(self, user, f):
        self.downloads.append((user, f["filename"]))
        return None

    def _locate(self, filename, size):
        return f"/slskd/{filename.rsplit(chr(92), 1)[-1]}"


def stream(codec="flac", aq="LOSSLESS"):
    return NS(codec=codec, audio_quality=aq, bit_depth=16 if codec == "flac" else None,
              sample_rate=44100 if codec == "flac" else None)


def test_tidal_editions_say_what_they_stream(conn):
    main, deluxe = conn.execute("SELECT id FROM release ORDER BY id").fetchall()
    items = manual.missing_items(conn, main[0], "LOSSLESS")
    asked = []

    def probe(tid):
        asked.append(tid)
        if tid == 11:
            return stream("aac", "HIGH")
        raise StreamRefused("region")
    rs = manual.tidal_results(conn, main[0], items, probe)
    assert [(r.label, r.covers, r.missing) for r in rs] == [("Wonderful Life", 2, 2), ("Wonderful Life (Deluxe)", 2, 2)]
    assert "lossy" in rs[0].rejections[0] and "refused" in rs[1].rejections[0] and asked == [11, 21]
    assert rs[1].picks == {str(1): 21, str(2): 22}  # cluster -> that edition's Tidal track


def test_soulseek_folders_are_matched_track_by_track():
    from cadence.fetch.plan import FetchItem
    items = [FetchItem(1, "Will Paquin", 1, 200, "Wonderful Life", "Will Paquin/Wonderful Life", 1, n, t, tid, n, d,
                       None, None, "server", f"Will Paquin/Wonderful Life/0{n} - {t}.flac")
             for n, t, tid, d in ((1, "Wonderful Life", 11, 200), (2, "Swimming", 12, 180))]
    rs = manual.soulseek_results(items, RESPONSES, lambda i: i.recording_id)
    assert [(r.label, r.covers, r.grabbable) for r in rs] == [
        ("alice: Will Paquin - Wonderful Life", 2, True), ("dave: Will Paquin - Wonderful Life", 1, True),
        ("bob: Wonderful Life", 0, False)]  # carol's live folder matches nothing and is left out
    assert rs[0].quality.startswith("FLAC") and "free slot" in rs[0].notes and rs[0].rejections == []
    assert rs[1].rejections == ["has 1 of the 2 missing track(s)"]
    assert rs[2].rejections[0].startswith("lossy only (2 track(s))")


def test_the_web_ui_gets_what_a_copy_is_and_whose_as_values(conn):
    from cadence.inbox import search_page
    main = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]
    empty = search_page.release_data(conn, main, "flac")
    assert (empty["missing"], empty["age"], empty["results"]) == (2, None, [])

    def probe(tid):
        if tid == 11:
            return stream("aac", "HIGH")
        raise StreamRefused("region")
    manual.search(conn, main, quality="LOSSLESS", probe=probe, soulseek=FakeSoulseek())
    conn.execute("UPDATE manual_search SET created_at = datetime('now', '-90 seconds')")
    out = search_page.release_data(conn, main, "flac")
    by = {r["peer"] or r["label"]: r for r in out["results"]}
    assert 85 < out["age"] < 100 and by["Wonderful Life"]["lossy"] and by["Wonderful Life (Deluxe)"]["refused"] and not by["Wonderful Life (Deluxe)"]["lossy"]
    a = by["alice"]
    assert (a["queue"], a["speed"], a["folder"], a["lossy"], a["refused"]) == (0, 1953 * 1024, "Music/Will Paquin - Wonderful Life", False, False)
    assert (a["bits"], a["khz"]) in ((16, 44.1), (24, 96.0)) and [t["size"] for t in a["tracks"]] == [30_000_000] * 2
    assert by["bob"]["lossy"] and by["bob"]["queue"] == 9 and by["bob"]["bits"] is None and by["bob"]["tracks"] == []
    assert not by["dave"]["lossy"] and by["Wonderful Life"]["queue"] is None and by["Wonderful Life"]["tracks"][0]["size"] is None


def test_search_stores_results_and_a_soulseek_grab_takes_only_the_picked_files(conn):
    main = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]
    sk = FakeSoulseek()
    res = manual.search(conn, main, quality="LOSSLESS", soulseek=sk)
    assert sk.searched == ["Will Paquin Wonderful Life"] and len(manual.stored(conn, main)) == len(res["results"])
    alice = next(r for r in res["results"] if r.label.startswith("alice"))
    calls = []

    def try_fallbacks(conn_, gate, item, fbs, staging, library, quality, ffmpeg):
        acq = fbs[0].acquire(item, None, gate)
        calls.append((item.title, acq.ref))
        return ("placed", ""), ["soulseek"]
    out = manual.grab(conn, alice.id, quality="LOSSLESS", staging="/s", library="/l", gate=None, soulseek=sk,
                      try_fallbacks=try_fallbacks, out=lambda m: None)
    assert out == {"placed": 2, "placed_dirs": ["Will Paquin/Wonderful Life"]}
    assert [u for u, _ in sk.downloads] == ["alice", "alice"] and [t for t, _ in calls] == ["Wonderful Life", "Swimming"]
    bob = next(r for r in manual.stored(conn, main) if r.label.startswith("bob"))
    with pytest.raises(manual.SearchError, match="nothing to grab"):
        manual.grab_items(conn, bob.id, "LOSSLESS")
    manual.search(conn, main, quality="LOSSLESS", soulseek=FakeSoulseek(vpn="tunnel down"))
    with pytest.raises(manual.SearchError, match="search again"):
        manual.get(conn, alice.id)  # a new search replaces the old results


def test_a_vpn_outage_is_reported_not_raised(conn):
    main = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]
    res = manual.search(conn, main, quality="LOSSLESS", soulseek=FakeSoulseek(vpn="tunnel down"))
    assert res["errors"] == ["soulseek: tunnel down"] and {r.source for r in res["results"]} == {"tidal"}


def test_a_tidal_grab_points_the_items_at_the_chosen_edition(conn):
    main = conn.execute("SELECT id FROM release WHERE title = 'Wonderful Life'").fetchone()[0]
    manual.search(conn, main, quality="LOSSLESS")
    deluxe = next(r for r in manual.stored(conn, main) if "Deluxe" in r.label)
    _, items = manual.grab_items(conn, deluxe.id, "LOSSLESS")
    assert [i.tidal_track_id for i in items] == [21, 22]
    assert [i.target_rel for i in items] == ["Will Paquin/Wonderful Life/01 - Wonderful Life.flac",
                                             "Will Paquin/Wonderful Life/02 - Swimming.flac"]  # the planned paths
    got = {}
    manual.grab(conn, deluxe.id, quality="LOSSLESS", staging="/s", library="/l", gate="g", session="sess",
                fetch_items=lambda *a, **k: got.update(items=a[3], dry=k["dry_run"]) or {"placed": 2})
    assert [i.tidal_track_id for i in got["items"]] == [21, 22] and got["dry"] is False


def test_pinned_soulseek_misses_what_was_not_picked():
    sk = FakeSoulseek()
    p = manual.PinnedSoulseek(sk, "alice", {"1": {"filename": "a\\x.flac", "size": 1}}, lambda i: i.recording_id)
    with pytest.raises(FallbackMiss, match="not in the chosen folder"):
        p.acquire(NS(recording_id=2), None, None)
    p.disabled = "vpn"
    assert sk.disabled == "vpn"


def test_cli_search_and_grab_dry_run(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    db.migrate(c)
    fill(c)
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    assert cli.main(["search", "will paquin", "wonderful", "--no-probe", "--no-soulseek"]) == 1  # two releases match
    assert "several releases match" in capsys.readouterr().err
    assert cli.main(["search", "Will Paquin", "Wonderful Life", "--no-probe", "--no-soulseek"]) == 0
    out = capsys.readouterr().out
    assert "2 missing track(s)" in out and "Wonderful Life (Deluxe)" in out
    rid = conn_id = int(out.split("Wonderful Life (Deluxe)")[0].splitlines()[-1].split()[0])
    assert cli.main(["grab", str(conn_id)]) == 0
    out = capsys.readouterr().out
    assert "[tidal 21]" in out and "dry run; nothing downloaded" in out and rid


class FakeManual:
    def __init__(self):
        self.grabbed = []

    def search(self, conn, release_id, dsd=False):
        return manual.search(conn, release_id, quality="LOSSLESS", soulseek=FakeSoulseek())

    def grab(self, conn, result_id, out=print, **kw):   # the server also passes only=, cancel= and progress=
        self.grabbed.append(result_id)
        return {"placed": 2}


def test_search_pages(tmp_path):
    path = tmp_path / "s.db"
    c = db.connect(path)
    db.migrate(c)
    main, _ = fill(c)
    c.close()
    fm, notes = FakeManual(), []
    notifier = NS(send=lambda *a: notes.append(a))
    inbox = Inbox(lambda: db.connect(path), KEY, run_fetch=None, quality="LOSSLESS", log=lambda m: None, manual=fm,
                  notifier=notifier)
    httpd = serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert requests.get(f"{base}/search?q=paquin").status_code == 401
        s = requests.Session()
        s.get(f"{base}/card?key={KEY}")
        page = s.get(f"{base}/search?q=paquin").text
        assert f"href='/search/{main}'" in page and "Wonderful Life (Deluxe)" in page
        assert "Look for copies" in s.get(f"{base}/search/{main}").text
        r = s.post(f"{base}/search/{main}/run", json={})
        assert r.status_code == 200 and r.json()["results"] >= 3
        page = s.get(f"{base}/search/{main}").text
        assert "alice: Will Paquin - Wonderful Life" in page and "lossy only" in page
        assert requests.post(f"{base}/search/grab/1", json={}).status_code == 401
        assert s.post(f"{base}/search/grab/7", json={}).status_code == 202
        for _ in range(50):
            if notes:
                break
            time.sleep(0.05)
        assert fm.grabbed == [7] and notes[0][0] == "Manual grab finished" and "2 placed" in notes[0][1]
    finally:
        httpd.shutdown()
        inbox.stop()
