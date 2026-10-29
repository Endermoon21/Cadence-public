"""`fetch --retry-held`: only tracks with a held lossy copy, Tidal asked again, the held copy kept unless a FLAC lands."""
import json

import pytest

from cadence import cli
from cadence.fetch.fallback import FallbackMiss
from cadence.fetch.plan import plan_missing
from cadence.fetch.run import held_items
from tests.fetch_fakes import FakeFallback, FakeHttp, FakeTidal, bts_body
from tests.test_fetch_fallback import REL, gives
from tests.test_fetch_run import (STAGED1, URL, asked, cli_env, dirs, flac, held_copy, kinds, lossy_body,  # noqa: F401
                                  needs_ffmpeg, rows, run, seed, seed_editions)


def retry_events(conn):
    return [json.loads(e["data_json"]) for e in rows(conn, "event_log") if e["kind"] == "fetch.retry_held"]


def test_held_items_keeps_only_tracks_with_a_held_copy_and_writes_nothing(dirs):
    conn, a = seed(2)
    stg, lib = dirs
    items = plan_missing(conn, scope="all").items
    assert held_items(items, stg) == [] and not stg.exists()  # a missing staging dir is not created
    held_copy(stg)
    (stg / "Neil Young/Harvest/02 - Song 2.m4a").write_bytes(b"old name")  # the pre-[tidal id] name counts too
    assert [i.tidal_track_id for i in held_items(items, stg)] == [1, 2]
    assert sorted(p.name for p in stg.rglob("*") if p.is_file()) == ["01 - Song 1 [tidal 1].m4a", "02 - Song 2.m4a"]


@needs_ffmpeg
def test_a_held_track_now_lossless_on_tidal_is_placed_and_the_held_copy_removed(flac, dirs):
    conn, a = seed(1)
    stg, lib = dirs
    held = held_copy(stg)
    session = FakeTidal({1: bts_body(url=URL.format(1))})
    res, out = run(conn, session, FakeHttp({URL.format(1): flac}), dirs, retry_held=True)
    assert (res["placed"], res["held_lossy"], res["failed"], res["stopped"]) == (1, 0, 0, None)
    assert asked(session) == [1] and (lib / REL).is_file() and not held.exists()
    assert kinds(conn) == ["fetch.retry_held", "fetch.placed", "fetch.stale_held_removed"]
    [ev] = retry_events(conn)
    assert (ev["tidal_track_id"], ev["lossless"], ev["staged"]) == (1, True, str(held))
    assert [f["path"] for f in rows(conn)] == [REL]


def test_a_held_track_still_lossy_keeps_its_held_copy_and_is_not_downloaded_again(dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    held = held_copy(stg)
    session, http = FakeTidal({1: lossy_body(1)}), FakeHttp()
    res, out = run(conn, session, http, dirs, retry_held=True)
    assert (res["held_lossy"], res["placed"], res["failed"], res["stopped"]) == (1, 0, 0, None)
    assert asked(session) == [1] and http.urls == [] and held.read_bytes() == b"held"
    assert [p for p in stg.rglob("*") if p.is_file()] == [held] and list(lib.iterdir()) == [] and rows(conn) == []
    assert kinds(conn) == ["fetch.retry_held"] and retry_events(conn)[0]["lossless"] is False
    assert "still HIGH on Tidal; held copy kept" in "\n".join(out)


@needs_ffmpeg
def test_a_held_track_still_lossy_goes_on_to_other_editions(flac, dirs):
    conn, a = seed_editions([(2, "album")])
    stg, lib = dirs
    held = held_copy(stg)
    session = FakeTidal({1: lossy_body(1), 2: bts_body(url=URL.format(2))})
    res, _ = run(conn, session, FakeHttp({URL.format(2): flac}), dirs, retry_held=True)
    assert (res["placed"], res["held_lossy"], res["failed"]) == (1, 0, 0)
    assert asked(session) == [1, 2] and not held.exists() and (lib / REL).is_file()
    assert kinds(conn) == ["fetch.retry_held", "fetch.edition_probe", "fetch.placed", "fetch.stale_held_removed"]


@needs_ffmpeg
def test_a_held_track_still_lossy_goes_on_to_the_fallbacks(flac, dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    held = held_copy(stg)
    session, http = FakeTidal({1: lossy_body(1)}), FakeHttp()
    res, _ = run(conn, session, http, dirs, retry_held=True, fallbacks=[FakeFallback("orpheus", gives(flac))])
    assert (res["placed"], res["via_fallback"], res["held_lossy"]) == (1, 1, 0) and http.urls == []
    assert asked(session) == [1] and not held.exists() and (lib / REL).is_file()
    assert rows(conn)[0]["source"] == "orpheus"


def test_when_every_fallback_misses_the_held_copy_stays(dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    held = held_copy(stg)
    res, _ = run(conn, FakeTidal({1: lossy_body(1)}), FakeHttp(), dirs, retry_held=True,
                 fallbacks=[FakeFallback("orpheus", FallbackMiss("no"))])
    assert (res["held_lossy"], res["placed"]) == (1, 0) and held.read_bytes() == b"held"
    assert kinds(conn) == ["fetch.retry_held", "fetch.fallback_miss"]


def test_without_retry_held_a_held_track_is_still_not_asked_again(dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    held_copy(stg)
    session = FakeTidal({1: lossy_body(1)})
    res, _ = run(conn, session, FakeHttp(), dirs)
    assert res["held_lossy"] == 1 and session.calls == [] and retry_events(conn) == []


def test_a_track_with_no_held_copy_is_fetched_as_usual_under_retry_held(dirs):
    conn, a = seed_editions([])
    session = FakeTidal({1: lossy_body(1)})
    res, _ = run(conn, session, FakeHttp(), dirs, retry_held=True)  # nothing held: no retry event, normal path
    assert retry_events(conn) == [] and asked(session) == [1]


# ---- the CLI ----

def test_cli_retry_held_dry_run_lists_only_held_tracks_and_never_logs_in(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_login", lambda *a: pytest.fail("dry run must not touch Tidal"))
    held_copy(cli_env / "staging")
    before = sorted(p for p in (cli_env / "staging").rglob("*"))
    assert cli.main(["fetch", "--artist", "neil young", "--scope", "all", "--retry-held"]) == 0
    out = capsys.readouterr().out
    assert "--retry-held: 1 of 2 planned item(s)" in out
    assert [x for x in out.splitlines() if "would fetch" in x and "[tidal" in x] == \
        [x for x in out.splitlines() if "01 - Song 1" in x and "would fetch" in x]
    assert sorted(p for p in (cli_env / "staging").rglob("*")) == before and not list((cli_env / "lib").iterdir())


def test_cli_retry_held_needs_staging_even_in_a_dry_run(cli_env, monkeypatch, capsys):
    monkeypatch.delenv("CADENCE_STAGING")
    assert cli.main(["fetch", "--retry-held"]) == 2
    assert "CADENCE_STAGING" in capsys.readouterr().err


def test_cli_retry_held_refuses_a_lossy_quality(cli_env, capsys):
    assert cli.main(["fetch", "--retry-held", "--quality", "HIGH"]) == 2
    assert "needs a lossless --quality" in capsys.readouterr().err


def test_cli_retry_held_execute_passes_the_flag_through(cli_env, monkeypatch, capsys):
    held_copy(cli_env / "staging")
    seen = {}

    def fake_fetch(conn, session, gate, items, *a, **kw):
        seen.update(ids=[i.tidal_track_id for i in items], retry=kw.get("retry_held"), dry=kw.get("dry_run"))
        return {"stopped": None, "failed": 0, "conflict": 0, "blocked": 0, "unrecorded": 0}
    monkeypatch.setattr(cli, "fetch_items", fake_fetch)
    monkeypatch.setattr(cli, "_login", lambda gate, token: FakeTidal())
    assert cli.main(["fetch", "--execute", "--scope", "all", "--retry-held"]) == 0
    assert seen == {"ids": [1], "retry": True, "dry": False}
