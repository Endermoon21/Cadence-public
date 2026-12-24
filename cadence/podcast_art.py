"""Pulls podcast art and custom metadata out of a Jellyfin library into Cadence (`cadence podcasts import-jellyfin`).

Jellyfin is only READ. Its database is opened with the SQLite URI `mode=ro` (plus `query_only`), so nothing gets written to
it (a `-wal` beside it is read, never changed). Image files are only copied out of its metadata folder.

It goes in three steps:

read_jellyfin -> plan_import (a dry-run report, no writes) -> apply_import (copy images, write `meta.json`, update titles
and empty published dates in ONE transaction after a ledger backup, log ONE `podcast.import` event).

Everything can be injected (paths, connection, backup callable), so tests need neither a server nor the environment. No
network.

Art lives in `<art root>/<show folder>/`: show.<ext>, backdrop.<ext>, season-<n>.<ext>, episode-<global index>.<ext> and the
sidecar meta.json (version 1). The art root is $CADENCE_PODCAST_ART, or `podcast-art` beside the ledger if that isn't set.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import date
from urllib.parse import quote

from cadence import podcasts
from cadence.ledger import db

ENV = "CADENCE_PODCAST_ART"
META = "meta.json"
IMAGE_EXTS = frozenset({"webp", "jpg", "jpeg", "png", "gif", "avif"})
IMAGE_MAX = 25 * 1024 ** 2      # one image, bytes; a bigger file is reported and skipped
EVENT_CAP = 300                 # episodes whose old values the event keeps
_PREFIXES = ("%MetadataPath%", "/config/data/metadata")   # both mean the host's <metadata dir>
_SEASON = re.compile(r"^(?:season|series|s)[\s._-]*0*(\d{1,3})$", re.I)
_TRAILING = re.compile(r"[\s,.;]*\b(?:ltd|limited|inc|llc)\b[\s.]*$", re.I)


class ArtError(Exception):
    """A refusal whose message is safe to show; nothing was changed."""


def default_art_root(db_path: str, environ=None) -> str:
    return (environ if environ is not None else os.environ).get(ENV) or os.path.join(os.path.dirname(os.path.abspath(db_path)),
                                                                                    "podcast-art")


# ---- reading Jellyfin ----

def _key(value) -> str:
    """One comparable form of a Jellyfin Id whether it is stored as text or as a 16-byte blob."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex().lower()
    return str(value).replace("-", "").lower()


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _author_key(name: str) -> str:
    return re.sub(r"\s+", " ", _TRAILING.sub("", name.strip())).strip().lower()


def normalise_authors(values: list[str]) -> tuple[str | None, dict[str, str], list[dict]]:
    """(canonical, {variant: canonical}, [{from, to, count}]): the most common value is canonical (ties: the shorter, then
    alphabetical); another value maps to it when it differs only in case, a trailing Ltd. / Limited / Inc., or by at most 2
    edits (both names at least 6 characters, so short different names are never merged)."""
    counts = Counter(v for v in values if v)
    if not counts:
        return None, {}, []
    canon = sorted(counts, key=lambda v: (-counts[v], len(v), v))[0]
    ck, mapping = _author_key(canon), {}
    for v in counts:
        if v == canon:
            continue
        vk = _author_key(v)
        if vk == ck or (min(len(vk), len(ck)) >= 6 and _lev(vk, ck) <= 2):
            mapping[v] = canon
    return canon, mapping, [{"from": v, "to": canon, "count": counts[v]} for v in sorted(mapping)]


def _premiere(value) -> tuple[int | None, str | None]:
    """(year, published) of a Jellyfin PremiereDate: published is 'YYYY' for a January 1st (year-only placeholder) and 'YYYY-MM-DD' otherwise; year 0001 (and anything unreadable) is unset."""
    if not value:
        return None, None
    try:
        d = date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None, None
    if d.year < 1900:
        return None, None
    # Jellyfin keeps only a YEAR for most podcasts and stores it as January 1st: that day is a placeholder, not a date
    return d.year, (str(d.year) if (d.month, d.day) == (1, 1) else d.isoformat())


def _resolve(path, metadata_dir: str) -> tuple[str | None, str | None]:
    """(host file, None) or (None, why not) for a Jellyfin image path."""
    p = str(path or "").replace("\\", "/")
    for pre in _PREFIXES:
        if p == pre or p.startswith(pre + "/"):
            rest = p[len(pre):].lstrip("/")
            break
    else:
        return None, "path is not under the metadata folder"
    base = os.path.realpath(metadata_dir)
    full = os.path.realpath(os.path.join(base, rest))
    if full != base and not full.startswith(base + os.sep):
        return None, "path leaves the metadata folder"
    if not os.path.isfile(full):
        return None, "file not found"
    if os.path.getsize(full) > IMAGE_MAX:
        return None, "file is too big"
    if os.path.splitext(full)[1].lstrip(".").lower() not in IMAGE_EXTS:
        return None, "not an image type we copy"
    return full, None


def read_jellyfin(db_path: str, metadata_dir: str, show_folder: str) -> dict:
    """The custom metadata Jellyfin holds for one show folder (read-only). See the module doc for the shape:
    {folder, show, seasons{n: file}, episodes{cadence rel path: {...}}, normalisations, missing, problems}."""
    if not show_folder or "/" in show_folder or show_folder in (".", ".."):
        raise ArtError("the show must be one folder name")
    if not os.path.isfile(db_path):
        raise ArtError(f"no Jellyfin database at {db_path}")
    if not os.path.isdir(metadata_dir):
        raise ArtError(f"no Jellyfin metadata folder at {metadata_dir}")
    uri = "file:" + quote(os.path.abspath(db_path)) + "?mode=ro"
    try:
        jf = sqlite3.connect(uri, uri=True, timeout=10)
        jf.execute("PRAGMA query_only=1")
        like = "%" + show_folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        items = jf.execute("SELECT Id, Name, Path, IndexNumber, PremiereDate, Artists, AlbumArtists, Genres, Album "
                           "FROM BaseItems WHERE Path LIKE ? ESCAPE '\\'", (like,)).fetchall()
        imgs: dict[str, list[tuple[int, str]]] = {}
        for item_id, kind, path in jf.execute("SELECT ItemId, ImageType, Path FROM BaseItemImageInfos "
                                              "WHERE ImageType IN (0, 2) ORDER BY DateModified DESC"):
            imgs.setdefault(_key(item_id), []).append((kind, path))
        jf.close()
    except sqlite3.Error as exc:
        raise ArtError(f"cannot read the Jellyfin database ({exc}); is it a Jellyfin 10.11 jellyfin.db?") from None

    NFC = lambda s: unicodedata.normalize("NFC", s)
    by_prefix: dict[str, list[tuple]] = {}
    for row in items:
        segs = str(row[2] or "").split("/")
        if show_folder in segs:
            i = segs.index(show_folder)
            by_prefix.setdefault("/".join(segs[:i]), []).append((segs[i:], row))
    if not by_prefix:
        raise ArtError(f"Jellyfin has no item under a folder named {show_folder!r}")
    if len(by_prefix) > 1:
        raise ArtError(f"{show_folder!r} exists in Jellyfin under more than one place ({', '.join(sorted(by_prefix))}); "
                       "refusing to guess")
    entries = next(iter(by_prefix.values()))

    missing: list[dict] = []
    problems: list[str] = []

    def picture(item_id, kind, what):
        cands = [p for k, p in imgs.get(_key(item_id), []) if k == kind]
        if not cands:
            return None
        for p in cands:
            got, _ = _resolve(p, metadata_dir)
            if got:
                return got
        got, why = _resolve(cands[0], metadata_dir)
        missing.append({"what": what, "path": cands[0], "why": why})
        return None

    show_row, season_rows, ep_rows = None, [], []
    for rel, row in entries:
        if len(rel) == 1:
            show_row = row
        elif os.path.splitext(rel[-1])[1].lstrip(".").lower() in podcasts.AUDIO_EXTS:
            ep_rows.append(("/".join(rel), row))
        elif len(rel) == 2:
            season_rows.append((rel[1], row))
    seasons: dict[int, str] = {}
    for name, row in season_rows:
        m = _SEASON.match(name.strip())
        n = int(m.group(1)) if m else row[3]
        if n is None:
            problems.append(f"season folder {name!r} has no number")
        elif n not in seasons:
            if got := picture(row[0], 0, f"season {n} poster"):
                seasons[n] = got

    raw = [(r[5] or r[6] or "").strip() for _, r in ep_rows]
    canon, mapping, norms = normalise_authors(raw)
    genres = Counter((r[7] or "").strip() for _, r in ep_rows if (r[7] or "").strip())
    albums = Counter((r[8] or "").strip() for _, r in ep_rows if (r[8] or "").strip())
    episodes: dict[str, dict] = {}
    used: dict[int, str] = {}
    for (rel, row), author in zip(ep_rows, raw):
        idx = row[3]
        poster = None
        if idx is None:
            problems.append(f"{rel}: no episode number in Jellyfin, poster skipped")
        elif idx in used:
            problems.append(f"{rel}: episode number {idx} is also used by {used[idx]}, poster skipped")
        else:
            used[idx] = rel
            poster = picture(row[0], 0, f"episode {idx} poster")
        year, published = _premiere(row[4])
        episodes[rel] = {"name": (row[1] or "").strip(), "index": idx, "year": year, "published": published,
                         "author": mapping.get(author, author) or None, "genre": (row[7] or "").strip() or None,
                         "poster": poster}
    show_genre = ((show_row[7] if show_row else "") or "").strip() or (genres.most_common(1)[0][0] if genres else None)
    show = {"name": ((show_row[1] if show_row else "") or "").strip() or show_folder, "author": canon, "genre": show_genre,
            "album": (albums.most_common(1)[0][0] if albums else None) or None,
            "poster": picture(show_row[0], 0, "show poster") if show_row else None,
            "backdrop": picture(show_row[0], 2, "show backdrop") if show_row else None}
    if show_row is None:
        problems.append("the show folder itself is not a Jellyfin item (no show poster or backdrop)")
    return {"folder": show_folder, "show": show, "seasons": dict(sorted(seasons.items())),
            "episodes": {NFC(k): v for k, v in episodes.items()}, "normalisations": norms, "missing": missing,
            "problems": problems}


# ---- the plan (no writes) ----

def _dest(art_dir: str, name: str, src: str) -> tuple[str, str]:
    fn = f"{name}.{os.path.splitext(src)[1].lstrip('.').lower()}"
    return fn, os.path.join(art_dir, fn)


def _art_dir(art_root: str, folder: str) -> str:
    if not folder or "/" in folder or folder in (".", "..") or folder.startswith("."):
        raise ArtError("not a usable show folder name")
    return os.path.join(art_root, folder)


def plan_import(conn, data: dict, art_root: str, *, overwrite: bool = False) -> dict:
    """What an import would do. Reads the ledger and the art folder; writes nothing."""
    folder = data["folder"]
    show = conn.execute("SELECT id, name, folder FROM podcast_show WHERE folder = ?", (folder,)).fetchone()
    if show is None:
        raise ArtError(f"{folder!r} is not a registered podcast show (add it on the /podcasts page first)")
    art_dir = _art_dir(art_root, folder)
    NFC = lambda s: unicodedata.normalize("NFC", s)
    rows = conn.execute("SELECT id, path, title, published FROM podcast_episode WHERE show_id = ? ORDER BY path",
                        (show["id"],)).fetchall()
    jf = data["episodes"]
    titles, published, matched, only_cadence = [], [], 0, []
    for r in rows:
        e = jf.get(NFC(r["path"]))
        if e is None:
            only_cadence.append(r["path"])
            continue
        matched += 1
        new = e["name"][:podcasts.TITLE_MAX]
        if new and new != r["title"]:
            titles.append({"id": r["id"], "path": r["path"], "old": r["title"], "new": new})
        if not (r["published"] or "").strip() and e.get("published"):
            published.append({"id": r["id"], "path": r["path"], "old": r["published"], "new": e["published"]})
    have = {NFC(r["path"]) for r in rows}

    jobs = []

    def add(kind, name, src):
        if not src:
            return None
        fn, dest = _dest(art_dir, name, src)
        size = os.path.getsize(src)
        if not os.path.isfile(dest):
            action = "copy"
        elif os.path.getsize(dest) == size:
            action = "same"
        else:
            action = "overwrite" if overwrite else "differs"
        jobs.append({"kind": kind, "src": src, "dest": dest, "name": fn, "size": size, "action": action})
        return fn

    s = data["show"]
    side_show = {"name": s["name"], "author": s["author"], "genre": s["genre"], "album": s["album"],
                 "poster": add("show poster", "show", s["poster"]), "backdrop": add("show backdrop", "backdrop", s["backdrop"])}
    side_seasons = {str(n): add(f"season {n} poster", f"season-{n}", p) for n, p in data["seasons"].items()}
    side_seasons = {k: v for k, v in side_seasons.items() if v}
    side_eps = {}
    for rel, e in jf.items():
        side_eps[rel] = {"poster": add(f"episode {e['index']} poster", f"episode-{e['index']}", e["poster"]),
                         "author": e["author"], "genre": e["genre"], "year": e["year"], "index": e["index"]}
    sidecar = {"version": 1, "source": "jellyfin", "show": side_show, "seasons": side_seasons, "episodes": side_eps}
    old = read_sidecar(art_root, folder)
    same = old is not None and {k: v for k, v in old.items() if k != "imported_at"} == sidecar
    return {"show": {"id": show["id"], "name": show["name"], "folder": folder}, "art_dir": art_dir,
            "episodes": {"jellyfin": len(jf), "cadence": len(rows), "matched": matched, "only_in_cadence": only_cadence,
                         "only_in_jellyfin": sorted(set(jf) - have)},
            "titles": titles, "published": published, "images": jobs,
            "image_count": sum(j["action"] in ("copy", "overwrite") for j in jobs),
            "image_bytes": sum(j["size"] for j in jobs if j["action"] in ("copy", "overwrite")),
            "normalisations": data["normalisations"], "missing": data["missing"], "problems": data["problems"],
            "sidecar": sidecar, "sidecar_state": "unchanged" if same else ("update" if old else "new")}


# ---- applying it ----

def _atomic(dest: str, write) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".cadence-art-", dir=os.path.dirname(dest))
    try:
        with os.fdopen(fd, "wb") as out:
            write(out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _copy_into(src: str, out) -> None:
    with open(src, "rb") as f:
        shutil.copyfileobj(f, out)


def apply_import(conn, data: dict, art_root: str, *, overwrite: bool = False, backup=None, now: float | None = None) -> dict:
    """Do the plan. `backup` is called (no arguments) before the ledger changes, only when a title or date will change; it
    returns the backup path, or None when it failed, and then nothing at all is changed. Returns the plan plus counts."""
    plan = plan_import(conn, data, art_root, overwrite=overwrite)
    stamp = int(now if now is not None else time.time())
    db_changes = bool(plan["titles"] or plan["published"])
    saved = None
    if db_changes and backup is not None:
        saved = backup()
        if saved is None:
            raise ArtError("cannot back up the ledger first; nothing changed")
    res = {"plan": plan, "copied": 0, "overwritten": 0, "same": 0, "kept_different": 0, "backup": str(saved) if saved else None}
    try:
        for j in plan["images"]:
            if j["action"] in ("same", "differs"):
                res["same" if j["action"] == "same" else "kept_different"] += 1
                continue
            os.makedirs(plan["art_dir"], exist_ok=True)
            if j["action"] == "overwrite":
                os.replace(j["dest"], f"{j['dest']}.bak-{stamp}")
                res["overwritten"] += 1
            else:
                res["copied"] += 1
            _atomic(j["dest"], lambda out, src=j["src"]: _copy_into(src, out))
        if plan["sidecar_state"] != "unchanged":
            os.makedirs(plan["art_dir"], exist_ok=True)
            sc = plan["sidecar"]
            meta = {"version": 1, "source": "jellyfin", "imported_at": stamp, "show": sc["show"],
                    "seasons": sc["seasons"], "episodes": sc["episodes"]}
            _atomic(os.path.join(plan["art_dir"], META),
                    lambda out: out.write((json.dumps(meta, indent=1, ensure_ascii=False) + "\n").encode()))
    except OSError as exc:
        raise ArtError(f"cannot write the art folder ({exc}); the ledger was not changed") from None
    res["sidecar"] = "unchanged" if plan["sidecar_state"] == "unchanged" else "written"
    res["titles_changed"], res["published_set"] = len(plan["titles"]), len(plan["published"])
    if db_changes:
        old: dict[int, dict] = {}
        for t in plan["titles"]:
            old.setdefault(t["id"], {"id": t["id"], "path": t["path"]})["title"] = t["old"]
        for p in plan["published"]:
            old.setdefault(p["id"], {"id": p["id"], "path": p["path"]})["published"] = p["old"]
        kept = list(old.values())[:EVENT_CAP]
        try:
            conn.executemany("UPDATE podcast_episode SET title = ? WHERE id = ?", [(t["new"], t["id"]) for t in plan["titles"]])
            conn.executemany("UPDATE podcast_episode SET published = ? WHERE id = ?",
                             [(p["new"], p["id"]) for p in plan["published"]])
            db.log_event(conn, "podcast.import", plan["show"]["name"],
                         f"jellyfin import: {len(plan['titles'])} title(s), {len(plan['published'])} date(s) set, "
                         f"{res['copied'] + res['overwritten']} image(s) copied",
                         {"folder": plan["show"]["folder"], "titles": len(plan["titles"]), "published": len(plan["published"]),
                          "old": kept, "truncated": len(old) > EVENT_CAP, "backup": res["backup"]})
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    return res


# ---- reading what an import left ----

def read_sidecar(art_root: str, folder: str) -> dict | None:
    """The parsed meta.json of a show, or None when there is none (or it is not readable JSON)."""
    try:
        with open(os.path.join(_art_dir(art_root, folder), META), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, ArtError):
        return None
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def show_poster(art_root: str, folder: str) -> str | None:
    """The absolute path of a show's poster image when a sidecar names one that exists, else None (for the server owner)."""
    meta = read_sidecar(art_root, folder)
    name = ((meta or {}).get("show") or {}).get("poster")
    if not isinstance(name, str) or os.path.basename(name) != name or name.startswith("."):
        return None
    path = os.path.join(art_root, folder, name)
    return path if os.path.isfile(path) else None


def show_picture(conn, art_root: str, root_dir: str | None, folder: str, *, px: int = 480, ffmpeg: str | None = None, run=None) -> bytes | None:
    """A show's picture as a small JPEG: the imported poster, else a cover.jpg (or folder.jpg, poster.jpg ...) in the show's
    own folder, else the art inside one of its first episodes. None when there is none ffmpeg can read, or the folder is not
    a show. Links are never followed out of the podcasts folder."""
    import subprocess
    from pathlib import Path

    import mutagen

    from cadence.card.fiio import _embedded_art, card_cover
    if not conn.execute("SELECT 1 FROM podcast_show WHERE folder = ?", (folder,)).fetchone():
        return None
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        return None

    def read(path) -> bytes | None:
        try:
            return Path(path).read_bytes() if os.path.getsize(path) <= IMAGE_MAX else None
        except OSError:
            return None

    def found():
        if poster := show_poster(art_root, folder):
            yield read(poster)
        if not root_dir:
            return
        top = os.path.realpath(root_dir)
        try:
            base = os.path.join(top, podcasts._folder_ok(top, folder))
            names = {n.lower(): n for n in os.listdir(base)}
        except (OSError, podcasts.PodcastError):
            return
        for stem in ("cover", "folder", "poster", "show", "front", "artwork"):
            for ext in ("jpg", "jpeg", "png", "webp"):
                path = os.path.join(base, names.get(f"{stem}.{ext}", ""))
                if os.path.isfile(path) and not os.path.islink(path):
                    yield read(path)
        for (rel,) in conn.execute("SELECT e.path FROM podcast_episode e JOIN podcast_show s ON s.id = e.show_id WHERE s.folder = ? ORDER BY e.path LIMIT 3", (folder,)):
            path = os.path.join(top, rel)
            if podcasts._within(top, path) and os.path.isfile(path):
                try:
                    yield _embedded_art(mutagen.File(path))
                except Exception:             # an odd file is a file without art
                    continue
    for data in found():
        if data and len(data) <= IMAGE_MAX:
            try:
                return card_cover(data, px, ffmpeg, run or subprocess.run)
            except (subprocess.SubprocessError, OSError):
                continue                      # not a picture ffmpeg can read: try the next one
    return None
