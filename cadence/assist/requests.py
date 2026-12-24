"""For free-form requests the strict parser (inbox/parse.py) couldn't pin down. The local model reads them instead.

The model gets asked twice, and both times it can only choose from what the ledger has. First, which artist (from the
Tidal-matched artists and aliases). Second, which of that artist's releases, or "the newest", "the rest", "everything".

If it gives a name that wasn't on the list it was shown, that's a refusal. It's never fuzzy matched. What comes out is an
ordinary Intent, marked as the model's reading so the notification tells you. It's still only a dry-run plan until you
approve it.
"""
from __future__ import annotations

import json
import sqlite3

from cadence.assist.llm import LLMError
from cadence.identity.normalize import fold
from cadence.inbox.parse import Intent, RequestError, _latest, _releases

MAX_ARTISTS = 300

ARTIST_SYSTEM = ("A person asked their music server for some music, in their own words. Which artist from the list do "
                 "they mean? Choose a name exactly as written in the list, or null if none fits. Answer with JSON only: "
                 '{"artist": <name from the list or null>}')
RELEASE_SYSTEM = ("A person asked their music server for music by one artist. Decide what they want from this artist's "
                  "releases. 'named': one release from the list (give its title exactly as written); 'latest': the "
                  "newest release (kind: album, ep or single, or null for any); 'rest': fill in releases they already "
                  "partly own; 'all': everything. If you cannot tell, use null. Answer with JSON only: "
                  '{"want": "named"|"latest"|"rest"|"all"|null, "title": <exact title or null>, "kind": <album|ep|single|null>}')


def _artists(conn) -> list[tuple[str, int, str]]:
    """(name shown to the model, artist id, artist name)."""
    rows = [(r["name"], r["id"], r["name"]) for r in conn.execute(
        "SELECT id, name FROM artist WHERE tidal_match IN ('auto', 'manual') ORDER BY name")]
    rows += [(r["alias_norm"], r["id"], r["name"]) for r in conn.execute(
        "SELECT al.alias_norm, a.id, a.name FROM artist_alias al JOIN artist a ON a.id = al.artist_id "
        "WHERE a.tidal_match IN ('auto', 'manual')")]
    return rows


def _shortlist(text: str, rows: list) -> list:
    """Every artist when the list is small; else those sharing a word with the request first."""
    if len(rows) <= MAX_ARTISTS:
        return rows
    words = set(fold(text).split())
    return sorted(rows, key=lambda r: -len(words & set(fold(r[0]).split())))[:MAX_ARTISTS]


def interpret(conn: sqlite3.Connection, llm, text: str) -> Intent:
    """An Intent read by the model, or RequestError saying why not."""
    shown = _shortlist(text, _artists(conn))
    if not shown:
        raise RequestError("no Tidal-matched artists in the ledger")
    try:
        a = llm.json(ARTIST_SYSTEM, json.dumps({"request": text, "artists": [r[0] for r in shown]}, ensure_ascii=False))
    except LLMError as exc:
        raise RequestError(f"the local model could not be asked ({exc})") from None
    hit = next((r for r in shown if r[0] == a.get("artist")), None)
    if hit is None:
        raise RequestError("neither the rules nor the local model found an artist from your ledger in the request")
    _, aid, name = hit
    rels = _releases(conn, aid)
    listing = [f"{r['title']} ({(r['release_date'] or '????')[:4]}, {r['type']})" for r in rels]
    try:
        w = llm.json(RELEASE_SYSTEM, json.dumps({"request": text, "artist": name, "releases": listing},
                                                ensure_ascii=False))
    except LLMError as exc:
        raise RequestError(f"the local model could not be asked ({exc})") from None
    want, via = w.get("want"), f"local model's reading of '{text}'"
    if want == "rest":
        return Intent(aid, name, "partial", via=via)
    if want == "all":
        return Intent(aid, name, "all", via=via)
    if want == "latest":
        kind = w.get("kind") if w.get("kind") in ("album", "ep", "single") else None
        r = _latest(conn, aid, kind)
        return Intent(aid, name, "release", r["id"], r["title"], via=via)
    if want == "named":
        titles = {r["title"]: r for r in rels}
        title = w.get("title")
        if isinstance(title, str) and " (" in title and title not in titles:  # it copied the "(year, type)" suffix
            title = title.rsplit(" (", 1)[0]
        r = titles.get(title) if isinstance(title, str) else None
        if r is not None:
            return Intent(aid, name, "release", r["id"], r["title"], via=via)
    raise RequestError(f"found {name}, but not which release; say '<album> by {name}' or 'the new {name} album'")
