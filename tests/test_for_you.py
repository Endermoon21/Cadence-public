"""Music picked from what is played: the places plays come from, how picks are chosen and kept, and that the token stays put."""
import io
import json
import urllib.error
import urllib.parse

import pytest
import requests

from cadence import cli
from cadence.catalog import foryou, listening
from cadence.identity.normalize import norm_artist, norm_title
from cadence.ledger import db
from cadence.sources.listenbrainz import ListenBrainz, ListenBrainzError, TokenRefused
from cadence.sources.musicbrainz import Gate

TOKEN = "lb-secret-token"


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


class Answer(io.BytesIO):
    status = 200


class FakeLB:
    """Stands in for ListenBrainz' HTTP: similar = {artist number: [(number, name)]}, listeners = {number: users}."""

    def __init__(self, similar=None, listeners=None, top=(), lookup=None, albums=None, fail=None):
        self.similar, self.listeners, self.top = similar or {}, listeners or {}, list(top)
        self.lookup, self.albums, self.fail = lookup or {}, albums or {}, fail
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        assert timeout and req.get_header("Authorization") == f"Token {TOKEN}" and TOKEN not in req.full_url
        if self.fail:
            raise self.fail
        url = urllib.parse.urlparse(req.full_url)
        path, q = url.path.removeprefix("/1/"), dict(urllib.parse.parse_qsl(url.query))
        last = path.rsplit("/", 1)[-1]
        if path == "validate-token":
            body = {"valid": True, "user_name": "me & you"}
        elif path.startswith("stats/user/"):
            assert path == "stats/user/me%20%26%20you/artists"
            body = {"payload": {"artists": [{"artist_name": n, "artist_mbid": m, "listen_count": c} for n, m, c in self.top]}}
        elif path == "metadata/lookup/":
            body = self.lookup.get((q["artist_name"], q["recording_name"]), {})
        elif path.startswith("lb-radio/artist/"):
            body = {mbid(n): [{"similar_artist_mbid": mbid(n), "similar_artist_name": name}]
                    for n, name in [(int(last[:8], 16), "itself"), *self.similar.get(int(last[:8], 16), [])]}
        elif path == "popularity/artist":
            body = [{"artist_mbid": m, "total_user_count": self.listeners.get(int(m[:8], 16), 10)}
                    for m in json.loads(req.data)["artist_mbids"]]
        else:
            assert path.startswith("popularity/top-release-groups-for-artist/")
            n = int(last[:8], 16)
            body = [{"artist": {"artists": [{"artist_mbid": last}]}, "release_group": {
                "name": t, "date": "2020-01-02", "type": kind, "caa_release_mbid": mbid(900 + n)}}
                for t, kind in self.albums.get(n, [(f"Album {n}", "Album")])]
        return Answer(json.dumps(body).encode())


def client(fake, conn=None):
    return ListenBrainz(TOKEN, conn, opener=fake, gate=Gate(sleep=lambda s: None))


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.migrate(c)
    return c


def own(c, name, n_id=None, songs=("One",)):
    aid = c.execute("INSERT INTO artist(name, norm_name, mbid) VALUES (?, ?, ?)",
                    (name, norm_artist(name), mbid(n_id) if n_id else None)).lastrowid
    for s in songs:
        rec = c.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, ?, ?)", (aid, s, norm_title(s))).lastrowid
        c.execute("INSERT INTO file(path, size, mtime, recording_id) VALUES (?, 1, 1, ?)", (f"{name}/{s}.flac", rec))
    return aid


def release(c, aid, title, date="2019-05-05", owned=False, **cols):
    rid = c.execute("INSERT INTO release(artist_id, title, norm_title, type, release_date, hidden_reason) VALUES (?, ?, ?, ?, ?, ?)",
                    (aid, title, norm_title(title), cols.get("type", "album"), date, cols.get("hidden"))).lastrowid
    rec = c.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, ?, ?)", (aid, title, norm_title(title))).lastrowid
    c.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, 1, ?)", (rid, rec, title))
    if owned:
        c.execute("INSERT INTO file(path, size, mtime, recording_id) VALUES (?, 1, 1, ?)", (f"{aid}/{title}.flac", rec))
    return rid


def played(**plays):
    return {norm_artist(n): {"name": n, "mbid": None, "plays": p} for n, p in plays.items()}


def artists(picks):
    return [p["artist"] for p in picks if p["kind"] == "artist"]


# ---------------------------------------------------------------- choosing

def test_an_artist_two_of_yours_lead_to_beats_one_and_a_famous_one_comes_last(conn):
    own(conn, "Slow", 1), own(conn, "Loud", 2)
    fake = FakeLB(similar={1: [(10, "Star"), (11, "Shared"), (12, "Single")], 2: [(11, "Shared"), (10, "Star")]},
                  listeners={10: 5_000_000, 11: 500, 12: 500})
    got = foryou.pick(conn, client(fake), played(Slow=100, Loud=90))
    assert artists(got) == ["Shared", "Single", "Star"]
    assert got[0]["because"] == [{"name": "Slow", "plays": 100}, {"name": "Loud", "plays": 90}]
    assert (got[0]["album"], got[0]["year"], got[0]["art"]) == ("Album 11", "2020", [mbid(911)])


def test_no_artist_of_yours_gives_more_than_two_picks(conn):
    own(conn, "Slow", 1), own(conn, "Loud", 2)
    fake = FakeLB(similar={1: [(n, f"N{n}") for n in range(10, 16)], 2: [(20, "Other")]})
    got = foryou.pick(conn, client(fake), played(Slow=100, Loud=1))
    assert len(artists(got)) == 3 and "Other" in artists(got)


def test_nothing_you_have_follow_play_or_turned_down_is_picked(conn):
    own(conn, "Slow", 1), own(conn, "The Owned"), own(conn, "By Id", 13)
    conn.execute("INSERT INTO artist(name, norm_name, followed) VALUES ('Followed', 'followed', 1)")
    conn.execute("INSERT INTO artist_alias(alias_norm, artist_id) VALUES (?, 1)", (norm_artist("Slowly"),))
    conn.execute("INSERT INTO for_you_dismissed(key, label) VALUES (?, 'No Thanks')", (foryou.artist_key("No Thanks"),))
    fake = FakeLB(similar={1: [(10, "Owned"), (11, "Followed"), (12, "Slowly"), (13, "Renamed"), (14, "No Thanks"),
                               (15, "Streamed"), (16, "Various Artists"), (17, "Fresh")]})
    assert artists(foryou.pick(conn, client(fake), played(Slow=9, Streamed=3))) == ["Fresh"]


def test_the_library_alone_is_enough_to_start_and_says_so(conn):
    own(conn, "Few", 1), own(conn, "Many", 2, songs=[f"S{i}" for i in range(30)])
    fake = FakeLB(similar={1: [(10, "A")], 2: [(11, "B")]})
    got = foryou.pick(conn, client(fake), {})
    assert artists(got) == ["B", "A"] and got[0]["because"] == [{"name": "Many", "plays": None}]


def test_an_artist_with_no_album_of_their_own_is_left_out_and_an_album_beats_an_ep(conn):
    own(conn, "Slow", 1)
    fake = FakeLB(similar={1: [(10, "Singles Only"), (11, "Both")]},
                  albums={10: [("Hit", "Single")], 11: [("Short", "EP"), ("Long", "Album")]})
    got = foryou.pick(conn, client(fake), played(Slow=5))
    assert [(p["artist"], p["album"]) for p in got] == [("Both", "Long")]


def test_missing_albums_are_by_artists_you_play_and_not_owned_hidden_or_unreleased(conn):
    slow, quiet = own(conn, "Slow", 1), own(conn, "Quiet", 2)
    want = release(conn, slow, "Second", "2020-01-01")
    release(conn, slow, "Third", "2021-01-01", owned=True), release(conn, slow, "Hidden", "2022-01-01", hidden="user")
    release(conn, slow, "Soon", "2999-01-01"), release(conn, slow, "Song", "2023-01-01", type="single")
    release(conn, quiet, "Never Played", "2020-01-01")
    got = foryou.pick(conn, client(FakeLB()), played(Slow=5))
    assert [(p["kind"], p["album"], p["release_id"]) for p in got] == [("album", "Second", want)]


# ---------------------------------------------------------------- who an artist is

def test_an_artist_without_an_id_is_recognised_by_their_songs(conn):
    own(conn, "MF DOOM", songs=("Guest Song", "Doomsday"))
    fake = FakeLB(similar={1: [(10, "New")]}, lookup={
        ("MF DOOM", "Guest Song"): {"artist_credit_name": "MF DOOM feat. X", "artist_mbids": [mbid(1), mbid(2)]},
        ("MF DOOM", "Doomsday"): {"artist_credit_name": "MF DOOM", "artist_mbids": [mbid(1)]}})
    assert artists(foryou.pick(conn, client(fake), {})) == ["New"]


@pytest.mark.parametrize("second, found", [(1, True), (2, False), (None, False)])
def test_another_spelling_needs_every_song_to_agree(conn, second, found):
    fake = FakeLB(lookup={("Will", "A"): {"artist_credit_name": "William", "artist_mbids": [mbid(1)]},
                          ("Will", "B"): {"artist_credit_name": "William", "artist_mbids": [mbid(second)] if second else []}})
    assert client(fake).find_artist("Will", ["A", "B"]) == (mbid(1) if found else None)


# ---------------------------------------------------------------- keeping them

def test_a_refresh_replaces_the_picks_and_a_failed_one_keeps_them(conn):
    own(conn, "Slow", 1)
    st = foryou.refresh(conn, client(FakeLB(similar={1: [(10, "First")]}, top=[("Slow", mbid(1), 7)]), conn), env={})
    assert st["ok"] and st["count"] == 1 and st["sources"] == {"ListenBrainz": "ok: 1 artists"}
    st = foryou.refresh(conn, client(FakeLB(fail=urllib.error.URLError("down")), conn), env={})
    now = foryou.current(conn)
    assert not st["ok"] and artists(now["picks"]) == ["First"] and "did not answer" in now["status"]["error"]
    foryou.refresh(conn, client(FakeLB(similar={1: [(11, "Second")]}), conn), env={})
    assert artists(foryou.current(conn)["picks"]) == ["First"]  # similar artists are kept for a week
    conn.execute("UPDATE catalog_cache SET fetched_at = datetime('now', '-8 days')")
    foryou.refresh(conn, client(FakeLB(similar={1: [(11, "Second")]}), conn), env={})
    assert artists(foryou.current(conn)["picks"]) == ["Second"]


def test_a_refresh_keeps_how_often_each_artist_was_played(conn):
    own(conn, "Slow", 1)
    foryou.refresh(conn, client(FakeLB(similar={1: [(10, "First")]}, top=[("Slow", mbid(1), 7)]), conn), env={})
    assert [tuple(r) for r in conn.execute("SELECT norm_name, plays FROM artist_play")] == [("slow", 7)]
    foryou.refresh(conn, client(FakeLB(fail=urllib.error.URLError("down")), conn), env={})  # nothing read: the last count stays
    assert conn.execute("SELECT COUNT(*) FROM artist_play").fetchone()[0] == 1


def test_not_for_me_hides_a_pick_for_good_until_it_is_taken_back(conn):
    own(conn, "Slow", 1)
    fake = FakeLB(similar={1: [(10, "First"), (11, "Second")]})
    foryou.refresh(conn, client(fake), env={})
    first = foryou.current(conn)["picks"][0]
    assert foryou.dismiss(conn, first["id"]) == first["artist"] and foryou.dismiss(conn, 999) is None
    left = artists(foryou.current(conn)["picks"])
    assert first["artist"] not in left and len(left) == 1
    foryou.refresh(conn, client(fake), env={})
    assert artists(foryou.current(conn)["picks"]) == left
    assert foryou.restore(conn, first["artist"].upper()) == 1
    foryou.refresh(conn, client(fake), env={})
    assert first["artist"] in artists(foryou.current(conn)["picks"])


def test_a_pick_goes_once_the_artist_is_in_the_library(conn):
    own(conn, "Slow", 1)
    foryou.refresh(conn, client(FakeLB(similar={1: [(10, "First")]})), env={})
    own(conn, "First")
    assert foryou.current(conn)["picks"] == []


def test_a_refused_token_is_raised_and_the_token_is_never_stored_or_shown(conn):
    own(conn, "Slow", 1)
    foryou.refresh(conn, client(FakeLB(similar={1: [(10, "First")]}), conn), env={})
    denied = FakeLB(fail=urllib.error.HTTPError("u", 401, "no", {}, None))
    with pytest.raises(TokenRefused) as exc:
        foryou.refresh(conn, client(denied, conn), env={})
    assert TOKEN not in str(exc.value) and len(foryou.current(conn)["picks"]) == 1
    assert not any(TOKEN in line for line in conn.iterdump())


def test_a_busy_listenbrainz_is_asked_again_a_few_times():
    busy = FakeLB(fail=urllib.error.HTTPError("u", 503, "busy", {}, None))
    with pytest.raises(ListenBrainzError, match="HTTP 503"):
        client(busy).similar(mbid(1))
    assert len(busy.requests) == 3


# ---------------------------------------------------------------- where plays come from

class Resp:
    def __init__(self, body, code=200):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, ma=None, users=(), items=(), fail=None):
        self.ma, self.users, self.items, self.fail, self.calls = ma, list(users), list(items), fail, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if self.fail:
            raise self.fail
        return Resp(self.ma)

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return Resp(self.users if url.endswith("/Users") else {"Items": self.items})


MA = {"CADENCE_MA_URL": "http://ma:8095/", "CADENCE_MA_TOKEN": "ma-secret"}
JF = {"CADENCE_JELLYFIN_URL": "http://jf:8096", "CADENCE_JELLYFIN_TOKEN": "jf-secret"}


def song(artist, plays):
    return {"AlbumArtist": artist, "UserData": {"PlayCount": plays}}


def test_the_same_plays_in_two_places_are_not_added_up():
    http = FakeHttp(ma=[{"item": {"name": "Slow"}, "play_count": 40}], users=[{"Id": "u1", "Name": "Me"}],
                    items=[song("Slow", 12), song("Slow", 10), song("The Loud", 5), song("Various Artists", 99), song(None, 3)])
    got, notes = listening.top_artists(client(FakeLB(top=[("slow", mbid(1), 38)])), http=http, env={**MA, **JF})
    assert got["slow"] == {"name": "slow", "mbid": mbid(1), "plays": 40}
    assert got["loud"]["plays"] == 5 and len(got) == 2 and all(n.startswith("ok") for n in notes.values())
    assert http.calls[0][0] == "http://ma:8095/api" and http.calls[0][1]["json"]["command"] == "statistics/top_items"
    assert http.calls[2][1]["params"]["userId"] == "u1"


def test_several_jellyfin_users_need_a_name():
    users = [{"Id": "u1", "Name": "Me"}, {"Id": "u2", "Name": "Guest"}]
    _, notes = listening.top_artists(http=FakeHttp(users=users), env=JF)
    assert "CADENCE_JELLYFIN_USER" in notes["Jellyfin"]
    http = FakeHttp(users=users, items=[song("Slow", 1)])
    got, _ = listening.top_artists(http=http, env={**JF, "CADENCE_JELLYFIN_USER": "guest"})
    assert "slow" in got and http.calls[1][1]["params"]["userId"] == "u2"


@pytest.mark.parametrize("http, says", [(FakeHttp(ma={"error_code": 1}), "no listening statistics"),
                                        (FakeHttp(ma=[{"item": 3}]), "could not read"),
                                        (FakeHttp(fail=requests.ConnectionError("http://ma ma-secret")), "unreachable")])
def test_a_place_that_fails_is_a_note_and_the_others_still_count(http, says):
    got, notes = listening.top_artists(client(FakeLB(top=[("Slow", mbid(1), 3)])), http=http, env=MA)
    assert "slow" in got and says in notes["Music Assistant"] and "ma-secret" not in notes["Music Assistant"]


# ---------------------------------------------------------------- the command

def test_command_without_a_token_says_what_to_set(conn, monkeypatch, capsys):
    monkeypatch.delenv("CADENCE_LISTENBRAINZ_TOKEN", raising=False)
    args = cli.build_parser().parse_args(["for-you", "--refresh"])
    assert args.fn(args, conn) == 2 and "CADENCE_LISTENBRAINZ_TOKEN" in capsys.readouterr().err
