"""The library quarantine: lossy files you picked by hand are MOVED to a trash folder (so you can restore them), never
deleted.

Hard rule 1 (docs/PROJECT.md) is to never delete or overwrite a user file. Here that means:

  * `move` / `restore` never write the final name directly and never overwrite. A file is published with a hard link
    (`os.link` fails if the name exists), and the source is only unlinked afterwards. When a hard link isn't possible
    (another filesystem, or one without hard links), the file is copied to `<dst>.cadence-part`, fsynced, size-checked and
    published from there. On ANY failure that part file is removed and the source is left alone.
  * `empty` is the ONLY function that unlinks anything from the trash, and it refuses paths outside the trash root.
  * every function that changes the disk or the ledger takes `dry_run` (default True).

Ledger paths are library-relative ("Artist/Album/01 - Title.m4a"). The trash holds <trash_root>/<batch id>/<that path>.

What if it crashes? `move` goes like this for each file:

1. INSERT trash_item with the `file` row snapshot and COMMIT (the intent).
2. Rename the file.
3. DELETE the `file` row and COMMIT.

A crash after 1 leaves an item whose file is still in the library. A crash after 2 leaves the file in the trash with its item
recorded and the `file` row still there. Nothing is ever untracked, and the next real `move` (see `_reconcile`) finishes
either case. A batch's n_files stays 0 until the batch ends, which marks it as unfinished. These functions commit, because
the intent has to be saved before the rename.

If the process dies between the copy and the unlink, both files exist. `_reconcile` finishes the move when the sizes are
equal, and drops the (partial) trash copy when they're different. `empty` only touches FINISHED batches (n_files > 0).

The one thing you lose: deleting a `file` row cascades (ON DELETE CASCADE) into `link_review` and `assist_suggestion`. Those
rows are NOT snapshotted and NOT restored. `move` reports how many it dropped as `cascaded`.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db


class TrashError(Exception):
    pass


# ---------------------------------------------------------------- path safety

def _clean_rel(rel) -> str:
    """The library-relative path, or TrashError: no empty / '.' / '..' part, not absolute, no NUL."""
    if (not isinstance(rel, str) or not rel or "\0" in rel or rel.startswith("/") or os.path.isabs(rel)
            or any(p in ("", ".", "..") for p in rel.split("/"))):
        raise TrashError(f"unsafe path: {rel!r}")
    return rel


def _target(root: str, rel) -> str:
    """root (a realpath) + the relative path; TrashError when it is hostile or its parent chain crosses a symlink."""
    rel = _clean_rel(rel)
    p = os.path.join(root, *rel.split("/"))
    parent = os.path.dirname(p)
    if os.path.realpath(parent) != parent:
        raise TrashError(f"path escapes the root (symlink in its folders): {rel!r}")
    return p


def _roots(library: str, trash_root: str) -> tuple[str, str]:
    lib, trash = os.path.realpath(library), os.path.realpath(trash_root)
    if not os.path.isdir(lib):
        raise TrashError(f"the library is not a folder: {library}")
    if lib == trash or trash.startswith(lib + os.sep) or lib.startswith(trash + os.sep):
        raise TrashError("the trash folder and the library must not contain each other")
    return lib, trash


def _prune(folder: str, stop: str) -> None:
    """Remove folder and its parents while they are EMPTY (os.rmdir refuses otherwise), never `stop` or above it."""
    while folder != stop and folder.startswith(stop + os.sep) and not os.path.islink(folder):
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


PART = ".cadence-part"
_NO_LINK = {errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK, errno.ENOSYS}


def _retry(fn, tries: int = 4, delay: float = 0.2):
    """Run fn(); a 'database is locked/busy' OperationalError is retried a few times with a short sleep."""
    for i in range(tries):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if i == tries - 1 or ("locked" not in msg and "busy" not in msg):
                raise
            time.sleep(delay * (i + 1))


def _taken(dst: str) -> FileExistsError:
    return FileExistsError(errno.EEXIST, "target exists", dst)


def _publish(part: str, dst: str) -> None:
    """Make `part` appear as `dst` without ever replacing an existing dst."""
    try:
        os.link(part, dst)                       # FileExistsError when dst exists
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise _taken(dst) from exc
        if exc.errno not in _NO_LINK - {errno.EXDEV}:
            raise
    # a filesystem without hard links: the best possible is check-then-rename
    if os.path.lexists(dst):
        raise _taken(dst)
    os.rename(part, dst)


def _copy_publish(src: str, dst: str, warnings: list) -> None:
    part = dst + PART
    if os.path.isfile(part) and not os.path.islink(part):
        os.unlink(part)                          # an abandoned part of ours (a crash); the name is reserved
    size = os.path.getsize(src)
    created = False
    try:
        with open(src, "rb") as s, open(part, "xb") as d:    # 'x': fails rather than overwrite
            created = True
            shutil.copyfileobj(s, d)
            d.flush()
            os.fsync(d.fileno())
        try:
            shutil.copystat(src, part)
        except OSError as exc:                   # the data is safe; only times / modes are missing
            warnings.append(f"copied {dst} but could not copy its times/permissions: {exc}")
        if os.path.getsize(part) != size:
            raise OSError(f"copy to {dst} has the wrong size; the source was kept")
        _publish(part, dst)
    except BaseException:
        if created:
            try:
                os.unlink(part)
            except OSError:
                pass
        raise
    try:
        os.unlink(part)                          # no-op if _publish renamed it
    except FileNotFoundError:
        pass
    except OSError as exc:
        warnings.append(f"could not remove {part}: {exc}")


def _move_file(src: str, dst: str) -> list:
    """Move src to dst without ever overwriting dst (FileExistsError when it exists). Returns a list of warnings.
    Same filesystem: os.link + unlink. Otherwise copy to <dst>.cadence-part, fsync, verify, publish with os.link, then
    unlink the source. The source is unlinked only after dst is published; on failure nothing is left at dst."""
    warnings: list = []
    if os.path.lexists(dst):
        raise _taken(dst)
    try:
        os.link(src, dst)
        linked = True
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise _taken(dst) from exc
        if exc.errno not in _NO_LINK:
            raise
        linked = False
    if not linked:
        _copy_publish(src, dst, warnings)
    try:
        os.unlink(src)                           # only after dst is published
    except FileNotFoundError:
        pass
    except OSError:
        try:
            os.unlink(dst)                       # we created dst a moment ago; keep the source as the one copy
        except OSError:
            pass
        raise
    return warnings


# ---------------------------------------------------------------- plan

def _on_disk(lib: str, rel, cache: dict) -> bool:
    """A real (non-symlink) file at the library-relative path; one stat per distinct path."""
    if rel not in cache:
        try:
            p = _target(lib, rel)
            cache[rel] = not os.path.islink(p) and os.path.isfile(p)
        except TrashError:
            cache[rel] = False
    return cache[rel]


def twin_ids(conn: sqlite3.Connection, library: str, file_ids) -> set[int]:
    """Which of these file ids have a lossless twin (same recording, or same canonical recording) whose file is really
    on disk. A ledger row whose file is missing does not count. Batched: one query per 500 ids, one stat per twin path."""
    lib = os.path.realpath(library)
    ids = sorted({int(i) for i in file_ids})
    pairs, cache, out = [], {}, set()
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        pairs += conn.execute(
            "SELECT f.id AS fid, f2.path AS tpath FROM file f JOIN recording r1 ON r1.id = f.recording_id "
            "JOIN recording r2 ON COALESCE(r2.canon_id, r2.id) = COALESCE(r1.canon_id, r1.id) "
            "JOIN file f2 ON f2.recording_id = r2.id AND f2.lossy = 0 AND f2.id != f.id "
            f"WHERE f.id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
    for r in pairs:
        if r["fid"] not in out and _on_disk(lib, r["tpath"], cache):
            out.add(r["fid"])
    return out


def _item(row, lib: str, conn, lossy_only: bool = True) -> dict:
    fid, path = row["id"], row["path"]
    item = {"id": fid, "path": path, "size": row["size"] or 0, "codec": row["codec"], "bitrate": row["bitrate"],
            "artist": row["artist_name"] or row["tag_artist"],
            "album": row["tag_album"] or (path.rsplit("/", 2)[-2] if path.count("/") >= 1 else None),
            "title": row["tag_title"], "twin": False, "lossy": row["lossy"] == 1, "problem": None}
    if lossy_only and row["lossy"] != 1:
        item["problem"] = "not lossy"
        return item
    try:
        p = _target(lib, path)
    except TrashError as exc:
        item["problem"] = str(exc)
        return item
    if os.path.islink(p):
        item["problem"] = "symlink"
    elif not os.path.isfile(p):
        item["problem"] = "missing on disk"
    elif conn.execute("SELECT 1 FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                      "WHERE i.path = ? AND i.state = 'trashed' AND b.n_files = 0", (path,)).fetchone():
        # Only a batch still being written (or left by a crash: n_files = 0) blocks the path; _reconcile settles it. In a
        # finished batch the old file is already in the trash under <old batch>/<path>, so a NEW file at this path is a
        # different file and its move gets a fresh batch id, hence a different trash_path.
        item["problem"] = "already in a trash batch"
    else:
        item["size"] = os.path.getsize(p)
    return item


def plan(conn: sqlite3.Connection, library: str, file_ids: list[int], *, lossy_only: bool = True) -> dict:
    """Read-only. What `move` would do with these file ids; only lossy files qualify unless lossy_only=False (then a file
    of any quality does). `twin` / `no_twin` are about lossy files only: any other file reports twin False and is not counted."""
    lib = os.path.realpath(library)
    items, seen = [], set()
    for fid in file_ids:
        if fid in seen:
            continue
        seen.add(fid)
        row = conn.execute("SELECT f.*, a.name AS artist_name FROM file f LEFT JOIN artist a ON a.id = f.artist_id "
                           "WHERE f.id = ?", (fid,)).fetchone()
        if row is None:
            items.append({"id": fid, "path": None, "size": 0, "codec": None, "bitrate": None, "artist": None,
                          "album": None, "title": None, "twin": False, "lossy": False, "problem": "no such file row"})
        else:
            items.append(_item(row, lib, conn, lossy_only))
    tw = twin_ids(conn, library, [i["id"] for i in items if i["path"] is not None and i["lossy"]])
    for i in items:
        i["twin"] = i["id"] in tw
    ok = [i for i in items if not i["problem"]]
    return {"items": items, "files": len(ok), "bytes": sum(i["size"] for i in ok),
            "no_twin": sum(1 for i in ok if i["lossy"] and not i["twin"]), "problems": len(items) - len(ok)}


# ---------------------------------------------------------------- batches

def _batch_state(conn, batch_id: int) -> str:
    counts = {r["state"]: r["n"] for r in conn.execute(
        "SELECT state, COUNT(*) AS n FROM trash_item WHERE batch_id = ? GROUP BY state", (batch_id,))}
    if not counts or counts.get("trashed") == sum(counts.values()):
        return "trashed"
    if counts.get("trashed"):
        return "partial"
    return "emptied" if counts.get("emptied") else "restored"


def _finish_batch(conn, batch_id: int, *, failed: bool = False) -> None:
    n, b = conn.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM trash_item WHERE batch_id = ?", (batch_id,)).fetchone()
    if n == 0:
        conn.execute("DELETE FROM trash_batch WHERE id = ?", (batch_id,))   # nothing moved: no batch (ledger row only)
        return
    state = "partial" if failed else _batch_state(conn, batch_id)
    conn.execute("UPDATE trash_batch SET n_files = ?, bytes = ?, state = ? WHERE id = ?", (n, b, state, batch_id))


def _drop_part(p: str) -> None:
    try:
        if os.path.isfile(p) and not os.path.islink(p):
            os.unlink(p)
    except OSError:
        pass


def _reconcile(conn, lib: str, trash: str) -> int:
    """Finish what a crashed `move` left (batches whose n_files is still 0). Returns how many items it touched."""
    touched = 0
    for b in conn.execute("SELECT id FROM trash_batch WHERE n_files = 0").fetchall():
        lost = False
        for it in conn.execute("SELECT * FROM trash_item WHERE batch_id = ? AND state = 'trashed'", (b["id"],)).fetchall():
            try:
                orig, tfile = _target(lib, it["path"]), _target(trash, it["trash_path"])
            except TrashError:
                continue
            _drop_part(tfile + PART)                                     # stray partial copies of ours
            _drop_part(orig + PART)
            t_ok = os.path.isfile(tfile) and not os.path.islink(tfile)
            if t_ok and os.path.isfile(orig) and not os.path.islink(orig):   # both: a crash between copy and unlink
                if os.path.getsize(orig) == os.path.getsize(tfile):
                    os.unlink(orig)                                      # the trash copy is whole: finish the move
                    conn.execute("DELETE FROM file WHERE path = ?", (it["path"],))
                else:                                                    # the trash copy is a partial: keep the original
                    os.unlink(tfile)
                    conn.execute("DELETE FROM trash_item WHERE id = ?", (it["id"],))
                    lost = True
                touched += 1
            elif t_ok and not os.path.lexists(orig):                     # moved, ledger row not deleted yet
                conn.execute("DELETE FROM file WHERE path = ?", (it["path"],))
                touched += 1
            elif not os.path.lexists(tfile) and os.path.isfile(orig):    # intent recorded, move never happened
                conn.execute("DELETE FROM trash_item WHERE id = ?", (it["id"],))
                touched, lost = touched + 1, True
        _finish_batch(conn, b["id"], failed=lost)
    # finished batches: moved to the trash but the `file` row delete failed (e.g. "database is locked")
    for it in conn.execute("SELECT i.* FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                           "JOIN file f ON f.path = i.path WHERE i.state = 'trashed' AND b.n_files > 0").fetchall():
        try:
            orig, tfile = _target(lib, it["path"]), _target(trash, it["trash_path"])
        except TrashError:
            continue
        if os.path.isfile(tfile) and not os.path.islink(tfile) and not os.path.lexists(orig):
            conn.execute("DELETE FROM file WHERE path = ?", (it["path"],))
            touched += 1
    conn.commit()
    return touched


def _backup_first(conn, backup_dir) -> Path:
    folder = backup_dir or os.environ.get("CADENCE_BACKUP_DIR")
    if not folder:
        row = conn.execute("PRAGMA database_list").fetchone()
        if not row or not row["file"]:
            raise TrashError("cannot back up an in-memory ledger; pass backup=False or backup_dir")
        folder = Path(row["file"]).parent / "backups"
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return db.backup(conn, folder / f"cadence-before-trash-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.db")
    except (OSError, sqlite3.Error) as exc:
        raise TrashError(f"cannot back up the ledger first ({exc}); nothing changed") from exc


_BACKUP_RE = re.compile(r"cadence-before-trash-(\d{8}T\d{6}Z)\.db(?:\.(\d+))?")


def _prune_backups(folder: Path, keep: int = 20) -> None:
    """Keep the newest `keep` pre-trash ledger backups; no other file in the folder is touched."""
    found = []
    try:
        for f in folder.iterdir():
            m = _BACKUP_RE.fullmatch(f.name)
            if m and f.is_file() and not f.is_symlink():
                found.append(((m.group(1), int(m.group(2) or 0)), f))
    except OSError:
        return
    for _, f in sorted(found, key=lambda t: t[0], reverse=True)[keep:]:
        try:
            f.unlink()
        except OSError:
            pass


def _cascade_count(conn, fid: int) -> int:
    """Rows that deleting this `file` row drops through ON DELETE CASCADE (not snapshotted, not restored)."""
    return conn.execute("SELECT (SELECT COUNT(*) FROM link_review WHERE file_id = ?1) + "
                        "(SELECT COUNT(*) FROM assist_suggestion WHERE file_id = ?1)", (fid,)).fetchone()[0]


def _gone(lib: str, rel) -> bool:
    """True only when the library path CERTAINLY does not exist: a safe path whose lstat says ENOENT / ENOTDIR.
    os.path.lexists is not used: it turns any OSError (permission, I/O) into False, i.e. "absent"."""
    try:
        os.lstat(_target(lib, rel))
    except (TrashError, ValueError):
        return False
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


FORGET_PATHS_MAX = 50      # forgotten_paths in the result
FORGET_EVENT_MAX = 200     # file-row snapshots in the library.forget event


def _forget(conn, lib: str, cands: list, lossy_only: bool) -> tuple[list, list, list]:
    """Drop the `file` rows of files that are gone from the disk. Returns (forgotten paths, skipped, failed).
    One transaction: every DELETE and the single `library.forget` event (with the row snapshots) commit together, so a
    row is never gone without its snapshot. Each file is re-checked right before its row goes."""
    extra = " AND lossy = 1" if lossy_only else ""

    def run():
        conn.rollback()                                   # a retry starts clean
        snaps, skipped, failed = [], [], []
        for it in cands:
            rel = it["path"]
            row = conn.execute("SELECT * FROM file WHERE id = ?" + extra, (it["id"],)).fetchone()
            if row is None or row["path"] != rel:
                failed.append({"path": rel, "error": "row changed"})
            elif not _gone(lib, rel):                     # appeared since the plan, or cannot be told: keep the row
                skipped.append({"id": it["id"], "path": rel, "problem": "missing on disk, but it could not be confirmed"})
            else:
                snap = dict(row)
                snap["cascaded"] = {"link_review": conn.execute("SELECT COUNT(*) FROM link_review WHERE file_id = ?",
                                                                (it["id"],)).fetchone()[0],
                                    "assist_suggestion": conn.execute("SELECT COUNT(*) FROM assist_suggestion WHERE file_id = ?",
                                                                      (it["id"],)).fetchone()[0]}
                if conn.execute("DELETE FROM file WHERE id = ?" + extra, (it["id"],)).rowcount:
                    snaps.append(snap)
        if snaps:
            db.log_event(conn, "library.forget", None,
                         f"Forgot {len(snaps)} ledger row(s) whose file was already gone from the library",
                         {"n": len(snaps), "rows": snaps[:FORGET_EVENT_MAX], "capped": len(snaps) > FORGET_EVENT_MAX})
        conn.commit()
        return snaps, skipped, failed
    try:
        snaps, skipped, failed = _retry(run)
    except sqlite3.Error as exc:
        conn.rollback()
        return [], [], [{"path": i["path"], "error": f"ledger row not removed ({exc})"} for i in cands]
    return [r["path"] for r in snaps], skipped, failed


def move(conn: sqlite3.Connection, library: str, trash_root: str, file_ids: list[int], *, note: str | None = None,
         dry_run: bool = True, backup: bool = True, backup_dir: str | None = None,
         lossy_only: bool = True, forget_missing: bool = False) -> dict:
    """Quarantine lossy files (any file with lossy_only=False): move them into <trash_root>/<batch id>/<path> and drop their `file` rows (snapshotted).
    The result has `cascaded`: link_review / assist_suggestion rows dropped with those `file` rows (see the module doc).
    forget_missing=True (the web delete): a row whose file is certainly absent from the disk is not skipped but removed from
    the ledger (nothing to restore: no trash item or batch; ONE `library.forget` event keeps the row snapshots). The result
    then also has `forgotten` and `forgotten_paths` (at most FORGET_PATHS_MAX). A row whose file exists in any form, whose
    path is unsafe, or whose check fails is never forgotten."""
    lib, trash = _roots(library, trash_root)
    if dry_run:
        return {"dry_run": True, "plan": plan(conn, library, file_ids, lossy_only=lossy_only)}
    conn.commit()
    _reconcile(conn, lib, trash)
    pl = plan(conn, library, file_ids, lossy_only=lossy_only)
    forget = [i for i in pl["items"] if forget_missing and i["problem"] == "missing on disk" and _gone(lib, i["path"])]
    skipped = [{"id": i["id"], "path": i["path"], "problem": i["problem"]} for i in pl["items"]
               if i["problem"] and not any(i is f for f in forget)]
    todo = [i for i in pl["items"] if not i["problem"]]

    def answer(res: dict, forgot=(), forget_skipped=(), forget_failed=()) -> dict:
        res["skipped"] = skipped + list(forget_skipped)
        res["failed"] = res["failed"] + list(forget_failed)
        if forget_missing:
            res["forgotten"], res["forgotten_paths"] = len(forgot), list(forgot)[:FORGET_PATHS_MAX]
        return res
    if not todo and not forget:
        return answer({"batch": None, "moved": 0, "bytes": 0, "failed": [], "twins_missing": 0, "cascaded": 0})
    bak = _backup_first(conn, backup_dir) if backup else None      # only now: something will really move or be forgotten
    batch, forgot, f_skipped, f_failed = None, [], [], []
    try:
        if forget:
            forgot, f_skipped, f_failed = _forget(conn, lib, forget, lossy_only)
        if todo:
            batch = conn.execute("INSERT INTO trash_batch(note) VALUES (?)", (note,)).lastrowid
            conn.commit()
    except BaseException:
        if bak is not None:
            _prune_backups(Path(bak).parent)
        raise
    if not todo:
        if bak is not None:
            _prune_backups(Path(bak).parent)
        return answer({"batch": None, "moved": 0, "bytes": 0, "failed": [], "twins_missing": 0, "cascaded": 0},
                      forgot, f_skipped, f_failed)
    failed, moved, warnings, cascaded, done = [], {}, [], 0, False
    try:
        for it in todo:
            rel = it["path"]
            item_id = dst = None
            try:
                row = conn.execute("SELECT * FROM file WHERE id = ?" + (" AND lossy = 1" if lossy_only else ""),
                                   (it["id"],)).fetchone()
                if row is None or row["path"] != rel:
                    raise TrashError("row changed")
                src, trash_rel = _target(lib, rel), f"{batch}/{rel}"
                dst = _target(trash, trash_rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                size = os.path.getsize(src)
                item_id = conn.execute(
                    "INSERT INTO trash_item(batch_id, path, trash_path, size, file_row) VALUES (?, ?, ?, ?, ?)",
                    (batch, rel, trash_rel, size, json.dumps(dict(row), default=str))).lastrowid
                _retry(conn.commit)                         # 1) the intent is durable
            except (OSError, TrashError, sqlite3.Error) as exc:
                if isinstance(exc, sqlite3.Error):
                    conn.rollback()
                failed.append({"path": rel, "error": str(exc)})
                if dst:
                    _prune(os.path.dirname(dst), trash)
                continue
            try:
                warnings += _move_file(src, dst)            # 2) the move (never leaves anything at dst on failure)
            except OSError as exc:
                failed.append({"path": rel, "error": str(exc)})
                try:                                        # ledger row only; the file never left
                    _retry(lambda: conn.execute("DELETE FROM trash_item WHERE id = ?", (item_id,)))
                    _retry(conn.commit)
                except sqlite3.Error as exc2:               # the next move's _reconcile drops the item
                    conn.rollback()
                    failed[-1]["error"] += f"; ledger item not removed ({exc2})"
                _prune(os.path.dirname(dst), trash)
                continue
            moved[rel] = size
            try:                                            # 3) the ledger follows
                n_cascade = _retry(lambda: _cascade_count(conn, it["id"]))
                _retry(lambda: conn.execute("DELETE FROM file WHERE id = ?" + (" AND lossy = 1" if lossy_only else ""),
                                            (it["id"],)))
                _retry(conn.commit)
                cascaded += n_cascade
            except sqlite3.Error as exc:                    # moved, row still there: the next move repairs it
                conn.rollback()
                failed.append({"path": rel, "error": f"moved to the trash, but the ledger row was not deleted ({exc}); "
                                                     "the next move repairs it"})
            _prune(os.path.dirname(src), lib)
        done = True
    finally:
        def _finish():
            _finish_batch(conn, batch, failed=bool(failed) or not done)
            if moved:
                db.log_event(conn, "library.trash", str(batch),
                             f"Moved {len(moved)} {'lossy ' if lossy_only else ''}file(s) to the trash (batch {batch})" + (f": {note}" if note else ""),
                             {"batch": batch, "files": list(moved)[:200], "n": len(moved), "bytes": sum(moved.values()),
                              "failed": failed, "cascaded": cascaded})
            conn.commit()
        try:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            _retry(_finish)
        finally:
            if bak is not None:                                     # every exit path that took a backup
                _prune_backups(Path(bak).parent)
    res = {"batch": batch if moved else None, "moved": len(moved), "bytes": sum(moved.values()), "failed": failed,
           "twins_missing": sum(1 for i in todo if i["path"] in moved and i["lossy"] and not i["twin"]),
           "cascaded": cascaded}
    if warnings:
        res["warnings"] = warnings
    return answer(res, forgot, f_skipped, f_failed)


def list_batches(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT b.id, b.created_at, b.note, b.n_files, b.bytes, b.state, "
                        "(SELECT COUNT(*) FROM trash_item i WHERE i.batch_id = b.id AND i.state = 'trashed') AS n_trashed "
                        "FROM trash_batch b ORDER BY b.id DESC").fetchall()
    return [dict(r) for r in rows]


def show_batch(conn: sqlite3.Connection, batch_id: int) -> dict:
    b = conn.execute("SELECT * FROM trash_batch WHERE id = ?", (batch_id,)).fetchone()
    if b is None:
        raise TrashError(f"no trash batch {batch_id}")
    items = conn.execute("SELECT id, batch_id, path, trash_path, size, state, restored_at, emptied_at FROM trash_item "
                         "WHERE batch_id = ? ORDER BY id", (batch_id,)).fetchall()
    return {**dict(b), "items": [dict(i) for i in items]}


# ---------------------------------------------------------------- restore

def restore(conn: sqlite3.Connection, library: str, trash_root: str, *, batch_id: int | None = None,
            item_ids: list[int] | None = None, dry_run: bool = True) -> dict:
    """Put trashed files back (and their `file` rows). Never overwrites: a taken path is skipped."""
    if batch_id is None and item_ids is None:
        raise TrashError("restore needs a batch_id or item_ids")
    lib, trash = _roots(library, trash_root)
    sql, args = "SELECT * FROM trash_item WHERE state = 'trashed'", []
    if batch_id is not None:
        sql, args = sql + " AND batch_id = ?", args + [batch_id]
    if item_ids is not None:
        sql, args = sql + f" AND id IN ({','.join('?' * len(item_ids))})", args + list(item_ids)
    items = conn.execute(sql + " ORDER BY id", args).fetchall()
    if not dry_run:
        conn.commit()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(file)")}
    restored, skipped, batches, warnings = 0, [], set(), []
    for it in items:
        try:
            orig, tfile = _target(lib, it["path"]), _target(trash, it["trash_path"])
            snap = json.loads(it["file_row"])
            if snap.get("path") != it["path"]:
                raise TrashError("the snapshot path differs from the item path")
        except (TrashError, ValueError) as exc:
            skipped.append({"path": it["path"], "reason": f"unsafe: {exc}"})
            continue
        if os.path.lexists(orig):
            skipped.append({"path": it["path"], "reason": "path taken"})
        elif os.path.islink(tfile) or not os.path.isfile(tfile):
            skipped.append({"path": it["path"], "reason": "trash file missing"})
        elif dry_run:
            restored += 1
        else:
            # DB changes and the rename in one transaction: the ledger never says "restored" if the rename failed.
            put_back = False
            try:
                if not conn.execute("SELECT 1 FROM file WHERE path = ?", (it["path"],)).fetchone():
                    row = {k: v for k, v in snap.items() if k in cols}
                    for col, tbl in (("artist_id", "artist"), ("recording_id", "recording")):
                        if row.get(col) is not None and not conn.execute(
                                f"SELECT 1 FROM {tbl} WHERE id = ?", (row[col],)).fetchone():
                            row[col] = None
                    if row.get("id") is not None and conn.execute("SELECT 1 FROM file WHERE id = ?", (row["id"],)).fetchone():
                        del row["id"]
                    conn.execute(f"INSERT INTO file({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
                conn.execute("UPDATE trash_item SET state = 'restored', restored_at = datetime('now') WHERE id = ?", (it["id"],))
                os.makedirs(os.path.dirname(orig), exist_ok=True)
                warnings += _move_file(tfile, orig)
                put_back = True
                _retry(conn.commit)
            except FileExistsError:                          # appeared since the check: never overwritten
                conn.rollback()
                skipped.append({"path": it["path"], "reason": "path taken"})
                continue
            except (OSError, sqlite3.Error) as exc:
                conn.rollback()
                if put_back:                                 # moved, but the ledger could not follow: undo the move
                    try:
                        _move_file(orig, tfile)
                    except OSError:
                        pass
                skipped.append({"path": it["path"], "reason": f"failed: {exc}"})
                continue
            restored += 1
            batches.add(it["batch_id"])
            _prune(os.path.dirname(tfile), trash)
    if not dry_run and batches:
        for b in batches:
            conn.execute("UPDATE trash_batch SET state = ? WHERE id = ?", (_batch_state(conn, b), b))
        db.log_event(conn, "library.restore", None, f"Restored {restored} file(s) from the trash",
                     {"batches": sorted(batches), "n": restored})
        conn.commit()
    res = {"restored": restored, "skipped": skipped, "dry_run": dry_run}
    if warnings:
        res["warnings"] = warnings
    return res


# ---------------------------------------------------------------- empty (the only permanent delete)

def empty(conn: sqlite3.Connection, trash_root: str, *, older_than_days: int, dry_run: bool = True) -> dict:
    """Permanently delete trashed files of batches at least `older_than_days` old. Only FINISHED batches (n_files > 0)
    count: a batch still being written, or left by a crash, is never emptied. TrashError, before anything is deleted,
    if an item's trash path is not inside trash_root."""
    if not isinstance(older_than_days, int) or isinstance(older_than_days, bool) or older_than_days < 0:
        raise TrashError("older_than_days must be an integer >= 0")
    trash = os.path.realpath(trash_root)
    items = conn.execute("SELECT i.* FROM trash_item i JOIN trash_batch b ON b.id = i.batch_id "
                         "WHERE i.state = 'trashed' AND b.n_files > 0 AND b.created_at <= datetime('now', ?) ORDER BY i.id",
                         (f"-{older_than_days} days",)).fetchall()
    todo, missing = [], 0
    for it in items:
        tfile = _target(trash, it["trash_path"])   # raises on anything outside trash_root, before any delete
        if os.path.islink(tfile):
            raise TrashError(f"refusing a symlink in the trash: {it['trash_path']!r}")
        if os.path.isfile(tfile):
            todo.append((it, tfile))
        else:
            missing += 1
    res = {"files": len(todo), "bytes": sum(os.path.getsize(t) for _, t in todo), "missing": missing, "dry_run": dry_run}
    if dry_run or not todo:
        return res
    conn.commit()
    batches = set()
    for it, tfile in todo:
        os.unlink(tfile)
        conn.execute("UPDATE trash_item SET state = 'emptied', emptied_at = datetime('now') WHERE id = ?", (it["id"],))
        conn.commit()
        batches.add(it["batch_id"])
        _prune(os.path.dirname(tfile), trash)
    for b in batches:
        conn.execute("UPDATE trash_batch SET state = ? WHERE id = ?", (_batch_state(conn, b), b))
    db.log_event(conn, "library.trash_empty", None, f"Permanently deleted {res['files']} file(s) from the trash",
                 {"batches": sorted(batches), "n": res["files"], "bytes": res["bytes"]})
    conn.commit()
    return res
