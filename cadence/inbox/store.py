"""Pending requests and their single-use approve / reject tokens. Only SHA-256 digests of tokens are stored. A token works
once, for its own request, while that request is pending and hasn't expired.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

TTL = timedelta(hours=24)


class Refused(Exception):
    """The token does not decide this request (wrong, used, expired, or the request is not pending)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(conn: sqlite3.Connection, text: str, source: str, artist_id: int, release_id: int | None, scope: str,
           summary: str, item_ids: list[int], now: datetime | None = None) -> tuple[int, str, str]:
    """(request id, approve token, reject token). The tokens are returned once and never stored."""
    now = now or _now()
    approve, reject = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    rid = conn.execute(
        "INSERT INTO request(text, source, artist_id, release_id, scope, summary, item_ids, approve_hash, reject_hash, "
        "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (text, source, artist_id, release_id, scope, summary, json.dumps(item_ids), _digest(approve), _digest(reject),
         _iso(now), _iso(now + TTL))).lastrowid
    return rid, approve, reject


def get(conn: sqlite3.Connection, rid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM request WHERE id = ?", (rid,)).fetchone()


def item_ids(row) -> set[int]:
    return set(json.loads(row["item_ids"]))


def decide(conn: sqlite3.Connection, rid: int, token: str, now: datetime | None = None) -> str:
    """'approved' or 'rejected' (the state is set and committed), else Refused. Every refusal looks the same from the
    outside except for its reason, and a token is compared in constant time."""
    now = now or _now()
    row = get(conn, rid)
    if row is None or not token:
        raise Refused("unknown request or no token")
    digest = _digest(token)
    if hmac.compare_digest(digest, row["approve_hash"]):
        decision = "approved"
    elif hmac.compare_digest(digest, row["reject_hash"]):
        decision = "rejected"
    else:
        raise Refused("token does not match this request")
    if row["state"] != "pending":
        raise Refused(f"request is already {row['state']}")
    if now.isoformat() > row["expires_at"]:
        conn.execute("UPDATE request SET state = 'expired' WHERE id = ? AND state = 'pending'", (rid,))
        conn.commit()
        raise Refused("request has expired; ask again")
    cur = conn.execute("UPDATE request SET state = ?, decided_at = ? WHERE id = ? AND state = 'pending'",
                       (decision, _iso(now), rid))
    conn.commit()
    if cur.rowcount != 1:  # decided by someone else between the read and the write
        raise Refused("request was decided already")
    return decision


def decide_locally(conn: sqlite3.Connection, rid: int, decision: str, now: datetime | None = None) -> None:
    """The owner deciding at the command line (no token: whoever runs the CLI has the ledger anyway)."""
    now = now or _now()
    row = get(conn, rid)
    if row is None:
        raise Refused("unknown request")
    if row["state"] != "pending":
        raise Refused(f"request is already {row['state']}")
    if now.isoformat() > row["expires_at"]:
        conn.execute("UPDATE request SET state = 'expired' WHERE id = ?", (rid,))
        conn.commit()
        raise Refused("request has expired; ask again")
    conn.execute("UPDATE request SET state = ?, decided_at = ? WHERE id = ? AND state = 'pending'",
                 (decision, _iso(now), rid))
    conn.commit()


def set_state(conn: sqlite3.Connection, rid: int, state: str, result: dict | None = None) -> None:
    conn.execute("UPDATE request SET state = ?, result = COALESCE(?, result) WHERE id = ?",
                 (state, json.dumps(result) if result is not None else None, rid))
    conn.commit()


def unfinished(conn: sqlite3.Connection) -> list[int]:
    """Approved requests that never ran, and ones a stopped server left running, set back to approved: the ids, oldest
    first. Running one again is safe: what was placed counts as existing."""
    ids = [r[0] for r in conn.execute("SELECT id FROM request WHERE state IN ('approved', 'running') ORDER BY id")]
    conn.execute("UPDATE request SET state = 'approved' WHERE state = 'running'")
    conn.commit()
    return ids


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM request ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
