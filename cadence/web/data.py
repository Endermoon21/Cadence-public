"""Read-only queries for the web UI. Every function takes an open connection and returns plain dicts, so the
templates never touch SQL. Nothing here writes to the ledger."""
from __future__ import annotations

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
        card = conn.execute("SELECT label, last_seen FROM card ORDER BY last_seen DESC LIMIT 1").fetchone()
        out["card"] = "known" if card else None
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
        cards.append({"tone": "gold", "koi": "showa", "tag": "NEEDS YOU", "href": "/library?filter=lossy",
                      "title": f"{t['lossy']:,} lossy file{'s' if t['lossy'] != 1 else ''} in the library",
                      "body": "Tidal served these as AAC. Cadence holds lossy results instead of placing them; "
                              "the lossless fallbacks can look for better copies.",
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
    return d


def activity(conn: sqlite3.Connection | None, limit: int = 40) -> dict:
    if conn is None:
        return {"jobs": [], "events": []}
    jobs = [dict(r) for r in conn.execute(
        "SELECT id, kind, target, stage, state, attempts, error, updated_at FROM job "
        "WHERE state IN ('running', 'queued') ORDER BY CASE state WHEN 'running' THEN 0 ELSE 1 END, id LIMIT ?",
        (limit,))]
    events = [dict(r) for r in conn.execute(
        "SELECT id, at, kind, subject, message FROM event_log ORDER BY id DESC LIMIT ?", (limit,))]
    return {"jobs": jobs, "events": events}


def card(conn: sqlite3.Connection | None) -> list[dict]:
    if conn is None:
        return []
    return [dict(r) for r in conn.execute("SELECT uuid, label, capacity, budget, last_seen FROM card ORDER BY last_seen DESC")]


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
