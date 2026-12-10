"""The DSD copy: DSD (.dsf/.dff) versions of albums, fetched from Soulseek for the HiBy, kept apart from the library.

The library stays FLAC: the web UI, the FiiO card and the planner never see a DSD file. The DSD copy is a folder of its
own (CADENCE_DSD_DIR, outside the library, so `cadence scan` never takes it in) laid out like the library,
`Artist/Album/NN - Title.dsf`, ready to be copied onto the HiBy's card as it is. It is filled only by a manual DSD search
and grab (`cadence search --dsd`, then `cadence grab ID --execute`, or the DSD button on the /search page), and any
track of a release can be fetched, owned in FLAC or not: what counts as missing here is a track with no DSD file in the
DSD folder. The ledger's `file` table is never written; each placement is an event (dsd.placed, dsd.miss).

Every file goes through checks like the FLAC fallback's: a DSF or plain (not DST-compressed) DSDIFF mutagen can open,
whose ISRC (if it has one and the plan has one) agrees, that ffmpeg decodes, with the planned length, and whose
spectrum has no lossy encoder's cutoff (spectral.py; weaker evidence than for a FLAC, as the noise every DSD file
carries above 20 kHz can hide the cliff a DSD made from an MP3 would show, but it never rejects a real one). The file is
copied to staging, tagged (album artist, title, album, track, disc, ISRC; its own cover art is kept) and linked into
the DSD folder without ever overwriting: a track that already has a DSD file there is left alone."""
from __future__ import annotations

import os
import shutil
import sqlite3
from collections import Counter
from pathlib import Path

from cadence import dsd
from cadence.fetch.fallback import FallbackMiss, VpnDown
from cadence.fetch.plan import FetchItem, plan_missing
from cadence.ledger.db import log_event

ENV = "CADENCE_DSD_DIR"


class DsdSetupError(Exception):
    pass


def dsd_dir(env=os.environ, library: str | os.PathLike | None = None) -> Path:
    """The DSD folder from CADENCE_DSD_DIR. It must exist and must not be the library or inside it."""
    raw = env.get(ENV)
    if not raw:
        raise DsdSetupError(f"set {ENV} to the folder that holds the DSD copy (outside the library)")
    d = Path(os.path.expanduser(raw))
    if not d.is_dir():
        raise DsdSetupError(f"the DSD folder {d} does not exist ({ENV})")
    lib = library if library is not None else env.get("CADENCE_LIBRARY")
    if lib:
        rd, rl = d.resolve(), Path(lib).expanduser().resolve()
        if rd == rl or rl in rd.parents:
            raise DsdSetupError(f"{ENV} must be outside the library, or `cadence scan` would take the DSD files in")
    return d


def existing(root: Path, item: FetchItem) -> Path | None:
    """The DSD file this track already has in the DSD folder (either extension), else None."""
    for ext in dsd.EXTENSIONS:
        p = root / item.target(ext)
        if os.path.lexists(p):
            return p
    return None


def wanted(conn: sqlite3.Connection, release_id: int, root: Path) -> list[FetchItem]:
    """Every track of the release (variants included) that has no DSD file yet, whether the library owns it or not."""
    plan = plan_missing(conn, release_id=release_id, include_variants=True, ext=".dsf", ignore_owned=True)
    return [i for i in plan.items if existing(root, i) is None]


def accept(item: FetchItem, path: Path, staging: Path, ffmpeg: str | None, spectral_check: bool = True) -> Path:
    """Vet a downloaded DSD file (see the module docstring) and return its tagged copy in staging. The source is only
    read. Raises FallbackMiss (or run.FetchError from the decode check)."""
    from cadence.fetch import run
    if not dsd.is_dsd(path):
        raise FallbackMiss("not DSD (.dsf or .dff)")
    try:
        audio = dsd.open_file(path)
    except Exception:
        raise FallbackMiss("not a readable DSD file") from None
    if str(getattr(audio.info, "compression", "DSD")).upper() != "DSD":
        raise FallbackMiss("DST-compressed DSDIFF (players often cannot play it)")
    found = (dsd.easy_tags(audio.tags).get("isrc") or [""])[0].strip()
    if found and item.isrc and run._isrc(found) != run._isrc(item.isrc):
        raise FallbackMiss(f"ISRC mismatch (file {found}, planned {item.isrc})")
    if not ffmpeg:
        raise FallbackMiss("ffmpeg not found: DSD files are always verified")
    staged = staging / ".dsd" / item.target(path.suffix.lower())
    staged.parent.mkdir(parents=True, exist_ok=True)
    part = staged.with_name(staged.name + ".part")
    try:
        shutil.copy2(path, part)
        run._verify(part, ffmpeg, item.duration_s)
        if spectral_check:
            run._spectral_miss(part, item, ffmpeg)
        os.replace(part, staged)
    except BaseException:
        part.unlink(missing_ok=True)  # only our own .part, never the source
        raise
    try:
        audio = dsd.open_file(staged)
        values = {"albumartist": item.artist, "title": item.title, "album": item.release,
                  "tracknumber": str(item.number), "discnumber": str(item.disc)}
        if item.isrc:
            values["isrc"] = item.isrc
        dsd.set_tags(audio, values)
        audio.save()
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def place(conn: sqlite3.Connection, root: Path, item: FetchItem, staged: Path, detail: dict) -> tuple[str, str]:
    """Link the staged file into the DSD folder. ('placed', rel) or ('exists', path of the DSD file already there);
    nothing is overwritten, and the staged copy is removed either way (it is Cadence's own)."""
    from cadence.fetch import run
    rel = item.target(staged.suffix)
    if have := existing(root, item):
        staged.unlink(missing_ok=True)
        return "exists", str(have.relative_to(root))
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        run._move_into_library(staged, dest)
    except FileExistsError:
        staged.unlink(missing_ok=True)
        return "exists", rel
    staged.unlink(missing_ok=True)  # a cross-device placement copied it
    log_event(conn, "dsd.placed", rel, f"Placed a DSD copy of '{item.title}' by {item.artist}",
              {"path": rel, "recording_id": item.recording_id, "tidal_track_id": item.tidal_track_id, **detail})
    conn.commit()
    return "placed", rel


def grab(conn: sqlite3.Connection, items: list[FetchItem], source, staging, root: Path, ffmpeg: str | None,
         out=print, cancel=None) -> dict:
    """Fetch each item from `source` (a manual.PinnedSoulseek holding the chosen folder), check it and place it.
    Counts: placed, exists, missed, stopped (the VPN went down: the rest is not tried). `cancel` (cancel.py; None =
    never) is checked between tracks and by the download itself; when it is set, cancel.Cancelled is raised with
    `.result` = the counts so far, and the files already placed stay."""
    from cadence.fetch.cancel import Cancelled, check
    staging = Path(staging)
    res: Counter = Counter()
    try:
        _grab(conn, items, source, staging, root, ffmpeg, out, cancel, res, check)
    except Cancelled as exc:
        exc.result = dict(res)
        out("cancelled: " + (", ".join(f"{v} {k}" for k, v in res.items()) or "nothing was done yet"))
        raise
    return dict(res)


def _grab(conn, items, source, staging, root, ffmpeg, out, cancel, res, check) -> None:
    from cadence.fetch.cancel import Cancelled
    for it in items:
        check(cancel)
        if have := existing(root, it):
            res["exists"] += 1
            out(f"  {'exists':<9} {have.relative_to(root)}")
            continue
        try:
            acq = source.acquire(it, staging, None)
            staged = accept(it, acq.path, staging, ffmpeg, getattr(source, "spectral_check", True))
            status, note = place(conn, root, it, staged, {"fallback_ref": acq.ref, **acq.detail})
        except Cancelled:
            raise
        except VpnDown as exc:
            source.disabled = str(exc)
            log_event(conn, "fetch.vpn_down", it.target(".dsf"), f"soulseek stopped for this DSD grab: {exc}",
                      {"source": "soulseek", "reason": str(exc)})
            conn.commit()
            res["stopped"] = 1
            out(f"soulseek stopped: {exc}")
            break
        except Exception as exc:
            from cadence.fetch.run import FetchError, _safe_message
            reason = str(exc) if isinstance(exc, (FallbackMiss, FetchError)) else f"{type(exc).__name__}: {_safe_message(exc)}"
            log_event(conn, "dsd.miss", it.target(".dsf"), f"No DSD copy of '{it.title}' by {it.artist}: {reason}",
                      {"reason": reason, "recording_id": it.recording_id})
            conn.commit()
            res["missed"] += 1
            out(f"  {'missed':<9} {it.target('.dsf')}  {reason}")
            continue
        res[status] += 1
        out(f"  {status:<9} {note}")
