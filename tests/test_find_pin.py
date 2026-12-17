"""Album finder: compare a search's folders with the catalogue release the owner picked, even when the search did not read
that release's tracklist (it only reads the best fits'). Fakes only: no Soulseek, MusicBrainz or YouTube Music."""
from __future__ import annotations

import copy
import json
import threading
import urllib.error
import urllib.request

import pytest

from cadence import cli
from cadence.fetch import albumsearch
from cadence.fetch.getalbum import GetAlbumError
from cadence.inbox import server
from cadence.ledger import db

ANGLER = [("Casting Out", 241), ("Still Water", 198), ("The Weir", 305), ("Hatch Match", 187), ("Dry Fly", 222),
          ("Night Rise", 264)]


def folder(files, name="Music/The Anglers Dream"):
    tracks = [{"name": n, "length": s, "disc": None, "size": 30_000_000, "filename": f"@@x/{name}/{n}"} for n, s in files]
    return {"peer": "horrorshow48", "folder": name, "free_slot": True, "queue": 0, "speed": 800_000, "files": len(files),
            "extensions": ["flac"], "discs": [], "lossless": True, "flac": True, "bit_depth": 16, "sample_rate": 44100,
            "bitrate": None, "size": 30_000_000 * len(files), "tracks": tracks, "matched": None, "total": None,
            "catalog": None, "candidate": None, "links": [], "score_note": None, "unmatched_tracks": [], "unmatched_files": [],
            "small_by_name": False}


def cand(idx, title, artist, tracks, source="musicbrainz", score=0.8):
    return {"source": source, "ref": f"ref{idx}", "title": title, "artist": artist, "artists": [artist], "year": "2023",
            "type": "album", "tracks": [{"title": t, "seconds": s, "number": i + 1, "disc": None} for i, (t, s) in enumerate(tracks)],
            "score": score, "idx": idx}


def search_result(folders):
    dream = cand(0, "Dream Master", "Other Band", [("Wake", 200), ("Drift", 210), ("Lucid", 190)], score=0.78)
    angler = cand(1, "The Angler's Dream", "River Master", [], score=0.69)   # a stub: its tracklist was not read
    return {"query": "river master angler's dream", "artist": None, "album": None, "text": "river master angler's dream",
            "soulseek": {"state": "ok", "message": "", "partial": False, "found": 1, "folders": folders},
            "catalog": {"candidates": [dream, angler], "sources": {"musicbrainz": {"state": "ok", "message": ""}},
                        "gate_until": None, "eligible": [0]}, "failed": False}


def file_names():
    return [(f"{i + 1:02d} - {t}.flac", s) for i, (t, s) in enumerate(ANGLER)]


def read_angler(stub):
    return {**stub, "tracks": [{"title": t, "seconds": s, "number": i + 1, "disc": None} for i, (t, s) in enumerate(ANGLER)]}


def scored():
    res = search_result([folder(file_names())])
    albumsearch._score_all(res["soulseek"]["folders"], [res["catalog"]["candidates"][0]], {"Other Band"}, res["text"], False,
                           __import__("time").monotonic, 5.0)
    return res


def test_a_folder_of_another_release_than_the_best_fit_matches_nothing_until_that_release_is_picked():
    res = scored()
    f = res["soulseek"]["folders"][0]
    assert (f["matched"], f["total"]) == (0, 3)                      # what the page showed: nothing matches the best fit
    albumsearch.pin_candidate(res, 1, read_angler)
    f = res["soulseek"]["folders"][0]
    assert (f["matched"], f["total"], f["catalog"]) == (6, 6, "musicbrainz: The Angler's Dream") and f["candidate"] == 1
    assert f["unmatched_tracks"] == [] and f["unmatched_files"] == []
    cat = res["catalog"]
    assert cat["pinned"] == 1 and cat["eligible"] == [0, 1]
    assert cat["candidates"][1]["fetched"] and len(cat["candidates"][1]["tracks"]) == 6
    assert cat["candidates"][1]["score"] == 0.69 and cat["candidates"][1]["idx"] == 1   # the fit and place are kept


def test_extra_files_in_the_folder_do_not_stop_the_match():
    extra = file_names() + [(f"{i + 7:02d} - {t} (Instrumental).flac", s) for i, (t, s) in enumerate(ANGLER)] \
        + [("cover scan.flac", 5), ("bonus - something else.flac", 400)]
    res = search_result([folder(extra)])
    albumsearch.pin_candidate(res, 1, read_angler)
    f = res["soulseek"]["folders"][0]
    assert (f["matched"], f["total"]) == (6, 6) and len(f["unmatched_files"]) == 8


def test_pinning_reads_a_tracklist_only_once_and_keeps_the_folder_order():
    res = search_result([folder(file_names()), folder(file_names()[:3], "Music/Other")])
    calls = []
    albumsearch.pin_candidate(res, 1, lambda s: calls.append(s["ref"]) or read_angler(s))
    albumsearch.pin_candidate(res, 1, lambda s: calls.append(s["ref"]) or read_angler(s))
    assert calls == ["ref1"]
    assert [f["folder"] for f in res["soulseek"]["folders"]] == ["Music/The Anglers Dream", "Music/Other"]
    assert [f["matched"] for f in res["soulseek"]["folders"]] == [6, 3]


@pytest.mark.parametrize("idx", [-1, 2, True, "1", None])
def test_pinning_refuses_an_unknown_release(idx):
    with pytest.raises(ValueError):
        albumsearch.pin_candidate(search_result([folder(file_names())]), idx, read_angler)


def test_pinning_refuses_a_release_without_a_tracklist():
    with pytest.raises(ValueError, match="no tracklist"):
        albumsearch.pin_candidate(search_result([folder(file_names())]), 1, lambda s: {**s, "tracks": []})


def test_finder_reads_musicbrainz_and_ytm_but_not_tidal(monkeypatch, tmp_path):
    made = []

    def adapter(client, q, artist, album):
        made.append(type(client).__name__)
        return None, read_angler
    monkeypatch.setitem(albumsearch.ADAPTERS, "musicbrainz", adapter)
    monkeypatch.setitem(albumsearch.ADAPTERS, "ytm", adapter)
    conn = db.connect(":memory:")
    res = cli.AlbumFinder().pin_candidate(conn, search_result([folder(file_names())]), 1)
    assert made == ["MusicBrainz"] and res["catalog"]["pinned"] == 1
    tidal = search_result([folder(file_names())])
    tidal["catalog"]["candidates"][1]["source"] = "tidal"
    with pytest.raises(GetAlbumError, match="MusicBrainz and YouTube Music"):
        cli.AlbumFinder().pin_candidate(conn, tidal, 1)

    def boom(client, q, artist, album):
        def read(stub):
            raise RuntimeError("boom?token=SECRET")
        return None, read
    monkeypatch.setitem(albumsearch.ADAPTERS, "musicbrainz", boom)
    with pytest.raises(GetAlbumError) as e:
        cli.AlbumFinder().pin_candidate(conn, search_result([folder(file_names())]), 1)
    assert "could not read the tracklist" in str(e.value)


class FakeFinder:
    def pin_candidate(self, conn, result, candidate):
        if candidate == 9:
            raise GetAlbumError("that release is not in this search")
        return albumsearch.pin_candidate(result, candidate, read_angler)


def test_serve_find_candidate_swaps_in_the_rescored_result_and_refuses_bad_asks(tmp_path):
    path = str(tmp_path / "c.db")
    db.connect(path).close()
    key = "k" * 32
    inbox = server.Inbox(lambda: db.connect(path), key, run_fetch=lambda *a, **k: None, quality="LOSSLESS",
                         log=lambda m: None, finder=FakeFinder())
    original = scored()
    inbox.find_jobs[3] = {"id": 3, "kind": "search", "state": "done", "result": original, "finished": inbox.now(),
                          "error": None, "query": "x"}
    inbox.find_jobs[4] = {"id": 4, "kind": "search", "state": "running", "result": None, "finished": 0, "error": None,
                          "query": "x"}
    httpd = server.serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(body, auth=True, ctype="application/json"):
        h = {"Content-Type": ctype, **({"Authorization": f"Bearer {key}"} if auth else {})}
        req = urllib.request.Request(base + "/find/candidate", data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        assert post({"job": 3, "candidate": 1}, auth=False)[0] == 401
        assert post({"job": 3, "candidate": 1}, ctype="text/plain")[0] == 403
        assert post({"job": "3", "candidate": 1})[0] == 400 and post({"job": 3, "candidate": True})[0] == 400
        assert post({"job": 99, "candidate": 1})[0] == 400 and post({"job": 4, "candidate": 1})[0] == 400
        code, out = post({"job": 3, "candidate": 9})
        assert code == 400 and "not in this search" in out["error"]
        before = copy.deepcopy(original)
        code, out = post({"job": 3, "candidate": 1})
        assert code == 200
        f = out["result"]["soulseek"]["folders"][0]
        assert (f["matched"], f["total"]) == (6, 6) and out["result"]["catalog"]["pinned"] == 1
        assert original == before                                    # a download running from the old result is not touched
        kept = inbox.find_jobs[3]["result"]
        assert kept is not original and kept["soulseek"]["folders"][0]["matched"] == 6   # later previews use the new one
    finally:
        httpd.shutdown()
