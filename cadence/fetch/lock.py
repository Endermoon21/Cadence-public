r"""One downloader at a time per ledger.

A scheduled `fetch` or `upgrade`, an approved request on `serve`'s worker and a manual grab all download and place files.
Placement is already safe against a race (it never overwrites). But two at once would fetch the same track twice, and each
would have its own Tidal rate gate.

So each one takes an exclusive lock on a file beside the ledger (`<db>.fetch.lock`, flock: the OS releases it if the
process dies). The CLI's `fetch` gives up straight away when it's held (cron just tries again next time). The server's
worker and `grab` wait for it.

The lock file also says who's holding it, as one JSON line:
{"pid": N, "artists": [artist ids] | null, "since": unix seconds}

`artists` are the artists the holder will place files for. null (the default) means unknown, which blocks everything. The
server's delete / undo use this (`holder`) to go ahead while a download for a DIFFERENT artist is running. The older format
was just "PID\n". It still gets read, as an unknown set of artists.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager

try:
    import fcntl
except ImportError:  # pragma: no cover - not on Unraid or macOS
    fcntl = None


class Busy(Exception):
    pass


def path_for(conn: sqlite3.Connection) -> str | None:
    """The lock file beside the ledger, or None for an in-memory ledger (nothing to share)."""
    row = conn.execute("PRAGMA database_list").fetchone()
    db_file = row[2] if row else ""
    return f"{db_file}.fetch.lock" if db_file else None


@contextmanager
def held(conn: sqlite3.Connection, *, wait: bool, on_wait=None, poll: float = 5.0, artists=None):
    """Hold the fetch lock for the block. wait=False raises Busy when another process holds it; wait=True polls,
    calling on_wait() once. `artists`: the artist ids the holder will place files for (published in the lock file for
    `holder`); None = unknown, which blocks everything (what every caller that does not pass it means)."""
    path = path_for(conn)
    if path is None or fcntl is None:
        yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
    ours = False
    try:
        told = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                ours = True
                break
            except BlockingIOError:
                if not wait:
                    raise Busy("another fetch, upgrade or grab is running on this ledger") from None
                if on_wait and not told:
                    on_wait()
                    told = True
                time.sleep(poll)
        try:
            os.ftruncate(fd, 0)
            info = {"pid": os.getpid(), "artists": None if artists is None else sorted({int(a) for a in artists}),
                    "since": int(time.time())}
            os.write(fd, (json.dumps(info) + "\n").encode())
        except (OSError, TypeError, ValueError):
            pass  # unreadable info reads as "unknown": it only blocks more
        yield
    finally:
        if ours:
            try:
                os.ftruncate(fd, 0)  # still ours: no stale "artists" is left for the next reader to trust
            except OSError:
                pass
        os.close(fd)  # closing the descriptor releases the lock


def _parse(text: str) -> dict:
    """The lock file's content as {pid, artists (set | None), since}; anything unreadable, empty or in the old "PID" format
    gives artists None (unknown)."""
    info = {"pid": None, "artists": None, "since": None}
    text = text.strip()
    if not text:
        return info
    try:
        data = json.loads(text)
    except ValueError:
        return info
    if isinstance(data, int) and not isinstance(data, bool):  # the old format: just the PID
        info["pid"] = data
    elif isinstance(data, dict):
        pid, since, ids = data.get("pid"), data.get("since"), data.get("artists")
        info["pid"] = pid if type(pid) is int else None
        info["since"] = since if type(since) in (int, float) else None
        if isinstance(ids, list) and all(type(a) is int for a in ids):
            info["artists"] = set(ids)
    return info


def holder(conn: sqlite3.Connection) -> dict | None:
    """None when nobody holds the fetch lock (probed with a non-blocking flock on a separate descriptor, released at once),
    else {pid, artists (set of artist ids | None = unknown), since}. In-memory ledger or no fcntl: nothing is shared, so
    None. The probe itself holds the lock for a moment: a caller that asks `held(wait=False)` right then is told Busy."""
    path = path_for(conn)
    if path is None or fcntl is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None  # no lock file: never taken
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                text = os.read(fd, 4096).decode("utf-8", "replace")
            except OSError:
                text = ""
            return _parse(text)
        return None  # it was free; closing the descriptor below releases the probe
    finally:
        os.close(fd)
