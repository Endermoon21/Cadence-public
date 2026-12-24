"""`cadence scan`: brings the ledger up to date with your library folder. It only reads the library.

Files Cadence placed itself are recorded as it places them. This picks up everything else: files you added by hand or with
another tool, files whose tags or audio were replaced (size or mtime changed), and files that are gone.

A file whose size and mtime match its row isn't opened again, so scanning a library that hasn't changed is just a walk
through the folders. New and changed files are read with mutagen (the same facts the original m1/scan_library.py collected),
upserted through the legacy importer, and then the new ones are linked to recordings.

Rows of files that are gone get reported. They're only removed from the ledger with forget_missing (the files themselves are
never touched, they're already gone).
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp4

from cadence import dsd
from cadence.ledger.db import log_event
from cadence.ledger.legacy import import_rows

AUDIO = {".flac", ".m4a", ".mp3", ".opus", ".ogg", ".wav", ".aiff", ".aif", ".dsf", ".dff"}


def _first(tags, *keys):
    if not tags:
        return None
    for k in keys:
        for kk in (k, k.upper(), k.lower()):
            try:
                v = tags.get(kk)
            except (KeyError, ValueError):
                v = None
            if v:
                v = v[0] if isinstance(v, (list, tuple)) else v
                if isinstance(v, tuple):  # MP4 trkn/disk
                    v = v[0]
                return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
    return None


def read(path: Path, rel: str) -> dict:
    """One scan row: path, size, mtime and the audio and tag facts the importer stores."""
    st = path.stat()
    r = {"path": rel, "size": st.st_size, "mtime": int(st.st_mtime), "ext": path.suffix.lower()}
    try:
        if r["ext"] == ".flac":
            a = mutagen.flac.FLAC(path)
            t = a.tags
            r.update(codec="flac", dur=round(a.info.length, 3), sr=a.info.sample_rate, bits=a.info.bits_per_sample,
                     art=bool(a.pictures))
            r.update(title=_first(t, "title"), artist=_first(t, "artist"),
                     albumartist=_first(t, "albumartist", "album artist"), album=_first(t, "album"),
                     track=_first(t, "tracknumber"), disc=_first(t, "discnumber"), date=_first(t, "date", "year"),
                     isrc=_first(t, "isrc"), mb_track=_first(t, "musicbrainz_trackid"))
        elif r["ext"] == ".m4a":
            a = mutagen.mp4.MP4(path)
            t = a.tags or {}
            r.update(codec=str(a.info.codec), dur=round(a.info.length, 3), sr=a.info.sample_rate,
                     bits=a.info.bits_per_sample if str(a.info.codec) == "alac" else None, br=a.info.bitrate,
                     art="covr" in t)
            r.update(title=_first(t, "\xa9nam"), artist=_first(t, "\xa9ART"), albumartist=_first(t, "aART"),
                     album=_first(t, "\xa9alb"), track=_first(t, "trkn"), disc=_first(t, "disk"),
                     date=_first(t, "\xa9day"), isrc=_first(t, "----:com.apple.iTunes:ISRC"),
                     mb_track=_first(t, "----:com.apple.iTunes:MusicBrainz Track Id"))
        elif r["ext"] in dsd.EXTENSIONS:  # ID3 tags, which mutagen's easy mode does not map for DSF / DSDIFF
            a = dsd.open_file(path)
            t = dsd.easy_tags(a.tags)
            r.update(codec=dsd.CODEC, dur=round(a.info.length, 3), sr=a.info.sample_rate, bits=1,
                     art=isinstance(a.tags, mutagen.id3.ID3) and bool(a.tags.getall("APIC")))
            r.update(title=_first(t, "title"), artist=_first(t, "artist"), albumartist=_first(t, "albumartist"),
                     album=_first(t, "album"), track=_first(t, "tracknumber"), disc=_first(t, "discnumber"),
                     date=_first(t, "date"), isrc=_first(t, "isrc"), mb_track=_first(t, "musicbrainz_trackid"))
        else:
            a = mutagen.File(path, easy=True)
            if a is None:
                raise ValueError("not an audio file mutagen reads")
            kind = type(a).__name__.lower()
            codec = {"mp3": "mp3", "easymp3": "mp3", "oggopus": "opus", "oggvorbis": "vorbis", "wave": "pcm",
                     "aiff": "pcm"}.get(kind, kind)
            r.update(codec=codec, dur=round(a.info.length, 3), sr=getattr(a.info, "sample_rate", None),
                     bits=getattr(a.info, "bits_per_sample", None) if codec == "pcm" else None,
                     br=getattr(a.info, "bitrate", None) if codec != "pcm" else None)
            t = a.tags
            r.update(title=_first(t, "title"), artist=_first(t, "artist"), albumartist=_first(t, "albumartist"),
                     album=_first(t, "album"), track=_first(t, "tracknumber"), disc=_first(t, "discnumber"),
                     date=_first(t, "date"), isrc=_first(t, "isrc"))
    except Exception as exc:
        r["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return r


def walk(library: Path):
    """Library-relative paths of audio files, sorted; hidden folders and files (and macOS ._ files) skipped."""
    for d, dirs, files in os.walk(library):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or os.path.splitext(name)[1].lower() not in AUDIO:
                continue
            yield os.path.relpath(os.path.join(d, name), library).replace(os.sep, "/")


def scan(conn: sqlite3.Connection, library, *, execute: bool = False, forget_missing: bool = False,
         progress=None) -> dict:
    """{new, changed, unchanged, gone, unreadable, forgotten, imported: importer stats, linked: linker stats}."""
    from cadence.catalog.link import link_files
    library = Path(library)
    if not library.is_dir():
        raise FileNotFoundError(f"library folder not found: {library}")
    known = {r["path"]: (r["size"], r["mtime"]) for r in conn.execute("SELECT path, size, mtime FROM file")}
    res = {"new": 0, "changed": 0, "unchanged": 0, "gone": 0, "unreadable": 0, "forgotten": 0}
    rows, seen = [], set()
    for rel in walk(library):
        seen.add(rel)
        try:
            st = (library / rel).stat()
        except OSError:
            continue
        old = known.get(rel)
        if old is not None and old == (st.st_size, int(st.st_mtime)):
            res["unchanged"] += 1
            continue
        kind = "new" if old is None else "changed"
        res[kind] += 1
        if progress:
            progress(kind, rel)
        if execute:
            row = read(library / rel, rel)
            if "error" in row:
                res["unreadable"] += 1
                if progress:
                    progress("unreadable", f"{rel}: {row['error']}")
            rows.append(row)  # an unreadable file is still recorded (path, size), as the original scan did
    gone = sorted(p for p in known if p not in seen)
    res["gone"] = len(gone)
    for rel in gone:
        if progress:
            progress("gone", rel)
    if not execute:
        return res
    res["imported"] = import_rows(conn, rows)
    if forget_missing and gone:
        for i in range(0, len(gone), 500):
            chunk = gone[i:i + 500]
            conn.execute(f"DELETE FROM file WHERE path IN ({','.join('?' * len(chunk))})", chunk)
        res["forgotten"] = len(gone)
    log_event(conn, "scan", None, f"scan: {res['new']} new, {res['changed']} changed, {res['gone']} gone"
              + (f" ({res['forgotten']} forgotten)" if res["forgotten"] else ""),
              {k: v for k, v in res.items() if isinstance(v, int)} | {"gone_paths": gone[:200]})
    conn.commit()
    res["linked"] = link_files(conn)
    conn.commit()
    return res
