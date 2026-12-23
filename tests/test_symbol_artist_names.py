"""An artist whose name is only symbols ("@", "!!!") is a real artist, not "no usable artist name" (Autosmile by "@",
2026-12-23: the add stopped because fold() drops every symbol and left an empty key)."""
import pytest

from cadence.catalog import addalbum
from cadence.identity.normalize import norm_artist
from tests.fetch_fakes import ledger

TRACKS = [{"title": "Intro", "seconds": 100, "number": 1, "disc": 1}]


def test_symbol_names_keep_a_distinct_key():
    assert norm_artist("@") == "@" == norm_artist(" ＠ ")
    assert norm_artist("!!!") == "!!!" != norm_artist("???")
    assert norm_artist("The Who") == "who"


@pytest.mark.parametrize("name", ["", "   ", "\u200b"])
def test_a_name_with_nothing_in_it_is_still_refused(name):
    with pytest.raises(addalbum.AlbumAddError, match="no usable artist name"):
        addalbum.add_external_album(ledger(), "ytm", "ytm-1", "Autosmile", name, "2020", "album", TRACKS)


def test_an_album_by_at_sign_is_added_and_found_again():
    conn = ledger()
    res = addalbum.add_external_album(conn, "ytm", "ytm-1", "Autosmile", "@", "2020", "album", TRACKS)
    assert res["artist_created"]
    assert conn.execute("SELECT name, norm_name FROM artist").fetchone()[:] == ("@", "@")
    again = addalbum.add_external_album(conn, "ytm", "ytm-1", "Autosmile", "＠", "2020", "album", TRACKS)
    assert again["artist_id"] == res["artist_id"] and not again["artist_created"]
