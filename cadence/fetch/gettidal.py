"""Gets an album from Tidal when Soulseek has no usable copy of it (the Add page's "Get it from Tidal").

The album finder (albumsearch.py) asks Soulseek first. In the same search it reads the album's real tracklist from Tidal,
YouTube Music and MusicBrainz. When no Soulseek folder is usable, you can take the album from Tidal instead. `preview` tells
you exactly what that would do (read-only, from the search result the server kept, so no Tidal call), and `execute`:

  1. Checks what it can BEFORE writing anything (the settings, the Tidal gate and login, a Tidal identity with a
     tracklist).
  2. Records the album in the ledger (catalog/addalbum.add_album, safe to run twice, one transaction), under the fetch
     lock.
  3. Fetches every track your library doesn't have yet with the ordinary Tidal fetch (fetch_items, source 'tidal').
     Lossless comes from Tidal. A track Tidal only serves lossy goes to the fallbacks you configured (CADENCE_FALLBACKS)
     or is held in staging and never placed, exactly like a normal fetch or a queued discography.

Only a Tidal identity can be fetched this way. An album that only YouTube Music or MusicBrainz knows has no Tidal tracks.
Everything from a catalogue is untrusted, and the final path of every file is checked to stay inside the library.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from cadence.catalog import addalbum
from cadence.fetch import getalbum
from cadence.fetch import lock
from cadence.fetch.cancel import Cancelled, check
from cadence.fetch.getalbum import GetAlbumError
from cadence.fetch.run import fetch_items
from cadence.gate.bucket import GatePaused
from cadence.identity.normalize import norm_artist, norm_title
from cadence.ledger.db import log_event

BYTES_PER_SECOND = 200_000   # rough size of lossless audio (hi-res included): an album's expected size, from its durations
RESERVE_BYTES = getalbum.RESERVE_BYTES
_PROGRESS = re.compile(r"  ([a-z_]+)\s")


def identities(result: dict) -> list[dict]:
    """The Tidal releases this search can fetch: the ones that fit the question and whose tracklist (and the DTOs the ledger
    needs, kept by the server and never taken from the browser) was read, best fit first."""
    return sorted((c for c in getalbum.identities(result) if c["source"] == "tidal" and c.get("dto") and c.get("tracks")),
                  key=lambda c: -c["score"])


def available(result: dict) -> bool:
    """Whether the search found a Tidal release to get."""
    return bool(identities(result))


def pick_identity(result: dict, candidate: int | None = None) -> dict:
    """The Tidal release named by `candidate` (its `idx`), else the best fit."""
    offered = identities(result)
    if not offered:
        why = "Tidal did not identify this album" if not (result.get("catalog", {}).get("gate_until")) else \
            "Tidal was skipped (its gate is paused)"
        raise GetAlbumError(f"{why}, so there is nothing to get from it")
    if candidate is None:
        return offered[0]
    found = next((c for c in offered if c["idx"] == candidate), None)
    if found is None:
        raise GetAlbumError("that is not one of the Tidal releases found for this album")
    return found


def preview(conn, result: dict, candidate: int | None = None, *, library, staging=None, disk_usage=shutil.disk_usage,
            art: dict | None = None) -> dict:
    """What `execute` would do, written nowhere and with no Tidal call. `refusals` (non-empty: it cannot run) and `warnings`
    are lists of text; `can_execute` is the verdict. `files` / `size` are the tracks it would fetch and their expected bytes
    (from the lengths: Tidal sends no size beforehand). Raises GetAlbumError for an identity not in `result`."""
    library = Path(library)
    cand = pick_identity(result, candidate)
    art = art or getalbum.artist_state(conn, library, cand)
    artist = art["name"]
    lay = getalbum.layout(cand, artist)
    refusals, warnings = [], []
    row = art["row"]
    tidal_artist = getalbum._tidal_artist_id(cand)
    if row is not None and row["tidal_match"] in ("auto", "manual") and row["tidal_id"] is not None and row["tidal_id"] != tidal_artist:
        refusals.append(f"{row['name']} is already in the ledger with another Tidal artist ({row['tidal_id']}); change it "
                        "with `cadence artist set-tidal`")
    owned = getalbum._owned_tracks(conn, cand)
    tracks, seconds, downloads, exists, no_length = [], 0, 0, 0, 0
    for i, r in enumerate(lay["rows"]):
        try:
            dest = getalbum.safe_target(library, r["target"])
        except GetAlbumError as exc:
            refusals.append(str(exc))
            dest = None
        taken = dest is not None and (dest.exists() or conn.execute(
            "SELECT 1 FROM file WHERE path = ?", (r["target"],)).fetchone() is not None)
        if i in owned:
            status = "owned"
        elif taken:
            status, exists = "exists", exists + 1
        else:
            status, downloads, seconds = "download", downloads + 1, seconds + (r["seconds"] or 0)
            if r["seconds"] is None:
                no_length += 1
        tracks.append({**r, "file": None, "status": status})
    if not downloads:
        refusals.append("nothing left to do: every track already has a file in your library"
                        if tracks else "Tidal gave no tracks for this album")
    size = seconds * BYTES_PER_SECOND
    if exists:
        warnings.append("some target files already exist in the library and are never overwritten")
    if no_length:
        warnings.append(f"{no_length} track(s) have no length in the catalogue, so a fallback copy of them cannot be checked")
    warnings.append("Tidal licenses lossless per track: a track it serves only lossy is not put in the library (it is held aside "
                    "and the other sources are asked for it)")
    if art["via"]:
        warnings.append(art["via"])
    if art["warning"]:
        warnings.append(art["warning"])
    if row is not None and row["name"] != art["found"] and not art["via"]:
        warnings.append(f"this artist is in the ledger as '{row['name']}' (the catalogue says '{art['found']}'): the files go "
                        f"into '{row['name']}'")
    if art["folder"]:
        warnings.append(f"the library already has the folder '{art['folder']}/' for this artist: it is reused")
    if row is not None and row["tidal_match"] == "none":
        warnings.append("this artist is recorded without a Tidal match: adding this album does not change that")
    if row is not None and row["tidal_match"] in ("pending", "ambiguous") and row["tidal_id"] is None:
        warnings.append("this artist will be matched to this Tidal artist, as `cadence artist set-tidal` would")
    dup = conn.execute(
        "SELECT rel.id, rel.title FROM release rel JOIN artist a ON a.id = rel.artist_id WHERE a.norm_name = ? AND "
        "rel.norm_title = ? AND EXISTS (SELECT 1 FROM track t JOIN file f ON f.recording_id = t.recording_id "
        "WHERE t.release_id = rel.id) LIMIT 1", (norm_artist(artist), norm_title(lay["album"]))).fetchone()
    if dup:
        warnings.append(f"an album called '{dup['title']}' by {artist} is already in your library (release {dup['id']})")
    free = getalbum._free([library] + ([staging] if staging else []), disk_usage)
    enough = free is None or free >= size * 2 + RESERVE_BYTES  # staging holds a copy while the file is checked
    if not enough:
        refusals.append(f"not enough free space: needs about {(size * 2 + RESERVE_BYTES) // 1024**2} MiB, "
                        f"{free // 1024**2} MiB free")
    return {
        "source": "tidal",
        "identity": {"source": "tidal", "idx": cand["idx"], "ref": cand["ref"], "title": cand["title"], "artist": cand["artist"],
                     "year": cand["year"], "type": cand["type"], "tracks": len(cand["tracks"]),
                     "tracklist": f"tidal: {cand['title']} ({len(cand['tracks'])} tracks)"},
        "identities": [{"idx": c["idx"], "source": "tidal", "title": c["title"], "artist": c["artist"], "year": c["year"],
                        "tracks": len(c["tracks"]), "score": c["score"]} for c in identities(result)],
        "artist": {"name": artist, "new": row is None, "tidal": True, "found": art["found"]},
        "destination": lay["album_dir"], "tracks": tracks, "unmatched_files": [],
        "files": downloads, "downloads": downloads, "size": size, "free": free, "enough_space": enough,
        "warnings": warnings, "refusals": refusals, "can_execute": not refusals,
    }


def execute(conn, result: dict, candidate: int | None = None, *, library, staging, setup, fetch=fetch_items, progress=None,
            out=print, wait_for_lock: bool = True, disk_usage=shutil.disk_usage, cancel=None) -> dict:
    """Add the album to the ledger and fetch its missing tracks from Tidal. Refuses (GetAlbumError) what `preview` refuses.
    `setup(conn, quality)` -> (gate, session, fallbacks, staging, library): the Tidal gate and login and the fallbacks
    (cli._discography_setup); a missing setting is a RuntimeError and a paused gate a GatePaused, both reported as a
    GetAlbumError before anything is written. Holds the fetch lock for the whole run. Restart-safe: the ledger part is
    idempotent and a track that has a file is not fetched again. `cancel`: as getalbum.execute (finished tracks stay; the
    ledger record stays; Cancelled's `.result` has the counts). Returns the summary with the keys the server's download
    page reads (placed, missed, failed, stopped, conflict, unrecorded, placed_dirs, ...)."""
    check(cancel)
    library, staging = Path(library), Path(staging)
    art = getalbum.artist_state(conn, library, pick_identity(result, candidate))
    pv = preview(conn, result, candidate, library=library, staging=staging, disk_usage=disk_usage, art=art)
    if not pv["can_execute"]:
        raise GetAlbumError("; ".join(pv["refusals"]))
    cand = pick_identity(result, pv["identity"]["idx"])
    for t in pv["tracks"]:
        getalbum.safe_target(library, t["target"])  # every path, before anything exists
    check(cancel)
    rid = None
    try:
        mine = {art["row"]["id"]} if art["row"] is not None else None if art["folder"] else set()
        with getalbum._held(conn, wait=wait_for_lock, on_wait=lambda: out("get-album: waiting for another download to finish"),
                            cancel=cancel, artists=mine):
            check(cancel)  # the lock is ours, nothing is written yet
            try:
                gate, session, fallbacks, staging_dir, library_dir = setup(conn, "LOSSLESS")
            except GatePaused as exc:
                raise GetAlbumError(f"Tidal is paused until {exc.until.isoformat()}: try again then") from None
            except RuntimeError as exc:
                raise GetAlbumError(str(exc)) from None
            except Exception as exc:  # the login: the token is missing or Tidal refused it
                raise GetAlbumError(f"could not log in to Tidal ({type(exc).__name__}: {str(exc)[:120]})") from None
            check(cancel)
            release, tracks = getalbum._dtos(cand)
            added = addalbum.add_album(conn, release, tracks, art["name"])
            rid = added["release_id"]
            items = getalbum._release_items(conn, rid, cand["year"], False)
            for it in items:  # every target is checked once more, here, before anything is downloaded
                getalbum.safe_target(library, it.target_rel)
            total = len(items)
            log_event(conn, "album.get", f"{art['name']}/{cand['title']}", f"Get '{cand['title']}' by {art['name']} from Tidal "
                      f"(no usable Soulseek copy): {total} track(s) to fetch", {
                          "release_id": rid, "source": "tidal", "files": total})
            conn.commit()
            if progress:
                progress(0, total, "")  # the lock is ours: the job stops saying it is waiting
            done = [0]

            def say(*words):  # one "  <status>  <file>" line per track dealt with
                out(*words)
                m = _PROGRESS.match(str(words[0])) if words else None
                if m and m.group(1) not in ("stopped", "remaining"):
                    done[0] += 1
                    if progress:
                        progress(min(done[0], total), total, str(words[0]).split(None, 1)[-1][:200])
            try:
                res = fetch(conn, session, gate, items, staging_dir, library_dir, dry_run=False, quality="LOSSLESS",
                            fallbacks=fallbacks, source="tidal", cancel=cancel, out=say)
            except GatePaused as exc:
                res = {"stopped": "paused", "until": exc.until.isoformat()}
    except Cancelled as exc:  # the lock is released (the with block has exited); finished tracks stay
        res = dict(exc.result or {})
        res.update(release_id=rid, adopted=0)
        exc.result = res
        raise
    except lock.Busy as exc:
        raise GetAlbumError(f"{exc}; try again when it has finished") from None
    except addalbum.AlbumAddError as exc:
        raise GetAlbumError(str(exc)) from None
    placed = int(res.get("placed") or 0) + int(res.get("unrecorded") or 0)
    missed = sum(int(res.get(k) or 0) for k in ("failed", "blocked", "no_lossless", "held_lossy", "conflict")) + \
        len(res.get("remaining") or ())
    summary = {"release_id": rid, "artist_id": added["artist_id"], "artist_created": added["artist_created"],
               "source": "tidal", "identity": pv["identity"], "tracks": len(cand["tracks"]), "to_download": total,
               "placed": placed, "adopted": 0, "exists": int(res.get("exists") or 0), "conflict": int(res.get("conflict") or 0),
               "missed": missed, "failed": int(res.get("failed") or 0) + int(res.get("blocked") or 0),
               "held_lossy": int(res.get("held_lossy") or 0) + int(res.get("no_lossless") or 0),
               "unrecorded": int(res.get("unrecorded") or 0), "stopped": bool(res.get("stopped")),
               "stopped_reason": res.get("stopped"), "until": res.get("until"), "via_fallback": int(res.get("via_fallback") or 0),
               "placed_dirs": list(res.get("placed_dirs") or [])}
    log_event(conn, "album.got", f"{art['name']}/{cand['title']}", f"Got '{cand['title']}' by {art['name']} from Tidal: {placed} of "
              f"{total} track(s) placed, {missed} missed", {k: v for k, v in summary.items() if k != "identity"})
    conn.commit()
    return summary
