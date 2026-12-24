"""Works out what each file becomes on the player's card, and builds a card-ready copy of the albums you picked.

The player is whichever device is current (cadence/card/devices.py: HiBy R3 Pro II by default, or the FiiO Snowsky Echo
Mini). The notes below are about the FiiO, since that's what the reduction rules were first written for. The HiBy plays
up to 32-bit/384 kHz FLAC and ALAC natively, so those are copied untouched for it (docs/HIBY.md), and it gets m3u8
playlists too.

What the FiiO needs (researched 2026-11, sources in docs/FIIO.md):
- It plays FLAC/WAV/APE up to 24/192, DSD, MP3, WMA, M4A and OGG. It has no gapless, so you gain nothing by keeping an
  album as one file. Its library holds at most 8,192 tracks, so the plan counts tracks as well as bytes.
- Hi-res doesn't sound any different on this player, and it costs card space and battery. So lossless files go to FLAC
  16-bit at 44.1 or 48 kHz (88.2/176.4 -> 44.1, 96/192 -> 48; SoX resampler, triangular dither). A 24/96 album shrinks
  to about a third. 16/44.1 and 16/48 FLAC are copied as they are. There's an optional space mode, MP3 V0 (LAME,
  ID3v2.3), which is roughly 4 times smaller again. Lossy library files are copied, never re-encoded.
- Cover art: embedded in the file, JPEG only, square. 500-600 px is the size people say is reliable. Every file gets one
  front cover, re-encoded by ffmpeg as a baseline (not progressive) square JPEG of `cover_px` (600), with the original
  padded rather than cropped. cover.jpg goes beside the tracks too (the earlier fiio-format-card did both).
- Tags: unknown or bulky frames have stopped it showing tags and art (GEOB/PRIV in ID3, ID3v2.4 on some files). So the
  only ones written are TITLE, ARTIST, ALBUM, ALBUMARTIST (always set, because the artist list prefers it),
  TRACKNUMBER, DISCNUMBER (it sorts albums by disc, then track, then file name), DATE (the year) and GENRE. MP3 gets
  ID3v2.3.
- Lyrics: a `.lrc` file with the same name beside the track. A `.lrc` from your library is copied as UTF-8. Synced
  lyrics embedded in a tag (LYRICS, SYNCEDLYRICS, UNSYNCEDLYRICS, USLT) with [mm:ss] stamps are written out as one.
- Names keep the library layout (`Artist/Album/NN - Title.ext`, `D2-01 - ...` for multi-disc), which is already
  exFAT-safe.

The build writes into a card folder that Cadence owns (`card build --out DIR`, a dry run unless you execute). It records
every file it made in DIR/.cadence-card.json, skips what's up to date, and never overwrites a file it didn't make. If an
album isn't chosen any more, its files are reported as stale. They're only removed with prune, and only if Cadence made
them. You fill the card itself by copying from DIR (rsync without --delete). Nothing here touches a card.
"""
from __future__ import annotations

import base64
import json
import os
import re
import hashlib
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import mutagen.mp4

from cadence.card import devices, podcast_tags
from cadence.ledger.db import get_setting, set_setting

STATE = ".cadence-card.json"
PLAYLIST_DIR = "playlist_data"
PLAYLIST_STATE = ".cadence-playlists.json"   # beside the playlists, NOT in STATE: the Mac helper treats STATE's files
                                             # as files under the card's Music folder
SAVE_EVERY = 25                   # state is written after this many new files, and always at the end
FREE_MARGIN = 20 * 1024 ** 3      # the build stops before the card directory's disk has less than this free (the
                                  # card copy shares a pool with the ledger and appdata; HiBy hi-res is big)
PODCAST_CARD = "Podcasts"         # where an episode ends up on the card (the card's top level, NOT in Music/); the manifest paths say so
PODCASTS_DIR_ENV = "CADENCE_CARD_PODCASTS_DIR"   # the podcast build folder; default: card-podcasts beside the card directory
PODCASTS_DIR_NAME = "card-podcasts"
PODCAST_STATE = ".cadence-podcasts.json"         # in that folder, written last: what the Mac helper copies (version 1)
PODCAST_ART_CACHE = ".art-cache"                 # in that folder: converted covers, by hash (safe to delete)
PODCAST_SAVE_EVERY = 25                          # the manifest is also written after this many new files, so an interrupted build resumes
PODCAST_PART = re.compile(r"\.cadence-[0-9a-f]{8}(\.[A-Za-z0-9]{1,5})?")   # a temp file's name (see _part_name)
PODCAST_ENTRY_KEYS = ("tag_sig", "tag_fail", "src_size", "src_mtime")   # extra manifest keys of a tagged copy or a cover.jpg
MAX_TRACKS = 8192
LOSSLESS_CODECS = {"flac", "alac", "wav", "pcm", "aiff", "ape", "wavpack", "dsd"}
_COVER_NAMES = ("cover", "folder", "front", "album", "albumart")
_LRC_STAMP = re.compile(r"^\s*\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]", re.M)
_KEEP = ("title", "artist", "album", "albumartist", "tracknumber", "discnumber", "date", "genre")


@dataclass(frozen=True)
class Profile:                  # the defaults are the FiiO's
    format: str = "flac"        # 'flac' (lossless kept, hi-res reduced) | 'mp3' (space mode: MP3 V0)
    max_rate: int = 48000
    bits: int = 16              # the device's max_bits
    cover_px: int = 600
    max_tracks: int = MAX_TRACKS
    device: str = "fiio"
    max_bits: int = 16
    copy_codecs: frozenset = field(default_factory=lambda: frozenset({"flac"}))
    playlists: bool = False
    dest: str = "Music"         # the card folder the Mac helper copies into; playlists point at it
    dest_invalid: str = ""      # the setting's value when it was not a plain relative path (dest fell back to Music)

    @property
    def key(self) -> str:       # changes when an output would come out differently
        return f"v2:{self.device}:{self.format}:{self.max_rate}:{self.bits}:{self.cover_px}"


def profile(conn) -> Profile:
    dev = devices.device(conn)

    def setting(name):
        return get_setting(conn, devices.setting_key(dev, name))

    def num(name, default):
        try:
            return int(setting(name) or default)
        except ValueError:
            return default
    fmt = setting("format") or "flac"
    dest, bad = setting("dest"), ""
    if dest is None:
        dest = "Music"
    else:
        dest = dest.rstrip("/")
        parts = dest.split("/") if dest else []
        if dest.startswith("/") or "\\" in dest or ":" in dest or any(x in ("", "..") for x in parts):
            dest, bad = "Music", setting("dest")  # as the Mac helper's CARD_DEST: a plain relative path only
    return Profile(fmt if fmt in ("flac", "mp3") else "flac", num("max_rate", dev.max_rate), dev.max_bits,
                   num("cover_px", dev.cover_px), num("max_tracks", dev.max_tracks), dev.id, dev.max_bits,
                   dev.copy_codecs, dev.playlists and setting("playlists") != "off",
                   dest, bad)


def set_format(conn, fmt: str) -> None:
    if fmt not in ("flac", "mp3"):
        raise ValueError("card format must be flac or mp3")
    set_setting(conn, devices.setting_key(devices.device(conn), "format"), fmt)
    conn.commit()


# ---- per file: what it becomes ----

def target_rate(rate: int | None, max_rate: int) -> int | None:
    if not rate or rate <= max_rate:
        return rate
    r = 44100 if rate % 44100 == 0 else 48000   # the rate's family, then the largest rate of it within max_rate
    while r * 2 <= max_rate:
        r *= 2
    return r


def action(codec: str | None, lossy: int | None, rate: int | None, bits: int | None, p: Profile) -> str:
    """'copy' (bytes kept, tags and art rewritten when it is FLAC or MP3), 'flac' or 'mp3' (transcoded)."""
    c = (codec or "").lower()
    lossless = lossy == 0 or (lossy is None and c in LOSSLESS_CODECS)
    if not lossless:
        return "copy"
    if p.format == "mp3":
        return "mp3"
    if c not in p.copy_codecs or (bits or 16) > p.max_bits or (rate or 0) > p.max_rate:
        return "flac"
    return "copy"


def dest_rel(path: str, act: str) -> str:
    stem, _ = os.path.splitext(path.replace("\\", "/"))
    return f"{stem}.{act}" if act in ("flac", "mp3") else path.replace("\\", "/")


COVER_BYTES = 48 * 1024  # the embedded 600 px cover each card file carries (measured: 35-45 KiB)


def out_bits(bits: int | None, p: Profile) -> int:
    """FLAC bit depth made from a source of `bits`: 16 or 24, never above the device's max_bits."""
    return min(16 if (bits or 16) <= 16 else 24, p.max_bits)


def estimate(size: int | None, codec, lossy, rate, bits, duration_s, p: Profile) -> int:
    """Bytes on the card: FLAC scales with bits x rate; MP3 V0 averages about 245 kbit/s; plus the embedded cover."""
    size = size or 0
    cover = int(COVER_BYTES * (p.cover_px / 600) ** 2)
    act = action(codec, lossy, rate, bits, p)
    if act == "mp3":
        return (int((duration_s or 0) * 245_000 / 8) or size // 4) + cover
    if act == "flac" and rate and bits:
        return int(size * min(1.0, (out_bits(bits, p) * target_rate(rate, p.max_rate)) / (bits * rate))) + cover
    return size + cover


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


def _transcode(src: Path, dst: Path, act: str, rate: int | None, p: Profile, ffmpeg: str, run,
               bits: int | None = None) -> None:
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-map_metadata", "-1"]
    if act == "flac":
        tr = target_rate(rate, p.max_rate)
        ob = out_bits(bits, p)
        resample = bool(tr and tr != rate)          # resample only when the rate changes
        # Dither (triangular) when bits are reduced or the file is resampled; a 16-bit target (the FiiO) always
        # carries it, as before this became per device. Above 24 bits the cut from 32 to 24 is made by the flac
        # encoder, which truncates: dither_method only touches the conversion aresample itself does.
        dither = bits is None or bits > ob or resample or p.max_bits <= 16
        if dither or resample:
            cmd += ["-af", "aresample=resampler=soxr:precision=28" + (":dither_method=triangular" if dither else "")
                    + (f":osr={tr}" if resample else "")]
        # the flac encoder takes s16 or s32; 24-bit is s32 with bits_per_raw_sample 24
        cmd += (["-sample_fmt", "s16"] if ob == 16 else ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"])
        cmd += ["-c:a", "flac", "-compression_level", "8"]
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


# ---- playlists (HiBy): <card dir>/playlist_data/*.m3u8, tracked in their own state file ----

_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def playlist_name(title: str) -> str:
    """'Cadence - <title>.m3u8' made exFAT-safe: \\ / : * ? " < > | and control characters become '_', trailing dots and
    spaces go, and the name is cut to at most 180 UTF-8 bytes on a character boundary (the '.<name>.part' temp file
    stays under the 255-byte name limit, CJK included)."""
    stem = _BAD_NAME.sub("_", f"Cadence - {title}")
    stem = stem.encode("utf-8")[:180 - len(".m3u8")].decode("utf-8", "ignore").rstrip(". ")
    return stem + ".m3u8"


def _playlist_files(entries, p: Profile) -> dict[str, bytes]:
    """{file name: content} of 'Cadence - All' and one list per artist folder, tracks in plan order. Titles, artists
    and durations come from the ledger (no file is opened: the library may be on sleeping disks)."""
    from cadence.card import picks

    def sort_key(e):
        artist, album = picks.split(e[0]["path"])
        return artist.casefold(), album.casefold(), e[0]["path"].casefold()

    prefix = f"../{p.dest}/" if p.dest else "../"
    lines: dict[str, list[str]] = {}   # artist folder -> lines
    every: list[str] = []
    for f, rel, r in sorted(entries, key=sort_key):
        title = (r["tag_title"] or "").strip() or os.path.splitext(os.path.basename(rel))[0]
        artist = (r["tag_artist"] or "").strip()
        label = f"{artist} - {title}" if artist else title
        secs = int(r["duration_s"]) if r["duration_s"] else -1
        entry = [f"#EXTINF:{secs},{' '.join(label.split())}", prefix + rel.replace("\\", "/")]
        every += entry
        lines.setdefault(picks.split(f["path"])[0], []).extend(entry)
    if not every:
        return {}
    named: dict[str, bytes] = {}
    taken: set[str] = set()

    def add(title: str, body: list[str]) -> None:
        name, n = playlist_name(title), 1
        while name.casefold() in taken:                  # exFAT is case-insensitive
            n += 1
            name = playlist_name(f"{title} ({n})")
        taken.add(name.casefold())
        named[name] = ("\n".join(["#EXTM3U", *body]) + "\n").encode("utf-8-sig")
    add("All", every)
    for artist in sorted(lines, key=str.casefold):
        add(artist, lines[artist])
    return named


def _playlists(out: Path, entries, p: Profile, execute: bool, progress=None) -> tuple[int, int]:
    """Write (or, as a dry run, count) the playlists; returns (written or kept, failed). A list is rewritten only
    when its content changed; a Cadence list from an earlier build that is no longer wanted is removed. Only files
    named in PLAYLIST_STATE are ever overwritten or removed; anything else in playlist_data is left alone. A write or
    delete that fails (OSError) is counted and reported, never raised: the track copy is still good."""
    pdir = out / PLAYLIST_DIR
    try:
        known = json.loads((pdir / PLAYLIST_STATE).read_text()).get("files", {})
    except (OSError, ValueError, AttributeError):
        known = {}
    wanted = _playlist_files(entries, p) if p.playlists else {}
    if not execute:
        return len(wanted), 0
    if not wanted and not known:
        return 0, 0
    failed = 0

    def fail(name, exc):
        nonlocal failed
        failed += 1
        if progress:
            progress("failed", f"{PLAYLIST_DIR}/{name}: {exc}")
    try:
        pdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        fail("", exc)
        return 0, failed
    kept: dict[str, str] = {}
    for name, body in wanted.items():
        digest, path = hashlib.sha256(body).hexdigest(), pdir / name
        tmp = pdir / f".{name}.part"
        try:
            if path.exists():
                if path.read_bytes() == body:
                    kept[name] = digest
                    continue
                if name not in known:
                    continue                             # somebody else's file: not ours to overwrite
            tmp.write_bytes(body)
            os.replace(tmp, path)
            kept[name] = digest
        except OSError as exc:
            fail(name, exc)
            if name in known:
                kept[name] = known[name]                 # still ours; it is tried again next time
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    for name in known:
        if name not in wanted and "/" not in name and "\\" not in name:
            try:
                (pdir / name).unlink(missing_ok=True)
            except OSError as exc:
                fail(name, exc)
                kept[name] = known[name]
    try:
        tmp = pdir / (PLAYLIST_STATE + ".tmp")
        tmp.write_text(json.dumps({"files": kept}, indent=1, sort_keys=True))
        os.replace(tmp, pdir / PLAYLIST_STATE)
    except OSError as exc:
        fail(PLAYLIST_STATE, exc)
    return len(kept), failed


def podcasts_dir(out: Path) -> Path:
    """Where the episodes are built: CADENCE_CARD_PODCASTS_DIR, else card-podcasts next to the card directory. Never inside
    the card directory (the Mac helper copies that one into Music/)."""
    return Path(os.environ.get(PODCASTS_DIR_ENV) or (out.resolve().parent / PODCASTS_DIR_NAME))


def _overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)


def _load_podcast_manifest(pdir: Path) -> dict:
    """{path under pdir: {size, mtime}} that the last build recorded (the files it made or adopted), else {}."""
    try:
        files = json.loads((pdir / PODCAST_STATE).read_text()).get("files", [])
    except (OSError, ValueError, AttributeError):
        return {}
    return {f["path"]: f for f in files if isinstance(f, dict) and isinstance(f.get("path"), str)} if isinstance(files, list) else {}


def _save_podcast_manifest(pdir: Path, shows: list[str], files: dict, device: str | None = None) -> None:
    """The manifest the Mac helper reads, atomically (tmp + rename), after everything it lists is in place."""
    pdir.mkdir(parents=True, exist_ok=True)
    listed = [{"path": k, "size": v["size"], "mtime": v["mtime"], **{x: v[x] for x in PODCAST_ENTRY_KEYS if x in v}}
              for k, v in sorted(files.items())]
    body = {"version": 1, "built_at": int(time.time()), "shows": shows, "files": listed, "bytes": sum(f["size"] for f in listed)}
    if device:
        body["device"] = device   # the player the build was for (an extra key: the version stays 1)
    tmp = pdir / (PODCAST_STATE + ".tmp")
    tmp.write_text(json.dumps(body, indent=1))
    os.replace(tmp, pdir / PODCAST_STATE)


def _podcast_dst(pdir: Path, real_pdir: str, rel: str) -> Path | None:
    """pdir/rel when rel is <Show>/<more>, a plain relative path, and nothing on the way is a link that leads elsewhere
    (the folders above the file must resolve to where they say they are)."""
    dst = _inside(pdir, rel)
    parts = Path(rel).parts
    if dst is None or len(parts) < 2 or parts[0].startswith("."):
        return None
    if os.path.realpath(dst.parent) != os.path.join(real_pdir, *parts[:-1]):
        return None
    return dst


def _podcast_src(root: str, rel: str) -> Path | None:
    """root/rel when it is a real file (not a link, no linked folder on the way) that stays inside the podcasts folder."""
    src = _inside(Path(root), rel)
    if src is None or os.path.realpath(src) != os.path.join(root, *Path(rel).parts):
        return None
    try:
        return src if stat.S_ISREG(os.lstat(src).st_mode) else None
    except OSError:
        return None


class _NoSpace(OSError):
    """The disk of the podcast folder cannot take the next copy."""


def _podcast_cover(art: Path, pdir: Path | None, px: int, ffmpeg: str, run) -> bytes:
    """The HiBy cover for an image: card_cover(px) (fitted and padded, baseline), kept in pdir/.art-cache by a hash of the
    file's path, size, time and px, so a show's one poster is converted once. Raises when it cannot be converted."""
    st = art.stat()
    cached = pdir / PODCAST_ART_CACHE / (hashlib.sha1(f"{art}|{st.st_size}|{int(st.st_mtime)}|{px}".encode()).hexdigest() + ".jpg") \
        if pdir else None
    try:
        if cached and (data := cached.read_bytes()):
            return data
    except OSError:
        pass
    data = card_cover(art.read_bytes(), px, ffmpeg, run)
    if cached:
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_name(cached.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, cached)
        except OSError:
            pass                      # no cache is not an error
    return data


def _episode_plan(src: Path, info: dict) -> dict | None:
    """podcast_tags.episode_plan for this episode, or None (a plain link): needs info art_root (or sidecar) and show,
    and title/season/number/px when known."""
    sc = info["sidecar"] if "sidecar" in info else podcast_tags.load_sidecar(info.get("art_root"), info.get("show"))
    if not sc or not isinstance(info.get("src"), str):
        return None
    return podcast_tags.episode_plan(sc, info["src"], src.stat(), title=info.get("title"), season=info.get("season"),
                                     number=info.get("number"), px=info.get("px") or 480)


def _part_name(dst: Path, suffix: str = ".part") -> Path:
    """A short random temp name beside dst: `.cadence-<8 hex><suffix>` never exceeds the target's own length limit (the
    old `.<stem>.part<suffix>` was 6 bytes longer than a name of 250-255 bytes could take). The tag writer goes by the
    suffix, so a tagged copy keeps its own."""
    return dst.with_name(f".cadence-{os.urandom(4).hex()}{suffix}")


def _fresh(got, entry: dict | None, sig: str) -> bool:
    """dst (lstat `got`) is the file the last build recorded for this signature: same size, same time."""
    return (got is not None and entry is not None and entry.get("tag_sig") == sig and got.st_size == entry.get("size")
            and isinstance(entry.get("mtime"), (int, float)) and abs(got.st_mtime - entry["mtime"]) < 2)


def _finish_part(tmp: Path, prev_mtime) -> None:
    """fsync the new file, and make its time at least 3 s later than the recorded one: the Mac helper and rsync
    (--modify-window=2) skip a file of the same size whose time differs by 2 s or less, and a re-tag can keep the size.
    Never more than a minute into the future."""
    with open(tmp, "rb+") as f:
        os.fsync(f.fileno())
    if isinstance(prev_mtime, (int, float)) and os.stat(tmp).st_mtime < prev_mtime + 3:
        t = min(prev_mtime + 3, time.time() + 60)
        os.utime(tmp, (t, t))


def _place_episode(src: Path, dst: Path, info: dict) -> dict | None:
    """Put one episode at dst, atomically (a hidden .part file, then a rename). This is the ONE place that decides how an
    episode lands in the podcast folder:
    - a show with an art sidecar that lists the episode (podcast_tags): a REAL copy (never a link: the original must not
      change), written with the HiBy tag set (write_tags: title, artist, album, albumartist, track, disc, date, genre) and
      the cover (card_cover) embedded, then fsynced. Any tagging error: the untagged file is placed as below, with a note.
    - otherwise a hard link when dst is on the same filesystem as src and links are allowed, else a copy that keeps the
      time. The file is not changed.
    `info`: {show, path, src, size, mtime, device (id), art_root} plus, for a tagged copy, title/season/number (ledger),
    px (cover size), ffmpeg, run, pdir (the podcast folder, for the cover cache), prev_mtime, and optionally sidecar/plan
    (already worked out by the caller).
    Returns None for a plain placement of a show without art, else {tagged, sig, note, fail}: note says what is missing
    (no cover, or why it is untagged); fail is True when tagging raised something that will not go away by itself.
    Raises _NoSpace when a copy would not fit, OSError for anything else; never leaves a .part file."""
    plan = info["plan"] if "plan" in info else _episode_plan(src, info)
    tmp = _part_name(dst, dst.suffix.lower() if plan else ".part")
    res = None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        if plan:
            try:
                if shutil.disk_usage(dst.parent).free < info["size"] + FREE_MARGIN:
                    raise _NoSpace(28, "the disk of the podcast folder is nearly full")
                shutil.copyfile(src, tmp)  # a real copy: the tags go into it, never into the original
                cover, note = None, None
                if plan["art"] is not None:
                    try:
                        if not info.get("ffmpeg"):
                            raise RuntimeError("no ffmpeg")
                        cover = _podcast_cover(plan["art"], Path(info["pdir"]) if info.get("pdir") else None,
                                               info.get("px") or 480, info["ffmpeg"], info.get("run") or subprocess.run)
                    except Exception as exc:
                        note = f"no cover: {type(exc).__name__}: {str(exc)[:100]}"
                write_tags(tmp, plan["tags"], cover, info.get("px") or 480)
                _finish_part(tmp, info.get("prev_mtime"))
                os.replace(tmp, dst)
                return {"tagged": True, "sig": plan["sig"], "note": note, "fail": False}
            except _NoSpace:
                raise
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                res = {"tagged": False, "sig": plan["sig"], "fail": not isinstance(exc, OSError),
                       "note": f"left untagged: {type(exc).__name__}: {str(exc)[:100]}"}
        try:
            os.link(src, tmp)
        except OSError:  # another filesystem, or links not allowed there
            if shutil.disk_usage(dst.parent).free < info["size"] + FREE_MARGIN:
                raise _NoSpace(28, "the disk of the podcast folder is nearly full") from None
            shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        return res
    finally:
        tmp.unlink(missing_ok=True)


def build_podcasts(conn, device, out_dir, podcasts_root, art_root=None, *, items: list[dict] | None = None,
                   library=None, execute: bool = True, progress=None, ffmpeg: str | None = None,
                   run=subprocess.run) -> dict:
    """The ticked shows' episodes into <pdir>/<Show>/<path under the show> (pdir: podcasts_dir(out_dir), NOT the card
    directory), each placed by _place_episode (never transcoded, never changed), then pdir/.cadence-podcasts.json, last and
    atomically: {version, built_at, shows, files: [{path, size, mtime}], bytes}. A file there with the same size and time
    is kept. Shows with art (art_root/<show>/meta.json, podcast_tags) get tagged real copies with the cover embedded
    (_place_episode) and a cover.jpg in each folder that holds episodes; their manifest entries also carry tag_sig (and
    src_size/src_mtime for an episode), size/mtime being those of the file in pdir. A copy is rebuilt only when its
    tag_sig changes (source, sidecar entry, tags, image, cover size); a show without a sidecar is plain links again.
    Files the last manifest listed that are no longer wanted (the show was unticked, or no longer fits) are
    removed, only those and only under pdir. Never raises for a bad file or a missing podcasts folder: the music build is
    already done. Dry run (execute False) writes nothing.

    device: the Device the ticks belong to (its id goes to _place_episode); out_dir: the card directory (the podcast folder
    is found from it); podcasts_root: the podcasts folder (None = off); art_root: where the show art is read from (None =
    no art, plain links); items: manifest()['podcasts'] (default: read it from the ledger); library: refused as a podcast
    folder; ffmpeg/run: as build() (the cover conversion; no ffmpeg = tags without covers, with a note).
    Returns counts (podcasts_*; with art also podcasts_tagged, podcasts_untagged, podcasts_no_cover, podcasts_covers and
    podcasts_tag_notes, a list of "path: what"), plus podcasts_note (text) when something stopped them."""
    from cadence import podcasts as pc
    from cadence.card import picks
    out = Path(out_dir)
    items = picks.manifest(conn)["podcasts"] if items is None else items
    res = dict(podcasts_made=0, podcasts_up_to_date=0, podcasts_failed=0, podcasts_foreign=0, podcasts_stale=0,
               podcasts_removed=0, podcasts_would_make=0, podcasts_bytes=0)
    notes: list[str] = []

    def say(kind, text):
        if progress:
            progress(kind, text)

    def stop(why):
        notes.append(why)
        say("warning", why)
        res["podcasts_note"] = "; ".join(notes)
        return res
    pdir = podcasts_dir(out)
    real_pdir = os.path.realpath(pdir)
    for name, other in (("the card directory", out), ("the library", library)):
        if other is not None and _overlap(real_pdir, os.path.realpath(other)):
            return stop(f"podcasts skipped: {pdir} must be outside {name}")
    root = None
    if items:
        root = os.path.realpath(podcasts_root) if podcasts_root else None
        if root is None or not os.path.isdir(root):
            why = pc.unavailable() or "the podcasts folder is not readable"
            return stop(f"podcasts skipped: {why}")
        if _overlap(real_pdir, root):
            return stop(f"podcasts skipped: {pdir} must be outside the podcasts folder")
    prev = _load_podcast_manifest(pdir)
    wanted = {i["path"][len(PODCAST_CARD) + 1:] for i in items if isinstance(i.get("path"), str)
              and i["path"].startswith(PODCAST_CARD + "/")}
    have: dict[str, dict] = {}   # what is in pdir and goes into the manifest
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    try:
        px = profile(conn).cover_px
    except Exception:
        px = device.cover_px
    sidecars: dict = {}
    unsaved = 0
    if execute and pdir.is_dir():   # temp files a killed build left behind (they are not in any manifest)
        for d, _, names in os.walk(pdir):
            for n in names:
                if PODCAST_PART.fullmatch(n):
                    try:
                        os.unlink(os.path.join(d, n))
                    except OSError:
                        pass

    def checkpoint():
        """After PODCAST_SAVE_EVERY new files: write the manifest (what is there now plus what the last one listed, so an
        interrupted build resumes and nothing already built is forgotten)."""
        nonlocal unsaved
        unsaved += 1
        if execute and unsaved >= PODCAST_SAVE_EVERY:
            unsaved = 0
            snap = {**prev, **have}
            try:
                _save_podcast_manifest(pdir, sorted({r.split("/", 1)[0] for r in snap}), snap, device=device.id)
            except OSError:
                pass

    def sidecar_for(folder):
        if art_root and folder not in sidecars:
            sidecars[folder] = podcast_tags.load_sidecar(art_root, folder)
        return sidecars.get(folder)

    def tag_note(rel, text):
        res["podcasts_tag_notes"] = (res.get("podcasts_tag_notes") or [])[:19] + [f"{rel}: {text}"]
        say("warning", res["podcasts_tag_notes"][-1])
    covers: dict[str, dict] = {}  # <Show>/<folder>/cover.jpg -> podcast_tags.folder_plan, for shows with a sidecar
    for i in items:
        card = i.get("path")
        if isinstance(card, str) and card.startswith(PODCAST_CARD + "/") and sidecar_for(i.get("show")):
            rel = card[len(PODCAST_CARD) + 1:]
            folder, show = os.path.dirname(rel), i["show"]
            if rel.startswith(show + "/") and (plan := podcast_tags.folder_plan(sidecars[show], folder[len(show) + 1:], px)):
                covers[folder + "/cover.jpg"] = plan
    wanted |= set(covers) - wanted
    for it in items:
        card, src_rel = it.get("path"), it.get("src")
        rel = card[len(PODCAST_CARD) + 1:] if isinstance(card, str) and card.startswith(PODCAST_CARD + "/") else None
        src = _podcast_src(root, src_rel) if isinstance(src_rel, str) else None
        dst = _podcast_dst(pdir, real_pdir, rel) if rel else None
        if src is None or dst is None:
            res["podcasts_failed"] += 1
            say("failed", f"{card}: not a plain file under the podcasts folder, or a link in the way in {pdir}")
            continue
        st = src.stat()
        entry = {"size": st.st_size, "mtime": int(st.st_mtime)}
        try:
            got = os.lstat(dst)
        except OSError:
            got = None
        if got is not None and not stat.S_ISREG(got.st_mode):
            res["podcasts_foreign"] += 1  # a link or a folder where the file goes: not ours to replace
            say("foreign", rel)
            continue
        old = prev.get(rel)
        info = {**it, "mtime": entry["mtime"], "device": device.id, "art_root": art_root, "pdir": pdir, "px": px,
                "ffmpeg": ffmpeg, "run": run, "sidecar": sidecar_for(it.get("show")),
                "prev_mtime": old.get("mtime") if old else None}
        if info["sidecar"] and conn is not None:  # the ledger's title, season and number go into the tags
            row = conn.execute("SELECT title, season, number FROM podcast_episode WHERE path = ?", (src_rel,)).fetchone()
            if row:
                info.update(title=row[0], season=row[1], number=row[2])
        plan = info["plan"] = _episode_plan(src, info)
        plain = got is not None and got.st_size == st.st_size and abs(got.st_mtime - st.st_mtime) < 2
        if plan is None and plain and not (old or {}).get("tag_sig"):
            res["podcasts_up_to_date"] += 1
            res["podcasts_bytes"] += st.st_size
            have[rel] = entry
            say("podcast_ok", rel)
            continue
        if plan is not None and old is not None and (_fresh(got, old, plan["sig"]) or (
                plain and old.get("tag_fail") == plan["sig"])):
            if old.get("tag_fail"):
                have[rel] = {**entry, "tag_fail": old["tag_fail"]}
                res["podcasts_untagged"] = res.get("podcasts_untagged", 0) + 1
            else:
                have[rel] = {k: old[k] for k in ("size", "mtime", *PODCAST_ENTRY_KEYS) if k in old}
                res["podcasts_tagged"] = res.get("podcasts_tagged", 0) + 1
            res["podcasts_up_to_date"] += 1
            res["podcasts_bytes"] += st.st_size
            say("podcast_ok", rel)
            continue
        # a regular file here that the manifest does not list (it was lost, or the last build was cut short) is ours: replaced
        if not execute:
            res["podcasts_would_make"] += 1
            res["podcasts_bytes"] += st.st_size
            say("podcast", rel)
            continue
        try:
            placed = _place_episode(src, dst, info) or {}
        except _NoSpace as exc:
            notes.append(f"podcasts stopped: {exc}")
            say("failed", f"{rel}: {notes[-1]}")
            break
        except OSError as exc:
            res["podcasts_failed"] += 1
            say("failed", f"{rel}: {exc}")
            continue
        if plan is not None and placed.get("tagged"):  # size and time of the file in pdir: the Mac helper compares those
            ds = os.stat(dst)
            entry = {"size": ds.st_size, "mtime": int(ds.st_mtime), "tag_sig": plan["sig"], "src_size": st.st_size,
                     "src_mtime": int(st.st_mtime)}
            res["podcasts_tagged"] = res.get("podcasts_tagged", 0) + 1
            if placed.get("note"):
                res["podcasts_no_cover"] = res.get("podcasts_no_cover", 0) + 1
        elif plan is not None:
            res["podcasts_untagged"] = res.get("podcasts_untagged", 0) + 1
            if placed.get("fail"):
                entry["tag_fail"] = plan["sig"]   # will fail the same way: not tried again until something changes
        if placed.get("note"):
            tag_note(rel, placed["note"])
        have[rel] = entry
        res["podcasts_made"] += 1
        res["podcasts_bytes"] += st.st_size
        say("podcast", rel)
        checkpoint()
    for crel, plan in sorted(covers.items()):   # cover.jpg of each folder that holds episodes
        dst = _podcast_dst(pdir, real_pdir, crel)
        try:
            got = os.lstat(dst) if dst is not None else None
        except OSError:
            got = None
        old = prev.get(crel)
        if dst is None:
            continue
        if got is not None and not stat.S_ISREG(got.st_mode):
            res["podcasts_foreign"] += 1  # a link or a folder by that name: not ours to replace
            continue
        if _fresh(got, old, plan["sig"]):
            have[crel] = {k: old[k] for k in ("size", "mtime", "tag_sig")}
            continue
        if not execute:
            continue
        tmp = _part_name(dst, ".jpg")
        try:
            if not ffmpeg:
                raise RuntimeError("no ffmpeg")
            data = _podcast_cover(plan["art"], pdir, px, ffmpeg, run)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            _finish_part(tmp, old.get("mtime") if old else None)
            os.replace(tmp, dst)
        except Exception as exc:  # a folder without a cover.jpg is not a failed build
            tag_note(crel, f"no cover.jpg: {type(exc).__name__}: {str(exc)[:100]}")
            continue
        finally:
            tmp.unlink(missing_ok=True)
        ds = os.stat(dst)
        have[crel] = {"size": ds.st_size, "mtime": int(ds.st_mtime), "tag_sig": plan["sig"]}
        res["podcasts_covers"] = res.get("podcasts_covers", 0) + 1
        checkpoint()
    for rel in wanted - set(have):  # one that failed this time but is there as the last build left it stays listed
        dst = _podcast_dst(pdir, real_pdir, rel) if rel in prev else None
        try:
            if dst is not None and stat.S_ISREG(os.lstat(dst).st_mode) and os.lstat(dst).st_size == prev[rel].get("size"):
                have[rel] = {"size": prev[rel]["size"], "mtime": prev[rel].get("mtime", 0),
                             **{k: prev[rel][k] for k in PODCAST_ENTRY_KEYS if k in prev[rel]}}
        except OSError:
            pass
    for rel in sorted(k for k in prev if k not in wanted):   # an unticked show (or an episode that is gone)
        res["podcasts_stale"] += 1
        if not execute:
            say("stale", rel)
            continue
        dst = _podcast_dst(pdir, real_pdir, rel)
        gone = False
        try:
            if dst is not None and stat.S_ISREG(os.lstat(dst).st_mode) and os.lstat(dst).st_size == prev[rel].get("size"):
                dst.unlink()
                gone = True
                d = dst.parent
                while d != pdir:
                    d.rmdir()  # an empty folder goes, one with anything else in it stops the climb (OSError)
                    d = d.parent
        except OSError:
            pass
        if gone:
            res["podcasts_removed"] += 1
            say("pruned", rel)
        elif dst is not None and os.path.lexists(dst):
            res["podcasts_foreign"] += 1  # no longer the file Cadence made: left alone, and forgotten
            say("foreign", rel)
    if execute:
        shows = sorted({r.split("/", 1)[0] for r in have})
        try:
            _save_podcast_manifest(pdir, shows, have, device=device.id)
        except OSError as exc:
            res["podcasts_failed"] += 1
            notes.append(f"the podcast manifest could not be written: {exc}")
            say("warning", notes[-1])
    if notes:
        res["podcasts_note"] = "; ".join(notes)
    return res


def pc_root() -> str | None:
    from cadence import podcasts
    return podcasts.root()


def devices_key(p: Profile) -> str:
    return f"card.{p.device}.dest"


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
    man = picks.manifest(conn)
    files, pods = man["files"], man.get("podcasts") or []
    rows = {r["path"]: r for r in conn.execute(
        "SELECT path, codec, lossy, sample_rate, bit_depth, duration_s, size, tag_title, tag_artist FROM file")}
    state = _load_state(out) if out.is_dir() else {}
    res = dict(made=0, transcoded=0, up_to_date=0, foreign=0, failed=0, stale=0, pruned=0, lyrics=0, bytes=0,
               would_make=0, no_space=0, playlists=0, playlists_failed=0, warnings=0)
    entries: list[tuple[dict, str, object]] = []  # (manifest file, card path, ledger row) of what is on the card

    if p.dest_invalid:
        res["warnings"] = 1
        if progress:
            progress("warning", f"{devices_key(p)} '{p.dest_invalid}' is not a plain relative path; playlists use "
                                "'Music'")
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
                entries.append((f, rel, r))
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
                entries.append((f, rel, r))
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
                    _transcode(src, tmp, act, r["sample_rate"], p, ffmpeg, run, r["bit_depth"])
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
            entries.append((f, rel, r))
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
    res["playlists"], res["playlists_failed"] = _playlists(out, entries, p, execute, progress)
    if pods or os.environ.get(PODCASTS_DIR_ENV) or podcasts_dir(out).is_dir():  # nothing ticked, built or asked for: no podcast keys
        try:
            res.update(build_podcasts(conn, devices.device(conn), out, pc_root(), podcast_tags.art_root(conn), items=pods,
                                      library=library, execute=execute, progress=progress, ffmpeg=ffmpeg, run=run))
        except Exception as exc:  # podcasts never fail the music build
            res["podcasts_failed"] = res.get("podcasts_failed", 0) + 1
            res["podcasts_note"] = f"podcasts failed: {type(exc).__name__}: {str(exc)[:150]}"
            if progress:
                progress("warning", res["podcasts_note"])
    return res

