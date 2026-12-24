"""DSD audio (Direct Stream Digital, the SACD format): .dsf and .dff (DSDIFF) files.

DSD is 1-bit audio at a very high rate. DSD64 is 2.8224 MHz (64 x 44.1 kHz), DSD128 is twice that, and so on. It's
lossless. Both containers carry their tags as ID3v2 (at the end of the file for DSF, in an "ID3 " chunk for DSDIFF).
mutagen reads and writes them, and ffmpeg decodes both.

Two things are left out. A DST-compressed DSDIFF (ffmpeg decodes it, but players often don't), and SACD .iso images,
which hold a whole disc and need sacd_extract to become tracks.

This module only knows the format: the extensions, the quality label, and the tags as plain names. What Cadence does with
DSD files is decided where they're fetched and built.
"""
from __future__ import annotations

import os
from pathlib import Path

import mutagen.id3

EXTENSIONS = (".dsf", ".dff")
DSD64 = 2822400  # 64 x 44.1 kHz
CODEC = "dsd"    # the `file.codec` value of a DSD file

# Plain tag names (as FLAC and mutagen's easy keys spell them) -> the ID3 frame that holds each.
_FRAMES = {"title": "TIT2", "artist": "TPE1", "albumartist": "TPE2", "album": "TALB", "tracknumber": "TRCK",
           "discnumber": "TPOS", "date": "TDRC", "genre": "TCON", "isrc": "TSRC"}
_MB_TRACK = "UFID:http://musicbrainz.org"


def is_dsd(name: str | os.PathLike) -> bool:
    """True for a file name (or a Soulseek path with backslashes) ending in .dsf or .dff, in any case."""
    return os.path.splitext(str(name).replace("\\", "/"))[1].lower() in EXTENSIONS


def label(sample_rate: int | None) -> str:
    """'DSD64', 'DSD128', 'DSD256' ... from the 1-bit rate; plain 'DSD' when the rate is unknown or not a multiple of
    44.1 kHz (a 48 kHz family DSD such as 3.072 MHz is named by its multiple of 48 kHz)."""
    if not sample_rate:
        return "DSD"
    for base in (44100, 48000):
        if sample_rate % base == 0 and sample_rate // base >= 64:
            return f"DSD{sample_rate // base}"
    return "DSD"


def open_file(path: Path):
    """The mutagen object of a .dsf or .dff (DSF or DSDIFF), chosen by extension. Raises what mutagen raises."""
    import mutagen.dsdiff
    import mutagen.dsf
    return mutagen.dsf.DSF(path) if Path(path).suffix.lower() == ".dsf" else mutagen.dsdiff.DSDIFF(path)


def easy_tags(tags) -> dict[str, list[str]]:
    """{name: [values]} for the tags Cadence reads (title, artist, albumartist, album, tracknumber, discnumber, date,
    genre, isrc, musicbrainz_trackid) out of a DSD file's ID3 tags; {} when it has none."""
    out: dict[str, list[str]] = {}
    if not isinstance(tags, mutagen.id3.ID3):
        return out
    for name, frame in _FRAMES.items():
        f = tags.get(frame)
        if f is not None and getattr(f, "text", None):
            out[name] = [str(t) for t in f.text if str(t).strip()]
    ufid = tags.get(_MB_TRACK)
    if ufid is not None and ufid.data:
        out["musicbrainz_trackid"] = [ufid.data.decode("ascii", "replace")]
    return {k: v for k, v in out.items() if v}


def set_tags(audio, values: dict[str, str]) -> None:
    """Set these plain-named tags (see _FRAMES) on a DSF/DSDIFF object, replacing those frames and leaving every
    other frame (cover art, lyrics) as it is. The caller saves."""
    if audio.tags is None:
        audio.add_tags()
    for name, value in values.items():
        frame = _FRAMES[name]
        audio.tags.delall(frame)
        audio.tags.add(getattr(mutagen.id3, frame)(encoding=3, text=[value]))
