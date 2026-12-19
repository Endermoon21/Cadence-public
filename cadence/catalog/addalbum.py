"""Add ONE album to the ledger (what "Get this album" starts from), without syncing an artist's whole catalogue.

`add_album` is for an album that is on Tidal: the release and its tracks go in through the same helpers a catalogue sync
uses (sync._upsert_release / _upsert_track / _upsert_recording), under a trusted Tidal artist id (`tidal_match = 'manual'`),
and nothing is hidden (`_hide_unlisted` is never called: one album says nothing about the rest of the catalogue).
`add_external_album` is for an album Tidal does not have (identity from YouTube Music or MusicBrainz): the artist is
recorded with `tidal_match = 'none'`, the release as `release_source` provider 'ytm' / 'mb' with `available = 0` and its
tracks with `tidal_id` NULL, so `plan_missing` (which only plans artists matched to Tidal, and only tracks with a Tidal id)
and therefore `fetch` and requests never try Tidal for it; only Soulseek supplies its files.

Both are idempotent (a second run with the same album changes nothing and logs nothing), write in one transaction, and
log an `album.add` event. They never write a file."""
from __future__ import annotations

import re
import sqlite3

from cadence.catalog import artistid, sync
from cadence.catalog.add import MAX_TIDAL_ID, AddError, clean_name
from cadence.catalog.groups import regroup_artist
from cadence.identity.normalize import norm_artist, norm_title, split_title
from cadence.ledger.db import log_event
from cadence.sources.base import ReleaseDTO, TrackDTO

_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TYPES = {"album": "album", "ep": "ep", "single": "single", "compilation": "compilation"}
PROVIDERS = {"ytm": "ytm", "musicbrainz": "mb"}  # the candidate's source name -> release_source.provider


class AlbumAddError(AddError):
    """A refusal with a message for the owner."""


def find_artist(conn: sqlite3.Connection, name: str, tidal_id: int | None = None):
    """The ledger artist an album by `name` belongs to, or None: by Tidal id first, then through artist_alias (the owner's
    spelling variants, as the legacy import does), then by normalised name (case, diacritics and NFC/NFD do not matter)."""
    if tidal_id is not None:
        if row := conn.execute("SELECT * FROM artist WHERE tidal_id = ?", (tidal_id,)).fetchone():
            return row
    norm = norm_artist(clean_name(name))
    if not norm:
        return None
    return conn.execute("SELECT a.* FROM artist_alias al JOIN artist a ON a.id = al.artist_id WHERE al.alias_norm = ?",
                        (norm,)).fetchone() or conn.execute("SELECT * FROM artist WHERE norm_name = ?", (norm,)).fetchone()


def _artist_for(conn: sqlite3.Connection, name: str, tidal_id: int | None, identity: dict | None = None,
                album_title: str | None = None, warnings: list | None = None, mb=None) -> tuple[int, bool]:
    """(artist id, created). An existing artist is reused (see find_artist) under the name the ledger has. With a
    MusicBrainz `identity` (catalog/artistid.py) an artist the name alone does not find is looked for by that identity
    too (the caller records the identity on the artist, see `artistid.link_identity`; `album_title` is the second signal a
    name-only match needs, `mb` the client that asks about the ledger artist, `warnings` collects "possible match" notes). A Tidal album
    by an artist the ledger has with another trusted Tidal id is refused (one artist per name); by one that is 'pending' or
    'ambiguous' it matches the artist to this Tidal id, as `artist set-tidal` would; by one the owner marked 'none' it
    leaves the artist as it is (never silently re-pinned)."""
    name = clean_name(name)
    if not norm_artist(name):
        raise AlbumAddError("the album has no usable artist name")
    same = find_artist(conn, name, tidal_id)
    if same is None and identity is not None:
        same, doubt = artistid.match_existing(conn, identity, album_title, mb)
        if doubt and warnings is not None and doubt not in warnings:
            warnings.append(doubt)
    if same is not None:
        if tidal_id is None or same["tidal_id"] == tidal_id:
            return same["id"], False
        if same["tidal_match"] in ("auto", "manual") and same["tidal_id"] is not None:
            raise AlbumAddError(f"{same['name']} is already in the ledger with another Tidal artist ({same['tidal_id']}); "
                                "change it with `cadence artist set-tidal`")
        if same["tidal_match"] in ("pending", "ambiguous") and same["tidal_id"] is None:
            conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = 'manual', tidal_candidates = NULL WHERE id = ?",
                         (tidal_id, same["id"]))
        return same["id"], False
    cur = conn.execute("INSERT INTO artist(name, norm_name, tidal_id, tidal_match) VALUES (?, ?, ?, ?)",
                       (name, norm_artist(name), tidal_id, "manual" if tidal_id is not None else "none"))
    return cur.lastrowid, True


def add_album(conn: sqlite3.Connection, release: ReleaseDTO, tracks: list[TrackDTO], artist_name: str | None = None) -> dict:
    """Put one Tidal album and its tracks in the ledger (`artist_name`: the spelling a new artist is created with, e.g. the
    name of the library folder that already exists; default Tidal's). {release_id, artist_id, artist_created, tracks, added,
    recordings: [recording id of each given track, in order]}. `added` is False (and nothing is written) when the album is
    already there with all its tracks."""
    if not release.artists:
        raise AlbumAddError("Tidal lists no artist for this album")
    ref = release.artists[0]
    for n in (release.tidal_id, ref.id):
        if not isinstance(n, int) or isinstance(n, bool) or not 0 < n <= MAX_TIDAL_ID:
            raise AlbumAddError("not a Tidal id")
    if not (release.title or "").strip() or not tracks:
        raise AlbumAddError("Tidal gave no title or no tracks for this album")
    try:
        have = conn.execute("SELECT s.release_id, r.artist_id FROM release_source s JOIN release r ON r.id = s.release_id "
                            "WHERE s.provider = 'tidal' AND s.provider_ref = ?", (str(release.tidal_id),)).fetchone()
        if have is not None:
            known = {r["tidal_id"]: r["recording_id"] for r in conn.execute(
                "SELECT tidal_id, recording_id FROM track WHERE release_id = ?", (have["release_id"],))}
            if all(t.tidal_id in known for t in tracks):
                return {"release_id": have["release_id"], "artist_id": have["artist_id"], "artist_created": False,
                        "tracks": len(tracks), "added": False, "recordings": [known[t.tidal_id] for t in tracks]}
        artist_id, created = _artist_for(conn, artist_name or ref.name, ref.id)
        rid = sync._upsert_release(conn, artist_id, release, "own")
        if rid is None:
            raise AlbumAddError("another artist in the ledger already has this Tidal release")
        stats = {"recordings_new": 0}
        recordings = []
        for t in tracks:
            rec = sync._upsert_recording(conn, artist_id, t, stats)
            sync._upsert_track(conn, rid, rec, t)
            recordings.append(rec)
        regroup_artist(conn, artist_id)  # (groups and clusters of this artist only; the catalogue is not touched)
        name = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
        log_event(conn, "album.add", name, f"Added '{release.title}' by {name} (Tidal release {release.tidal_id}, "
                  f"{len(tracks)} track(s)) without syncing the rest of the catalogue",
                  {"release_id": rid, "artist_id": artist_id, "artist_created": created, "source": "tidal",
                   "tidal_release_id": release.tidal_id, "tracks": len(tracks), "recordings_new": stats["recordings_new"]})
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"release_id": rid, "artist_id": artist_id, "artist_created": created, "tracks": len(tracks), "added": True,
            "recordings": recordings}


def match_tidal_artist(conn: sqlite3.Connection, tidal, artist_id: int) -> str | None:
    """Look a ledger artist up on Tidal by name (sync.resolve_artist: exactly one exact name match is trusted, several are
    'ambiguous' for the owner to settle, none is 'none') and say in a warning what came of it, or None when it needs no
    saying. Only an artist with no trusted Tidal id is asked about. Fails soft: Tidal paused, down or slow leaves the
    artist as it is and the warning says so (`cadence artist set-tidal` or the next sync-catalog can still match it)."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None or (row["tidal_id"] is not None and row["tidal_match"] in ("auto", "manual")):
        return None
    try:
        sync.resolve_artist(conn, tidal, row)
    except Exception as exc:
        conn.rollback()
        return (f"Tidal could not be asked who {row['name']} is ({type(exc).__name__}): the artist is filed without a "
                "Tidal id; `cadence artist set-tidal` can match it")
    state = conn.execute("SELECT tidal_match FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
    if state == "auto":
        return None
    return (f"{row['name']} has several artists of that name on Tidal: choose one with `cadence artist set-tidal`"
            if state == "ambiguous" else f"Tidal has no artist named {row['name']}")


def add_external_album(conn: sqlite3.Connection, source: str, ref: str, title: str, artist: str, year: str | None,
                       kind: str | None, tracks: list[dict], musicbrainz=None, identity: dict | None = None,
                       tidal=None) -> dict:
    """Put an album Tidal does not have in the ledger from a YouTube Music (`source` 'ytm') or MusicBrainz ('musicbrainz')
    tracklist: [{title, seconds, number, disc}]. Same return value as `add_album`. The release has no Tidal id and is
    `available = 0`; its tracks have `tidal_id` NULL. Track numbers are the candidate's when positive and unique per disc,
    else the next free one. An artist the ledger does not know by name is looked up in MusicBrainz (`musicbrainz`: a client
    with lookup_artists / artist_aliases; or the `identity` the caller already got from catalog/artistid.py), so a native
    spelling ("山下達郎") joins the artist the ledger has ("Tatsuro Yamashita") instead of becoming a second one; the
    mbid and aliases are stored. MusicBrainz failing is not an error: `warnings` says so and the name is used as given.
    A NEW artist is also looked up on Tidal (`tidal`: a catalogue with `search_artists`; match_tidal_artist) after the album
    is written, so that an artist found through YouTube Music or MusicBrainz is not left unmatched on Tidal for good (their
    Tidal releases could never be fetched). An artist that already existed is left as the owner has it."""
    provider = PROVIDERS.get(source)
    if provider is None:
        raise AlbumAddError(f"{source} cannot identify an album that is added to the ledger")
    ref = str(ref or "").strip()
    if not ref or len(ref) > 80 or (provider == "mb" and not _MBID.fullmatch(ref)):
        raise AlbumAddError("not a usable album id")
    title = clean_name(title)
    if not title or not tracks:
        raise AlbumAddError("the catalogue gave no title or no tracks for this album")
    numbers = _numbers(tracks)
    warnings: list[str] = []
    if identity is None and musicbrainz is not None and find_artist(conn, artist, None) is None:
        identity, warning = artistid.identify(conn, musicbrainz, clean_name(artist))  # (before anything is written)
        if warning:
            warnings.append(warning)
        elif identity:
            same, doubt = artistid.match_existing(conn, identity, title, musicbrainz)
            if doubt:
                warnings.append(doubt)  # not sure it is that artist: keep the catalogue's spelling, so nobody is joined by name
            else:
                artist = artistid.canonical_name(same, identity, clean_name(artist))
    try:
        artist_id, created = _artist_for(conn, artist, None, identity, title, warnings, musicbrainz)
        linked = artistid.link_identity(conn, artist_id, identity) if identity else {}
        if linked.get("collisions"):
            warnings.append("MusicBrainz also knows this artist as " + ", ".join(f"'{n}'" for n in linked["collisions"])
                            + ", which is another artist in the ledger: they may be duplicates")
        have = conn.execute("SELECT release_id FROM release_source WHERE provider = ? AND provider_ref = ?",
                            (provider, ref)).fetchone()
        if have is not None:
            rid = have["release_id"]
            if conn.execute("SELECT artist_id FROM release WHERE id = ?", (rid,)).fetchone()[0] != artist_id:
                raise AlbumAddError("this album is already in the ledger under another artist")
        else:
            discs = max((t.get("disc") or 1 for t in tracks), default=1)
            rid = conn.execute(
                "INSERT INTO release(artist_id, role, title, norm_title, version, type, release_date, num_tracks, "
                "available, num_volumes) VALUES (?, 'own', ?, ?, NULL, ?, ?, ?, 0, ?)",
                (artist_id, title, norm_title(title), _TYPES.get((kind or "").lower(), "other"),
                 year if year and re.fullmatch(r"\d{4}", year) else None, len(tracks), discs if discs > 1 else None)).lastrowid
            conn.execute("INSERT INTO release_source(release_id, provider, provider_ref) VALUES (?, ?, ?)",
                         (rid, provider, ref))
        recordings, new = [], 0
        for t, number in zip(tracks, numbers):
            disc = t.get("disc") or 1
            row = conn.execute("SELECT recording_id FROM track WHERE release_id = ? AND disc = ? AND number = ?",
                               (rid, disc, number)).fetchone()
            if row is None:
                name = clean_name(t.get("title") or "") or f"Track {number}"
                rec = conn.execute(
                    "INSERT INTO recording(isrc, artist_id, title, norm_title, version, variant, duration_s) "
                    "VALUES (NULL, ?, ?, ?, NULL, ?, ?)",
                    (artist_id, name, norm_title(name), split_title(name).variant, t.get("seconds"))).lastrowid
                conn.execute(
                    "INSERT INTO track(release_id, recording_id, tidal_id, disc, number, title, version, duration_s, "
                    "explicit, available) VALUES (?, ?, NULL, ?, ?, ?, NULL, ?, NULL, 0)",
                    (rid, rec, disc, number, name, t.get("seconds")))
                new += 1
            else:
                rec = row["recording_id"]
            recordings.append(rec)
        added = have is None or new > 0
        if added:
            regroup_artist(conn, artist_id)
            aname = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()[0]
            log_event(conn, "album.add", aname, f"Added '{title}' by {aname} ({provider} {ref}, {len(tracks)} track(s)); "
                      "it has no Tidal id, so fetch never looks for it on Tidal",
                      {"release_id": rid, "artist_id": artist_id, "artist_created": created, "source": provider,
                       "ref": ref, "tracks": len(tracks), "tidal": False})
            conn.commit()
        elif linked.get("mbid_set") or linked.get("aliases"):
            conn.commit()  # (only the artist's identity is new)
        else:
            conn.rollback()  # (nothing was written: only reads)
    except BaseException:
        conn.rollback()
        raise
    if created and tidal is not None:  # (after the commit: its own transaction, so a Tidal failure undoes nothing)
        if warning := match_tidal_artist(conn, tidal, artist_id):
            warnings.append(warning)
    return {"release_id": rid, "artist_id": artist_id, "artist_created": created and added, "tracks": len(tracks),
            "added": added, "recordings": recordings, "warnings": warnings}


def _numbers(tracks: list[dict]) -> list[int]:
    """The track numbers for the ledger: the candidate's own when positive and unique within its disc, else the next free
    number of that disc."""
    used: dict[int, set[int]] = {}
    out: list[int | None] = []
    for t in tracks:
        disc, n = t.get("disc") or 1, t.get("number")
        n = n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 and n not in used.get(disc, set()) else None
        if n is not None:
            used.setdefault(disc, set()).add(n)
        out.append(n)
    for i, t in enumerate(tracks):
        if out[i] is None:
            disc = t.get("disc") or 1
            nxt = max(used.get(disc, {0})) + 1
            used.setdefault(disc, set()).add(nxt)
            out[i] = nxt
    return out  # type: ignore[return-value]
