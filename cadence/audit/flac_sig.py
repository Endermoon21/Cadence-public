"""Scans FLAC signatures without changing anything.

It reads the first 42 bytes of every .flac under a folder: the `fLaC` magic and the STREAMINFO block. The last 16 bytes
of that block are the MD5 of the decoded audio. If it's all zeros, the encoder never wrote a signature, so a later
`flac -t` can't prove the file is intact. With `deep=True` it also runs `flac -t -s`, if you have the binary.

Nothing here writes to, renames or repairs an audio file. The CSV is optional, and it won't replace a file that's
already there.
"""
from __future__ import annotations

import csv
import os
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

HEADER = 4 + 4 + 34  # magic + block header + STREAMINFO
STATUSES = ("ok", "no-signature", "bad-header", "truncated", "unreadable", "test-failed")


@dataclass
class Row:
    path: str
    status: str
    sample_rate: int = 0
    bit_depth: int = 0
    channels: int = 0
    seconds: float = 0.0
    detail: str = ""


def parse_streaminfo(head: bytes) -> tuple[Row, bool] | None:
    """(facts, md5_present) from the first bytes of a FLAC, or None when it is not FLAC / STREAMINFO."""
    if len(head) < HEADER or head[:4] != b"fLaC" or (head[4] & 0x7F) != 0 or int.from_bytes(head[5:8], "big") != 34:
        return None
    info = head[8:42]
    bits = int.from_bytes(info[10:18], "big")
    rate, channels, depth, total = bits >> 44, ((bits >> 41) & 7) + 1, ((bits >> 36) & 31) + 1, bits & ((1 << 36) - 1)
    row = Row("", "ok", rate, depth, channels, round(total / rate, 1) if rate else 0.0)
    return row, any(info[18:34])


def scan_file(path: Path, *, deep: bool = False, flac: str | None = None) -> Row:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(HEADER)
    except OSError as e:
        return Row(str(path), "unreadable", detail=e.strerror or "cannot open")
    parsed = parse_streaminfo(head)
    if parsed is None:
        status = "truncated" if size < HEADER else "bad-header"
        return Row(str(path), status, detail="not a FLAC stream" if status == "bad-header" else f"{size} bytes")
    row, has_md5 = parsed
    row.path = str(path)
    if row.sample_rate == 0:
        row.status, row.detail = "bad-header", "sample rate is 0"
    elif not has_md5:
        row.status, row.detail = "no-signature", "STREAMINFO MD5 is all zeros"
    if deep and flac and row.status in ("ok", "no-signature"):
        r = subprocess.run([flac, "-t", "-s", "--", str(path)], capture_output=True, text=True)
        if r.returncode:
            row.status, row.detail = "test-failed", (r.stderr.strip().splitlines() or ["flac -t failed"])[-1][:200]
    return row


def walk(root: Path) -> Iterator[Path]:
    """Every .flac below root, never following symlinks."""
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        for n in sorted(files):
            p = Path(dirpath) / n
            if n.lower().endswith(".flac") and not p.is_symlink():
                yield p


def scan(root: Path, *, deep: bool = False) -> list[Row]:
    flac = shutil.which("flac") if deep else None
    return [scan_file(p, deep=deep, flac=flac) for p in walk(root)]


def write_csv(rows: list[Row], dest: Path, root: Path | None = None) -> None:
    """Create dest; raises FileExistsError rather than replace anything."""
    with open(dest, "x", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["path", "status", "sample_rate", "bit_depth", "channels", "seconds", "detail"])
        for r in rows:
            p = os.path.relpath(r.path, root) if root else r.path
            w.writerow([p, r.status, r.sample_rate, r.bit_depth, r.channels, r.seconds, r.detail])


def summary(rows: list[Row]) -> str:
    counts = {s: sum(r.status == s for r in rows) for s in STATUSES}
    bits = ", ".join(f"{n} {s}" for s, n in counts.items() if n)
    return f"flac-check: {len(rows)} file(s): {bits or 'none found'}"
