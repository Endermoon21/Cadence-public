"""Releases that MusicBrainz lists for an artist and your ledger doesn't have.

It's read-only. The only thing written is MusicBrainz's own response cache in `catalog_cache`. Titles are compared on
their base form, so a "(Deluxe Edition)" or remaster marker doesn't make an album you own look missing.
"""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from cadence.identity.normalize import norm_artist, split_title
from cadence.sources.musicbrainz import MusicBrainz


def _base(title: str) -> str:
    return split_title(title, None, release=True).base


def resolve_mbid(conn: sqlite3.Connection, mb: MusicBrainz, name: str, mbid: str | None):
    """(artist_row, mbid, how). Prefers --mbid, then the ledger's stored mbid, then an exact-name search hit."""
    row = conn.execute("SELECT * FROM artist WHERE norm_name = ?", (norm_artist(name),)).fetchone()
    if row is None:
        return None, None, f"no artist '{name}' in the ledger"
    if mbid:
        return row, mbid, "given"
    if row["mbid"]:
        return row, row["mbid"], "ledger"
    exact = [h for h in mb.search_artists(row["name"]) if norm_artist(h["name"]) == row["norm_name"]]
    if len(exact) == 1:
        return row, exact[0]["mbid"], "search"
    if exact:
        return row, None, f"{len(exact)} MusicBrainz artists share that name; pass --mbid to choose"
    return row, None, "no exact MusicBrainz match; pass --mbid"


def gaps(conn: sqlite3.Connection, mb: MusicBrainz, name: str, mbid: str | None = None) -> dict:
    row, mbid, how = resolve_mbid(conn, mb, name, mbid)
    if mbid is None:
        return {"artist": name, "error": how, "missing": [], "mbid": None}
    owned = {_base(r["title"]) for r in conn.execute(
        "SELECT title FROM release WHERE artist_id = ? AND hidden_reason IS NULL", (row["id"],))}
    titles = sorted(mb.release_group_titles(mbid), key=str.lower)
    missing = [t for t in titles if _base(t) not in owned]
    return {"artist": row["name"], "mbid": mbid, "via": how, "listed": len(titles),
            "have": len(titles) - len(missing), "missing": missing, "error": None}


def format_gaps(res: dict) -> str:
    if res["error"]:
        return f"{res['artist']}: {res['error']}"
    head = f"{res['artist']} ({res['mbid']}, via {res['via']}): MusicBrainz lists {res['listed']}, ledger has {res['have']}"
    if not res["missing"]:
        return head + "; nothing missing"
    return "\n".join([head + f"; {len(res['missing'])} not in the ledger:", *(f"  - {t}" for t in res["missing"])])


def write_csv(results: list[dict], dest: Path) -> None:
    with open(dest, "x", newline="", encoding="utf-8") as f:  # never replaces an existing file
        w = csv.writer(f)
        w.writerow(["artist", "musicbrainz_id", "release_group_title"])
        for r in results:
            for t in r["missing"]:
                w.writerow([r["artist"], r["mbid"], t])
