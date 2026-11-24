"""The grab queue: what the owner chose to download from a manual search, waiting, running or finished.

`enqueue` copies the chosen result into a job row (a later search replaces the stored results, and a queued grab must
not fail because of that). The server runs the jobs on two lanes (cadence/inbox/server.py): Soulseek grabs on their own
worker, so one can run while a Tidal fetch or grab is in progress, and everything else one at a time on the request
worker. Searching takes no part in this and never waits for either lane."""
from __future__ import annotations

import json
import sqlite3

from cadence.fetch import manual
from cadence.ledger.db import log_event

LANES = ("soulseek", "main")


def lane(source: str) -> str:
    return "soulseek" if source == "soulseek" else "main"


def enqueue(conn: sqlite3.Connection, result_id: int) -> tuple[int, bool]:
    """(job id, newly queued). A result that is already queued or running returns its existing job."""
    release_id, r = manual.get(conn, result_id)  # SearchError when the result is gone
    if not r.grabbable:
        raise manual.SearchError("this result has nothing to grab: " + "; ".join(r.rejections or ["no usable files"]))
    row = conn.execute("SELECT id FROM grab_job WHERE release_id = ? AND label = ? AND source = ? AND state IN "
                       "('queued', 'running')", (release_id, r.label, r.source)).fetchone()
    if row:
        return row["id"], False
    jid = conn.execute("INSERT INTO grab_job(result_id, release_id, source, label, data_json) VALUES (?, ?, ?, ?, ?)",
                       (result_id, release_id, r.source, r.label,
                        json.dumps({"release_id": release_id, "result": manual._dump(r)}))).lastrowid
    log_event(conn, "grab.queued", r.label, f"Grab queued: {r.source} '{r.label}'", {"job_id": jid, "result_id": result_id})
    conn.commit()
    return jid, True


def get(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM grab_job WHERE id = ?", (job_id,)).fetchone()


def found(row: sqlite3.Row) -> tuple[int, manual.Result]:
    """(release_id, result) as they were when the job was queued."""
    data = json.loads(row["data_json"])
    r = manual.Result(**data["result"])
    r.id = row["result_id"]
    return data["release_id"], r


def start(conn: sqlite3.Connection, job_id: int) -> bool:
    cur = conn.execute("UPDATE grab_job SET state = 'running', started_at = datetime('now') WHERE id = ? AND state = 'queued'",
                       (job_id,))
    conn.commit()
    return cur.rowcount == 1


def finish(conn: sqlite3.Connection, job_id: int, ok: bool, summary: str) -> None:
    conn.execute("UPDATE grab_job SET state = ?, summary = ?, finished_at = datetime('now') WHERE id = ?",
                 ("done" if ok else "failed", summary, job_id))
    conn.commit()


def unfinished(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Jobs a stopped server never finished, set back to queued, oldest first. Running one again is safe: a track
    that was placed counts as existing."""
    conn.execute("UPDATE grab_job SET state = 'queued', started_at = NULL WHERE state = 'running'")
    conn.commit()
    return conn.execute("SELECT * FROM grab_job WHERE state = 'queued' ORDER BY id").fetchall()


def recent(conn: sqlite3.Connection, limit: int = 15) -> list[sqlite3.Row]:
    """Active jobs first (running, then queued in order), then the latest finished ones."""
    active = conn.execute("SELECT * FROM grab_job WHERE state IN ('queued', 'running') ORDER BY "
                          "state = 'queued', id").fetchall()
    done = conn.execute("SELECT * FROM grab_job WHERE state IN ('done', 'failed') ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    return active + done


def as_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in ("id", "result_id", "release_id", "source", "label", "state", "summary", "created_at",
                                "started_at", "finished_at")}
