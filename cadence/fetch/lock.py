"""One downloader at a time per ledger.

A scheduled `fetch` or `upgrade`, an approved request on `serve`'s worker and a manual grab all download and place
files. Placement is already safe against a race (it never overwrites), but two at once would fetch the same track
twice and each would have its own Tidal rate gate. So each takes an exclusive lock on a file beside the ledger
(`<db>.fetch.lock`, flock: released by the OS if the process dies). The CLI's `fetch` gives up at once when it is
held (cron simply tries again next time); the server's worker and `grab` wait for it.
"""
from __future__ import annotations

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
def held(conn: sqlite3.Connection, *, wait: bool, on_wait=None, poll: float = 5.0):
    """Hold the fetch lock for the block. wait=False raises Busy when another process holds it; wait=True polls,
    calling on_wait() once."""
    path = path_for(conn)
    if path is None or fcntl is None:
        yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
    try:
        told = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
            os.write(fd, f"{os.getpid()}\n".encode())
        except OSError:
            pass
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock
