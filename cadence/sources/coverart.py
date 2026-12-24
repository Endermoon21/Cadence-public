"""A read-only Cover Art Archive client (stdlib only) for the front cover of a MusicBrainz release group.

`https://coverartarchive.org/release-group/<mbid>/front-500` answers with a redirect to the image itself (hosted at
archive.org) when any release of the group has a front picture, and 404 when none has.

The archive asks for no key and publishes no hard limit. This client still keeps to one request every `interval` seconds and
names the program in its User-Agent (no personal address is sent). The opener, sleep and clock can be injected, so tests
never touch the network. What comes back is untrusted: it's only accepted if it starts like a JPEG or a PNG and is at most
MAX_BYTES.
"""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from cadence.sources.musicbrainz import USER_AGENT

BASE_URL = "https://coverartarchive.org"
SIZES = (250, 500, 1200)
MAX_BYTES = 6 * 1024 ** 2
TIMEOUT = 30
INTERVAL = 1.0
TRANSIENT = (429, 500, 502, 503, 504)
RETRIES = 2
_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def image_kind(data: bytes) -> str | None:
    """'jpg' or 'png' by the file's first bytes, else None."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


class CoverArt:
    def __init__(self, *, opener: Callable | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, interval: float = INTERVAL):
        self._opener = opener or urllib.request.urlopen
        self._sleep, self._clock, self.interval = sleep, clock, interval
        self._last: float | None = None
        self.requests = 0

    def _pace(self) -> None:
        if self._last is not None:
            wait = self._last + self.interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def front(self, group_mbid: str, size: int = 500) -> bytes | None:
        """The front cover of a release group as JPEG/PNG bytes, or None when the archive has none (404) or sent something
        that is not a picture or is too big. Raises urllib.error.URLError / HTTPError when the archive could not be asked
        (a later run asks again)."""
        if not _MBID.fullmatch(group_mbid or ""):
            raise ValueError("not a MusicBrainz release group id")
        if size not in SIZES:
            raise ValueError(f"size must be one of {SIZES}")
        req = urllib.request.Request(f"{BASE_URL}/release-group/{group_mbid}/front-{size}",
                                     headers={"User-Agent": USER_AGENT})
        for attempt in range(RETRIES + 1):
            self._pace()
            self.requests += 1
            try:
                resp = self._opener(req, timeout=TIMEOUT)
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code not in TRANSIENT or attempt == RETRIES:
                    raise
                self._sleep(2.0 * (attempt + 1))
        try:
            data = resp.read(MAX_BYTES + 1)
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()
        return data if len(data) <= MAX_BYTES and image_kind(data) else None
