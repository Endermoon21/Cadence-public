"""Is this FLAC really lossless, or is it a lossy file (MP3, Opus, Vorbis ...) re-encoded as FLAC?

Lossy encoders throw away the top of the spectrum above a fixed cutoff (MP3 128k ~16 kHz, 320k ~20 kHz, Opus 20 kHz). So a
transcode shows a cliff: the level above some frequency drops by tens of dB within a kHz or two. Real recordings roll off
gradually.

The level above each probe frequency is measured with ffmpeg alone (a steep high-pass cascade, then astats), on a stretch
from the middle of the track, so there's no extra dependency. Measured on pink noise, a real FLAC drops under 6 dB across
any 2 kHz window from 15 to 21 kHz. MP3 128k-320k and Opus 160k transcodes drop 30-50 dB.

The catch is that this is evidence, not proof. A real recording whose master was low-passed can look like a transcode. So
it's only used where a wrong file is likely and a miss is cheap, which means Soulseek downloads. A rejected file there just
means the next candidate gets tried.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

PROBES_HZ = (15000, 16000, 17000, 18000, 19000, 20000, 21000)
WINDOW = 2  # probes (kHz) across which a drop counts as one cliff
CLIFF_DB = 25.0  # a drop at least this large across WINDOW kHz is a lossy cutoff
SILENT_DB = -100.0  # at or below this the band is empty anyway: no cliff can be read from it
SEGMENT_S = 60  # measured stretch, taken from the middle of the track
_RMS = re.compile(r"RMS level dB:\s*(-?inf|-?[\d.]+)")


@dataclass(frozen=True)
class Spectrum:
    levels: dict[int, float]  # probe Hz -> RMS level (dBFS) of everything above it
    cutoff_hz: int | None  # where the cliff starts, None if there is none

    @property
    def lossy(self) -> bool:
        return self.cutoff_hz is not None

    def summary(self) -> str:
        if self.cutoff_hz is None:
            return "no lossy cutoff"
        lo, hi = self.cutoff_hz, self.cutoff_hz + WINDOW * 1000
        return (f"spectrum falls {self.levels[lo] - self.levels[hi]:.0f} dB between {lo // 1000} and {hi // 1000} kHz "
                "(a lossy encoder's cutoff)")


def _level(ffmpeg: str, path: Path, hz: int, start: float, run) -> float:
    hp = ",".join([f"highpass=f={hz}"] * 4)  # 4 x 2 poles: steep enough that a cutoff is not smeared over the window
    r = run([ffmpeg, "-hide_banner", "-nostats", "-ss", f"{start:.1f}", "-t", str(SEGMENT_S), "-i", str(path),
             "-af", f"aformat=channel_layouts=mono,{hp},astats=measure_perchannel=none:measure_overall=RMS_level",
             "-f", "null", "-"], capture_output=True, text=True, timeout=300)
    m = _RMS.findall(r.stderr or "")
    if r.returncode != 0 or not m:
        raise RuntimeError("spectral check: ffmpeg could not measure the file")
    return float("-inf") if m[-1].endswith("inf") else float(m[-1])


def find_cutoff(levels: dict[int, float]) -> int | None:
    """The lowest probe from which the level falls by CLIFF_DB or more within WINDOW kHz, the band below still having
    sound in it; None when the spectrum only rolls off."""
    hz = sorted(levels)
    for i in range(len(hz) - WINDOW):
        lo, hi = levels[hz[i]], levels[hz[i + WINDOW]]
        if lo > SILENT_DB and lo - hi >= CLIFF_DB:
            return hz[i]
    return None


def analyse(path: Path, ffmpeg: str, duration_s: float | None = None, sample_rate: int | None = None,
            run=subprocess.run) -> Spectrum:
    """Measure `path` (a decodable audio file). Probes at or above Nyquist minus 1 kHz are skipped: a 44.1 kHz file has
    nothing there to measure."""
    nyquist = (sample_rate or 44100) / 2
    probes = [hz for hz in PROBES_HZ if hz <= nyquist - 1000]
    start = max(0.0, (duration_s or 0) / 2 - SEGMENT_S / 2)
    levels = {hz: _level(ffmpeg, path, hz, start, run) for hz in probes}
    return Spectrum(levels, find_cutoff(levels))
