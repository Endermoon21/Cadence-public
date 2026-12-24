"""The plug-in-first card sync. It keeps track of what's on the card and hands off between the FiiO page and the Mac helper.

Here's how it goes:

1. You plug the card into the Mac. The helper reads its Music folder and calls `card plugged` (with the album list on
   stdin). The albums are stored and the card's session becomes 'waiting', until `wait_until`.
2. The FiiO page shows the card and its albums next to the ticks. "Sync to card" makes the session 'requested' and builds
   the card copy on the server. A good build makes it 'ready'.
3. The helper keeps asking with `card wait`. When it's 'ready' (or the deadline passes while it's still 'waiting'), it
   starts copying and the session becomes 'copying'. While it copies, it sends `card progress` (files and bytes done, and
   the file it's on) every couple of seconds, which the page shows. Its closing `card seen` makes it 'done' or 'failed',
   and `card albums` stores the new list.

Only the ledger gets written here, never a file.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata

UUID = re.compile(r"[A-Za-z0-9-]{1,64}")
MAX_ALBUMS = 20000
MAX_COUNT = 2**62  # the largest figure a progress report may carry (as for albums)
MAX_FILE_NAME = 200
_PROGRESS_COLUMNS = ("progress_done", "progress_total", "progress_bytes", "progress_bytes_total", "progress_file",
                     "progress_at")
WAIT_S = 30 * 60
STALE_S = 3 * 60 * 60  # a session not touched for this long is shown as unplugged
REQUESTED_S = 2 * 60 * 60  # a build that has shown no sign of life this long after "Sync to card" is given up on (poll);
#                            its progress refreshes the clock (touch_requested), so a long first build is not
# The message of a session that ended because its build never finished. It is how `poll` tells that 'failed' (answer `stop`,
# every time it is asked, so a lost reply cannot turn it into a `none` and a copy of the saved ticks) from any other
# 'failed' one. Matched whole; nothing else may write this text (a test checks that).
STOPPED_MESSAGE = "preparing the files on the server never finished"
RESTART_MESSAGE = "The server restarted while the card copy was being prepared. Press Sync to card again."
# Characters allowed in an album folder name: letters, marks, numbers, punctuation, symbols and spaces (NBSP included),
# plus exactly these invisible characters that real names carry: the zero-width joiners that emoji sequences and some
# scripts need, the left-to-right and right-to-left marks, the zero-width space and the soft hyphen. Everything else
# (control characters, line and paragraph separators, surrogates, bidi overrides, embeddings and isolates, the BOM,
# other format characters, private use, unassigned) is not.
_OK_CATEGORIES = frozenset({"L", "M", "N", "P", "S"})
_OK_EXTRA = frozenset({"\u200c", "\u200d", "\u200e", "\u200f", "\u200b", "\u00ad"})  # ZWNJ, ZWJ, LRM, RLM, ZWSP, SHY


class SessionError(ValueError):
    pass


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _safe_to_show(s: str) -> bool:
    """True when every character is in the deliberate allowlist above (spaces other than Zs, e.g. tab, are out)."""
    return all(ch in _OK_EXTRA or unicodedata.category(ch)[0] in _OK_CATEGORIES or unicodedata.category(ch) == "Zs"
               for ch in s)


def _plain_path(raw: str) -> str | None:
    """The NFC Artist/Album path, or None when the folder is not one to show (it is then never touched either)."""
    path = _nfc(raw)
    if not _safe_to_show(path):  # looked at before the strip, so a trailing tab is not quietly dropped
        return None
    path = path.strip().strip("/")
    parts = path.split("/")
    if not path or len(path) > 1024 or ".." in parts or any(not p for p in parts):
        return None
    return path


def parse_albums(text: str, skipped: list | None = None) -> list[dict]:
    """The helper's album list (JSON: [{"path", "files", "bytes", "managed"}, ...]), checked. A folder that is not a plain
    Artist/Album path (an odd character, '..', too long) is left out, never an error for the rest; it is appended to
    `skipped` when that list is given. A list that is not JSON, or an entry that is malformed, is still refused."""
    try:
        data = json.loads(text or "[]")
    except ValueError as exc:
        raise SessionError(f"the album list is not JSON ({exc})") from None
    if not isinstance(data, list) or len(data) > MAX_ALBUMS:
        raise SessionError(f"the album list must be a JSON list of at most {MAX_ALBUMS} albums")
    out = {}
    for a in data:
        if not isinstance(a, dict) or not isinstance(a.get("path"), str):
            raise SessionError("each album needs a path")
        path = _plain_path(a["path"])
        if path is None:
            if skipped is not None:
                skipped.append(a["path"])
            continue
        nums = [a.get("files", 0), a.get("bytes", 0)]
        if not all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 2**62 for n in nums):
            raise SessionError(f"files and bytes must be whole numbers: {path}")
        prev = out.get(path)
        out[path] = {"path": path, "files": nums[0] + (prev["files"] if prev else 0),
                     "bytes": nums[1] + (prev["bytes"] if prev else 0),
                     "managed": int(bool(a.get("managed")) or bool(prev and prev["managed"]))}
    return list(out.values())


def _card(conn, uuid: str, label: str | None = None, capacity: int | None = None) -> None:
    if not UUID.fullmatch(uuid or ""):
        raise SessionError("the card id must be 1-64 letters, digits or dashes")
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES (?, ?, ?, datetime('now')) "
                 "ON CONFLICT(uuid) DO UPDATE SET label=COALESCE(NULLIF(excluded.label, ''), label), "
                 "capacity=COALESCE(NULLIF(excluded.capacity, 0), capacity), last_seen=datetime('now')",
                 (uuid, label or "", capacity or 0))


def store_albums(conn, uuid: str, albums: list[dict]) -> None:
    _card(conn, uuid)
    conn.execute("DELETE FROM card_album WHERE card_uuid = ?", (uuid,))
    conn.executemany("INSERT INTO card_album(card_uuid, path, files, bytes, managed) VALUES (?, ?, ?, ?, ?)",
                     [(uuid, a["path"], a["files"], a["bytes"], a["managed"]) for a in albums])


def plugged(conn, uuid: str, label: str, capacity: int, free: int | None, albums: list[dict],
            wait_s: int = WAIT_S) -> None:
    """The card is in the Mac: store what is on it and wait for the page."""
    if len(label) > 80:
        raise SessionError("the volume name is longer than 80 characters")
    _card(conn, uuid, label, capacity)
    store_albums(conn, uuid, albums)
    conn.execute("INSERT INTO card_session(card_uuid, state, wait_until, message, free, updated_at) "
                 "VALUES (?, 'waiting', datetime('now', ?), NULL, ?, datetime('now')) ON CONFLICT(card_uuid) DO UPDATE "
                 "SET state='waiting', wait_until=excluded.wait_until, message=NULL, free=excluded.free, "
                 "updated_at=datetime('now'), " + ", ".join(f"{c}=NULL" for c in _PROGRESS_COLUMNS),
                 (uuid, f"+{int(wait_s)} seconds", free))
    conn.commit()


def set_state(conn, uuid: str, state: str, message: str | None = None, *, only_from: tuple = (),
              wait_s: int | None = None) -> bool:
    """Move the session on; with only_from, only when it is in one of those states. With wait_s the wait window
    starts again (wait_until = now + wait_s). True when it moved."""
    sql = "UPDATE card_session SET state = ?, message = ?, updated_at = datetime('now')"
    args: list = [state, message]
    if state == "done":  # the final counts stay when the copy really ran (the page says "N files copied"), the file goes
        sql += "".join(f", {c} = CASE WHEN state = 'copying' THEN {c} END" for c in _PROGRESS_COLUMNS[:4])
        sql += ", progress_file = NULL, progress_at = CASE WHEN state = 'copying' THEN progress_at END"
    elif state != "copying":  # any other state: whatever was reported belongs to a copy that is over
        sql += "".join(f", {c} = NULL" for c in _PROGRESS_COLUMNS)
    if wait_s is not None:
        sql += ", wait_until = datetime('now', ?)"
        args.append(f"+{int(wait_s)} seconds")
    sql += " WHERE card_uuid = ?"
    args.append(uuid)
    if only_from:
        sql += f" AND state IN ({','.join('?' * len(only_from))})"
        args += list(only_from)
    moved = conn.execute(sql, args).rowcount > 0
    conn.commit()
    return moved


def _count(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_COUNT:
        raise SessionError(f"{name} must be a whole number between 0 and 2**62")
    return value


def _file_name(raw) -> str:
    """The name of the file in hand, safe to show: control, format, separator and surrogate characters are dropped (a
    newline cannot split a line, nothing can hide text). Over MAX_FILE_NAME characters the front is cut and an ellipsis
    put there, so the end, which is the file's own name, stays."""
    name = _nfc(str(raw or ""))
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C" and unicodedata.category(ch) not in
                   ("Zl", "Zp"))
    return name if len(name) <= MAX_FILE_NAME else "\u2026" + name[-(MAX_FILE_NAME - 1):]


def progress(conn, uuid: str, done: int, total: int, bytes_done: int, bytes_total: int, current_file: str = "") -> bool:
    """A report from the helper's copy: `done` of `total` files, `bytes_done` of `bytes_total`, `current_file` in hand.
    Taken only while the session is 'copying' (a 'ready' one moves to 'copying' first); in any other state, or with no
    session, nothing is stored and False is returned. The figures must be whole numbers (else SessionError) and are made
    to fit: done <= total, bytes_done <= bytes_total. updated_at moves too, so a long copy is not taken for a stale
    session."""
    nums = [_count(n, v) for n, v in (("done", done), ("total", total), ("bytes", bytes_done),
                                      ("bytes-total", bytes_total))]
    done, total, bytes_done, bytes_total = min(nums[0], nums[1]), nums[1], min(nums[2], nums[3]), nums[3]
    set_state(conn, uuid, "copying", "copying to the card", only_from=("ready",))
    moved = conn.execute("UPDATE card_session SET progress_done = ?, progress_total = ?, progress_bytes = ?, "
                         "progress_bytes_total = ?, progress_file = ?, progress_at = datetime('now'), "
                         "updated_at = datetime('now') WHERE card_uuid = ? AND state = 'copying'",
                         (done, total, bytes_done, bytes_total, _file_name(current_file), uuid)).rowcount > 0
    conn.commit()
    return moved


def touch_requested(conn, uuid: str) -> bool:
    """The build for this card is still making progress: restart the clock `poll` gives up on (updated_at), and only while
    the session is 'requested'. Nothing else changes. True when it moved."""
    moved = conn.execute("UPDATE card_session SET updated_at = datetime('now') WHERE card_uuid = ? AND state = 'requested'",
                         (uuid,)).rowcount > 0
    conn.commit()
    return moved


def reset_requested(conn, wait_s: int = WAIT_S) -> int:
    """At serve start: a build that was running died with the old server, so every 'requested' session goes back to
    'waiting' (a fresh wait window, a plain message) and the owner presses Sync to card again. Returns how many."""
    rows = conn.execute("SELECT card_uuid FROM card_session WHERE state = 'requested'").fetchall()
    n = sum(set_state(conn, r["card_uuid"], "waiting", RESTART_MESSAGE, only_from=("requested",), wait_s=wait_s)
            for r in rows)
    return n


def poll(conn, uuid: str) -> str:
    """One look for `card wait`: 'go' (the copy can start; the session is now 'copying'), 'timeout' (no answer from
    the page in time: the saved picks are copied), 'wait', 'stop' (a build after "Sync to card" never finished: the
    session is now 'failed' and the helper must do nothing, not copy the stale ticks; it is answered again every time,
    until the card is plugged in again, in case the reply was lost) or 'none' (no session, or one already over: the old
    behaviour, copy now)."""
    row = conn.execute("SELECT state, message, wait_until <= datetime('now') AS late, "
                       "updated_at <= datetime('now', ?) AS overdue FROM card_session WHERE card_uuid = ?",
                       (f"-{REQUESTED_S} seconds", uuid)).fetchone()
    if row is None:
        return "none"
    if row["state"] == "requested" and row["overdue"]:  # the build thread is gone (or hung): do not wait for it forever
        set_state(conn, uuid, "failed", STOPPED_MESSAGE, only_from=("requested",))
        return "stop"
    if row["state"] == "failed" and row["message"] == STOPPED_MESSAGE:  # asked again (the reply may have been lost)
        return "stop"
    if row["state"] == "ready":
        set_state(conn, uuid, "copying", "copying to the card", only_from=("ready",))
        return "go"
    if row["state"] == "waiting" and row["late"]:
        set_state(conn, uuid, "copying", "no answer from the page in time: copying the saved picks",
                  only_from=("waiting",))
        return "timeout"
    if row["state"] in ("failed", "gone", "done", "copying"):
        return "none"
    return "wait"  # waiting, or requested (the build is running)


def current(conn) -> dict | None:
    """The card most recently plugged in, its session and its albums, for the page; None when none ever was."""
    row = conn.execute(
        "SELECT s.card_uuid AS uuid, s.state, s.message, s.free, c.label, c.capacity, "
        "CAST(MAX(0, strftime('%s', s.wait_until) - strftime('%s', 'now')) AS INTEGER) AS wait_left, "
        "CAST(strftime('%s', 'now') - strftime('%s', s.updated_at) AS INTEGER) AS age, "
        "s.progress_done, s.progress_total, s.progress_bytes, s.progress_bytes_total, s.progress_file, "
        "CAST(strftime('%s', 'now') - strftime('%s', s.progress_at) AS INTEGER) AS progress_age "
        "FROM card_session s JOIN card c ON c.uuid = s.card_uuid ORDER BY s.updated_at DESC LIMIT 1").fetchone()
    if row is None:
        return None
    out = dict(row)
    p = {k: out.pop(k) for k in ("progress_done", "progress_total", "progress_bytes", "progress_bytes_total",
                                 "progress_file", "progress_age")}
    if out["state"] in ("waiting", "requested", "ready", "copying") and out["age"] > STALE_S:
        out["state"] = "gone"
    out["plugged"] = out["state"] in ("waiting", "requested", "ready", "copying")
    # how far the copy is: while it runs, and the final count once it is done; null when nothing was reported
    out["progress"] = ({"done": p["progress_done"], "total": p["progress_total"], "bytes": p["progress_bytes"],
                        "bytes_total": p["progress_bytes_total"], "file": p["progress_file"] or "",
                        "age_s": max(0, p["progress_age"] or 0)}
                       if p["progress_done"] is not None and out["state"] in ("copying", "done") else None)
    out["albums"] = {r["path"]: {"bytes": r["bytes"], "files": r["files"], "managed": bool(r["managed"])}
                     for r in conn.execute("SELECT path, files, bytes, managed FROM card_album WHERE card_uuid = ? "
                                           "ORDER BY path", (out["uuid"],))}
    return out


def waiting_card(conn) -> str | None:
    """The card that is plugged in and waiting for "Sync to card" (or whose last request failed before copying)."""
    c = current(conn)
    if c and c["plugged"] and c["state"] == "waiting":
        return c["uuid"]
    return None


def library_matches(conn, card: dict | None) -> list[str]:
    """Albums on the card that are also library albums (by folder), for "Keep what's on the card"."""
    if not card:
        return []
    from cadence.card.picks import albums
    keys = {_nfc(a.key): a.key for a in albums(conn)}
    return [keys[p] for p in card["albums"] if p in keys]
