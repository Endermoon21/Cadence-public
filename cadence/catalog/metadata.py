"""Finds which artists and albums are missing metadata or a cover, and fills the gaps from MusicBrainz and the Cover Art
Archive.

The unit is the album folder: the files of one library folder, grouped under the ledger artist that owns most of them, and
(if the ledger has one) the release they belong to. A folder that mixes several albums (a flat dump) is skipped. No
picture or tag is ever lent from one album to another.

`audit` and `audit_folders` only read (the ledger, and with a library the first file of each folder). `plan_folder` asks
MusicBrainz and the Cover Art Archive what a folder with gaps could get, and writes nothing. `apply_folder` writes it:

  cover      a cover.jpg (or .png) beside the files, only if the folder has no picture and no file has an embedded one.
  embed      that picture (or the folder's own) into the files that have none          (--embed)
  year/genre into files whose tag is empty: MusicBrainz's first release date and its most-voted genre   (--tags)
  ledger     release.release_date when it's NULL, and the MusicBrainz release group as a release_source row.

It never overwrites a tag, picture, cover file or release date that's already there. Artist ids (mbid) are NOT written
here. `cadence artist identify` owns that, because an artist id repoints files. The MusicBrainz match is careful: the
artist and the album title must both match exactly (base title, like the rest of Cadence compares). If a search finds more
than one release group like that, it's left alone rather than guessed.
"""
from __future__ import annotations

import csv
import functools
import json
import os
import posixpath
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cadence.card.fiio import _COVER_NAMES
from cadence.identity.normalize import is_various, norm_artist, split_title
from cadence.sources.coverart import image_kind
from cadence.tags import embed

MIN_SCORE = 90          # a MusicBrainz release search hit below this is never looked at
PIC_EXTS = (".jpg", ".jpeg", ".png", ".webp")
MAX_PIC_BYTES = 12 * 1024 ** 2
MIXED_SHARE = 0.8       # a folder is one album when this share of its files name the same album


@functools.lru_cache(maxsize=50000)
def _base(title: str) -> str:
    return split_title(title or "", None, release=True).base


def _count(conn: sqlite3.Connection, sql: str, *args) -> int:
    return conn.execute(sql, args).fetchone()[0]


# ---- folders ---------------------------------------------------------------------------------------------------------

@dataclass
class Folder:
    dir: str                                  # relative to the library, '/'-separated ('' = the library root)
    artist_id: int | None
    artist: str | None
    title: str | None                         # the album the files' tags name
    paths: list[str]
    release_id: int | None = None
    release_title: str | None = None
    release_date: str | None = None
    mixed: bool = False
    skip: str | None = None                   # why this folder is left out (never matched, never written)


def _release_for(conn: sqlite3.Connection, artist_id: int | None, title: str | None, recording_ids: list[int]):
    """The ledger release the folder's recordings belong to: of that artist, preferring the one titled like the tags, and
    only when it holds at least half of the folder's recordings."""
    if artist_id is None or not recording_ids:
        return None
    hits: Counter = Counter()
    marks = ",".join("?" * len(recording_ids))
    for r in conn.execute(f"SELECT t.release_id, rel.title FROM track t CROSS JOIN release rel ON rel.id = t.release_id "
                          f"WHERE rel.artist_id = ? AND rel.role = 'own' AND t.recording_id IN ({marks})",
                          [artist_id, *recording_ids]):
        hits[(r["release_id"], r["title"])] += 1
    if not hits:
        return None
    same = [(k, n) for k, n in hits.items() if title and _base(k[1]) == _base(title)]
    (rid, rtitle), n = max(same or hits.items(), key=lambda kv: (kv[1], -kv[0][0]))
    return (rid, rtitle) if same or n * 2 >= len(recording_ids) else None


def folders(conn: sqlite3.Connection, artist: str | None = None) -> list[Folder]:
    """Every library folder the ledger has files in, as Folder rows (grouped in memory from one query)."""
    by_dir: dict[str, list] = {}
    for r in conn.execute("SELECT f.path, f.artist_id, f.recording_id, f.tag_album, a.name AS artist "
                          "FROM file f LEFT JOIN artist a ON a.id = f.artist_id ORDER BY f.path"):
        by_dir.setdefault(posixpath.dirname(r["path"].replace("\\", "/")), []).append(r)
    want = norm_artist(artist) if artist else None
    out = []
    for d, rows in by_dir.items():
        aid, name = Counter((r["artist_id"], r["artist"]) for r in rows).most_common(1)[0][0]
        if want and norm_artist(name or "") != want:
            continue
        albums = Counter(norm_artist(r["tag_album"]) for r in rows if (r["tag_album"] or "").strip())
        top = albums.most_common(1)[0][0] if albums else None
        title = next((r["tag_album"].strip() for r in rows if top and norm_artist(r["tag_album"] or "") == top), None)
        f = Folder(d, aid, name, title, [r["path"] for r in rows],
                   mixed=bool(albums) and albums[top] < MIXED_SHARE * len(rows))
        if name is None or is_various(name):
            f.skip = "no artist" if name is None else "Various Artists"
        elif f.mixed:
            f.skip = "several albums in one folder"
        else:
            rel = _release_for(conn, aid, title, [r["recording_id"] for r in rows if r["recording_id"]])
            if rel:
                f.release_id, f.release_title = rel
                f.release_date = conn.execute("SELECT release_date FROM release WHERE id = ?", (rel[0],)).fetchone()[0]
                f.title = f.title or f.release_title
        if not f.skip and not f.title:
            f.skip = "no album title"
        out.append(f)
    return out


def folder_picture(directory: Path) -> Path | None:
    """The cover file of a folder (cover/folder/front/album/albumart + .jpg/.jpeg/.png/.webp, any case), if it is a real
    image of a sane size."""
    try:
        names = {p.name.lower(): p for p in os.scandir(directory) if p.is_file()}
    except OSError:
        return None
    for stem in _COVER_NAMES:
        for ext in PIC_EXTS:
            p = names.get(stem + ext)
            if p is not None:
                try:
                    if 0 < os.stat(p.path).st_size <= MAX_PIC_BYTES:
                        return Path(p.path)
                except OSError:
                    continue
    return None


# ---- the audit (ledger; with a library, one file per folder) ----------------------------------------------------------

# Releases that have an owned file: one of their tracks is a recording, or a duplicate in the same cluster, of a file's recording.
# Built once into a temp table (the cluster join cannot use an index, and the audit asks five times).
_OWNED = ("SELECT DISTINCT t.release_id FROM track t JOIN recording r ON r.id = t.recording_id "
          "WHERE COALESCE(r.canon_id, r.id) IN (SELECT DISTINCT COALESCE(r2.canon_id, r2.id) FROM file f "
          "JOIN recording r2 ON r2.id = f.recording_id)")


def audit(conn: sqlite3.Connection) -> dict:
    """Counts from the ledger alone (no network, no library): artists, releases and files with gaps."""
    artists = [r for r in conn.execute(
        "SELECT a.id, a.name, a.mbid, a.tidal_match, (SELECT COUNT(*) FROM file f WHERE f.artist_id = a.id) AS files "
        "FROM artist a") if r["files"] and not is_various(r["name"])]
    no_mbid = [r for r in artists if not (r["mbid"] or "").strip()]
    conn.execute("DROP TABLE IF EXISTS temp.owned_rel")
    conn.execute(f"CREATE TEMP TABLE owned_rel(release_id INTEGER PRIMARY KEY) ")
    conn.execute(f"INSERT OR IGNORE INTO temp.owned_rel {_OWNED}")
    owned = "(SELECT release_id FROM temp.owned_rel)"
    rel = {
        "owned": _count(conn, f"SELECT COUNT(*) FROM release WHERE id IN {owned}"),
        "no_date": _count(conn, f"SELECT COUNT(*) FROM release WHERE id IN {owned} AND COALESCE(release_date, '') = ''"),
        "no_tidal_cover": _count(conn, f"SELECT COUNT(*) FROM release WHERE id IN {owned} AND COALESCE(cover, '') = ''"),
        "no_mb": _count(conn, f"SELECT COUNT(*) FROM release WHERE id IN {owned} AND NOT EXISTS "
                              "(SELECT 1 FROM release_source s WHERE s.release_id = release.id AND s.provider = 'mb')"),
        "no_cover_at_all": _count(
            conn, f"SELECT COUNT(*) FROM release WHERE id IN {owned} AND COALESCE(cover, '') = '' AND NOT EXISTS "
                  "(SELECT 1 FROM track t JOIN recording r ON r.id = t.recording_id JOIN file f ON f.recording_id = "
                  "r.id WHERE t.release_id = release.id AND f.has_art = 1)")}
    files = {"total": _count(conn, "SELECT COUNT(*) FROM file"),
             "unlinked": _count(conn, "SELECT COUNT(*) FROM file WHERE recording_id IS NULL"),
             "no_art": _count(conn, "SELECT COUNT(*) FROM file WHERE COALESCE(has_art, 0) = 0"),
             "no_date": _count(conn, "SELECT COUNT(*) FROM file WHERE COALESCE(TRIM(tag_date), '') = ''"),
             "no_album": _count(conn, "SELECT COUNT(*) FROM file WHERE COALESCE(TRIM(tag_album), '') = ''"),
             "no_albumartist": _count(conn, "SELECT COUNT(*) FROM file WHERE COALESCE(TRIM(tag_albumartist), '') = ''")}
    fl = [f for f in folders(conn)]
    ok = [f for f in fl if not f.skip]
    art: dict[str, bool] = {}
    for r in conn.execute("SELECT path, has_art FROM file"):
        d = posixpath.dirname(r["path"].replace("\\", "/"))
        art[d] = art.get(d, False) or bool(r["has_art"])
    artless = [f for f in ok if not art.get(f.dir)]
    tally = Counter(r["tidal_match"] for r in no_mbid)
    conn.execute("DROP TABLE IF EXISTS temp.owned_rel")
    return {"artists": {"owned": len(artists), "no_mbid": len(no_mbid), "no_mbid_by_tidal_match": dict(tally),
                        "no_mbid_examples": [r["name"] for r in sorted(no_mbid, key=lambda r: -r["files"])[:15]]},
            "releases": rel, "files": files,
            "folders": {"total": len(fl), "skipped": len(fl) - len(ok), "no_embedded_art": len(artless),
                        "no_embedded_art_examples": [f"{f.artist} / {f.title}" for f in artless[:15]]}}


def audit_folders(conn: sqlite3.Connection, library: Path, artist: str | None = None) -> list[dict]:
    """One row per usable folder, with what is on disk: a picture file, and (from its first readable file) the embedded
    picture, year and genre. Reads the first readable file per folder (more only while no picture has been found); writes nothing."""
    rows = []
    for f in folders(conn, artist):
        if f.skip:
            continue
        d = library / f.dir if f.dir else library
        pic = folder_picture(d)
        probe: dict = {}
        for rel in f.paths:         # year and genre from the first readable file; art if ANY file carries a picture
            try:
                one = embed.probe(library / rel)
            except (embed.Unsupported, OSError):
                continue
            probe = probe or dict(one)
            if one["art"]:
                probe["art"] = True
                break
        mbid = conn.execute("SELECT mbid FROM artist WHERE id = ?", (f.artist_id,)).fetchone()[0]
        rows.append({"artist": f.artist, "album": f.title, "dir": f.dir, "files": len(f.paths),
                     "release_id": f.release_id, "artist_mbid": bool((mbid or "").strip()),
                     "folder_picture": bool(pic), "embedded_art": bool(probe.get("art")),
                     "year": probe.get("date") or "", "genre": probe.get("genre") or "",
                     "release_date": f.release_date or "", "readable": bool(probe)})
    return rows


def summarize_folders(rows: list[dict]) -> dict:
    n = len(rows)
    no_cover = [r for r in rows if not r["folder_picture"] and not r["embedded_art"]]
    return {"folders": n, "unreadable": sum(1 for r in rows if not r["readable"]),
            "no_cover": len(no_cover), "no_year": sum(1 for r in rows if r["readable"] and not r["year"]),
            "no_genre": sum(1 for r in rows if r["readable"] and not r["genre"]),
            "picture_but_no_embedded": sum(1 for r in rows if r["folder_picture"] and not r["embedded_art"]),
            "no_cover_examples": [f"{r['artist']} / {r['album']}" for r in no_cover[:15]]}


def write_csv(rows: list[dict], dest: Path) -> None:
    cols = ["artist", "album", "dir", "files", "release_id", "artist_mbid", "folder_picture", "embedded_art", "year",
            "genre", "release_date", "readable"]
    with open(dest, "x", newline="", encoding="utf-8") as fh:  # never replaces an existing file
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


# ---- filling ----------------------------------------------------------------------------------------------------------

@dataclass
class Options:
    covers: bool = True
    tags: bool = False       # year and genre into files
    embed: bool = False      # the cover into files that have none
    ledger: bool = True      # release.release_date and the MusicBrainz link; False = the ledger is not written at all
    size: int = 500


@dataclass
class Plan:
    folder: Folder
    status: str = "complete"       # complete | matched | no-match | ambiguous | error | skipped
    note: str = ""
    need: set = field(default_factory=set)   # cover, embed, date, genre, release_date
    group: str | None = None
    date: str | None = None
    genre: str | None = None
    cover: bytes | None = None
    cover_kind: str = "jpg"
    cover_source: str = ""         # "archive" | "tidal" | "folder"
    release_date: str | None = None
    write_group: bool = False
    files_missing: dict = field(default_factory=dict)   # rel path -> set of {"date", "genre", "art"}

    def actions(self) -> list[str]:
        out = []
        if "cover" in self.need and self.cover:
            out.append(f"cover.{self.cover_kind} from " + ("Tidal" if self.cover_source == "tidal" else "the Cover Art Archive"))
        if "embed" in self.need and self.cover:
            out.append(f"embed the cover in {sum(1 for v in self.files_missing.values() if 'art' in v)} file(s)")
        if "date" in self.need and self.date:
            out.append(f"year {self.date} in {sum(1 for v in self.files_missing.values() if 'date' in v)} file(s)")
        if "genre" in self.need and self.genre:
            out.append(f"genre {self.genre} in {sum(1 for v in self.files_missing.values() if 'genre' in v)} file(s)")
        if "release_date" in self.need and self.release_date:
            out.append(f"ledger release date {self.release_date}")
        if self.write_group:
            out.append("link the MusicBrainz release group in the ledger")
        return out


def _title_case(genre: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in genre.split(" "))


def _own_names(conn: sqlite3.Connection, artist_id: int, name: str) -> set[str]:
    names = {norm_artist(name)}
    names |= {r[0] for r in conn.execute("SELECT alias_norm FROM artist_alias WHERE artist_id = ?", (artist_id,))}
    return names


def find_group(conn: sqlite3.Connection, mb, f: Folder) -> tuple[str | None, str, str]:
    """(release group mbid or None, status, note). The ledger's own link wins; else an exact artist + album-title match
    among the search hits. More than one release group that fits is `ambiguous`, never a guess."""
    if f.release_id:
        row = conn.execute("SELECT provider_ref FROM release_source WHERE release_id = ? AND provider = 'mb' LIMIT 1",
                           (f.release_id,)).fetchone()
        if row:
            return row[0], "matched", "linked in the ledger"
    mbid = (conn.execute("SELECT mbid FROM artist WHERE id = ?", (f.artist_id,)).fetchone()[0] or "").strip()
    names = _own_names(conn, f.artist_id, f.artist)
    base = _base(f.title)
    groups: dict[str, dict] = {}
    for h in mb.search_releases("", artist=f.artist, album=f.title):
        if h.get("score", 0) < MIN_SCORE or not h.get("group") or _base(h.get("title", "")) != base:
            continue
        ids = h.get("artist_ids") or []
        by_id = bool(mbid) and mbid in ids
        by_name = norm_artist(h.get("artist", "")) in names or any(norm_artist(a) in names for a in h.get("artists") or [])
        if by_id or by_name:
            groups.setdefault(h["group"], h)
    if not groups:
        return None, "no-match", "MusicBrainz has no release of this artist and title"
    if len(groups) > 1:
        return None, "ambiguous", f"{len(groups)} MusicBrainz release groups fit"
    return next(iter(groups)), "matched", "search"


def plan_folder(conn: sqlite3.Connection, library: Path, f: Folder, opts: Options, mb, caa, fallback_cover=None) -> Plan:
    """What `f` could get. Asks MusicBrainz / the archive (read-only); writes nothing. `fallback_cover(folder) -> bytes | None`
    is asked only when the folder needs a cover and the archive has none (or MusicBrainz knows no such release)."""
    p = Plan(f)
    if f.skip:
        p.status, p.note = "skipped", f.skip
        return p
    d = library / f.dir if f.dir else library
    pic_path = folder_picture(d)
    have = {}
    for rel in f.paths:
        try:
            have[rel] = embed.probe(library / rel)
        except (embed.Unsupported, OSError):
            continue
    if not have:
        p.status, p.note = "skipped", "no file that can be read"
        return p
    if opts.covers and not (pic_path or any(v["art"] for v in have.values())):
        p.need.add("cover")
    if opts.embed and (pic_path or "cover" in p.need):
        for rel, v in have.items():
            if not v["art"]:
                p.files_missing.setdefault(rel, set()).add("art")
                p.need.add("embed")
    if opts.tags:
        for rel, v in have.items():
            for key in ("date", "genre"):
                if not v[key]:
                    p.files_missing.setdefault(rel, set()).add(key)
                    p.need.add(key)
    if opts.ledger and f.release_id and not (f.release_date or "").strip():
        p.need.add("release_date")
    want_cover = "cover" in p.need
    if not p.need:
        return p                                   # nothing to fill (a missing MusicBrainz link alone is not worth a lookup)
    if p.need & {"cover", "date", "genre", "release_date"}:
        p.group, p.status, p.note = find_group(conn, mb, f)
        if not p.group:
            p.need -= {"cover", "date", "genre", "release_date"}
            p.files_missing = {rel: {k for k in v if k == "art"} for rel, v in p.files_missing.items()}
            p.files_missing = {rel: v for rel, v in p.files_missing.items() if v}
        else:
            if p.need & {"date", "genre", "release_date"}:
                info = mb.release_group(p.group)
                date = (info.get("first_release_date") or "").strip()
                if len(date) >= 4 and date[:4].isdigit():
                    p.date = date
                if info.get("genres"):
                    p.genre = _title_case(info["genres"][0]["name"])
                if "release_date" in p.need:
                    p.release_date = p.date
                for key, value in (("date", p.date), ("genre", p.genre), ("release_date", p.release_date)):
                    if not value:
                        p.need.discard(key)
                        for v in p.files_missing.values():
                            v.discard(key)
            if "cover" in p.need:
                data = caa.front(p.group, opts.size)
                if data:
                    p.cover, p.cover_kind, p.cover_source = data, image_kind(data) or "jpg", "archive"
                else:
                    p.need.discard("cover")
                    p.note += "; the Cover Art Archive has no front cover"
            p.write_group = opts.ledger and bool(f.release_id) and not conn.execute(
                "SELECT 1 FROM release_source WHERE release_id = ? AND provider = 'mb'", (f.release_id,)).fetchone()
    else:
        p.status = "local"
    if want_cover and not p.cover and fallback_cover is not None:
        data = fallback_cover(f)
        if data and image_kind(data):
            p.cover, p.cover_kind, p.cover_source = data, image_kind(data), "tidal"
            p.need.add("cover")
    if "embed" in p.need and not p.cover and pic_path:   # the folder's own picture goes into the files that lack one
        try:
            data = pic_path.read_bytes()
            if image_kind(data):
                p.cover, p.cover_kind, p.cover_source = data, image_kind(data), "folder"
        except OSError:
            pass
    if "embed" in p.need and not p.cover:
        p.need.discard("embed")                       # no picture to put in: the cover was not found
    p.files_missing = {rel: v for rel, v in p.files_missing.items() if v and not (v == {"art"} and "embed" not in p.need)}
    return p


def write_new(path: Path, data: bytes) -> None:
    """Create `path` with `data`, failing (FileExistsError) rather than replacing a file that is already there."""
    tmp = path.with_name(f".{path.name}.cadence-tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.link(tmp, path)       # fails when `path` exists, even if it appeared since we looked
    finally:
        os.unlink(tmp)


def apply_folder(conn: sqlite3.Connection, library: Path, p: Plan, journal=None) -> dict:
    """Write what `p` planned. Returns {"files": [rel...], "cover": bool, "errors": [..], "ledger": [..]}. Each file is
    changed only where a tag is still empty; a failure on one file is reported and the others go on."""
    f = p.folder
    out = {"files": [], "cover": False, "errors": [], "ledger": []}
    d = library / f.dir if f.dir else library
    if "cover" in p.need and p.cover:
        try:
            write_new(d / f"cover.{p.cover_kind}", p.cover)
            out["cover"] = True
            if journal:
                journal({"dir": f.dir, "file": f"cover.{p.cover_kind}", "field": "cover", "new": p.cover_source})
        except FileExistsError:
            pass
        except OSError as exc:
            out["errors"].append(f"cover: {exc}")
    for rel, missing in p.files_missing.items():
        path = library / rel
        try:
            added = embed.fill(path, date=p.date if "date" in missing else None,
                               genre=p.genre if "genre" in missing else None,
                               cover=p.cover if ("art" in missing and "embed" in p.need) else None,
                               cover_kind=p.cover_kind)
        except (embed.Unsupported, OSError) as exc:
            out["errors"].append(f"{rel}: {exc}")
            continue
        except Exception as exc:  # mutagen can raise anything on a damaged file; the others still go on
            out["errors"].append(f"{rel}: {type(exc).__name__}")
            continue
        if added:
            out["files"].append(rel)
            if journal:
                journal({"dir": f.dir, "file": rel, "field": sorted(added), "new": {k: v for k, v in added.items() if k != "art"}
                         | ({"art": p.cover_source} if "art" in added else {})})
    if f.release_id:
        if "release_date" in p.need and p.release_date:
            cur = conn.execute("UPDATE release SET release_date = ?, updated_at = datetime('now') "
                               "WHERE id = ? AND COALESCE(release_date, '') = ''", (p.release_date, f.release_id))
            if cur.rowcount:
                out["ledger"].append(f"release_date {p.release_date}")
        if p.write_group and p.group:
            cur = conn.execute("INSERT OR IGNORE INTO release_source(release_id, provider, provider_ref) "
                               "VALUES (?, 'mb', ?)", (f.release_id, p.group))
            if cur.rowcount:
                out["ledger"].append(f"mb release group {p.group}")
    if out["files"]:
        from cadence.ledger import scan as scan_mod
        from cadence.ledger.legacy import import_rows
        rows = []
        for rel in out["files"]:
            try:
                rows.append(scan_mod.read(library / rel, rel))
            except (OSError, Exception):
                continue
        if rows:
            import_rows(conn, rows)      # the changed files' tags and art flag in the ledger; commits
    conn.commit()
    return out


def journal_writer(folder: Path):
    """(callable, path): appends one JSON line per change to metadata-fill-<UTC time>.jsonl in `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"metadata-fill-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    fh = open(path, "a", encoding="utf-8")

    def write(entry: dict) -> None:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        fh.flush()
    write.close = fh.close  # type: ignore[attr-defined]
    return write, path


# ---- text for the commands --------------------------------------------------------------------------------------------

def format_audit(res: dict, disk: dict | None = None) -> str:
    a, r, f, d = res["artists"], res["releases"], res["files"], res["folders"]
    lines = [
        f"Artists: {a['owned']} with files; {a['no_mbid']} have no MusicBrainz id"
        + (f" (Tidal match: {', '.join(f'{k} {v}' for k, v in sorted(a['no_mbid_by_tidal_match'].items()))})" if a["no_mbid"] else ""),
        f"Releases (owned): {r['owned']}; no release date {r['no_date']}; no Tidal cover id {r['no_tidal_cover']}; "
        f"no cover id and no embedded art in any file {r['no_cover_at_all']}; no MusicBrainz link {r['no_mb']}",
        f"Files: {f['total']}; no embedded art {f['no_art']}; no year tag {f['no_date']}; no album tag {f['no_album']}; "
        f"no album-artist tag {f['no_albumartist']}; not linked to a recording {f['unlinked']}",
        f"Folders: {d['total']} ({d['skipped']} left out: Various Artists, mixed or untitled); "
        f"{d['no_embedded_art']} have no embedded art in any file (the ledger cannot see cover.jpg files)",
    ]
    if a["no_mbid_examples"]:
        lines.append("  artists with no MusicBrainz id (most files first): " + "; ".join(a["no_mbid_examples"]))
    if d["no_embedded_art_examples"]:
        lines.append("  folders with no embedded art: " + "; ".join(d["no_embedded_art_examples"]))
    if disk is not None:
        lines += [f"On disk ({disk['folders']} folders, first file read per folder): {disk['no_cover']} have no cover at all "
                  f"(no picture file, nothing embedded); {disk['picture_but_no_embedded']} have a picture file but nothing "
                  f"embedded; no year tag {disk['no_year']}; no genre tag {disk['no_genre']}; "
                  f"{disk['unreadable']} unreadable"]
        if disk["no_cover_examples"]:
            lines.append("  no cover at all: " + "; ".join(disk["no_cover_examples"]))
    else:
        lines.append("Add --library DIR to also look at the folders themselves (cover files, genre, year).")
    return "\n".join(lines)
