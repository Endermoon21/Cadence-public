import json
import shutil
import sqlite3

import pytest

from cadence.ledger import db

HEAD = __import__("cadence.ledger.db", fromlist=["head"]).head()  # newest migration; no number to bump

TABLES = {"artist", "release", "release_source", "recording", "track", "file", "want", "suggestion",
          "job", "event_log", "catalog_cache", "setting", "card", "card_state", "schema_version",
          "artist_alias"}


def mem():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


def test_migrate_creates_schema_and_is_idempotent():
    conn = db.connect(":memory:")
    assert db.migrate(conn) == list(range(1, HEAD + 1))
    assert db.migrate(conn) == []
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    assert [r["version"] for r in conn.execute("SELECT version FROM schema_version")] == list(range(1, HEAD + 1))


def test_connect_pragmas_and_row_factory():
    conn = mem()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    assert conn.execute("SELECT name FROM artist").fetchone()["name"] == "A"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (99, 't', 't', 'album')")


def test_connect_file_creates_parent_and_uses_wal(tmp_path):
    path = tmp_path / "nested" / "dir" / "c.db"
    conn = db.connect(path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert path.exists()


def test_each_migration_is_one_transaction(tmp_path):
    (tmp_path / "001_a.sql").write_text("CREATE TABLE a(x);")
    (tmp_path / "002_b.sql").write_text("CREATE TABLE b(x); CREATE TABLE a(x);")  # second stmt fails
    conn = db.connect(":memory:")
    with pytest.raises(sqlite3.OperationalError):
        db.migrate(conn, tmp_path)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "a" in names and "b" not in names
    assert [r[0] for r in conn.execute("SELECT version FROM schema_version")] == [1]
    (tmp_path / "002_b.sql").write_text("CREATE TABLE b(x);")
    assert db.migrate(conn, tmp_path) == [2]


def test_migration_005_adds_a_nullable_num_volumes_to_an_existing_ledger(tmp_path):
    for f in db.MIGRATIONS_DIR.glob("00[1-4]_*.sql"):
        shutil.copy(f, tmp_path / f.name)
    conn = db.connect(":memory:")
    assert db.migrate(conn, tmp_path) == [1, 2, 3, 4]
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.execute("INSERT INTO release(artist_id, title, norm_title, type) VALUES (1, 'T', 't', 'album')")
    conn.commit()
    assert db.migrate(conn) == list(range(5, HEAD + 1))   # 005 applies, then everything after it up to head
    assert conn.execute("SELECT num_volumes FROM release").fetchone()[0] is None
    conn.execute("UPDATE release SET num_volumes = 2")
    assert conn.execute("SELECT num_volumes FROM release").fetchone()[0] == 2


def test_log_event():
    conn = mem()
    db.log_event(conn, "match", "Will", "why not", {"n": 1})
    db.log_event(conn, "gate.pause", None, "no data")
    rows = conn.execute("SELECT * FROM event_log ORDER BY id").fetchall()
    assert (rows[0]["kind"], rows[0]["subject"], rows[0]["message"]) == ("match", "Will", "why not")
    assert json.loads(rows[0]["data_json"]) == {"n": 1}
    assert rows[1]["subject"] is None and rows[1]["data_json"] is None


def test_settings_roundtrip_and_overwrite():
    conn = mem()
    assert db.get_setting(conn, "k") is None
    db.set_setting(conn, "k", "v1")
    db.set_setting(conn, "k", "v2")
    assert db.get_setting(conn, "k") == "v2"
    assert conn.execute("SELECT COUNT(*) FROM setting").fetchone()[0] == 1


def test_cli_backs_up_an_existing_ledger_before_migrating_it(tmp_path, monkeypatch, capsys):
    import shutil
    from cadence import cli
    old = tmp_path / "mig"
    old.mkdir()
    for f in db.MIGRATIONS_DIR.glob("00[1-6]_*.sql"):
        shutil.copy(f, old / f.name)
    path = tmp_path / "cadence.db"
    conn = db.connect(path)
    db.migrate(conn, old)
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.commit()  # left in the WAL, not yet checkpointed: the backup must still have it
    monkeypatch.setenv("CADENCE_DB", str(path))
    assert cli.main(["init"]) == 0
    assert "backed up first" in capsys.readouterr().err
    [bak] = tmp_path.glob("cadence.db.bak-v6-*")
    b = sqlite3.connect(f"file:{bak}?mode=ro", uri=True)
    b.row_factory = sqlite3.Row
    assert db.pending(b)[0] == 6 and b.execute("SELECT name FROM artist").fetchone()[0] == "A"
    assert cli.main(["init"]) == 0 and "backed up" not in capsys.readouterr().err  # nothing pending: no copy
    assert len(list(tmp_path.glob("cadence.db.bak-*"))) == 1


def test_backup_never_overwrites(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    (tmp_path / "b.db").write_text("mine")
    assert db.backup(conn, tmp_path / "b.db").name == "b.db.1"
    assert (tmp_path / "b.db").read_text() == "mine"


def test_a_new_ledger_is_not_backed_up(tmp_path, monkeypatch):
    from cadence import cli
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "new.db"))
    assert cli.main(["init"]) == 0
    assert list(tmp_path.glob("*.bak-*")) == []
