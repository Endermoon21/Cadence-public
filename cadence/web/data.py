"""Read-only queries for the web UI. Every function takes an open connection and returns plain dicts, so the
templates never touch SQL. Nothing here writes to the ledger (the one write the UI makes, a card pick, goes
through cadence.card.picks from app.py)."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from cadence import report


def open_ro(path: str | Path) -> sqlite3.Connection | None:
    """Open the ledger read-only, or None when there is no ledger file yet (the UI shows the empty pond)."""
    p = Path(path).expanduser()
    if not p.is_file():
        return None
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _count(conn: sqlite3.Connection, sql: str, *args) -> int:
    try:
        return conn.execute(sql, args).fetchone()[0]
    except sqlite3.Error:
        return 0


def status(conn: sqlite3.Connection | None) -> dict:
    """The little status block in the rail. Unknown stays unknown: the UI never invents a state."""
    out = {"tidal": None, "vpn": None, "card": None}
    if conn is None:
        return out
    try:
        row = conn.execute("SELECT kind, message FROM event_log WHERE kind LIKE 'gate.%' ORDER BY id DESC LIMIT 1"
                           ).fetchone()
        if row:
            out["tidal"] = "cooling" if row["kind"] == "gate.pause" else "ok"
        card = conn.execute("SELECT label, CAST((julianday('now') - julianday(last_seen)) * 86400 AS INTEGER) AS seen_s "
                            "FROM card ORDER BY last_seen DESC LIMIT 1").fetchone()
        # Cadence cannot tell whether a card is plugged in, only when it last saw one, so that is what the rail says
        out["card"] = {"label": card["label"], "seen_s": card["seen_s"]} if card else None
    except sqlite3.Error:
        pass
    return out


# One koi per source, in the order they appear in the pond: (variant, ledger sources, resting depth)
_POND_KOI = (("kohaku", ("tidal", "legacy", "ytm"), 0.1), ("yamabuki", ("orpheus",), 0.5), ("kumonryu", ("soulseek",), 0.88))


def pond_state(conn: sqlite3.Connection | None) -> dict:
    """What the pond banner shows. Koi follow the ledger: one per source that holds files (bigger with its share), a gold
    showa while lossy files wait for you, and fry for files fetched this week (aged in weeks, so they grow up and leave).
    Without a ledger the pond is a single koi."""
    koi = [{"v": "kohaku", "z": 0.1, "size": 1.0}]
    out = {"ledger": False, "files": 0, "lossy": 0, "fry": [], "koi": koi, "label": "A koi pond with one koi, waiting for a ledger."}
    if conn is None:
        return out
    try:
        by = {r["source"]: r["n"] for r in conn.execute("SELECT source, COUNT(*) AS n FROM file GROUP BY source")}
        lossy = _count(conn, "SELECT COUNT(*) FROM file WHERE lossy = 1")
        ages = [r[0] for r in conn.execute(
            "SELECT (julianday('now') - julianday(seen_at)) / 7.0 FROM file WHERE source != 'legacy' "
            "AND seen_at >= datetime('now', '-7 days') ORDER BY seen_at DESC LIMIT 8")]
    except sqlite3.Error:
        return out
    total = sum(by.values())
    koi, names = [], []
    for v, sources, z in _POND_KOI:
        n = sum(by.get(s, 0) for s in sources)
        if n or (v == "kohaku" and not koi):
            koi.append({"v": v, "z": z, "size": round(0.8 + 0.35 * (n / total) ** 0.5, 2) if total else 1.0})
            names.append(f"{v} for {sources[0].capitalize() if v != 'kohaku' else 'Tidal'}")
    if lossy:
        koi.append({"v": "showa", "z": 0.25, "size": 1.0, "alert": 1})
        names.append("a gold showa because lossy files need you")
    fry = [round(max(0.0, min(1.0, a)), 2) for a in ages]
    out.update(ledger=True, files=total, lossy=lossy, fry=fry, koi=koi,
               label="A koi pond. " + "Koi: " + ", ".join(names) + "." + (f" {len(fry)} fry from this week's downloads." if fry else ""))
    return out


# ---- releases: the New feed, and the quality and ownership dots on covers -------------------------------------------
# Best owned quality per release, as a score: 1 lossy, 2 lossless, 3 hi-res (more than 16 bit or 48 kHz).
QUALITY = {1: ("lossy", "Lossy"), 2: ("lossless", "Lossless"), 3: ("hires", "Hi-res")}
_QSCORE = ("CASE WHEN f.lossy = 1 OR lower(COALESCE(f.codec, '')) IN ('aac', 'mp3', 'm4a', 'ogg', 'opus') THEN 1 "
           "WHEN COALESCE(f.bit_depth, 16) > 16 OR COALESCE(f.sample_rate, 44100) > 48000 THEN 3 ELSE 2 END")
_CID = "COALESCE({0}.canon_id, {0}.id)"
NEW_DAYS = 14


def _release_facts(conn: sqlite3.Connection, ids: list[int]) -> dict[int, dict]:
    """{release_id: {total, owned, q}} where owned counts recording clusters that have a file, and q is the best score.

    Looks up only the clusters on these releases, through the canon_id index: joining recordings on
    COALESCE(canon_id, id) instead made SQLite scan every recording per track (16 s for New releases on a 1,500-artist
    ledger)."""
    out = {i: {"total": 0, "owned": 0, "q": None} for i in ids}
    if not ids:
        return out
    on = [(r["rid"], r["cid"]) for r in conn.execute(
        f"SELECT DISTINCT t.release_id AS rid, {_CID.format('rec')} AS cid FROM track t "
        f"JOIN recording rec ON rec.id = t.recording_id WHERE t.release_id IN ({','.join('?' * len(ids))})", ids)]
    cids = sorted({c for _, c in on})
    best: dict[int, int] = {}                        # cluster -> best quality score of any file in it
    for i in range(0, len(cids), 500):
        chunk = cids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        # a cluster's members: recordings that point at it, and the canonical recording itself when it points nowhere
        for r in conn.execute(
                f"SELECT {_CID.format('r2')} AS cid, MAX({_QSCORE}) AS q FROM recording r2 JOIN file f ON f.recording_id = r2.id "
                f"WHERE r2.canon_id IN ({marks}) OR (r2.id IN ({marks}) AND r2.canon_id IS NULL) GROUP BY 1", chunk + chunk):
            best[r["cid"]] = r["q"]
    for rid, cid in on:
        o = out[rid]
        o["total"] += 1
        if cid in best:
            o["owned"] += 1
            o["q"] = best[cid] if o["q"] is None else max(o["q"], best[cid])
    return out


def _dot(facts: dict) -> dict:
    total, owned, q = facts["total"], facts["owned"], facts["q"]
    state = "none" if not owned else "all" if total and owned >= total else "some"
    qk, ql = QUALITY.get(q, (None, "Nothing owned"))
    return {"q": qk, "q_label": ql, "own": state, "owned": owned, "total": total}


def _bucket(date: str, today) -> tuple[int, str]:
    """(sort key, label) for the feed: Upcoming, Today, This week, This month, then each earlier month."""
    import datetime as dt
    d = dt.date.fromisoformat(date[:10])
    age = (today - d).days
    if age < 0:
        return 0, "Upcoming"
    if age == 0:
        return 1, "Today"
    if age <= 7:
        return 2, "This week"
    if age <= 31:
        return 3, "This month"
    return 4 + (today.year * 12 + today.month - d.year * 12 - d.month), d.strftime("%B %Y")


def new_releases(conn: sqlite3.Connection | None, days: int = 90, scope: str = "followed", show: str = "all",
                 limit: int = 120) -> dict:
    """Releases from the last `days` (and up to 60 days ahead), newest first and grouped for the feed. Followed artists
    only, unless nobody is followed or scope is 'all'. Editions of one release are folded into the fullest."""
    import datetime as dt
    out = {"ledger": False, "groups": [], "count": 0, "scope": scope, "fell_back": False, "followed": 0}
    if conn is None:
        return out
    today = dt.datetime.now(dt.timezone.utc).date()
    try:
        followed = _count(conn, "SELECT COUNT(*) FROM artist WHERE followed = 1")
        use_all = scope == "all" or followed == 0
        rows = [dict(r) for r in conn.execute(
            "SELECT r.id, r.title, r.type, r.release_date AS date, r.num_tracks, a.id AS artist_id, a.name AS artist, r.norm_title "
            "FROM release r JOIN artist a ON a.id = r.artist_id "
            "WHERE r.role = 'own' AND r.hidden_reason IS NULL AND length(r.release_date) >= 10 "
            "AND r.release_date >= ? AND r.release_date <= ? " + ("" if use_all else "AND a.followed = 1 ") +
            "ORDER BY r.release_date DESC, a.name COLLATE NOCASE",
            ((today - dt.timedelta(days=days)).isoformat(), (today + dt.timedelta(days=60)).isoformat()))]
    except sqlite3.Error:
        return out
    seen: dict[tuple, dict] = {}
    for r in rows:                                   # one row per release, keeping the edition with most tracks
        k = (r["artist_id"], r["norm_title"], r["date"])
        if k not in seen or (r["num_tracks"] or 0) > (seen[k]["num_tracks"] or 0):
            seen[k] = r
    rows = list(seen.values())[:limit]
    facts = _release_facts(conn, [r["id"] for r in rows])
    groups: dict[tuple, dict] = {}
    for r in rows:
        r.update(_dot(facts[r["id"]]))
        r["upcoming"] = r["date"][:10] > today.isoformat()
        r["new"] = 0 <= (today - dt.date.fromisoformat(r["date"][:10])).days <= NEW_DAYS
        if show == "missing" and r["own"] == "all":
            continue
        if show == "upcoming" and not r["upcoming"]:
            continue
        key = _bucket(r["date"], today)
        groups.setdefault(key, {"label": key[1], "items": []})["items"].append(r)
    out.update(ledger=True, groups=[groups[k] for k in sorted(groups)], count=sum(len(g["items"]) for g in groups.values()),
               fell_back=(followed == 0 and scope != "all"), followed=followed, scope="all" if use_all else "followed")
    return out


def artist_release_dots(conn: sqlite3.Connection, artist_id: int, releases: list[dict]) -> None:
    """Add q / state dots and a NEW flag to the report's release rows, matched by title and date."""
    import datetime as dt
    ids = {}
    for r in conn.execute("SELECT id, title, release_date AS date FROM release WHERE artist_id = ? AND role = 'own' "
                          "AND hidden_reason IS NULL", (artist_id,)):
        ids.setdefault((r["title"], r["date"]), []).append(r["id"])
    facts = _release_facts(conn, [i for v in ids.values() for i in v])
    today = dt.datetime.now(dt.timezone.utc).date()
    for rel in releases:
        group = [facts[i] for i in ids.get((rel["title"], rel["date"]), [])]
        best = max(group, key=lambda f: (f["owned"], f["q"] or 0), default={"total": 0, "owned": 0, "q": None})
        rel.update(_dot({"total": rel["total"] or best["total"], "owned": rel["owned"], "q": best["q"] if rel["owned"] else None}))
        d = (rel.get("date") or "")[:10]
        try:
            rel["new"] = len(d) == 10 and 0 <= (today - dt.date.fromisoformat(d)).days <= NEW_DAYS
        except ValueError:
            rel["new"] = False


# Where a lossy file row can come from, in words. Tidal's own lossy results never get a row (they are held in staging),
# so a lossy Tidal row is one where a lossy quality was asked for.
SOURCE_WORDS = {"legacy": "your old library", "tidal": "Tidal", "ytm": "YouTube Music", "orpheus": "Orpheus",
                 "soulseek": "Soulseek"}


def lossy_sources(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """[(source, count)] of lossy files in the library, largest first."""
    try:
        return [(r["s"], r["n"]) for r in conn.execute(
            "SELECT COALESCE(source, '') AS s, COUNT(*) AS n FROM file WHERE lossy = 1 GROUP BY 1 ORDER BY n DESC, s")]
    except sqlite3.Error:
        return []


def lossy_origin(sources: list[tuple[str, int]]) -> str:
    """'9 from your old library and 3 from Tidal'."""
    parts = [f"{n:,} from {SOURCE_WORDS.get(src, src or 'an unknown source')}" for src, n in sources]
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def held_in_staging(conn: sqlite3.Connection) -> int:
    """Tracks Tidal served lossy that wait in staging (a fetch.held_lossy event not followed by a placement or a
    clean-up for the same path). They have no file row, so they never show up in the library counts."""
    last: dict[str, str] = {}
    try:
        for r in conn.execute("SELECT kind, subject FROM event_log WHERE subject IS NOT NULL AND kind IN "
                              "('fetch.held_lossy', 'fetch.placed', 'fetch.stale_held_removed') ORDER BY id"):
            last[r["subject"]] = r["kind"]
    except sqlite3.Error:
        return 0
    return sum(1 for k in last.values() if k == "fetch.held_lossy")


def inbox(conn: sqlite3.Connection | None) -> dict:
    """Cards that need the owner. Counts only; each links to the page that explains it."""
    if conn is None:
        return {"ledger": False, "cards": [], "totals": {}}
    t = {
        "artists": _count(conn, "SELECT COUNT(*) FROM artist"),
        "files": _count(conn, "SELECT COUNT(*) FROM file"),
        "lossy": _count(conn, "SELECT COUNT(*) FROM file WHERE lossy = 1"),
        "review": _count(conn, "SELECT COUNT(*) FROM link_review"),
        "unmatched": _count(conn, "SELECT COUNT(*) FROM file WHERE match = 'unmatched'"),
        "ambiguous_artists": _count(conn, "SELECT COUNT(*) FROM artist WHERE tidal_match = 'ambiguous'"),
        "suggestions": _count(conn, "SELECT COUNT(*) FROM suggestion WHERE state = 'new'"),
        "running": _count(conn, "SELECT COUNT(*) FROM job WHERE state = 'running'"),
        "queued": _count(conn, "SELECT COUNT(*) FROM job WHERE state = 'queued'"),
    }
    cards = []
    if t["lossy"]:
        cards.append({"tone": "gold", "koi": "showa", "tag": "NEEDS YOU", "href": "/lossy",
                      "title": f"{t['lossy']:,} lossy file{'s' if t['lossy'] != 1 else ''} in the library",
                      "body": f"Where they came from: {lossy_origin(lossy_sources(conn))}. Cadence only places a lossy fetch "
                              "when a lossy quality was asked for; the lossless fallbacks can look for better copies.",
                      "cta": "See which"})
    if t["review"]:
        cards.append({"tone": "plain", "tag": "REVIEW", "href": "/library?filter=review",
                      "title": f"{t['review']:,} file{'s need' if t['review'] != 1 else ' needs'} a link decision",
                      "body": "The linker found more than one equally good match, or a match that went away. "
                              "Nothing was changed; each one waits for your call.",
                      "cta": "Review them"})
    if t["ambiguous_artists"]:
        cards.append({"tone": "plain", "tag": "WHICH ONE?", "href": "/library?filter=ambiguous",
                      "title": f"{t['ambiguous_artists']:,} artist{'s' if t['ambiguous_artists'] != 1 else ''} with more than one Tidal match",
                      "body": "Two or more Tidal artists share the name. Pick the right one so the catalogue is correct.",
                      "cta": "Pick"})
    if t["suggestions"]:
        cards.append({"tone": "plain", "tag": "GAP FOUND", "href": "/library",
                      "title": f"{t['suggestions']:,} suggestion{'s' if t['suggestions'] != 1 else ''} waiting",
                      "body": "Releases Cadence thinks you are missing. Suggestions never download on their own.",
                      "cta": "Look"})
    if t["unmatched"]:
        cards.append({"tone": "plain", "tag": "TIDYING", "href": "/library?filter=unmatched",
                      "title": f"{t['unmatched']:,} file{'s' if t['unmatched'] != 1 else ''} not linked to a recording",
                      "body": "They stay exactly where they are. Linking them helps the planner see what you own.",
                      "cta": "See them"})
    return {"ledger": True, "cards": cards, "totals": t}


def library(conn: sqlite3.Connection | None, q: str = "", filter: str = "", sort: str = "name") -> list[dict]:
    if conn is None:
        return []
    rows = report.library_summary(conn)
    q = q.strip().lower()
    if q:
        rows = [r for r in rows if q in r["artist"].lower()]
    if filter == "lossy":
        rows = [r for r in rows if r["lossy"]]
    elif filter == "unmatched":
        rows = [r for r in rows if r["unmatched_files"]]
    elif filter == "missing":
        rows = [r for r in rows if r["missing"]]
    elif filter == "ambiguous":
        rows = [r for r in rows if r["tidal_match"] == "ambiguous"]
    elif filter == "review":
        ids = {r[0] for r in conn.execute("SELECT DISTINCT f.artist_id FROM link_review lr "
                                          "JOIN file f ON f.id = lr.file_id")}
        rows = [r for r in rows if r["artist_id"] in ids]
    if sort == "missing":
        rows.sort(key=lambda r: (-r["missing"], r["artist"].lower()))
    elif sort == "owned":
        rows.sort(key=lambda r: (-r["recordings_owned"], r["artist"].lower()))
    elif sort == "lossy":
        rows.sort(key=lambda r: (-r["lossy"], r["artist"].lower()))
    elif sort == "unmatched":
        rows.sort(key=lambda r: (-r["unmatched_files"], r["artist"].lower()))
    return rows


def artist(conn: sqlite3.Connection | None, artist_id: int) -> dict | None:
    if conn is None:
        return None
    row = conn.execute("SELECT id, followed, default_dest FROM artist WHERE id = ?", (artist_id,)).fetchone()
    if row is None:
        return None
    d = report.artist_report(conn, artist_id)
    d["followed"] = bool(row["followed"])
    d["default_dest"] = row["default_dest"]
    d["lossy_count"] = len(d.get("lossy_files", []))
    d["releases"] = sorted(d.get("releases", []), key=lambda r: (r.get("date") or ""), reverse=True)
    for r in d["releases"]:
        r["year"] = (r.get("date") or "")[:4] or "Undated"
    artist_release_dots(conn, artist_id, d["releases"])
    return d


# Stage names a fetch job passes through, in order; a stage Cadence does not know is shown as plain text.
STAGES = ("queued", "search", "download", "verify", "tag", "place")
_AGE = "CAST((julianday('now') - julianday({c})) * 86400 AS INTEGER)"


def _job_extras(j: dict) -> dict:
    j["step"] = STAGES.index(j["stage"]) if j["stage"] in STAGES else None
    j["stalled"] = j["state"] == "running" and j["idle"] > 600
    # "Artist - Title" targets: the part before the dash is the artist, which is what a dry run is scoped by
    j["artist"] = j["target"].split(" - ", 1)[0].strip() if " - " in j["target"] else ""
    return j


def activity(conn: sqlite3.Connection | None, limit: int = 40) -> dict:
    """Running and queued jobs with their stage and how long they have run, recent finished jobs, and the event log."""
    if conn is None:
        return {"jobs": [], "recent": [], "events": [], "stages": STAGES, "retry_all": []}
    cols = f"id, kind, target, stage, state, attempts, error, created_at, updated_at, {_AGE.format(c='created_at')} AS age, {_AGE.format(c='updated_at')} AS idle"
    jobs = [_job_extras(dict(r)) for r in conn.execute(
        f"SELECT {cols} FROM job WHERE state IN ('running', 'queued') ORDER BY CASE state WHEN 'running' THEN 0 ELSE 1 END, id LIMIT ?",
        (limit,))]
    recent = [_job_extras(dict(r)) for r in conn.execute(
        f"SELECT {cols} FROM job WHERE state IN ('done', 'failed', 'cancelled') ORDER BY updated_at DESC, id DESC LIMIT 12")]
    for j in recent:                                     # what was asked for next to what the ledger says arrived
        j["asked"] = j["got"] = None
        if " - " in j["target"]:
            artist_name, title = (x.strip() for x in j["target"].split(" - ", 1))
            row = conn.execute(
                "SELECT quality_requested AS asked, quality_received AS got FROM file WHERE lower(tag_title) = lower(?) "
                "AND lower(COALESCE(tag_artist, tag_albumartist, '')) LIKE lower(?) || '%' ORDER BY id DESC LIMIT 1",
                (title, artist_name)).fetchone()
            if row:
                j["asked"], j["got"] = row["asked"], row["got"]
    events = [dict(r) for r in conn.execute(
        "SELECT id, at, kind, subject, message FROM event_log ORDER BY id DESC LIMIT ?", (limit,))]
    return {"jobs": jobs, "recent": recent, "events": events, "stages": STAGES, "retry_all": retry_commands(recent)}


def held(conn: sqlite3.Connection | None) -> dict:
    """Lossy files Cadence is holding, grouped by artist, with any fallback jobs and log lines that mention each track.
    Only what the ledger says: nothing here is guessed about where a lossless copy might be."""
    out = {"ledger": False, "artists": [], "files": 0, "jobs": [], "events": [], "origin": "", "staged": 0}
    if conn is None:
        return out
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT f.id, f.path, f.artist_id, COALESCE(a.name, '(unlinked)') AS artist, f.source, f.codec, f.bitrate, "
            "f.quality_requested AS asked, f.quality_received AS got, f.tag_title AS title, f.seen_at "
            "FROM file f LEFT JOIN artist a ON a.id = f.artist_id WHERE f.lossy = 1 ORDER BY a.name COLLATE NOCASE, f.path")]
        jobs = [dict(r) for r in conn.execute(
            f"SELECT id, target, stage, state, attempts, error, updated_at, {_AGE.format(c='updated_at')} AS idle FROM job "
            "WHERE kind = 'fallback' ORDER BY id DESC LIMIT 60")]
        events = [dict(r) for r in conn.execute(
            "SELECT id, at, kind, subject, message FROM event_log WHERE kind LIKE '%fallback%' ORDER BY id DESC LIMIT 60")]
    except sqlite3.Error:
        return out
    groups: dict[str, dict] = {}
    for r in rows:
        stem = r["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        needle = (r["title"] or stem).lower()
        r["jobs"] = [j for j in jobs if needle and needle in j["target"].lower()]
        r["notes"] = [e for e in events if needle and (needle in (e["subject"] or "").lower() or needle in e["message"].lower())][:3]
        g = groups.setdefault(r["artist"], {"artist": r["artist"], "artist_id": r["artist_id"], "files": []})
        g["files"].append(r)
    out.update(ledger=True, artists=list(groups.values()), files=len(rows), jobs=jobs[:12], events=events[:12],
               origin=lossy_origin(lossy_sources(conn)), staged=held_in_staging(conn))
    return out


def shq(value) -> str:
    """Quote one shell word for a copied command: always single quotes, with any ' written as '"'"'. Unlike
    shlex.quote it quotes plain names too, so the same artist always gives the same command text (the shelf dedupes on
    it, and qol.js builds the same string). Safe for names like A$AP Rocky, Guns N' Roses or `rm`."""
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def fetch_command(artist_name: str, *extra: str) -> str:
    """The dry-run fetch command for one artist, quoted for a POSIX shell."""
    return " ".join(["cadence fetch --artist", shq(artist_name), *extra])


def retry_commands(recent: list[dict]) -> list[str]:
    """One dry-run command per artist that has a failed job, in the order they failed."""
    out: list[str] = []
    for j in recent:
        if j["state"] == "failed" and j["artist"]:
            cmd = fetch_command(j["artist"])
            if cmd not in out:
                out.append(cmd)
    return out


def _missing_by_artist(conn: sqlite3.Connection, artist_ids: list[int] | None = None) -> dict[int, list[dict]]:
    """Missing recordings for several artists in a few set-based queries, in the same shape and order as
    report.artist_report's `missing_recordings` (clusters by id; the releases each is on, in release-id order; the
    variant of the first track seen). artist_report reads every file in the library once per artist, which made the
    all-artists CSV take minutes on a real-sized ledger."""
    owned = {r[0] for r in conn.execute("SELECT DISTINCT COALESCE(rec.canon_id, rec.id) FROM file f "
                                        "JOIN recording rec ON rec.id = f.recording_id")}
    where, args = "rel.role = 'own' AND rel.hidden_reason IS NULL", []
    if artist_ids is not None:
        args = [int(i) for i in artist_ids]
        where += f" AND rel.artist_id IN ({','.join('?' * len(args)) or 'NULL'})"
    found: dict[int, dict[int, list]] = {}               # artist -> cluster -> [variant, release titles]
    for t in conn.execute("SELECT rel.artist_id AS aid, rel.title, COALESCE(rec.canon_id, rec.id) AS cid, rec.variant "
                          "FROM track t JOIN release rel ON rel.id = t.release_id JOIN recording rec ON rec.id = t.recording_id "
                          f"WHERE {where} ORDER BY t.release_id, t.id", args):
        if t["cid"] in owned:
            continue
        slot = found.setdefault(t["aid"], {}).setdefault(t["cid"], [t["variant"], []])
        if t["title"] not in slot[1]:
            slot[1].append(t["title"])
    cids = sorted({c for per in found.values() for c in per})
    recs: dict[int, sqlite3.Row] = {}
    for i in range(0, len(cids), 500):
        chunk = cids[i:i + 500]
        recs.update((r["id"], r) for r in conn.execute(
            f"SELECT id, title, isrc, duration_s FROM recording WHERE id IN ({','.join('?' * len(chunk))})", chunk))
    return {aid: [{"recording_id": c, "title": recs[c]["title"], "isrc": recs[c]["isrc"], "duration_s": recs[c]["duration_s"],
                   "variant": per[c][0], "releases": per[c][1]} for c in sorted(per) if c in recs]
            for aid, per in found.items()}


def missing_rows(conn: sqlite3.Connection | None, artist_id: int | None = None) -> list[list]:
    """Rows for the missing-recordings CSV: one artist, or every artist that has something missing (by name)."""
    if conn is None:
        return []
    found = _missing_by_artist(conn, [artist_id] if artist_id else None)
    rows = []
    for a in conn.execute("SELECT id, name FROM artist ORDER BY norm_name"):
        for m in found.get(a["id"], ()):
            rows.append([a["name"], m["title"], m["variant"] or "", "; ".join(m["releases"]), m["isrc"] or "", m["duration_s"] or ""])
    return rows


def live_status(conn: sqlite3.Connection | None) -> dict:
    """Small JSON for the pages' background check: tab-title count, rail LEDs, and whether fetches are running."""
    st = status(conn)
    box = inbox(conn)
    return {"tidal": st["tidal"], "card": st["card"], "attention": len(box["cards"]),
            "running": box.get("totals", {}).get("running", 0), "queued": box.get("totals", {}).get("queued", 0)}


def missing_text(conn: sqlite3.Connection | None, ids: list[int]) -> str:
    """Plain-text missing lists for several artists, for the bulk 'copy missing' button."""
    if conn is None:
        return ""
    ids = list(dict.fromkeys(ids))[:50]
    found = _missing_by_artist(conn, ids)
    names = {r["id"]: r["name"] for r in conn.execute(
        f"SELECT id, name FROM artist WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", ids)}
    parts = []
    for i in ids:
        if found.get(i) and i in names:
            lines = [f"- {m['title']}{' (' + m['variant'] + ')' if m['variant'] else ''} [{', '.join(m['releases'])}]"
                     for m in found[i]]
            parts.append(f"{names[i]}: missing recordings\n" + "\n".join(lines))
    return "\n\n".join(parts)


def card(conn: sqlite3.Connection | None) -> list[dict]:
    if conn is None:
        return []
    return [dict(r) for r in conn.execute("SELECT uuid, label, capacity, budget, last_seen FROM card ORDER BY last_seen DESC")]


def player(conn: sqlite3.Connection | None) -> dict | None:
    """The Player page: what is picked for the card, what fits, and the meter, as plain dicts. The same dict is
    the answer to a pick, so the page and the server always agree. None when there is no usable ledger."""
    if conn is None:
        return None
    from cadence.card import picks
    try:
        p = picks.plan(conn)
    except sqlite3.Error:
        return None
    fits = {a.key for a in p["fits"]}
    by_artist: dict[str, list] = {}
    for a in p["albums"]:
        by_artist.setdefault(a.artist, []).append(a)
    artists = []
    for name, albs in by_artist.items():
        rows = []
        for a in albs:
            state = ("on" if a.key in fits else "wont") if a.chosen else "off"
            rows.append({"key": a.key, "title": a.title, "files": a.files, "size": picks.human(a.bytes), "lossy": a.lossy,
                         "state": state, "why": a.why})
        on = sum(r["state"] == "on" for r in rows)
        wont = sum(r["state"] == "wont" for r in rows)
        picked = on + wont
        artists.append({"name": name, "albums": rows, "size": picks.human(sum(a.bytes for a in albs)),
                        "on": on, "wont": wont,
                        "check": "all" if picked == len(rows) else "some" if picked else "none"})
    cap, used = p["budget"], p["bytes"]
    pct = 0 if not cap else min(100, round(100 * used / cap))
    return {"artists": artists, "used": picks.human(used), "cap": picks.human(cap), "bytes": used, "budget": cap, "pct": pct,
            "free": picks.human(max(0, cap - used)) if cap else None,
            "tracks": p["tracks"], "max_tracks": p["max_tracks"], "tracks_pct": min(100, round(100 * p["tracks"] / p["max_tracks"])) if p["max_tracks"] else 0,
            "albums_on": len(p["fits"]), "albums_wont": len(p["wont_fit"]), "albums_total": len(p["albums"]),
            "default": p["default"]}


def artist_index(conn: sqlite3.Connection | None) -> list[dict]:
    """Small list for the command palette: id, name, and how much is missing."""
    if conn is None:
        return []
    return [{"id": r["artist_id"], "name": r["artist"], "owned": r["recordings_owned"],
             "total": r["recordings_total"], "missing": r["missing"]} for r in report.library_summary(conn)]


def random_artist(conn: sqlite3.Connection | None) -> int | None:
    """'Cast a net': a random artist that has something missing, else any artist."""
    import random
    rows = artist_index(conn)
    pool = [r for r in rows if r["missing"]] or rows
    return random.choice(pool)["id"] if pool else None


# ---- the Add page ---------------------------------------------------------------------------------------------------
_URL = re.compile(r"https?://\S+", re.I)
_TIDAL = re.compile(r"tidal\.com/(?:browse/)?(artist|album|track)/(\d+)", re.I)
_LINK_SERVICES = (("tidal.com", "Tidal"), ("spotify.com", "Spotify"), ("musicbrainz.org", "MusicBrainz"),
                  ("bandcamp.com", "Bandcamp"), ("youtube.com", "YouTube"), ("youtu.be", "YouTube"),
                  ("apple.com", "Apple Music"), ("deezer.com", "Deezer"), ("rateyourmusic.com", "RYM"))


def add_steps(name: str) -> list[dict]:
    """The three commands that bring an artist Cadence has never seen into the pond, in order. Dry runs stay dry."""
    return [{"n": 1, "title": "Pull their Tidal catalogue", "cmd": f"cadence sync-catalog --artist {shq(name)}",
             "why": "Reads Tidal (network). Nothing is downloaded."},
            {"n": 2, "title": "Match files you already have", "cmd": "cadence link --rematch",
             "why": "Links any files of theirs already in your library."},
            {"n": 3, "title": "See what would be fetched", "cmd": fetch_command(name),
             "why": "A dry run: it prints the plan and touches nothing."}]


def _release_hits(conn: sqlite3.Connection, q: str, limit: int = 12) -> list[dict]:
    like = f"%{q}%"
    return [dict(r) for r in conn.execute(
        "SELECT rel.id, rel.title, rel.type, rel.release_date, a.id AS artist_id, a.name AS artist FROM release rel "
        "JOIN artist a ON a.id = rel.artist_id WHERE rel.role = 'own' AND rel.hidden_reason IS NULL "
        "AND (rel.title LIKE ? OR (a.name || ' ' || rel.title) LIKE ?) ORDER BY rel.release_date DESC LIMIT ?",
        (like, like, limit))]


def _read_link(conn: sqlite3.Connection, url: str) -> dict:
    """What a pasted link is, and whether the ledger already knows it. Only Tidal links can be matched."""
    host = url.split("/")[2].lower() if url.count("/") >= 2 else ""
    service = next((label for dom, label in _LINK_SERVICES if host.endswith(dom)), "an unknown site")
    out = {"url": url, "service": service, "known": None, "kind": None}
    m = _TIDAL.search(url)
    if not m:
        return out
    kind, ref = m.group(1), int(m.group(2))
    out["kind"] = kind
    if kind == "artist":
        row = conn.execute("SELECT id, name FROM artist WHERE tidal_id = ?", (ref,)).fetchone()
        if row:
            out["known"] = {"artist_id": row["id"], "artist": row["name"]}
    elif kind == "album":
        row = conn.execute("SELECT rel.title, a.id, a.name FROM release_source rs JOIN release rel ON rel.id = rs.release_id "
                           "JOIN artist a ON a.id = rel.artist_id WHERE rs.provider = 'tidal' AND rs.provider_ref = ?",
                           (str(ref),)).fetchone()
        if row:
            out["known"] = {"artist_id": row["id"], "artist": row["name"], "release": row["title"]}
    return out


def _read_request(conn: sqlite3.Connection, text: str) -> dict | None:
    """'get the new Will Paquin album' in plain words, read by the strict parser (never a guess). None if it is not a
    request the ledger can pin down."""
    from cadence.inbox.parse import RequestError, parse_request
    try:
        it = parse_request(conn, text)
    except RequestError:
        return None
    if it.scope == "release":
        ref = conn.execute("SELECT provider_ref FROM release_source WHERE release_id = ? AND provider = 'tidal'",
                           (it.release_id,)).fetchone()
        cmd = f"cadence fetch --release {ref[0]}" if ref else fetch_command(it.artist)
    else:
        cmd = fetch_command(it.artist, "--scope", it.scope)
    return {"label": it.label(), "artist_id": it.artist_id, "artist": it.artist, "cmd": cmd}


def add_lookup(conn: sqlite3.Connection | None, text: str) -> dict:
    """Everything the Add page shows for one box of text: a name, a pasted link, or a request in plain words."""
    text = (text or "").strip()
    out = {"q": text, "link": None, "request": None, "artists": [], "releases": [], "steps": [], "searched": bool(text)}
    if conn is None or not text:
        return out
    m = _URL.search(text)
    if m:
        out["link"] = _read_link(conn, m.group(0).rstrip(".,)"))
        return out
    out["artists"] = library(conn, text)[:12]
    out["releases"] = _release_hits(conn, text)
    if len(text.split()) >= 2:
        out["request"] = _read_request(conn, text)
    if not out["artists"] and not out["request"]:
        out["steps"] = add_steps(text)
    return out
