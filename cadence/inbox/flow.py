"""A request goes like this: parse -> dry-run plan -> stored as pending -> notification with Approve / Reject -> (if
approved) the planned tracks are fetched -> a result notification.

Nothing here fetches without your approval. `submit` only plans (no network, no disk), and `execute` refuses a request that
isn't in the 'approved' state. An approved run only fetches the Tidal tracks you were shown. Anything the planner would add
since then is left for a new request.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Callable

from cadence.fetch.plan import Plan, plan_missing
from cadence.fetch.stream import ext_for_quality
from cadence.inbox import store
from cadence.inbox.ntfy import post_action
from cadence.inbox.parse import Intent, RequestError, parse_request
from cadence.ledger.db import log_event

MAX_LISTED = 4  # releases named in a notification; the rest are counted


def _plan(conn, intent: Intent, quality: str, include_variants: bool) -> Plan:
    scope = "partial" if intent.scope == "partial" else "all"  # 'release' ignores scope; 'all' is every unowned track
    return plan_missing(conn, intent.artist_id, intent.release_id, include_variants, ext_for_quality(quality), scope)


def _summary(intent: Intent, plan: Plan) -> str:
    return (f"Understood as {intent.label()} ({intent.via}). " if intent.via else "") + _plan_summary(intent, plan)


def _plan_summary(intent: Intent, plan: Plan) -> str:
    albums = Counter(i.album_dir.split("/", 1)[-1] for i in plan.items)
    listed = [f"{name} ({n})" for name, n in albums.most_common(MAX_LISTED)]
    more = len(albums) - len(listed)
    text = (f"{intent.label()}: {len(plan.items)} track(s) to fetch from {len(albums)} release(s): " + ", ".join(listed)
            + (f" and {more} more" if more > 0 else ""))
    n = len({c.tidal_track_id for c in plan.collisions})
    return text + (f". {n} target(s) collide with existing files and will be reported, not overwritten" if n else "") + \
        ". Dry run: nothing is downloaded until you approve."


def submit(conn: sqlite3.Connection, text: str, *, source: str = "cli", notifier=None, public_url: str | None = None,
           quality: str, include_variants: bool = False, llm=None) -> dict:
    """Plan the request and, when there is something to fetch, store it as pending and send the Approve / Reject
    notification. Returns {status: 'pending' | 'nothing_to_fetch' | 'not_understood', ...}. No Tidal call, no file
    written: the plan comes from the ledger. When the rules cannot read the request and `llm` (a local model) is given,
    it gets a try (assist/requests.py), choosing only among ledger artists and releases."""
    try:
        try:
            intent = parse_request(conn, text)
        except RequestError:
            if llm is None:
                raise
            from cadence.assist.requests import interpret
            intent = interpret(conn, llm, text)
    except RequestError as exc:
        log_event(conn, "request.not_understood", None, f"Could not act on '{text}': {exc}", {"text": text, "source": source})
        conn.commit()
        if notifier:
            _notify(notifier, "Cadence didn't catch that", f"'{text}': {exc}", tags=["question"])
        return {"status": "not_understood", "reason": str(exc)}
    return propose(conn, intent, text, source=source, notifier=notifier, public_url=public_url, quality=quality,
                   include_variants=include_variants)


def propose(conn: sqlite3.Connection, intent: Intent, text: str, *, source: str, notifier=None,
            public_url: str | None = None, quality: str, include_variants: bool = False, title: str | None = None
            ) -> dict:
    """Plan an already understood request and, when something is missing, store it pending and send Approve / Reject
    (the part of `submit` after parsing; the release watcher starts here). `title` overrides the notification title."""
    plan = _plan(conn, intent, quality, include_variants)
    if not plan.items:
        msg = f"{intent.label()}: nothing missing ({plan.owned} owned, {len(plan.skipped)} skipped)."
        if notifier:
            _notify(notifier, "Nothing to fetch", msg, tags=["white_check_mark"])
        return {"status": "nothing_to_fetch", "summary": msg}
    summary = _summary(intent, plan)
    rid, approve, reject = store.create(conn, text, source, intent.artist_id, intent.release_id, intent.scope, summary,
                                        [i.tidal_track_id for i in plan.items])
    log_event(conn, "request.created", str(rid), f"Request {rid} ('{text}'): {summary}",
              {"request_id": rid, "source": source, "scope": intent.scope, "items": len(plan.items)})
    conn.commit()
    notified = None
    if notifier:
        base = (public_url or "").rstrip("/")
        actions = [post_action("Approve", f"{base}/requests/{rid}/approve", approve),
                   post_action("Reject", f"{base}/requests/{rid}/reject", reject)]
        notified = _notify(notifier, title or f"Fetch {intent.release or intent.artist}?", summary, actions,
                           tags=["fish"])
    return {"status": "pending", "id": rid, "summary": summary, "items": len(plan.items), "notified": notified}


def _notify(notifier, title: str, message: str, actions=(), tags=()) -> str | None:
    """None when sent, else why not (a notification failure never undoes the request)."""
    try:
        notifier.send(title, message, list(actions), list(tags))
        return None
    except Exception as exc:
        return str(exc)


def execute(conn: sqlite3.Connection, rid: int, run_fetch: Callable[[sqlite3.Connection, list], dict], *,
            notifier=None, quality: str, include_variants: bool = False) -> dict:
    """Fetch an approved request. `run_fetch(conn, items)` does the real run (login, gate, fallbacks, fetch_items with
    execute) and returns fetch_items' result. Only items the owner approved are passed to it."""
    row = store.get(conn, rid)
    if row is None or row["state"] != "approved":
        raise store.Refused(f"request {rid} is not approved" if row else f"no request {rid}")
    store.set_state(conn, rid, "running")
    intent = Intent(row["artist_id"], "", row["scope"], row["release_id"], None)
    approved = store.item_ids(row)
    items = [i for i in _plan(conn, intent, quality, include_variants).items if i.tidal_track_id in approved]
    try:
        res = run_fetch(conn, items)
    except Exception as exc:
        result = {"error": f"{type(exc).__name__}: {exc}"}
        store.set_state(conn, rid, "failed", result)
        log_event(conn, "request.failed", str(rid), f"Request {rid} failed: {result['error']}", result)
        conn.commit()
        if notifier:
            _notify(notifier, "Fetch failed", f"{row['text']}: {result['error']}", tags=["warning"])
        return result
    keys = ("placed", "exists", "conflict", "held_lossy", "no_lossless", "via_fallback", "blocked", "failed",
            "unrecorded", "stopped", "tidal_skipped")
    result = {k: res.get(k) for k in keys if res.get(k) not in (None, 0)}
    result["remaining"] = len(res.get("remaining") or [])
    result["approved"], result["attempted"] = len(approved), len(items)
    state = "done" if not res.get("stopped") and not res.get("failed") and not res.get("tidal_skipped") else "failed"
    store.set_state(conn, rid, state, result)
    log_event(conn, f"request.{state}", str(rid), f"Request {rid} ran: {result}", result)
    conn.commit()
    if notifier:
        parts = [f"{res.get('placed', 0)} placed"] + [f"{res[k]} {k.replace('_', ' ')}" for k in
                                                        ("via_fallback", "no_lossless", "held_lossy", "conflict",
                                                         "blocked", "failed") if res.get(k)]
        if res.get("stopped"):
            parts.append(f"stopped: {res['stopped']}")
        if res.get("tidal_skipped"):  # soulseek-first left misses without asking Tidal
            parts.append(f"Tidal was not asked ({res['tidal_skipped']})")
        _notify(notifier, "Fetch finished" if state == "done" else "Fetch needs a look",
                f"{row['text']}: " + ", ".join(parts), tags=["tada" if state == "done" else "warning"])
    return result
