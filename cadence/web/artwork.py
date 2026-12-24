"""Real album art for the web UI: a ~320 px baseline JPEG per release, with a pixel sprite as the fallback.

It looks in two places, in this order. First, Tidal's image CDN, when the ledger holds the release's image uuid (that's the
exact art). Second, art from the files you own for that release (cover.jpg and friends in an album folder, or a picture
embedded in a file). Local art is only taken from a folder that holds at least half of the release's own files (at least one
when the track count is unknown). That way a flat folder with several albums never lends one release another album's cover.

The web container only ever reads the library and the ledger. The library mount MUST be `:ro` (the web launch command isn't
in this repo's deploy scripts, so nothing here can enforce it). The ledger is opened read-only. Everything the container
writes lives in one cache folder (`CADENCE_COVERS`, default `covers` beside the ledger), as small files:
  <id>.jpg       the image. <id>.src says where it came from (`tidal:<uuid>` or `local`). A cached local image is
                 replaced by the exact art once the release has a uuid and the CDN has it.
  <id>.miss      the CDN had no art. Line 1 is the uuid it was asked for, line 2 the seconds it won't be asked again
                 (24 h for 404/403/410, 5 min for anything else: timeouts, 5xx, a bad body). A different uuid in the
                 ledger makes it stale.
  remote/        pictures of albums and artists that aren't in the ledger yet (`remote_art`, for the Add page)
  <id>.nolocal   the files you own gave no art. Local art isn't looked for again for 10 min.
Missing art is never cached longer than that, so adding files or a cover uuid makes art show up.

A page of 100 tiles must not stall the server, so load is controlled like this:

- One lock puts CDN requests in a line, with at least 0.3 s between them (monotonic clock).
- Up to 8 requests can queue for the lock (10 s each). A ninth, or one whose turn doesn't come in time, gets BUSY, which
  the route answers with 503 + Retry-After instead of tying up a worker thread.
- Local extraction (mutagen + ffmpeg) is limited to 3 at a time, waiting 1.5 s.
- A CDN body is read for at most 20 s.

All I/O is injected (http, clocks, sleep, ffmpeg runner), so tests need no network.
"""
from __future__ import annotations

import functools
import hashlib
import itertools
import logging
import math
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import zlib
from collections import Counter
from pathlib import Path

import mutagen

from cadence.card.fiio import _COVER_NAMES, _embedded_art, _inside, card_cover

log = logging.getLogger("cadence.web")

ART_PX = 320
CDN_URL = "https://resources.tidal.com/images/{}/320x320.jpg"
USER_AGENT = "Cadence/0.1 (personal use)"
MAX_CDN_BYTES = 2 * 1024 ** 2
MAX_IMAGE_BYTES = 8 * 1024 ** 2     # a folder or embedded picture bigger than this is not decoded for a thumbnail
MISS_DEFINITIVE_S = 24 * 3600       # the CDN said 404 / 403 / 410
MISS_SOFT_S = 5 * 60                # anything else: a timeout, a 5xx, a bad body
DEFINITIVE = (403, 404, 410)
NOLOCAL_S = 10 * 60
CDN_GAP_S = 0.3                     # between two uncached CDN requests, process-wide
CDN_DEADLINE_S = 20                 # the whole body of one CDN request, on top of the per-read timeout
BUSY_WAIT_S = 1.5                   # how long a request waits for a local-art slot before giving up
CDN_WAIT_S = 10                     # how long a queued request waits for its CDN turn
MAX_CDN_WAITERS = 8                 # requests allowed to queue for the CDN at once; more get BUSY immediately
MAX_FOLDERS = 8                     # how many album folders / files one release tries before giving up on local art
MAX_FILES = 25
MAX_OWNED_PATHS = 400
JPEG_MAGIC = b"\xff\xd8\xff"
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_run = functools.partial(subprocess.run, timeout=30)
_WARNED = False


class _Busy:
    def __repr__(self) -> str:
        return "BUSY"


BUSY = _Busy()                      # release_art's answer when the server is busy: not "no art", try again soon


class Pacer:
    """One lock and a minimum gap between uncached CDN requests, so a page of tiles cannot hammer the CDN. The gap
    uses a monotonic clock, and no wait is ever longer than the gap, so a clock step cannot hold the lock for long."""

    def __init__(self, gap: float = CDN_GAP_S, mono=time.monotonic):
        self.gap, self.mono = gap, mono
        self.lock = threading.Lock()
        self.waiters = threading.BoundedSemaphore(MAX_CDN_WAITERS)  # the queue for `lock`, so a burst cannot fill the pool
        self.last: float | None = None

    def wait(self, sleep) -> None:
        """Call with the lock held, just before a request."""
        if self.last is not None and (left := self.gap - (self.mono() - self.last)) > 0:
            sleep(min(left, self.gap))

    def done(self) -> None:
        self.last = self.mono()


PACER = Pacer()
LOCAL_SLOTS = threading.BoundedSemaphore(3)


def covers_dir_default(db_path) -> Path:
    return Path(os.environ.get("CADENCE_COVERS") or Path(db_path).parent / "covers")


def check_writable(covers_dir: Path) -> bool:
    """Warn (never fail) when the cache directory, or the nearest existing parent it would be made in, is not writable."""
    probe = covers_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    ok = probe.is_dir() and os.access(probe, os.W_OK | os.X_OK)
    if not ok:
        log.warning("the covers cache %s is not writable: album art is served but not cached, and every tile "
                    "will be fetched again", covers_dir)
    return ok


# ---- the cache ----

def cached(covers_dir: Path, release_id: int) -> bytes | None:
    """The cached JPEG for a release, if any (anything that is not a JPEG is ignored). No lock, no ledger."""
    try:
        data = (covers_dir / f"{release_id}.jpg").read_bytes()
    except OSError:
        return None
    return data if data.startswith(JPEG_MAGIC) else None


def _lines(covers_dir: Path, name: str) -> list[str]:
    try:
        return (covers_dir / name).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return []


def _young(covers_dir: Path, name: str, ttl: float, now) -> bool:
    try:
        return now() - (covers_dir / name).stat().st_mtime < ttl
    except OSError:
        return False


def _fresh_miss(covers_dir: Path, release_id: int, uuid: str, now) -> bool:
    """A CDN miss for this very uuid that has not run out."""
    lines = _lines(covers_dir, f"{release_id}.miss")
    try:
        return len(lines) >= 2 and lines[0] == uuid and _young(covers_dir, f"{release_id}.miss", float(lines[1]), now)
    except ValueError:
        return False


def _hit(covers_dir: Path, release_id: int, uuid: str | None, now) -> bytes | None:
    """The cached image, unless the exact Tidal art can be tried now and the cached one is not it."""
    data = cached(covers_dir, release_id)
    if data is None:
        return None
    if uuid and _lines(covers_dir, f"{release_id}.src")[:1] != [f"tidal:{uuid}"] \
            and not _fresh_miss(covers_dir, release_id, uuid, now):
        return None
    return data


def _put(covers_dir: Path, name: str, data: bytes) -> None:
    """Write covers_dir/name atomically (temp file in the same directory, then rename). A cache that cannot be
    written is only a cache: the caller still has the bytes. The first failure is logged."""
    global _WARNED
    tmp = None
    try:
        if not covers_dir.is_dir():
            covers_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(covers_dir, 0o755)           # mkdir's mode argument is cut by the umask
        fd, tmp = tempfile.mkstemp(dir=covers_dir, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, covers_dir / name)
    except OSError as exc:
        if not _WARNED:
            _WARNED = True
            log.warning("cannot write the covers cache %s (%s); art is served but not cached", covers_dir, exc)
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ---- local art ----

def _is_image(data: bytes) -> bool:
    return data[:3] == JPEG_MAGIC or data[:4] == b"\x89PNG" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def _owned_paths(conn: sqlite3.Connection, release_id: int) -> list[str]:
    """Library paths (relative) of the files linked to a recording on this release, or to any recording of the same
    cluster, so it reads the same as the UI's 'owned'."""
    cids = [r[0] for r in conn.execute(
        "SELECT DISTINCT COALESCE(r.canon_id, r.id) FROM track t JOIN recording r ON r.id = t.recording_id "
        "WHERE t.release_id = ?", (release_id,))]
    paths: set[str] = set()
    for i in range(0, len(cids), 400):
        chunk = cids[i:i + 400]
        marks = ",".join("?" * len(chunk))
        ids = sorted({r[0] for r in conn.execute(f"SELECT id FROM recording WHERE canon_id IN ({marks})", chunk)}
                     | set(chunk))
        for j in range(0, len(ids), 400):
            part = ids[j:j + 400]
            paths |= {r[0] for r in conn.execute(
                f"SELECT path FROM file WHERE recording_id IN ({','.join('?' * len(part))})", part)}
    return sorted(paths)


def _safe(root: Path, real_root: Path, rel: str) -> Path | None:
    """The real path of root/rel when it stays inside the library after symlinks are resolved, else None."""
    p = _inside(root, rel)
    if p is None:
        return None
    try:
        real = p.resolve()
    except (OSError, RuntimeError):
        return None
    return real if real.is_relative_to(real_root) else None


def _folder_picture(folder: Path, real_root: Path) -> bytes | None:
    """Like fiio._folder_art, but a picture that is a symlink out of the library, is too big or is not an image is
    never used."""
    try:
        names = {p.name.lower(): p for p in folder.iterdir()}
    except OSError:
        return None
    for stem in _COVER_NAMES:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            p = names.get(stem + ext)
            if p is None:
                continue
            try:
                real = p.resolve()
                if real.is_relative_to(real_root) and real.is_file() and real.stat().st_size <= MAX_IMAGE_BYTES:
                    data = real.read_bytes()
                    if _is_image(data):
                        return data
            except (OSError, RuntimeError):
                continue
    return None


def _embedded(path: Path) -> bytes | None:
    try:
        data = _embedded_art(mutagen.File(path))
    except Exception:                             # an unreadable or odd file is just a file without art
        return None
    return data if data and len(data) <= MAX_IMAGE_BYTES and _is_image(data) else None


def _local_files(conn, release_id: int, library: Path, num_tracks: int | None):
    """(folders, files, real library root, whether the release has any owned files). Only folders holding at least
    half of the release's own files qualify (one file when the track count is unknown), biggest first."""
    try:
        real_root = library.resolve()
    except (OSError, RuntimeError):
        return [], [], None, False
    paths = _owned_paths(conn, release_id)[:MAX_OWNED_PATHS]
    files = [p for rel in paths if (p := _safe(library, real_root, rel)) is not None]
    need = max(1, math.ceil(num_tracks / 2)) if num_tracks else 1
    folders = [f for f, n in Counter(p.parent for p in files).most_common() if n >= need][:MAX_FOLDERS]
    return folders, [p for p in files if p.parent in folders], real_root, bool(paths)


def _local_art(folders, files, real_root, ffmpeg: str, run) -> bytes | None:
    pictures = (_folder_picture(f, real_root) for f in folders)
    embedded = (_embedded(p) for p in sorted(files, key=lambda p: (folders.index(p.parent), str(p)))[:MAX_FILES])
    for data in itertools.chain(pictures, embedded):   # lazily: stop at the first picture ffmpeg accepts
        if data:
            try:
                return card_cover(data, ART_PX, ffmpeg, run)
            except (subprocess.SubprocessError, OSError):
                continue                          # not a picture ffmpeg can read: try the next one
    return None


# ---- Tidal's image CDN ----

def _cdn_art(uuid: str, http, mono) -> tuple[bytes | None, bool]:
    """(the CDN's 320 px JPEG or None, whether a None is definitive: 404 / 403 / 410). The URL is built from the
    validated uuid alone; anything but a clean 200 with a small JPEG body read within CDN_DEADLINE_S is a miss."""
    if not _UUID.fullmatch(uuid):
        return None, True
    deadline = mono() + CDN_DEADLINE_S
    url = CDN_URL.format(uuid.replace("-", "/"))
    r = http.get(url, headers={"User-Agent": USER_AGENT}, timeout=(5, 15), allow_redirects=False, stream=True)
    try:
        if r.status_code != 200:
            return None, r.status_code in DEFINITIVE
        body = bytearray()
        for chunk in r.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_CDN_BYTES or mono() > deadline:
                return None, False
        return (bytes(body), False) if body.startswith(JPEG_MAGIC) else (None, False)
    finally:
        r.close()


def _cdn_stage(covers_dir, release_id, uuid, http, now, sleep, pacer, busy_wait):
    """Art from the CDN, None for a miss (already recorded), or BUSY when the queue for the CDN turn is full or the
    turn did not come in time."""
    if not pacer.waiters.acquire(blocking=False):
        return BUSY
    try:
        if not pacer.lock.acquire(timeout=busy_wait):
            return BUSY
        try:
            if _lines(covers_dir, f"{release_id}.src")[:1] == [f"tidal:{uuid}"] and (hit := cached(covers_dir, release_id)):
                return hit                        # another request settled it while this one waited its turn
            if _fresh_miss(covers_dir, release_id, uuid, now):
                return None
            pacer.wait(sleep)
            try:
                data, definitive = _cdn_art(uuid, http, pacer.mono)
            except Exception:                     # network error, timeout, a broken body
                data, definitive = None, False
            finally:
                pacer.done()
        finally:
            pacer.lock.release()
    finally:
        pacer.waiters.release()
    if data is None:
        _put(covers_dir, f"{release_id}.miss", f"{uuid}\n{MISS_DEFINITIVE_S if definitive else MISS_SOFT_S}\n".encode())
    return data


def release_art(conn: sqlite3.Connection | None, release_id: int, *, library: Path | None, covers_dir: Path,
                ffmpeg: str | None, http, now=time.time, sleep=time.sleep, run=_run, pacer: Pacer | None = None,
                local_slots=None, busy_wait: float | None = None):
    """~320 px baseline JPEG for a release, None when there is no art (the page keeps its sprite), or BUSY. `now` is
    the wall clock in seconds (miss and marker ages); `sleep` waits out the CDN gap, whose clock is the pacer's.
    Without a ledger only the cache can answer."""
    cdn_wait = CDN_WAIT_S if busy_wait is None else busy_wait
    busy_wait = BUSY_WAIT_S if busy_wait is None else busy_wait
    if conn is None:
        return cached(covers_dir, release_id)
    try:
        row = conn.execute("SELECT cover, num_tracks FROM release WHERE id = ?", (release_id,)).fetchone()
    except sqlite3.OperationalError:              # a ledger not yet migrated to v15 has no cover column
        row = conn.execute("SELECT NULL, num_tracks FROM release WHERE id = ?", (release_id,)).fetchone()
    if row is None:
        return None
    uuid = row[0] if isinstance(row[0], str) and _UUID.fullmatch(row[0]) else None
    if (hit := _hit(covers_dir, release_id, uuid, now)) is not None:
        return hit
    nolocal = _young(covers_dir, f"{release_id}.nolocal", NOLOCAL_S, now)
    if uuid is None and nolocal:
        return None
    art, src = None, None
    if uuid and not _fresh_miss(covers_dir, release_id, uuid, now):
        art = _cdn_stage(covers_dir, release_id, uuid, http, now, sleep, pacer or PACER, cdn_wait)
        if art is BUSY:
            return BUSY
        src = f"tidal:{uuid}"
    if art is None and library and ffmpeg and not nolocal:
        folders, files, real_root, owned = _local_files(conn, release_id, Path(library), row[1])
        if folders:
            slots = local_slots or LOCAL_SLOTS
            if not slots.acquire(timeout=busy_wait):
                return BUSY
            try:
                art, src = _local_art(folders, files, real_root, ffmpeg, run), "local"
            finally:
                slots.release()
        if art is None and owned:
            _put(covers_dir, f"{release_id}.nolocal", b"")
    if art is not None:
        _put(covers_dir, f"{release_id}.jpg", art)
        _put(covers_dir, f"{release_id}.src", (src + "\n").encode())
        if src != "local":
            try:
                (covers_dir / f"{release_id}.miss").unlink()
            except OSError:
                pass
    return art


# ---- pictures of music that is not in the ledger yet (the Add page) ----

# kind -> (address, the hosts its redirects may lead to). The browser only ever names a kind and an id of a fixed shape
# (catalog/suggest.py `picture`), so it can never make this server ask for anything else.
_ID = _UUID.pattern
REMOTE = {
    "t": (_ID, lambda i: CDN_URL.format(i.replace("-", "/")), ()),
    "g": (_ID, lambda i: f"https://coverartarchive.org/release-group/{i}/front-250", ("archive.org",)),
    "m": (_ID, lambda i: f"https://coverartarchive.org/release/{i}/front-250", ("archive.org",)),
    "y": (r"[A-Za-z0-9_-]{16,250}", lambda i: f"https://lh3.googleusercontent.com/{i}=w320-h320-l90-rj", ()),
    "z": (r"[A-Za-z0-9_-]{16,250}", lambda i: f"https://yt3.googleusercontent.com/{i}=w320-h320-l90-rj", ()),
}
REMOTE_MAX = 3000                   # pictures kept; past that the ones not written for longest go
MAX_HOPS = 4
REMOTE_SLOTS = threading.BoundedSemaphore(4)


def _allowed(url: str, hosts: tuple[str, ...]) -> bool:
    from urllib.parse import urlsplit
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and u.port in (None, 443) and any(host == h or host.endswith("." + h) for h in hosts)


def _remote_get(url: str, hosts: tuple[str, ...], http, mono) -> tuple[bytes | None, bool]:
    """(a small JPEG or None, whether a None is definitive), following redirects by hand and only to `hosts`."""
    deadline = mono() + CDN_DEADLINE_S
    for _ in range(MAX_HOPS):
        r = http.get(url, headers={"User-Agent": USER_AGENT}, timeout=(5, 15), allow_redirects=False, stream=True)
        try:
            if r.status_code in (301, 302, 303, 307, 308):
                url = str(r.headers.get("Location") or "")
                url = "https" + url[4:] if url.startswith("http:") else url
                if not _allowed(url, hosts):
                    return None, False
                continue
            if r.status_code != 200:
                return None, r.status_code in DEFINITIVE
            body = bytearray()
            for chunk in r.iter_content(64 * 1024):
                body += chunk
                if len(body) > MAX_CDN_BYTES or mono() > deadline:
                    return None, False
            return (bytes(body), False) if body.startswith(JPEG_MAGIC) else (None, False)
        finally:
            r.close()
    return None, False


def _prune(folder: Path, keep: int) -> None:
    try:
        files = [(p.stat().st_mtime, p) for p in folder.iterdir()]
    except OSError:
        return
    if len(files) > keep:
        for _, p in sorted(files, key=lambda f: f[0])[:len(files) - keep * 9 // 10]:
            try:
                p.unlink()
            except OSError:
                pass


def remote_art(kind: str, ref: str, *, covers_dir: Path, http, now=time.time, sleep=time.sleep, pacer: Pacer | None = None,
               slots=None, busy_wait: float = CDN_WAIT_S, mono=time.monotonic):
    """A ~250-320 px JPEG of an album or artist Cadence does not have, None when there is none, or BUSY. Kept in
    covers_dir/remote. Tidal's CDN keeps its one-at-a-time queue; the others share REMOTE_SLOTS."""
    shape, address, hosts = REMOTE.get(kind, (None, None, ()))
    if shape is None or not re.fullmatch(shape, ref):
        return None
    folder = covers_dir / "remote"
    name = f"{kind}-{ref if len(ref) < 100 else hashlib.sha1(ref.encode()).hexdigest()}"
    try:
        data = (folder / f"{name}.jpg").read_bytes()
        if data.startswith(JPEG_MAGIC):
            return data
    except OSError:
        pass
    lines = _lines(folder, f"{name}.miss")
    if lines and lines[0].isdigit() and _young(folder, f"{name}.miss", float(lines[0]), now):
        return None
    pacer = pacer or PACER
    gate = pacer.lock if kind == "t" else (slots or REMOTE_SLOTS)
    if not gate.acquire(timeout=busy_wait):
        return BUSY
    try:
        if kind == "t":
            pacer.wait(sleep)
        try:
            data, definitive = _remote_get(address(ref), hosts, http, mono)
        except Exception:                         # network error, timeout, a broken body
            data, definitive = None, False
        finally:
            if kind == "t":
                pacer.done()
    finally:
        gate.release()
    if data is None:
        _put(folder, f"{name}.miss", f"{MISS_DEFINITIVE_S if definitive else MISS_SOFT_S}\n".encode())
        return None
    _put(folder, f"{name}.jpg", data)
    if zlib.crc32(name.encode()) % 50 == 0:       # now and then is enough
        _prune(folder, REMOTE_MAX)
    return data
