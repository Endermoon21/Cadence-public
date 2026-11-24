"""Fixes to the known issues in docs/PROJECT.md section 15: placed-but-unrecorded, blocked exit code, the item a stop
happened on, held copies under the older plain name."""
import sqlite3

from cadence import cli
from cadence.fetch import run as fetch_run
from tests.fakes import TooManyRequests
from tests.fetch_fakes import FakeFallback, FakeHttp, FakeTidal, http_error
from tests.test_fetch_fallback import REL, gives
from tests.test_fetch_run import (URL, cli_env, dirs, flac, kinds, lossy_body,  # noqa: F401
                                  needs_ffmpeg, rows, run, seed, seed_editions, tidal)

LEGACY = "Neil Young/Harvest/01 - Song 1.m4a"  # a held copy's name before the [tidal <id>] suffix


@needs_ffmpeg
def test_a_failed_ledger_insert_after_placing_is_reported_as_unrecorded_not_failed(flac, dirs, monkeypatch):
    conn, a = seed(1)
    stg, lib = dirs

    def broken(*a, **kw):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(fetch_run, "_insert_file", broken)
    res, out = run(conn, tidal(1), FakeHttp({URL.format(1): flac}), dirs)
    assert (res["unrecorded"], res["placed"], res["failed"]) == (1, 0, 0)
    assert (lib / REL).is_file() and rows(conn) == []  # the file is there; the ledger does not have it
    assert kinds(conn) == ["fetch.unrecorded"]
    text = "\n".join(out)
    assert "import-legacy" in text and "1 placed but not recorded" in text


def test_cli_exits_1_when_a_track_is_blocked(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_login", lambda gate, token: FakeTidal(
        {1: http_error(401, {"userMessage": "Asset is not ready for playback"}),
         2: http_error(401, {"userMessage": "Asset is not ready for playback"})}))
    assert cli.main(["fetch", "--execute", "--artist", "neil young", "--scope", "all"]) == 1
    assert "2 track(s) refused by Tidal (401)" in capsys.readouterr().err


@needs_ffmpeg
def test_the_item_a_pause_happened_on_is_named_and_not_counted_as_not_attempted(flac, dirs):
    conn, a = seed(3)
    res, out = run(conn, tidal(3, t2=TooManyRequests(120)), FakeHttp({URL.format(1): flac}), dirs)
    assert res["stopped"] == "paused" and res["stopped_on"].tidal_track_id == 2 and len(res["remaining"]) == 2
    text = "\n".join(out)
    assert "1 not attempted" in text
    assert "  stopped on Neil Young/Harvest/02 - Song 2.flac" in out and "  remaining Neil Young/Harvest/03 - Song 3.flac" in out


def test_a_held_copy_under_the_older_plain_name_counts_as_held(dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    legacy = stg / LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"held")
    session, http = FakeTidal({1: lossy_body(1)}), FakeHttp()
    res, out = run(conn, session, http, dirs)
    assert res["held_lossy"] == 1 and session.calls == [] and http.urls == [] and legacy.read_bytes() == b"held"
    assert str(legacy) in "\n".join(out)


@needs_ffmpeg
def test_a_flac_placed_over_an_old_name_hold_leaves_that_file_and_says_so(flac, dirs):
    conn, a = seed_editions([])
    stg, lib = dirs
    legacy = stg / LEGACY
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"held")
    res, _ = run(conn, FakeTidal({1: lossy_body(1)}), FakeHttp(), dirs, fallbacks=[FakeFallback("orpheus", gives(flac))])
    assert res["placed"] == 1 and (lib / REL).is_file() and legacy.read_bytes() == b"held"
    assert kinds(conn) == ["fetch.placed", "fetch.legacy_held_left"]
