"""Podcasts: audio files you already have, kept in their OWN folder (CADENCE_PODCASTS), apart from the music library.

A show is one folder directly under the podcasts root. An episode is one audio file under it (Show/Season N/episode.mp3).
Nothing here touches the music tables (artist, release, file ...), so podcasts are never artists, albums or completeness. No
network. Every function takes the ledger connection and the root, so tests need neither a server nor the environment.

The safety rules, all enforced here:

- nothing is written outside the root
- an existing file is never overwritten or modified
- symlinks and hidden files are ignored
- a folder or file name from outside is checked before it's joined to a path

The helpers commit once at the end of an operation (the caller never owns anything half-done), and a failure rolls back.
"""
from __future__ import annotations

import errno
import os
import re
import secrets
import stat
import threading
import unicodedata

from cadence.ledger import db

ENV = "CADENCE_PODCASTS"
AUDIO_EXTS = frozenset({"mp3", "m4a", "m4b", "aac", "ogg", "oga", "opus", "flac", "wav", "wma"})
SCAN_DEPTH = 4          # directories below a show folder that a scan enters
SCAN_FILES = 5000       # audio files one scan of one show looks at; more is reported as truncated
LIST_DEPTH = 3          # levels list_unregistered looks into
LIST_FILES = 500        # audio files list_unregistered counts per folder
UPLOAD_MAX = 2 * 1024 ** 3   # one uploaded file, bytes (413 beyond)
CHUNK = 1024 * 1024
SHOW_MAX = 120          # characters of a show name in the upload header
NAME_MAX = 150          # characters of a show folder / file name we create
NAME_BYTES = 240        # ... and bytes (most filesystems stop at 255)
TITLE_MAX = 300
PART = ".cadence-upload-"
LOCK = threading.Lock()   # one upload / add / scan at a time (the server takes it non-blocking)

_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[<>:"|?*]')                       # a Windows / SMB share cannot hold these
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SEASON_DIR = re.compile(r"^(?:season|series|s)[\s._-]*0*(\d{1,3})$", re.I)
_SXXEYY = re.compile(r"(?<![A-Za-z0-9])S0*(\d{1,3})[\s._-]*E0*(\d{1,4})(?![0-9])", re.I)
_LEAD_NUM = re.compile(r"^\s*0*(\d{1,3})(?!\d)")
_PREFIX_NUM = re.compile(r"^[A-Za-z]{2,6}[\s._-]?0*(\d{1,4})(?![0-9A-Za-z])")   # MAG014 Piecemeal
_TRACK = re.compile(r"^\s*0*(\d{1,4})(?!\d)")
_KIND_EXT = {"mp3": {"MP3"}, "m4a": {"MP4"}, "m4b": {"MP4"}, "aac": {"AAC", "MP4"}, "flac": {"FLAC"}, "wav": {"WAVE"},
             "wma": {"ASF"}, "ogg": {"OggVorbis", "OggFlac", "OggSpeex", "OggOpus"},
             "oga": {"OggVorbis", "OggFlac", "OggSpeex", "OggOpus"}, "opus": {"OggOpus", "OggVorbis"}}


class PodcastError(Exception):
    """A refusal with the HTTP status the server should answer (400 unless said otherwise); the message is safe to show."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- the root ----

def unavailable(environ=None) -> str | None:
    """Why podcasts are off (CADENCE_PODCASTS unset, or not a directory), or None."""
    path = (environ if environ is not None else os.environ).get(ENV)
    if not path:
        return f"podcasts are not set up on this server ({ENV} is not set)"
    if not os.path.isdir(path):
        return f"podcasts are not set up on this server ({ENV} is not a folder that exists here)"
    return None


def root(environ=None) -> str | None:
    """The podcasts folder (resolved), or None when the feature is off (see unavailable())."""
    if unavailable(environ):
        return None
    return os.path.realpath((environ if environ is not None else os.environ)[ENV])


# ---- names ----

def _within(root_dir: str, path: str) -> bool:
    real = os.path.realpath(path)
    return real == root_dir or real.startswith(root_dir.rstrip(os.sep) + os.sep)


def _fit(text: str, limit: int, keep: str = "") -> str:
    """text cut to `limit` characters and NAME_BYTES bytes, the ending `keep` (an extension) kept."""
    room = limit - len(keep)
    text = text[:max(room, 1)]
    while len((text + keep).encode()) > NAME_BYTES and len(text) > 1:
        text = text[:-1]
    return text + keep


def clean_name(raw: str, what: str, *, is_file: bool = False) -> str:
    """A show folder or file name from outside, made safe: path separators, NUL and '..' are REFUSED (a client never sends them);
    control characters and <>:"|?* become '_'; leading dots / trailing dots and spaces go; a Windows reserved name gets an '_'
    in front; it is cut to NAME_MAX characters (an extension is kept). Unicode stays."""
    if not isinstance(raw, str):
        raise PodcastError(f"{what} must be text")
    if "/" in raw or "\\" in raw or "\x00" in raw:
        raise PodcastError(f"{what} must not contain a path separator")
    name = _BAD_CHARS.sub("_", _CONTROL.sub("_", unicodedata.normalize("NFC", raw))).strip()
    name = name.lstrip(".").strip().rstrip(". ")
    if not name:
        raise PodcastError(f"{what} is empty after cleaning")
    stem, ext = (os.path.splitext(name) if is_file else (name, ""))
    if is_file and (len(ext) > 8 or not stem):
        stem, ext = name, ""
    if stem.split(".")[0].lower() in _RESERVED:
        stem = "_" + stem
    return _fit(stem, NAME_MAX, ext)


def _folder_ok(root_dir: str, folder) -> str:
    """folder when it is one plain directory name directly under root_dir (a real directory, not a symlink, not hidden)."""
    if (not isinstance(folder, str) or not folder or len(folder) > 255 or folder in (".", "..") or folder.startswith(".")
            or "/" in folder or "\\" in folder or _CONTROL.search(folder)):
        raise PodcastError("that is not a folder name")
    try:
        st = os.lstat(os.path.join(root_dir, folder))
    except OSError:
        raise PodcastError("no such folder in the podcasts folder") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PodcastError("that is not a plain folder (links are ignored)")
    if os.path.realpath(os.path.join(root_dir, folder)) != os.path.join(root_dir, folder):
        raise PodcastError("that folder resolves outside the podcasts folder")
    return folder


# ---- scanning ----

def _audio_files(base: str, root_dir: str, max_depth: int, max_files: int) -> tuple[list[tuple[str, os.stat_result]], bool]:
    """([(path, stat)] of audio files under base, truncated?): depth first in name order, hidden entries and symlinks skipped,
    at most max_depth directories below base and max_files files."""
    out: list[tuple[str, os.stat_result]] = []
    truncated = False

    def walk(d: str, depth: int) -> None:
        nonlocal truncated
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if truncated:
                return
            if e.name.startswith("."):
                continue
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth < max_depth:
                        walk(e.path, depth + 1)
                    continue
                if not e.is_file(follow_symlinks=False) or os.path.splitext(e.name)[1].lower().lstrip(".") not in AUDIO_EXTS:
                    continue
                if not _within(root_dir, e.path):
                    continue
                if len(out) >= max_files:
                    truncated = True
                    return
                out.append((e.path, e.stat(follow_symlinks=False)))
            except OSError:
                continue

    walk(base, 0)
    return out, truncated


def _text(value) -> str | None:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    text = _CONTROL.sub(" ", str(value)).strip()
    return text or None


def _tag(tags, *keys) -> str | None:
    if tags is None:
        return None
    for key in keys:
        try:
            got = _text(tags.get(key))
        except Exception:
            got = None
        if got:
            return got
    return None


def probe(path: str) -> dict | None:
    """What mutagen reads from an audio file: {kind, title, number, published, duration_s, codec}, or None when it is not
    audio mutagen understands. `kind` is the format by CONTENT (MP3, MP4, FLAC ...), whatever the name says."""
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
    except Exception:
        return None
    if f is None or getattr(f, "info", None) is None:
        return None
    kind = type(f).__name__.removeprefix("Easy")
    length = getattr(f.info, "length", None)
    duration = int(round(length)) if isinstance(length, (int, float)) and length > 0 else None
    tags = getattr(f, "tags", None)
    track = _tag(tags, "tracknumber", "TRCK", "trkn")
    codec = {"MP3": "mp3", "FLAC": "flac", "OggVorbis": "vorbis", "OggOpus": "opus", "OggFlac": "flac", "OggSpeex": "speex",
             "WAVE": "wav", "ASF": "wma", "AAC": "aac"}.get(kind)
    if kind == "MP4":
        codec = "alac" if "alac" in str(getattr(f.info, "codec", "")).lower() else "aac"
    return {"kind": kind, "title": _tag(tags, "title", "TIT2", "Title"),
            "number": int(m.group(1)) if track and (m := _TRACK.match(track)) else None,
            "published": (_tag(tags, "date", "TDRC", "year") or "")[:32] or None, "duration_s": duration, "codec": codec}


def _infer(parts: list[str], stem: str) -> tuple[int | None, int | None]:
    """(season, episode number) from the folders between the show and the file and from the file name."""
    season = next((int(m.group(1)) for p in reversed(parts) if (m := _SEASON_DIR.match(p))), None)
    if m := _SXXEYY.search(stem):
        return (season if season is not None else int(m.group(1))), int(m.group(2))
    m = _LEAD_NUM.match(stem) or _PREFIX_NUM.match(stem)
    return season, int(m.group(1)) if m else None


def _row(root_dir: str, path: str, st: os.stat_result, *, source: str = "scan", info: dict | None = None) -> dict:
    """The podcast_episode values of one file (tags where there are any, else the file name)."""
    rel = os.path.relpath(path, root_dir).replace(os.sep, "/")
    parts = rel.split("/")[1:-1]
    parts_name = rel.rsplit("/", 1)[-1]
    stem = os.path.splitext(parts_name)[0]
    info = info if info is not None else (probe(path) or {})
    season, number = _infer(parts, stem)
    if info.get("number") is not None:
        number = info["number"]
    return {"path": rel, "title": (info.get("title") or stem or parts_name)[:TITLE_MAX], "season": season, "number": number,
            "published": info.get("published"), "duration_s": info.get("duration_s"), "size": st.st_size,
            "mtime": st.st_mtime, "codec": info.get("codec") or os.path.splitext(parts_name)[1].lstrip(".").lower() or None,
            "source": source}


_COLS = ("show_id", "path", "title", "season", "number", "published", "duration_s", "size", "mtime", "codec", "source")


def _insert(conn, show_id: int, row: dict) -> bool:
    cur = conn.execute(f"INSERT OR IGNORE INTO podcast_episode({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))})",
                       (show_id, *(row[c] for c in _COLS[1:])))
    return cur.rowcount == 1


def _scan_show(conn, root_dir: str, show_id: int, folder: str) -> dict:
    """Register the new files of one show (no commit). Files already registered are not even opened."""
    known = {r[0] for r in conn.execute("SELECT path FROM podcast_episode WHERE show_id = ?", (show_id,))}
    files, truncated = _audio_files(os.path.join(root_dir, folder), root_dir, SCAN_DEPTH, SCAN_FILES)
    added = skipped = size = 0
    for path, st in files:
        if os.path.relpath(path, root_dir).replace(os.sep, "/") in known:
            skipped += 1
            continue
        row = _row(root_dir, path, st)
        if _insert(conn, show_id, row):
            added, size = added + 1, size + row["size"]
        else:
            skipped += 1
    return {"added": added, "skipped": skipped, "bytes": size, "truncated": truncated}


def _show_id(conn, folder: str) -> tuple[int, str] | None:
    r = conn.execute("SELECT id, name FROM podcast_show WHERE folder = ?", (folder,)).fetchone()
    return (r[0], r[1]) if r else None


# ---- the operations ----

def list_unregistered(conn, root_dir: str) -> list[dict]:
    """Directories directly under root_dir that are not a registered show: [{name, files, bytes, capped}]. The count looks
    LIST_DEPTH levels down and stops at LIST_FILES files (capped=True)."""
    root_dir = os.path.realpath(root_dir)
    have = {r[0] for r in conn.execute("SELECT folder FROM podcast_show")}
    out = []
    try:
        with os.scandir(root_dir) as it:
            names = sorted(e.name for e in it if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
                           and not e.is_symlink())
    except OSError:
        return []
    for name in names:
        if name in have:
            continue
        files, capped = _audio_files(os.path.join(root_dir, name), root_dir, LIST_DEPTH, LIST_FILES)
        out.append({"name": name, "files": len(files), "bytes": sum(st.st_size for _, st in files), "capped": capped})
    return out


def list_shows(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT s.id, s.name, s.folder, COUNT(e.id) AS episodes, COALESCE(SUM(e.size), 0) AS bytes, MAX(e.added_at) AS latest "
        "FROM podcast_show s LEFT JOIN podcast_episode e ON e.show_id = s.id GROUP BY s.id ORDER BY lower(s.name), s.id")]


def add_show(conn, root_dir: str, folder) -> dict:
    """Register the folder `folder` (one directory name under root_dir) as a show named after it, and its audio files as
    episodes. Adding a folder that is already a show only registers files it has not seen (idempotent).
    Returns {show, added, skipped, bytes, truncated}."""
    root_dir = os.path.realpath(root_dir)
    folder = _folder_ok(root_dir, folder)
    try:
        known = _show_id(conn, folder)
        if known is None:
            show_id = conn.execute("INSERT INTO podcast_show(name, folder) VALUES (?, ?)", (folder, folder)).lastrowid
            name = folder
        else:
            show_id, name = known
        res = _scan_show(conn, root_dir, show_id, folder)
        out = {"show": name, **res}
        db.log_event(conn, "podcast.add", name, f"podcast show {name}: {res['added']} episodes added, {res['skipped']} already known",
                     {"folder": folder, **res})
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return out


def rescan(conn, root_dir: str) -> dict:
    """New files of the shows that are ALREADY registered. Nothing is removed or marked missing; running it twice adds nothing
    the second time. Returns {shows, added, skipped, bytes, truncated}."""
    root_dir = os.path.realpath(root_dir)
    total = {"shows": 0, "added": 0, "skipped": 0, "bytes": 0, "truncated": False}
    try:
        for sid, folder in [(r[0], r[1]) for r in conn.execute("SELECT id, folder FROM podcast_show ORDER BY id")]:
            try:
                _folder_ok(root_dir, folder)
            except PodcastError:
                continue                      # the folder is gone or is a link now: leave its episodes as they are
            res = _scan_show(conn, root_dir, sid, folder)
            total["shows"] += 1
            total["truncated"] = total["truncated"] or res["truncated"]
            for k in ("added", "skipped", "bytes"):
                total[k] += res[k]
        db.log_event(conn, "podcast.scan", None, f"podcast rescan: {total['added']} episodes added in {total['shows']} shows", total)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return total


# ---- one uploaded file ----

def receive_upload(rfile, length: int, root_dir: str, *, limit: int | None = None) -> str:
    """Read exactly `length` bytes from rfile into <root>/.cadence-upload-<random>.part (1 MiB at a time) and return that path.
    Over `limit`: 413 before anything is read. A body that ends early, or any error, deletes the partial file."""
    root_dir = os.path.realpath(root_dir)
    limit = UPLOAD_MAX if limit is None else limit
    if length <= 0:
        raise PodcastError("the file is empty")
    if length > limit:
        raise PodcastError(f"the file is bigger than {limit // 1024 ** 3} GiB", 413)
    tmp = os.path.join(root_dir, f"{PART}{secrets.token_hex(8)}.part")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "wb") as out:
            left = length
            while left:
                data = rfile.read(min(CHUNK, left))
                if not data:
                    raise PodcastError("the connection closed before the whole file arrived")
                out.write(data)
                left -= len(data)
            out.flush()
            os.fsync(out.fileno())
    except BaseException as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if isinstance(exc, OSError) and not isinstance(exc, (ConnectionError, TimeoutError)):
            raise PodcastError("could not write the file here (" + os.strerror(exc.errno or errno.EIO) + ")",
                               507 if exc.errno == errno.ENOSPC else 500) from None
        raise
    return tmp


def _fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def register_upload(conn, root_dir: str, show_name, filename, tmp_path: str) -> dict:
    """Publish the received file tmp_path (inside root_dir) as <root>/<Show>/<filename> and register it, in one transaction.
    The file must parse as audio with a duration, and its CONTENT must match the extension. It is hard-linked into place
    (never over an existing file: 409) and the temporary name is removed. Returns {show, title, path, size, duration_s}."""
    root_dir = os.path.realpath(root_dir)
    show = clean_name(show_name, "the show name")
    fname = clean_name(filename, "the file name", is_file=True)
    ext = os.path.splitext(fname)[1].lower().lstrip(".")
    if ext not in AUDIO_EXTS:
        raise PodcastError("that file type is not allowed (" + ", ".join(sorted(AUDIO_EXTS)) + ")")
    if not _within(root_dir, tmp_path) or os.path.dirname(os.path.realpath(tmp_path)) != root_dir:
        raise PodcastError("internal: the upload is not inside the podcasts folder", 500)
    info = probe(tmp_path)
    if info is None or not info["duration_s"]:
        raise PodcastError("that does not look like an audio file (it has no readable duration)")
    if info["kind"] not in _KIND_EXT[ext]:
        raise PodcastError(f"the contents are {info['kind']} audio, not a .{ext} file")
    st = os.stat(tmp_path)
    folder_path = os.path.join(root_dir, show)
    made_dir = False
    try:
        st_dir = os.lstat(folder_path)
        if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
            raise PodcastError("that show name is taken by something that is not a plain folder")
    except FileNotFoundError:
        os.mkdir(folder_path)
        made_dir = True
    final = os.path.join(folder_path, fname)
    row = _row(root_dir, final, st, source="upload", info=info)
    linked = False
    try:
        with open(tmp_path, "rb") as f:
            os.fsync(f.fileno())
        try:
            os.link(tmp_path, final)
        except FileExistsError:
            raise PodcastError("a file with that name already exists in this show", 409) from None
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, errno.EMLINK):
                raise PodcastError("the podcasts folder's filesystem cannot hard-link, so the upload cannot be published safely", 500) from None
            raise
        linked = True
        os.unlink(tmp_path)
        _fsync_dir(folder_path)
        if made_dir:
            _fsync_dir(root_dir)
        known = _show_id(conn, show)
        show_id = known[0] if known else conn.execute("INSERT INTO podcast_show(name, folder) VALUES (?, ?)", (show, show)).lastrowid
        if not _insert(conn, show_id, row):
            raise PodcastError("that file is already registered", 409)
        db.log_event(conn, "podcast.upload", show, f"podcast upload: {row['title']} added to {show}",
                     {"path": row["path"], "size": row["size"], "duration_s": row["duration_s"]})
        conn.commit()
    except BaseException:
        conn.rollback()
        if linked:
            try:
                os.unlink(final)              # we created this name a moment ago: take it back
            except OSError:
                pass
        if made_dir:
            try:
                os.rmdir(folder_path)
            except OSError:
                pass
        raise
    return {"show": show, "title": row["title"], "path": row["path"], "size": row["size"], "duration_s": row["duration_s"]}
