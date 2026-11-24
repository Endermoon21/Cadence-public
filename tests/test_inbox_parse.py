import pytest

from cadence.inbox.parse import RequestError, parse_request
from tests.fetch_fakes import add_artist, add_release, ledger


@pytest.fixture
def conn():
    c = ledger()
    wp = add_artist(c, "Will Paquin", tidal_id=10)
    add_release(c, wp, "Hyperventilating", 1, date="2021-05-01")
    add_release(c, wp, "Kinda Lonely", 2, type="ep", date="2024-03-01")
    add_release(c, wp, "Wonderful Life", 3, date="2023-09-01")
    add_release(c, wp, "Newer Single", 4, type="single", date="2025-01-01")
    ny = add_artist(c, "Neil Young", tidal_id=11)
    add_release(c, ny, "Harvest", 5, date="1972-02-01")
    add_artist(c, "Pending Person", tidal_id=12, match="pending")
    c.execute("INSERT INTO artist_alias(alias_norm, artist_id) VALUES ('ny and crazy horse', ?)", (ny,))
    c.commit()
    return c


@pytest.mark.parametrize("text, scope, release", [
    ("get the new Will Paquin album", "release", "Wonderful Life"),
    ("Hey Cadence, download Will Paquin's latest album", "release", "Wonderful Life"),
    ("grab the newest will paquin EP", "release", "Kinda Lonely"),
    ("get the latest single by Will Paquin", "release", "Newer Single"),
    ("get Hyperventilating by Will Paquin", "release", "Hyperventilating"),
    ("please fetch Will Paquin's Hyperventilating", "release", "Hyperventilating"),
    ("get Harvest by NY & Crazy Horse", "release", "Harvest"),
    ("get the rest of Neil Young", "partial", None),
    ("download everything by Neil Young", "all", None),
])
def test_requests_that_resolve(conn, text, scope, release):
    i = parse_request(conn, text)
    assert (i.scope, i.release) == (scope, release)


@pytest.mark.parametrize("text, why", [
    ("get the new Taylor Swift album", "no artist in the ledger"),
    ("get the new Pending Person album", "no artist in the ledger"),  # not matched to Tidal: never planned
    ("get Harvest Moon by Neil Young", "no release called 'harvest moon'"),
    ("get Will Paquin's album", "which release by Will Paquin"),
    ("", "empty"),
])
def test_requests_that_do_not_resolve_say_why(conn, text, why):
    with pytest.raises(RequestError, match=why):
        parse_request(conn, text)


def test_the_label_reads_back_what_will_be_planned(conn):
    assert parse_request(conn, "get the new will paquin album").label() == "Wonderful Life by Will Paquin"
    assert "already own" in parse_request(conn, "the rest of neil young").label()
