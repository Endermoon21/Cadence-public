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
    assert fetch("album", "harvest", None, 9.0) == [{"title": "Harvest", "artist": "Neil Young", "year": "1972", "type": "Album",
                                                       "art": None}]
    assert waits == [9.0]
    assert fetch("artist", "neil", None, 9.0)[0] == {"name": "Neil Young", "detail": "Canadian musician, CA"}
    assert waits == [9.0] and closed == [1, 1]           # a cached-style call (no _get) never waits


U1, U2 = "0a1b2c3d-0000-4000-8000-00000000000a", "0a1b2c3d-0000-4000-8000-00000000000b"


def test_a_picture_is_only_ever_an_id_and_never_an_address():
    assert suggest.picture("t", U1.upper()) == f"t/{U1}" and suggest.picture("g", U2) == f"g/{U2}"
    assert suggest.picture("ytm", "https://lh3.googleusercontent.com/AbC_-0123456789xyz=w226-h226-l90-rj") == "y/AbC_-0123456789xyz"
    for bad in (None, "", "../../etc", U1 + "/x", 7):
        assert suggest.picture("t", bad) is None
    for bad in (None, "https://evil.example/AbC_-0123456789xyz=w1", "http://lh3.googleusercontent.com/AbC_-0123456789xyz=w1",
                "https://lh3.googleusercontent.com/a/../b=w1"):
        assert suggest.picture("ytm", bad) is None


def test_one_question_for_everything_gives_artists_then_albums_with_their_pictures():
    from cadence.sources.base import ArtistRef, ReleaseDTO

    class Cat:
        def search_all(self, q):
            return ([{"id": 7, "name": "Low", "picture": U1}],
                    [ReleaseDTO(9, "Hey What", None, "ALBUM", "2021-09-10", None, 10, None, True, (ArtistRef(7, "Low"),), cover=U2)])

        def artist_releases(self, ref):
            own, guest = (ArtistRef(7, "Low"),), (ArtistRef(8, "Various"), ArtistRef(7, "Low"))
            return [ReleaseDTO(9, "Hey What", None, "ALBUM", "2021-09-10", None, 10, None, True, own, cover=U2),
                    ReleaseDTO(3, "I Could Live in Hope", None, "ALBUM", "1994-02-18", None, 11, None, True, own),
                    ReleaseDTO(4, "Some Sampler", None, "COMPILATION", "1999-01-01", None, 20, None, True, guest)]

        def search_artists(self, q):
            return [ArtistRef(7, "Low"), ArtistRef(70, "Lowell")]

    fetch = suggest.tidal_fetcher(lambda: (Cat(), lambda: None))
    s = Suggester({"tidal": fetch, "musicbrainz": lambda *a: [{"title": "Hey What", "artist": "Low", "art": suggest.picture("g", U1)}]})
    rows = s.suggest("all", "low")[1]["results"]
    assert [(r["kind"], r.get("name") or r["title"]) for r in rows] == [("artist", "Low"), ("album", "Hey What")]
    assert rows[0]["tidal_id"] == 7 and rows[0]["art"] == [f"t/{U1}"] and rows[1]["art"] == [f"t/{U2}", f"g/{U1}"]
    people = Suggester({"tidal": fetch}).suggest("artist", "low")[1]["results"]      # Add an artist: Tidal's photos too
    assert people[0]["name"] == "Low" and people[0]["art"] == [f"t/{U1}"] and people[0]["tidal_id"] == 7
    # everything by one artist, oldest first, without the samplers they are only a guest on; with or without Tidal's id
    for ref in ("7", None):
        rows = Suggester({"tidal": fetch}).suggest("releases", "Low", artist=ref, limit=40)[1]["results"]
        assert [r["title"] for r in rows] == ["I Could Live in Hope", "Hey What"]


def test_asking_again_only_asks_the_sources_that_had_not_answered():
    gate, asked = threading.Event(), []

    def quick(*a):
        asked.append("quick")
        return [{"title": "Blue", "artist": "Joni Mitchell"}]

    def slow(*a):
        asked.append("slow")
        gate.wait(5)
        return [{"title": "Blue Moon", "artist": "X"}]

    s = Suggester({"tidal": quick, "ytm": slow}, budget=0.2)
    assert s.suggest("album", "blue")[1]["sources"] == {"tidal": "ok", "ytm": "late"}
    gate.set()
    for _ in range(100):
        if ("album", "blue", "", "ytm") in s._parts:
            break
        time.sleep(0.02)
    again = s.suggest("album", "blue", limit=24)[1]             # the late answer was kept, and Tidal is not asked twice
    assert again["sources"] == {"tidal": "ok", "ytm": "ok"} and len(again["results"]) == 2 and asked == ["quick", "slow"]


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


def test_a_failing_source_is_named_with_a_safe_reason_and_logged_but_never_memoised():
    import urllib.error
    logged = []

    def http503(*a):
        raise urllib.error.HTTPError("https://musicbrainz.org/ws/2/artist?token=SECRET", 503, "Service Unavailable", {}, None)

    def refused(*a):
        raise urllib.error.URLError(ConnectionRefusedError("boom token=SECRET"))

    def broken(*a):
        raise ValueError("bad json at https://x/?key=SECRET")
    s = Suggester({"musicbrainz": http503, "ytm": refused, "tidal": broken, "other": lambda *a: []}, log=logged.append)
    code, out = s.suggest("album", "harvest")
    assert code == 200
    assert out["sources"] == {"musicbrainz": "error", "ytm": "error", "tidal": "error", "other": "ok"}
    assert out["why"] == {"musicbrainz": "HTTP 503", "ytm": "URLError (ConnectionRefusedError)", "tidal": "ValueError"}
    assert sorted(logged) == ["suggest musicbrainz (album): HTTP 503", "suggest tidal (album): ValueError",
                              "suggest ytm (album): URLError (ConnectionRefusedError)"]
    assert "SECRET" not in repr(out) + repr(logged)
    assert "cached" not in s.suggest("album", "harvest")[1]                         # a failed answer is asked again
    s2 = Suggester({"musicbrainz": lambda *a: [{"title": "Harvest", "artist": "Neil Young"}]})
    assert "why" not in s2.suggest("album", "harvest")[1]


def test_a_log_that_raises_never_breaks_a_suggestion():
    def boom(*a):
        raise RuntimeError("x")
    s = Suggester({"musicbrainz": boom}, log=lambda m: 1 / 0)
    assert s.suggest("album", "harvest")[1]["sources"] == {"musicbrainz": "error"}


def test_a_busy_ledger_does_not_lose_an_answer_musicbrainz_or_youtube_music_gave():
    import json
    import sqlite3

    from cadence.sources.musicbrainz import MusicBrainz
    from cadence.sources.ytm import YtmClient

    class LockedConn:
        """A ledger whose writes fail the way a busy one does ("database is locked"); reads see no cache."""
        rolled = 0

        def execute(self, sql, args=()):
            if sql.lstrip().upper().startswith("INSERT"):
                raise sqlite3.OperationalError("database is locked")
            return types.SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            raise sqlite3.OperationalError("database is locked")

        def rollback(self):
            self.rolled += 1

    class Resp:
        def __init__(self, body):
            self.body = json.dumps(body).encode()

        def read(self):
            return self.body

    conn = LockedConn()
    mb = MusicBrainz(conn, opener=lambda req, timeout=None: Resp({"artists": [{"id": "x", "name": "Neil Young", "score": 100}]}),
                     sleep=lambda s: None)
    assert [a["name"] for a in mb.search_artists("Neil Young")] == ["Neil Young"]

    class YT:
        def search(self, q, filter=None, limit=None):
            return [{"browseId": "MPREb_abcdef", "title": "Harvest", "artists": [{"name": "Neil Young"}]}]
    yt = YtmClient(YT(), conn=conn, sleep=lambda s: None)
    assert yt.search_albums("harvest")[0]["title"] == "Harvest"
    assert conn.rolled == 2


def test_a_youtube_answer_kept_from_before_pictures_is_asked_again_for_its_thumbs(tmp_path):
    """The live ledger had hundreds of kept YouTube Music searches with no thumb at all, so those albums showed no cover."""
    from cadence.ledger import db
    from cadence.sources.ytm import YtmClient
    conn = db.connect(str(tmp_path / "c.db"))
    db.migrate(conn)
    kept = [{"browseId": "B1", "title": "Harvest", "year": "1972", "type": "Album", "artists": [{"name": "Neil Young"}]}]
    url = "https://lh3.googleusercontent.com/AbC_-0123456789xyz=w544-h544"

    class Api:
        asked, answer = 0, [{"browseId": "B1", "title": "Harvest", "artists": [{"name": "Neil Young"}], "thumbnails": [{"url": url}]}]

        def search(self, q, filter, limit):
            self.asked += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
    api = Api()

    def client():
        return YtmClient(api, conn=conn, sleep=lambda s: None)
    client()._store("ytm:search:harvest", kept)
    assert client().search_albums("harvest") == kept and api.asked == 0       # whoever needs no picture keeps the old answer
    good, api.answer = api.answer, OSError("down")
    assert client().search_albums("harvest", pictures=True) == kept           # YouTube is down: old names beat no names
    api.answer = []
    assert client().search_albums("harvest", pictures=True) == kept
    api.answer, api.asked = good, 0
    fetch = suggest.ytm_fetcher(lambda: (client(), lambda: None), throttle=suggest.Throttle(0))
    assert fetch("album", "harvest", None, float("inf"))[0]["art"] == "y/AbC_-0123456789xyz"
    fetch("album", "harvest", None, float("inf"))
    assert api.asked == 1                                                     # the new answer is kept, so it is asked only once
    # an answer whose albums truly have no picture is not asked again either
    client()._store("ytm:search:zuma", [{**kept[0], "thumb": None}])
    client().search_albums("zuma", pictures=True)
    assert api.asked == 1
