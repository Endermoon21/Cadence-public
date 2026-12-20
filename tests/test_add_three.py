"""Add an artist with the three providers: serve's add job grows lanes (Tidal, MusicBrainz, YouTube Music), a merge line
and, when the box is ticked, the artist's discography is queued. Fakes only."""
from __future__ import annotations

import pytest

from cadence.catalog import discography as disco
from tests.test_add import conn, site, wait_job  # noqa: F401  (fixtures)


def _search(site, q="will"):
    assert site.s.post(f"{site.base}/add/search", json={"q": q}).status_code == 200


def _three(site, out=None, boom=None):
    seen = []

    def hook(conn, artist_id, on_lane=None):
        seen.append(artist_id)
        for p in ("mb", "ytm"):
            on_lane and on_lane(p, "running")
        if boom:
            raise boom
        return out
    site.inbox.add_discography = hook
    return seen


GOT = {"lanes": {"tidal": {"state": "ok", "count": 5}, "mb": {"state": "ok", "count": 30, "error": None},
                 "ytm": {"state": "error", "count": None, "error": "HTTP 503"}},
       "merge": {"joined": 12, "new": 9, "left_out": 4}}


def test_add_without_the_hook_is_tidal_only_as_before(site):
    _search(site)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1})
    assert r.status_code == 202
    j = wait_job(site, r.json()["job"])
    assert j["state"] == "done" and list(j["lanes"]) == ["tidal"] and j["lanes"]["tidal"]["state"] == "ok"
    assert j["merge"] is None and j["discography"] is None


def test_the_three_providers_show_as_lanes_and_a_merge_line(site):
    _search(site)
    seen = _three(site, GOT)
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()["job"])
    assert j["state"] == "done" and seen == [j["artist_id"]]
    assert j["lanes"]["mb"] == {"state": "ok", "count": 30, "error": None}
    assert j["lanes"]["ytm"]["state"] == "error" and j["lanes"]["ytm"]["error"] == "HTTP 503"
    assert j["merge"] == {"joined": 12, "new": 9, "left_out": 4} and j["discography"] is None
    assert j["lanes"]["tidal"]["state"] == "ok"


def test_a_lane_that_blows_up_never_fails_the_add(site):
    _search(site)
    _three(site, boom=RuntimeError("sk-secret-token leaked in a message"))
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1}).json()["job"])
    assert j["state"] == "done" and j["error"] is None
    assert j["lanes"]["mb"]["state"] == "error" and j["lanes"]["mb"]["error"] == "RuntimeError"   # the class, never the message
    assert "secret" not in str(j)


def test_provider_lanes_can_be_turned_off(site):
    _search(site)
    seen = _three(site, GOT)
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1, "providers": False}).json()["job"])
    assert j["state"] == "done" and seen == [] and list(j["lanes"]) == ["tidal"]


def test_the_box_queues_the_discography_with_the_chosen_types(site, monkeypatch):
    _search(site)
    _three(site, GOT)
    asked = []

    def fake_queue(body):
        asked.append(body)
        return 202, {"job_row": 7, "position": 2, "releases": 14, "tracks": 160}
    monkeypatch.setattr(site.inbox, "artist_queue", fake_queue)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1, "discography": True, "types": ["album", "ep", "single"]})
    j = wait_job(site, r.json()["job"])
    assert asked == [{"artist_id": j["artist_id"], "types": ["album", "ep", "single"], "confirm": True}]
    assert j["discography"] == {"state": "queued", "types": ["album", "ep", "single"], "releases": 14, "tracks": 160,
                                "position": 2}


def test_a_refused_queue_leaves_the_artist_added_and_says_why(site, monkeypatch):
    _search(site)
    monkeypatch.setattr(site.inbox, "artist_queue", lambda body: (503, {"error": "downloading needs CADENCE_LIBRARY"}))
    j = wait_job(site, site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1, "discography": True}).json()["job"])
    assert j["state"] == "done"
    assert j["discography"]["state"] == "not_queued" and "CADENCE_LIBRARY" in j["discography"]["reason"]
    assert j["discography"]["types"] == ["album", "ep"]      # the default: albums and EPs


@pytest.mark.parametrize("body", [{"discography": "yes"}, {"discography": True, "types": ["live"]},
                                  {"discography": True, "types": "album"}, {"providers": 1}])
def test_bad_options_are_refused_before_anything_is_written(site, body):
    _search(site)
    r = site.s.post(f"{site.base}/add/artist", json={"tidal_id": 1, **body})
    assert r.status_code == 400
    assert site.inbox.running_add() is None


def test_sync_three_retries_a_lane_that_errors_then_writes(conn):
    from tests.fetch_fakes import add_artist as ledger_artist
    aid = ledger_artist(conn, "Neil Young", tidal_id=9)
    calls = []

    class Pin:
        def __init__(self, state): self.state, self.error, self.id, self.how = state, None, None, None
        candidates, listing, overlap, name = [], [], None, None

    from cadence.catalog.discography import ArtistPlan, Merge

    def fake_plan(c, row, mb, ytm, **kw):
        calls.append(1)
        state = "error" if len(calls) < 3 else "ok"
        return ArtistPlan(row["id"], row["name"], {"state": "ok", "own": 1, "collabs": []},
                          {"mb": Pin(state), "ytm": Pin("ok")}, [], Merge(), {"mb": 3, "ytm": 2})
    wrote = []
    import cadence.catalog.discography as d
    orig_plan, orig_apply = d.plan_artist, d.apply
    d.plan_artist, d.apply = fake_plan, lambda c, plan: wrote.append(plan) or {"attached": 0, "created": 0, "sources": 0}
    try:
        waits = []
        out = disco.sync_three(conn, aid, object(), object(), attempts=3, wait=5, sleep=waits.append)
    finally:
        d.plan_artist, d.apply = orig_plan, orig_apply
    assert len(calls) == 3 and waits == [5, 5] and len(wrote) == 1
    assert out["lanes"]["mb"]["state"] == "ok" and out["lanes"]["mb"]["count"] == 3
    assert out["merge"] == {"joined": 0, "new": 0, "left_out": 0}
