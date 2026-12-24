"""Fills in a missing year, genre and cover tag on one audio file, and never changes one that's already there.

`probe` says what a file has. `fill` only adds what's empty (an existing date, genre or picture is left exactly as it is) and
returns what it added. FLAC, MP3 and M4A get written. Any other format (Ogg, Opus, WAV, DSD ...) is reported as unsupported
and left alone. The write is in place through mutagen, so only the tag blocks change and the audio isn't re-encoded.
"""
from __future__ import annotations

from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp4

SUPPORTED = {".flac", ".mp3", ".m4a", ".mp4"}


class Unsupported(Exception):
    """The file's format has no writer here (or mutagen cannot open it)."""


def _text(v) -> str | None:
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def _open(path: Path):
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise Unsupported(f"{ext or 'no extension'} files are not written")
    try:
        if ext == ".flac":
            return mutagen.flac.FLAC(path)
        if ext == ".mp3":
            try:
                return mutagen.id3.ID3(path)
            except mutagen.id3.ID3NoHeaderError:
                return mutagen.id3.ID3()
        return mutagen.mp4.MP4(path)
    except Exception as exc:  # a damaged or odd file: never raise anything else out of here
        raise Unsupported(f"cannot read it ({type(exc).__name__})") from None


def _facts(f, ext: str) -> dict:
    if ext == ".flac":
        return {"date": _text(f.get("date")) or _text(f.get("year")), "genre": _text(f.get("genre")),
                "art": bool(f.pictures)}
    if ext == ".mp3":
        return {"date": _text(f.get("TDRC").text if f.get("TDRC") else None) or _text(f.get("TYER").text if f.get("TYER") else None),
                "genre": _text(f.get("TCON").text if f.get("TCON") else None), "art": bool(f.getall("APIC"))}
    tags = f.tags or {}
    return {"date": _text(tags.get("\xa9day")), "genre": _text(tags.get("\xa9gen")), "art": bool(tags.get("covr"))}


def probe(path: Path) -> dict:
    """{date, genre, art} of a file (None / False for what it lacks). Raises Unsupported."""
    return _facts(_open(path), path.suffix.lower())


def fill(path: Path, *, date: str | None = None, genre: str | None = None, cover: bytes | None = None,
         cover_kind: str = "jpg") -> dict:
    """Add the given date / genre / cover to a file where it has none. Returns {"date": new, "genre": new, "art": True} for
    what was added (an empty dict when nothing was missing, and then the file is not touched). Raises Unsupported."""
    ext = path.suffix.lower()
    f = _open(path)
    have = _facts(f, ext)
    added: dict = {}
    if date and not have["date"]:
        added["date"] = date
    if genre and not have["genre"]:
        added["genre"] = genre
    if cover and not have["art"]:
        added["art"] = True
    if not added:
        return {}
    mime = "image/png" if cover_kind == "png" else "image/jpeg"
    if ext == ".flac":
        if "date" in added:
            f["date"] = [added["date"]]
        if "genre" in added:
            f["genre"] = [added["genre"]]
        if "art" in added:
            pic = mutagen.flac.Picture()
            pic.type, pic.mime, pic.data = 3, mime, cover
            f.add_picture(pic)
        f.save(path)
    elif ext == ".mp3":
        v23 = getattr(f, "version", (2, 4, 0))[:2] == (2, 3)
        if "date" in added:
            f.add((mutagen.id3.TYER if v23 else mutagen.id3.TDRC)(encoding=3 if not v23 else 1,
                                                                   text=added["date"][:4] if v23 else added["date"]))
        if "genre" in added:
            f.add(mutagen.id3.TCON(encoding=3 if not v23 else 1, text=added["genre"]))
        if "art" in added:
            f.add(mutagen.id3.APIC(encoding=0, mime=mime, type=3, desc="", data=cover))
        f.save(path, v2_version=3 if v23 else 4)
    else:
        if f.tags is None:
            f.add_tags()
        if "date" in added:
            f.tags["\xa9day"] = [added["date"]]
        if "genre" in added:
            f.tags["\xa9gen"] = [added["genre"]]
        if "art" in added:
            fmt = mutagen.mp4.MP4Cover.FORMAT_PNG if cover_kind == "png" else mutagen.mp4.MP4Cover.FORMAT_JPEG
            f.tags["covr"] = [mutagen.mp4.MP4Cover(cover, imageformat=fmt)]
        f.save()
    return added
