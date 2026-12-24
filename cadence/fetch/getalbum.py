"""Get this album (phase 2 of find-album): takes one Soulseek folder the search found and makes it part of your library.

`preview` is read-only (it reads the ledger and the disk and writes nothing). It tells you exactly what `execute` would do:
which catalogue identity the album gets, the artist and whether it's new or spelled differently in the ledger, each track of
the tracklist with the folder file that matches it and the path it'll have, the files that match nothing, the free space,
and any warnings and refusals.

`execute` then does this:

  0. Checks everything it can BEFORE writing anything: slskd and its downloads folder, the VPN, ffmpeg, that the library
     exists (it's never created), that staging is outside it on the same filesystem with hard links, and that every target
     path stays inside the library.
  1. Records the album in the ledger (catalog/addalbum.py: a Tidal album like a one-release catalogue sync, anything else as
     a release with no Tidal id that `fetch` never plans), in one transaction. Safe to run twice.
  2. Adopts files an interrupted run left in the library without a ledger row (decode, length and our own tags agree).
  3. Downloads exactly the matched files from that peer through the existing pinned-Soulseek path (manual.grab_soulseek):
     slskd download (aborted past the advertised size), decode check, length against the tracklist within 3 s, spectral
     check, tags, placement that never overwrites, and file rows linked to the recording. A track the folder doesn't have
     stays missing.

Only FLAC is imported (lossy and other lossless formats are refused). Everything from a peer or a catalogue is untrusted.
Every path part is made safe by the library's naming rules, and the final path is checked to stay inside the library
(early, and again in `_place` right before the link).
"""
from __future__ import annotations

import os
import re
import shutil
import unicodedata
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path

import mutagen.flac

from cadence.catalog import addalbum, artistid
from cadence.catalog.add import clean_name
from cadence.fetch import albumsearch, lock, manual
from cadence.fetch import run as runmod
from cadence.fetch.cancel import Cancelled, check, nap
from cadence.fetch.fallback import VpnDown
from cadence.fetch.plan import FetchItem, display_title, strip_markers
from cadence.identity.normalize import fold, norm_artist, norm_title
from cadence.ledger import naming
from cadence.ledger.db import log_event
from cadence.sources import base

MAX_FILES = 150           # a folder with more audio files than this is refused unless `override`
MAX_BYTES = 4 * 1024**3   # ... and one with more bytes than this
MIN_COMPLETE = 0.5        # a folder that matches less of the tracklist than this is refused: choose a better folder
RESERVE_BYTES = 256 * 1024**2
SIZE_SLACK = 1.1          # a download is aborted when it passes the advertised size by more than this factor (+ 1 MiB)
SOURCE_ORDER = ("tidal", "ytm", "musicbrainz")  # identity order for adding an album
_DATE = re.compile(r"\d{4}(?:-\d{2}(?:-\d{2})?)?")


class GetAlbumError(Exception):
    """A refusal or a problem with a message for the owner."""


# ---------------------------------------------------------------- identity

def identities(result: dict) -> list[dict]:
    """The catalogue candidates this search allows as the album's identity (the ones that fit the question), in the order
    they are offered: Tidal first, then YouTube Music, then MusicBrainz, the best fit first within each."""
    cands = result.get("catalog", {}).get("candidates", [])
    chosen = [cands[i] for i in result.get("catalog", {}).get("eligible", []) if 0 <= i < len(cands)]
    return sorted(chosen, key=lambda c: (SOURCE_ORDER.index(c["source"]) if c["source"] in SOURCE_ORDER else 9, -c["score"]))


def pick_identity(result: dict, candidate: int | None = None, source: str | None = None, folder: dict | None = None) -> dict:
    """The candidate to add the album as: the one named (by its `idx`), else the best of `source`, else the one the folder
    itself was scored against (what its card says: "10 of 10") when it is offered, else the first offered (Tidal first)."""
    offered = identities(result)
    if not offered:
        raise GetAlbumError("no catalogue identified this album, so there is no tracklist to check the folder against")
    if candidate is not None:
        found = next((c for c in offered if c["idx"] == candidate), None)
        if found is None:
            raise GetAlbumError("that is not one of the identities offered for this album")
        return found
    if source:
        found = next((c for c in offered if c["source"] == source), None)
        if found is None:
            raise GetAlbumError(f"{source} did not identify this album (offered: {', '.join(sorted({c['source'] for c in offered}))})")
        return found
    own = folder.get("candidate") if folder else None
    return next((c for c in offered if c["idx"] == own), offered[0])


def _dtos(cand: dict):
    return base.from_json(cand["dto"]["release"])[0], base.from_json(cand["dto"]["tracks"])


def primary_artist(cand: dict) -> str:
    """The artist the album is filed under: the first credited artist as the catalogue lists them (Tidal's first artist,
    YouTube Music's, MusicBrainz's first credit), else the whole credit string, never cut apart ("Simon & Garfunkel" and
    "Earth, Wind & Fire" stay whole)."""
    if cand["source"] == "tidal" and cand.get("dto"):
        release, _ = _dtos(cand)
        if release.artists:
            return clean_name(release.artists[0].name)
    names = cand.get("artists") or []
    return clean_name(names[0] if names else cand["artist"])


def _tidal_artist_id(cand: dict) -> int | None:
    if cand["source"] == "tidal" and cand.get("dto"):
        release, _ = _dtos(cand)
        return release.artists[0].id if release.artists else None
    return None


# ---------------------------------------------------------------- the artist and the folder names

def existing_folder(library: Path, name: str, aliases=()) -> str | None:
    """The name of a top-level library folder that is `name` up to case, diacritics and NFC/NFD ("Bjork/" for Björk), else
    one that is any of `aliases` (other known names of the artist: 山下達郎/ for Tatsuro Yamashita), else None. `name` wins
    over an alias. Only reads the directory."""
    wants = [w for w in [norm_artist(name)] + [norm_artist(a) for a in aliases] if w]
    if not wants or not Path(library).is_dir():
        return None
    try:
        with os.scandir(library) as it:
            have: dict[str, str] = {}
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    have.setdefault(norm_artist(unicodedata.normalize("NFC", e.name)), e.name)
    except OSError:
        return None
    return next((have[w] for w in wants if w in have), None)


def artist_state(conn, library: Path, cand: dict, musicbrainz=None) -> dict:
    """Who the album is filed under: {name (the spelling used for the folder and the tags), row (the ledger artist or
    None), found (the candidate's own spelling), folder (an existing library folder reused), info (the MusicBrainz identity,
    when it was needed and found), via (what MusicBrainz did, for the preview), warning}. The ledger's spelling wins, then an
    existing library folder's (under the name or any alias), then MusicBrainz's Latin name, then the candidate's.
    An album that is not on Tidal has no Tidal id to find the artist by, and `norm_artist` does not bridge scripts: when
    the name finds nobody, MusicBrainz (`musicbrainz`, a client) says who the artist is, so 山下達郎 is the existing
    Tatsuro Yamashita and not a second artist. MusicBrainz failing only adds a `warning`."""
    found = primary_artist(cand)
    row = addalbum.find_artist(conn, found, _tidal_artist_id(cand))
    info = via = warning = None
    doubt = False
    if row is None and cand["source"] != "tidal" and musicbrainz is not None:
        info, warning = artistid.identify(conn, musicbrainz, found)
        if info:
            row, doubt_text = artistid.match_existing(conn, info, cand["title"], musicbrainz)
            if row is not None:
                via = f"artist matched to existing '{row['name']}' via MusicBrainz ({found})"
            elif doubt_text:
                warning, doubt = doubt_text, True  # a name alone: the artist is treated as new, the owner decides (merge)
    names = artistid._names(info) if info and not doubt else ()
    folder = None if row else existing_folder(library, found, names)
    name = row["name"] if row else (folder or (found if doubt else artistid.canonical_name(None, info, found)))
    if info and row is None and name != found and not folder:
        via = f"artist is new; MusicBrainz knows '{found}' as '{name}', which is the name it is filed under"
    return {"name": name, "row": row, "found": found, "folder": folder, "info": info, "via": via, "warning": warning}


# ---------------------------------------------------------------- layout and safety

def safe_target(library: Path, rel: str) -> Path:
    """The absolute path of a library-relative target, or GetAlbumError: no empty, '.' or '..' part, not absolute, and the
    resolved path stays inside the library."""
    if not rel or rel.startswith("/") or any(p in ("", ".", "..") for p in rel.split("/")):
        raise GetAlbumError(f"unsafe path for a file: {rel!r}")
    dest = (library / rel).resolve()
    root = library.resolve()
    if root != dest and root not in dest.parents:
        raise GetAlbumError(f"a path outside the library: {rel!r}")
    return dest


def cand_rows(cand: dict) -> tuple[list[tuple], str, int]:
    """([(disc, number, title, seconds)], the album's title, its disc count) as the ledger will hold them: a Tidal album
    from its DTOs (Tidal's own numbers, the title without the version), any other from the candidate's tracklist."""
    if cand["source"] == "tidal" and cand.get("dto"):
        release, tracks = _dtos(cand)
        rows = [(t.disc, t.number, display_title(t.title, t.version), t.duration_s) for t in tracks]
        return rows, release.title, max([release.num_volumes or 1] + [r[0] for r in rows])
    numbers = addalbum._numbers(cand["tracks"])
    rows = [((t.get("disc") or 1), n, display_title(t["title"], None), t["seconds"]) for t, n in zip(cand["tracks"], numbers)]
    return rows, cand["title"], max([1] + [r[0] for r in rows])


def layout(cand: dict, artist: str) -> dict:
    """Where the album goes: its folder, its cleaned title and the file of each candidate track (relative path). Built
    with the same pieces `_release_items` uses for the real items, so a preview names the real targets."""
    rows, title, discs = cand_rows(cand)
    album = strip_markers(title, release=True) or title
    album_dir = naming.album_dir(artist, album)
    out = [{"number": n, "disc": d, "title": t, "seconds": s,
            "target": f"{album_dir}/{naming.track_file(n, t, '.flac', d, discs)}"} for d, n, t, s in rows]
    return {"album": album, "album_dir": album_dir, "discs": discs, "rows": out}


def _names(result: dict, cand: dict) -> set[str]:
    return {x for x in [result.get("artist")] + list(cand.get("artists") or []) + [cand["artist"]] if x}


def date_tag(year) -> str | None:
    """A DATE tag value (YYYY, YYYY-MM or YYYY-MM-DD) or None: anything else is left out."""
    return year if isinstance(year, str) and _DATE.fullmatch(year) else None


# ---------------------------------------------------------------- preview

def _folder(result: dict, index) -> dict:
    folders = result.get("soulseek", {}).get("folders", [])
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(folders):
        raise GetAlbumError("no such folder in these results (search again)")
    return folders[index]


def _free(paths, disk_usage) -> int | None:
    """The smallest free space of the directories that exist (the first existing parent of each)."""
    free = []
    for p in paths:
        p = Path(p)
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            free.append(disk_usage(p).free)
        except OSError:
            pass
    return min(free) if free else None


def _owned_tracks(conn, cand: dict) -> set[int]:
    """Indexes of the candidate's tracks whose recording already has a file, when the album is in the ledger already."""
    if cand["source"] == "tidal" and cand.get("dto"):
        ids = [t.tidal_id for t in _dtos(cand)[1]]
        recs = [conn.execute("SELECT recording_id FROM track WHERE tidal_id = ?", (i,)).fetchone() for i in ids]
    else:
        provider = addalbum.PROVIDERS.get(cand["source"])
        have = conn.execute("SELECT release_id FROM release_source WHERE provider = ? AND provider_ref = ?",
                            (provider, cand["ref"])).fetchone()
        rows, _, _ = cand_rows(cand)
        recs = [conn.execute("SELECT recording_id FROM track WHERE release_id = ? AND disc = ? AND number = ?",
                             (have["release_id"], d, n)).fetchone() if have else None for d, n, _, _ in rows]
    owned = set()
    for i, r in enumerate(recs):
        if r and conn.execute("SELECT 1 FROM file f JOIN recording rec ON rec.id = f.recording_id WHERE COALESCE(rec.canon_id, rec.id) = "
                              "(SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?) LIMIT 1", (r[0],)).fetchone():
            owned.add(i)
    return owned


def preview(conn, result: dict, folder_index: int, candidate: int | None = None, *, library, staging=None,
            source: str | None = None, override: bool = False, disk_usage=shutil.disk_usage, musicbrainz=None,
            art: dict | None = None) -> dict:
    """What `execute` would do, written nowhere. (`art`: the `artist_state` the caller already worked out, so that
    `execute` files the album under the very artist it showed.) `refusals` (non-empty: it cannot run) and `warnings` are lists of text;
    `can_execute` is the verdict. `files` is how many files `execute` will handle (to download, or already at their target
    for adoption) and `size` the bytes to download. Raises GetAlbumError for a folder or identity not in `result`."""
    library = Path(library)
    folder = _folder(result, folder_index)
    cand = pick_identity(result, candidate, source, folder)
    art = art or artist_state(conn, library, cand, musicbrainz)
    artist = art["name"]
    lay = layout(cand, artist)
    refusals, warnings = [], []
    sl = result["soulseek"]
    if sl.get("state") != "ok":
        refusals.append("Soulseek is not available right now, so nothing can be downloaded")
    if not folder["lossless"]:
        refusals.append("this folder has lossy files (" + "/".join(folder["extensions"]).upper() + "): only lossless is taken")
    elif not folder.get("flac", False):
        refusals.append("these files are lossless but not FLAC (" + "/".join(folder["extensions"]).upper() +
                        "): only FLAC files are imported")
    if (folder["files"] > MAX_FILES or folder["size"] > MAX_BYTES) and not override:
        refusals.append(f"this folder is large ({folder['files']} files, {folder['size'] // 1024**2} MiB; the limit is "
                        f"{MAX_FILES} files and {MAX_BYTES // 1024**3} GiB): confirm the override to take it anyway")
    try:
        links = albumsearch.match_folder(folder, cand, _names(result, cand))
    except Exception as exc:  # (a malformed folder: say so, never crash the page)
        raise GetAlbumError(f"could not match the folder to the tracklist ({type(exc).__name__})") from None
    by_track = {ti: fi for fi, ti, _ in links}
    total = len(cand["tracks"])
    if total and len(links) / total < MIN_COMPLETE:
        refusals.append(f"the folder matches only {len(links)} of {total} tracks: choose a more complete one")
    owned = _owned_tracks(conn, cand)
    tracks, size, downloads, exists, no_length = [], 0, 0, 0, 0
    for i, row in enumerate(lay["rows"]):
        fi = by_track.get(i)
        status, name = "missing", None
        if fi is not None:
            f = folder["tracks"][fi]
            name = f["name"]
            try:
                dest = safe_target(library, row["target"])
            except GetAlbumError as exc:
                refusals.append(str(exc))
                dest = None
            taken = dest is not None and (os.path.lexists(dest) or conn.execute(
                "SELECT 1 FROM file WHERE path = ?", (row["target"],)).fetchone() is not None)
            if i in owned:
                status = "owned"
            elif taken:
                status, exists = "exists", exists + 1
            else:
                status, downloads, size = "download", downloads + 1, size + (f["size"] or 0)
                if row["seconds"] is None:
                    no_length += 1
        tracks.append({**row, "file": name, "status": status})
    matched_files = set(by_track.values())
    unmatched = [t["name"] for i, t in enumerate(folder["tracks"]) if i not in matched_files]
    if by_track and not (downloads or exists):
        refusals.append("nothing left to do: every matched track already has a file in your library")
    elif not by_track:
        refusals.append("no file in the folder matches a track of the album")
    if total != len(links):
        warnings.append(f"{total - len(links)} track(s) are not in this folder and stay missing (a normal fetch can complete them)")
    if unmatched:
        warnings.append(f"{len(unmatched)} file(s) in the folder match no track and are not imported")
    if no_length:
        warnings.append(f"{no_length} track(s) have no length in the catalogue, so their files cannot be checked and are skipped")
    if exists:
        warnings.append("some target files already exist in the library and are never overwritten (one that our own earlier "
                        "run left without a ledger row is adopted)")
    if cand["source"] != "tidal":
        warnings.append("this album is not on Tidal: it is recorded without a Tidal id, so fetch never looks for it on Tidal")
    if result.get("catalog", {}).get("gate_until"):
        warnings.append("Tidal was skipped (its gate is paused), so this identity may not be the album's Tidal one: "
                        "choose the identity yourself")
    row = art["row"]
    if art["via"]:
        warnings.append(art["via"])
    if art["warning"]:
        warnings.append(art["warning"])
    if row is not None and row["name"] != art["found"] and not art["via"]:
        warnings.append(f"this artist is in the ledger as '{row['name']}' (the catalogue says '{art['found']}'): the files go "
                        f"into '{row['name']}'")
    if art["folder"]:
        warnings.append(f"the library already has the folder '{art['folder']}/' for this artist: it is reused")
    if cand["source"] != "tidal":  # add_external_album would refuse this (AlbumAddError): say so before anything runs
        have = conn.execute(
            "SELECT a.id, a.name FROM release_source s JOIN release r ON r.id = s.release_id JOIN artist a ON a.id = r.artist_id "
            "WHERE s.provider = ? AND s.provider_ref = ?", (addalbum.PROVIDERS.get(cand["source"]), str(cand["ref"] or "").strip())).fetchone()
        if have is not None and (row is None or row["id"] != have["id"]):
            refusals.append(f"this album is already in the ledger under another artist ('{have['name']}', id {have['id']}), "
                            f"not under '{artist}': if they are the same person, merge them first "
                            f"(`cadence artist duplicates`, then `cadence artist merge " +
                            (f"{have['id']} {row['id']}`)" if row is not None else "FROM TO`)"))
    if row is not None and cand["source"] == "tidal" and row["tidal_match"] == "none":
        warnings.append("this artist is recorded without a Tidal match: adding this album does not change that")
    if row is not None and cand["source"] == "tidal" and row["tidal_match"] in ("pending", "ambiguous") and row["tidal_id"] is None:
        warnings.append("this artist will be matched to this Tidal artist, as `cadence artist set-tidal` would")
    if folder.get("candidate") is not None and folder["candidate"] != cand["idx"] and folder.get("total"):
        warnings.append(f"this tracklist matches {len(links)} of {total} tracks; the folder's card was scored against another "
                        f"edition ({folder['catalog']}): {folder['matched']} of {folder['total']}")
    dup = conn.execute(
        "SELECT rel.id, rel.title FROM release rel JOIN artist a ON a.id = rel.artist_id WHERE a.norm_name = ? AND "
        "rel.norm_title = ? AND EXISTS (SELECT 1 FROM track t JOIN file f ON f.recording_id = t.recording_id "
        "WHERE t.release_id = rel.id) LIMIT 1", (norm_artist(artist), norm_title(lay["album"]))).fetchone()
    if dup:
        warnings.append(f"an album called '{dup['title']}' by {artist} is already in your library (release {dup['id']})")
    free = _free([library] + ([staging] if staging else []), disk_usage)
    enough = free is None or free >= size * 2 + RESERVE_BYTES  # staging holds a copy while the file is checked
    if not enough:
        refusals.append(f"not enough free space: needs about {(size * 2 + RESERVE_BYTES) // 1024**2} MiB, "
                        f"{free // 1024**2} MiB free")
    return {
        "identity": {"source": cand["source"], "idx": cand["idx"], "ref": cand["ref"], "title": cand["title"],
                     "artist": cand["artist"], "year": cand["year"], "type": cand["type"], "tracks": total,
                     "tracklist": f"{cand['source']}: {cand['title']} ({total} tracks)"},
        "identities": [{"idx": c["idx"], "source": c["source"], "title": c["title"], "artist": c["artist"],
                        "year": c["year"], "tracks": len(c["tracks"]), "score": c["score"]} for c in identities(result)],
        "artist": {"name": artist, "new": row is None, "tidal": cand["source"] == "tidal", "found": art["found"]},
        "destination": lay["album_dir"], "tracks": tracks, "unmatched_files": unmatched[:200],
        "files": downloads + exists, "downloads": downloads, "size": size, "free": free, "enough_space": enough,
        "folder": {"peer": folder["peer"], "path": folder["folder"], "files": folder["files"]},
        "warnings": warnings, "refusals": refusals, "can_execute": not refusals,
    }


def expectation(folder: dict) -> str:
    """The text `get-album --expect` must be given: which folder of which peer the run is meant for."""
    return f"{folder['peer']}:{folder['folder']}"


# ---------------------------------------------------------------- execute

def _release_items(conn, release_id: int, year: str | None, tags: bool) -> list[FetchItem]:
    """The FetchItems for one release of the ledger (the one just added): every track whose recording has no file yet, named
    by the library's rules from the ledger's artist and release, tagged by `_tag` (and, for a release with no Tidal id,
    with ARTIST and DATE too). The same pieces as `layout`, so the targets are the ones the preview showed."""
    owned = {r[0] for r in conn.execute("SELECT DISTINCT COALESCE(rec.canon_id, rec.id) FROM file f "
                                        "JOIN recording rec ON rec.id = f.recording_id")}
    rel = conn.execute("SELECT * FROM release WHERE id = ?", (release_id,)).fetchone()
    a = conn.execute("SELECT * FROM artist WHERE id = ?", (rel["artist_id"],)).fetchone()
    tidal = conn.execute("SELECT provider_ref FROM release_source WHERE release_id = ? AND provider = 'tidal'",
                         (release_id,)).fetchone()
    rows = conn.execute("SELECT t.disc, t.number, t.title, t.version, t.duration_s, t.tidal_id, t.recording_id, rec.variant, "
                        "rec.isrc, rec.duration_s AS r_dur, COALESCE(rec.canon_id, rec.id) AS cid FROM track t "
                        "JOIN recording rec ON rec.id = t.recording_id WHERE t.release_id = ? ORDER BY t.disc, t.number",
                        (release_id,)).fetchall()
    discs = max([rel["num_volumes"] or 1] + [r["disc"] for r in rows])
    album = strip_markers(rel["title"], release=True) or rel["title"]
    album_dir = naming.album_dir(a["name"], album)
    extra = ()
    if tags:
        extra = (("ARTIST", a["name"]),) + ((("DATE", date_tag(year)),) if date_tag(year) else ())
    out = []
    for r in rows:
        if r["cid"] in owned:
            continue
        item = FetchItem(a["id"], a["name"], release_id, int(tidal["provider_ref"]) if tidal else None, album, album_dir,
                         r["disc"], r["number"], display_title(r["title"], r["version"]), r["tidal_id"], r["recording_id"],
                         r["duration_s"] if r["duration_s"] is not None else r["r_dur"], r["isrc"], r["variant"], "server",
                         "", discs, extra)  # (no Tidal id for an external album: tidal_track_id None)
        out.append(replace(item, target_rel=item.target(".flac")))
    return out


def _adopt(conn, item: FetchItem, dest: Path, ffmpeg: str) -> bool:
    """A file at the item's target that no ledger row names, left by a run that was killed between the link and the insert:
    when it decodes, has the planned length and carries the tags we wrote, it is recorded (linked to the recording) instead
    of being reported as a conflict. (Its size is not compared: tagging changed it.) True when it was adopted."""
    try:
        if not dest.is_file() or dest.is_symlink() or conn.execute("SELECT 1 FROM file WHERE path = ?", (item.target_rel,)).fetchone():
            return False
        runmod._verify(dest, ffmpeg, item.duration_s)
        tags = mutagen.flac.FLAC(dest).tags or {}
        want = {"title": item.title, "album": item.release, "albumartist": item.artist, "tracknumber": str(item.number),
                "discnumber": str(item.disc)}
        if any([str(v) for v in tags.get(k, [])][:1] != [w] for k, w in want.items()):
            return False
        facts = runmod._file_facts(dest, runmod._NO_STREAM)
        runmod._insert_file(conn, item, item.target_rel, dest, facts, "LOSSLESS", "soulseek")
        log_event(conn, "fetch.adopted", item.target_rel, f"Recorded '{item.title}' by {item.artist}: the file was already at "
                  "its place (an interrupted run left it without a ledger row)", {"recording_id": item.recording_id,
                                                                                  "path": item.target_rel})
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False


def _preflight(soulseek, library: Path, staging: Path, ffmpeg: str | None) -> None:
    """Everything that can fail before the first write, checked first (GetAlbumError): slskd (key, downloads folder), the VPN,
    the library root (it must exist; it is never created), staging outside it on the same filesystem, hard links, ffmpeg."""
    if problem := soulseek.check():
        raise GetAlbumError(f"soulseek: {problem}")
    try:
        soulseek._require_vpn()
    except VpnDown as exc:
        raise GetAlbumError(f"Soulseek is off: {exc}") from None
    if problem := runmod._preflight(staging, library, True, ffmpeg or shutil.which("ffmpeg")):
        raise GetAlbumError(problem)


@contextmanager
def _held(conn, *, wait: bool, on_wait, cancel, artists=None):
    """lock.held, but a wait for the lock notices `cancel` (polled every 2 s instead of lock.held's 5 s sleep): Cancelled
    is raised without the lock ever having been taken. Without `cancel` this is exactly lock.held. `artists`: see lock.held."""
    if cancel is None:
        with lock.held(conn, wait=wait, on_wait=on_wait, artists=artists):
            yield
        return
    told = False
    while True:
        check(cancel)
        stack = ExitStack()
        try:
            stack.enter_context(lock.held(conn, wait=False, artists=artists))
            break
        except lock.Busy:
            if not wait:
                raise
            if on_wait and not told:
                on_wait()
                told = True
            nap(cancel, 2)
    with stack:
        yield


def execute(conn, result: dict, folder_index: int, candidate: int | None = None, *, library, staging, soulseek,
            gate=None, source: str | None = None, override: bool = False, progress=None, out=print, ffmpeg=None,
            wait_for_lock: bool = True, try_fallbacks=None, disk_usage=shutil.disk_usage, musicbrainz=None,
            cancel=None, tidal=None, ytm=None) -> dict:
    """Add the album to the ledger and download the matched files of the folder. Refuses (GetAlbumError) what `preview`
    refuses, and checks the environment before it writes anything (see `_preflight`). Holds the fetch lock for the whole
    run (shared with fetch, upgrade and grab). Returns the summary: release id, counts by status ('placed', 'adopted',
    'conflict', 'missed', 'failed', ...), tracks left missing, placed_dirs. Restart-safe: the ledger part is idempotent and a
    placed (or adopted) track is not fetched again, so running it again finishes the job. When Tidal was skipped the
    identity must be named (`candidate` or `source`).
    `cancel` (cancel.py: an Event-like with `is_set()`; None = never): checked before anything is written, while waiting
    for the lock, between tracks and at every poll of a download. When set, the slskd transfer in flight is cancelled and
    removed, the track's workdir and staging temp files are removed, the fetch lock is released, and Cancelled is raised;
    `.result` has the counts so far (placed, adopted, placed_dirs, release_id). Tracks that FINISHED before the cancel
    (placed in the library and recorded, or adopted) STAY: nothing finished is deleted. The album's ledger record (written
    at the start, idempotent) also stays, so a later get-album or fetch can finish it. A cancel is not a failure: no
    failure event is written (only fetch.cancelled), the final album.got event is not written."""
    check(cancel)
    library, staging = Path(library), Path(staging)
    if result.get("catalog", {}).get("gate_until") and candidate is None and source is None:
        raise GetAlbumError("Tidal is paused, so which album this is cannot be settled automatically: choose the identity")
    art = artist_state(conn, library, pick_identity(result, candidate, source, _folder(result, folder_index)), musicbrainz)
    pv = preview(conn, result, folder_index, candidate, library=library, staging=staging, source=source,
                 override=override, disk_usage=disk_usage, musicbrainz=musicbrainz, art=art)
    if not pv["can_execute"]:
        raise GetAlbumError("; ".join(pv["refusals"]) or "nothing in the folder matches the album")
    if soulseek is None:
        raise GetAlbumError("Soulseek is not set up (CADENCE_SLSKD_* )")
    folder = _folder(result, folder_index)
    cand = pick_identity(result, pv["identity"]["idx"])
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    for t in pv["tracks"]:
        if t["file"]:
            safe_target(library, t["target"])  # every path, before anything exists
    check(cancel)
    _preflight(soulseek, library, staging, ffmpeg)
    links = albumsearch.match_folder(folder, cand, _names(result, cand))
    rid, adopted = None, []
    try:
        # the artist it files under: an existing one by id; a truly new one (no ledger row, no library folder, no MusicBrainz
        # identity to match by) has no files yet, so nothing of it can be deleted. When add_album / add_external_album may
        # still reuse an existing artist (a library folder or an identity), who it is is unknown: None blocks every delete.
        mine = ({art["row"]["id"]} if art["row"] is not None else None if art["folder"] or art["info"] else set())
        with _held(conn, wait=wait_for_lock, on_wait=lambda: out("get-album: waiting for another download to finish"),
                   cancel=cancel, artists=mine):
            check(cancel)  # the lock is ours, nothing is written yet
            if cand["source"] == "tidal":
                release, tracks = _dtos(cand)
                added = addalbum.add_album(conn, release, tracks, art["name"], ytm=ytm, musicbrainz=musicbrainz)
            else:
                added = addalbum.add_external_album(conn, cand["source"], cand["ref"], cand["title"], art["name"],
                                                    cand["year"], cand["type"], cand["tracks"], identity=art["info"],
                                                    tidal=tidal, ytm=ytm, mb_match=musicbrainz)
            rid, recs = added["release_id"], added["recordings"]
            cluster = {i: conn.execute("SELECT COALESCE(canon_id, id) FROM recording WHERE id = ?", (rec,)).fetchone()[0]
                       for i, rec in enumerate(recs)}
            picks = {}
            for fi, ti, _ in links:
                f = folder["tracks"][fi]
                picks[str(cluster[ti])] = {"filename": f["filename"], "size": f["size"],
                                           "max_bytes": int((f["size"] or 0) * SIZE_SLACK) + 1024**2}
            items = _release_items(conn, rid, cand["year"], cand["source"] != "tidal")
            wanted = [i for i in items if str(manual._cluster(conn, i.recording_id)) in picks]
            for it in wanted:  # every target is checked once more, here, before anything is downloaded
                safe_target(library, it.target_rel)
            adopted = [it for it in wanted if _adopt(conn, it, library / it.target_rel, ffmpeg)]
            wanted = [i for i in wanted if i not in adopted]
            total = len(adopted) + len(wanted)
            log_event(conn, "album.get", f"{art['name']}/{cand['title']}", f"Get '{cand['title']}' by {art['name']} from "
                      f"{folder['peer']}: {len(wanted)} file(s) to download, {len(adopted)} adopted", {
                          "release_id": rid, "source": cand["source"], "peer": folder["peer"], "files": len(wanted)})
            conn.commit()
            if progress:
                progress(len(adopted), total, "")  # the lock is ours: the job stops saying it is waiting

            def step(done, _total, path):
                if progress:
                    progress(len(adopted) + done, total, path)
            counts = manual.grab_soulseek(conn, wanted, folder["peer"], picks, soulseek, gate=gate, quality="LOSSLESS",
                                          staging=staging, library=library, out=out, ffmpeg=ffmpeg, progress=step,
                                          try_fallbacks=try_fallbacks, cancel=cancel)
    except Cancelled as exc:  # the lock is released (the with block has exited); finished tracks stay
        res = dict(exc.result or {})
        res.update(release_id=rid, adopted=len(adopted))
        if adopted and not res.get("placed_dirs"):
            res["placed_dirs"] = [wanted_dir(adopted)]
        exc.result = res
        raise
    except lock.Busy as exc:
        raise GetAlbumError(f"{exc}; try again when it has finished") from None
    except addalbum.AlbumAddError as exc:
        raise GetAlbumError(str(exc)) from None
    except manual.SearchError as exc:
        raise GetAlbumError(str(exc)) from None
    placed = counts.get("placed", 0) + len(adopted)
    summary = {"release_id": rid, "artist_id": added["artist_id"], "artist_created": added["artist_created"],
               "identity": pv["identity"], "tracks": len(cand["tracks"]), "to_download": total, "placed": placed,
               "adopted": len(adopted), "exists": counts.get("exists", 0), "conflict": counts.get("conflict", 0),
               "missed": counts.get("missed", 0), "failed": counts.get("failed", 0), "unrecorded": counts.get("unrecorded", 0),
               "stopped": bool(counts.get("stopped")), "flagged": counts.get("flagged", 0), "not_in_folder": len(cand["tracks"]) - len(links),
               "placed_dirs": counts.get("placed_dirs", []) or ([wanted_dir(adopted)] if adopted else [])}
    log_event(conn, "album.got", f"{art['name']}/{cand['title']}", f"Got '{cand['title']}' by {art['name']}: {placed} of "
              f"{total} file(s) placed, {summary['missed']} missed, {summary['conflict']} conflict(s), "
              f"{summary['failed']} failed", {k: v for k, v in summary.items() if k != "identity"})
    conn.commit()
    return summary


def wanted_dir(items: list[FetchItem]) -> str:
    return items[0].album_dir


def format_preview(pv: dict) -> str:
    """The preview as plain text for `get-album` (every name in it was cleaned when the search ran)."""
    ident, art = pv["identity"], pv["artist"]
    lines = [f"get-album: '{ident['title']}' by {art['name']}" + (f" ({ident['year']})" if ident["year"] else "")
             + f"  identity {ident['source']} {ident['ref']}  (tracklist: {ident['tracklist']})",
             f"  artist: {art['name']} ({'new' if art['new'] else 'already in the ledger'}"
             + ("" if art["tidal"] else "; no Tidal id") + ")",
             f"  from: {pv['folder']['peer']}: {pv['folder']['path']}",
             f"  to:   {pv['destination']}/   ({pv['files']} file(s), {pv['size'] // 1024**2} MiB to download"
             + (f", {pv['free'] // 1024**2} MiB free" if pv["free"] is not None else "") + ")"]
    multi = any(x["disc"] > 1 for x in pv["tracks"])
    for t in pv["tracks"]:
        pos = (f"D{t['disc']}-" if multi else "") + f"{t['number']:02d}"
        lines.append(f"  {t['status']:<9} {pos} {t['title']}" + (f"  <- {t['file']}" if t["file"] else ""))
    lines += [f"  not imported: {n}" for n in pv["unmatched_files"][:20]]
    lines += [f"  warning: {w}" for w in pv["warnings"]] + [f"  REFUSED: {r}" for r in pv["refusals"]]
    return "\n".join(lines)
