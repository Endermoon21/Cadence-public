"""Manual search, Lidarr's "interactive search": for one release, list what every source offers, with quality, size,
how many of the missing tracks it covers and why the automatic fetch would or would not take it; then grab one.

Sources:
  tidal     every Tidal edition of the release in the ledger (same release group). With a session, the first missing
            track of each is asked for its stream (one playbackinfo call, nothing downloaded) to show what Tidal serves.
  soulseek  one slskd search for "artist album" (behind the VPN, as for the fallback); results grouped by peer and
            folder, each missing track matched to a file there by title and length, as the fallback matches.
OrpheusDL only has a first-hit search, so it cannot list results; it stays a fallback.

A DSD search (`dsd_dir` given; fetch/dsd_copy.py) asks Soulseek only, for .dsf/.dff files of every track of the release
that has no DSD copy yet, owned in FLAC or not; its results have kind 'dsd' and a grab of one places files in the DSD
folder, never in the library. FLAC and DSD results of a release are stored side by side; each search replaces only its
own kind.

A search writes only its results (table manual_search, migration 014). A grab fetches the release's missing tracks
from the chosen result and nothing else, through the usual checks: Tidal items go through fetch_items (lossless-only
placement, a lossy stream is held in staging), Soulseek files through the fallback acceptance (verify, tags, length,
fake-FLAC check) and `_place`, which never overwrites. Grabbing is the owner's go-ahead (`grab --execute`, the Grab
button), never automatic."""
from __future__ import annotations

import json
import shutil
import sqlite3
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from cadence import dsd
from cadence.fetch.fallback import Acquired, FallbackMiss, VpnDown, _planned, _usable
from cadence.fetch.plan import FetchItem, plan_missing
from cadence.fetch.stream import StreamRefused, ext_for_quality
from cadence.ledger import quality as quality_facts
from cadence.ledger.db import log_event

LOSSY_EXT = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma")


class SearchError(Exception):
    pass


@dataclass
class Result:
    source: str
    label: str                  # edition title, or 'user: folder'
    quality: str                # e.g. 'FLAC 16/44.1', 'LOSSLESS (flac)', 'MP3 320'
    covers: int                 # missing tracks this result has
    missing: int                # missing tracks of the release
    size: int | None = None
    notes: list[str] = field(default_factory=list)       # facts: free slot, queue, type, date
    rejections: list[str] = field(default_factory=list)  # why the automatic fetch would not take it
    picks: dict = field(default_factory=dict)            # cluster id (str) -> what to fetch for it
    id: int | None = None
    kind: str = "flac"          # 'flac': fills the library; 'dsd': the DSD copy for the HiBy (fetch/dsd_copy.py)

    @property
    def grabbable(self) -> bool:
        return bool(self.picks)


def _cluster(conn, recording_id: int) -> int:
    return conn.execute("SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?", (recording_id,)).fetchone()[0]


def missing_items(conn: sqlite3.Connection, release_id: int, quality: str) -> list[FetchItem]:
    return plan_missing(conn, release_id=release_id, include_variants=True, ext=ext_for_quality(quality)).items


# ---- Tidal editions ----

def tidal_results(conn: sqlite3.Connection, release_id: int, items: list[FetchItem], probe=None) -> list[Result]:
    """`probe(tidal_track_id) -> StreamInfo` (or None to skip): one stream lookup per edition."""
    rel = conn.execute("SELECT artist_id, COALESCE(group_key, 'release:' || id) AS gk FROM release WHERE id = ?",
                       (release_id,)).fetchone()
    editions = conn.execute(
        "SELECT rel.*, (SELECT s.provider_ref FROM release_source s WHERE s.release_id = rel.id AND s.provider = 'tidal')"
        " AS tidal_ref FROM release rel WHERE rel.artist_id = ? AND (rel.id = ? OR COALESCE(rel.group_key, "
        "'release:' || rel.id) = ?) ORDER BY rel.release_date, rel.id", (rel["artist_id"], release_id, rel["gk"])
    ).fetchall()
    wanted = {_cluster(conn, i.recording_id): i for i in items}
    out = []
    for e in editions:
        tracks = {r["cid"]: r["tidal_id"] for r in conn.execute(
            "SELECT COALESCE(rec.canon_id, rec.id) AS cid, t.tidal_id FROM track t JOIN recording rec ON "
            "rec.id = t.recording_id WHERE t.release_id = ? AND t.tidal_id IS NOT NULL AND t.available IS NOT 0",
            (e["id"],))}
        picks = {str(c): tracks[c] for c in wanted if c in tracks}
        r = Result("tidal", e["title"] + (f" ({e['version']})" if e["version"] and e["version"] not in e["title"] else ""),
                   "not asked" if probe is None else "?", len(picks), len(wanted), notes=[x for x in (e["type"], e["release_date"],
                                                                     f"tidal {e['tidal_ref']}" if e["tidal_ref"] else None,
                                                                     e["hidden_reason"] and f"hidden: {e['hidden_reason']}")
                                                         if x])
        if probe and picks:
            try:
                st = probe(next(iter(picks.values())))
                lossy = quality_facts.is_lossy(st.codec)
                r.quality = f"{st.audio_quality or '?'} ({st.codec}" + (
                    f" {st.bit_depth}/{st.sample_rate / 1000:g}" if st.bit_depth and st.sample_rate else "") + ")"
                if lossy:
                    r.rejections.append("Tidal serves this edition lossy: it would be held in staging, not placed")
            except StreamRefused as exc:
                r.rejections.append(f"Tidal refused the stream: {exc}")
        if not picks:
            r.rejections.append("none of the missing tracks are on this edition")
        r.picks = picks
        out.append(r)
    return out


# ---- Soulseek folders ----

def _quality(files: list[dict]) -> str:
    def one(f):
        ext = Path((f.get("filename") or "").replace("\\", "/")).suffix.lower()
        if ext in dsd.EXTENSIONS:
            return dsd.label(f.get("sampleRate"))
        if ext == ".flac":
            return f"FLAC {f.get('bitDepth') or '?'}/{(f.get('sampleRate') or 0) / 1000:g}" if f.get("sampleRate") \
                else "FLAC"
        return f"{ext[1:].upper()} {f.get('bitRate') or ''}".strip()
    c = Counter(one(f) for f in files)
    return ", ".join(q for q, _ in c.most_common(2)) or "?"


def soulseek_results(item_list: list[FetchItem], responses: list[dict], cluster_of, limit: int = 25,
                     kind: str = "flac") -> list[Result]:
    """Group slskd responses by (peer, folder) and match each missing item to a file there: a FLAC, or with
    kind='dsd' a .dsf/.dff (the highest DSD rate the folder has; other formats are not looked at)."""
    exts = dsd.EXTENSIONS if kind == "dsd" else (".flac",)
    others = () if kind == "dsd" else LOSSY_EXT
    folders: dict[tuple, tuple[dict, list]] = {}
    for resp in responses:
        for f in resp.get("files") or []:
            name = (f.get("filename") or "").replace("\\", "/")
            folder = name.rsplit("/", 1)[0] if "/" in name else ""
            folders.setdefault((resp.get("username") or "?", folder), (resp, []))[1].append(f)
    out = []
    for (user, folder), (resp, files) in folders.items():
        audio = [f for f in files if (f.get("filename") or "").lower().endswith((*exts, *others))]
        if not audio:
            continue
        picks, lossy_hits = {}, 0
        for it in item_list:
            want_t, want_a = _planned(it)
            if it.duration_s is None or not want_t or not want_a:
                continue
            flac = [f for f in audio if _usable(it, f, want_t, want_a, exts, length_optional=kind == "dsd")]
            if flac:
                f = max(flac, key=lambda f: (f.get("bitDepth") or 0, f.get("sampleRate") or 0))
                picks[str(cluster_of(it))] = {"filename": f["filename"], "size": f["size"]}
                if kind == "dsd":
                    picks[str(cluster_of(it))]["length"] = f.get("length")
                continue
            for f in audio if others else ():  # a lossy file of the track: shown, never grabbed
                stem, dot, _ = (f.get("filename") or "").rpartition(".")
                if dot and _usable(it, {**f, "filename": stem + ".flac", "isLocked": False}, want_t, want_a):
                    lossy_hits += 1
                    break
        covers = len(picks)
        if not covers and not lossy_hits:
            continue
        chosen = [f for f in audio if any(p["filename"] == f["filename"] for p in picks.values())] or audio
        r = Result("soulseek", ("[DSD] " if kind == "dsd" else "") + f"{user}: {folder.rsplit('/', 1)[-1] or folder}",
                   _quality(chosen), covers,
                   len(item_list), sum(p["size"] or 0 for p in picks.values()) or None,
                   notes=["free slot" if resp.get("hasFreeUploadSlot") else f"queue {resp.get('queueLength') or 0}",
                          f"{(resp.get('uploadSpeed') or 0) // 1024} KiB/s", folder],
                   picks={"user": user, "files": picks} if picks else {}, kind=kind)
        if lossy_hits and not covers:
            r.rejections.append(f"lossy only ({lossy_hits} track(s)): never placed")
        elif lossy_hits:
            r.rejections.append(f"{lossy_hits} more track(s) only lossy here")
        if any(f.get("isLocked") for f in audio):
            r.rejections.append("some files are locked (peer only shares them with friends)")
        if no_length := sum(1 for p in picks.values() if p.get("length") is None and kind == "dsd"):
            r.rejections.append(f"{no_length} file(s) without a length from the peer: checked after the download")
        if 0 < covers < len(item_list):
            r.rejections.append(f"has {covers} of the {len(item_list)} missing track(s)")
        out.append(r)
    out.sort(key=lambda r: (not r.grabbable, -r.covers, "free slot" not in r.notes, -(r.size or 0)))
    return out[:limit]


# ---- search, store, grab ----

def search(conn: sqlite3.Connection, release_id: int, *, quality: str, probe=None, soulseek=None,
           dsd_dir: Path | None = None) -> dict:
    """Run every source and store the results (replacing this release's earlier ones of the same kind). {release,
    items, results, errors}. With `dsd_dir` it is a DSD search: Soulseek only, every track without a DSD copy."""
    rel = conn.execute("SELECT rel.*, a.name AS artist FROM release rel JOIN artist a ON a.id = rel.artist_id "
                       "WHERE rel.id = ?", (release_id,)).fetchone()
    if rel is None:
        raise SearchError(f"no release {release_id}")
    kind = "flac" if dsd_dir is None else "dsd"
    if kind == "dsd":
        from cadence.fetch import dsd_copy
        items, results, errors = dsd_copy.wanted(conn, release_id, Path(dsd_dir)), [], []
    else:
        items = missing_items(conn, release_id, quality)
        results, errors = tidal_results(conn, release_id, items, probe), []
    if soulseek is not None and items:
        try:
            soulseek._require_vpn()
            if kind == "dsd":  # DSD folders are rare beside FLAC ones: ask for the extension, .dsf then .dff
                for ext in ("dsf", "dff"):
                    responses = soulseek.search_text(f"{rel['artist']} {rel['title']} {ext}")
                    results = soulseek_results(items, responses, lambda i: _cluster(conn, i.recording_id), kind="dsd")
                    if any(r.grabbable for r in results):
                        break
            else:
                responses = soulseek.search_text(f"{rel['artist']} {rel['title']}")
                results += soulseek_results(items, responses, lambda i: _cluster(conn, i.recording_id))
        except (FallbackMiss, VpnDown) as exc:
            errors.append(f"soulseek: {exc}")
    for row in conn.execute("SELECT * FROM manual_search WHERE release_id = ?", (release_id,)).fetchall():
        if _load(row).kind == kind:
            conn.execute("DELETE FROM manual_search WHERE id = ?", (row["id"],))
    for r in results:
        r.id = conn.execute("INSERT INTO manual_search(release_id, source, data_json) VALUES (?, ?, ?)",
                            (release_id, r.source, json.dumps(_dump(r)))).lastrowid
    what = "DSD search" if kind == "dsd" else "Manual search"
    log_event(conn, "search.run", f"{rel['artist']}/{rel['title']}", f"{what} for {rel['title']} by "
              f"{rel['artist']}: {len(results)} result(s)", {"release_id": release_id, "errors": errors, "kind": kind})
    conn.commit()
    return {"release": dict(rel), "items": items, "results": results, "errors": errors, "kind": kind}


def _dump(r: Result) -> dict:
    return {k: getattr(r, k) for k in ("source", "label", "quality", "covers", "missing", "size", "notes", "rejections",
                                       "picks", "kind")}


def stored(conn: sqlite3.Connection, release_id: int) -> list[Result]:
    return [_load(row) for row in conn.execute("SELECT * FROM manual_search WHERE release_id = ? ORDER BY id",
                                               (release_id,))]


def _load(row) -> Result:
    r = Result(**json.loads(row["data_json"]))
    r.id = row["id"]
    return r


def get(conn: sqlite3.Connection, result_id: int) -> tuple[int, Result]:
    row = conn.execute("SELECT * FROM manual_search WHERE id = ?", (result_id,)).fetchone()
    if row is None:
        raise SearchError(f"no search result {result_id} (search again: results are replaced by each search)")
    return row["release_id"], _load(row)


def grab_items(conn: sqlite3.Connection, result_id: int, quality: str, found: tuple[int, Result] | None = None,
               dsd_dir: Path | None = None) -> tuple[Result, list[FetchItem]]:
    """The missing items this result covers, pointed at its Tidal edition when it is one. The plan is made again now,
    so a track owned since the search is not fetched twice (for a DSD result: a track that got a DSD file since, which
    needs `dsd_dir`). `found` is (release id, result) as a queued job kept it, for when the stored results have since
    been replaced by a new search."""
    release_id, r = found or get(conn, result_id)
    if not r.grabbable:
        raise SearchError("this result has nothing to grab: " + "; ".join(r.rejections or ["no usable files"]))
    if r.kind == "dsd":
        if dsd_dir is None:
            raise SearchError("a DSD grab needs CADENCE_DSD_DIR")
        from cadence.fetch import dsd_copy
        todo = dsd_copy.wanted(conn, release_id, Path(dsd_dir))
    else:
        todo = missing_items(conn, release_id, quality)
    picks = r.picks if r.source == "tidal" else r.picks["files"]
    out = []
    for it in todo:
        pick = picks.get(str(_cluster(conn, it.recording_id)))
        if pick is not None:
            out.append(replace(it, tidal_track_id=pick) if r.source == "tidal" else it)
    return r, out


class PinnedSoulseek:
    """A fallback that takes exactly the files the owner picked from one peer (no search, no ranking)."""
    name = "soulseek"
    owns_workdir = False

    def __init__(self, soulseek, user: str, files: dict, cluster_of):
        self.sk, self.user, self.files, self.cluster_of = soulseek, user, files, cluster_of
        self.spectral_check = getattr(soulseek, "spectral_check", True)

    @property
    def disabled(self):
        return self.sk.disabled

    @disabled.setter
    def disabled(self, why):  # _try_one marks a source off when its VPN drops
        self.sk.disabled = why

    def check(self) -> str | None:
        return self.sk.check()

    def acquire(self, item: FetchItem, workdir: Path, gate) -> Acquired:
        f = self.files.get(str(self.cluster_of(item)))
        if f is None:
            raise FallbackMiss("not in the chosen folder")
        self.sk._require_vpn()
        if failed := self.sk._download(self.user, f):
            raise FallbackMiss(f"{self.user}: {failed}")
        path = self.sk._locate(f["filename"], f["size"])
        return Acquired(path, f"{self.user}:{f['filename']}", {"username": self.user, "filename": f["filename"],
                                                               "size": f["size"], "manual": True})


def grab(conn: sqlite3.Connection, result_id: int, *, quality: str, staging, library, gate, session=None,
         soulseek=None, out=print, fetch_items=None, try_fallbacks=None, ffmpeg: str | None = None,
         found: tuple[int, Result] | None = None, dsd_dir: Path | None = None) -> dict:
    """Fetch the chosen result's tracks. Returns counts. `fetch_items` / `try_fallbacks` are run.py's (injectable).
    A DSD result is placed in `dsd_dir` by fetch/dsd_copy.py, never in the library."""
    from cadence.fetch import run as runmod
    r, items = grab_items(conn, result_id, quality, found, dsd_dir)
    log_event(conn, "search.grab", r.label, f"Grab {r.source} '{r.label}': {len(items)} track(s)",
              {"result_id": result_id, "source": r.source, "items": [i.tidal_track_id for i in items]})
    conn.commit()
    if r.source == "tidal":
        if session is None:
            raise SearchError("a Tidal grab needs a Tidal session")
        return (fetch_items or runmod.fetch_items)(conn, session, gate, items, staging, library, dry_run=False,
                                                   quality=quality, out=out)
    if soulseek is None:
        raise SearchError("a Soulseek grab needs CADENCE_SLSKD_* to be set")
    pinned = PinnedSoulseek(soulseek, r.picks["user"], r.picks["files"], lambda i: _cluster(conn, i.recording_id))
    if problem := pinned.check():
        raise SearchError(f"soulseek: {problem}")
    staging, library = Path(staging), Path(library)
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if r.kind == "dsd":
        from cadence.fetch import dsd_copy
        return dsd_copy.grab(conn, items, pinned, staging, Path(dsd_dir), ffmpeg, out=out)
    res, dirs = Counter(), []
    for it in items:
        done, _ = (try_fallbacks or runmod._try_fallbacks)(conn, gate, it, [pinned], staging, library, quality, ffmpeg)
        status = done[0] if done else "missed"
        res[status] += 1
        if status in ("placed", "unrecorded") and it.album_dir not in dirs:
            dirs.append(it.album_dir)
        out(f"  {status:<9} {it.target('.flac')}" + (f"  {done[1]}" if done and done[1] else ""))
        if pinned.disabled:
            res["stopped"] = 1
            out(f"soulseek stopped: {pinned.disabled}")
            break
    return {**res, "placed_dirs": dirs} if dirs else dict(res)
