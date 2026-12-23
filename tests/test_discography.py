"""Three-provider discography (phase 3): MusicBrainz and YouTube Music listings, pinning, the merge rules, writing the
merge and the dry-run report. Fakes only: no MusicBrainz, YouTube Music or Tidal calls."""
from __future__ import annotations

import json
import urllib.parse

import pytest

from cadence import cli
from cadence.catalog import discography as d
from cadence.catalog.discography import Have, Listing, merge
from cadence.catalog.sync import sync_artist
from cadence.ledger import db
from cadence.sources import base as dto
from cadence.sources.base import ArtistRef
from cadence.sources.musicbrainz import MusicBrainz
from cadence.sources.ytm import YtmClient
from tests.fakes import FakeCatalog, make_gate, rel, trk
from tests.fetch_fakes import add_artist, add_release, ledger

NY = "75167b8b-44e4-407b-9d35-effe87b223cf"
OTHER = "22222222-2222-2222-2222-222222222222"
CH = "UC" + "a" * 22
CH2 = "UC" + "b" * 22


def mb(title, ref=None, kind="album", date=None, tracks=None, barcodes=(), secondary=()):
    return Listing("mb", ref or f"mb-{title}-{date}", title, kind, date, tracks, tuple(barcodes), tuple(secondary))


def yt(title, ref=None, kind="album", year=None):
    return Listing("ytm", ref or f"MPREb_{abs(hash((title, year))) % 10**8:08d}", title, kind, year)


def have(i, title, kind="album", date=None, tracks=None, upc=None, refs=(), role="own"):
    return Have(i, title, kind, date, tracks, upc, role, refs=set(refs) or {("tidal", str(i))})


# ---- merge rules ------------------------------------------------------------------------------------------------

CASES = [
    # (what it shows, haves, listing, expected (have id, rule) or None)
    ("deluxe edition joins the album", [have(1, "Harvest", date="1972-02-01", tracks=10)],
     mb("Harvest (Deluxe Edition)", date="1972", tracks=10), (1, "year")),
    ("remaster tag is ignored", [have(1, "After the Gold Rush (2009 Remaster)", date="1970-09-19")],
     mb("After the Gold Rush", date="1970-08-31"), (1, "year")),
    ("barcode beats a far-off year", [have(1, "Harvest", date="2009-07-14", upc="0093624989213")],
     mb("Harvest", date="1972", barcodes=["093624989213"]), (1, "barcode")),
    ("a reissue dated years later joins by title when its title says so",
     [have(1, "Tonight's the Night (Remastered)", date="2016-01-01", tracks=12)],
     mb("Tonight's the Night", date="1975-06-20", tracks=12), (1, "title")),
    ("a plain-titled release dated years later is not assumed to be the same one",
     [have(1, "Tonight's the Night", date="2016-01-01", tracks=12)],
     mb("Tonight's the Night", date="1975-06-20", tracks=12), None),
    ("two same-titled albums years apart are told apart by year only when both are known",
     [have(1, "Greatest Hits", date="1990", tracks=12), have(2, "Greatest Hits", date="2004", tracks=16)],
     mb("Greatest Hits", date="2004", tracks=16), (2, "year")),
    ("an album with very different track counts is not the same album",
     [have(1, "Live Rust", date="1979", tracks=16)], mb("Live Rust", date="1979", tracks=8), None),
    ("a single is not the album of the same name", [have(1, "Harvest Moon", date="1992", tracks=10)],
     mb("Harvest Moon", kind="single", date="1992", tracks=2), None),
    ("EP and single are one family", [have(1, "Sugar Mountain", kind="single", date="2008")],
     mb("Sugar Mountain", kind="ep", date="2008"), (1, "year")),
    ("album and compilation are one family", [have(1, "Decade", date="1977", tracks=35)],
     mb("Decade", kind="compilation", date="1977", tracks=35, secondary=["Compilation"]), (1, "year")),
    ("own releases win over appears-on", [have(1, "Ragged Glory", date="1990", role="appears_on"),
                                           have(2, "Ragged Glory", date="1990")],
     mb("Ragged Glory", date="1990"), (2, "year")),
    ("a YouTube Music year joins its album", [have(1, "Le Noise", date="2010-09-28")], yt("Le Noise", year="2010"),
     (1, "year")),
    ("a remix is not its original", [have(1, "Slugs", date="2023")],
     mb("Slugs (yeule & Kin Leonn Remix)", kind="single", date="2024"), None),
    ("a live version is not the studio release", [have(1, "Undercover of the Night", kind="single", date="1983")],
     mb("Undercover of the Night (Live)", kind="single", date="2011"), None),
    ("a rough mix is not the finished album", [have(1, "Photograph", kind="single", date="1983")],
     yt("Photograph (Rough Mix Version)", kind="single", year="2024"), None),
    ("a remix joins the remix a provider lists under other words",
     [have(1, "Slugs (Remix)", kind="single", date="2024")],
     mb("Slugs (yeule & Kin Leonn Remix)", kind="single", date="2024"), (1, "year")),
    ("a live album joins the same live album worded differently",
     [have(1, "Foo (Live)", date="2011", tracks=12)], mb("Foo (Live at the Forum)", date="2011", tracks=12), (1, "year")),
    ("a deluxe or remastered reissue is still the album",
     [have(1, "Harvest", date="1972", tracks=10)], mb("Harvest (2016 Remaster)", date="1972", tracks=10), (1, "year")),
    ("an EP YouTube Music names joins the album Tidal filed it as", [have(1, "Ep2", kind="album", date="2024")],
     yt("Ep2", kind="ep", year="2024"), (1, "year")),
    ("an EP and an album that differ in length stay apart", [have(1, "Ep2", kind="album", date="2024", tracks=14)],
     mb("Ep2", kind="ep", date="2024", tracks=5), None),
    ("a single never joins its parent album", [have(1, "Ep2", kind="album", date="2024")],
     yt("Ep2", kind="single", year="2024"), None),
    ("a remaster joins the original years apart", [have(1, "Harvest (Remastered)", date="2016", tracks=10)],
     mb("Harvest", date="1972", tracks=10), (1, "title")),
    ("a remaster naming its year joins when that year is the other release's",
     [have(1, "Exile On Main Street", date="2010", tracks=18)],
     mb("Exile On Main Street (Remastered 2010)", date="1972", tracks=18), (1, "title")),
    ("a remaster naming a year that is nobody's does not join a stranger",
     [have(1, "Animal", kind="single", date="2023", tracks=1)],
     mb("Animal (Remastered 2017)", kind="single", date="1987", tracks=1), None),
    ("the same title years apart with no reissue marker is not the same release",
     [have(1, "Bossa Nova", date="2004", tracks=12)], mb("Bossa Nova", date="2026", tracks=12), None),
    ("an unknown title is new", [have(1, "Harvest", date="1972")], mb("Hitchhiker", date="2017"), None),
]


@pytest.mark.parametrize("what,haves,listing,want", CASES, ids=[c[0] for c in CASES])
def test_merge_rules(what, haves, listing, want):
    got = d.match(listing, haves)
    assert (None if got is None else (got[0].id, got[1])) == want


def test_merge_places_known_listings_attaches_and_groups_new_ones():
    haves = [have(1, "Harvest", date="1972", refs={("tidal", "1"), ("mb", "rg-harvest")})]
    m = merge(haves, [
        yt("Hitchhiker", year="2017"),                  # pairs with the MusicBrainz group below, placed after it
        mb("Harvest", ref="rg-harvest", date="1972"),   # already linked
        mb("Hitchhiker", ref="rg-hh", date="2017-09-08"),
        mb("Hitchhiker", ref="rg-hh-2", date="2017"),   # a second MusicBrainz group is never folded into the first
        yt("Homegrown", year="2020"), yt("Homegrown (Explicit)", year="2020"),
    ])
    assert [(li.ref, h.id) for li, h in m.known] == [("rg-harvest", 1)]
    assert m.attach == []
    groups = sorted([[li.provider for li in g] for g in m.new])
    assert groups == [["mb"], ["mb", "ytm"], ["ytm", "ytm"]]
    lead = next(g for g in m.new if len(g) == 2 and g[0].provider == "mb")[0]
    assert lead.ref == "rg-hh"                           # MusicBrainz leads, so its title and date are kept


def test_mb_listing_types_track_count_and_left_out_kinds():
    li, why = d.mb_listing({"mbid": "x", "title": "Decade", "primary_type": "Album", "secondary_types": ["Compilation"],
                            "first_release_date": "1977-10-28", "barcodes": ["0075992727322", ""],
                            "track_counts": [35, 35, 36, 24]})
    assert why is None and li.type == "compilation" and li.tracks == 35 and li.barcodes == ("75992727322",)
    assert li.year == 1977
    li, why = d.mb_listing({"mbid": "y", "title": "Talks", "primary_type": "Other", "secondary_types": ["Interview"]})
    assert li is None and why == "Interview"
    li, _ = d.mb_listing({"mbid": "z", "title": "Weird", "primary_type": "Broadcast"})
    assert li.type == "other" and li.tracks is None


# ---- pinning ----------------------------------------------------------------------------------------------------

def _pin(search_hits, listings, tidal_bases, stored=None, given=None, off=False):
    calls = []

    def listing(i):
        calls.append(i)
        if isinstance(listings.get(i), Exception):
            raise listings[i]
        return listings.get(i, [])
    p = d.pin("mb", "Neil Young", stored, lambda n: search_hits, listing, lambda e: e["title"], tidal_bases, given, off)
    return p, calls


T = [{"title": "Harvest"}, {"title": "Zuma"}, {"title": "Le Noise"}]


def test_pin_takes_one_exact_namesake_that_shares_albums():
    p, _ = _pin([{"id": "a", "name": "Neil Young"}, {"id": "b", "name": "Neil Youngblood"}], {"a": T}, {"harvest", "zuma"})
    assert (p.state, p.id, p.how, p.overlap) == ("ok", "a", "search", 2)


def test_pin_refuses_one_exact_namesake_that_shares_nothing_with_tidal():
    p, _ = _pin([{"id": "a", "name": "Neil Young"}], {"a": [{"title": "Polka Night"}]}, {"harvest", "zuma"})
    assert p.state == "ambiguous" and p.candidates[0]["overlap"] == 0


def test_pin_picks_among_namesakes_by_overlap_and_stays_ambiguous_on_a_tie():
    hits = [{"id": "a", "name": "Neil Young", "detail": "UK jazz"}, {"id": "b", "name": "neil young"}]
    p, _ = _pin(hits, {"a": [{"title": "Harvest"}], "b": T}, {"harvest", "zuma", "le noise"})
    assert (p.state, p.id, p.how) == ("ok", "b", "overlap")
    p, _ = _pin(hits, {"a": T, "b": T}, {"harvest", "zuma"})
    assert p.state == "ambiguous" and {c["id"] for c in p.candidates} == {"a", "b"}


def test_pin_uses_the_stored_or_given_id_and_honours_off_and_errors():
    p, calls = _pin([], {"s": T}, set(), stored="s")
    assert (p.state, p.id, p.how) == ("ok", "s", "ledger") and calls == ["s"]
    p, _ = _pin([], {"g": T}, set(), stored="s", given="g")
    assert (p.id, p.how) == ("g", "given")
    assert _pin([], {}, set(), stored="s", off=True)[0].state == "off"
    assert _pin([{"id": "a", "name": "Someone Else"}], {}, set())[0].state == "none"
    p, _ = _pin([{"id": "a", "name": "Neil Young"}], {"a": RuntimeError("boom?token=SECRET")}, set())
    assert p.state == "error" and "SECRET" not in p.error


# ---- MusicBrainz and YouTube Music clients ----------------------------------------------------------------------

class _Resp:
    def __init__(self, body):
        self.data = json.dumps(body).encode()

    def read(self):
        return self.data


def _mb_release(i, rg, title, *, barcode=None, tracks=(10,), date="1972", primary="Album", secondary=()):
    return {"id": f"{i:08d}-0000-0000-0000-000000000000", "barcode": barcode,
            "release-group": {"id": rg, "title": title, "primary-type": primary, "secondary-types": list(secondary),
                              "first-release-date": date},
            "media": [{"track-count": n} for n in tracks]}


class MbOpener:
    def __init__(self, releases):
        self.releases, self.requests = releases, []

    def __call__(self, req, timeout=None):
        url = urllib.parse.urlparse(req.full_url)
        q = urllib.parse.parse_qs(url.query)
        self.requests.append(q)
        if url.path == "/ws/2/artist/":
            return _Resp({"artists": [{"id": NY, "name": "Neil Young", "score": 100},
                                      {"id": OTHER, "name": "Neil Young", "disambiguation": "UK jazz", "score": 90}]})
        assert url.path == "/ws/2/release" and q["status"] == ["official"] and q["inc"] == ["release-groups+media"]
        rel_ = self.releases.get(q["artist"][0], [])
        off, lim = int(q["offset"][0]), int(q["limit"][0])
        return _Resp({"release-count": len(rel_), "releases": rel_[off:off + lim]})


RG_H, RG_Z, RG_T = (f"{c * 8}-1111-1111-1111-111111111111" for c in "abc")


def test_mb_discography_folds_releases_into_groups_and_pages():
    releases = [_mb_release(i, RG_H, "Harvest", barcode=f"07599272{i:04d}") for i in range(150)]
    releases += [_mb_release(900, RG_Z, "Zuma", tracks=(9,), date="1975-11-10"),
                 _mb_release(901, RG_T, "Talks", primary="Other", secondary=["Interview"], tracks=(5, 1), date="1990")]
    op = MbOpener({NY: releases})
    out = MusicBrainz(opener=op, sleep=lambda s: None).artist_discography(NY)
    assert len(op.requests) == 2                           # 152 releases: two pages of 100
    by = {g["title"]: g for g in out}
    assert len(by["Harvest"]["releases"]) == 150 and len(by["Harvest"]["barcodes"]) == 150
    assert by["Talks"]["track_counts"] == [6] and by["Talks"]["secondary_types"] == ["Interview"]
    assert [g["title"] for g in out] == ["Harvest", "Zuma", "Talks"]      # by first release date
    with pytest.raises(ValueError):
        MusicBrainz(opener=op).artist_discography("not-an-id")


class FakeYT:
    def __init__(self):
        self.calls = []

    def search(self, q, filter=None, limit=None):
        self.calls.append(("search", q, filter))
        return [{"browseId": CH, "artist": "Neil Young"}, {"browseId": "bad", "artist": "Neil Young"},
                {"browseId": CH2, "artist": "Neil Young Tribute"}]

    def get_artist(self, cid):
        self.calls.append(("artist", cid))
        return {"albums": {"browseId": cid, "params": "P1", "results": [{"browseId": "MPREb_aaaaaa", "title": "Harvest"}]},
                "singles": {"results": [{"browseId": "MPREb_ssssss", "title": "Harvest Moon", "year": "1992"},
                                        {"browseId": "javascript:x", "title": "nope"}]}}

    def get_artist_albums(self, cid, params, limit=100):
        self.calls.append(("albums", cid, params, limit))
        return [{"browseId": "MPREb_aaaaaa", "title": "Harvest", "type": "Album", "year": "1972"},
                {"browseId": "MPREb_zzzzzz", "title": "Zuma", "type": "Album", "year": 1975},
                {"browseId": "MPREb_eeeeee", "title": "Eldorado", "type": "EP", "year": "19xx"}]


def test_ytm_artist_search_and_listing():
    yt_ = FakeYT()
    c = YtmClient(yt_, sleep=lambda s: None)
    assert c.search_artists("Neil Young") == [{"channelId": CH, "name": "Neil Young"},
                                              {"channelId": CH2, "name": "Neil Young Tribute"}]
    got = c.artist_albums(CH)
    assert got == [{"browseId": "MPREb_aaaaaa", "title": "Harvest", "year": "1972", "type": "Album"},
                   {"browseId": "MPREb_zzzzzz", "title": "Zuma", "year": "1975", "type": "Album"},
                   {"browseId": "MPREb_eeeeee", "title": "Eldorado", "year": None, "type": "EP"},
                   {"browseId": "MPREb_ssssss", "title": "Harvest Moon", "year": "1992", "type": "Single"}]
    assert ("albums", CH, "P1", None) in yt_.calls
    with pytest.raises(ValueError):
        c.artist_albums("not a channel")


# ---- plan, apply and the report against a real ledger -----------------------------------------------------------

class FakeMB:
    def __init__(self, groups):
        self.groups, self.calls = groups, []

    def search_artists(self, name):
        self.calls.append(("search", name))
        return [{"mbid": NY, "name": "Neil Young", "disambiguation": ""},
                {"mbid": OTHER, "name": "Neil Young", "disambiguation": "UK jazz"}]

    def artist_discography(self, mbid):
        self.calls.append(("discog", mbid))
        return self.groups.get(mbid, [])


class FakeYtm:
    def __init__(self, albums):
        self.albums = albums

    def search_artists(self, name):
        return [{"channelId": CH, "name": "Neil Young"}]

    def artist_albums(self, cid):
        return self.albums


def g(mbid, title, date, kind="Album", secondary=(), tracks=(10,), barcodes=()):
    return {"mbid": mbid, "title": title, "primary_type": kind, "secondary_types": list(secondary),
            "first_release_date": date, "barcodes": list(barcodes), "track_counts": list(tracks), "releases": []}


GROUPS = {NY: [g("rg-harvest", "Harvest", "1972-02-01"), g("rg-zuma", "Zuma", "1975-11-10", tracks=(9,)),
               g("rg-hh", "Hitchhiker", "2017-09-08", tracks=(10,)),
               g("rg-live", "Live at Massey Hall 1971", "2007-03-13", secondary=["Live"], tracks=(17,)),
               g("rg-talk", "Neil Talks", "1990", kind="Other", secondary=["Interview"])],
          OTHER: [g("rg-jazz", "Blue Notes", "1961")]}
ALBUMS = [{"browseId": "MPREb_harvest", "title": "Harvest (2009 Remaster)", "year": "1972", "type": "Album"},
          {"browseId": "MPREb_hh", "title": "Hitchhiker", "year": "2017", "type": "Album"},
          {"browseId": "MPREb_home", "title": "Homegrown", "year": "2020", "type": "Album"}]


@pytest.fixture
def conn():
    c = ledger()
    yield c
    c.close()


def seed(conn):
    aid = add_artist(conn, "Neil Young", tidal_id=7)
    h = add_release(conn, aid, "Harvest", 101, date="1972-02-01")
    z = add_release(conn, aid, "Zuma", 102, date="1975-11-10")
    conn.commit()
    return aid, h, z


def test_plan_and_apply_write_sources_new_releases_and_the_artist_lanes(conn):
    aid, h, z = seed(conn)
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    plan = d.plan_artist(conn, row, FakeMB(GROUPS), FakeYtm(ALBUMS))
    assert plan.pins["mb"].id == NY and plan.pins["mb"].how == "overlap"   # the jazz namesake shares no album
    assert plan.pins["ytm"].id == CH and plan.skipped == [("Neil Talks", "Interview")]
    assert conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 2          # planning writes nothing
    stats = d.apply(conn, plan)
    assert stats == {"attached": 3, "created": 3, "sources": 7}
    src = {(r["provider"], r["provider_ref"]): r["release_id"] for r in conn.execute("SELECT * FROM release_source")}
    assert src[("mb", "rg-harvest")] == src[("ytm", "MPREb_harvest")] == h and src[("mb", "rg-zuma")] == z
    new = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM release WHERE id NOT IN (?, ?)", (h, z))}
    assert set(new) == {"Hitchhiker", "Live at Massey Hall 1971", "Homegrown"}
    assert src[("mb", "rg-hh")] == src[("ytm", "MPREb_hh")] == new["Hitchhiker"]["id"]
    hh = new["Hitchhiker"]
    assert (hh["available"], hh["role"], hh["release_date"], hh["num_tracks"]) == (0, "own", "2017-09-08", 10)
    assert json.loads(new["Live at Massey Hall 1971"]["secondary_types"]) == ["Live"]
    assert new["Homegrown"]["release_date"] == "2020" and new["Homegrown"]["group_key"]
    art = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    assert (art["mbid"], art["ytm_channel_id"]) == (NY, CH)
    lanes = {r["provider"]: dict(r) for r in conn.execute("SELECT * FROM artist_source")}
    assert lanes["mb"]["state"] == "ok" and lanes["mb"]["release_count"] == 5 and lanes["ytm"]["release_count"] == 3
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'catalog.discography'").fetchone()[0] == 1

    # a second run finds everything linked: nothing new, nothing attached twice, and it uses the stored ids
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    mb2 = FakeMB(GROUPS)
    again = d.plan_artist(conn, row, mb2, FakeYtm(ALBUMS))
    assert again.merge.attach == [] and again.merge.new == [] and len(again.merge.known) == 7
    assert ("search", "Neil Young") not in mb2.calls and again.pins["mb"].how == "ledger"
    assert d.apply(conn, again) == {"attached": 0, "created": 0, "sources": 0}
    assert conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 5


def test_an_ambiguous_provider_is_recorded_and_adds_nothing(conn):
    aid, *_ = seed(conn)
    groups = {NY: [g("rg-x", "Polka", "1990")], OTHER: [g("rg-y", "Waltz", "1991")]}
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    plan = d.plan_artist(conn, row, FakeMB(groups), None)
    assert plan.pins["mb"].state == "ambiguous" and plan.merge.new == []
    d.apply(conn, plan)
    lane = conn.execute("SELECT * FROM artist_source WHERE provider = 'mb'").fetchone()
    assert lane["state"] == "ambiguous" and len(json.loads(lane["candidates"])) == 2
    assert conn.execute("SELECT mbid FROM artist").fetchone()[0] is None
    text = "\n".join(d.report_lines(plan))
    assert "ambiguous, choose one" in text and "UK jazz" in text


def test_an_off_provider_is_skipped_until_given(conn):
    aid, *_ = seed(conn)
    conn.execute("INSERT INTO artist_source(artist_id, provider, state) VALUES (?, 'mb', 'off')", (aid,))
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    fake = FakeMB(GROUPS)
    assert d.plan_artist(conn, row, fake, None).pins["mb"].state == "off" and fake.calls == []
    assert d.plan_artist(conn, row, fake, None, given={"mb": NY}).pins["mb"].how == "given"


# ---- joint albums (the collaboration rule) ----------------------------------------------------------------------

NYA, CH_A = ArtistRef(7, "Neil Young"), ArtistRef(8, "Crazy Horse")


def _catalog():
    cat = FakeCatalog(make_gate())
    cat._releases[7] = [rel(101, "Harvest", [NYA], "album", "1972-02-01"),
                        rel(103, "Ragged Glory", [CH_A, NYA], "album", "1990-09-09")]
    cat._tracks[101] = [trk(1001, "Out on the Weekend", 274)]
    cat._tracks[103] = [trk(1003, "Country Home", 425)]
    return cat


def test_sync_counts_joint_albums_as_own_only_with_collabs(conn):
    aid = add_artist(conn, "Neil Young", tidal_id=7)
    conn.commit()
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    assert sync_artist(conn, _catalog(), row)["appears_on"] == 1
    st = sync_artist(conn, _catalog(), row, collabs=True)
    assert (st["own"], st["appears_on"]) == (2, 0)
    assert conn.execute("SELECT role FROM release WHERE title = 'Ragged Glory'").fetchone()[0] == "own"


def test_dry_run_previews_joint_albums_from_the_cached_tidal_listing(conn):
    aid = add_artist(conn, "Neil Young", tidal_id=7)
    add_release(conn, aid, "Harvest", 101, date="1972-02-01")
    add_release(conn, aid, "Ragged Glory", 103, date="1990-09-09", role="appears_on")
    listing = [rel(101, "Harvest", [NYA], "album", "1972-02-01"), rel(103, "Ragged Glory", [CH_A, NYA], "album", "1990"),
               rel(104, "Americana", [NYA, CH_A], "album", "2012-06-05")]
    conn.execute("INSERT INTO catalog_cache(key, fetched_at, body) VALUES ('tidal:releases:7', '2020-01-01', ?)",
                 (dto.to_json(listing),))
    conn.commit()
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    groups = {NY: [g("rg-rg", "Ragged Glory", "1990-09-09"), g("rg-am", "Americana", "2012-06-05", tracks=())]}
    plan = d.plan_artist(conn, row, FakeMB(groups), None)
    assert [r.title for r in plan.tidal["collabs"]] == ["Ragged Glory"] and plan.tidal["own"] == 3
    assert [r.title for r in plan.tidal["unsynced"]] == ["Americana"]
    assert plan.pins["mb"].how == "overlap"
    assert {li.title: h.title for li, h, _ in plan.merge.attach} == {"Ragged Glory": "Ragged Glory",
                                                                      "Americana": "Americana"}
    assert plan.merge.new == []
    with pytest.raises(ValueError):          # a preview of Tidal releases that are not in the ledger can't be written
        d.apply(conn, plan)


# ---- the CLI ----------------------------------------------------------------------------------------------------

def _args(**kw):
    import argparse
    base = dict(artist=[], all=False, sample=0, providers=["tidal", "mb", "ytm"], execute=False, mbid=None,
                ytm_channel=None, report=None, brief=False, max_calls=400, interval=2.0, burst=3, force=False)
    return argparse.Namespace(**{**base, **kw})


def _snapshot(conn):
    return [list(map(tuple, conn.execute(f"SELECT * FROM {t} ORDER BY 1")))
            for t in ("release", "release_source", "artist", "catalog_cache", "event_log")]


def test_cli_dry_run_writes_nothing_and_reports(conn, tmp_path, monkeypatch, capsys):
    seed(conn)
    made = {}

    def fake_mb(cache):
        made["mb"] = cache
        return FakeMB(GROUPS)

    def fake_ytm(conn=None):
        made["ytm"] = conn
        return FakeYtm(ALBUMS)
    monkeypatch.setattr(cli, "MusicBrainz", fake_mb)
    monkeypatch.setattr("cadence.sources.ytm.YtmClient", fake_ytm)
    before = _snapshot(conn)
    report = tmp_path / "r.md"
    assert cli.cmd_sync_catalog(_args(artist=["Neil Young", "Nobody"], report=str(report)), conn) == 1  # Nobody: unknown
    assert _snapshot(conn) == before and made == {"mb": None, "ytm": None}
    out = capsys.readouterr().out
    assert "Nobody: not in the ledger" in out and "dry run, nothing written" in out
    text = report.read_text()
    assert "## Neil Young" in text and "+ Hitchhiker (2017, album) from MusicBrainz, YouTube Music" in text
    assert "= Harvest (1972, album) <- YouTube Music \"Harvest (2009 Remaster)\"" in text
    assert "left out: Neil Talks (Interview)" in text
    assert cli.cmd_sync_catalog(_args(artist=["Neil Young"], report=str(report)), conn) == 2   # never overwrites


def test_cli_sample_spreads_over_trusted_artists(conn):
    for i in range(10):
        aid = add_artist(conn, f"Band {i}", tidal_id=100 + i)
        for j in range(i):
            add_release(conn, aid, f"R{j}", f"{i}-{j}")
    add_artist(conn, "Unsure", tidal_id=None, match="ambiguous")
    conn.commit()
    picked = cli._sample(conn, 3)
    assert picked == ["Band 9", "Band 6", "Band 3"]


def test_cli_parses_providers_and_keeps_the_tidal_only_default():
    p = cli.build_parser()
    assert p.parse_args(["sync-catalog", "--all"]).providers == ["tidal"]
    assert p.parse_args(["sync-catalog", "--providers", "mb,ytm,mb"]).providers == ["mb", "ytm"]
    with pytest.raises(SystemExit):
        p.parse_args(["sync-catalog", "--providers", "spotify"])


def test_cli_execute_syncs_tidal_with_joint_albums_then_writes_the_merge(conn, monkeypatch, capsys):
    aid = add_artist(conn, "Neil Young", tidal_id=7)
    conn.commit()
    cat = _catalog()
    monkeypatch.setattr(cli, "_tidal_catalog", lambda c, a, cmd: (cat, None))
    made = {}

    def fake_mb(cache):
        made["mb"] = cache
        return FakeMB({NY: [g("rg-h", "Harvest", "1972-02-01", tracks=()), g("rg-rg", "Ragged Glory", "1990", tracks=()),
                            g("rg-hh", "Hitchhiker", "2017-09-08")]})
    monkeypatch.setattr(cli, "MusicBrainz", fake_mb)
    assert cli.cmd_sync_catalog(_args(artist=["Neil Young"], providers=["tidal", "mb"], execute=True), conn) == 0
    assert made["mb"] is conn                                   # a real run keeps MusicBrainz's response cache
    rows = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM release")}
    assert rows["Ragged Glory"]["role"] == "own" and rows["Hitchhiker"]["available"] == 0
    lanes = {r["provider"]: r["state"] for r in conn.execute("SELECT * FROM artist_source WHERE artist_id = ?", (aid,))}
    assert lanes == {"tidal": "ok", "mb": "ok"}
    assert "dry run" not in capsys.readouterr().out


def test_pages_render_with_releases_only_musicbrainz_or_youtube_music_know(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from cadence.web import create_app
    from tests import ledger_gen
    path = tmp_path / "cadence.db"
    led = ledger_gen.build(7, str(path))
    conn = led.conn
    row = conn.execute("SELECT * FROM artist ORDER BY id LIMIT 1").fetchone()
    plan = d.plan_artist(conn, row, FakeMB({NY: [g("rg-new", "Only On MusicBrainz", "1999", tracks=())]}),
                         FakeYtm([{"browseId": "MPREb_only", "title": "Only On YouTube", "year": "2021", "type": "Single"}]),
                         given={"mb": NY, "ytm": CH})
    assert len(plan.merge.new) == 2
    d.apply(conn, plan)
    ids = [r[0] for r in conn.execute("SELECT id FROM release WHERE available = 0 AND title LIKE 'Only On%'")]
    conn.close()
    c = TestClient(create_app(str(path)))
    for url in ["/", "/library", "/add", f"/artist/{row['id']}", *(f"/album/{i}" for i in ids),
                f"/add/album?view=list&artist={row['name']}&album=Only%20On%20MusicBrainz"]:
        assert c.get(url).status_code == 200, url


def test_a_musicbrainz_only_release_is_folded_into_tidal_once_tidal_lists_it(conn):
    aid, h, _ = seed(conn)
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (aid,)).fetchone()
    d.apply(conn, d.plan_artist(conn, row, FakeMB(GROUPS), FakeYtm(ALBUMS)))
    hh = conn.execute("SELECT id FROM release WHERE title = 'Hitchhiker'").fetchone()[0]
    tidal_hh = add_release(conn, aid, "Hitchhiker", 105, date="2017-09-08")   # what a later Tidal sync adds
    assert d.fold_into_tidal(conn, aid) == 1
    src = {(r["provider"], r["provider_ref"]): r["release_id"] for r in conn.execute("SELECT * FROM release_source")}
    assert src[("mb", "rg-hh")] == src[("ytm", "MPREb_hh")] == tidal_hh
    assert conn.execute("SELECT hidden_reason FROM release WHERE id = ?", (hh,)).fetchone()[0] == d.FOLDED
    assert d.fold_into_tidal(conn, aid) == 0                                   # nothing left to fold, nothing deleted
    assert conn.execute("SELECT COUNT(*) FROM release").fetchone()[0] == 6


def test_a_new_release_that_is_not_an_album_ep_or_single_is_left_out_but_still_joins():
    haves = [have(1, "Compilation Hits", kind="compilation", date="1990", tracks=20)]
    m = merge(haves, [mb("Compilation Hits", kind="compilation", date="1990", tracks=20),   # joins a release we have
                      mb("Greatest Mistakes", kind="compilation", date="2005"),            # new, but a compilation
                      mb("Odd Thing", kind="other", date="2006"),
                      mb("A Single", kind="single", date="2007"), mb("An EP", kind="ep", date="2008"),
                      mb("An Album", date="2009")])
    assert [h.id for _, h, _ in m.attach] == [1]
    assert sorted(g[0].title for g in m.new) == ["A Single", "An Album", "An EP"]
    assert sorted(li.title for li in m.left_out) == ["Greatest Mistakes", "Odd Thing"]


def _cleanup_args(**kw):
    import argparse
    return argparse.Namespace(**{**dict(artist=[], execute=False, undo=False, brief=False), **kw})


def _cleanup_seed(conn):
    aid = add_artist(conn, "Rolling Stones", tidal_id=7)
    keep = add_release(conn, aid, "Aftermath", "t-1")                                    # a Tidal album: never touched

    def only(title, kind, provider, ref, available=0):
        rid = conn.execute("INSERT INTO release(artist_id, title, norm_title, type, role, release_date, available) "
                           "VALUES (?, ?, ?, ?, 'own', '1990', ?)", (aid, title, title.lower(), kind, available)).lastrowid
        conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, ?, ?)",
                     (rid, provider, ref))
        return rid
    comp = only("Hot Rocks", "compilation", "mb", "m1")
    other = only("Odd Thing", "other", "ytm", "y1")
    single = only("A Single", "single", "mb", "m2")                                       # a wanted type: kept
    owned = only("Owned Comp", "compilation", "mb", "m3", available=1)                    # available: kept
    tidal_comp = only("Tidal Comp", "compilation", "tidal", "t-2")                        # Tidal knows it: kept
    with_tracks = only("Comp With Tracks", "compilation", "mb", "m4")
    rec = conn.execute("INSERT INTO recording(artist_id, title, norm_title) VALUES (?, 'x', 'x')", (aid,)).lastrowid
    conn.execute("INSERT INTO track(release_id, recording_id, number, title) VALUES (?, ?, 1, 'x')", (with_tracks, rec))
    return aid, {"comp": comp, "other": other}, [keep, single, owned, tidal_comp, with_tracks]


def test_cleanup_hides_only_what_the_filter_would_not_have_added_and_can_be_undone(conn, capsys):
    aid, gone, kept = _cleanup_seed(conn)
    assert cli.cmd_discography_cleanup(_cleanup_args(artist=["Rolling Stones"]), conn) == 0           # dry run
    out = capsys.readouterr().out
    assert "2 release(s) to hide (1 compilation, 1 other)" in out and "dry run, nothing written" in out
    assert conn.execute("SELECT COUNT(*) FROM release WHERE hidden_reason IS NOT NULL").fetchone()[0] == 0

    assert cli.cmd_discography_cleanup(_cleanup_args(artist=["Rolling Stones"], execute=True), conn) == 0
    hidden = {r["id"] for r in conn.execute("SELECT id FROM release WHERE hidden_reason = 'type_filtered'")}
    assert hidden == set(gone.values())                       # hidden, not deleted, and nothing else
    assert all(conn.execute("SELECT hidden_reason FROM release WHERE id = ?", (k,)).fetchone()[0] is None for k in kept)
    assert conn.execute("SELECT COUNT(*) FROM release_source WHERE provider IN ('mb', 'ytm')").fetchone()[0] == 5
    assert cli.cmd_discography_cleanup(_cleanup_args(artist=["Rolling Stones"], execute=True), conn) == 0   # again: no-op
    assert "0 release(s) to hide" in capsys.readouterr().out

    assert cli.cmd_discography_cleanup(_cleanup_args(artist=["Rolling Stones"], undo=True, execute=True), conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM release WHERE hidden_reason IS NOT NULL").fetchone()[0] == 0
    assert cli.cmd_discography_cleanup(_cleanup_args(artist=["Nobody"]), conn) == 1
