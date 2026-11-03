"""Lossless waits and upgrades, the duplicate finder, and the new-release watcher."""
from datetime import datetime, timedelta, timezone

import pytest

from cadence import cli
from cadence.fetch import wait
from cadence.fetch.fallback import FallbackMiss
from cadence.fetch.plan import plan_missing
from cadence.inbox import store, watch
from cadence.ledger import db, dupes
from tests.fetch_fakes import FakeFallback, FakeHttp, add_artist, add_recording, add_release, add_track, ledger
from tests.test_fetch_fallback import gives, lossy_run
from tests.test_fetch_run import aac, cli_env, dirs, flac, needs_ffmpeg, run, seed  # noqa: F401

NOW = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)


def add_file(conn, path, rec, lossy, codec, size=100, **kw):
    conn.execute("INSERT INTO file(path, recording_id, artist_id, lossy, codec, size, match, bit_depth, sample_rate, "
                 "source) VALUES (?, ?, 1, ?, ?, ?, 'isrc', ?, ?, ?)",
                 (path, rec, lossy, codec, size, kw.get("bits"), kw.get("rate"), kw.get("source", "legacy")))


# ---- waiting for a lossless copy ----

@needs_ffmpeg
def test_a_miss_waits_and_a_lossless_placement_ends_the_wait(flac, aac, dirs):
    conn, _ = seed(1)
    res, _ = lossy_run(conn, aac, dirs, [FakeFallback("orpheus", FallbackMiss("nothing"))])
    assert res["no_lossless"] == 1
    [w] = conn.execute("SELECT * FROM lossless_wait").fetchall()
    assert (w["tidal_track_id"], w["kind"], w["tries"]) == (1, "missing", 1)
    items = plan_missing(conn, scope="all").items
    assert wait.split_due(conn, items)[0] == []  # inside the 14 days
    assert wait.split_due(conn, items, datetime.now(timezone.utc) + timedelta(days=15))[0] == items
    res, _ = lossy_run(conn, aac, dirs, [FakeFallback("orpheus", gives(flac), owns_workdir=True)])
    assert res["placed"] == 1 and conn.execute("SELECT COUNT(*) FROM lossless_wait").fetchone()[0] == 0


def test_fetch_leaves_waiting_tracks_out_unless_told(cli_env, tmp_path, capsys):
    c = db.connect(tmp_path / "c.db")
    c.execute("INSERT INTO lossless_wait(tidal_track_id, recording_id, path) VALUES (1, 1, 'x')")
    c.commit()
    c.close()
    assert cli.main(["fetch", "--scope", "all"]) == 0
    out = capsys.readouterr().out
    assert "1 track(s) had no lossless copy" in out and "Song 1" not in out and "Song 2" in out
    assert cli.main(["fetch", "--scope", "all", "--ignore-wait"]) == 0
    out = capsys.readouterr().out
    assert "had no lossless" not in out and "Song 1" in out
    assert cli.main(["waiting", "--days", "30"]) == 0 and "inside the 30-day wait" in capsys.readouterr().out


# ---- upgrades ----

def upgrade_ledger():
    conn = ledger()
    a = add_artist(conn)
    rel = add_release(conn, a, "Harvest", 100)
    recs = [add_recording(conn, a, f"Song {i}") for i in (1, 2, 3)]
    for i, r in enumerate(recs, 1):
        add_track(conn, rel, r, i, f"Song {i}", i)
    add_file(conn, "Neil Young/Harvest/01 - Song 1.m4a", recs[0], 1, "aac")   # lossy only: upgrade
    add_file(conn, "Neil Young/Harvest/02 - Song 2.flac", recs[1], 0, "flac")  # lossless: owned
    conn.commit()  # Song 3: not owned at all, which is fetch's business, not upgrade's
    return conn, recs


def test_upgrade_plans_only_tracks_owned_as_lossy_files():
    conn, _ = upgrade_ledger()
    p = plan_missing(conn, upgrade_lossy=True)
    assert [i.target_rel for i in p.items] == ["Neil Young/Harvest/01 - Song 1.flac"]  # beside the .m4a, not over it
    assert p.owned == 1 and p.skipped == []
    assert [i.title for i in plan_missing(conn, scope="all").items] == ["Song 3"]  # a plain fetch is unchanged


@needs_ffmpeg
def test_an_upgrade_places_the_flac_beside_the_lossy_file(flac, dirs):
    from tests.test_fetch_run import tidal
    conn, recs = upgrade_ledger()
    stg, lib = dirs
    (lib / "Neil Young/Harvest").mkdir(parents=True)
    (lib / "Neil Young/Harvest/01 - Song 1.m4a").write_bytes(b"old aac")
    items = plan_missing(conn, upgrade_lossy=True).items
    res, _ = run(conn, tidal(1), FakeHttp({"https://cdn.example/1.flac": flac}), dirs, items=items)
    assert res["placed"] == 1
    assert (lib / "Neil Young/Harvest/01 - Song 1.m4a").read_bytes() == b"old aac"  # never touched
    assert (lib / "Neil Young/Harvest/01 - Song 1.flac").is_file()
    [g] = dupes.find(conn)
    assert g.kind == "lossy_twin" and g.keep["path"].endswith(".flac") and g.extra[0]["path"].endswith(".m4a")


# ---- duplicates ----

def test_dupes_keeps_the_best_copy_and_hides_editions_unless_asked():
    conn = ledger()
    a = add_artist(conn)
    r1, r2, r3 = (add_recording(conn, a, t) for t in ("One", "Two", "Three"))
    add_file(conn, "Neil Young/A/01 - One.mp3", r1, 1, "mp3", 50)
    add_file(conn, "Neil Young/A/01 - One.flac", r1, 0, "flac", 300, bits=16, rate=44100)
    add_file(conn, "Neil Young/A/02 - Two.flac", r2, 0, "flac", 300, bits=16, rate=44100)
    add_file(conn, "Neil Young/A/02 - Two (1).flac", r2, 0, "flac", 900, bits=24, rate=96000)
    add_file(conn, "Neil Young/A/03 - Three.flac", r3, 0, "flac", 300)
    add_file(conn, "Neil Young/Single/01 - Three.flac", r3, 0, "flac", 300)
    conn.commit()
    gs = dupes.find(conn)
    assert [(g.kind, g.keep["path"], [f["path"] for f in g.extra]) for g in gs] == [
        ("lossy_twin", "Neil Young/A/01 - One.flac", ["Neil Young/A/01 - One.mp3"]),
        ("same_album", "Neil Young/A/02 - Two (1).flac", ["Neil Young/A/02 - Two.flac"])]
    assert [g.kind for g in dupes.find(conn, everything=True)][-1] == "editions"
    assert conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 6  # read-only


def test_cli_dupes(tmp_path, monkeypatch, capsys):
    c = db.connect(tmp_path / "c.db")
    db.migrate(c)
    a = add_artist(c)
    r = add_recording(c, a, "One")
    add_file(c, "Neil Young/A/01 - One.mp3", r, 1, "mp3", 1024 ** 2)
    add_file(c, "Neil Young/A/01 - One.flac", r, 0, "flac")
    c.commit()
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    assert cli.main(["dupes"]) == 0
    out = capsys.readouterr().out
    assert "could go   Neil Young/A/01 - One.mp3" in out and "1.0 MiB could be freed" in out
    assert cli.main(["dupes", "--paths"]) == 0 and capsys.readouterr().out == "Neil Young/A/01 - One.mp3\n"


# ---- release watch ----

def watch_ledger():
    conn = ledger()
    a = add_artist(conn, "Will Paquin", tidal_id=10)
    old = add_release(conn, a, "Hyperventilating", 100, date="2021-05-01")
    add_track(conn, old, add_recording(conn, a, "Old"), 1, "Old", 1)
    conn.execute("UPDATE release SET created_at = '2026-01-01 00:00:00'")
    conn.commit()
    return conn, a


def new_release(conn, a, title, ref, date, tid):
    rel = add_release(conn, a, title, ref, date=date)
    add_track(conn, rel, add_recording(conn, a, title), 1, title, tid)
    conn.execute("UPDATE release SET created_at = '2026-11-03 10:00:00' WHERE id = ?", (rel,))
    conn.commit()
    return rel


class Notes:
    def __init__(self):
        self.sent = []

    def send(self, title, message, actions, tags):
        self.sent.append((title, message, actions))


def test_watch_offers_each_new_release_once():
    conn, a = watch_ledger()
    assert watch.check(conn, quality="LOSSLESS", now=NOW)["first_run"]  # the first run only sets the start point
    conn.execute("UPDATE setting SET value = '2026-11-01 00:00:00' WHERE key = ?", (watch.LAST_KEY,))
    new_release(conn, a, "Wonderful Life", 200, "2026-10-30", 2)
    assert watch.check(conn, quality="LOSSLESS", now=NOW)["offered"] == []  # not followed yet
    conn.execute("UPDATE setting SET value = '2026-11-01 00:00:00' WHERE key = ?", (watch.LAST_KEY,))
    watch.follow(conn, a)
    new_release(conn, a, "Back Catalogue Find", 300, "2019-01-01", 3)  # first seen now, but old: not new
    new_release(conn, a, "Wonderful Life (Sped Up)", 400, "2026-10-31", 4)  # a variant
    notes = Notes()
    res = watch.check(conn, quality="LOSSLESS", now=NOW, notifier=notes, public_url="https://cadence.example")
    assert [e["title"] for e in res["offered"]] == ["Wonderful Life"]
    [(title, msg, actions)] = notes.sent
    assert title == "New from Will Paquin: Wonderful Life" and "Dry run" in msg and len(actions) == 2
    [req] = store.recent(conn, 5)
    assert (req["state"], req["source"], req["scope"]) == ("pending", "watch", "release")
    conn.execute("UPDATE setting SET value = '2026-11-01 00:00:00' WHERE key = ?", (watch.LAST_KEY,))
    assert watch.check(conn, quality="LOSSLESS", now=NOW)["offered"] == []  # already requested: never twice


def test_cli_follow_and_watch_without_sync(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    c = db.connect(path)
    db.migrate(c)
    watch_ledger_conn = c
    a = add_artist(watch_ledger_conn, "Will Paquin", tidal_id=10)
    c.commit()
    c.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    for v in ("CADENCE_NTFY_URL", "CADENCE_NTFY_TOPIC"):
        monkeypatch.delenv(v, raising=False)
    assert cli.main(["watch", "--no-sync"]) == 0 and "no followed artists" in capsys.readouterr().out
    assert cli.main(["follow", "will paquin"]) == 0 and cli.main(["follow", "Nobody"]) == 1
    assert cli.main(["follows"]) == 0 and "Will Paquin" in capsys.readouterr().out
    assert cli.main(["watch", "--no-sync"]) == 0 and "first run" in capsys.readouterr().out
    c = db.connect(path)
    new_release(c, a, "Wonderful Life", 200, datetime.now(timezone.utc).strftime("%Y-%m-%d"), 2)
    c.execute("UPDATE release SET created_at = datetime('now', '+1 minute')")
    c.commit()
    c.close()
    monkeypatch.setattr("cadence.inbox.watch.datetime", type("D", (), {"now": staticmethod(
        lambda tz=None: datetime.now(timezone.utc) + timedelta(minutes=5))}))
    assert cli.main(["watch", "--no-sync"]) == 0
    assert "1 new release(s) offered" in capsys.readouterr().out
    assert cli.main(["unfollow", "Will Paquin"]) == 0


@pytest.mark.parametrize("days", ["0", "7"])
def test_retry_days_setting(days):
    conn = ledger()
    db.set_setting(conn, wait.DAYS_KEY, days)
    assert wait.retry_days(conn) == int(days)
