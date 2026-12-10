"""Type-ahead suggestions (catalog/suggest.py) and serve's GET /suggest: merged, ranked, polite, and never slow."""
from __future__ import annotations

import threading
import time
import types

import pytest

from cadence.catalog import suggest
from cadence.catalog.suggest import Busy, Suggester, Throttle, merge


def test_merge_joins_one_album_from_three_sources_and_ranks_the_best_fit_first():
    found = {
        "ytm": [{"title": "Harvest (Remastered)", "artist": "Neil Young", "year": "1972", "type": "Album"},
                {"title": "Harvest Moon", "artist": "Neil Young", "year": "1992", "type": "Album"}],
        "musicbrainz": [{"title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "Album"},
                        {"title": "Unrelated Thing", "artist": "Someone Else", "year": "2001", "type": "Album"}],
        "tidal": [{"title": "Harvest", "artist": "Neil Young", "year": "", "type": "ALBUM"}],
    }
    rows = merge("album", "neil young harvest", found)
    top = rows[0]
    assert (top["title"], top["artist"]) == ("Harvest", "Neil Young")       # Tidal's spelling wins, without "(Remastered)"
    assert top["sources"] == ["tidal", "musicbrainz", "ytm"] and top["year"] == "1972"  # the year comes from another source
    assert top["type"] == "album"
    assert [r["title"] for r in rows].count("Harvest") == 1
    assert "Unrelated Thing" not in [r["title"] for r in rows]


def test_merge_artists_prefers_an_exact_name_and_skips_empty_rows():
    rows = merge("artist", "low", {"musicbrainz": [{"name": "Lowell", "detail": "US"}, {"name": "Low", "detail": "US band"},
                                                   {"name": "", "detail": "x"}],
                                   "tidal": [{"name": "Low", "detail": None}]})
    assert rows[0]["name"] == "Low" and rows[0]["detail"] == "US band" and rows[0]["sources"] == ["tidal", "musicbrainz"]
    assert all(r["name"] for r in rows)


def test_suggest_answers_within_the_budget_with_what_arrived_and_marks_the_late_source():
    gate = threading.Event()

    def slow(kind, q, artist, deadline):
        gate.wait(5)
        return [{"title": "Late", "artist": "X"}]

    s = Suggester({"musicbrainz": lambda *a: [{"title": "Blue", "artist": "Joni Mitchell", "year": "1971"}], "ytm": slow},
                  budget=0.3)
    t0 = time.monotonic()
    code, out = s.suggest("album", "joni blue")
    gate.set()
    assert code == 200 and time.monotonic() - t0 < 2
    assert out["sources"] == {"musicbrainz": "ok", "ytm": "late"}
    assert [r["title"] for r in out["results"]] == ["Blue"]
    code, again = s.suggest("album", "joni blue")          # an incomplete answer is not remembered
    assert "cached" not in again


def test_a_complete_answer_is_remembered_and_a_failing_source_is_only_one_less_source():
    calls = []

    def ok(kind, q, artist, deadline):
        calls.append(q)
        return [{"title": "Blue", "artist": "Joni Mitchell"}]

    s = Suggester({"musicbrainz": ok})
    assert s.suggest("album", "Joni  Blue")[1]["results"][0]["title"] == "Blue"
    assert s.suggest("album", "joni blue")[1].get("cached") is True and calls == ["Joni Blue"]

    def boom(*a):
        raise RuntimeError("down")
    code, out = Suggester({"ytm": boom, "musicbrainz": ok}).suggest("album", "joni")
    assert code == 200 and out["sources"]["ytm"] == "error" and out["results"]


def test_bad_questions_are_refused():
    s = Suggester({})
    assert s.suggest("song", "x")[0] == 400
    assert s.suggest("album", "   ")[0] == 400
    assert s.suggest("album", "x" * 500)[0] == 400
    assert s.suggest("album", "ok", limit=99)[0] == 400
    assert s.suggest("album", None)[0] == 400


def test_tidal_is_asked_at_most_once_every_two_seconds():
    asked = []
    s = Suggester({"tidal": lambda kind, q, *a: asked.append(q) or []})
    s.suggest("album", "one")
    code, out = s.suggest("album", "two")
    assert asked == ["one"] and out["sources"] == {"tidal": "skipped"}


def test_throttle_spaces_calls_and_says_busy_instead_of_waiting_past_the_deadline():
    now = [100.0]
    slept = []
    t = Throttle(1.0, clock=lambda: now[0], sleep=lambda s: slept.append(s))
    t.wait(deadline=200)
    t.wait(deadline=200)
    assert slept == [1.0]
    with pytest.raises(Busy):
        t.wait(deadline=100.5)          # the next slot is at 102: past the deadline, so skip (and reserve nothing)
    t.wait(deadline=200)
    assert slept == [1.0, 2.0]


def test_musicbrainz_fetcher_waits_on_the_shared_throttle_only_for_real_calls():
    waits = []
    throttle = types.SimpleNamespace(wait=lambda d: waits.append(d))

    class FakeMB:
        interval = 1.1

        def _get(self, path, params):
            return {"releases": []}

        def search_releases(self, q, artist=None, album=None):
            self._get("release/", {})
            return [{"title": "Harvest", "artist": "Neil Young", "date": "1972-02-01", "type": "Album", "score": 100},
                    {"title": "Noise", "artist": "Nobody", "date": "", "type": "", "score": 20}]

        def lookup_artists(self, q):
            return [{"name": "Neil Young", "disambiguation": "Canadian musician", "country": "CA", "score": 100}]

    closed = []
    fetch = suggest.musicbrainz_fetcher(lambda: (FakeMB(), lambda: closed.append(1)), throttle)
    assert fetch("album", "harvest", None, 9.0) == [{"title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "Album"}]
    assert waits == [9.0]
    assert fetch("artist", "neil", None, 9.0)[0] == {"name": "Neil Young", "detail": "Canadian musician, CA"}
    assert waits == [9.0] and closed == [1, 1]           # a cached-style call (no _get) never waits


def test_serve_get_suggest_needs_the_key_and_answers_json(tmp_path):
    import json
    import urllib.error
    import urllib.request

    from cadence.inbox import server
    from cadence.ledger import db

    path = str(tmp_path / "c.db")
    db.connect(path).close()
    key = "k" * 32
    inbox = server.Inbox(lambda: db.connect(path), key, run_fetch=lambda *a, **k: None, quality="LOSSLESS", log=lambda m: None,
                         suggester=Suggester({"musicbrainz": lambda *a: [{"title": "Blue", "artist": "Joni Mitchell"}]}))
    httpd = server.serve(inbox, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/suggest?q=blue")
        assert e.value.code == 401
        req = urllib.request.Request(base + "/suggest?q=joni+blue&kind=album", headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req) as r:
            out = json.loads(r.read())
        assert out["results"][0]["title"] == "Blue" and out["sources"] == {"musicbrainz": "ok"}
        bad = urllib.request.Request(base + "/suggest?q=x&limit=lots", headers={"Authorization": f"Bearer {key}"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad)
        assert e.value.code == 400
        inbox.suggester = None
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 503
    finally:
        httpd.shutdown()
