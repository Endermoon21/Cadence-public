"""Cooperative cancellation for downloads.

A `cancel` argument is any object with `is_set()` (a `threading.Event`). None means "never cancelled" and changes nothing.

The download code checks it at safe points: before a search or a download, at every poll, and between the tracks of an
album. It cleans up what it started and raises `Cancelled`.

A `Cancelled` isn't a failure. Nothing records it as one, and it must not be retried, backed off or counted against the
ledger. Tracks that finished before the cancel (placed in the library and recorded) stay. `Cancelled.result` has the
counts so far, when whoever raised it had them.
"""
from __future__ import annotations

import time

SLICE_S = 0.25  # the longest a sleep goes on without looking at the flag again (when it cannot be waited on)


class Cancelled(Exception):
    """The owner cancelled the download. `result`: the counts of what was done before it (like the normal return value
    of the function that raised it), or None."""

    def __init__(self, message: str = "cancelled", result: dict | None = None):
        super().__init__(message)
        self.result = result


def is_cancelled(cancel) -> bool:
    return cancel is not None and bool(cancel.is_set())


def check(cancel) -> None:
    """Raise Cancelled when `cancel` is set."""
    if is_cancelled(cancel):
        raise Cancelled()


def nap(cancel, seconds: float, sleep=time.sleep) -> None:
    """Sleep `seconds`, but wake early when `cancel` is set (the caller checks it after). Without `cancel` this is just
    `sleep(seconds)`. An Event-like with `wait` is waited on (it returns the moment the flag is set) unless `sleep` is not
    the real `time.sleep` (a test clock), in which case the sleep goes in short slices through `sleep`, so a fake clock still
    moves and the flag is looked at every SLICE_S."""
    if cancel is None:
        sleep(seconds)
    elif hasattr(cancel, "wait") and sleep is time.sleep:
        cancel.wait(seconds)
    else:
        left = seconds
        while left > 0 and not cancel.is_set():
            step = min(SLICE_S, left)
            sleep(step)
            left -= step
