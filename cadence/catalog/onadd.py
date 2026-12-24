"""Metadata for an album the moment it lands: the cover beside the files, a year and a genre where the tags are empty, and the
release's date and MusicBrainz link in the ledger. It is `cadence metadata fill` (catalog/metadata.py) pointed at the folders
one grab just placed, so it never overwrites a tag, a picture or a cover file, and an album MusicBrainz cannot pin down
exactly is left alone rather than guessed.

The grab is the job; this is a courtesy after it. `fill_placed` never raises: a MusicBrainz that is busy or a Cover Art
Archive that is down is written into the result ("errors") and the album stays as it was, for a later `metadata fill`.

Order of the cover: the Cover Art Archive (the release group MusicBrainz names), and when it has none, the Tidal cover id the
ledger holds for the release (the same picture the web UI shows). Embedding the cover into the audio files is off unless asked
(`CADENCE_FILL_ON_ADD_EMBED=1`), because it rewrites the files."""
from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from cadence.catalog import metadata
from cadence.fetch import lock
from cadence.sources.coverart import MAX_BYTES, TIMEOUT, image_kind
from cadence.sources.musicbrainz import USER_AGENT

TIDAL_URL = "https://resources.tidal.com/images/{}/640x640.jpg"
BUSY_RETRIES = 1        # extra tries of one album when MusicBrainz answers 429 / 503
BUSY_WAIT = 20.0        # seconds
LOCK_WAIT = 90.0        # how long the write waits for another download to let go of the fetch lock
OFF = ("0", "false", "no", "off")


def enabled(env=None) -> bool:
    """On unless CADENCE_FILL_ON_ADD says no."""
    return (env if env is not None else os.environ).get("CADENCE_FILL_ON_ADD", "1").strip().lower() not in OFF


def options(env=None) -> metadata.Options:
    env = env if env is not None else os.environ
    return metadata.Options(covers=True, tags=True, ledger=True,
                            embed=env.get("CADENCE_FILL_ON_ADD_EMBED", "0").strip().lower() not in OFF + ("",))


def tidal_cover(conn, opener=None):
    """`fallback_cover` for plan_folder: the release's Tidal cover picture (640 px), or None. The address is built from the
    ledger's own image id alone and only a small JPEG or PNG is accepted."""
    opener = opener or urllib.request.urlopen

    def get(folder: metadata.Folder) -> bytes | None:
        if not folder.release_id:
            return None
        row = conn.execute("SELECT cover FROM release WHERE id = ?", (folder.release_id,)).fetchone()
        uuid = (row[0] if row else "") or ""
        if len(uuid) != 36 or not all(c in "0123456789abcdef-" for c in uuid.lower()):
            return None
        req = urllib.request.Request(TIDAL_URL.format(uuid.lower().replace("-", "/")), headers={"User-Agent": USER_AGENT})
        try:
            resp = opener(req, timeout=TIMEOUT)
            try:
                data = resp.read(MAX_BYTES + 1)
            finally:
                close = getattr(resp, "close", None)
                if close:
                    close()
        except (urllib.error.URLError, OSError):
            return None
        return data if len(data) <= MAX_BYTES and image_kind(data) else None
    return get


def _held(conn, wait_s: float, sleep, clock):
    """The fetch lock, waited for at most `wait_s`; raises lock.Busy when it never frees up."""
    deadline = clock() + wait_s
    while True:
        try:
            ctx = lock.held(conn, wait=False)
            ctx.__enter__()
            return ctx
        except lock.Busy:
            if clock() >= deadline:
                raise
            sleep(5.0)


def fill_placed(conn, library, dirs, *, mb, caa, opts: metadata.Options | None = None, opener=None, journal=None,
                sleep=time.sleep, clock=time.monotonic, out=print) -> dict:
    """Fill the album folders `dirs` (library-relative, as a grab reports them). Returns {"folders": n, "covers": n,
    "tags": n (files), "ledger": n, "skipped": [...], "errors": [...]} and never raises."""
    res = {"folders": 0, "covers": 0, "tags": 0, "ledger": 0, "skipped": [], "errors": []}
    try:
        library = Path(library)
        opts = opts or options()
        want = {str(d).replace("\\", "/").strip("/") for d in dirs or [] if d}
        if not want:
            return res
        todo = [f for f in metadata.folders(conn) if f.dir in want]
        res["skipped"] += [f"{d}: not in the ledger" for d in sorted(want - {f.dir for f in todo})]
        fallback = tidal_cover(conn, opener)
        for f in todo:
            tag = f"{f.artist} / {f.title}"
            if f.skip:
                res["skipped"].append(f"{tag}: {f.skip}")
                continue
            res["folders"] += 1
            try:
                for attempt in range(BUSY_RETRIES + 1):
                    try:
                        plan = metadata.plan_folder(conn, library, f, opts, mb, caa, fallback)
                        break
                    except urllib.error.HTTPError as exc:
                        if exc.code not in (429, 502, 503, 504) or attempt == BUSY_RETRIES:
                            raise
                        sleep(BUSY_WAIT)
                if not plan.actions():
                    if plan.status == "complete":
                        out(f"metadata: {tag}: nothing to add, it has a cover, year and genre already")
                    if plan.status not in ("complete", "skipped"):
                        res["skipped"].append(f"{tag}: {plan.status} ({plan.note})")
                    continue
                ctx = _held(conn, LOCK_WAIT, sleep, clock)
                try:
                    done = metadata.apply_folder(conn, library, plan, journal)
                finally:
                    ctx.__exit__(None, None, None)
            except lock.Busy:
                res["errors"].append(f"{tag}: another download held the lock; `cadence metadata fill` will catch it")
                continue
            except Exception as exc:            # a courtesy step: the album stays, the next fill run finds it
                res["errors"].append(f"{tag}: {type(exc).__name__}: {str(exc)[:120]}")
                continue
            res["covers"] += bool(done["cover"])
            res["tags"] += len(done["files"])
            res["ledger"] += len(done["ledger"])
            res["errors"] += [f"{tag}: {e}" for e in done["errors"]]
            if done["cover"] or done["files"] or done["ledger"]:
                out(f"metadata: {tag}: " + "; ".join(plan.actions()))
    except Exception as exc:
        res["errors"].append(f"{type(exc).__name__}: {str(exc)[:120]}")
    for e in res["errors"]:
        out(f"metadata: {e}")
    return res
