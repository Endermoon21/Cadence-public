"""Review fixes for Add / serve: a job that cannot start or connect ends as failed, an artist left without a catalogue can
be finished, an id-less Tidal result, URL-encoded links, and clean names. Fakes only: no network, no tidalapi."""
from __future__ import annotations

import sqlite3
import threading
from types import SimpleNamespace as NS

import pytest
import requests

from cadence.catalog import add
from cadence.inbox import search_page
from cadence.sources.base import ArtistRef
from tests.fakes import FakeSession
from tests.fetch_fakes import add_artist as ledger_artist, add_release
from tests.test_add import WP, catalog, conn, site, wait_job  # noqa: F401  (fixtures)
from tests.test_tidal_source import catalog as tidal_catalog


def _search(site, q="will"):
    assert site.s.post(f"{site.base}/add/search", json={"q": q}).status_code == 200


# ---- 9. a job that cannot connect or start does not block every later add ----

def test_a_connect_failure_in_the_sync_thread_ends_the_job_as_failed(site):
    _search(site)
    real, calls = site.inbox.connect, []

    def flaky():
        calls.append(1)
        if len(calls) == 2:  # 1: add_start writes the artist, 2: the sync thread
            raise sqlite3.OperationalError("unable to open database file")
        return real()
    site.inbox.connect = flaky
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 202
    j = wait_job(site, r.json()["job"], timeout=3)
    assert j["state"] == "failed" and "unable to open" in j["error"]
    assert site.inbox.running_add() is None
    site.inbox.connect = real
    assert site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).status_code == 202  # not a 409 until restart


def test_a_thread_that_cannot_start_ends_the_job_and_the_artist_can_be_finished(site, monkeypatch):
    _search(site)
    real = threading.Thread.start

    def start(self):
        if self.name.startswith("cadence-add-"):
            raise RuntimeError("can't start new thread")
        return real(self)
    monkeypatch.setattr(threading.Thread, "start", start)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 503 and "can't start" in r.json()["error"]
    assert site.inbox.running_add() is None
    assert site.s.get(f"{site.base}/add/job/{r.json()['job']}").json()["state"] == "failed"
    monkeypatch.setattr(threading.Thread, "start", real)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 202 and r.json()["how"] == "resumed"
    assert wait_job(site, r.json()["job"])["state"] == "done"


# ---- 10. an artist left without a catalogue can be finished ----

def test_an_artist_with_no_releases_is_finished_not_refused_or_duplicated(conn):
    aid, _ = add.add_artist(conn, 1, "Will Paquin")
    again, how = add.add_artist(conn, 1, "Will Paquin")
    assert (again, how) == (aid, "resumed")
    assert conn.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1
    add.sync_added(conn, catalog(), aid)
    with pytest.raises(add.AddError, match="already in the ledger as Will Paquin"):  # it has releases now
        add.add_artist(conn, 1, "Will Paquin")


def test_search_flags_an_artist_that_still_needs_its_catalogue(conn):
    aid, _ = add.add_artist(conn, 1, "Will Paquin")
    (m,) = add.search(conn, catalog(will=[WP]), "will")
    assert m.artist_id == aid and m.needs_sync and add.to_json([m])[0]["needs_sync"] is True
    add.sync_added(conn, catalog(), aid)
    (m,) = add.search(conn, catalog(will=[WP]), "will")
    assert not m.needs_sync and "needs_sync" not in add.to_json([m])[0]


def test_after_a_paused_sync_add_finishes_it_instead_of_a_409(site):
    def tripping():
        cat = catalog(will=[WP])
        cat.trip_on_releases = 1
        return cat
    _search(site)
    good = site.adder.cat_factory
    site.adder.cat_factory = tripping
    assert wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()["job"])["state"] == "paused"
    site.adder.cat_factory = good
    _search(site)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 202 and r.json()["how"] == "resumed"
    j = wait_job(site, r.json()["job"])
    assert j["state"] == "done" and "finished" in j["summary"]
    c = sqlite3.connect(site.path)
    try:
        assert c.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM release").fetchone()[0] > 0
    finally:
        c.close()
    assert site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).status_code == 409  # has releases: refused


def _results(site):
    return site.s.post(f"{site.base}/add/search", json={"q": "will"}).json()["results"]


def test_the_add_page_offers_finish_adding_for_an_artist_whose_sync_was_cut_short(site):
    page = site.s.get(f"{site.base}/add").text
    assert "needs_sync" in page and "Finish adding" in page
    assert "Added earlier, but its albums were never fetched." in page
    # the branch that shows only "Already in your library -> Find files" is for an artist that needs nothing
    assert "h.artist_id&&!h.needs_sync" in page and "Already in your library" in page and "Find files" in page
    assert "add(h,btn)" in page  # the button posts the same /add/artist request as a new artist's Add
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page  # names stay textContent / property based


def test_a_search_result_for_an_artist_without_releases_says_needs_sync_and_add_resumes_it(site):
    def tripping():
        cat = catalog(will=[WP])
        cat.trip_on_releases = 1
        return cat
    _search(site)
    good = site.adder.cat_factory
    site.adder.cat_factory = tripping
    first = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()
    assert wait_job(site, first["job"])["state"] == "paused"  # in the ledger, no releases
    site.adder.cat_factory = good
    (hit,) = _results(site)
    assert hit == {"tidal_id": 1, "name": "Will Paquin", "artist_id": first["artist_id"], "needs_sync": True}
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})  # what the "Finish adding" button posts
    assert r.status_code == 202 and r.json()["how"] == "resumed" and r.json()["artist_id"] == first["artist_id"]
    assert wait_job(site, r.json()["job"])["state"] == "done"
    c = sqlite3.connect(site.path)
    try:
        assert c.execute("SELECT COUNT(*) FROM artist").fetchone()[0] == 1  # no duplicate artist
        assert c.execute("SELECT COUNT(*) FROM release").fetchone()[0] > 0
    finally:
        c.close()
    (hit,) = _results(site)  # finished: a normal in-library artist again, no flag
    assert hit["artist_id"] == first["artist_id"] and "needs_sync" not in hit


# ---- 11. one id-less Tidal result does not break the search ----

def test_an_artist_result_without_an_id_is_skipped():
    s = FakeSession(search_result=[NS(id=None, name="Ghost"), NS(id=2, name="Will"), NS(id="x", name="Odd"),
                                   NS(id="7", name="Seven")])
    cat, _, _ = tidal_catalog(s)
    assert cat.search_artists("Will") == [ArtistRef(2, "Will"), ArtistRef(7, "Seven")]


# ---- 13. the "other albums" link is URL-encoded ----

def test_the_other_albums_link_encodes_the_artist_name(conn):
    aid = ledger_artist(conn, "Simon & Garfunkel", tidal_id=5)
    rid = add_release(conn, aid, "Bookends", 77)
    html = search_page.release_page(conn, rid)
    assert "href='/search?q=Simon%20%26%20Garfunkel'" in html


# ---- 14. clean names, ids that fit, huge job numbers ----

def test_control_characters_and_bidi_overrides_are_stripped_before_storing_and_logging(conn):
    aid, _ = add.add_artist(conn, 5, "Ev‮il\x00 ​Band s")
    name = conn.execute("SELECT name FROM artist WHERE id = ?", (aid,)).fetchone()[0]
    assert name == "Evil Band s"  # the line separator is whitespace: collapsed, not glued
    for e in conn.execute("SELECT * FROM event_log WHERE kind = 'artist.add'"):
        assert all(ch.isprintable() for ch in e["message"] + (e["subject"] or ""))
    (m,) = add.search(conn, catalog(x=[ArtistRef(9, "Bad‮Name")]), "x")
    assert m.name == "BadName"
    a2, _ = add.add_artist(conn, 6, "Zwj‍Keeps")  # joiners are not format noise: some scripts need them
    assert "‍" in conn.execute("SELECT name FROM artist WHERE id = ?", (a2,)).fetchone()[0]


def test_a_tidal_id_above_the_database_limit_is_an_add_error_not_an_overflow(conn):
    with pytest.raises(add.AddError):
        add.add_artist(conn, 2**70, "X")
    with pytest.raises(add.AddError):
        add.add_artist(conn, 2**63, "X")
    assert add.add_artist(conn, 2**63 - 1, "Fits")[1] == "added"
    assert add.search(conn, catalog(x=[ArtistRef(2**70, "Huge"), ArtistRef(3, "Fine")]), "x")[0].name == "Fine"


@pytest.mark.parametrize("path", ["/add/job/", "/search/", "/api/requests/"])
def test_a_huge_number_in_a_route_is_a_404_not_a_500(site, path):
    r = site.s.get(f"{site.base}{path}{'9' * 5000}", headers={"Authorization": f"Bearer {'k' * 32}"})
    assert r.status_code == 404
    r = site.s.get(f"{site.base}{path}{'9' * 30}", headers={"Authorization": f"Bearer {'k' * 32}"})
    assert r.status_code in (404, 400)


def test_private_use_and_unassigned_characters_are_stripped_from_names(conn):
    # consistent with the card album names, which refuse them: U+E000 is private use (Co), U+0378 and U+10FFFF unassigned (Cn)
    assert add.clean_name("BandName͸s\U0010ffff") == "BandNames"
    (m,) = add.search(conn, catalog(x=[ArtistRef(9, "Private")]), "x")
    assert m.name == "Private"
    aid, _ = add.add_artist(conn, 7, "Un͸assigned")
    assert conn.execute("SELECT name FROM artist WHERE id = ?", (aid,)).fetchone()[0] == "Unassigned"


def test_clean_name_still_keeps_letters_marks_symbols_and_the_joiners():
    # (a regression guard: only Co and Cn were added to what is stripped)
    assert add.clean_name("Björk ☃ 日本 Zwj‍Keeps Zwnj‌Keeps") == "Björk ☃ 日本 Zwj‍Keeps Zwnj‌Keeps"
