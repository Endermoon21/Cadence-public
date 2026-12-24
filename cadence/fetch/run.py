"""Fetches the planned tracks: Tidal gate -> staging -> verify -> tag -> place -> ledger row.

It only writes under `staging_dir` and `library_root`, and never deletes or overwrites anything. A dry run (the default)
prints the plan and touches neither the network nor the disk. Tracks are committed one at a time.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import mutagen
import mutagen.flac
import mutagen.mp4
import requests

from cadence.catalog.sync import _is_dead_connection, _named, _safe_message, _statuses
from cadence.fetch.cancel import Cancelled
from cadence.fetch.fallback import (Acquired, FallbackMiss, VpnDown, _flac_tags, _match_ratio, _planned, forget_peer_failures,
                                    note_peer_failure, reset_peer_failures, soulseek_tag_problem)
from cadence.fetch.plan import FetchItem, Plan
from cadence.fetch import spectral, wait
from cadence.fetch.stream import StreamInfo, StreamRefused, ext_for_quality, resolve_stream
from cadence.gate.bucket import Gate, GatePaused
from cadence.identity.normalize import norm_title
from cadence.ledger import quality as quality_facts
from cadence.ledger.db import log_event

DEFAULT_QUALITY = "HI_RES_LOSSLESS"
DURATION_TOLERANCE_S = 3
LENIENT_MIN_TOLERANCE_S = 8.0  # a hand-picked folder: max(8 s, 6 % of the planned length)
LENIENT_TOLERANCE_FRACTION = 0.06
MAX_NETWORK_FAILURES = 3
MAX_EDITION_PROBES = 4  # other Tidal tracks of the same recording asked for per item when the planned one is served lossy
HTTP_TIMEOUT = (10, 60)
CHUNK = 1 << 20
LOSSLESS = ("LOSSLESS", "HI_RES_LOSSLESS")
VIA = "via "  # a note starting with this marks an item placed from a fallback source
_NO_STREAM = SimpleNamespace(sample_rate=None, bit_depth=None, bitrate=None)  # a fallback file has no Tidal stream facts


class FetchError(Exception):
    """This track failed; the run goes on with the next one."""


class Blocked(Exception):
    """Tidal answered 401 to the playback request for this track: not allowed for this account."""


class AuthStop(Exception):
    """Our login is rejected: every further track would fail the same way."""


class _ToolingMiss(FallbackMiss):
    """A fallback file could not be judged because of OUR tools (ffmpeg missing, the spectral analysis crashed): a miss, but
    not the peer's fault, so it does not count against the peer."""


# ---- helpers ----

def _safe_rel(rel: str) -> bool:
    return all(p not in ("", ".", "..") for p in rel.split("/"))


def _in_ledger(conn: sqlite3.Connection, rel: str) -> bool:
    return conn.execute("SELECT 1 FROM file WHERE path = ?", (rel,)).fetchone() is not None


def _exists(conn: sqlite3.Connection, library_root: Path, rel: str) -> bool:
    return os.path.lexists(library_root / rel) or _in_ledger(conn, rel)


def _occupied(conn: sqlite3.Connection, library_root: Path, item: FetchItem, rel: str) -> str | None:
    """None when `rel` is free. 'exists' when the ledger links this track's cluster to it, else 'conflict': something
    else holds the path, so the track is not in the library and is not fetched under another name."""
    if not _exists(conn, library_root, rel):
        return None
    linked = conn.execute("SELECT 1 FROM file f JOIN recording r ON r.id = f.recording_id WHERE f.path = ? AND "
                          "COALESCE(r.canon_id, r.id) = (SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?)",
                          (rel, item.recording_id)).fetchone()
    return "exists" if linked else "conflict"


def _taken(conn: sqlite3.Connection, library_root: Path, item: FetchItem, rel: str,
           staged: Path | None = None) -> tuple[str, str] | None:
    """`staged` is the verified download when the path was found taken only after it: that copy is kept, and said so."""
    state = _occupied(conn, library_root, item, rel)
    if state == "conflict":
        data = {"tidal_track_id": item.tidal_track_id, "recording_id": item.recording_id, "path": rel}
        if staged is None:
            msg = (f"Not fetched: '{item.title}' by {item.artist} has no file of its own, "
                   f"but {rel} is taken by a file the ledger does not link to it")
            note = "target path is occupied by an unlinked file; nothing fetched"
        else:
            data["staged"] = str(staged)
            msg = (f"Downloaded and verified '{item.title}' by {item.artist}, but {rel} became occupied by a file the "
                   f"ledger does not link to it; the copy is kept in staging at {staged}")
            note = f"downloaded and verified, but the target path became occupied; copy kept in staging at {staged}"
        log_event(conn, "fetch.conflict", rel, msg, data)
        conn.commit()
        return state, note
    return (state, "") if state else None


def _token_401(exc: BaseException) -> bool:
    """A 401 whose body says the token/session is the problem (as opposed to this one asset)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        resp = getattr(exc, "response", None)
        if getattr(resp, "status_code", None) == 401:
            try:
                body = resp.json()
            except Exception:
                body = {}
            text = " ".join(str(body.get(k, "")) for k in ("userMessage", "description", "detail")).lower()
            return "token" in text or "session" in text or body.get("subStatus") in (11002, 11003)
        exc = exc.__cause__ or exc.__context__
    return False


def _fmt_dur(s: int | None) -> str:
    return f"{s // 60}:{s % 60:02d}" if s is not None else "?:??"


def _preflight(staging_dir: Path, library_root: Path, verify: bool, ffmpeg: str | None) -> str | None:
    if not library_root.is_dir():
        return f"library {library_root} does not exist (create it first; it is never created here)"
    lib_st = os.stat(library_root)
    resolved = staging_dir.resolve()  # follows symlinks, even dangling ones, to where mkdir would land
    for d in (resolved, *resolved.parents):  # same (dev, inode) catches case variants on case-insensitive volumes
        try:
            st = os.stat(d)
        except OSError:
            continue  # does not exist yet; keep walking up to the nearest existing parent
        if (st.st_dev, st.st_ino) == (lib_st.st_dev, lib_st.st_ino):
            return f"staging {staging_dir} is the library ({library_root}) or inside it; it must be outside"
    staging_dir.mkdir(parents=True, exist_ok=True)
    if os.stat(staging_dir).st_dev != os.stat(library_root).st_dev:
        return f"staging {staging_dir} and library {library_root} are on different filesystems; placing is a rename"
    if verify and not ffmpeg:
        return "ffmpeg not found on PATH (needed to verify downloads)"
    return _probe_hard_links(library_root)


def _probe_hard_links(library_root: Path) -> str | None:
    """Placing needs os.link in the library root; find out now, before any Tidal call. Only the probe's own files."""
    probe = link = None
    try:
        fd, name = tempfile.mkstemp(dir=library_root, prefix=".cadence-linkprobe-")
        os.close(fd)
        probe = Path(name)
        link = probe.with_name(probe.name + ".lnk")
        os.link(probe, link)
    except OSError as exc:
        return (f"hard links are required to place files and are unsupported or not permitted on the library mount "
                f"{library_root} ({exc.strerror or exc})")
    finally:
        for p in (link, probe):
            if p is not None:
                p.unlink(missing_ok=True)
    return None


# ---- download / verify / tag ----

def _get(http, url: str):
    resp = http.get(url, stream=True, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()  # a 429 here is an HTTPError with .response, which the gate turns into a pause
    return resp


def _download_direct(http, url: str, part: Path) -> None:
    resp = _get(http, url)
    try:
        written = 0
        with open(part, "wb") as fh:
            for chunk in resp.iter_content(CHUNK):
                fh.write(chunk)
                written += len(chunk)
    finally:
        resp.close()
    expected = (getattr(resp, "headers", None) or {}).get("Content-Length")
    if expected is not None and int(expected) != written:
        raise FetchError(f"truncated download ({written} of {expected} bytes)")


def _download_segments(http, stream: StreamInfo, part: Path, ffmpeg: str | None) -> None:
    """Pipe init + segments (fragmented MP4) into ffmpeg, which copies the audio into a plain .flac / .m4a."""
    if not ffmpeg:
        raise FetchError("segmented stream needs ffmpeg, which was not found")
    fmt = "flac" if stream.codec == "flac" else "ipod"
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen([ffmpeg, "-v", "error", "-y", "-i", "pipe:0", "-map", "0:a:0", "-c", "copy",
                                 "-f", fmt, str(part)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err)
        ok = False
        try:
            for url in stream.urls:
                resp = _get(http, url)
                try:
                    for chunk in resp.iter_content(CHUNK):
                        proc.stdin.write(chunk)
                finally:
                    resp.close()
            ok = True
        except BrokenPipeError:
            pass  # ffmpeg quit early; its message is below
        finally:
            if not ok and proc.poll() is None:
                proc.kill()
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            rc = proc.wait()
        if ok and rc == 0:
            return
        err.seek(0)
        raise FetchError("ffmpeg remux failed: " + err.read().decode(errors="replace").strip()[:200])


def _verify(path: Path, ffmpeg: str, expected_s: int | None, tolerance_s: float | None = None) -> None:
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
    if r.returncode != 0 or r.stderr.strip():
        raise FetchError("decode check failed: " + (r.stderr.strip().splitlines() or ["ffmpeg error"])[0][:200])
    audio = mutagen.File(path)
    if audio is None:
        raise FetchError("not a readable audio file")
    if tolerance_s is not None:  # lenient (a hand-picked folder): the caller's tolerance, in its own words
        if expected_s is not None and abs(audio.info.length - expected_s) > tolerance_s:
            raise FetchError(f"duration {audio.info.length:.1f}s is outside the {tolerance_s:.1f}s allowed "
                             f"(8 s / 6 %, whichever is larger) of Tidal's {expected_s}s")
    elif expected_s is not None and abs(audio.info.length - expected_s) > DURATION_TOLERANCE_S:
        raise FetchError(f"duration {audio.info.length:.1f}s is not within {DURATION_TOLERANCE_S}s of "
                         f"Tidal's {expected_s}s")


def _tag(path: Path, item: FetchItem) -> None:
    """ALBUMARTIST (primary artist), TITLE, TRACKNUMBER, DISCNUMBER, ALBUM, ISRC; nothing else is added (but the item's
    `extra_tags`, which only get-album sets, on a FLAC)."""
    if path.suffix == ".flac":
        audio = mutagen.flac.FLAC(path)
        audio["ALBUMARTIST"], audio["TITLE"], audio["ALBUM"] = [item.artist], [item.title], [item.release]
        audio["TRACKNUMBER"], audio["DISCNUMBER"] = [str(item.number)], [str(item.disc)]
        if item.isrc:
            audio["ISRC"] = [item.isrc]
        for key, value in item.extra_tags:
            audio[key] = [value]
    else:
        audio = mutagen.mp4.MP4(path)
        audio["aART"], audio["\xa9nam"], audio["\xa9alb"] = [item.artist], [item.title], [item.release]
        audio["trkn"], audio["disk"] = [(item.number, 0)], [(item.disc, 0)]
        if item.isrc:
            audio["----:com.apple.iTunes:ISRC"] = [mutagen.mp4.MP4FreeForm(item.isrc.encode())]
    audio.save()


def _file_facts(path: Path, stream: StreamInfo) -> dict:
    audio = mutagen.File(path)
    if audio is None:
        raise FetchError("not a readable audio file")
    info = audio.info
    codec = "flac" if isinstance(audio, mutagen.flac.FLAC) else \
        ("alac" if str(getattr(info, "codec", "")).lower() == "alac" else "aac")
    lossless = codec in ("flac", "alac")
    return {"codec": codec, "sample_rate": getattr(info, "sample_rate", None) or stream.sample_rate,
            "bit_depth": (getattr(info, "bits_per_sample", None) or stream.bit_depth) if lossless else None,
            "bitrate": getattr(info, "bitrate", None) or stream.bitrate, "duration_s": float(info.length)}


# ---- one track ----

def _insert_file(conn: sqlite3.Connection, item: FetchItem, rel: str, dest: Path, facts: dict, requested: str,
                 source: str = "tidal") -> str:
    lossy, received = quality_facts.facts(facts["codec"], facts["sample_rate"], facts["bit_depth"], facts["bitrate"])
    st = dest.stat()
    conn.execute(
        "INSERT INTO file(path, artist_id, recording_id, match, match_score, source, codec, sample_rate, bit_depth, "
        "bitrate, duration_s, size, mtime, tag_title, tag_albumartist, tag_album, tag_track, tag_disc, tag_isrc, "
        "lossy, quality_requested, quality_received, seen_at) VALUES (?, ?, ?, 'manual', 1.0, ?, ?, ?, ?, ?, ?, "
        "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (rel, item.artist_id, item.recording_id, source, facts["codec"], facts["sample_rate"], facts["bit_depth"],
         facts["bitrate"], facts["duration_s"], st.st_size, int(st.st_mtime), item.title, item.artist, item.release,
         str(item.number), str(item.disc), item.isrc, lossy, requested, received,
         datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return received or ""


def _inside(root: Path, parent: Path) -> None:
    """FetchError unless `parent`, resolved (symlinks followed), is the library root or inside it."""
    root_r, par = root.resolve(), parent.resolve()
    if par != root_r and root_r not in par.parents:
        raise FetchError(f"{parent} resolves to {par}, outside the library {root_r}; nothing was placed")


def _move_into_library(src: Path, dst: Path, root: Path | None = None) -> None:
    """Place src at dst; an existing dst is never replaced, even if it appears at the last instant. dst is only ever
    created by os.link, which fails atomically with FileExistsError when dst exists (rename/replace are not used,
    as they would overwrite). A lexists pre-check gives the plain error in the normal case. Same filesystem: link
    src to dst, then unlink src (a failure to unlink is left for the caller, which retries after its commit).
    Cross device (EXDEV): copy to a uniquely named .part beside dst, fsync, check the size, link it to dst, remove
    the .part, so dst never appears half-written; src is left for the caller to remove after commit. If the
    target cannot hard link there is no overwriting fallback: FetchError, and no .part is left behind."""
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "library file already exists", str(dst))
    if root is not None:
        _inside(root, dst.parent)  # right before the link, against the resolved parent
    try:
        os.link(src, dst)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            return _copy_then_link(src, dst)
        raise _no_hard_links(dst, exc) if exc.errno in _NO_LINK else exc
    try:
        os.unlink(src)
    except OSError:
        pass  # dst is placed; the caller removes the staged copy after commit and logs it if that fails too


_NO_LINK = (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP)


def _no_hard_links(dst: Path, exc: OSError) -> FetchError:
    return FetchError(f"cannot place {dst}: hard links are unsupported on this target ({exc.strerror or exc}); "
                      "refusing to fall back to an overwriting move")


def _copy_then_link(src: Path, dst: Path) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=dst.parent, prefix=dst.name + ".", suffix=".part")  # unique: never clobbers
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        shutil.copy2(src, tmp)
        with open(tmp, "r+b") as fh:
            os.fsync(fh.fileno())
        if tmp.stat().st_size != src.stat().st_size:
            raise FetchError(f"copy to {tmp} is {tmp.stat().st_size} bytes, the source is {src.stat().st_size}")
        try:
            os.link(tmp, dst)  # atomic no-clobber: FileExistsError if dst appeared while copying
        except OSError as exc:
            raise _no_hard_links(dst, exc) if exc.errno in (*_NO_LINK, errno.EXDEV) else exc
    finally:
        tmp.unlink(missing_ok=True)


def _staged(staging: Path, item: FetchItem, rel: str, ext: str) -> Path:
    """Staging path for this Tidal track: the library name plus the track id, so same-titled tracks never share one."""
    p = Path(rel)
    return staging / p.with_name(f"{p.stem} [tidal {item.tidal_track_id}]{ext}")


def _held(staging: Path, item: FetchItem, rel: str) -> Path | None:
    """The lossy copy held in staging for this track, if any: `<stem> [tidal <id>].m4a`, else the plain `<stem>.m4a`
    used before the track id was added to staging names (same target path, so the same track)."""
    for p in (_staged(staging, item, rel, ".m4a"), staging / Path(rel).with_suffix(".m4a")):
        if os.path.lexists(p):
            return p
    return None


def _resolve(gate: Gate, session, tidal_id: int, quality: str) -> StreamInfo:
    try:
        return gate.call(resolve_stream, session, tidal_id, quality)
    except (GatePaused, StreamRefused):
        raise
    except Exception as exc:
        if _named(exc, "AuthenticationError") or _token_401(exc):
            raise AuthStop(_safe_message(exc)) from exc
        if 401 in _statuses(exc):
            raise Blocked(_safe_message(exc)) from exc
        raise


def _same_length(planned_s: int | None, alt_s: int | None) -> bool:
    """The alternate's ledger duration is within DURATION_TOLERANCE_S of the planned track's. Planned unknown: the
    alternate's own is all there is, so it passes if it has one and fails if neither is known. Alternate unknown: nothing
    to compare here; the downloaded file is checked against the planned duration afterwards."""
    if planned_s is None:
        return alt_s is not None
    return alt_s is None or abs(alt_s - planned_s) <= DURATION_TOLERANCE_S


def _probe_editions(conn: sqlite3.Connection, session, gate: Gate, item: FetchItem,
                    quality: str) -> tuple[tuple[int, int | None, StreamInfo] | None, list[int]]:
    """Tidal licenses lossless per release, so the planned track can be served lossy while another Tidal track of the
    recording is served lossless. Candidates: same recording_id, same norm_title as the planned track (the same version,
    not a live cut merged in by ISRC or length), a ledger duration within tolerance of the planned one, available, albums
    first, then the lowest id. Asks for up to MAX_EDITION_PROBES of them, one resolve_stream each, and returns
    (tidal id, its duration, stream) of the first lossless one, else None, with the ids tried. Every probe is logged and committed. A probe that fails is a lossy
    probe, except a paused gate and a rejected login, which stop the run."""
    want = norm_title(item.title)
    cands = [(tid, dur) for tid, dur, title, version in conn.execute(
        "SELECT t.tidal_id, t.duration_s, t.title, t.version FROM track t JOIN release rel ON rel.id = t.release_id "
        "WHERE t.recording_id = ? AND t.tidal_id IS NOT NULL AND t.tidal_id != ? AND t.available IS NOT 0 "
        "ORDER BY rel.type != 'album', t.tidal_id", (item.recording_id, item.tidal_track_id))
        if norm_title(title, version) == want and _same_length(item.duration_s, dur)][:MAX_EDITION_PROBES]
    tried: list[int] = []
    for tid, dur in cands:
        tried.append(tid)
        stream = error = None
        try:
            stream = _resolve(gate, session, tid, quality)
        except (GatePaused, AuthStop):
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {_safe_message(exc)}"
        lossless = stream is not None and not quality_facts.is_lossy(stream.codec)
        served = stream.audio_quality if stream else None
        log_event(conn, "fetch.edition_probe", item.target_rel,
                  f"Planned Tidal track {item.tidal_track_id} of '{item.title}' by {item.artist} was served lossy; Tidal "
                  f"track {tid} of the same recording: " + (f"{served} ({stream.codec})" if stream else error), {
                      "planned_tidal_track_id": item.tidal_track_id, "tried_tidal_track_id": tid,
                      "quality_requested": quality, "audio_quality": served, "codec": stream.codec if stream else None,
                      "lossless": lossless, **({"error": error} if error else {})})
        conn.commit()
        if lossless:
            return (tid, dur, stream), tried
    return None, tried


def _place(conn, library: Path, staging: Path, item: FetchItem, rel: str, staged: Path, facts: dict, quality: str,
           tidal_id: int, audio_quality: str | None, extra: dict, source: str = "tidal",
           note: str = "") -> tuple[str, str]:
    """Link the verified, tagged `staged` file into the library at `rel`, record it and clean up staging: the tail of a
    fetch, shared by the Tidal path and the fallback sources. (status, note): 'placed', or the `_taken` result when the
    path is occupied (the staged copy then stays). Nothing existing is overwritten; the held lossy sibling of a FLAC is
    removed only after the commit. `extra` is added to the fetch.placed data."""
    dest = library / rel
    if taken := _taken(conn, library, item, rel, staged):
        return taken
    new_dirs = [d for d in (dest.parent, *dest.parent.parents) if not os.path.lexists(d)]  # deepest first
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        _inside(library, dest.parent)  # after the mkdir: a symlinked folder that leads out is caught here
        _move_into_library(staged, dest, library)
    except BaseException as exc:
        for d in new_dirs:  # only directories this call created, and only while empty
            try:
                d.rmdir()
            except OSError:
                break
        if isinstance(exc, FileExistsError) and (taken := _taken(conn, library, item, rel, staged)):
            return taken  # the path was taken after the check above: the staged copy stays, and the conflict names it
        raise
    try:
        received = _insert_file(conn, item, rel, dest, facts, quality, source)
        log_event(conn, "fetch.placed", rel, f"Placed '{item.title}' by {item.artist} as {received or facts['codec']}"
                  + ("" if source == "tidal" else f" via {source}"),
                  {"tidal_track_id": tidal_id, "recording_id": item.recording_id, "path": rel,
                   "quality_requested": quality, "quality_received": received, "audio_quality": audio_quality,
                   **extra, "source": source})
        if not quality_facts.is_lossy(facts["codec"]):
            wait.clear(conn, item.recording_id)
        conn.commit()
    except sqlite3.Error as exc:  # the file is in the library: say so, not "failed"
        conn.rollback()
        note = f"placed in the library, but the ledger insert failed ({exc}); run import-legacy to record it"
        try:
            log_event(conn, "fetch.unrecorded", rel, f"Placed '{item.title}' by {item.artist} at {rel}, but the "
                      f"ledger insert failed: {exc}", {"tidal_track_id": tidal_id, "recording_id": item.recording_id,
                                                       "path": rel, "source": source})
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
        return "unrecorded", note  # the staged copy (cross-device) is left as it is
    try:  # only after the commit; a same-filesystem placement already unlinked the source, a cross-device one did not
        staged.unlink(missing_ok=True)  # already gone after a same-filesystem link
    except OSError as exc:
        log_event(conn, "fetch.staged_cleanup_failed", rel, f"Placed '{item.title}' by {item.artist} and recorded it, "
                  f"but could not remove the staged copy {staged} ({_safe_message(exc)}); remove it by hand",
                  {"path": rel, "staged": str(staged)})
        conn.commit()
    held = _staged(staging, item, rel, ".m4a")  # only this exact staged sibling, never a library file
    if os.path.lexists(held):
        try:
            held.unlink()
            log_event(conn, "fetch.stale_held_removed", rel, f"Removed the lossy staged copy of '{item.title}' by "
                      f"{item.artist} because a FLAC was placed", {"path": rel, "staged": str(held)})
        except Exception as exc:  # the placement stands either way
            log_event(conn, "fetch.stale_held_remove_failed", rel, f"Could not remove the lossy staged copy {held}: "
                      f"{_safe_message(exc)}", {"path": rel, "staged": str(held)})
        conn.commit()
    legacy = staging / Path(rel).with_suffix(".m4a")  # pre-[tidal id] name: not removed, only reported
    if os.path.lexists(legacy):
        log_event(conn, "fetch.legacy_held_left", rel, f"A FLAC of '{item.title}' by {item.artist} was placed; the "
                  f"older lossy staged copy {legacy} is no longer needed and can be removed by hand",
                  {"path": rel, "staged": str(legacy)})
        conn.commit()
    return "placed", note


def _isrc(code: str) -> str:
    return re.sub(r"[\s-]", "", code).upper()


def _isrc_mismatch(found, planned: str | None) -> str | None:
    """Why a file's ISRC tag disagrees with the plan, else None. A file may carry several ISRCs (the tag is
    multi-valued: an original and a reissue's), so one equal to the planned one is enough; no tag or no planned ISRC is
    no disagreement."""
    values = [v.strip() for v in found if v and v.strip()]
    if not values or not planned:
        return None
    if any(_isrc(v) == _isrc(planned) for v in values):
        return None
    return f"ISRC mismatch (file {'; '.join(values)}, planned {planned})"


def _spectral_miss(path: Path, item: FetchItem, ffmpeg: str) -> None:
    """FallbackMiss when the file's spectrum (a FLAC's, or a DSD file's) has a lossy encoder's cutoff (spectral.py): a
    transcode, not lossless."""
    try:
        rate = getattr(mutagen.File(path).info, "sample_rate", None)
        found = spectral.analyse(path, ffmpeg, item.duration_s, rate)
    except Exception as exc:
        raise _ToolingMiss(f"spectral check failed ({_safe_message(exc)})") from None
    if found.lossy:
        raise FallbackMiss(f"looks transcoded from a lossy file: {found.summary()}")


class _TagMiss(FallbackMiss):
    """A Soulseek file whose own tags say it is another song."""


def _tag_problem(path: Path, item: FetchItem, acq: Acquired, aliases) -> str | None:
    """Soulseek only: why the downloaded file's own tags say it is another song (fallback.soulseek_tag_problem), else None.
    Unreadable or missing tags are fine."""
    try:
        tags = _flac_tags(path)
    except Exception:
        return None
    return soulseek_tag_problem(item, tags, aliases, str(acq.detail.get("filename") or ""))


def _named_it(item: FetchItem, acq: Acquired) -> bool:
    """The remote file name already said the planned title (ratio >= 0.99): a wrong title tag is then a tagging slip, not a
    peer that sent the wrong file, so it is not counted against the peer."""
    f = {"filename": str(acq.detail.get("filename") or ""), "length": item.duration_s}
    return (_match_ratio(item, f, *_planned(item)) or 0.0) >= 0.99


def _artist_aliases(conn: sqlite3.Connection, artist_id: int) -> list[str]:
    """The other names the ledger has for the artist (artist_alias.alias_norm), for the tag check; [] when it cannot say."""
    try:
        return [r[0] for r in conn.execute("SELECT alias_norm FROM artist_alias WHERE artist_id = ?", (artist_id,))]
    except sqlite3.Error:
        return []


def _accept(item: FetchItem, name: str, acq: Acquired, staging: Path, frel: str, ffmpeg: str | None,
            spectral_check: bool = False, lenient: bool = False, aliases=()) -> tuple[Path, dict]:
    """Vet what a fallback produced: a FLAC mutagen can open, whose ISRC tag (if it has one and the plan has one)
    has a value that agrees, that decodes and has the planned length, and (`spectral_check`, on for Soulseek) whose spectrum has no lossy
    cutoff. Verification is mandatory here, whatever `verify` says. The file is copied to staging (never moved) before
    it is tagged. `lenient` (a folder the owner picked by hand): the length may be off by max(8 s, 6 %), a spectral
    cutoff is recorded (acq.detail["flagged"]) instead of rejecting, and so is an ISRC mismatch (acq.detail["isrc_warning"]:
    the owner's pick is the better evidence; a remaster carries other ISRCs than the plan's). Soulseek files (`name`) are also compared with the
    planned track by their own tags once they decode and have the length (`aliases`: the artist's other names): a title tag
    that is clearly another song is a FallbackMiss; with `lenient` only acq.detail["tag_warning"] says so. Returns (staged
    path, file facts) or raises FallbackMiss/FetchError."""
    if acq.path.suffix.lower() != ".flac":
        raise FallbackMiss("not FLAC")
    try:
        found = list(mutagen.flac.FLAC(acq.path).get("isrc") or [])  # read before _tag overwrites it
    except Exception:
        raise FallbackMiss("not FLAC") from None
    if mismatch := _isrc_mismatch(found, item.isrc):
        if not lenient:
            raise FallbackMiss(mismatch)
        acq.detail["isrc_warning"] = mismatch  # a hand-picked file is kept (a remaster has other ISRCs); the placed event says so
    if not ffmpeg:
        raise _ToolingMiss("ffmpeg not found: fallback files are always verified")
    p = Path(frel)
    staged = staging / p.with_name(f"{p.stem} [{name}].flac")
    staged.parent.mkdir(parents=True, exist_ok=True)
    part = staged.with_name(staged.name + ".part")
    try:
        shutil.copy2(acq.path, part)
        if lenient:
            _verify(part, ffmpeg, item.duration_s,
                    tolerance_s=max(LENIENT_MIN_TOLERANCE_S, LENIENT_TOLERANCE_FRACTION * (item.duration_s or 0)))
            if name == "soulseek" and (warning := _tag_problem(part, item, acq, aliases)):
                acq.detail["tag_warning"] = warning  # a hand-picked file is kept; the placed event says so
            if spectral_check:
                try:
                    rate = getattr(mutagen.flac.FLAC(part).info, "sample_rate", None)
                    found = spectral.analyse(part, ffmpeg, item.duration_s, rate)
                except Exception:
                    found = None  # evidence only: an analysis that errors rejects nothing
                if found is not None and found.lossy:
                    acq.detail["flagged"] = found.summary()
        else:
            _verify(part, ffmpeg, item.duration_s)
            if name == "soulseek" and (problem := _tag_problem(part, item, acq, aliases)):
                raise _TagMiss(problem)
            if spectral_check:
                _spectral_miss(part, item, ffmpeg)
    except BaseException:
        part.unlink(missing_ok=True)  # only our own .part, never the source
        raise
    os.replace(part, staged)
    try:
        _tag(staged, item)
        facts = _file_facts(staged, _NO_STREAM)
        if quality_facts.facts(facts["codec"], facts["sample_rate"], facts["bit_depth"], facts["bitrate"])[0]:
            raise FallbackMiss("not lossless")
    except BaseException:
        staged.unlink(missing_ok=True)  # Cadence's own staged copy of the fallback file; the source is never touched
        raise
    return staged, facts


def _try_one(conn, gate: Gate, item: FetchItem, fb, staging: Path, library: Path, quality: str, ffmpeg: str | None,
             frel: str) -> tuple[str, str] | None:
    """One fallback: None on a miss (logged and committed), else the `_place` result. GatePaused, AuthStop and Cancelled
    pass up (a Cancelled is not a miss: nothing is logged for it; the workdir is still removed below)."""
    root = staging / ".fallback"
    root.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(dir=root, prefix=f"{fb.name}-{item.tidal_track_id}-"))
    acq, lenient = None, getattr(fb, "lenient", False)
    try:
        acq = fb.acquire(item, workdir, gate)
        staged, facts = _accept(item, fb.name, acq, staging, frel, ffmpeg, getattr(fb, "spectral_check", False),
                                **({"lenient": True} if lenient else {}),
                                **({"aliases": _artist_aliases(conn, item.artist_id)} if fb.name == "soulseek" else {}))
    except (GatePaused, AuthStop, Cancelled):
        raise
    except VpnDown as exc:  # this source is off for the rest of the run (_try_fallbacks skips it from now on)
        fb.disabled = reason = str(exc)
        log_event(conn, "fetch.vpn_down", frel, f"{fb.name} stopped for this run: {reason}",
                  {"source": fb.name, "reason": reason, "tidal_track_id": item.tidal_track_id, "path": frel})
        conn.commit()
        return None
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (FallbackMiss, FetchError)) else f"{type(exc).__name__}: {_safe_message(exc)}"
        if (acq is not None and fb.name == "soulseek" and not lenient and isinstance(exc, (FallbackMiss, FetchError))
                and not isinstance(exc, _ToolingMiss) and not (isinstance(exc, _TagMiss) and _named_it(item, acq))):
            note_peer_failure(acq.detail.get("username"))  # the file failed the checks: two such files and the peer is dropped
        log_event(conn, "fetch.fallback_miss", frel, f"{fb.name} had nothing usable for '{item.title}' by {item.artist}: "
                  f"{reason}", {"source": fb.name, "reason": reason, "tidal_track_id": item.tidal_track_id,
                                "recording_id": item.recording_id, "path": frel})
        conn.commit()
        return None
    finally:  # Cadence made the workdir; an Orpheus one holds only its output, a Soulseek one is empty
        if getattr(fb, "owns_workdir", False):
            shutil.rmtree(workdir, ignore_errors=True)
        else:
            try:
                workdir.rmdir()
            except OSError:
                pass
    done = _place(conn, library, staging, item, frel, staged, facts, quality, item.tidal_track_id, None,
                  {"fallback_ref": acq.ref, "planned_tidal_track_id": item.tidal_track_id, **acq.detail}, fb.name,
                  f"{VIA}{fb.name} ({acq.ref})")
    if fb.name == "soulseek" and done[0] == "placed":
        forget_peer_failures(acq.detail.get("username"))  # a peer that delivered starts again from zero
    if lenient and done[0] == "placed" and acq.detail.get("flagged"):
        fb.flagged.append((item.target_rel, acq.detail["flagged"]))
    return done


def _try_fallbacks(conn, gate: Gate, item: FetchItem, fallbacks: list, staging: Path, library: Path, quality: str,
                   ffmpeg: str | None) -> tuple[tuple[str, str] | None, list[str]]:
    """Where Tidal served only lossy, ask each fallback in order for a lossless copy of the same recording. Returns
    (result, names tried): the `_place` result of the first that works (or a conflict/exists from the target check),
    else None and the caller holds the lossy copy as before. Without a planned duration nothing is called: sources are
    matched by search and the length is the anchor."""
    frel = item.target(".flac")
    if item.duration_s is None:
        log_event(conn, "fetch.fallback_skipped", frel, f"No fallback tried for '{item.title}' by {item.artist}: its "
                  "duration is unknown, so a search result cannot be checked", {"tidal_track_id": item.tidal_track_id,
                                                                               "path": frel, "reason": "duration unknown"})
        conn.commit()
        return None, []
    if taken := _taken(conn, library, item, frel):
        return taken, []
    tried: list[str] = []
    for fb in fallbacks:
        if getattr(fb, "disabled", None):
            continue
        tried.append(fb.name)
        if done := _try_one(conn, gate, item, fb, staging, library, quality, ffmpeg, frel):
            return done, tried
    return None, tried


def _soulseek_off(fallbacks: list) -> bool:
    """Every fallback is off for this run (its VPN is down): under --source soulseek nothing could be searched."""
    return bool(fallbacks) and all(getattr(fb, "disabled", None) for fb in fallbacks)


def _soulseek_only(conn, gate: Gate | None, item: FetchItem, rel: str, held: Path, fallbacks: list, staging: Path,
                   library: Path, quality: str, ffmpeg: str | None) -> tuple[str, str]:
    """`--source soulseek`: the fallbacks (only Soulseek) are the whole fetch; Tidal is not asked. The `_place` result on
    success (or a conflict/exists from the target check). On a miss a lossy copy held in staging is left exactly as it
    is ('held_lossy'); otherwise nothing is written ('no_lossless'). A Soulseek miss says nothing about Tidal, so it
    never writes lossless_wait (keyed on the Tidal track id, it would hide the track from the Tidal fetches)."""
    done, tried = _try_fallbacks(conn, gate, item, fallbacks, staging, library, quality, ffmpeg)
    if done:
        return done
    kept = os.path.lexists(held)
    if tried and not _soulseek_off(fallbacks):  # an unmade search (no duration, VPN down) leaves no such event
        log_event(conn, "fetch.no_lossless", rel, f"No lossless copy of '{item.title}' by {item.artist}: "
                  f"{', '.join(tried)} had nothing usable (--source soulseek: Tidal was not asked)", {
                      "tidal_track_id": item.tidal_track_id, "recording_id": item.recording_id, "path": rel,
                      "quality_requested": quality, "fallbacks_tried": tried, "source": "soulseek",
                      **({"staged": str(held)} if kept else {})})
        conn.commit()
    if kept:
        return "held_lossy", f"no lossless copy found on Soulseek; the lossy copy held in staging stays: {held}"
    return "no_lossless", (f"{', '.join(tried)} missed" if tried else "no Soulseek search could be made") + "; nothing saved"


def _fetch_one(conn, session, gate: Gate, http, item: FetchItem, staging: Path, library: Path, quality: str,
               verify: bool, ffmpeg: str | None, fallbacks: list = (), retry_held: bool = False,
               hold_lossy: bool = False, source: str = "tidal") -> tuple[str, str]:
    """(status, note): status is 'placed', 'exists', 'conflict' (the target is taken by a file that is not this track's),
    'unrecorded' (placed, but the ledger insert failed), 'held_lossy' (a lossy file stays in staging) or 'no_lossless'.
    Under a lossless request a track Tidal serves only lossy is looked for in the other Tidal editions and then in
    `fallbacks`, before anything is downloaded. If all of those miss, the lossy file is downloaded and held in staging
    when no fallback could be tried or `hold_lossy`; otherwise nothing is written ('no_lossless') and the track stays
    missing, so the next fetch looks again. A held track
    is not asked for again unless `retry_held`: then the planned track is resolved once more, and only a lossless answer
    is downloaded (a lossy one goes to the edition probes and fallbacks; the held copy is never re-downloaded). Raises
    GatePaused, AuthStop, Blocked, FetchError or StreamRefused. `source` 'soulseek': `session` and `gate` are None
    and are never used, only `fallbacks` (see _soulseek_only)."""
    rel = item.target_rel
    if not _safe_rel(rel):
        raise FetchError(f"unsafe target path '{rel}'")
    if taken := _taken(conn, library, item, rel):
        return taken
    held = _held(staging, item, rel) or _staged(staging, item, rel, ".m4a")  # where a lossy result is (or would be) held
    if source == "soulseek":  # after the target checks above, before anything could reach Tidal
        return _soulseek_only(conn, gate, item, rel, held, fallbacks, staging, library, quality, ffmpeg)
    already_held = quality in LOSSLESS and os.path.lexists(held)
    stream = None if already_held and not retry_held else _resolve(gate, session, item.tidal_track_id, quality)
    if already_held and retry_held:
        lossless = not quality_facts.is_lossy(stream.codec)
        log_event(conn, "fetch.retry_held", rel, f"Asked Tidal again for held '{item.title}' by {item.artist}: "
                  f"{stream.audio_quality} ({stream.codec})", {
                      "tidal_track_id": item.tidal_track_id, "recording_id": item.recording_id, "path": rel,
                      "staged": str(held), "quality_requested": quality, "audio_quality": stream.audio_quality,
                      "codec": stream.codec, "lossless": lossless})
        conn.commit()
    src, tried = item, []  # src: the Tidal track the bytes come from, the planned one unless another edition is lossless
    ftried: list[str] | None = None  # the fallbacks asked so far (None: not asked yet)
    if quality in LOSSLESS and (stream is None or quality_facts.is_lossy(stream.codec)):
        alt, tried = _probe_editions(conn, session, gate, item, quality)
        if alt:
            src = replace(item, tidal_track_id=alt[0], duration_s=alt[1] if item.duration_s is None else item.duration_s)
            stream = alt[2]
        elif already_held:  # no other edition is lossless: the held copy stays as it is
            if fallbacks and (done := _try_fallbacks(conn, gate, item, fallbacks, staging, library, quality, ffmpeg)[0]):
                return done
            if stream is not None:  # retried: Tidal still serves it lossy, so the held copy is kept, not downloaded again
                return "held_lossy", f"still {stream.audio_quality} on Tidal; held copy kept in staging: {held}"
            return "held_lossy", (f"no lossless copy found; the lossy copy held in staging stays: {held} "
                                  "(--retry-held asks Tidal again)")
        elif fallbacks:  # Tidal has it only lossy: ask the fallbacks before downloading the lossy file at all
            done, ftried = _try_fallbacks(conn, gate, item, fallbacks, staging, library, quality, ffmpeg)
            if done:
                return done
            if ftried and not hold_lossy:  # nothing is downloaded or written; the track stays missing
                log_event(conn, "fetch.no_lossless", rel, f"No lossless copy of '{item.title}' by {item.artist}: Tidal "
                          f"serves {stream.audio_quality}, and {', '.join(ftried)} had nothing usable; the lossy file "
                          "was not downloaded", {
                              "tidal_track_id": item.tidal_track_id, "recording_id": item.recording_id, "path": rel,
                              "quality_requested": quality, "audio_quality": stream.audio_quality,
                              "alternates_tried": tried, "fallbacks_tried": ftried})
                wait.record(conn, item)  # the next plain fetch leaves it out until lossless.retry_days have passed
                conn.commit()
                return "no_lossless", f"Tidal {stream.audio_quality} only, {', '.join(ftried)} missed; nothing saved"
    if stream.ext != Path(rel).suffix:
        rel = item.target(stream.ext)
        if taken := _taken(conn, library, item, rel):
            return taken
    staged = _staged(staging, src, rel, stream.ext)
    staged.parent.mkdir(parents=True, exist_ok=True)
    part = staged.with_name(staged.name + ".part")
    if stream.segmented:
        gate.call(_download_segments, http, stream, part, ffmpeg)
    else:
        gate.call(_download_direct, http, stream.urls[0], part)
    if verify:  # the new bytes are checked as the .part file, so a bad download never touches a staged or held copy
        try:
            _verify(part, ffmpeg, src.duration_s)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    os.replace(part, staged)  # staging only; a leftover from an earlier failed try is overwritten
    _tag(staged, item)
    facts = _file_facts(staged, stream)
    lossy, received = quality_facts.facts(facts["codec"], facts["sample_rate"], facts["bit_depth"], facts["bitrate"])
    # lossless-only placement: keep it in staging, no library file, no file row
    if lossy and quality in LOSSLESS:
        if ftried is None and fallbacks:  # Tidal said lossless but sent lossy: the fallbacks were not asked yet
            done, ftried = _try_fallbacks(conn, gate, item, fallbacks, staging, library, quality, ffmpeg)
            if done:
                staged.unlink(missing_ok=True)  # Cadence's own staged lossy download of this track, never kept beside a FLAC
                return done
        note = f"{staged} ({received or facts['codec']})"
        log_event(conn, "fetch.held_lossy", rel, f"Held '{item.title}' by {item.artist} in staging: got lossy "
                  f"{received or facts['codec']} but {quality} was requested", {
                      "tidal_track_id": item.tidal_track_id, "recording_id": item.recording_id, "path": rel,
                      "staged": str(staged), "quality_requested": quality, "quality_received": received,
                      "audio_quality": stream.audio_quality, "alternates_tried": tried,
                      **({"fallbacks_tried": ftried} if ftried else {})})
        conn.commit()
        return "held_lossy", note
    return _place(conn, library, staging, item, rel, staged, facts, quality, src.tidal_track_id, stream.audio_quality,
                  {"planned_tidal_track_id": item.tidal_track_id} if src is not item else {})


# ---- the run ----

def held_items(items: list[FetchItem], staging_dir) -> list[FetchItem]:
    """The items whose lossy copy is held in staging (see _held, which also knows the older plain name): what --retry-held
    asks Tidal and the fallbacks about again. Only looks; staging is neither created nor changed."""
    staging = Path(staging_dir)
    return [it for it in items if _held(staging, it, it.target_rel)]


def _report_plan(plan: Plan | None, items: list[FetchItem], out) -> None:
    """The planner's skipped tracks (one line each, with reason and Tidal id), the collisions of the items about to be
    attempted, and its planned/owned/skipped/collision counts."""
    if plan is not None:
        for s in plan.skipped:
            out(s.line())
        ids = {i.tidal_track_id for i in items}
        fiio = {i.tidal_track_id for i in items if i.dest == "fiio"}
        for c in plan.collisions:
            if c.tidal_track_id in ids:
                out(c.line(c.tidal_track_id in fiio))
        for line in plan.summary_lines():
            out(line)


def _dry_run(conn, items: list[FetchItem], library_root: Path, quality: str, out, plan: Plan | None) -> dict:
    res = {"dry_run": True, "would_fetch": 0, "exists": 0, "conflict": 0, "skipped_dest": 0, "placed": 0, "held_lossy": 0,
           "blocked": 0, "failed": 0, "unrecorded": 0, "no_lossless": 0, "stopped": None, "stopped_on": None,
           "until": None, "remaining": []}
    ext = ext_for_quality(quality)
    out(f"fetch (dry run, quality {quality}): {len(items)} item(s); nothing is downloaded or written. "
        "Re-run with --execute to fetch.")
    later_dups = {c.tidal_track_id for c in plan.collisions if c.kind == "duplicate"} if plan else set()
    fetching: set[str] = set()  # casefolded targets of the items above that would be fetched
    for it in items:
        rel = it.target(ext)
        taken = _occupied(conn, library_root, it, rel)
        if not taken and it.tidal_track_id in later_dups and rel.casefold() in fetching:
            taken = "conflict"  # execute has placed the earlier item by now, so it finds the path taken
        if it.dest == "fiio" and taken != "conflict":  # as at execute: a taken path is a conflict whatever the destination
            state, key = "skip (fiio-only)", "skipped_dest"
        elif taken:
            state, key = ("exists, skip" if taken == "exists" else "conflict"), taken
        else:
            state, key = "would fetch", "would_fetch"
            fetching.add(rel.casefold())
        res[key] += 1
        out(f"  {state:<16} {rel}  [tidal {it.tidal_track_id}, {_fmt_dur(it.duration_s)}, dest {it.dest}]")
    _report_plan(plan, items, out)
    out(f"fetch: {res['would_fetch']} would be fetched, {res['exists']} already exist, {res['conflict']} conflict, "
        f"{res['skipped_dest']} fiio-only skipped")
    return res


def _summary(res: dict, with_fallbacks: bool, label: str = "", to_tidal: bool = False) -> str:
    """The closing 'fetch: ...' line. `to_tidal` (the Soulseek pass of soulseek-first): its misses go on to Tidal, so they
    are counted as 'to try on Tidal' and not as held or 'no lossless found'."""
    held = "" if to_tidal else f"{res['held_lossy']} held (lossy), "
    miss = f"{len(res['missed'])} to try on Tidal" if to_tidal else f"{res['no_lossless']} no lossless found"
    return (f"{label}fetch: {res['placed']} placed, {res['exists']} already existed, {res['conflict']} conflict, " + held +
            (f"{res['via_fallback']} via fallback, {miss}, {res['vpn_down']} vpn down, " if with_fallbacks else "") +
            (f"{res['unrecorded']} placed but not recorded, " if res["unrecorded"] else "") +
            f"{res['blocked']} blocked, {res['failed']} failed, {res['skipped_dest']} fiio-skipped, "
            f"{len(res['remaining']) - (res['stopped_on'] is not None)} not attempted, stopped={res['stopped']}")


def _soulseek_first(conn, session, gate: Gate | None, items: list[FetchItem], staging_dir, library_root, quality: str,
                    verify: bool, http, ffmpeg: str | None, out, plan: Plan | None, fallbacks: list | None,
                    retry_held: bool, hold_lossy: bool) -> dict:
    """`--source soulseek-first`, two passes over `fetch_items`: every item goes to Soulseek first (the 'soulseek' source,
    only the Soulseek fallback), then the items it missed ('no_lossless' / 'held_lossy') go through the normal Tidal flow
    with the other fallbacks, so Soulseek is not searched twice. Without a lossless `quality` or a Soulseek fallback it is
    plain 'tidal'. A Soulseek pass that cannot start (setup problem, e.g. slskd rejects the key) hands every item to Tidal,
    like a VPN that is down. The Tidal pass needs `session` and `gate`; without them (Tidal paused or login failed) it is
    skipped, the misses stay as they are and the result has tidal_skipped (the reason). A Soulseek pass that stopped on a
    dead connection is returned as it is. One 'total' line closes the run."""
    kw = dict(dry_run=False, quality=quality, verify=verify, http=http, ffmpeg=ffmpeg, out=out)
    soulseek = [fb for fb in fallbacks or [] if fb.name == "soulseek"]
    if quality not in LOSSLESS or not soulseek:
        out("fetch: --source soulseek-first needs a lossless quality and the soulseek fallback; using Tidal only")
        return fetch_items(conn, session, gate, items, staging_dir, library_root, plan=plan, fallbacks=fallbacks,
                           retry_held=retry_held, hold_lossy=hold_lossy, source="tidal", **kw)
    have_tidal = session is not None and gate is not None
    res = first = fetch_items(conn, None, None, items, staging_dir, library_root, plan=plan, fallbacks=soulseek,
                              source="soulseek", label="soulseek pass: ", to_tidal=True, **kw)
    if first["stopped"] == "setup" and have_tidal:  # the reason was printed above; Tidal gets everything
        out(f"fetch: the soulseek pass could not start (see above): all {len(items)} track(s) go to Tidal")
        first = {**first, "stopped": None, "remaining": [], "missed": list(items)}
    if first["stopped"] is None and first["missed"]:
        missed = first["missed"]
        if not have_tidal:
            out(f"fetch: the remaining {len(missed)} track(s) were not tried on Tidal (no Tidal session)")
            res = {**first, "tidal_skipped": "no Tidal session"}
        else:
            out(f"fetch: {len(missed)} track(s) Soulseek missed go to Tidal")
            second = fetch_items(conn, session, gate, missed, staging_dir, library_root, fallbacks=[
                fb for fb in fallbacks if fb.name != "soulseek"], retry_held=retry_held, hold_lossy=hold_lossy,
                source="tidal", label="tidal pass: ", **kw)
            # no_lossless / held_lossy: the second pass's own, since it counts again every track the first one missed
            res = {**second, "unsearched": first["unsearched"],
                   "via_fallback": first["via_fallback"] + second.get("via_fallback", 0),
                   "vpn_down": first["vpn_down"] + second.get("vpn_down", 0),
                   "placed_dirs": first["placed_dirs"] + [d for d in second["placed_dirs"] if d not in first["placed_dirs"]]}
            for key in ("placed", "exists", "conflict", "blocked", "failed", "skipped_dest", "unrecorded"):
                res[key] = first[key] + second[key]
    else:
        res = first
    out(_summary(res, True, "total: "))
    return res


def fetch_items(conn: sqlite3.Connection, session, gate: Gate | None, items: list[FetchItem], staging_dir,
                library_root, dry_run: bool = True, quality: str = DEFAULT_QUALITY, verify: bool = True, *,
                http=None, ffmpeg: str | None = None, out=print, plan: Plan | None = None,
                fallbacks: list | None = None, retry_held: bool = False, hold_lossy: bool = False,
                source: str = "tidal", label: str = "", to_tidal: bool = False, cancel=None) -> dict:
    """`cancel` (cancel.py; the plain loop only, not 'soulseek-first'): checked before each item; when set, Cancelled is
    raised with `.result` = the counts so far (stopped 'cancelled', remaining = the items not started). Items already placed
    stay. A download already running is not interrupted. Not a failure: nothing is logged as one.
    Result keys: placed, exists, conflict, held_lossy, blocked, failed, skipped_dest, stopped (None | paused | auth | network |
    setup), until, remaining (items not attempted, including the one a stop happened on). `fallbacks` (fallback.py) are
    tried, in order, for tracks Tidal serves lossy under a lossless request; when any are given the result also has
    via_fallback (placed items whose file came from one), and their check() runs once in the preflight. `retry_held`:
    a track already held in staging asks Tidal again for the planned track instead of going straight to the edition
    probes and fallbacks. `hold_lossy`: keep a lossy download in staging even when the fallbacks were asked and missed
    (without it such a track is 'no_lossless' and nothing is downloaded). Also: unrecorded (placed, ledger insert failed),
    no_lossless, stopped_on (the item a pause or auth stop happened on, also first in remaining). `source`
    'soulseek': `session` and `gate` may be None; only `fallbacks` are used and Tidal is never called; the result also
    has unsearched and missed (the items that ended no_lossless or held_lossy). 'soulseek-first': Soulseek for every
    item, then Tidal for the ones it missed (see _soulseek_first; `session` and `gate` may be None to skip Tidal).
    `label` prefixes the summary line; `to_tidal` (the Soulseek pass of soulseek-first) makes it count the misses as
    'to try on Tidal'. Also tidal_skipped (the reason) when soulseek-first could not ask Tidal for the misses."""
    library_root = Path(library_root)
    if not dry_run:
        reset_peer_failures()  # fallback.py's per-run memory of peers that failed (a run is one call here)
    if dry_run:  # `plan` is the planner's result: its skipped tracks and counts are printed with the items
        return _dry_run(conn, items, library_root, quality, out, plan)
    if source == "soulseek-first":
        return _soulseek_first(conn, session, gate, items, staging_dir, library_root, quality, verify, http, ffmpeg, out,
                               plan, fallbacks, retry_held, hold_lossy)
    staging_dir = Path(staging_dir)
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    res = {"dry_run": False, "placed": 0, "exists": 0, "conflict": 0, "held_lossy": 0, "blocked": 0, "failed": 0,
           "skipped_dest": 0, "unrecorded": 0, "no_lossless": 0, "stopped": None, "stopped_on": None, "until": None,
           "remaining": [], "placed_dirs": []}
    active = list(fallbacks or []) if quality in LOSSLESS else []  # HIGH never calls a fallback
    if source == "soulseek":
        res["unsearched"] = 0  # items that ended held_lossy / no_lossless because Soulseek was off (VPN down)
        res["missed"] = []  # the items that ended held_lossy / no_lossless (soulseek-first sends them to Tidal)
    if fallbacks:
        res.update(via_fallback=0, vpn_down=0)
    problem = _preflight(staging_dir, library_root, verify or bool(active), ffmpeg)  # fallback files are always verified
    for fb in active if not problem else ():
        if found := fb.check():
            problem = f"fallback {fb.name}: {found}"
            break
        if reason := getattr(fb, "disabled", None):  # its VPN is down: only this source is off, the run goes on
            out(f"fallback {fb.name}: off for this run ({reason})")
            log_event(conn, "fetch.vpn_down", fb.name, f"{fb.name} stopped for this run: {reason}",
                      {"source": fb.name, "reason": reason, "stage": "preflight"})
            conn.commit()
        elif ip := getattr(fb, "public_ip", None):  # the VPN's exit address is fine to show; the keys never are
            out(f"fallback {fb.name}: VPN running, public IP {ip}")
            log_event(conn, "fetch.vpn_up", fb.name, f"{fb.name} VPN is running, public IP {ip}",
                      {"source": fb.name, "public_ip": ip})
            conn.commit()
    if problem:
        _report_plan(plan, items, out)  # the plan is already built: say what it decided before the setup error
        out(f"fetch: {problem}")
        return {**res, "stopped": "setup", "remaining": list(items)}
    http = http or requests.Session()
    network_failures = 0
    for i, it in enumerate(items):
        if cancel is not None and cancel.is_set():
            res.update(stopped="cancelled", remaining=list(items[i:]))
            raise Cancelled(result=res)
        if it.dest == "fiio":
            if (taken := _taken(conn, library_root, it, it.target_rel)) and taken[0] == "conflict":
                res["conflict"] += 1  # not fetched here, but a taken path is a conflict whatever the destination
                out(f"  {'conflict':<10} {it.target_rel}  ({taken[1]})")
                continue
            res["skipped_dest"] += 1
            out(f"  skip (fiio-only, not handled yet) {it.target_rel}")
            continue
        try:
            status, note = _fetch_one(conn, session, gate, http, it, staging_dir, library_root, quality, verify, ffmpeg,
                                      active, retry_held, hold_lossy, source)
            res[status] += 1
            if source == "soulseek" and status in ("no_lossless", "held_lossy"):
                res["missed"].append(it)
                if _soulseek_off(active) and it.duration_s is not None:  # no duration: nothing searched even with the VPN up
                    res["unsearched"] += 1
            if status in ("placed", "unrecorded") and it.album_dir not in res["placed_dirs"]:
                res["placed_dirs"].append(it.album_dir)  # for the media-server rescans (cadence/hooks.py)
            if status == "placed" and note.startswith(VIA):
                res["via_fallback"] += 1
            out(f"  {status:<10} {it.target_rel}" + (f"  ({note})" if note else ""))
            network_failures = 0
        except GatePaused as p:
            conn.rollback()
            res.update(stopped="paused", until=p.until.isoformat(), remaining=list(items[i:]), stopped_on=it)
            log_event(conn, "gate.pause", it.target_rel, f"Tidal gate paused during fetch until {p.until.isoformat()}: "
                      f"{p.reason}", {"until": p.until.isoformat()})
            conn.commit()
            break
        except AuthStop as exc:
            conn.rollback()
            res.update(stopped="auth", remaining=list(items[i:]), stopped_on=it)
            log_event(conn, "fetch.error", str(it.tidal_track_id), f"Tidal rejected our login: {exc}")
            conn.commit()
            break
        except Blocked as exc:
            conn.rollback()
            res["blocked"] += 1
            log_event(conn, "fetch.blocked", str(it.tidal_track_id),
                      f"Tidal refused playback (401) for '{it.title}' by {it.artist}: {exc}",
                      {"tidal_track_id": it.tidal_track_id, "path": it.target_rel})
            conn.commit()
            out(f"  blocked    {it.target_rel}")
            network_failures = 0
        except Exception as exc:
            conn.rollback()
            msg = f"{type(exc).__name__}: {_safe_message(exc)}"
            res["failed"] += 1
            log_event(conn, "fetch.failed", str(it.tidal_track_id), f"'{it.title}' by {it.artist}: {msg}",
                      {"tidal_track_id": it.tidal_track_id, "path": it.target_rel})
            conn.commit()
            out(f"  failed     {it.target_rel}  ({msg})")
            network_failures = network_failures + 1 if _is_dead_connection(exc) else 0
            if network_failures >= MAX_NETWORK_FAILURES:
                res.update(stopped="network", remaining=list(items[i + 1:]))
                break
    if fallbacks:
        res["vpn_down"] = sum(1 for fb in active if getattr(fb, "disabled", None))
    _report_plan(plan, items, out)
    out(_summary(res, bool(fallbacks), label, to_tidal))
    for it in res["remaining"]:  # the item a stop happened on was started; it is tried again on the next run
        out(f"  {'stopped on' if it is res['stopped_on'] else 'remaining'} {it.target_rel}")
    return res
