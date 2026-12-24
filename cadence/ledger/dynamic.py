"""Dynamic range (DR) of your library files, so you can tell a dynamic master from a brick-walled one.

It's the DR number of the foobar / Pleasurize meter, worked out from ffmpeg astats on 3 s blocks of a mono mix: the second
highest block peak against the RMS of the loudest 20% of blocks (+3 dB, the meter's sine reference). ffmpeg has its own
drmeter filter, but it gives no value or nonsense on simple signals, so it isn't used.

Mixing to mono makes this an approximation of the per-channel meter. It's close enough to rank masters. Roughly, DR 12+ is
very dynamic, 8-11 is typical, and 7 and under is loudness-war compressed. Files are only read.
"""
from __future__ import annotations

import math
import re
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

BRICKWALLED = 7.0  # an album averaging at or under this is flagged
BLOCK = 132300  # 3 s at 44.1 kHz (audio is resampled to 44.1 kHz for the measurement)
MIN_BLOCKS = 5  # under 15 s there is no "loudest 20%" to speak of
_LINE = re.compile(r"lavfi\.astats\.Overall\.(Peak|RMS)_level=(-?inf|-?[\d.]+)")


def dr_from_blocks(peaks_db: list[float], rms_db: list[float]) -> float | None:
    """DR from per-block peak and RMS levels (dBFS); None when there are too few blocks or only silence."""
    if len(peaks_db) < MIN_BLOCKS or len(rms_db) != len(peaks_db):
        return None
    peak2 = sorted(peaks_db)[-2]
    loud = sorted(rms_db)[-max(1, round(len(rms_db) * 0.2)):]
    if peak2 == float("-inf") or all(r == float("-inf") for r in loud):
        return None
    power = sum(10 ** (r / 10) for r in loud if r != float("-inf")) / len(loud)
    return max(0.0, round(peak2 - (10 * math.log10(power) + 3.01), 1))  # a limited signal can dip below 0


def measure(path: Path, ffmpeg: str, run=subprocess.run) -> float | None:
    """The file's DR, or None when it cannot be measured (shorter than 15 s, silent, unreadable)."""
    chain = (f"aformat=sample_fmts=flt:channel_layouts=mono,aresample=44100,asetnsamples=n={BLOCK}:p=0,"
             "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level+Peak_level,"
             "ametadata=mode=print:file=-")
    r = run([ffmpeg, "-hide_banner", "-nostats", "-v", "error", "-i", str(path), "-af", chain, "-f", "null", "-"],
            capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        return None
    peaks, rms = [], []
    for kind, value in _LINE.findall(r.stdout or ""):
        (peaks if kind == "Peak" else rms).append(float("-inf") if value.endswith("inf") else float(value))
    if len(peaks) > MIN_BLOCKS:  # the last block is a partial one: leave it out, as the meter does
        peaks, rms = peaks[:-1], rms[:-1]
    return dr_from_blocks(peaks, rms)


def scan(conn: sqlite3.Connection, library_root: Path, ffmpeg: str, artist_id: int | None = None,
         limit: int | None = None, remeasure: bool = False, run=subprocess.run, progress=None) -> dict:
    """Measure lossless files that have no DR yet (all of them with `remeasure`), committing each. Files missing on disk
    are counted, never touched. Returns {measured, unmeasurable, missing}."""
    q = ("SELECT id, path FROM file WHERE lossy IS NOT 1 AND (? IS NULL OR artist_id = ?)"
         + ("" if remeasure else " AND dr_measured_at IS NULL") + " ORDER BY path")
    rows = conn.execute(q, (artist_id, artist_id)).fetchall()[:limit] if limit else \
        conn.execute(q, (artist_id, artist_id)).fetchall()
    out = {"measured": 0, "unmeasurable": 0, "missing": 0}
    for r in rows:
        p = library_root / r["path"]
        if not p.is_file():
            out["missing"] += 1
            continue
        dr = measure(p, ffmpeg, run)
        conn.execute("UPDATE file SET dr = ?, dr_measured_at = ? WHERE id = ?",
                     (dr, datetime.now(timezone.utc).isoformat(timespec="seconds"), r["id"]))
        conn.commit()
        out["measured" if dr is not None else "unmeasurable"] += 1
        if progress:
            progress(r["path"], dr)
    return out


def album_report(conn: sqlite3.Connection, artist_id: int | None = None) -> list[dict]:
    """Per library album folder: average and lowest DR of its measured files, worst first."""
    rows = conn.execute(
        "SELECT f.path, f.dr FROM file f WHERE f.dr IS NOT NULL AND (? IS NULL OR f.artist_id = ?)",
        (artist_id, artist_id)).fetchall()
    albums: dict[str, list[float]] = {}
    for r in rows:
        albums.setdefault(r["path"].rsplit("/", 1)[0], []).append(r["dr"])
    out = [{"album": a, "files": len(v), "dr": round(sum(v) / len(v), 1), "min": min(v),
            "brickwalled": sum(v) / len(v) <= BRICKWALLED} for a, v in albums.items()]
    return sorted(out, key=lambda x: (x["dr"], x["album"]))


def edition_report(conn: sqlite3.Connection, artist_id: int | None = None) -> list[dict]:
    """Recordings owned as more than one measured file (e.g. an original and a remaster): their DR side by side, the
    most dynamic first, so you can see which master to keep playing."""
    rows = conn.execute(
        "SELECT COALESCE(r.canon_id, r.id) AS cluster, r.title, f.path, f.dr FROM file f "
        "JOIN recording r ON r.id = f.recording_id WHERE f.dr IS NOT NULL AND (? IS NULL OR f.artist_id = ?) "
        "ORDER BY cluster, f.dr DESC", (artist_id, artist_id)).fetchall()
    groups: dict[int, list] = {}
    for r in rows:
        groups.setdefault(r["cluster"], []).append(r)
    return [{"title": g[0]["title"], "files": [(r["path"], r["dr"]) for r in g], "spread": g[0]["dr"] - g[-1]["dr"]}
            for g in groups.values() if len(g) > 1]
