"""An artist created by an album Tidal does not have (YouTube Music / MusicBrainz) is looked up on Tidal too, so it is not
left without a Tidal id for good (Led Zeppelin, 2026-12-18: every Tidal grab planned nothing)."""
from datetime import datetime, timezone

from cadence.catalog import addalbum
from cadence.gate.bucket import GatePaused
from cadence.sources.base import ArtistRef
from tests.fetch_fakes import add_artist, ledger

TRACKS = [{"title": "Whole Lotta Love", "seconds": 333, "number": 1, "disc": 1}]


class Tidal:
    def __init__(self, found=(), error=None):
        self.found, self.error, self.asked = list(found), error, []

    def search_artists(self, name):
        self.asked.append(name)
        if self.error:
            raise self.error
        return self.found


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


def test_two_exact_matches_wait_for_the_owner_and_say_so():
    conn = ledger()
    res = add(conn, Tidal([ArtistRef(41, "Led Zeppelin"), ArtistRef(43, "Led Zeppelin")]))
    assert row(conn)["tidal_match"] == "ambiguous" and "several artists" in res["warnings"][0]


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
