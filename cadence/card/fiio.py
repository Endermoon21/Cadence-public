"""What a file becomes on the FiiO Snowsky Echo Mini card, and building a card-ready copy of the chosen albums.

What the player needs (researched 2026-11; sources in docs/FIIO.md):
- Plays FLAC/WAV/APE up to 24/192, DSD, MP3, WMA, M4A, OGG. No gapless, so nothing is gained by keeping albums as
  one file. Its library holds at most 8,192 tracks, so the plan counts tracks as well as bytes.
- Hi-res brings nothing audible on this player and costs card space and battery, so lossless files go to FLAC
  16-bit at 44.1 or 48 kHz (88.2/176.4 -> 44.1, 96/192 -> 48; SoX resampler, triangular dither). A 24/96 album
  shrinks to about a third. 16/44.1 and 16/48 FLAC are copied as they are. Optional space mode: MP3 V0 (LAME,
  ID3v2.3), roughly 4 times smaller again; lossy library files are copied, never re-encoded.
- Cover art: embedded in the file, JPEG only, square; 500-600 px is the size users report as reliable. Every file
  gets one front cover, re-encoded by ffmpeg as a baseline (not progressive) square JPEG of `cover_px` (600), the
  original padded rather than cropped; cover.jpg goes beside the tracks too (the earlier fiio-format-card did both).
- Tags: unknown or bulky frames have stopped it showing tags and art (GEOB/PRIV in ID3, ID3v2.4 on some files), so
  only TITLE, ARTIST, ALBUM, ALBUMARTIST (always set; the artist list prefers it), TRACKNUMBER, DISCNUMBER (it
  sorts albums by disc, then track, then file name), DATE (the year) and GENRE are written; MP3 gets ID3v2.3.
- Lyrics: a `.lrc` file with the same name beside the track. A library `.lrc` is copied as UTF-8; synced lyrics
  embedded in a tag (LYRICS, SYNCEDLYRICS, UNSYNCEDLYRICS, USLT) with [mm:ss] stamps are written out as one.
- Names keep the library layout (`Artist/Album/NN - Title.ext`, `D2-01 - ...` for multi-disc), already exFAT-safe.

The build writes into a card directory Cadence owns (`card build --out DIR`, dry run unless execute), records every
file it made in DIR/.cadence-card.json, skips what is up to date, and never overwrites a file it did not make. A file
of an album no longer chosen is reported as stale and removed only with prune, and only if Cadence made it. The card
itself is filled from DIR by copying (rsync without --delete); nothing here touches a card."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import mutagen.mp4

from cadence.ledger.db import get_setting, set_setting

STATE = ".cadence-card.json"
SAVE_EVERY = 25                   # state is written after this many new files, and always at the end
FREE_MARGIN = 512 * 1024 ** 2     # the build stops before the card directory's disk has less than this free
MAX_TRACKS = 8192
LOSSLESS_CODECS = {"flac", "alac", "wav", "pcm", "aiff", "ape", "wavpack", "dsd"}
_COVER_NAMES = ("cover", "folder", "front", "album", "albumart")
_LRC_STAMP = re.compile(r"^\s*\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]", re.M)
_KEEP = ("title", "artist", "album", "albumartist", "tracknumber", "discnumber", "date", "genre")


@dataclass(frozen=True)
class Profile:
    format: str = "flac"        # 'flac' (lossless kept, hi-res reduced) | 'mp3' (space mode: MP3 V0)
    max_rate: int = 48000
    bits: int = 16
    cover_px: int = 600
    max_tracks: int = MAX_TRACKS

    @property
    def key(self) -> str:       # changes when an output would come out differently
        return f"v1:{self.format}:{self.max_rate}:{self.bits}:{self.cover_px}"


def profile(conn) -> Profile:
    def num(key, default):
        try:
            return int(get_setting(conn, key) or default)
        except ValueError:
            return default
    fmt = get_setting(conn, "card.format") or "flac"
    return Profile(fmt if fmt in ("flac", "mp3") else "flac", num("card.max_rate", 48000), 16,
                   num("card.cover_px", 600), num("card.max_tracks", MAX_TRACKS))


def set_format(conn, fmt: str) -> None:
    if fmt not in ("flac", "mp3"):
        raise ValueError("card format must be flac or mp3")
    set_setting(conn, "card.format", fmt)
    conn.commit()


# ---- per file: what it becomes ----

def target_rate(rate: int | None, max_rate: int) -> int | None:
    if not rate or rate <= max_rate:
        return rate
    return 44100 if rate % 44100 == 0 else 48000


def action(codec: str | None, lossy: int | None, rate: int | None, bits: int | None, p: Profile) -> str:
    """'copy' (bytes kept, tags and art rewritten when it is FLAC or MP3), 'flac' or 'mp3' (transcoded)."""
    c = (codec or "").lower()
    lossless = lossy == 0 or (lossy is None and c in LOSSLESS_CODECS)
    if not lossless:
        return "copy"
    if p.format == "mp3":
        return "mp3"
    if c != "flac" or (bits or 16) > p.bits or (rate or 0) > p.max_rate:
        return "flac"
    return "copy"


def dest_rel(path: str, act: str) -> str:
    stem, _ = os.path.splitext(path.replace("\\", "/"))
    return f"{stem}.{act}" if act in ("flac", "mp3") else path.replace("\\", "/")


COVER_BYTES = 48 * 1024  # the embedded 600 px cover each card file carries (measured: 35-45 KiB)


def estimate(size: int | None, codec, lossy, rate, bits, duration_s, p: Profile) -> int:
    """Bytes on the card: FLAC scales with bits x rate; MP3 V0 averages about 245 kbit/s; plus the embedded cover."""
    size = size or 0
    act = action(codec, lossy, rate, bits, p)
    if act == "mp3":
        return (int((duration_s or 0) * 245_000 / 8) or size // 4) + COVER_BYTES
    if act == "flac" and rate and bits:
        return int(size * min(1.0, (p.bits * target_rate(rate, p.max_rate)) / (bits * rate))) + COVER_BYTES
    return size + COVER_BYTES


# ---- art ----

def _embedded_art(f) -> bytes | None:
    if isinstance(f, mutagen.flac.FLAC):
        pics = sorted(f.pictures, key=lambda x: x.type != 3)
        return pics[0].data if pics else None
    if f is not None and f.tags is not None:
        if isinstance(f.tags, mutagen.id3.ID3):
            apic = sorted(f.tags.getall("APIC"), key=lambda x: x.type != 3)
            return apic[0].data if apic else None
        if isinstance(f, mutagen.mp4.MP4) and f.tags.get("covr"):
            return bytes(f.tags["covr"][0])
        for key in ("metadata_block_picture",):  # Ogg Vorbis
            if f.tags.get(key):
                try:
                    return mutagen.flac.Picture(base64.b64decode(f.tags[key][0])).data
                except Exception:
                    return None
    return None


def _folder_art(folder: Path) -> bytes | None:
    try:
        names = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
    except OSError:
        return None
    for stem in _COVER_NAMES:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            if p := names.get(stem + ext):
                return p.read_bytes()
    return None


def card_cover(data: bytes, px: int, ffmpeg: str, run=subprocess.run) -> bytes:
    """A square px x px baseline JPEG (ffmpeg's mjpeg encoder writes baseline), the picture fitted and padded black."""
    with tempfile.TemporaryDirectory() as d:
        src, out = Path(d) / "in", Path(d) / "out.jpg"
        src.write_bytes(data)
        run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-frames:v", "1", "-vf",
             f"scale={px}:{px}:force_original_aspect_ratio=decrease:flags=lanczos,"
             f"pad={px}:{px}:(ow-iw)/2:(oh-ih)/2:black,format=yuvj420p", "-q:v", "3", str(out)],
            check=True, capture_output=True)
        return out.read_bytes()


def is_baseline_jpeg(data: bytes) -> bool:
    """True for a JPEG whose first frame marker is SOF0/SOF1 (baseline), False for SOF2 (progressive) or not JPEG."""
    if data[:2] != b"\xff\xd8":
        return False
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return False
        marker = data[i + 1]
        if marker in (0xC0, 0xC1):
            return True
        if marker == 0xC2:
            return False
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return False


# ---- tags and lyrics ----

def _first(tags, key) -> str | None:
    v = tags.get(key) if tags else None
    if isinstance(v, list):
        v = v[0] if v else None
    return str(v).strip() if v not in (None, "") else None


def clean_tags(src_path: Path) -> dict[str, str]:
    """The few tags the player uses, from any format mutagen reads (easy keys)."""
    f = mutagen.File(src_path, easy=True)
    tags = f.tags if f is not None else None
    if isinstance(tags, mutagen.id3.ID3):  # a DSF / DSDIFF: easy mode leaves its ID3 tags as frames
        from cadence import dsd
        tags = dsd.easy_tags(tags)
    out = {k: v for k in _KEEP if (v := _first(tags, k))}
    for k in ("tracknumber", "discnumber"):
        if k in out:
            m = re.match(r"\s*(\d+)", out[k])
            out[k] = str(int(m.group(1))) if m else out.pop(k)
    if "date" in out:
        out["date"] = out["date"][:4] if re.match(r"\d{4}", out["date"]) else out["date"]
    if "albumartist" not in out and "artist" in out:
        out["albumartist"] = out["artist"]
    return out


def lyrics_for(src_path: Path) -> str | None:
    """Synced lyrics for the .lrc beside the card file: the library's own .lrc, else an embedded tag with timestamps."""
    side = src_path.with_suffix(".lrc")
    if side.is_file():
        raw = side.read_bytes()
        for enc in ("utf-8-sig", "utf-16", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            return None
        return text if _LRC_STAMP.search(text) else None
    try:
        f = mutagen.File(src_path)
    except Exception:
        return None
    tags = f.tags if f is not None else None
    cands: list[str] = []
    if isinstance(tags, mutagen.id3.ID3):
        cands = [str(x.text) for x in tags.getall("USLT")]
    elif tags is not None:
        for key in ("SYNCEDLYRICS", "LYRICS", "UNSYNCEDLYRICS", "syncedlyrics", "lyrics", "unsyncedlyrics", "\xa9lyr"):
            try:
                v = tags.get(key)
            except Exception:
                v = None
            if v:
                cands += [str(x) for x in (v if isinstance(v, list) else [v])]
    return next((c for c in cands if _LRC_STAMP.search(c)), None)


def write_tags(path: Path, tags: dict[str, str], cover: bytes | None, px: int) -> None:
    if path.suffix.lower() == ".flac":
        f = mutagen.flac.FLAC(path)
        f.clear_pictures()
        f.delete()
        f = mutagen.flac.FLAC(path)
        for k, v in tags.items():
            f[k.upper()] = v
        if cover:
            pic = mutagen.flac.Picture()
            pic.type, pic.mime, pic.width, pic.height, pic.depth, pic.data = 3, "image/jpeg", px, px, 24, cover
            f.add_picture(pic)
        f.save()
    elif path.suffix.lower() == ".mp3":
        try:
            mutagen.id3.ID3(path).delete()
        except mutagen.id3.ID3NoHeaderError:
            pass
        id3 = mutagen.id3.ID3()
        frames = {"title": mutagen.id3.TIT2, "artist": mutagen.id3.TPE1, "album": mutagen.id3.TALB,
                  "albumartist": mutagen.id3.TPE2, "tracknumber": mutagen.id3.TRCK, "discnumber": mutagen.id3.TPOS,
                  "date": mutagen.id3.TYER, "genre": mutagen.id3.TCON}
        for k, v in tags.items():
            id3.add(frames[k](encoding=1, text=v))  # UTF-16, the v2.3 way to carry non-Latin names
        if cover:
            id3.add(mutagen.id3.APIC(encoding=0, mime="image/jpeg", type=3, desc="", data=cover))
        id3.save(path, v2_version=3)
    elif path.suffix.lower() in (".m4a", ".mp4", ".aac"):
        try:
            f = mutagen.mp4.MP4(path)
        except Exception:
            return  # an ADTS .aac has no MP4 tags to rewrite
        if f.tags is None:
            f.add_tags()
        f.tags.clear()
        atoms = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "albumartist": "aART",
                 "date": "\xa9day", "genre": "\xa9gen"}
        for k, v in tags.items():
            if k in atoms:
                f.tags[atoms[k]] = [v]
            elif k in ("tracknumber", "discnumber"):
                f.tags["trkn" if k == "tracknumber" else "disk"] = [(int(v), 0)]
        if cover:
            f.tags["covr"] = [mutagen.mp4.MP4Cover(cover, imageformat=mutagen.mp4.MP4Cover.FORMAT_JPEG)]
        f.save()
    # other formats (ogg, opus, wma, ...) are copied with their own tags


# ---- the build ----

def _load_state(out: Path) -> dict:
    try:
        return json.loads((out / STATE).read_text())
    except (OSError, ValueError):
        return {}


def _save_state(out: Path, state: dict) -> None:
    tmp = out / (STATE + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    os.replace(tmp, out / STATE)


def _inside(root: Path, rel: str) -> Path | None:
    """root/rel when rel is a plain relative path that stays inside root, else None (a '..' or absolute path in the
    ledger never reaches outside the library or the card directory)."""
    parts = Path(rel).parts
    if not rel or Path(rel).is_absolute() or ".." in parts or (parts and ":" in parts[0]):
        return None
    return root / rel


def _transcode(src: Path, dst: Path, act: str, rate: int | None, p: Profile, ffmpeg: str, run) -> None:
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-map_metadata", "-1"]
    if act == "flac":
        tr = target_rate(rate, p.max_rate)
        cmd += ["-af", "aresample=resampler=soxr:precision=28:dither_method=triangular"
                + (f":osr={tr}" if tr and tr != rate else ""), "-sample_fmt", "s16", "-c:a", "flac",
                "-compression_level", "8"]
    else:
        cmd += ["-af", f"aresample=resampler=soxr:precision=28:osr={target_rate(rate, 48000) or 44100}",
                "-c:a", "libmp3lame", "-q:a", "0", "-id3v2_version", "3"]
    run([*cmd, "-f", act, str(dst)], check=True, capture_output=True)


def _verify(path: Path, duration: float | None, ffmpeg: str, run) -> None:
    r = run([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
    if r.returncode != 0 or (r.stderr or "").strip():
        raise RuntimeError(f"decode check failed: {(r.stderr or '').strip()[:200]}")
    if duration:
        got = mutagen.File(path)
        if got is None or abs(got.info.length - duration) > 1.5:
            raise RuntimeError("length differs from the library file")


def build(conn, library, out_dir, *, execute: bool = False, prune: bool = False, ffmpeg: str | None = None,
          run=subprocess.run, progress=None) -> dict:
    """Make or refresh the card copy of every chosen album that fits. Counts: made, transcoded, up_to_date, foreign
    (a file there that Cadence did not make: left alone), failed, stale (made earlier, album no longer chosen), pruned,
    lyrics, bytes (the card copy's size)."""
    from cadence.card import picks
    library, out = Path(library), Path(out_dir)
    p = profile(conn)
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is needed to build the card copy")
    files = picks.manifest(conn)["files"]
    rows = {r["path"]: r for r in conn.execute(
        "SELECT path, codec, lossy, sample_rate, bit_depth, duration_s, size FROM file")}
    state = _load_state(out) if out.is_dir() else {}
    res = dict(made=0, transcoded=0, up_to_date=0, foreign=0, failed=0, stale=0, pruned=0, lyrics=0, bytes=0,
               would_make=0, no_space=0)
    covers: dict[str, bytes | None] = {}  # album folder -> card cover
    wanted: set[str] = set()
    unsaved = 0
    try:
        for f in files:
            r = rows[f["path"]]
            act = action(r["codec"], r["lossy"], r["sample_rate"], r["bit_depth"], p)
            rel = dest_rel(f["path"], act)
            src, dst = _inside(library, f["path"]), _inside(out, rel)
            if src is None or dst is None:
                res["failed"] += 1
                if progress:
                    progress("failed", f"{f['path']}: not a plain library-relative path")
                continue
            wanted.add(rel)
            try:
                st = src.stat()
            except OSError:
                res["failed"] += 1
                if progress:
                    progress("missing", f["path"])
                continue
            stamp = {"src": f["path"], "src_size": st.st_size, "src_mtime": int(st.st_mtime), "profile": p.key}
            known = state.get(rel)
            if known and {k: known.get(k) for k in stamp} == stamp and dst.is_file():
                res["up_to_date"] += 1
                res["bytes"] += known.get("size") or 0
                continue
            if dst.exists() and not known:
                res["foreign"] += 1
                if progress:
                    progress("foreign", rel)
                continue
            need = estimate(r["size"], r["codec"], r["lossy"], r["sample_rate"], r["bit_depth"], r["duration_s"], p)
            if not execute:
                res["would_make"] += 1
                res["bytes"] += need
                if progress:
                    progress(act, rel)
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(dst.parent).free < need + FREE_MARGIN:
                res["no_space"] = 1
                if progress:
                    progress("failed", f"{rel}: the card directory's disk is nearly full; stopped here")
                break
            tmp = dst.with_name(f".{dst.stem}.part{dst.suffix}")  # same suffix: the tag writer goes by it
            try:
                if act == "copy":
                    shutil.copyfile(src, tmp)
                else:
                    _transcode(src, tmp, act, r["sample_rate"], p, ffmpeg, run)
                    res["transcoded"] += 1
                folder = os.path.dirname(rel)
                if folder not in covers:
                    data = None
                    try:
                        data = _embedded_art(mutagen.File(src)) or _folder_art(src.parent)
                    except Exception:
                        data = _folder_art(src.parent)
                    try:
                        covers[folder] = card_cover(data, p.cover_px, ffmpeg, run) if data else None
                    except Exception:
                        covers[folder] = None  # unreadable art: the track still goes on, without a cover
                write_tags(tmp, clean_tags(src), covers[folder], p.cover_px)
                _verify(tmp, r["duration_s"], ffmpeg, run)
                os.replace(tmp, dst)
            except Exception as exc:
                res["failed"] += 1
                if progress:
                    progress("failed", f"{rel}: {exc}")
                continue
            finally:
                tmp.unlink(missing_ok=True)  # also on Ctrl-C: no half-written file is left for rsync to copy
            state[rel] = {**stamp, "size": dst.stat().st_size}
            res["made"] += 1
            res["bytes"] += state[rel]["size"]
            folder = os.path.dirname(rel)
            if covers.get(folder):
                crel = folder + "/cover.jpg"
                cov = out / crel
                if not cov.exists() or crel in state:
                    cov.write_bytes(covers[folder])
                    state[crel] = {"src": "cover", "size": cov.stat().st_size}
            if (lrc := lyrics_for(src)) is not None:
                lrel = os.path.splitext(rel)[0] + ".lrc"
                lp = out / lrel
                if not lp.exists() or lrel in state:
                    lp.write_text(lrc, encoding="utf-8")
                    state[lrel] = {"src": f["path"], "size": lp.stat().st_size}
                    res["lyrics"] += 1
            unsaved += 1
            if unsaved >= SAVE_EVERY:
                _save_state(out, state)
                unsaved = 0
            if progress:
                progress(act, rel)
    finally:
        if execute and unsaved:
            _save_state(out, state)  # what was made survives an interruption
    if res["no_space"]:
        return res  # an unfinished pass says nothing about what is stale
    keep_dirs = {os.path.dirname(w) for w in wanted}
    keep_stems = {os.path.splitext(w)[0] for w in wanted}
    for rel in sorted(state):
        if rel.endswith("/cover.jpg"):
            gone = os.path.dirname(rel) not in keep_dirs
        elif rel.endswith(".lrc"):
            gone = os.path.splitext(rel)[0] not in keep_stems
        else:
            gone = rel not in wanted
        if not gone:
            continue
        res["stale"] += 1
        if prune and execute:
            target = _inside(out, rel)
            if target is not None:
                target.unlink(missing_ok=True)
            del state[rel]
            res["pruned"] += 1
            if progress:
                progress("pruned", rel)
        elif progress:
            progress("stale", rel)
    if execute and out.is_dir():
        _save_state(out, state)
    return res

