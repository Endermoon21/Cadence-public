"""Manual search, like Lidarr's "interactive search". For one release it lists what every source offers (quality, size, how
many of the missing tracks it covers, and why the automatic fetch would or wouldn't take it), and then you grab one.

The sources:
  tidal     every Tidal edition of the release in the ledger (same release group). With a session, it asks for the stream
            of each one's first missing track (one playbackinfo call, nothing downloaded) to show what Tidal serves.
  soulseek  one slskd search for "artist album" (behind the VPN, like the fallback). Results are grouped by peer and
            folder, and each missing track is matched to a file there by title and length, like the fallback does.
OrpheusDL only has a first-hit search, so it can't list results. It stays a fallback.

A DSD search (`dsd_dir` given, see fetch/dsd_copy.py) only asks Soulseek, for .dsf/.dff files of every track of the release
that has no DSD copy yet, owned in FLAC or not. Its results have kind 'dsd', and grabbing one places files in the DSD
folder, never in the library. FLAC and DSD results of a release are stored side by side, and each search only replaces its
own kind.

A search only writes its results (table manual_search, migration 014). A grab fetches the release's missing tracks from the
result you chose and nothing else, through the usual checks. Tidal items go through fetch_items (lossless-only placement, a
lossy stream is held in staging). Soulseek files go through the fallback acceptance (verify, tags, length, fake-FLAC check)
and `_place`, which never overwrites. Grabbing is your go-ahead (`grab --execute`, or the Grab button). It's never
automatic.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from pathlib import Path

from cadence import dsd
from cadence.fetch.cancel import Cancelled, check
from cadence.fetch.fallback import Acquired, FallbackMiss, VpnDown, _match_ratio, _planned, _usable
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
    kind='dsd' a .dsf/.dff (the best name match, then the highest DSD rate; other formats are not looked at)."""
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
        picks, lossy_hits, taken = {}, 0, set()  # `taken`: files of this folder already given to an item
        for it in item_list:
            want_t, want_a = _planned(it)
            if it.duration_s is None or not want_t or not want_a:
                continue
            flac = sorted(((r, f) for f in audio if (r := _match_ratio(it, f, want_t, want_a, exts,
                                                                     length_optional=kind == "dsd")) is not None),
                          key=lambda t: (-t[0], -(t[1].get("bitDepth") or 0), -(t[1].get("sampleRate") or 0)))
            if flac:  # best name match first, then quality; one file never serves two items (else: no match, not "lossy")
                if f := next((f for _, f in flac if f["filename"] not in taken), None):
                    taken.add(f["filename"])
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
    items, results, errors, kind}. With `dsd_dir` it is a DSD search: Soulseek only, every track without a DSD copy."""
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
            find = getattr(soulseek, "search_text_fb", None) or soulseek.search_text
            if kind == "dsd":  # DSD folders are rare beside FLAC ones: ask for the extension, .dsf then .dff
                for ext in ("dsf", "dff"):
                    responses = find(f"{rel['artist']} {rel['title']} {ext}")
                    results = soulseek_results(items, responses, lambda i: _cluster(conn, i.recording_id), kind="dsd")
                    if any(r.grabbable for r in results):
                        break
            else:
                responses = find(f"{rel['artist']} {rel['title']}")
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


def _picks(r: Result) -> dict:
    return r.picks if r.source == "tidal" else r.picks.get("files", {})


def result_tracks(r: Result, items: list[FetchItem], cluster_of) -> list[dict]:
    """The missing tracks a result covers, for a track picker: [{id (cluster id, what `only` takes), disc, number, title,
    detail (the Tidal track / the file on the peer it would use)}], in plan order."""
    picks, out, seen = (_picks(r) if r.picks else {}), [], set()
    for it in items:
        cid = cluster_of(it)
        pick = picks.get(str(cid))
        if pick is None or cid in seen:
            continue
        seen.add(cid)
        detail = f"Tidal track {pick}" if r.source == "tidal" else pick["filename"].replace("\\", "/").rsplit("/", 1)[-1]
        out.append({"id": cid, "disc": it.disc, "number": it.number, "title": it.title, "detail": detail})
    return out


def grab_items(conn: sqlite3.Connection, result_id: int, quality: str,
               only: Collection[int] | None = None, dsd_dir: Path | None = None) -> tuple[Result, list[FetchItem]]:
    """The missing items this result covers, pointed at its Tidal edition when it is one. The plan is made again now,
    so a track owned since the search is not fetched twice (for a DSD result: a track that got a DSD file since, which
    needs `dsd_dir`). `only` (cluster ids, the keys of the result's picks) keeps just those tracks; an id the result
    does not cover, or an empty selection, is a SearchError."""
    if only is not None and not only:
        raise SearchError("no tracks selected")
    if only is not None and not all(type(t) is int and t > 0 for t in only):
        raise SearchError("track ids must be positive whole numbers")
    release_id, r = get(conn, result_id)
    if not r.grabbable:
        raise SearchError("this result has nothing to grab: " + "; ".join(r.rejections or ["no usable files"]))
    if r.kind == "dsd":
        if dsd_dir is None:
            raise SearchError("a DSD grab needs CADENCE_DSD_DIR")
        from cadence.fetch import dsd_copy
        todo = dsd_copy.wanted(conn, release_id, Path(dsd_dir))
    else:
        todo = missing_items(conn, release_id, quality)
    picks = _picks(r)
    covered = []
    for it in todo:
        cid = _cluster(conn, it.recording_id)
        pick = picks.get(str(cid))
        if pick is not None:
            covered.append((cid, replace(it, tidal_track_id=pick) if r.source == "tidal" else it))
    if only is not None:
        want = set(only)
        if bad := sorted(want - {cid for cid, _ in covered}):
            raise SearchError(f"track id(s) {', '.join(map(str, bad))} not among the missing tracks this result covers "
                              f"(it covers: {', '.join(str(c) for c, _ in covered) or 'none'})")
        covered = [(cid, it) for cid, it in covered if cid in want]
    return r, [it for _, it in covered]


PINNED_MAX_STREAK = 3  # this many files in a row from the picked peer without one placed: the rest of the folder is skipped


class PinnedSoulseek:
    """A fallback that takes exactly the files the owner picked from one peer (no search, no ranking). After
    PINNED_MAX_STREAK files in a row that were refused by the peer or failed the checks, the rest of the folder is skipped
    (each as a miss that says why, nothing downloaded): a peer whose daily limit is used up, or whose copies are all
    damaged, is not worth another twenty downloads."""
    name = "soulseek"
    owns_workdir = False
    lenient = True  # run._try_one/_accept: a hand-picked folder gets a wider length tolerance and no spectral reject

    def __init__(self, soulseek, user: str, files: dict, cluster_of, cancel=None):
        self.sk, self.user, self.files, self.cluster_of = soulseek, user, files, cluster_of
        self.cancel = cancel  # cancel.py: None never cancels (and `soulseek` is then called exactly as before)
        self.flagged: list[tuple[str, str]] = []  # (target_rel, note) of placed tracks the spectral check flagged
        self.spectral_check = getattr(soulseek, "spectral_check", True)
        self.streak = 0  # files in a row that did not end up placed (grab_soulseek calls note())
        self.refused = 0  # of those, files the peer refused or failed to send (not files that arrived and failed the checks)

    def note(self, status: str) -> None:
        """The outcome of one item: a file that was placed (or is already in the library) ends the streak."""
        if status in ("placed", "exists", "unrecorded", "flagged"):
            self.streak = self.refused = 0
        elif status in ("missed", "failed") and not self.skipping:  # (a skipped file is not another failure of the peer)
            self.streak += 1

    @property
    def skipping(self) -> bool:
        return self.streak >= PINNED_MAX_STREAK

    @property
    def disabled(self):
        return self.sk.disabled

    @disabled.setter
    def disabled(self, why):  # _try_one marks a source off when its VPN drops
        self.sk.disabled = why

    def check(self) -> str | None:
        return self.sk.check()

    def _already_downloaded(self, f: dict) -> Path | None:
        """The file in the slskd downloads folder when it is already there with the expected size and in a folder named like
        the remote folder it came from (slskd names the download folder after it: the same file name in another folder is
        another album's), exactly one such file; no waiting, nothing moved or deleted, else None and the download goes ahead."""
        parts = f["filename"].replace("\\", "/").split("/")
        if len(parts) < 2:
            return None
        base, folder = parts[-1], parts[-2]
        try:
            hits = [Path(root) / base for root, _, names in os.walk(Path(self.sk.downloads)) if base in names
                    and Path(root).name == folder and (Path(root) / base).stat().st_size == f["size"]]
        except (AttributeError, TypeError, OSError):
            return None
        return hits[0] if len(hits) == 1 else None

    def acquire(self, item: FetchItem, workdir: Path, gate) -> Acquired:
        check(self.cancel)
        f = self.files.get(str(self.cluster_of(item)))
        if f is None:
            raise FallbackMiss("not in the chosen folder")
        if self.skipping:  # nothing is downloaded, but the miss is logged per file like any other (the reasons are read back)
            why = (f"it refused or failed to send {self.streak} files in a row (its daily file limit may be used up)"
                   if self.refused >= self.streak else f"{self.streak} of its files in a row failed the checks")
            raise FallbackMiss(f"{self.user}: skipped, {why}")
        self.sk._require_vpn()
        path = self._already_downloaded(f)
        if path is None:
            kw = {} if self.cancel is None else {"cancel": self.cancel}
            if failed := self.sk._download(self.user, f, **kw):
                if failed != "Completed, Cancelled":  # a cancel of ours says nothing about the peer
                    self.refused += 1
                raise FallbackMiss(f"{self.user}: {failed}")
            path = self.sk._locate(f["filename"], f["size"], **kw)
        return Acquired(path, f"{self.user}:{f['filename']}", {"username": self.user, "filename": f["filename"],
                                                               "size": f["size"], "manual": True})


def grab(conn: sqlite3.Connection, result_id: int, *, quality: str, staging, library, gate, session=None,
         soulseek=None, out=print, fetch_items=None, try_fallbacks=None, ffmpeg: str | None = None,
         only: Collection[int] | None = None, cancel=None, dsd_dir: Path | None = None) -> dict:
    """Fetch the chosen result's tracks (just `only`, cluster ids, when given). Returns counts. `fetch_items` /
    `try_fallbacks` are run.py's (injectable). A DSD result is placed in `dsd_dir` by fetch/dsd_copy.py, never in the
    library.
    `cancel` (cancel.py: an Event-like with `is_set()`; None = never): when it is set this raises Cancelled, with `.result`
    the counts so far, after cleaning up: a Soulseek grab cancels and removes its slskd transfer (and any search),
    removes its own staging temp files and workdir, and stops before the next track; the fetch lock is the caller's and is
    released as usual when it unwinds. Tracks that FINISHED before the cancel (placed in the library and recorded) are
    kept, never deleted. A Tidal grab is only checked between tracks (a track already streaming is finished). A
    cancel is not a failure: no fetch.failed / fetch.fallback_miss is recorded for it, only an informational
    fetch.cancelled event, so nothing is retried or backed off."""
    from cadence.fetch import run as runmod
    check(cancel)  # before anything is logged or started
    r, items = grab_items(conn, result_id, quality, only, dsd_dir)
    log_event(conn, "search.grab", r.label, f"Grab {r.source} '{r.label}': {len(items)} track(s)",
              {"result_id": result_id, "source": r.source, "items": [i.tidal_track_id for i in items]})
    conn.commit()
    if r.source == "tidal":
        if session is None:
            raise SearchError("a Tidal grab needs a Tidal session")
        try:
            return (fetch_items or runmod.fetch_items)(conn, session, gate, items, staging, library, dry_run=False,
                                                       quality=quality, out=out,
                                                       **({} if cancel is None else {"cancel": cancel}))
        except Cancelled as exc:
            _log_cancelled(conn, r.label, exc.result)
            raise
    if soulseek is None:
        raise SearchError("a Soulseek grab needs CADENCE_SLSKD_* to be set")
    if r.kind == "dsd":
        from cadence.fetch import dsd_copy
        pinned = PinnedSoulseek(soulseek, r.picks["user"], r.picks["files"], lambda i: _cluster(conn, i.recording_id),
                                cancel)
        if problem := pinned.check():
            raise SearchError(f"soulseek: {problem}")
        try:
            return dsd_copy.grab(conn, items, pinned, staging, Path(dsd_dir), ffmpeg or shutil.which("ffmpeg"), out=out,
                                 cancel=cancel)
        except Cancelled as exc:
            _log_cancelled(conn, r.label, exc.result)
            raise
    return grab_soulseek(conn, items, r.picks["user"], r.picks["files"], soulseek, gate=gate, quality=quality,
                         staging=staging, library=library, out=out, try_fallbacks=try_fallbacks, ffmpeg=ffmpeg,
                         cancel=cancel)


def _log_cancelled(conn: sqlite3.Connection, subject: str, result: dict | None) -> None:
    """The owner's cancel, as an informational event (kind fetch.cancelled: not one of ops.FAILURE_KINDS)."""
    done = (result or {}).get("placed", 0)
    log_event(conn, "fetch.cancelled", subject, f"Cancelled by the owner: {done} track(s) already placed stay",
              {k: v for k, v in (result or {}).items() if isinstance(v, (int, str, bool, type(None)))})
    conn.commit()


def _rolloff(notes: list[str]) -> str:
    """'roll-off at 19 kHz' (or '18-20 kHz') from the spectral notes ("spectrum falls 40 dB between 19 and 21 kHz ...")."""
    found = sorted({int(m.group(1)) for n in notes if (m := re.search(r"between (\d+) and \d+ kHz", n or ""))})
    if not found:
        return "high-frequency roll-off"
    return f"roll-off at {found[0]}{'-' + str(found[-1]) if found[-1] != found[0] else ''} kHz"


def grab_soulseek(conn: sqlite3.Connection, items: list[FetchItem], user: str, files: dict, soulseek, *, gate, quality: str,
                  staging, library, out=print, try_fallbacks=None, ffmpeg: str | None = None, progress=None,
                  cancel=None) -> dict:
    """Fetch `items` from the files the owner picked on one peer (`files`: cluster id (str) -> {filename, size}) through the
    usual fallback acceptance (decode check, length, ISRC, spectral check), placement and ledger records. Counts by status
    ('placed', 'exists', 'conflict', 'missed', ...) and placed_dirs. `progress(done, total, path)` is called after each item.
    `cancel` (cancel.py; None = never): checked before the first item, between items and at every poll of a download. When
    it is set the slskd transfer in flight is cancelled and removed, the item's workdir is removed (run._try_one), no more
    items are started, and Cancelled is raised with `.result` = the counts so far (as the normal return value, incl.
    placed_dirs, so the caller can still announce them). Items placed before the cancel stay in the library and the ledger.
    Not a failure: no failure event is written, only an informational fetch.cancelled."""
    from cadence.fetch import run as runmod
    check(cancel)
    pinned = PinnedSoulseek(soulseek, user, files, lambda i: _cluster(conn, i.recording_id), cancel)
    if problem := pinned.check():
        raise SearchError(f"soulseek: {problem}")
    staging, library = Path(staging), Path(library)
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    res, dirs, cancelled = Counter(), [], None
    for n, it in enumerate(items, 1):
        try:
            check(cancel)
            done, _ = (try_fallbacks or runmod._try_fallbacks)(conn, gate, it, [pinned], staging, library, quality, ffmpeg)
            status = done[0] if done else "missed"
        except Cancelled as exc:  # not a failure: stop here, keep what is placed, report below
            conn.rollback()
            cancelled = exc
            break
        except (OSError, runmod.FetchError) as exc:  # a name too long, a backslash, a full disk: this file failed, the rest goes on
            conn.rollback()
            done, status = None, "failed"
            log_event(conn, "fetch.failed", it.target_rel, f"'{it.title}' by {it.artist}: {type(exc).__name__}: "
                      f"{str(exc)[:200]}", {"path": it.target_rel, "recording_id": it.recording_id})
            conn.commit()
        res[status] += 1
        pinned.note(status)
        if status in ("placed", "unrecorded") and it.album_dir not in dirs:
            dirs.append(it.album_dir)
        out(f"  {status:<9} {it.target('.flac')}" + (f"  {done[1]}" if done and done[1] else ""))
        if progress:
            progress(n, len(items), it.target(".flac"))
        if pinned.disabled:
            res["stopped"] = 1
            out(f"soulseek stopped: {pinned.disabled}")
            break
    if pinned.flagged:
        res["flagged"] = len(pinned.flagged)
        album = Path(pinned.flagged[0][0]).parent.name
        msg = (f"{len(pinned.flagged)} track(s) of '{album}' show a {_rolloff([n for _, n in pinned.flagged])} (an old master "
               "or a lossy source: check by ear) and were kept because you picked the folder")
        log_event(conn, "fetch.flagged", str(Path(pinned.flagged[0][0]).parent), msg,
                  {"tracks": [{"path": rel, "note": note} for rel, note in pinned.flagged]})
        conn.commit()
        out(msg)
    if pinned.skipping:
        out(f"{user}: {pinned.streak} files in a row were refused or failed; the rest of the folder was skipped")
    result = {**res, "placed_dirs": dirs} if dirs else dict(res)
    if cancelled is not None:
        cancelled.result = result
        out("cancelled: " + (", ".join(f"{v} {k}" for k, v in res.items()) or "nothing was done yet"))
        _log_cancelled(conn, user, result)
        raise cancelled
    return result
