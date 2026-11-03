"""One downloader at a time per ledger: the CLI's fetch gives up at once, the server's worker waits."""
import fcntl
import os
import threading
import time

import pytest

from cadence.fetch import lock
from cadence.ledger import db


def test_lock_is_exclusive_across_descriptors_and_released_after(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    path = lock.path_for(conn)
    assert path == f"{tmp_path / 'c.db'}.fetch.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)  # another process (an open file description of its own) holds it
    with pytest.raises(lock.Busy):
        with lock.held(conn, wait=False):
            pass
    waited, got = [], []

    def worker():
        with lock.held(db.connect(tmp_path / "c.db"), wait=True, on_wait=lambda: waited.append(1), poll=0.01):
            got.append(1)
    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.1)
    assert waited == [1] and not got
    os.close(fd)
    t.join(2)
    assert got == [1]
    with lock.held(conn, wait=False):
        pass


def test_an_in_memory_ledger_needs_no_lock():
    conn = db.connect(":memory:")
    assert lock.path_for(conn) is None
    with lock.held(conn, wait=False):
        pass


def test_cli_fetch_execute_exits_busy_while_locked(tmp_path, monkeypatch, capsys):
    from cadence import cli
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    monkeypatch.setenv("CADENCE_LIBRARY", str(tmp_path / "lib"))
    monkeypatch.setenv("CADENCE_STAGING", str(tmp_path / "st"))
    (tmp_path / "lib").mkdir()
    (tmp_path / "st").mkdir()
    assert cli.main(["init"]) == 0
    fd = os.open(f"{tmp_path / 'c.db'}.fetch.lock", os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert cli.main(["fetch", "--execute"]) == cli.EXIT_BUSY
        assert "another fetch" in capsys.readouterr().err
    finally:
        os.close(fd)
