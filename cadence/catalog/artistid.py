"""Works out who an external-album artist really is, so "山下達郎" doesn't get filed as a new artist when "Tatsuro Yamashita"
is already in the ledger. It bridges scripts and spellings through MusicBrainz.

The problem: `norm_artist` never maps one script onto another. An album added through YouTube Music or MusicBrainz has no
Tidal id to find the artist by. So going on the name alone creates a duplicate (and a library folder in the wrong script).

The bridge is the MusicBrainz artist:

- `mb_identify` only accepts a MusicBrainz artist when its name or one of its aliases IS the name that was asked about.
  Never on search score alone, and never on a "Search hint" alias.
- `find_existing` looks for the ledger artist with that identity.
- `link_identity` stores the mbid and the aliases, so the next lookup (and the Soulseek search) knows every spelling.
- `find_duplicates` reports artists that are probably the same one. It's purely local, no network.

The helpers here never commit, so the caller owns the transaction. The only network calls are in `mb_identify` /
`identify`.
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata

from cadence.catalog import alias as alias_mod
from cadence.catalog.add import clean_name
from cadence.identity.normalize import is_various, norm_artist, norm_title

MIN_SCORE = 90     # a MusicBrainz search hit below this is never looked at
MAX_CHECKED = 3    # hits whose aliases are fetched (one paced request each)
_CJK = re.compile("[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")


def _keys(name: str) -> set[str]:
    """What two spellings are compared by: the normalised name and, when it has CJK characters, also the name with every
    space removed (鈴木弘 and 鈴木 弘 are one name; Latin words keep their spaces)."""
    n = norm_artist(name or "")
    if not n:
        return set()
    return {n, "".join(n.split())} if _CJK.search(n) else {n}


def _is_latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and all(unicodedata.name(c, "").startswith("LATIN") for c in letters)


def _names(info: dict, hints: bool = True) -> list[str]:
    """The info's names (MusicBrainz name first, then its aliases), cleaned, one per normalised form. `hints=False` leaves
    out the names MusicBrainz lists only as "Search hint" entries (word-order variants and the like): fine to search by,
    never proof of who someone is."""
    skip = set() if hints else {norm_artist(h) for h in info.get("hints") or []}
    seen, out = set(), []
    for n in [info.get("name")] + list(info.get("aliases") or []):
        n = clean_name(n or "")
        if n and norm_artist(n) and norm_artist(n) not in seen and norm_artist(n) not in skip:
            seen.add(norm_artist(n))
            out.append(n)
    return out


# ---------------------------------------------------------------- MusicBrainz

def mb_identify(conn: sqlite3.Connection, mb, name: str, diag: dict | None = None) -> dict | None:
    """The MusicBrainz artist `name` is, as {mbid, name, latin_name, aliases: [names], reason}, or None. A hit counts only
    when its name or one of its aliases equals `name` after norm_artist (CJK: also with the spaces removed): the search
    score alone proves nothing. Only the best MAX_CHECKED hits scoring at least MIN_SCORE are looked at. Two different
    MusicBrainz artists that both match exactly make the answer None (ambiguous: nothing is linked on a guess).
    `latin_name` is the primary English alias, else the MusicBrainz name when it is Latin script, else None.
    (`conn` is unused: the client caches through its own connection; it is here so every helper reads alike.)
    `diag`, when given, gets `matched`: how many different MusicBrainz artists matched exactly (0 none, 2+ ambiguous)."""
    want = _keys(name)
    if not want:
        return None
    matched: dict[str, dict] = {}
    for hit in [h for h in mb.lookup_artists(name) if h["score"] >= MIN_SCORE][:MAX_CHECKED]:
        doc = mb.artist_aliases(hit["mbid"])
        mb_name = clean_name(doc.get("name") or hit["name"])
        aliases = [a for a in doc.get("aliases", []) if clean_name(a.get("name", ""))]
        real = [a for a in aliases if (a.get("type") or "").lower() != "search hint"]  # a hint is not a name
        if want & _keys(mb_name):
            how = f"MusicBrainz names the artist '{mb_name}'"
        elif alias := next((a for a in real if want & _keys(a["name"])), None):
            how = f"MusicBrainz lists '{clean_name(alias['name'])}' as an alias of '{mb_name}'"
        else:
            continue
        # a hint is a name only when no real name says the same ("Yamashita, Tatsuro" hints at the real "Yamashita Tatsuro")
        real_keys = _keys(mb_name).union(*(_keys(a["name"]) for a in real))
        english = next((clean_name(a["name"]) for a in aliases if a.get("primary")
                        and (a.get("locale") or "").lower().replace("-", "_").split("_")[0] == "en"), None)
        matched[hit["mbid"]] = {"mbid": hit["mbid"], "name": mb_name,
                                "latin_name": english or (mb_name if _is_latin(mb_name) else None),
                                "aliases": [clean_name(a["name"]) for a in aliases], "reason": how, "score": hit["score"],
                                "hints": [clean_name(a["name"]) for a in aliases if a not in real
                                          and not _keys(a["name"]) & real_keys]}
    if diag is not None:
        diag["matched"] = len(matched)
    if len(matched) != 1:  # none, or two different artists are exactly this name
        return None
    return next(iter(matched.values()))


def identify(conn: sqlite3.Connection, mb, name: str, diag: dict | None = None) -> tuple[dict | None, str | None]:
    """(`mb_identify`'s answer, a warning). Fails soft: any error from MusicBrainz (down, slow, a bad answer) is a warning
    and no identity, so the caller carries on as it did before MusicBrainz was asked."""
    try:
        return mb_identify(conn, mb, name, diag), None
    except Exception as exc:
        return None, (f"MusicBrainz could not be asked about the artist ({type(exc).__name__}): "
                      "it is filed as the catalogue spells it")


# ---------------------------------------------------------------- the ledger

def _files(conn: sqlite3.Connection, artist_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM file WHERE artist_id = ?", (artist_id,)).fetchone()[0]


# Titles every artist has: sharing one proves nothing about who the artist is.
GENERIC_TITLES = {norm_title(t) for t in (
    "Greatest Hits", "Best Of", "The Best Of", "Live", "Unplugged", "Untitled", "Self Titled", "Self-Titled", "S/T",
    "Demo", "Demos", "Singles", "Compilation", "Collection", "Anthology", "EP", "Remixes", "Instrumentals", "Acoustic")}
GENERIC_TITLES.discard("")
MIN_TITLE = 4  # a shorter title needs TWO shared distinct titles (the caller gives one, so it never decides alone)


def _shares_album(conn: sqlite3.Connection, artist_id: int, album_title) -> bool:
    """Does the ledger artist already have a release, or a file tagged with an album, of this (normalised) title? `album_title`
    is one title or a list. Generic titles ('Greatest Hits', 'Live' ...) never count, and a title shorter than MIN_TITLE
    characters counts only with a second shared, distinct, non-generic title."""
    titles = [album_title] if isinstance(album_title, str) else list(album_title or [])
    want = {norm_title(t or "") for t in titles} - GENERIC_TITLES - {""}
    if not want:
        return False
    have = {r[0] for r in conn.execute("SELECT norm_title FROM release WHERE artist_id = ?", (artist_id,))}
    have |= {norm_title(r[0] or "") for r in conn.execute(
        "SELECT DISTINCT tag_album FROM file WHERE artist_id = ? AND tag_album IS NOT NULL", (artist_id,))}
    shared = want & have
    if not shared:
        return False
    return len(shared) >= 2 if any(len(t) < MIN_TITLE for t in shared) else True


def match_existing(conn: sqlite3.Connection, info: dict, album_title: str | None = None, mb=None):
    """(the ledger artist `info` is or None, a warning or None).

    By mbid first (strong: if several ledger artists carry it, the one with a Tidal id wins, else the one with the most files,
    and a tie is nobody). Otherwise by any of its names (the artist's name or an artist_alias; "Search hint" names do not
    count). A name match counts only when exactly one artist matches (a name two artists share is generic) and the artist
    does not carry another mbid. A name alone is not enough to use the artist, though, because the same name can be two
    people (a Russian 'Нирвана' with the English alias 'Nirvana' is not Kurt Cobain's band). It needs a second signal:
      * the artist already has an album of this title (`album_title`; a release or a file tag), or
      * for an artist with no mbid, the ledger side is asked too: MusicBrainz (`mb`, a client) must answer, for the LEDGER
        artist's own name, with one single exact match that has the same mbid as `info`. 'Nirvana' matches two different
        MusicBrainz artists (the US band and the Russian band's alias), so that is ambiguous and proves nothing; 'Tatsuro
        Yamashita' matches only the artist 山下達郎 is, so it is the same person.
    Without a second signal (or with `mb` None or failing) the answer is (None, "possible match: NAME (confirm)"): the
    caller carries on as if the artist were new and shows the warning. Nothing is written here; the caller links the
    identity (`link_identity`) onto the artist it uses, which gives a ledger artist its mbid."""
    mbid = info.get("mbid")
    if mbid:
        rows = conn.execute("SELECT * FROM artist WHERE mbid = ?", (mbid,)).fetchall()
        if rows:
            if len(rows) == 1:
                return rows[0], None
            rows.sort(key=lambda r: (r["tidal_id"] is None, -_files(conn, r["id"]), r["id"]))
            best = rows[0]
            tied = len(rows) > 1 and (rows[1]["tidal_id"] is None) == (best["tidal_id"] is None) \
                and _files(conn, rows[1]["id"]) == _files(conn, best["id"])
            return (None, None) if tied else (best, None)
    found: dict[int, sqlite3.Row] = {}
    for name in _names(info, hints=False):
        keys = sorted(_keys(name))
        base = norm_artist(name)
        if is_various(name) or len(base) < 2:
            continue
        marks = ",".join("?" * len(keys))
        compact, cjk = "".join(base.split()), bool(_CJK.search(base))  # (spaceless comparison only for a CJK name)
        for r in conn.execute(
                f"SELECT * FROM artist WHERE norm_name IN ({marks}) OR (? AND replace(norm_name, ' ', '') = ?) UNION "
                f"SELECT a.* FROM artist_alias al JOIN artist a ON a.id = al.artist_id "
                f"WHERE al.alias_norm IN ({marks}) OR (? AND replace(al.alias_norm, ' ', '') = ?)",
                (*keys, cjk, compact, *keys, cjk, compact)):
            found[r["id"]] = r
    if len(found) != 1:
        return None, None
    row = next(iter(found.values()))
    if row["mbid"] and mbid and row["mbid"] != mbid:
        return None, None
    if _shares_album(conn, row["id"], album_title):
        return row, None
    if mb is not None and mbid and not row["mbid"]:
        try:
            other = mb_identify(conn, mb, row["name"])
        except Exception:
            other = None
        if other is not None and other["mbid"] == mbid:
            return row, None
    return None, f"possible match: {row['name']} (confirm)"


def find_existing(conn: sqlite3.Connection, info: dict, album_title: str | None = None, mb=None):
    """The ledger artist `info` is, or None (see `match_existing`, which also says why a name match was not used)."""
    return match_existing(conn, info, album_title, mb)[0]


_COLLAB = re.compile(r"\s(?:&|\+|and|feat\.?|featuring|with|vs\.?|x)\s|,", re.I)


def weak_alias(alias: str, artist_name: str) -> str | None:
    """Why MusicBrainz's `alias` is not safe to store as a name of `artist_name` (None when it is fine). An alias is matched
    against every tag, search and later album, so it must be the artist's own name: a collaboration credit ("Neil Young &
    Friends", "Kendrick Lamar, SZA") is a different credit, and one word of a longer name ("Miller", "Maiden", "Floyd")
    is what other artists are called too."""
    if _COLLAB.search(alias) and not _COLLAB.search(artist_name):
        return "a collaboration credit"
    words, own = norm_artist(alias).split(), set(norm_artist(artist_name).split())
    if len(words) == 1 and len(own) > 1 and words[0] in own:
        return "one word of the name"
    return None


def link_identity(conn: sqlite3.Connection, artist_id: int, info: dict, dry: bool = False,
                  skip_aliases: frozenset[str] = frozenset()) -> dict:
    """Record the identity on the artist: its mbid when it has none, and each MusicBrainz name as an artist_alias (through
    catalog/alias.py, which also points files tagged with it at this artist). A name whose norm already belongs to a
    DIFFERENT artist (its name, or its alias) is not taken: it is returned in `collisions`, a sign of a possible duplicate.
    MusicBrainz's "Search hint" entries (word-order variants and the like) are never taken: they are not names, and an alias
    also points every file tagged with it at this artist, so a hint would pull in someone else's files.
    Idempotent: a second call writes nothing. {mbid_set, aliases (added), collisions, taken (files that carry an added alias
    and belong to another artist now: they move to this one), skipped [(alias, why)]}. A name `weak_alias` refuses, or whose
    norm is in `skip_aliases` (the owner's say-so), is not taken. `dry=True` answers the same without writing anything."""
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    out = {"mbid_set": False, "aliases": [], "collisions": [], "taken": 0, "skipped": []}
    if info.get("mbid") and not row["mbid"]:
        if not dry:
            conn.execute("UPDATE artist SET mbid = ? WHERE id = ?", (info["mbid"], artist_id))
        out["mbid_set"] = True
    for name in _names(info, hints=False):
        n = norm_artist(name)
        if n == row["norm_name"] or is_various(name) or len(n) < 2:
            continue
        if why := weak_alias(name, row["name"]) or ("left out on request" if n in skip_aliases else None):
            out["skipped"].append((name, why))
            continue
        owner = conn.execute("SELECT artist_id FROM artist_alias WHERE alias_norm = ?", (n,)).fetchone()
        if owner is not None:
            if owner["artist_id"] != artist_id:
                out["collisions"].append(name)
            continue
        if conn.execute("SELECT 1 FROM artist WHERE norm_name = ? AND id != ?", (n, artist_id)).fetchone():
            out["collisions"].append(name)
            continue
        out["taken"] += sum(1 for f in conn.execute(
            "SELECT artist_id, tag_albumartist, tag_artist FROM file WHERE artist_id IS NOT ?", (artist_id,))
            if alias_mod._tag_norm(f["tag_albumartist"], f["tag_artist"]) == n)
        if dry or "error" not in alias_mod.add_alias(conn, name, row["name"], "MusicBrainz alias"):
            out["aliases"].append(name)
    return out


def canonical_name(existing, info: dict | None, fallback: str) -> str:
    """The name the artist is filed under: the ledger artist's own, else MusicBrainz's Latin name, else its name, else
    `fallback` (the catalogue's spelling). A Latin `fallback` is kept over a MusicBrainz name that is not Latin script: the
    library should not turn "Yamashita Tatsuro" into 山下達郎."""
    if existing is not None:
        return existing["name"]
    info = info or {}
    if info.get("latin_name"):
        return info["latin_name"]
    if info.get("name") and not (_is_latin(fallback) and not _is_latin(info["name"])):
        return info["name"]
    return fallback


def find_duplicates(conn: sqlite3.Connection) -> list[dict]:
    """Groups of ledger artists that are probably one, [{artists: [{id, name, mbid}], reasons: [...]}]: they share an mbid,
    one's name or alias is another's name, or they are equal once spaces are removed from a CJK name (鈴木弘 / 鈴木 弘).
    Pure local; nothing is changed."""
    rows = {r["id"]: r for r in conn.execute("SELECT id, name, norm_name, mbid FROM artist")}
    owners: dict[tuple, set[int]] = {}  # (kind, key) -> artists that have it

    def add(kind, key, aid):
        owners.setdefault((kind, key), set()).add(aid)
    for r in rows.values():
        if r["mbid"]:
            add("the same MusicBrainz id", r["mbid"], r["id"])
        for k in _keys(r["name"]) | {r["norm_name"]}:
            add("the same name", k, r["id"])
    for al in conn.execute("SELECT alias_norm, artist_id FROM artist_alias"):
        if al["artist_id"] in rows:
            for k in _keys(al["alias_norm"]) | {al["alias_norm"]}:
                add("the same name", k, al["artist_id"])
    parent = {i: i for i in rows}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    reasons: dict[int, list[str]] = {}
    for (kind, key), ids in sorted(owners.items()):
        if len(ids) > 1:
            first, *rest = sorted(ids)
            for i in rest:
                parent[root(i)] = root(first)
            reasons.setdefault(first, []).append(f"{kind}: {key}")
    groups: dict[int, list[int]] = {}
    for i in rows:
        groups.setdefault(root(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) > 1:
            why = sorted({t for m in members for t in reasons.get(m, [])})
            out.append({"artists": [{"id": m, "name": rows[m]["name"], "mbid": rows[m]["mbid"]} for m in sorted(members)],
                        "reasons": why})
    return sorted(out, key=lambda g: g["artists"][0]["id"])
