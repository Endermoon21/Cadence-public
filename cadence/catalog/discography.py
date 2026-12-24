"""An artist's discography from three providers: Tidal, MusicBrainz and YouTube Music (phase 3 of the Add rework).

Tidal is still where the files and track ids come from (`catalog.sync`). MusicBrainz and YouTube Music fill in what Tidal
is missing. Here's how:

1. Pin the artist on each provider (`pin`). If the ledger already has an id, it wins. Otherwise it's an exact-name search.
   One hit is taken, unless the ledger has Tidal albums and that hit shares none of them. Several hits are told apart by
   how many base album titles each shares with Tidal (at least MIN_OVERLAP, and more than the runner-up). Anything else is
   left "ambiguous" with its candidates, for you to choose.
2. Read the listings: MusicBrainz's official releases folded into release groups (with barcodes and track counts), and
   YouTube Music's albums, EPs and singles. Release groups whose secondary types are interviews, spoken word, audio books
   or audio drama are left out.
3. Merge (`merge`, pure). A listing joins a release the ledger already has if one of these matches, in this order:
     barcode   one of its barcodes is the release's Tidal UPC (leading zeros ignored).
     year      the same base title (split_title, so "(Deluxe Edition)" and remaster tags don't split an album), a
               matching type (album ~ compilation, EP ~ single), first-release years within YEAR_SLACK when both are
               known, and for an album, track counts within TRACK_SLACK when both are known.
     title     the same base title, the very same type, track counts within TRACK_SLACK, and exactly one such release
               (this covers a reissue dated years after the original, like a Tidal remaster carrying its reissue date).
   Whatever joins nothing becomes a new release. Each MusicBrainz group makes one. A YouTube Music album joins one of
   those (or another YouTube Music album) under the "year" rule, or else makes its own. A new release has no tracks and
   no Tidal id yet (`available = 0`). Its tracklist gets read when it's needed.
4. Write (`apply`): release_source rows (one per provider id), new releases, release.secondary_types, the artist's mbid /
   ytm_channel_id if they were empty, and one artist_source row per provider. It never deletes anything.
5. After a later Tidal sync (`fold_into_tidal`), Tidal might now list a release that was made here from MusicBrainz /
   YouTube Music alone. That release hands its provider rows to Tidal's and is hidden, so you don't see the album twice.

A dry run (`plan_artist` without `apply`) writes nothing at all. The clients are built without the ledger, so not even
their response cache gets written, and the ledger can be opened read-only. Provider text is untrusted and is only ever
stored as data or printed.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from cadence.catalog.groups import regroup_artist
from cadence.catalog.sync import _safe_message, is_own
from cadence.identity.normalize import norm_artist, norm_title, remaster_year, split_title
from cadence.ledger.db import log_event
from cadence.sources import base as dto

PROVIDERS = ("tidal", "mb", "ytm")
LABEL = {"tidal": "Tidal", "mb": "MusicBrainz", "ytm": "YouTube Music"}
SKIP_SECONDARY = {"interview", "spoken word", "audiobook", "audio drama"}
KEEP_NEW = {"album", "ep", "single"}  # a release only a provider knows is added only as one of these; joins to releases we have are not filtered
YEAR_SLACK = 1
TRACK_SLACK = 2
MIN_OVERLAP = 2
MAX_CANDIDATES = 4
_FAMILY = {"album": "album", "compilation": "album", "ep": "ep", "single": "ep", "other": "other"}
_MB_TYPES = {"album": "album", "ep": "ep", "single": "single"}
_YTM_TYPES = {"album": "album", "ep": "ep", "single": "single"}


def base_title(title: str) -> str:
    return split_title(title or "", None, release=True).base


def variant_of(title: str) -> str | None:
    """The kind of version a title names ("remix", "live", "rough mix"...), which `base_title` leaves out. Remaster, deluxe,
    edition and feat. are not versions: those releases are the same album."""
    return split_title(title or "", None, release=True).variant


def variants_agree(a: str | None, b: str | None) -> bool:
    """Two releases may be one only if neither is a different version of the other: both plain, or both versions of the same
    kind (one's words all appear in the other's: "live" and "live at the forum"). A remix is never its original."""
    if a is None or b is None:
        return a is None and b is None
    return set(a.split()) <= set(b.split()) or set(b.split()) <= set(a.split())


def _year(date) -> int | None:
    s = str(date or "")[:4]
    return int(s) if len(s) == 4 and s.isdigit() else None


def _code(barcode) -> str:
    """A barcode as digits without leading zeros, so a 12-digit UPC and its 13-digit EAN are equal."""
    return "".join(ch for ch in str(barcode or "") if ch.isdigit()).lstrip("0")


@dataclass(frozen=True)
class Listing:
    """One release as a provider lists it."""
    provider: str  # 'mb' | 'ytm'
    ref: str  # release-group mbid | YouTube Music browseId
    title: str
    type: str  # album | ep | single | compilation | other
    date: str | None = None
    tracks: int | None = None
    barcodes: tuple[str, ...] = ()
    secondary: tuple[str, ...] = ()

    @property
    def base(self) -> str:
        return base_title(self.title)

    @property
    def variant(self) -> str | None:
        return variant_of(self.title)

    @property
    def year(self) -> int | None:
        return _year(self.date)


@dataclass
class Have:
    """A release the ledger has for the artist, or (dry run) one the Tidal sync would add."""
    id: int | None
    title: str
    type: str
    date: str | None = None
    tracks: int | None = None
    upc: str | None = None
    role: str = "own"
    hidden: bool = False
    refs: set = field(default_factory=set)  # {(provider, provider_ref)}

    @property
    def base(self) -> str:
        return base_title(self.title)

    @property
    def variant(self) -> str | None:
        return variant_of(self.title)

    @property
    def year(self) -> int | None:
        return _year(self.date)


def mb_listing(g: dict) -> tuple[Listing | None, str | None]:
    """(Listing, None) for a MusicBrainz release group, or (None, why it is left out)."""
    secondary = tuple(str(s) for s in g.get("secondary_types") or [])
    skip = [s for s in secondary if s.casefold() in SKIP_SECONDARY]
    if skip:
        return None, skip[0]
    kind = _MB_TYPES.get(str(g.get("primary_type") or "").casefold(), "other")
    if kind == "album" and any(s.casefold() == "compilation" for s in secondary):
        kind = "compilation"
    counts = Counter(n for n in g.get("track_counts") or [] if isinstance(n, int) and n > 0)
    tracks = min(counts, key=lambda n: (-counts[n], n)) if counts else None   # the most common count, smallest on a tie
    return Listing("mb", g["mbid"], g["title"], kind, g.get("first_release_date") or None, tracks,
                   tuple(c for c in (_code(b) for b in g.get("barcodes") or []) if c), secondary), None


def ytm_listing(a: dict) -> Listing:
    return Listing("ytm", a["browseId"], a["title"], _YTM_TYPES.get(str(a.get("type") or "").casefold(), "album"),
                   a.get("year") or None)


# ---- merge ------------------------------------------------------------------------------------------------------

def _tracks_close(kind: str, a: int | None, b: int | None, always: bool = False) -> bool:
    if a is None or b is None or not (always or kind == "album"):
        return True
    return abs(a - b) <= TRACK_SLACK


def _families_agree(a, b) -> bool:
    """The same family, or an album and an EP (Tidal files an EP as an album where YouTube Music calls it an EP). A single
    or a compilation never bridges: a single and its parent album share a title and a year."""
    if _FAMILY.get(a.type) == _FAMILY.get(b.type):
        return True
    return {a.type, b.type} == {"album", "ep"}


def same_album(a, b) -> bool:
    """The "year" rule between two releases (Listing or Have)."""
    if not a.base or a.base != b.base or not variants_agree(a.variant, b.variant) or not _families_agree(a, b):
        return False
    ya, yb = a.year, b.year
    if ya is not None and yb is not None and abs(ya - yb) > YEAR_SLACK:
        return False
    same_family = _FAMILY.get(a.type) == _FAMILY.get(b.type)
    return _tracks_close(_FAMILY.get(a.type, ""), a.tracks, b.tracks, always=not same_family)


def _reissue_ok(a, b) -> bool:
    """May two releases of the same title but years apart be one release? Only when a title says it is a reissue (remaster,
    deluxe, edition), and when it names the year of the reissue, that year is the other release's (or its own)."""
    for x, y in ((a, b), (b, a)):
        flags = split_title(x.title or "", None, release=True).flags - {"feat"}
        if not flags:
            continue
        named = remaster_year(x.title or "")
        if named is None or any(yr is not None and abs(named - yr) <= YEAR_SLACK for yr in (x.year, y.year)):
            return True
    return False


def match(listing: Listing, haves: list[Have]) -> tuple[Have, str] | None:
    """The release a listing belongs to, and by which rule (barcode | year | title); None when it is new."""
    codes = {c for c in (_code(b) for b in listing.barcodes) if c}
    if codes:
        for h in haves:
            if h.upc and _code(h.upc) in codes:
                return h, "barcode"
    close = [h for h in haves if same_album(listing, h)]
    if close:
        def rank(h: Have):
            years = abs(listing.year - h.year) if listing.year is not None and h.year is not None else 9
            tracks = abs(listing.tracks - h.tracks) if listing.tracks is not None and h.tracks is not None else 99
            return (h.role != "own", h.type != listing.type, years, tracks, h.id or 0)
        return min(close, key=rank), "year"
    same = [h for h in haves if h.base and h.base == listing.base and h.type == listing.type
            and variants_agree(h.variant, listing.variant) and _reissue_ok(h, listing)
            and _tracks_close(h.type, listing.tracks, h.tracks, always=True)]
    if len(same) == 1:
        return same[0], "title"
    return None


@dataclass
class Merge:
    known: list = field(default_factory=list)  # [(Listing, Have)] already linked to that release
    attach: list = field(default_factory=list)  # [(Listing, Have, rule)]
    new: list = field(default_factory=list)  # [[Listing, ...]] one new release each, the first one leads
    left_out: list = field(default_factory=list)  # [Listing] new, but not an album, EP or single


def merge(haves: list[Have], listings: list[Listing]) -> Merge:
    """Where each listing goes. MusicBrainz listings are placed before YouTube Music ones, so a new release takes
    MusicBrainz's title and date when both know it."""
    out = Merge()
    linked = {ref: h for h in haves for ref in h.refs}
    pending: list[Listing] = []
    for li in sorted(listings, key=lambda x: x.provider != "mb"):
        if (li.provider, li.ref) in linked:
            out.known.append((li, linked[(li.provider, li.ref)]))
            continue
        m = match(li, haves)
        if m is None:
            pending.append(li)
        else:
            out.attach.append((li, *m))
    for li in pending:
        if li.type not in KEEP_NEW:
            out.left_out.append(li)
            continue
        for group in out.new:
            lead = group[0]
            if not (li.provider == "mb" and lead.provider == "mb") and same_album(lead, li):
                group.append(li)
                break
        else:
            out.new.append([li])
    return out


# ---- pinning ----------------------------------------------------------------------------------------------------

@dataclass
class Pin:
    provider: str
    state: str  # ok | ambiguous | none | error | off
    id: str | None = None
    how: str | None = None  # ledger | given | search | overlap
    name: str | None = None
    candidates: list = field(default_factory=list)  # [{id, name, detail, overlap}]
    error: str | None = None
    listing: list = field(default_factory=list)  # raw provider entries of the pinned artist
    overlap: int | None = None


def pin(provider: str, name: str, stored: str | None, search: Callable[[str], list[dict]],
        listing: Callable[[str], list[dict]], titles: Callable[[dict], str], tidal_bases: set[str],
        given: str | None = None, off: bool = False) -> Pin:
    """Pin an artist on one provider and read its listing. `search(name)` -> [{id, name, detail}], `listing(id)` ->
    raw entries, `titles(entry)` -> the entry's title."""
    if off and not given:
        return Pin(provider, "off")
    try:
        if given or stored:
            ident = given or stored
            raw = listing(ident)
            return Pin(provider, "ok", ident, "given" if given else "ledger", listing=raw,
                       overlap=len({base_title(titles(e)) for e in raw} & tidal_bases))
        want = norm_artist(name)
        exact = [c for c in search(name) if norm_artist(c.get("name") or "") == want][:MAX_CANDIDATES]
        if not exact:
            return Pin(provider, "none")
        scored = []
        for c in exact:
            raw = listing(c["id"])
            scored.append((len({base_title(titles(e)) for e in raw} & tidal_bases), c, raw))
        scored.sort(key=lambda s: -s[0])
        cands = [{"id": c["id"], "name": c.get("name"), "detail": c.get("detail") or "", "overlap": n}
                 for n, c, _ in scored]
        best_n, best, raw = scored[0]
        if len(scored) == 1:
            if best_n == 0 and len(tidal_bases) >= MIN_OVERLAP and raw:
                return Pin(provider, "ambiguous", candidates=cands)       # one namesake that shares no album with Tidal
            return Pin(provider, "ok", best["id"], "search", best.get("name"), listing=raw, overlap=best_n)
        if best_n >= MIN_OVERLAP and best_n > scored[1][0]:
            return Pin(provider, "ok", best["id"], "overlap", best.get("name"), cands, listing=raw, overlap=best_n)
        return Pin(provider, "ambiguous", candidates=cands)
    except Exception as exc:  # one provider failing never stops the others
        return Pin(provider, "error", error=f"{type(exc).__name__}: {_safe_message(exc)}")


def mb_pin(mb, row, tidal_bases: set[str], given: str | None = None, off: bool = False) -> Pin:
    def search(name):
        return [{"id": a["mbid"], "name": a["name"], "detail": a.get("disambiguation") or ""}
                for a in mb.search_artists(name)]
    return pin("mb", row["name"], row["mbid"], search, mb.artist_discography, lambda g: g.get("title") or "",
               tidal_bases, given, off)


def ytm_pin(ytm, row, tidal_bases: set[str], given: str | None = None, off: bool = False) -> Pin:
    def search(name):
        return [{"id": a["channelId"], "name": a["name"], "detail": ""} for a in ytm.search_artists(name)]
    return pin("ytm", row["name"], row["ytm_channel_id"], search, ytm.artist_albums, lambda a: a.get("title") or "",
               tidal_bases, given, off)


# ---- one artist -------------------------------------------------------------------------------------------------

def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _has_column(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def ledger_haves(conn: sqlite3.Connection, artist_id: int) -> list[Have]:
    haves = {r["id"]: Have(r["id"], r["title"], r["type"], r["release_date"], r["num_tracks"], r["upc"], r["role"],
                           r["hidden_reason"] is not None)
             for r in conn.execute("SELECT * FROM release WHERE artist_id = ? ORDER BY id", (artist_id,))}
    for s in conn.execute("SELECT s.release_id, s.provider, s.provider_ref FROM release_source s JOIN release r "
                          "ON r.id = s.release_id WHERE r.artist_id = ?", (artist_id,)):
        haves[s["release_id"]].refs.add((s["provider"], s["provider_ref"]))
    return list(haves.values())


def stored_sources(conn: sqlite3.Connection, artist_id: int) -> dict[str, dict]:
    if not _has_table(conn, "artist_source"):
        return {}
    return {r["provider"]: dict(r) for r in conn.execute("SELECT * FROM artist_source WHERE artist_id = ?", (artist_id,))}


def cached_tidal_listing(conn: sqlite3.Connection, tidal_id: int) -> list[dto.ReleaseDTO] | None:
    """The Tidal listing the last sync cached, whatever its age (the dry run never calls Tidal)."""
    row = conn.execute("SELECT body FROM catalog_cache WHERE key = ?", (f"tidal:releases:{tidal_id}",)).fetchone()
    return dto.from_json(row[0]) if row else None


@dataclass
class ArtistPlan:
    artist_id: int
    name: str
    tidal: dict
    pins: dict[str, Pin]
    skipped: list  # [(title, reason)]
    merge: Merge
    listed: dict[str, int]


def plan_artist(conn: sqlite3.Connection, row, mb=None, ytm=None, *, given: dict | None = None,
                tidal_preview: bool = True) -> ArtistPlan:
    """What a three-provider sync would do for one artist, against the ledger as it is now. Reads only.
    `tidal_preview`: also count (from the cached Tidal listing) the joint albums the collaboration rule would add."""
    given = given or {}
    haves = ledger_haves(conn, row["id"])
    tidal: dict = {"state": "none", "own": 0, "collabs": [], "unsynced": []}
    tid = row["tidal_id"] if row["tidal_match"] in ("auto", "manual") else None
    if tid is not None:
        tidal["state"] = "ok"
        if tidal_preview:
            cached = cached_tidal_listing(conn, tid)
            if cached is None:
                tidal["note"] = "no cached Tidal listing; the collaboration preview is skipped"
            else:
                by_ref = {ref: h for h in haves for p, ref in h.refs if p == "tidal"}
                for r in cached:
                    if not is_own(r, tid, True):
                        continue
                    h = by_ref.get(str(r.tidal_id))
                    if h is not None and h.role == "own":
                        continue
                    if not is_own(r, tid, False):
                        tidal["collabs"].append(r)       # own only under the collaboration rule
                    else:
                        tidal["unsynced"].append(r)      # own already, but the last sync has not written it
                    if h is not None:
                        h.role = "own"
                    else:
                        haves.append(Have(None, r.title, r.type, r.release_date, r.num_tracks, r.upc,
                                          refs={("tidal", str(r.tidal_id))}))
    elif row["tidal_match"] == "ambiguous":
        tidal["state"] = "ambiguous"
    tidal["own"] = sum(1 for h in haves if h.role == "own" and any(p == "tidal" for p, _ in h.refs))
    tidal_bases = {h.base for h in haves if h.role == "own" and not h.hidden and h.base
                   and any(p == "tidal" for p, _ in h.refs)}

    stored = stored_sources(conn, row["id"])
    pins: dict[str, Pin] = {}
    if mb is not None:
        pins["mb"] = mb_pin(mb, row, tidal_bases, given.get("mb"), stored.get("mb", {}).get("state") == "off")
    if ytm is not None:
        pins["ytm"] = ytm_pin(ytm, row, tidal_bases, given.get("ytm"), stored.get("ytm", {}).get("state") == "off")

    listings, skipped, listed = [], [], {}
    if "mb" in pins and pins["mb"].state == "ok":
        listed["mb"] = len(pins["mb"].listing)
        for g in pins["mb"].listing:
            li, why = mb_listing(g)
            if li is None:
                skipped.append((g.get("title") or "", why))
            else:
                listings.append(li)
    if "ytm" in pins and pins["ytm"].state == "ok":
        listed["ytm"] = len(pins["ytm"].listing)
        listings += [ytm_listing(a) for a in pins["ytm"].listing]
    return ArtistPlan(row["id"], row["name"], tidal, pins, skipped, merge(haves, listings), listed)


def lanes_of(plan: ArtistPlan) -> dict:
    """The three providers' outcome of a plan, for a progress card: {provider: {state, count, error}}."""
    out = {"tidal": {"state": plan.tidal.get("state", "ok"), "count": plan.tidal.get("own")}}
    for p in ("mb", "ytm"):
        pin_ = plan.pins.get(p)
        out[p] = ({"state": "off", "count": None, "error": None} if pin_ is None else
                  {"state": pin_.state, "count": plan.listed.get(p), "error": pin_.error})
    return out


def sync_three(conn: sqlite3.Connection, artist_id: int, mb, ytm, *, attempts: int = 3, wait: float = 8.0,
               sleep: Callable[[float], None] | None = None, on_lane: Callable[[str, str], None] | None = None) -> dict:
    """The MusicBrainz and YouTube Music half of adding an artist (Tidal has been synced already): plan against the ledger,
    write it. MusicBrainz sheds load for everyone, so a lane that errors is asked again (the answers it did give are cached,
    so a retry costs little), up to `attempts` times; a lane that still fails does not stop the artist being added, and it
    is recorded as 'error'. Returns {"lanes": ..., "merge": {joined, new, left_out}, "stats": apply's counts}."""
    import time as _time
    sleep = sleep or _time.sleep
    row = conn.execute("SELECT * FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None:
        raise ValueError("no such artist")
    for p in ("mb", "ytm"):
        if on_lane:
            on_lane(p, "running")
    plan = None
    for attempt in range(max(1, attempts)):
        plan = plan_artist(conn, row, mb, ytm, tidal_preview=False)
        failed = [p for p in ("mb", "ytm") if p in plan.pins and plan.pins[p].state == "error"]
        if not failed or attempt == attempts - 1:
            break
        sleep(wait)
    stats = apply(conn, plan)
    lanes = lanes_of(plan)
    m = plan.merge
    return {"lanes": lanes, "stats": stats,
            "merge": {"joined": len(m.attach) + len(m.known), "new": len(m.new), "left_out": len(m.left_out)}}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _source(conn, artist_id: int, provider: str, state: str, ext=None, how=None, count=None, cands=None,
            error=None) -> None:
    conn.execute(
        "INSERT INTO artist_source(artist_id, provider, external_id, state, how, release_count, candidates, error, "
        "synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(artist_id, provider) DO UPDATE SET "
        "external_id = excluded.external_id, state = excluded.state, how = excluded.how, "
        "release_count = excluded.release_count, candidates = excluded.candidates, error = excluded.error, "
        "synced_at = excluded.synced_at",
        (artist_id, provider, None if ext is None else str(ext), state, how, count,
         json.dumps(cands) if cands else None, error, _now()))


def record_tidal(conn: sqlite3.Connection, row, state: str, count: int | None = None, error: str | None = None) -> None:
    """The Tidal lane's artist_source row (the caller commits)."""
    _source(conn, row["id"], "tidal", state, row["tidal_id"], "ledger" if row["tidal_id"] else None, count,
            error=error)


def apply(conn: sqlite3.Connection, plan: ArtistPlan) -> dict:
    """Write a plan made against the ledger as it is now (after any Tidal sync). One commit; nothing is deleted."""
    if any(h.id is None for _, h, _ in plan.merge.attach) or any(h.id is None for _, h in plan.merge.known):
        raise ValueError("this plan previews Tidal releases that are not in the ledger; sync Tidal first")
    aid = plan.artist_id
    stats = {"attached": 0, "created": 0, "sources": 0}
    for p in ("mb", "ytm"):
        pin_ = plan.pins.get(p)
        if pin_ is None:
            continue
        _source(conn, aid, p, pin_.state, pin_.id, pin_.how, plan.listed.get(p), pin_.candidates or None, pin_.error)
        if pin_.state == "ok" and pin_.id:
            col = "mbid" if p == "mb" else "ytm_channel_id"
            conn.execute(f"UPDATE artist SET {col} = ? WHERE id = ? AND ({col} IS NULL OR {col} = '')", (pin_.id, aid))

    def link(rid: int, li: Listing) -> None:
        stats["sources"] += conn.execute(
            "INSERT OR IGNORE INTO release_source(release_id, provider, provider_ref) VALUES (?, ?, ?)",
            (rid, li.provider, li.ref)).rowcount
        if li.provider == "mb" and li.secondary:
            conn.execute("UPDATE release SET secondary_types = ? WHERE id = ? AND secondary_types IS NULL",
                         (json.dumps(list(li.secondary)), rid))

    for li, h, _rule in plan.merge.attach:
        link(h.id, li)
        stats["attached"] += 1
    for li, h in plan.merge.known:
        conn.execute("UPDATE release_source SET seen_at = datetime('now') WHERE provider = ? AND provider_ref = ?",
                     (li.provider, li.ref))
    for group in plan.merge.new:
        lead = group[0]
        mb = next((li for li in group if li.provider == "mb"), None)
        date = (mb or lead).date
        tracks = next((li.tracks for li in group if li.tracks), None)
        rid = conn.execute(
            "INSERT INTO release(artist_id, role, title, norm_title, version, type, release_date, num_tracks, available, "
            "secondary_types) VALUES (?, 'own', ?, ?, NULL, ?, ?, ?, 0, ?)",
            (aid, lead.title, norm_title(lead.title), lead.type, date, tracks,
             json.dumps(list(mb.secondary)) if mb and mb.secondary else None)).lastrowid
        for li in group:
            link(rid, li)
        stats["created"] += 1
    regroup_artist(conn, aid)
    lanes = ", ".join(f"{LABEL[p]} {plan.pins[p].state}" for p in plan.pins)
    log_event(conn, "catalog.discography", plan.name,
              f"Discography of '{plan.name}' from {lanes}: {stats['attached']} listing(s) joined known releases, "
              f"{stats['created']} new release(s)", stats)
    conn.commit()
    return stats


FOLDED = "folded_into_tidal"
TYPE_FILTERED = "type_filtered"


def unwanted_releases(conn: sqlite3.Connection, artist_id: int) -> list[sqlite3.Row]:
    """Releases an unfiltered three-provider sync added that the type filter would not have: an own, visible release that
    is a compilation or "other", that only MusicBrainz and/or YouTube Music know (no Tidal source), with no tracks and not
    available. Anything with a track or a file behind it, or that Tidal lists, is never touched."""
    return conn.execute(
        "SELECT r.id, r.title, r.type, r.release_date FROM release r WHERE r.artist_id = ? AND r.role = 'own' "
        "AND r.hidden_reason IS NULL AND r.type IN ('compilation', 'other') AND COALESCE(r.available, 0) = 0 "
        "AND EXISTS (SELECT 1 FROM release_source s WHERE s.release_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM release_source s WHERE s.release_id = r.id AND s.provider NOT IN ('mb', 'ytm')) "
        "AND NOT EXISTS (SELECT 1 FROM track t WHERE t.release_id = r.id) "
        "ORDER BY r.release_date, r.title", (artist_id,)).fetchall()


def hide_unwanted(conn: sqlite3.Connection, artist_id: int) -> int:
    """Hide (never delete) what `unwanted_releases` finds, with hidden_reason 'type_filtered'; the caller commits."""
    ids = [r["id"] for r in unwanted_releases(conn, artist_id)]
    for rid in ids:
        conn.execute("UPDATE release SET hidden_reason = ?, updated_at = datetime('now') WHERE id = ?",
                     (TYPE_FILTERED, rid))
    return len(ids)


def unhide_filtered(conn: sqlite3.Connection, artist_id: int) -> int:
    """Undo `hide_unwanted`: show again what it hid for this artist; the caller commits."""
    return conn.execute("UPDATE release SET hidden_reason = NULL, updated_at = datetime('now') "
                        "WHERE artist_id = ? AND hidden_reason = ?", (artist_id, TYPE_FILTERED)).rowcount


def fold_into_tidal(conn: sqlite3.Connection, artist_id: int) -> int:
    """After a Tidal sync: a release this module created from MusicBrainz / YouTube Music alone (no Tidal source, no
    tracks yet) that Tidal now lists too is folded into Tidal's release. Its provider rows move over and it is hidden
    (hidden_reason 'folded_into_tidal'), never deleted. Returns how many were folded; the caller commits."""
    haves = ledger_haves(conn, artist_id)
    tidal = [h for h in haves if any(p == "tidal" for p, _ in h.refs) and not h.hidden]
    n = 0
    for h in haves:
        if h.hidden or not h.refs or any(p == "tidal" for p, _ in h.refs):
            continue
        if conn.execute("SELECT 1 FROM track WHERE release_id = ? LIMIT 1", (h.id,)).fetchone():
            continue
        probe = Listing("mb", "", h.title, h.type, h.date, h.tracks)
        m = match(probe, tidal)
        if m is None:
            continue
        target = m[0]
        conn.execute("UPDATE release_source SET release_id = ? WHERE release_id = ?", (target.id, h.id))
        conn.execute("UPDATE release SET secondary_types = (SELECT secondary_types FROM release WHERE id = ?) "
                     "WHERE id = ? AND secondary_types IS NULL", (h.id, target.id))
        conn.execute("UPDATE release SET hidden_reason = ?, updated_at = datetime('now') WHERE id = ?", (FOLDED, h.id))
        target.refs |= h.refs
        n += 1
    return n


# ---- report -----------------------------------------------------------------------------------------------------

_RULE = {"barcode": "same barcode", "year": "same title and year", "title": "same title, other year"}


def _when(x) -> str:
    return str(x.year) if x.year else "no year"


def report_lines(plan: ArtistPlan, detail: bool = True) -> list[str]:
    out = [f"## {plan.name}", ""]
    t = plan.tidal
    line = f"- Tidal: {t['state']}, {t['own']} own release(s)"
    if t["collabs"]:
        line += f"; the collaboration rule adds {len(t['collabs'])} joint release(s)"
    if t["unsynced"]:
        line += f"; {len(t['unsynced'])} more in Tidal's listing that the next sync adds"
    out.append(line + (f" ({t['note']})" if t.get("note") else ""))
    for p in ("mb", "ytm"):
        pin_ = plan.pins.get(p)
        if pin_ is None:
            continue
        if pin_.state == "ok":
            s = f"- {LABEL[p]}: pinned {pin_.id} ({pin_.how}"
            s += f", shares {pin_.overlap} album title(s) with Tidal)" if pin_.overlap is not None else ")"
            s += f", {plan.listed.get(p, 0)} listed"
        elif pin_.state == "ambiguous":
            s = f"- {LABEL[p]}: ambiguous, choose one: " + "; ".join(
                f"{c['name']} {c['id']}" + (f" ({c['detail']})" if c.get("detail") else "") + f", shares {c['overlap']}"
                for c in pin_.candidates)
        elif pin_.state == "error":
            s = f"- {LABEL[p]}: failed, {pin_.error}"
        else:
            s = f"- {LABEL[p]}: {'no artist of that name' if pin_.state == 'none' else 'turned off'}"
        out.append(s)
    m = plan.merge
    rules = Counter(rule for _, _, rule in m.attach)
    out.append(f"- Joins known releases: {len(m.attach)}"
               + (" (" + ", ".join(f"{n} by {_RULE[r]}" for r, n in rules.items()) + ")" if rules else "")
               + f"; already linked: {len(m.known)}; new releases: {len(m.new)}"
               + (f"; left out: {len(plan.skipped)}" if plan.skipped else "")
               + (f"; left out by type: {len(m.left_out)} (" + ", ".join(
                   f"{n} {k}" for k, n in sorted(Counter(li.type for li in m.left_out).items())) + ")" if m.left_out else ""))
    if detail:
        for t_ in t["collabs"]:
            out.append(f"  * Tidal joint release: {t_.title} ({(t_.release_date or '')[:4] or 'no year'}, {t_.type})")
        for li, h, rule in sorted(m.attach, key=lambda x: (x[2], x[1].title.casefold())):
            out.append(f"  = {h.title} ({_when(h)}, {h.type}) <- {LABEL[li.provider]} \"{li.title}\" "
                       f"({_when(li)}, {li.type}{', ' + str(li.tracks) + ' tracks' if li.tracks else ''}) by {_RULE[rule]}")
        for group in sorted(m.new, key=lambda g: (g[0].date or "9999", g[0].title.casefold())):
            lead = group[0]
            extra = ", ".join(sorted({LABEL[li.provider] for li in group}))
            sec = f", {'/'.join(lead.secondary)}" if lead.secondary else ""
            out.append(f"  + {lead.title} ({_when(lead)}, {lead.type}{sec}) from {extra}")
        for title, why in plan.skipped:
            out.append(f"  - left out: {title} ({why})")
        for li in sorted(m.left_out, key=lambda x: (x.date or "9999", x.title.casefold())):
            out.append(f"  - left out: {li.title} ({_when(li)}, {li.type}; only albums, EPs and singles are added)")
    out.append("")
    return out
