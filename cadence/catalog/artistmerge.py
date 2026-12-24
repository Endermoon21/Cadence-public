"""Merges one ledger artist into another (`cadence artist merge FROM TO`) and lists the artists that probably need it
(`cadence artist duplicates`).

A split like 山下達郎 (added through MusicBrainz) beside Tatsuro Yamashita (added through Tidal) is one person. A merge
moves everything of FROM over to TO and removes FROM. `plan` only reads (the ledger and the library's folder listing) and
tells you what `execute` would do.

`execute` goes in this order, so a crash leaves things consistent and running it again finishes the job:

1. The fetch lock is held and the ledger is backed up (by the caller, see cli.py).
2. ONE transaction writes down the plan to merge (setting `artist.merge.pending`: both artists, FROM's folders and every
   spelling used to retag, the card picks and lossless_wait folders to rewrite, and the files moved so far). The same
   transaction moves every ledger row that doesn't depend on the files: releases, recordings, wants, suggestions,
   requests, assistant suggestions, FROM's aliases, and the mbid / Tidal id when TO has none.
3. Then the files, one at a time. The destination is checked first. It's NEVER moved over an existing file, a symlink or
   a hard-linked file: that file is skipped and reported, and keeps its old tags and old ledger state. Otherwise the file
   is renamed into TO's folder, its tags are edited atomically (a temporary copy replaces the original), and its ledger
   row (path, artist, tag columns, size, mtime) is updated and committed in the same step. A file whose row still says
   FROM just gets found again by a re-run. A file that was moved but not yet recorded is adopted (when it plausibly is
   that file).
4. ONE transaction rewrites the card picks and lossless_wait folders from the pending plan, deletes FROM (only when
   nothing references it any more), records its name as an alias of TO and logs `artist.merge` (with every old -> new
   path).
5. Emptied library folders are removed (only when they're truly empty) and the pending plan is cleared. If you re-run it
   when FROM is already gone but the plan is still there (`finish`), it does steps 4 and 5 again.

A merge REFUSES when a file of FROM is on neither its old nor its new path (an unmounted share, or a name spelled in
another Unicode form), unless you allow it. It also refuses when the library folder has no entries at all.

Library paths are checked with getalbum.safe_target, so nothing leaves the library. The helpers here never write outside
what's described above. The caller (cli.py) holds the lock and makes the backup.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import sqlite3
import unicodedata
from pathlib import Path

import mutagen.flac

from cadence.catalog import alias as alias_mod
from cadence.catalog.artistid import _keys
from cadence.fetch.getalbum import GetAlbumError, existing_folder, safe_target
from cadence.identity.normalize import norm_artist, norm_title
from cadence.ledger import db, naming, scan

# Every (table, column) that holds an artist id. Paths and folder keys are handled separately (file.path, card_pick,
# lossless_wait.path). A test walks the schema and fails when a new table references artist(id) and is missing here.
REFERENCES = (("release", "artist_id"), ("recording", "artist_id"), ("file", "artist_id"), ("want", "artist_id"),
              ("suggestion", "artist_id"), ("request", "artist_id"), ("assist_suggestion", "artist_id"),
              ("assist_suggestion", "target_artist_id"), ("artist_alias", "artist_id"))


class MergeError(Exception):
    """A refusal with a message for the owner."""


# ---------------------------------------------------------------- finding the two artists

def resolve(conn: sqlite3.Connection, ref: str):
    """The artist an id or exact name means. MergeError when none, or when more than one artist could be meant."""
    ref = str(ref).strip()
    found: dict[int, sqlite3.Row] = {}
    if ref.isdigit():
        for r in conn.execute("SELECT * FROM artist WHERE id = ?", (int(ref),)):
            found[r["id"]] = r
    for r in conn.execute("SELECT * FROM artist WHERE name = ?", (ref,)):
        found[r["id"]] = r
    if not found:
        raise MergeError(f"no artist '{ref}' (an id or the exact name)")
    if len(found) > 1:
        which = ", ".join(f"{r['id']} {r['name']}" for r in found.values())  # nested same quotes need Python 3.12
        raise MergeError(f"'{ref}' could be more than one artist ({which}): use the id")
    return next(iter(found.values()))


def counts(conn: sqlite3.Connection, artist_id: int) -> dict:
    return {"files": conn.execute("SELECT COUNT(*) FROM file WHERE artist_id = ?", (artist_id,)).fetchone()[0],
            "releases": conn.execute("SELECT COUNT(*) FROM release WHERE artist_id = ?", (artist_id,)).fetchone()[0]}


def references(conn: sqlite3.Connection, artist_id: int) -> dict[str, int]:
    """{'table.column': rows} for every place that still points at the artist (only the non-zero ones)."""
    out = {}
    for table, col in REFERENCES:
        n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (artist_id,)).fetchone()[0]
        if n:
            out[f"{table}.{col}"] = n
    return out


PENDING = "artist.merge.pending"
LOG_PATHS = 5000  # old -> new paths kept in the artist.merge event
MAX_NAME = 240    # bytes: a longer file name is refused (the temporary copy of a retag adds a few more)
ORPHAN = re.compile(r"^(\..*\.merge-.*\.tmp|.*\.flac\.m\d{1,9})$")  # what a killed retag leaves beside a file
TAGS = {"title": "tag_title", "artist": "tag_artist", "albumartist": "tag_albumartist", "album": "tag_album",
        "track": "tag_track", "disc": "tag_disc", "date": "tag_date", "isrc": "tag_isrc", "mb_track": "tag_mb_track"}


def already_merged(conn: sqlite3.Connection, ref: str, to):
    """The artist.merge event that removed `ref` (an id or the exact name) as FROM into the artist `to`, or None. Both
    sides must agree (FROM's id or name, and TO's id AND name), so a recycled id is never taken for a finished merge."""
    ref = str(ref).strip()
    for r in conn.execute("SELECT data_json FROM event_log WHERE kind = 'artist.merge' ORDER BY id DESC"):
        try:
            d = json.loads(r["data_json"] or "{}")
        except ValueError:
            continue
        frm, dto = d.get("from") or {}, d.get("to") or {}
        if (d.get("deleted") and dto.get("id") == to["id"] and dto.get("name") == to["name"]
                and (str(frm.get("id")) == ref or frm.get("name") == ref)):
            return d
    return None


def pending(conn: sqlite3.Connection) -> dict | None:
    """The unfinished merge's saved intent, or None."""
    raw = db.get_setting(conn, PENDING)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _save_pending(conn: sqlite3.Connection, pend: dict) -> None:
    db.set_setting(conn, PENDING, json.dumps(pend, ensure_ascii=False))


def _is_pair(pend: dict | None, frm, to) -> bool:
    return bool(pend) and pend["from_id"] == frm["id"] and pend["from_name"] == frm["name"] and pend["to_id"] == to["id"]


def pending_matches(pend: dict | None, ref: str, to) -> bool:
    """Is `pend` the unfinished merge of `ref` (FROM's id or exact name) into `to`?"""
    ref = str(ref).strip()
    return bool(pend) and pend["to_id"] == to["id"] and (str(pend["from_id"]) == ref or pend["from_name"] == ref)


# ---------------------------------------------------------------- duplicates

def suggestions(conn: sqlite3.Connection) -> list[dict]:
    """`artistid.find_duplicates` with each artist's tidal id, file and release counts and the merge commands to run:
    TO is the artist with a Tidal id, else the one with more files (then more releases, then the lower id). Read-only."""
    from cadence.catalog import artistid
    out = []
    for g in artistid.find_duplicates(conn):
        arts = []
        for a in g["artists"]:
            row = conn.execute("SELECT tidal_id FROM artist WHERE id = ?", (a["id"],)).fetchone()
            arts.append({**a, "tidal_id": row["tidal_id"], **counts(conn, a["id"])})
        tidal = [a for a in arts if a["tidal_id"] is not None]
        to = min(tidal or arts, key=lambda a: (-a["files"], -a["releases"], a["id"]))
        commands, notes = [], []
        for a in arts:
            if a["id"] == to["id"]:
                continue
            if a["tidal_id"] is not None and to["tidal_id"] is not None:
                notes.append(f"{a['id']} and {to['id']} both have a Tidal id: `artist merge` would refuse; check they "
                             "are the same person first")
            elif a["mbid"] and to["mbid"] and a["mbid"] != to["mbid"]:
                notes.append(f"{a['id']} and {to['id']} have different MusicBrainz ids: `artist merge` would refuse")
            else:
                commands.append(f"cadence artist merge {a['id']} {to['id']}")
        out.append({**g, "artists": arts, "to": to["id"], "commands": commands, "notes": notes})
    return out


# ---------------------------------------------------------------- planning

def target_folder(library: Path, name: str) -> str:
    """The library folder an artist's files go in: an existing folder of that name (up to case and diacritics), else the
    name the library layout gives it."""
    return existing_folder(library, name) or naming.album_dir(name, "x").split("/")[0]


def _bad(text: str) -> bool:
    """A NUL, newline or other control character: not something a library path or an artist name may hold."""
    return any(unicodedata.category(c) == "Cc" for c in text or "")


def _fold(rel: str) -> str:
    """A path as a case- and normalisation-insensitive file system sees it."""
    return unicodedata.normalize("NFC", rel).casefold()


def _has_symlink(root: Path, rel: str) -> bool:
    """Is the file (or a folder above it, inside the library) a symbolic link?"""
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        if os.path.islink(cur):
            return True
    return False


def _pure_rename(old: str, new: str, old_abs: Path, new_abs: Path) -> bool:
    """Do the two paths name ONE file, differing only in case or Unicode form (not an unrelated hard link)?"""
    try:
        return _fold(old) == _fold(new) and old_abs.samefile(new_abs)
    except OSError:
        return False


def _num(text) -> int | None:
    m = re.match(r"\s*(\d+)", str(text or ""))
    return int(m.group(1)) if m else None


def _read_tags(path: Path, rel: str) -> dict:
    """The tag facts of one file as ledger columns (+ size, mtime); {'error': ...} when unreadable."""
    r = scan.read(path, rel)
    if r.get("error"):
        return {"error": r["error"]}
    out = {col: r.get(key) for key, col in TAGS.items()}
    out.update(size=r["size"], mtime=r["mtime"], duration_s=r.get("dur"))
    return out


def _within(a, b, tol: float = 0.01) -> bool:
    return bool(a) and bool(b) and abs(a - b) <= tol * max(a, b)


def _is_that_file(conn: sqlite3.Connection, row, path: Path, rel: str) -> str | None:
    """None when the file at `path` plausibly IS the ledger row's file, else why not. Title and track number are compared
    only where both sides have a value: the row's own tag (else the planned title / number of the track the row is linked to);
    an empty ledger side is no evidence, not a mismatch. With no evidence at all the file must have the row's size or
    duration within 1%."""
    got = _read_tags(path, rel)
    if "error" in got:
        return f"the file at the new path cannot be read ({got['error']})"
    titles = {norm_title(row["tag_title"])} if (row["tag_title"] or "").strip() else set()
    tracks = {_num(row["tag_track"])} if _num(row["tag_track"]) is not None else set()
    if (not titles or not tracks) and row["recording_id"]:
        planned = conn.execute("SELECT title, number FROM track WHERE recording_id = ?", (row["recording_id"],)).fetchall()
        if not titles:
            titles = {norm_title(t["title"]) for t in planned if (t["title"] or "").strip()}
        if not tracks:
            tracks = {t["number"] for t in planned if t["number"] is not None}
    title_f = norm_title(got["tag_title"]) if (got["tag_title"] or "").strip() else None
    track_f = _num(got["tag_track"])
    compared = False
    if titles and title_f is not None:
        compared = True
        if title_f not in titles:
            return f"the file at the new path is not this file (its title is '{got['tag_title']}')"
    if tracks and track_f is not None:
        compared = True
        if track_f not in tracks:
            return f"the file at the new path is not this file (its track number is {track_f}, the ledger has {sorted(tracks)})"
    if compared or _within(row["size"], got["size"]) or _within(row["duration_s"], got["duration_s"]):
        return None
    return "the file at the new path cannot be told from another: no title or track to compare and its size / length differ"


def _retag(path: Path, from_keys: set[str], to_name: str, write: bool) -> dict:
    """What the ALBUMARTIST / ARTIST tags of a FLAC become: {'albumartist': (old, new)|None, 'artist': (old, new)|None}.
    ALBUMARTIST is set when it is missing or every value is FROM's name; ARTIST only where a value is FROM's name (other
    values, such as a collaborator, stay). With `write` the tags are written to a temporary copy beside the file and that
    copy replaces the original (os.replace), so a kill never leaves a half-written FLAC. Raises (mutagen / OSError) when
    the file is unreadable."""
    def is_from(v):
        return bool(_keys(v) & from_keys)
    f = mutagen.flac.FLAC(path)
    tags = f.tags if f.tags is not None else {}
    aa, ar = list(tags.get("albumartist", [])), list(tags.get("artist", []))
    new_aa = [to_name] if (not aa or all(is_from(v) for v in aa)) and aa != [to_name] else None
    new_ar = [to_name if is_from(v) else v for v in ar] if any(is_from(v) for v in ar) else None
    if new_ar == ar:
        new_ar = None
    if write and (new_aa or new_ar):
        tmp = path.with_name(f"{path.name}.m{os.getpid() % 10**7}")  # (the name grows by at most 8 bytes)
        try:
            shutil.copy2(path, tmp)
            g = mutagen.flac.FLAC(tmp)
            if g.tags is None:
                g.add_tags()
            for key, new in (("albumartist", new_aa), ("artist", new_ar)):
                if new:
                    if key in g.tags:
                        del g.tags[key]
                    g.tags[key.upper()] = new
            g.save()
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()
    return {"albumartist": (aa, new_aa) if new_aa else None, "artist": (ar, new_ar) if new_ar else None}


def _clean_orphans(library: Path, dirs) -> int:
    """Delete the temporary copies a killed retag left (see ORPHAN) in these library-relative folders. How many went."""
    n = 0
    for d in sorted(set(dirs)):
        try:
            entries = list(os.scandir(library / d))
        except OSError:
            continue
        for e in entries:
            if ORPHAN.match(e.name) and e.is_file(follow_symlinks=False):
                try:
                    os.unlink(e.path)
                    n += 1
                except OSError:
                    pass
    return n


def _from_keys(conn, frm) -> set[str]:
    keys = _keys(frm["name"]) | {frm["norm_name"]}
    for r in conn.execute("SELECT alias_norm FROM artist_alias WHERE artist_id = ?", (frm["id"],)):
        keys |= _keys(r[0]) | {r[0]}
    return keys


def _under(path: str, folder: str) -> bool:
    return path.startswith(folder + "/")  # (a case-exact test: SQL LIKE would fold case)


def plan(conn: sqlite3.Connection, library, frm, to, allow_missing: bool = False, pend: dict | None = None) -> dict:
    """What `execute` would do, as data; reads the ledger and the library's directory (never writes). `refusals` non-empty
    means execute would refuse. Each file: {id, old, new, action, reason, tags}; action is 'move' (rename and update),
    'adopt' (already at the new path: update the ledger), 'repoint' (not in FROM's folder: artist and tags only),
    'conflict' (the destination is taken, or the file is a symlink / hard-linked / goes where another of FROM's files goes:
    skipped), 'missing' (on neither path: the plan refuses unless `allow_missing`), 'skip' (cannot be read).
    `pend` is the saved intent of an unfinished merge of the same two artists: its spellings are used to retag."""
    library = Path(library)
    p = {"from": dict(frm), "to": dict(to), "library": str(library), "refusals": [], "releases": [], "files": [],
         "picks": [], "pick_candidates": [], "from_folders": [], "from_keys": [], "to_folder": "", "aliases": [],
         "alias_rows": 0, "references": {}, "copy": {}, "leftover_dirs": [], "delete_from": False,
         "pending": bool(_is_pair(pend, frm, to)), "sidecars": [], "stay": {"missing": 0, "skipped": 0}}
    refuse = p["refusals"].append
    if frm["id"] == to["id"]:
        refuse("FROM and TO are the same artist")
        return p
    if pend and not p["pending"]:
        refuse(f"an earlier merge of '{pend['from_name']}' (id {pend['from_id']}) into '{pend['to_name']}' (id {pend['to_id']}) "
               f"is unfinished: run `cadence artist merge {pend['from_id']} {pend['to_id']} --execute` first (or give up on "
               "it with `cadence artist merge --abandon-pending --execute`)")
        return p
    if _bad(frm["name"]) or _bad(to["name"]):
        refuse("an artist name holds a control character (a NUL or a newline): rename it first")
        return p
    if not library.is_dir():
        refuse(f"the library '{library}' does not exist")
        return p
    try:
        empty = not any(True for _ in os.scandir(library))
    except OSError as exc:
        refuse(f"the library '{library}' cannot be read ({exc})")
        return p
    if empty:
        refuse(f"the library '{library}' has no entries at all (an unmounted share?): nothing is touched")
        return p
    if frm["tidal_id"] is not None and to["tidal_id"] is not None and frm["tidal_id"] != to["tidal_id"]:
        refuse(f"both artists have a Tidal id and they differ ({frm['tidal_id']} and {to['tidal_id']}): they may be "
               "different artists; unset one with the ledger tools first if they are not")
    if frm["mbid"] and to["mbid"] and frm["mbid"] != to["mbid"]:
        refuse(f"the MusicBrainz ids differ ({frm['mbid']} and {to['mbid']}): they are different artists to MusicBrainz")
    # releases: the same title and version in TO is a release both have; merging them is a decision for the owner
    have = {(r["norm_title"], (r["version"] or "").casefold()): r for r in conn.execute(
        "SELECT id, title, norm_title, version FROM release WHERE artist_id = ?", (to["id"],))}
    for r in conn.execute("SELECT id, title, norm_title, version, available FROM release WHERE artist_id = ? ORDER BY id",
                          (frm["id"],)):
        other = have.get((r["norm_title"], (r["version"] or "").casefold()))
        p["releases"].append({"id": r["id"], "title": r["title"], "version": r["version"], "conflict": other["id"] if other else None})
        if other:
            refuse(f"release '{r['title']}' (id {r['id']}) of {frm['name']} has the same title and version as release "
                   f"'{other['title']}' (id {other['id']}) of {to['name']}: nothing is merged; settle those two releases "
                   "first (they are the same album twice)")
    p["references"] = references(conn, frm["id"])
    for col in ("tidal_id", "mbid", "ytm_channel_id"):  # TO takes what it lacks
        if frm[col] and not to[col]:
            p["copy"][col] = frm[col]
    # files
    from_keys = set(pend["from_keys"]) if p["pending"] else _from_keys(conn, frm)
    root = library.resolve()
    to_folder = pend["to_folder"] if p["pending"] else target_folder(library, to["name"])
    if _bad(to_folder):
        refuse("the library folder for the target artist holds a control character: rename the artist first")
        return p
    p["from_keys"], p["to_folder"] = sorted(from_keys), to_folder
    taken = {_fold(r[0]) for r in conn.execute("SELECT path FROM file WHERE artist_id != ? OR artist_id IS NULL", (frm["id"],))}
    claimed: dict[str, str] = {}  # folded new path -> the FROM file that goes there
    from_folders: set[str] = set()
    for f in conn.execute("SELECT * FROM file WHERE artist_id = ? ORDER BY path", (frm["id"],)):
        old, parts = f["path"], f["path"].split("/")
        entry = {"id": f["id"], "old": old, "new": None, "action": "repoint", "reason": "", "tags": None}
        p["files"].append(entry)
        try:
            if _bad(old):
                raise GetAlbumError(f"a control character in the path {old!r}")
            old_abs = safe_target(library, old)
            if len(parts) > 1 and norm_artist(parts[0]) == frm["norm_name"]:
                from_folders.add(parts[0])
                entry["new"] = "/".join([to_folder, *parts[1:]])
                new_abs = safe_target(library, entry["new"])
            else:
                new_abs = None
        except (GetAlbumError, ValueError, OSError) as exc:
            refuse(str(exc))
            entry["action"] = "skip"
            continue
        if len(posixpath.basename(entry["new"] or old).encode()) > MAX_NAME:
            refuse(f"the file name is longer than {MAX_NAME} bytes ({posixpath.basename(entry['new'] or old)[:40]!r}...): "
                   "rename it first")
            entry["action"] = "skip"
            continue
        old_exists = os.path.lexists(root / old)
        new_exists = new_abs is not None and os.path.lexists(root / entry["new"])
        why = None
        if old_exists and _has_symlink(root, old):
            why = "it is a symbolic link (or sits in a linked folder): it is not renamed or rewritten"
        elif old_exists and os.lstat(root / old).st_nlink > 1:
            why = f"it has {os.lstat(root / old).st_nlink} hard links: renaming or retagging it would split them"
        moving = bool(entry["new"]) and entry["new"] != old
        if moving:
            key = _fold(entry["new"])
            if key in taken:
                why = why or "the ledger already has another file at the new path (up to case)"
            elif key in claimed:
                why = why or f"another file of {frm['name']} ({claimed[key]}) goes to the same new path"
            else:
                claimed[key] = old
            if why:
                entry.update(action="conflict", reason=why)
            elif old_exists and new_exists and not _pure_rename(old, entry["new"], old_abs, new_abs):
                entry.update(action="conflict", reason="a file already exists at the new path")
            elif old_exists:
                entry["action"] = "move"
            elif new_exists:
                if _has_symlink(root, entry["new"]):
                    entry.update(action="conflict", reason="the file at the new path is a symbolic link")
                elif reason := _is_that_file(conn, f, new_abs, entry["new"]):
                    entry.update(action="conflict", reason=reason)
                else:
                    entry["action"] = "adopt"
            else:
                entry.update(action="missing", reason="the file is on neither its old nor its new path")
        elif why:
            entry.update(action="conflict", reason=why)
        elif not old_exists:
            entry.update(action="missing", reason="the file is on neither its old nor its new path")
        here = {"move": old_abs, "adopt": new_abs, "repoint": old_abs}.get(entry["action"])
        if here is not None:
            if here.suffix.lower() == ".flac":
                try:
                    entry["tags"] = _retag(here, from_keys, to["name"], write=False)
                except Exception as exc:
                    entry.update(action="skip", reason=f"tags cannot be read ({type(exc).__name__}): left alone")
            else:
                entry["reason"] = "not FLAC: tags not edited"
    gone = [e for e in p["files"] if e["action"] == "missing"]
    if gone and not allow_missing:
        refuse(f"{len(gone)} file(s) of {frm['name']} are on neither their old nor their new path in the library "
               f"(an unmounted share? a name in another Unicode form?), e.g. {gone[0]['old']!r}: nothing is merged. Fix the "
               "library, or pass --allow-missing to merge anyway (their rows are kept as they are)")
    p["stay"] = {"missing": len(gone), "skipped": sum(1 for e in p["files"] if e["action"] in ("conflict", "skip"))}
    # sidecars: files in FROM's folders the ledger does not know (cover.jpg, .lrc, .cue ...) travel with the album
    staying_paths = [e["old"] for e in p["files"] if e["action"] in ("conflict", "skip", "missing")]
    side_dirs = {posixpath.dirname(e["old"]) for e in p["files"] if e["new"]} | from_folders
    for d in sorted(side_dirs):
        if not (root / d).is_dir() or os.path.islink(root / d) or _bad(d):
            continue
        folder = d.split("/", 1)[0]
        try:
            names = sorted(os.listdir(root / d))
        except OSError:
            continue
        for name in names:
            rel = f"{d}/{name}"
            if name.startswith(".") or ORPHAN.match(name) or not os.path.isfile(root / rel) and not os.path.islink(root / rel):
                continue
            if conn.execute("SELECT 1 FROM file WHERE path = ?", (rel,)).fetchone():
                continue
            side = {"old": rel, "new": f"{to_folder}{rel[len(folder):]}", "dir": d, "action": "move", "reason": ""}
            key = _fold(side["new"])
            if _bad(rel) or len(name.encode()) > MAX_NAME:
                refuse(f"the sidecar name {rel!r} holds a control character or is longer than {MAX_NAME} bytes")
                side.update(action="skip", reason="unusable name")
            elif any(_under(x, d) for x in staying_paths):
                side.update(action="stay", reason="files of this folder stay where they are, so it does too")
            elif os.path.islink(root / rel):
                side.update(action="conflict", reason="it is a symbolic link")
            elif key in taken or key in claimed or os.path.lexists(root / side["new"]):
                side.update(action="conflict", reason="a file already exists at the new path")
            else:
                claimed[key] = rel
            p["sidecars"].append(side)
    # library folders that will be left behind
    moving_now = {f["old"] for f in p["files"] if f["action"] == "move"} | {x["old"] for x in p["sidecars"] if x["action"] == "move"}
    for folder in sorted(from_folders):
        if not _empties(library / folder, library, moving_now):
            p["leftover_dirs"].append(folder)
    # card picks
    staying = [f["old"] for f in p["files"] if f["action"] in ("conflict", "skip", "missing")]
    folders = from_folders | (set(pend["from_folders"]) if p["pending"] else set())
    p["pick_candidates"] = _pick_candidates(conn, folders, to_folder)
    p["picks"] = _pick_actions(conn, p["pick_candidates"], lambda key: any(_under(s, key) for s in staying))
    p["from_folders"] = sorted(from_folders)
    # aliases
    p["aliases"] = [frm["name"]]
    p["alias_rows"] = conn.execute("SELECT COUNT(*) FROM artist_alias WHERE artist_id = ?", (frm["id"],)).fetchone()[0]
    p["delete_from"] = not any(f["action"] in ("conflict", "skip") for f in p["files"])
    return p


def _empties(path: Path, library: Path, moving: set[str]) -> bool:
    """Would `path` hold nothing once the files in `moving` (library-relative) are gone? (Subfolders count.)"""
    try:
        entries = list(os.scandir(path))
    except OSError:
        return True
    for e in entries:
        rel = os.path.relpath(e.path, library).replace(os.sep, "/")
        if e.is_dir(follow_symlinks=False):
            if not _empties(Path(e.path), library, moving):
                return False
        elif rel not in moving:
            return False
    return True


# ---------------------------------------------------------------- doing it

def _repoint_rows(conn: sqlite3.Connection, frm_id: int, to_id: int, to_norm: str) -> dict:
    """Step 2 (the caller commits): every row that points at FROM and does not depend on a file moving."""
    n = {}
    for table, col in REFERENCES:
        if table in ("file", "artist_alias"):
            continue
        n[table] = n.get(table, 0) + conn.execute(f"UPDATE {table} SET {col} = ? WHERE {col} = ?", (to_id, frm_id)).rowcount
    # a pending "this is an alias of that" suggestion between the two is moot now
    conn.execute("UPDATE assist_suggestion SET state = 'stale' WHERE kind = 'alias' AND state = 'pending' "
                 "AND artist_id = target_artist_id")
    conn.execute("DELETE FROM artist_alias WHERE artist_id = ? AND alias_norm = ?", (frm_id, to_norm))
    n["artist_alias"] = conn.execute("UPDATE artist_alias SET artist_id = ? WHERE artist_id = ?", (to_id, frm_id)).rowcount
    return n


def execute(conn: sqlite3.Connection, library, frm, to, *, out=print, allow_missing: bool = False) -> dict:
    """Do the merge (see the module doc). The caller holds the fetch lock and has backed the ledger up. Raises MergeError
    when `plan` refuses; otherwise returns {moved, adopted, repointed, missing, skipped: [(old, why)], failed: [(old, why)],
    deleted, picks, picks_dropped, removed_dirs, paths, ...}. Running it again after a partial run finishes the job; after a
    complete one FROM no longer exists, so there is nothing to do."""
    library = Path(library)
    pend = pending(conn)
    if pend and not _is_pair(pend, frm, to):
        raise MergeError(f"an earlier merge of '{pend['from_name']}' (id {pend['from_id']}) into '{pend['to_name']}' "
                         f"(id {pend['to_id']}) is unfinished: run `cadence artist merge {pend['from_id']} {pend['to_id']} "
                         "--execute` first")
    pl = plan(conn, library, frm, to, allow_missing, pend)
    if pl["refusals"]:
        raise MergeError("; ".join(pl["refusals"]))
    res = {"moved": 0, "adopted": 0, "repointed": 0, "missing": [], "skipped": [], "failed": [], "deleted": False,
           "picks": 0, "picks_dropped": [], "removed_dirs": [], "alias": None, "paths": [], "sidecars": 0}
    touched = {posixpath.dirname(x) for f in pl["files"] for x in (f["old"], f["new"]) if x} | set(pl["from_folders"]) \
        | {pl["to_folder"]} | {posixpath.dirname(x) for pair in (pend or {}).get("moved", []) for x in pair}
    res["orphans"] = _clean_orphans(library, touched)  # temporary copies of a retag that was killed, before any work
    if pend is None:
        pend = {"from_id": frm["id"], "from_name": frm["name"], "to_id": to["id"], "to_name": to["name"],
                "to_folder": pl["to_folder"], "from_folders": pl["from_folders"], "from_keys": pl["from_keys"],
                "picks": pl["pick_candidates"], "lossless": [[f, pl["to_folder"]] for f in pl["from_folders"]],
                "moved": [], "logged": False}
    else:
        pend["from_folders"] = sorted(set(pend["from_folders"]) | set(pl["from_folders"]))
    # 2: the intent and the rows that do not depend on the files, in one transaction
    try:
        n = _repoint_rows(conn, frm["id"], to["id"], to["norm_name"])
        for col in ("tidal_id", "mbid", "ytm_channel_id"):
            if col in pl["copy"]:
                if col == "tidal_id":  # UNIQUE: FROM lets go of it first
                    conn.execute("UPDATE artist SET tidal_id = NULL, tidal_match = 'none', tidal_candidates = NULL "
                                 "WHERE id = ?", (frm["id"],))
                    conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = ?, tidal_candidates = NULL, "
                                 "catalog_synced_at = NULL WHERE id = ?", (pl["copy"][col], frm["tidal_match"], to["id"]))
                else:
                    conn.execute(f"UPDATE artist SET {col} = ? WHERE id = ?", (pl["copy"][col], to["id"]))
        if frm["followed"] and not to["followed"]:
            conn.execute("UPDATE artist SET followed = 1 WHERE id = ?", (to["id"],))
        conn.execute("DELETE FROM setting WHERE key = ?", (f"covers_checked:{frm['id']}",))
        _save_pending(conn, pend)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    res["rows"] = n
    # 3: the files, one at a time
    from_keys = set(pend["from_keys"])
    root = library.resolve()
    save_every = 1 if len(pl["files"]) <= 500 else 25  # (the intent is saved with the files done, so a resume misses none)
    for i, f in enumerate(pl["files"], 1):
        old_abs, act = safe_target(library, f["old"]), f["action"]
        if act in ("conflict", "skip"):
            res["skipped"].append((f["old"], f["reason"]))
            continue
        new_abs = safe_target(library, f["new"]) if f["new"] else None
        sets = {"artist_id": to["id"]}
        renamed = False
        try:
            if act == "move":
                # the destination is checked again, BEFORE anything is written: a file that appeared there is never overwritten
                if os.path.lexists(root / f["new"]) and not _pure_rename(f["old"], f["new"], old_abs, new_abs):
                    res["skipped"].append((f["old"], "a file appeared at the new path"))
                    continue
                new_abs.parent.mkdir(parents=True, exist_ok=True)
                os.rename(old_abs, new_abs)
                renamed = True
            here = old_abs if act in ("repoint", "missing") else new_abs
            flac = act in ("move", "adopt", "repoint") and here.suffix.lower() == ".flac" and here.exists()
            if flac:
                try:
                    _retag(here, from_keys, to["name"], write=True)
                except Exception:
                    if renamed and not os.path.lexists(old_abs):
                        os.rename(new_abs, old_abs)  # put it back: a file that cannot be retagged stays untouched
                    raise
                got = _read_tags(here, f["new"] or f["old"])
                if "error" not in got:
                    sets.update(got)
            if act in ("move", "adopt"):
                sets["path"] = f["new"]
        except Exception as exc:
            res["failed"].append((f["old"], f"{type(exc).__name__}: {exc}"))
            continue
        try:
            conn.execute(f"UPDATE file SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), f["id"]))
            if "path" in sets:
                conn.execute("UPDATE lossless_wait SET path = ? WHERE path = ?", (f["new"], f["old"]))
            conn.commit()
        except Exception as exc:
            conn.rollback()
            res["failed"].append((f["old"], f"the file was moved but its row could not be updated "
                                            f"({type(exc).__name__}: {exc}); run the merge again"))
            continue
        if act == "missing":
            res["missing"].append(f["old"])
        else:
            res[{"move": "moved", "adopt": "adopted"}.get(act, "repointed")] += 1
        if act in ("move", "adopt"):
            res["paths"].append([f["old"], f["new"]])
            pend["moved"].append([f["old"], f["new"]])
            if i % save_every == 0:
                _save_pending(conn, pend)
                conn.commit()
    # sidecars (cover.jpg, .lrc ...) travel with the album: never over an existing file; not from a folder whose files stay
    stay = [old for old, _ in res["skipped"] + res["failed"]] + res["missing"]
    for sd in pl["sidecars"]:
        if sd["action"] != "move":
            res["skipped"].append((sd["old"], sd["reason"]))
            continue
        if any(_under(x, sd["dir"]) for x in stay):
            res["skipped"].append((sd["old"], "files of this folder stay where they are, so it does too"))
            continue
        try:
            src, dst = safe_target(library, sd["old"]), safe_target(library, sd["new"])
            if os.path.lexists(root / sd["new"]):
                res["skipped"].append((sd["old"], "a file already exists at the new path"))
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
        except Exception as exc:
            res["failed"].append((sd["old"], f"{type(exc).__name__}: {exc}"))
            continue
        res["sidecars"] += 1
        res["paths"].append([sd["old"], sd["new"]])
        pend["moved"].append([sd["old"], sd["new"]])
    tot = pend.setdefault("totals", {"moved": 0, "adopted": 0, "repointed": 0, "missing": 0, "sidecars": 0})
    for k in tot:
        tot[k] += len(res[k]) if isinstance(res[k], list) else res[k]
    _save_pending(conn, pend)
    conn.commit()
    return _finish(conn, library, pend, to, res)


def finish(conn: sqlite3.Connection, library, to) -> dict:
    """Finish an unfinished merge whose FROM artist is already gone (the intent is still saved): the card picks, the
    lossless_wait folders, the alias, the log entry and the empty folders. MergeError when there is nothing pending."""
    pend = pending(conn)
    if pend is None or pend["to_id"] != to["id"]:
        raise MergeError("no unfinished merge into this artist")
    res = {"moved": 0, "adopted": 0, "repointed": 0, "missing": [], "skipped": [], "failed": [], "deleted": False,
           "picks": 0, "picks_dropped": [], "removed_dirs": [], "alias": None, "paths": [], "rows": {}, "sidecars": 0,
           "orphans": 0}
    return _finish(conn, Path(library), pend, to, res)


def _finish(conn: sqlite3.Connection, library: Path, pend: dict, to, res: dict) -> dict:
    """Steps 4 and 5 from the saved intent (idempotent: a re-run after a crash does what is left)."""
    frm = conn.execute("SELECT * FROM artist WHERE id = ? AND name = ?", (pend["from_id"], pend["from_name"])).fetchone()
    left = conn.execute("SELECT COUNT(*) FROM file WHERE artist_id = ?", (pend["from_id"],)).fetchone()[0] if frm else 0

    def stays(key):
        return conn.execute("SELECT 1 FROM file WHERE substr(path, 1, ?) = ?", (len(key) + 1, key + "/")).fetchone() is not None
    try:
        for pick in _pick_actions(conn, pend["picks"], stays):
            if pick["action"] == "renamed":
                conn.execute("UPDATE card_pick SET key = ?, updated_at = datetime('now') WHERE profile = ? AND scope = ? "
                             "AND key = ?", (pick["new"], pick["profile"], pick["scope"], pick["key"]))
            elif pick["action"].startswith("dropped"):
                conn.execute("DELETE FROM card_pick WHERE profile = ? AND scope = ? AND key = ?",
                             (pick["profile"], pick["scope"], pick["key"]))
                res["picks_dropped"].append(f"{pick['scope']} '{pick['key']}': {pick['action']}")
            else:
                continue
            res["picks"] += 1
        for folder, target in pend["lossless"]:  # the targets lossless_wait remembers for tracks FROM's releases still lack
            if not stays(folder):
                conn.execute("UPDATE lossless_wait SET path = ? || substr(path, ?) WHERE substr(path, 1, ?) = ?",
                             (target, len(folder) + 1, len(folder) + 1, folder + "/"))
        gone = frm is None
        if frm is not None and left == 0 and not references(conn, frm["id"]):
            conn.execute("DELETE FROM artist WHERE id = ?", (frm["id"],))
            gone = True
        res["deleted"] = gone
        if gone:
            added = alias_mod.add_alias(conn, pend["from_name"], to["name"], f"merged from artist {pend['from_id']}",
                                        repoint_files=False)  # (other artists' files are never taken by tag)
            res["alias"] = None if "error" in added else added
            if "error" in added:
                res["alias_error"] = added["error"]
        if not (gone and pend.get("logged")):
            moved, tot = pend["moved"], pend.get("totals", {})
            db.log_event(conn, "artist.merge" if gone else "artist.merge.partial", f"{pend['from_name']} -> {to['name']}",
                         f"Artist '{pend['from_name']}' (id {pend['from_id']}) " + ("merged into" if gone else "partly merged into")
                         + f" '{to['name']}' (id {to['id']}): {tot.get('moved', 0)} file(s) moved, {tot.get('adopted', 0)} adopted, "
                         f"{tot.get('repointed', 0)} repointed, {tot.get('sidecars', 0)} sidecar(s), {len(res['skipped'])} skipped, "
                         f"{len(res['failed'])} failed",
                         {"from": {"id": pend["from_id"], "name": pend["from_name"]}, "to": {"id": to["id"], "name": to["name"]},
                          "releases": res["rows"].get("release", 0), "moved": tot.get("moved", 0), "adopted": tot.get("adopted", 0),
                          "repointed": tot.get("repointed", 0), "sidecars": tot.get("sidecars", 0),
                          "missing": tot.get("missing", 0), "skipped": len(res["skipped"]),
                          "failed": len(res["failed"]), "picks": res["picks"], "deleted": gone,
                          "alias": pend["from_name"] if res["alias"] else None, "paths": moved[:LOG_PATHS],
                          "paths_truncated": len(moved) > LOG_PATHS})
            pend["logged"] = gone
        _save_pending(conn, pend)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    # 5: folders left empty (only a truly empty folder is removed), then the intent is done
    root, dirs = library.resolve(), set()
    _clean_orphans(library, {posixpath.dirname(x) for pair in pend["moved"] for x in pair} | set(pend["from_folders"]))
    for folder in pend["from_folders"]:  # whatever the first run's list missed: every folder under FROM's own that is empty
        top = root / folder
        if top.is_dir() and not os.path.islink(top):
            for dirpath, _dn, _fn in os.walk(top, topdown=False):
                dirs.add(Path(dirpath))
    for old, _new in pend["moved"]:
        try:
            d = safe_target(library, old).parent
        except (GetAlbumError, ValueError, OSError):
            continue
        while d != root and root in d.parents:
            dirs.add(d)
            d = d.parent
    for d in sorted(dirs, key=lambda d: len(d.parts), reverse=True):  # deepest first, so a parent can empty out too
        try:
            d.rmdir()
        except OSError:
            continue
        res["removed_dirs"].append(str(d.relative_to(root)))
    if res["deleted"]:
        conn.execute("DELETE FROM setting WHERE key = ?", (PENDING,))
        conn.commit()
    return res


def abandon(conn: sqlite3.Connection) -> dict | None:
    """Clear the saved intent of an unfinished merge without touching a file (a dead end: the artist was deleted by hand,
    the library is gone ...). Returns what was cleared, or None when nothing was pending. The caller commits."""
    pend = pending(conn)
    if pend is None:
        return None
    conn.execute("DELETE FROM setting WHERE key = ?", (PENDING,))
    db.log_event(conn, "artist.merge.abandoned", f"{pend['from_name']} -> {pend['to_name']}",
                 f"The unfinished merge of '{pend['from_name']}' (id {pend['from_id']}) into '{pend['to_name']}' (id "
                 f"{pend['to_id']}) was given up: {len(pend['moved'])} file(s) had been moved", {
                     "from": {"id": pend["from_id"], "name": pend["from_name"]}, "to": {"id": pend["to_id"], "name": pend["to_name"]},
                     "paths": pend["moved"][:LOG_PATHS]})
    return pend


def _pick_candidates(conn: sqlite3.Connection, from_folders: set[str], to_folder: str) -> list[dict]:
    """The card_pick rows keyed on one of FROM's folders and the key each would get under TO's folder."""
    out = []
    for r in conn.execute("SELECT profile, scope, key FROM card_pick ORDER BY profile, scope, key"):
        top, _, rest = r["key"].partition("/")
        if top not in from_folders or (r["scope"] == "artist") == bool(rest):
            continue
        new = to_folder if r["scope"] == "artist" else f"{to_folder}/{rest}"
        if new != r["key"]:
            out.append({"profile": r["profile"], "scope": r["scope"], "key": r["key"], "new": new})
    return out


def _pick_actions(conn: sqlite3.Connection, candidates: list[dict], stays) -> list[dict]:
    """What happens to each candidate that still exists: 'renamed' to the TO key, 'dropped' when that key already has a
    rule (TO's own, or the first of two FROM folders that map to one key: the first wins), or 'kept' while `stays(key)` says
    files are still under the old key."""
    out, taken = [], set()
    for c in candidates:
        if not conn.execute("SELECT 1 FROM card_pick WHERE profile = ? AND scope = ? AND key = ?",
                            (c["profile"], c["scope"], c["key"])).fetchone():
            continue  # (already rewritten by an earlier run)
        if stays(c["key"]):
            action = "kept (files of it stay where they are)"
        elif (c["profile"], c["scope"], c["new"]) in taken or conn.execute(
                "SELECT 1 FROM card_pick WHERE profile = ? AND scope = ? AND key = ?",
                (c["profile"], c["scope"], c["new"])).fetchone():
            action = "dropped (the target key already has a rule: that one is kept)"
        else:
            action = "renamed"
            taken.add((c["profile"], c["scope"], c["new"]))
        out.append({**c, "action": action})
    return out
