"""The portable players you can make a card for.

A device says what the player plays natively (so what gets copied untouched, and what gets reduced or transcoded), its
cover size, its library limits and how it finds out about new files.

Everything you can change lives in settings named `card.<device id>.<name>`. That way each player keeps its own format,
budget, default and so on. The one global setting is `card.device`, which is the player the card commands act on. The
research and sources are in docs/HIBY.md and docs/FIIO.md.
"""
from __future__ import annotations

from dataclasses import dataclass

from cadence.ledger.db import get_setting, log_event, set_setting

GIB = 1024 ** 3
DEVICE_KEY = "card.device"


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    max_rate: int               # lossless above this rate is resampled down
    max_bits: int               # lossless above this bit depth is reduced
    copy_codecs: frozenset      # lossless codecs copied byte for byte (tags and art rewritten)
    cover_px: int
    max_tracks: int
    track_warn: int | None      # a documented smaller library limit: warn above it, never cap at it
    default_budget: int
    playlists: bool
    refresh_hint: str

    @property
    def hires_text(self) -> str:
        if self.max_bits >= 32:
            return (f"FLAC and ALAC kept as they are up to {self.max_bits}-bit/{self.max_rate // 1000} kHz; "
                    "WAV, AIFF, APE and WavPack become FLAC")
        return "FLAC, hi-res reduced to 16-bit 44.1/48 kHz"


DEVICES = {
    "hiby_r3proii": Device(
        "hiby_r3proii", "HiBy R3 Pro II", 384000, 32, frozenset({"flac", "alac"}), 480, 50000, 5800, 230 * GIB, True,
        "Eject the card and put it in the player. With Automatic scan on it rescans the card by itself; otherwise "
        "run a library scan from the Playback settings."),
    "fiio": Device(
        "fiio", "FiiO Echo Mini", 48000, 16, frozenset({"flac"}), 600, 8192, None, 115 * GIB, False,
        "Eject the card, then choose 'Update media library' on the player"),
}
DEFAULT_DEVICE = "hiby_r3proii"


def device(conn) -> Device:
    return DEVICES.get(get_setting(conn, DEVICE_KEY) or "", DEVICES[DEFAULT_DEVICE])


def set_device(conn, device_id: str) -> Device:
    if device_id not in DEVICES:
        raise ValueError(f"unknown player '{device_id}' (choose one of: {', '.join(DEVICES)})")
    set_setting(conn, DEVICE_KEY, device_id)
    log_event(conn, "card.device", device_id, f"Card player: {DEVICES[device_id].label}", {"device": device_id})
    conn.commit()
    return DEVICES[device_id]


def setting_key(dev: Device, name: str) -> str:
    return f"card.{dev.id}.{name}"
