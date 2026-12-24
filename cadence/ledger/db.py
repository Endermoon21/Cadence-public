"""The SQLite ledger: connection, migrations, event log and settings.

The helpers here never commit. The caller owns the transaction.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def connect(path: str | Path) -> sqlite3.Connection:
    path = str(path)
    in_memory = path == ":memory:"
    if not in_memory:
        Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        path = str(Path(path).expanduser())
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if not in_memory:
        conn.execute("PRAGMA journal_mode=WAL")
    return conn


def head(migrations_dir: Path | None = None) -> int:
    """The newest schema version the code in this tree knows (the highest NNN_*.sql)."""
    return max(int(f.name[:3]) for f in (migrations_dir or MIGRATIONS_DIR).glob("[0-9][0-9][0-9]_*.sql"))


def pending(conn: sqlite3.Connection, migrations_dir: Path | None = None) -> tuple[int, list[int]]:
    """(current version, versions not applied yet); version 0 is a ledger with no schema at all."""
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'").fetchone()
    done = {r[0] for r in conn.execute("SELECT version FROM schema_version")} if has else set()
    todo = [int(f.name[:3]) for f in sorted((migrations_dir or MIGRATIONS_DIR).glob("[0-9][0-9][0-9]_*.sql"))
            if int(f.name[:3]) not in done]
    return max(done, default=0), todo


def backup(conn: sqlite3.Connection, dest: str | Path) -> Path:
    """A consistent copy of the ledger (SQLite's online backup, so the WAL is included) at dest, or at dest.1, .2 ...
    when that name is taken: an earlier backup is never overwritten."""
    dest = Path(dest)
    target, n = dest, 0
    while target.exists():
        n += 1
        target = dest.with_name(f"{dest.name}.{n}")
    out = sqlite3.connect(target)
    try:
        conn.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")  # one self-contained file, no -wal / -shm beside it
    finally:
        out.close()
    return target


def migrate(conn: sqlite3.Connection, migrations_dir: Path | None = None) -> list[int]:
    """Apply unrecorded `NNN_*.sql` files in order, one transaction each. Returns applied versions."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version("
                 "version INTEGER PRIMARY KEY, applied_at TEXT)")
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT version FROM schema_version")}
    applied: list[int] = []
    for f in sorted((migrations_dir or MIGRATIONS_DIR).glob("[0-9][0-9][0-9]_*.sql")):
        version = int(f.name[:3])
        if version in done:
            continue
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        script = (f"BEGIN;\n{f.read_text()}\n;\n"
                  f"INSERT INTO schema_version(version, applied_at) VALUES ({version}, '{stamp}');\n"
                  "COMMIT;")
        try:
            conn.executescript(script)
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        applied.append(version)
    return applied


def log_event(conn: sqlite3.Connection, kind: str, subject: str | None, message: str,
              data: dict | list | None = None) -> None:
    conn.execute("INSERT INTO event_log(kind, subject, message, data_json) VALUES (?, ?, ?, ?)",
                 (kind, subject, message, json.dumps(data, default=str) if data is not None else None))


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO setting(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
