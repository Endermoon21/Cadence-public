"""An artist created by an album Tidal does not have (YouTube Music / MusicBrainz) is looked up on Tidal too, so it is not
left without a Tidal id for good (Led Zeppelin, 2026-12-18: every Tidal grab planned nothing)."""
from datetime import datetime, timezone

from cadence.catalog import addalbum
from cadence.gate.bucket import GatePaused
from cadence.sources.base import ArtistRef, ReleaseDTO
from tests.fetch_fakes import add_artist, ledger

TRACKS = [{"title": "Whole Lotta Love", "seconds": 333, "number": 1, "disc": 1}]


class Tidal:
    """`found`: ArtistRefs; `albums`: {tidal artist id: [album titles]} (the default gives every artist the album added)."""

    def __init__(self, found=(), error=None, albums=None):
        self.found, self.error, self.asked, self.albums = list(found), error, [], albums

    def search_artists(self, name):
        self.asked.append(name)
        if self.error:
            raise self.error
        return self.found

    def artist_releases(self, tid):
        titles = ["Led Zeppelin II", "Houses of the Holy"] if self.albums is None else self.albums.get(tid, [])
        return [ReleaseDTO(tidal_id=1000 + i, title=t, type="album", release_date="1969-01-01", num_tracks=9, upc=None, version=None, explicit=None, available=True,
                           artists=(ArtistRef(tid, "x"),)) for i, t in enumerate(titles)]


def add(conn, tidal, artist="Led Zeppelin", ref="ytm-1"):
    return addalbum.add_external_album(conn, "ytm", ref, "Led Zeppelin II", artist, "1969", "album", TRACKS, tidal=tidal)


def row(conn, name="Led Zeppelin"):
    return conn.execute("SELECT * FROM artist WHERE name = ?", (name,)).fetchone()


def test_a_new_artist_with_one_exact_tidal_match_is_matched():
    conn = ledger()
    res = add(conn, Tidal([ArtistRef(41, "Led Zeppelin"), ArtistRef(42, "Led Zeppelin Tribute")]))
    a = row(conn)
    assert (a["tidal_id"], a["tidal_match"]) == (41, "auto") and res["artist_created"] and res["warnings"] == []
    # the album itself is still Soulseek-only: no Tidal id on the release or its tracks
    assert conn.execute("SELECT available FROM release").fetchone()[0] == 0


def test_two_exact_matches_both_with_the_album_wait_for_the_owner_and_say_so():
    conn = ledger()
    res = add(conn, Tidal([ArtistRef(41, "Led Zeppelin"), ArtistRef(43, "Led Zeppelin")]))
    a = row(conn)
    assert (a["tidal_match"], a["tidal_id"]) == ("ambiguous", None) and "none can be shown" in res["warnings"][0]


def test_two_exact_matches_only_one_with_the_album_is_matched():
    conn = ledger()
    add(conn, Tidal([ArtistRef(41, "Led Zeppelin"), ArtistRef(43, "Led Zeppelin")], albums={41: ["Led Zeppelin II"], 43: ["Other"]}))
    assert (row(conn)["tidal_id"], row(conn)["tidal_match"]) == (41, "auto")


def test_a_lone_exact_namesake_with_none_of_our_albums_is_not_linked():
    """HOME: the only Tidal artist called Home has no album we own, so it is another act."""
    conn = ledger()
    res = add(conn, Tidal([ArtistRef(41, "Led Zeppelin")], albums={41: ["Unrelated Album"]}))
    a = row(conn)
    assert (a["tidal_match"], a["tidal_id"]) == ("ambiguous", None) and "none can be shown" in res["warnings"][0]


def test_no_tidal_artist_is_a_note_and_a_none():
    conn = ledger()
    res = add(conn, Tidal([ArtistRef(44, "Someone Else")]))
    assert row(conn)["tidal_match"] == "none" and "no artist named" in res["warnings"][0]


def test_tidal_failing_or_paused_never_undoes_the_album():
    for err in (GatePaused(datetime.now(timezone.utc), "paused"), RuntimeError("down")):
        conn = ledger()
        res = add(conn, Tidal(error=err))
        a = row(conn)
        assert a["tidal_id"] is None and a["tidal_match"] == "none" and res["added"]
        assert "Tidal could not be asked" in res["warnings"][0]
        assert conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 1


def test_an_artist_the_ledger_already_had_is_left_as_the_owner_has_it():
    conn = ledger()
    add_artist(conn, "Led Zeppelin", tidal_id=None, match="none")
    tidal = Tidal([ArtistRef(41, "Led Zeppelin")])
    res = add(conn, tidal)
    assert tidal.asked == [] and row(conn)["tidal_id"] is None and not res["artist_created"]


def test_without_a_tidal_catalogue_nothing_changes():
    conn = ledger()
    res = add(conn, None)
    assert row(conn)["tidal_match"] == "none" and res["warnings"] == []


# ---- YouTube Music and MusicBrainz ids (catalog/artistids.py) ----

class Ytm:
    def __init__(self, channels=(), albums=None, error=None):
        self.channels, self.albums, self.error = list(channels), albums or {}, error

    def search_artists(self, name):
        if self.error:
            raise self.error
        return self.channels

    def artist_albums(self, channel):
        return self.albums.get(channel, [])


def test_a_single_exact_ytm_channel_is_recorded_and_the_rest_are_not_guessed():
    conn = ledger()
    res = addalbum.add_external_album(conn, "ytm", "ytm-1", "Led Zeppelin II", "Led Zeppelin", "1969", "album", TRACKS,
                                      ytm=Ytm([{"channelId": "UC1", "name": "Led Zeppelin"}],
                                              albums={"UC1": [{"title": "Led Zeppelin II"}]}))
    a = row(conn)
    assert a["ytm_channel_id"] == "UC1" and res["warnings"] == []
    assert conn.execute("SELECT state, external_id FROM artist_source WHERE provider = 'ytm'").fetchone()[:] == ("ok", "UC1")
    conn = ledger()
    res = addalbum.add_external_album(conn, "ytm", "ytm-1", "Led Zeppelin II", "Led Zeppelin", "1969", "album", TRACKS,
                                      ytm=Ytm([{"channelId": "UC1", "name": "Led Zeppelin"},
                                               {"channelId": "UC2", "name": "Led Zeppelin"}]))
    assert not row(conn)["ytm_channel_id"] and "several channels" in res["warnings"][0]
    assert conn.execute("SELECT state FROM artist_source WHERE provider = 'ytm'").fetchone()[0] == "ambiguous"


def test_a_lone_ytm_namesake_sharing_no_album_is_not_linked():
    conn = ledger()
    res = addalbum.add_external_album(conn, "ytm", "ytm-1", "Led Zeppelin II", "Led Zeppelin", "1969", "album", TRACKS,
                                      ytm=Ytm([{"channelId": "UC9", "name": "Led Zeppelin"}], albums={"UC9": [{"title": "Nope"}]}))
    assert not row(conn)["ytm_channel_id"] and "several channels" in res["warnings"][0]


def test_ytm_down_is_a_warning_and_records_nothing():
    conn = ledger()
    res = addalbum.add_external_album(conn, "ytm", "ytm-1", "Led Zeppelin II", "Led Zeppelin", "1969", "album", TRACKS,
                                      ytm=Ytm(error=RuntimeError("down")))
    assert not row(conn)["ytm_channel_id"] and "could not be asked" in res["warnings"][0]
    assert conn.execute("SELECT COUNT(*) FROM artist_source").fetchone()[0] == 0 and res["added"]


def test_artist_match_command_dry_run_shows_and_execute_records(monkeypatch, capsys):
    import argparse

    from cadence import cli
    conn = ledger()
    add_artist(conn, "Woob", tidal_id=None, match="none")
    conn.execute("INSERT INTO release(artist_id, role, title, norm_title, type) VALUES (1, 'own', 'Hum', 'hum', 'album')")
    conn.commit()
    monkeypatch.setattr("cadence.sources.ytm.YtmClient",
                        lambda conn=None: Ytm([{"channelId": "UCw", "name": "Woob"}], albums={"UCw": [{"title": "Hum"}]}))
    args = argparse.Namespace(artist="Woob", limit=None, providers=["ytm"], execute=False, max_calls=1, interval=1.0, burst=1)
    assert cli.cmd_artist_match(args, conn) == 0
    out = capsys.readouterr().out
    assert "UCw" in out and "dry run" in out
    assert not conn.execute("SELECT ytm_channel_id FROM artist").fetchone()[0]
    args.execute = True
    assert cli.cmd_artist_match(args, conn) == 0
    assert conn.execute("SELECT ytm_channel_id FROM artist").fetchone()[0] == "UCw"
