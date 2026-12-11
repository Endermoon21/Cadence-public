"""Release cover ids: migration 015, parsing Tidal's `cover`, keeping it through a re-sync, `covers sync`. No network."""
import json
import shutil
from dataclasses import asdict, replace

import pytest

from cadence import cli

HEAD = __import__("cadence.ledger.db", fromlist=["head"]).head()  # newest migration; no number to bump
from cadence.catalog.sync import covers_due, sync_artist, sync_covers
from cadence.ledger import db
from cadence.sources import base, tidal
from cadence.sources.base import ArtistRef
from tests.fakes import FakeCatalog, FakeSession, make_gate, raw_album, raw_artist, rel

UUID = "ab12cd34-ef56-7890-abcd-ef1234567890"
UUID2 = "00000000-1111-2222-3333-444444444444"
WILL = ArtistRef(1, "Will")


# ---- migration 015 ----

def test_015_adds_a_nullable_cover_column_and_keeps_every_row(tmp_path):
    for f in db.MIGRATIONS_DIR.glob("0[01][0-9]_*.sql"):
        if int(f.name[:3]) <= 14:
            shutil.copy(f, tmp_path / f.name)
    conn = db.connect(":memory:")
    assert db.migrate(conn, tmp_path)[-1] == 14
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type, hidden_reason) VALUES (1, 'R', 'r', 'album', 'x')")
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (1, 'S', 's', 'single')")
    conn.commit()
    before = [dict(r) for r in conn.execute("SELECT * FROM release ORDER BY id")]
    assert db.migrate(conn) == list(range(15, HEAD + 1))
    after = [dict(r) for r in conn.execute("SELECT * FROM release ORDER BY id")]
    assert [{k: r[k] for k in before[0]} for r in after] == before and [r["cover"] for r in after] == [None, None]
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(release)")]
    assert cols[len(before[0])] == "cover"   # 015 adds it right after the v14 columns (later migrations add more)
    assert [r["version"] for r in conn.execute("SELECT version FROM schema_version")][-1] == HEAD  # head


# ---- the DTO and the source ----

def test_release_dto_keeps_a_valid_uuid_lowercased():
    assert tidal.release_dto(raw_album(1, cover=UUID)).cover == UUID
    assert tidal.release_dto(raw_album(1, cover=UUID.upper())).cover == UUID


@pytest.mark.parametrize("junk", ["../x", UUID[:-1], UUID + "0", UUID + "\n", "abc-def", UUID.replace("a", "g", 1),
                                  UUID.replace("-", "/"), "", None, 12, ["x"], {"a": 1}])
def test_release_dto_rejects_anything_that_is_not_an_image_uuid(junk):
    assert tidal.release_dto(raw_album(1, cover=junk)).cover is None
    no_cover = raw_album(1)
    del no_cover["cover"]
    assert tidal.release_dto(no_cover).cover is None


def test_cached_json_from_before_the_field_still_loads_and_a_cover_survives_the_round_trip():
    old = asdict(rel(10, "Old", [WILL]))
    del old["cover"]
    (loaded,) = base.from_json(json.dumps({"dto": "ReleaseDTO", "items": [old]}))
    assert loaded.cover is None and loaded.title == "Old"
    (again,) = base.from_json(base.to_json([replace(loaded, cover=UUID)]))
    assert again.cover == UUID


# ---- the ledger write ----

def mem():
    conn = db.connect(":memory:")
    db.migrate(conn)
    conn.execute("INSERT INTO artist(name, norm_name, tidal_id, tidal_match) VALUES ('Will', 'will', 1, 'auto')")
    conn.commit()
    return conn


def artist_row(conn):
    return conn.execute("SELECT * FROM artist WHERE id = 1").fetchone()


def test_a_listing_writes_the_cover_and_a_later_one_without_does_not_erase_it():
    conn = mem()
    one = replace(rel(10, "One", [WILL], "album"), cover=UUID)
    cat = FakeCatalog(make_gate(), releases={1: [one, rel(11, "Two", [WILL], "album")]})
    sync_artist(conn, cat, artist_row(conn))
    assert dict(conn.execute("SELECT title, cover FROM release")) == {"One": UUID, "Two": None}
    cat._releases[1] = [replace(one, cover=None), replace(rel(11, "Two", [WILL], "album"), cover=UUID2)]
    sync_artist(conn, cat, artist_row(conn))
    assert dict(conn.execute("SELECT title, cover FROM release")) == {"One": UUID, "Two": UUID2}
    cat._releases[1] = [replace(one, cover=UUID2), rel(11, "Two", [WILL], "album")]
    sync_artist(conn, cat, artist_row(conn))                     # a new image id replaces the old one
    assert dict(conn.execute("SELECT title, cover FROM release")) == {"One": UUID2, "Two": UUID2}


# ---- cadence covers sync ----

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    return tmp_path


def ledger(env, n=3):
    """n artists (Tidal ids 1..n), each with two releases (Tidal ids 10*i, 10*i+1) and no cover."""
    conn = db.connect(env / "c.db")
    db.migrate(conn)
    for i in range(1, n + 1):
        conn.execute("INSERT INTO artist(name, norm_name, tidal_id, tidal_match) VALUES (?, ?, ?, 'auto')",
                     (f"Art{i}", f"art{i}", i))
        for j in (0, 1):
            rid = conn.execute("INSERT INTO release(artist_id, title, norm_title, type, hidden_reason, updated_at) "
                               "VALUES (?, ?, ?, 'album', ?, '2020-01-01 00:00:00')",
                               (i, f"R{i}{j}", f"r{i}{j}", "kept" if j else None)).lastrowid
            conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, 'tidal', ?)",
                         (rid, str(10 * i + j)))
    conn.commit()
    return conn


def listing(n=3, with_cover=True):
    return {i: [replace(rel(10 * i + j, f"R{i}{j}", [ArtistRef(i, f"Art{i}")], "album"),
                        cover=UUID if with_cover else None) for j in (0, 1)] for i in range(1, n + 1)}


def use(monkeypatch, catalog):
    monkeypatch.setattr(cli, "_tidal_catalog", lambda conn, args, cmd: (catalog, None))


def snapshot(conn, drop=()):
    tables = ["release", "release_source", "track", "recording", "artist", "setting", "catalog_cache", "event_log"]
    out = {}
    for t in tables:
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({t})") if r["name"] not in drop]
        out[t] = [tuple(r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM {t} ORDER BY 1, 2")]
    return out


def test_dry_run_touches_nothing_and_never_logs_in(env, monkeypatch, capsys):
    conn = ledger(env)
    before = snapshot(conn)
    monkeypatch.setattr(cli, "_tidal_catalog", lambda *a: pytest.fail("a dry run must not contact Tidal"))
    assert cli.main(["covers", "sync"]) == 0
    out = capsys.readouterr().out
    assert "3 artist(s) would be refreshed" in out and "about 9 Tidal call(s)" in out
    assert "dry run; add --execute" in out
    assert snapshot(db.connect(env / "c.db")) == before


def test_execute_updates_only_the_cover_column(env, monkeypatch, capsys):
    conn = ledger(env)
    before = snapshot(conn, drop=("cover",))
    cat = FakeCatalog(make_gate(), releases=listing())
    use(monkeypatch, cat)
    assert cli.main(["covers", "sync", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "artist 1/3: Art1: 2 covers" in out and "artist 3/3: Art3: 2 covers" in out
    assert "3 artist(s) done" in out and "6 release(s) have a cover, 0 still without" in out
    conn = db.connect(env / "c.db")
    assert {r["cover"] for r in conn.execute("SELECT cover FROM release")} == {UUID}
    after = snapshot(conn, drop=("cover",))
    after.pop("event_log"), before.pop("event_log")
    marks = {k: v for k, v in after.pop("setting") if k.startswith("covers_checked:")}
    before.pop("setting")
    assert sorted(marks) == ["covers_checked:1", "covers_checked:2", "covers_checked:3"]    # the only other write
    assert after == before                                       # updated_at, hidden_reason ... untouched
    assert [r[0] for r in conn.execute("SELECT kind FROM event_log")] == ["covers.sync"]
    assert cat.track_calls == [] and cat.use_cache is False and cat.gate.calls == 3
    # nothing lacks a cover now, so a plain run has no work and does not log in
    monkeypatch.setattr(cli, "_tidal_catalog", lambda *a: pytest.fail("nothing to do must not contact Tidal"))
    assert cli.main(["covers", "sync", "--execute"]) == 0
    assert "nothing to refresh" in capsys.readouterr().out


def test_the_call_budget_stops_the_run_cleanly_and_a_second_run_carries_on(env, monkeypatch, capsys):
    ledger(env)
    cat = FakeCatalog(make_gate(), releases=listing())
    use(monkeypatch, cat)
    assert cli.main(["covers", "sync", "--execute", "--max-calls", "2"]) == 0
    out = capsys.readouterr().out
    assert "2 artist(s) done" in out and "stopped=budget" in out and "with 1 artist(s) left" in out
    conn = db.connect(env / "c.db")
    assert conn.execute("SELECT COUNT(cover) FROM release").fetchone()[0] == 4
    cat2 = FakeCatalog(make_gate(), releases=listing())
    use(monkeypatch, cat2)
    assert cli.main(["covers", "sync", "--execute"]) == 0
    assert cat2.gate.calls == 1 and conn.execute("SELECT COUNT(cover) FROM release").fetchone()[0] == 6


def test_a_429_pauses_the_gate_and_stops_with_exit_3(env, monkeypatch, capsys):
    ledger(env)
    cat = FakeCatalog(make_gate(), releases=listing(), trip_on_releases=2)
    use(monkeypatch, cat)
    assert cli.main(["covers", "sync", "--execute"]) == cli.EXIT_PAUSED
    out = capsys.readouterr().out
    assert "artist 1/3: Art1: 2 covers" in out and "artist 2/3" not in out and "gate paused until" in out
    conn = db.connect(env / "c.db")
    assert dict(conn.execute("SELECT a.name, COUNT(r.cover) FROM artist a JOIN release r ON r.artist_id = a.id "
                             "GROUP BY a.name")) == {"Art1": 2, "Art2": 0, "Art3": 0}
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'covers.sync'").fetchone()[0] == 1


def test_a_named_artist_is_refreshed_even_when_it_has_covers_and_an_unknown_one_is_refused(env, monkeypatch, capsys):
    conn = ledger(env)
    conn.execute("UPDATE release SET cover = ?", (UUID2,))
    conn.commit()
    use(monkeypatch, FakeCatalog(make_gate(), releases=listing(n=3)))
    assert cli.main(["covers", "sync"]) == 0
    assert "0 artist(s) would be refreshed" in capsys.readouterr().out
    assert cli.main(["covers", "sync", "--artist", "art2"]) == 0
    assert "1 artist(s) would be refreshed" in capsys.readouterr().out
    assert cli.main(["covers", "sync", "--artist", "art2", "--execute"]) == 0
    conn = db.connect(env / "c.db")
    assert dict(conn.execute("SELECT a.name, MIN(r.cover) FROM artist a JOIN release r ON r.artist_id = a.id "
                             "GROUP BY a.name")) == {"Art1": UUID2, "Art2": UUID, "Art3": UUID2}
    assert cli.main(["covers", "sync", "--artist", "nobody"]) == 1


def test_covers_sync_with_a_real_catalog_writes_nothing_to_catalog_cache(env):
    conn = ledger(env, 1)
    me = raw_artist(1, "Art1")
    session = FakeSession({("artists/1/albums", None, 0): [raw_album(10, artists=[me], cover=UUID),
                                                            raw_album(11, artists=[me], cover=UUID2)]})
    cat = tidal.TidalCatalog(session, make_gate(), tidal.CatalogCache(conn))
    res = sync_covers(conn, cat, covers_due(conn)[0])
    assert res["covers"] == 2 and res["stopped"] is None
    assert dict(conn.execute("SELECT title, cover FROM release")) == {"R10": UUID, "R11": UUID2}
    assert conn.execute("SELECT COUNT(*) FROM catalog_cache").fetchone()[0] == 0
    assert len(session.requests) == 3                            # a fresh listing for each of the three filters
    tidal.TidalCatalog(session, make_gate(), tidal.CatalogCache(conn)).artist_releases(1)
    assert conn.execute("SELECT COUNT(*) FROM catalog_cache").fetchone()[0] == 1       # control: sync-catalog does cache


def test_an_artist_tidal_lists_without_a_cover_is_not_due_again_for_30_days_unless_named(env, monkeypatch, capsys):
    conn = ledger(env, 1)
    use(monkeypatch, FakeCatalog(make_gate(), releases=listing(1, with_cover=False)))
    assert cli.main(["covers", "sync", "--execute"]) == 0
    assert "1 artist(s) done" in capsys.readouterr().out
    assert cli.main(["covers", "sync"]) == 0
    assert "0 artist(s) would be refreshed" in capsys.readouterr().out
    assert cli.main(["covers", "sync", "--artist", "art1"]) == 0
    assert "1 artist(s) would be refreshed" in capsys.readouterr().out
    conn.execute("UPDATE setting SET value = '2020-01-01T00:00:00+00:00' WHERE key = 'covers_checked:1'")
    conn.commit()
    assert cli.main(["covers", "sync"]) == 0
    assert "1 artist(s) would be refreshed" in capsys.readouterr().out


def test_releases_tidal_no_longer_lists_do_not_keep_an_artist_due(env, capsys):
    conn = ledger(env, 2)
    conn.execute("UPDATE release SET hidden_reason = 'not_in_tidal_listing' WHERE artist_id = 1")
    conn.execute("UPDATE release SET hidden_reason = 'user' WHERE artist_id = 2")      # any other reason still counts
    conn.commit()
    assert [r["name"] for r in covers_due(conn)[0]] == ["Art2"]
