"""Keeps Cadence healthy when nobody's watching: routine ledger backups, and a health check that alerts you through ntfy.

`backup` writes `cadence-<UTC time>.db` (SQLite online backup, checked with integrity_check) into a backup folder and keeps
the newest `keep` of them. It only ever removes files in that folder whose names it would have written itself, so nothing
else in there gets touched.

`health` looks at what can go wrong with a Cadence you're not watching: serve not answering, no recent backup, the Tidal
gate paused, failures logged since the last check (fetches, requests, hooks, scheduled jobs, a VPN that was down), and a
nearly full library disk. With send, it notifies you once per new set of problems, and once more when everything's clear.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from cadence.ledger import db

BACKUP_NAME = re.compile(r"^cadence-\d{8}T\d{6}Z\.db(\.\d+)?$")
LAST_BACKUP = "backup.last_at"
LAST_EVENT = "health.last_event_id"
LAST_ALERT = "health.last_alert"
FAILURE_KINDS = ("fetch.failed", "fetch.unrecorded", "fetch.error", "fetch.vpn_down", "request.failed",
                 "hook.failed", "schedule.failed")
BACKUP_MAX_AGE = timedelta(days=2)
MIN_FREE = 5 * 1024 ** 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def backup(conn: sqlite3.Connection, folder, keep: int = 14, now: datetime | None = None) -> dict:
    """{path, removed: [names]}. Raises RuntimeError when the copy fails its integrity check."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    now = now or _now()
    path = db.backup(conn, folder / f"cadence-{now.strftime('%Y%m%dT%H%M%SZ')}.db")
    check = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        verdict = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if verdict != "ok":
        raise RuntimeError(f"the backup {path.name} failed its integrity check: {verdict}")
    ours = sorted((p for p in folder.iterdir() if p.is_file() and BACKUP_NAME.match(p.name)),
                  key=lambda p: p.name, reverse=True)
    removed = []
    for old in ours[keep:]:
        old.unlink()
        removed.append(old.name)
    db.set_setting(conn, LAST_BACKUP, now.isoformat(timespec="seconds"))
    db.log_event(conn, "backup", path.name, f"Ledger backed up to {path}" + (f"; {len(removed)} old backup(s) "
                 "removed" if removed else ""), {"path": str(path), "removed": removed})
    conn.commit()
    return {"path": path, "removed": removed}


def check(conn: sqlite3.Connection, *, url: str | None = None, library: str | None = None, http=None,
          now: datetime | None = None) -> dict:
    """{problems: [text], notes: [text], last_event_id}. Reads only; `record` advances what counts as new."""
    now = now or _now()
    problems, notes = [], []
    if url:
        try:
            r = (http or requests).get(url.rstrip("/") + "/healthz", timeout=(5, 10), allow_redirects=False)
            if r.status_code != 200:
                problems.append(f"cadence serve answered HTTP {r.status_code} at {url}")
        except requests.RequestException as exc:
            problems.append(f"cadence serve is not answering at {url} ({type(exc).__name__})")
    else:
        notes.append("serve not checked (no --url / CADENCE_HEALTH_URL)")
    last = db.get_setting(conn, LAST_BACKUP)
    if not last:
        problems.append("the ledger has never been backed up by `cadence backup`")
    elif now - datetime.fromisoformat(last) > BACKUP_MAX_AGE:
        problems.append(f"no ledger backup since {last[:16].replace('T', ' ')} UTC")
    paused = db.get_setting(conn, "gate.tidal.paused_until")
    if paused and datetime.fromisoformat(paused) > now:
        problems.append(f"the Tidal gate is paused until {paused[:16].replace('T', ' ')} UTC")
    since = int(db.get_setting(conn, LAST_EVENT) or 0)
    marks = ",".join("?" * len(FAILURE_KINDS))
    rows = conn.execute(f"SELECT kind, COUNT(*) AS n, MAX(id) AS top, MAX(message) AS example FROM event_log "
                        f"WHERE id > ? AND kind IN ({marks}) GROUP BY kind ORDER BY kind", (since, *FAILURE_KINDS))
    for r in rows:
        problems.append(f"{r['n']} new {r['kind']} event(s), e.g. {r['example'][:120]}")
    top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM event_log").fetchone()[0]
    if library:
        try:
            free = shutil.disk_usage(library).free
            if free < MIN_FREE:
                problems.append(f"the library disk has only {free / 1024 ** 3:.1f} GiB free")
        except OSError:
            problems.append(f"the library folder {library} is not reachable")
    return {"problems": problems, "notes": notes, "last_event_id": top}


def record_failure(conn: sqlite3.Connection, job: str, code: int) -> None:
    db.log_event(conn, "schedule.failed", job, f"scheduled `cadence {job}` exited {code}", {"job": job, "exit": code})
    conn.commit()


def report(conn: sqlite3.Connection, result: dict, notifier=None) -> str | None:
    """Advance the failure cursor and, with a notifier, send what changed: the problems when they differ from the last
    alert, or an all-clear when they are gone. Returns the title sent, if any."""
    db.set_setting(conn, LAST_EVENT, str(result["last_event_id"]))
    # The failure counts are new each time, so the signature uses the problem kinds, not their numbers.
    signature = json.dumps(sorted(re.sub(r"\d+(\.\d+)?", "#", p)[:60] for p in result["problems"]))
    before = db.get_setting(conn, LAST_ALERT) or "[]"
    sent = None
    if notifier is not None:
        has_new_failures = any(" new " in p for p in result["problems"])
        if result["problems"] and (signature != before or has_new_failures):
            notifier.send("Cadence needs a look", "\n".join(result["problems"]), [], ["warning"], priority=4)
            sent = "Cadence needs a look"
        elif not result["problems"] and before != "[]":
            notifier.send("Cadence is healthy again", "Everything the health check looks at is fine.", [], ["ok"])
            sent = "Cadence is healthy again"
    if notifier is not None or not result["problems"]:
        db.set_setting(conn, LAST_ALERT, signature)
    conn.commit()
    return sent
