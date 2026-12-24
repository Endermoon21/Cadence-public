"""The nightly digest: one ntfy message that says what happened since the last one.

The body is always the facts, so counts and names from the event log and the ledger. If you've set up a local model, it
writes a one or two sentence opening line from those facts. The catch is that the line only gets used if every number in
it is one of the facts' numbers. It can colour the summary, but it can't invent anything. No model, or a line that fails
the check? You just get the facts.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from cadence.assist.llm import LLMError
from cadence.ledger.db import get_setting, log_event, set_setting

LAST_KEY = "digest.last_at"
SYSTEM = ("Write a friendly one or two sentence opening for a music library's daily summary, from the JSON facts "
          "given. Do not add any fact or number that is not in the JSON. No greeting, no emoji. Answer with JSON only: "
          '{"opening": "<text>"}')


def _since(conn, since: datetime | None) -> str:
    if since is not None:
        return since.strftime("%Y-%m-%d %H:%M:%S")
    last = get_setting(conn, LAST_KEY)
    return last or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")


def facts(conn: sqlite3.Connection, since: datetime | None = None) -> dict:
    start = _since(conn, since)
    ev = conn.execute("SELECT kind, subject, data_json FROM event_log WHERE at > ? ORDER BY id", (start,)).fetchall()
    kinds = Counter(e["kind"] for e in ev)
    placed = [e for e in ev if e["kind"] == "fetch.placed"]
    sources = Counter((json.loads(e["data_json"] or "{}").get("source") or "tidal") for e in placed)
    albums = Counter(e["subject"].rsplit("/", 1)[0] for e in placed if e["subject"])
    out = {
        "since": start,
        "placed": len(placed),
        "placed_by_source": dict(sources),
        "albums": [a for a, _ in albums.most_common(5)],
        "no_lossless": kinds["fetch.no_lossless"],
        "held_lossy": kinds["fetch.held_lossy"],
        "conflicts": kinds["fetch.conflict"],
        "failed": kinds["fetch.failed"],
        "blocked": kinds["fetch.blocked"],
        "vpn_down": kinds["fetch.vpn_down"],
        "requests_done": kinds["request.done"],
        "requests_failed": kinds["request.failed"],
        "requests_waiting": conn.execute("SELECT COUNT(*) FROM request WHERE state = 'pending'").fetchone()[0],
        "suggestions_waiting": conn.execute("SELECT COUNT(*) FROM assist_suggestion WHERE state = 'pending'"
                                            ).fetchone()[0],
        "files_to_review": conn.execute("SELECT COUNT(*) FROM link_review").fetchone()[0],
    }
    return out


def body(f: dict) -> str:
    lines = []
    if f["placed"]:
        src = ", ".join(f"{n} from {s}" for s, n in sorted(f["placed_by_source"].items(), key=lambda kv: -kv[1]))
        lines.append(f"{f['placed']} track(s) added ({src})" + (f": {', '.join(f['albums'])}" if f["albums"] else ""))
    for key, text in (("no_lossless", "had no lossless copy anywhere"), ("held_lossy", "held as lossy in staging"),
                      ("conflicts", "blocked by an existing file (conflict)"), ("failed", "failed"),
                      ("blocked", "refused by Tidal"), ("vpn_down", "Soulseek stops: VPN down")):
        if f[key]:
            lines.append(f"{f[key]} {text}")
    if f["requests_done"] or f["requests_failed"]:
        lines.append(f"requests: {f['requests_done']} done, {f['requests_failed']} failed")
    needs = [f"{f['requests_waiting']} request(s) to approve"] * bool(f["requests_waiting"]) + \
            [f"{f['suggestions_waiting']} suggestion(s) (cadence assist list)"] * bool(f["suggestions_waiting"]) + \
            [f"{f['files_to_review']} file(s) in link review"] * bool(f["files_to_review"])
    if needs:
        lines.append("Needs you: " + ", ".join(needs))
    return "\n".join(lines) or "A quiet day: nothing fetched, nothing waiting."


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def opening(f: dict, llm) -> str | None:
    """The model's opening line, or None when it is unavailable or mentions a number the facts do not have."""
    if llm is None:
        return None
    try:
        text = str(llm.json(SYSTEM, json.dumps(f, ensure_ascii=False)).get("opening") or "").strip()
    except LLMError:
        return None
    allowed = _numbers(json.dumps({k: v for k, v in f.items() if k != "since"}))  # the timestamp is not a fact to quote
    return text[:300] if text and _numbers(text) <= allowed else None


def build(conn: sqlite3.Connection, llm=None, since: datetime | None = None) -> tuple[str, str]:
    """(title, message)."""
    f = facts(conn, since)
    lead = opening(f, llm)
    return "Cadence daily", (f"{lead}\n\n" if lead else "") + body(f)


def mark_sent(conn: sqlite3.Connection, now: datetime | None = None) -> None:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")  # event_log.at's own format
    set_setting(conn, LAST_KEY, stamp)
    log_event(conn, "digest.sent", None, "Daily digest sent", {"at": stamp})
    conn.commit()
