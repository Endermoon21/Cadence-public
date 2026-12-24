"""The web UI's queries, which only read. Every function takes an open connection and returns plain dicts, so the templates
never touch SQL. Nothing here writes to the ledger (the one write the UI makes, a card pick, goes through
cadence.card.picks from app.py).
"""
from __future__ import annotations

import json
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


def ago(seconds) -> str:
    """'just now', '12 min ago', '1 hour ago', '2 days ago'."""
    s = max(0, int(seconds))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    n, word = (s // 3600, "hour") if s < 86400 else (s // 86400, "day")
    return f"{n} {word}{'' if n == 1 else 's'} ago"


def _tidal(conn: sqlite3.Connection) -> tuple[str | None, str]:
    """(state, words) for Tidal. The pause is the rate gate's own (cadence/gate/bucket.py keeps its end in `setting`); the event
    log only says that a pause began. None: Cadence has never asked Tidal for anything."""
    row = conn.execute("SELECT value FROM setting WHERE key = 'gate.tidal.paused_until'").fetchone()
    left = conn.execute("SELECT strftime('%s', ?) - strftime('%s', 'now')", (row["value"],)).fetchone()[0] if row else None
    if left and left > 0:
        return "cooling", f"Paused, {-(-left // 60)} min left" if left < 5400 else f"Paused, {round(left / 3600)} hours left"
    synced = conn.execute("SELECT MAX(catalog_synced_at) FROM artist").fetchone()[0]
    no = conn.execute("SELECT id, at FROM event_log WHERE id > (SELECT MAX(id) FROM event_log) - 5000 AND kind = 'fetch.error' "
                      "AND message LIKE 'Tidal rejected our login%' ORDER BY id DESC LIMIT 1").fetchone()
    if no and (synced or "") < no["at"] and not conn.execute(
            "SELECT 1 FROM event_log WHERE id > ? AND kind = 'fetch.placed' LIMIT 1", (no["id"],)).fetchone():
        return "login", "Login was rejected"
    return ("ok", "Ready") if synced or row else (None, "Not used yet")


def _card(conn: sqlite3.Connection) -> dict | None:
    """The card seen last. `plugged` as the Mac helper reports it: from plugging in until its sync ends (card/session.py)."""
    from cadence.card.session import STALE_S
    c = conn.execute("SELECT uuid, label, CAST((julianday('now') - julianday(last_seen)) * 86400 AS INTEGER) AS seen_s "
                     "FROM card ORDER BY last_seen DESC LIMIT 1").fetchone()
    now = conn.execute("SELECT state, strftime('%s', 'now') - strftime('%s', updated_at) AS age FROM card_session "
                       "ORDER BY updated_at DESC LIMIT 1").fetchone()
    st = now["state"] if now and now["age"] <= STALE_S and now["state"] in ("waiting", "requested", "ready", "copying") else None
    if not c and not st:
        return None
    words = "Copying" if st == "copying" else "Plugged in" if st else f"Seen {ago(c['seen_s'])}" if c["seen_s"] is not None else "Not seen yet"
    return {"label": c["label"] if c else None, "seen_s": c["seen_s"] if c else None, "plugged": bool(st), "words": words}


def status(conn: sqlite3.Connection | None) -> dict:
    """What Settings says about Tidal and the player card. Unknown stays unknown: the UI never invents a state."""
    out = {"tidal": None, "tidal_words": "Unknown", "card": None}
    if conn is None:
        return out
    try:
        out["tidal"], out["tidal_words"] = _tidal(conn)
        out["card"] = _card(conn)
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


def album(conn: sqlite3.Connection | None, release_id: int) -> dict | None:
    """One release with its tracks and what you own of each. Ownership is the same cluster rule as _release_facts
    (a cluster is owned when any of its recordings has a file); a cluster with a lossy and a lossless file is lossless.
    Four queries, none per track. Each track carries `files` (the ledger files of its cluster that belong to THIS release:
    id, codec, lossy, size) and `lossy_ids`, so the page can delete a track; `file_ids` is every such file id on the release.
    A file belongs here when it sits in this album's own folder, or when it is recorded against one of this release's own
    tracks and is not in another release's folder. The rest of the cluster (the deluxe / compilation copy, say) is not
    deletable by default: it is in the track's `elsewhere` ({id, album}) and still counts for ownership. The same files are in
    `elsewhere_files` ({id, path, album, codec, lossy, size}) so a track owned ONLY that way can still be deleted, labelled
    with where it lives. When the release has no files of its own at all, `file_ids` falls back to those cluster files
    and `file_where` lists the albums they are in (empty when `file_ids` are the release's own). None when the release does not exist."""
    import os
    from cadence.fetch.plan import strip_markers
    from cadence.ledger import naming, quality
    if conn is None:
        return None
    rel = conn.execute("SELECT r.id, r.title, r.release_date AS date, r.num_tracks, a.id AS artist_id, a.name AS artist "
                       "FROM release r JOIN artist a ON a.id = r.artist_id WHERE r.id = ?", (release_id,)).fetchone()
    if rel is None:
        return None
    rows = conn.execute(f"SELECT t.disc, t.number, t.title, t.duration_s, t.recording_id AS rid, {_CID.format('rec')} AS cid FROM track t "
                        "JOIN recording rec ON rec.id = t.recording_id WHERE t.release_id = ? ORDER BY t.disc, t.number, t.id",
                        (release_id,)).fetchall()
    cids = sorted({r["cid"] for r in rows})
    best: dict[int, tuple] = {}                      # cluster -> (score, bit_depth, sample_rate, bitrate, codec) of its best file
    files: dict[int, list[dict]] = {}                # cluster -> every file in it that belongs to this release
    elsewhere: dict[int, list[dict]] = {}            # cluster -> files in it that belong to another release
    elsewhere_files: dict[int, list[dict]] = {}      # same files with enough detail to delete them
    own_dir = naming.album_dir(rel["artist"], strip_markers(rel["title"], release=True))
    mine = {r["rid"] for r in rows}                  # recordings of this release's own tracks
    other_dirs: dict[int, dict[str, str]] = {}       # cluster -> {folder: title} of the OTHER releases that hold it
    for i in range(0, len(cids), 500):
        chunk = cids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for o in conn.execute(                       # the other releases that hold these clusters, as the folder each one writes to
                f"SELECT {_CID.format('r2')} AS cid, rl.title, ar.name FROM recording r2 JOIN track t2 ON t2.recording_id = r2.id "
                f"JOIN release rl ON rl.id = t2.release_id JOIN artist ar ON ar.id = rl.artist_id "
                f"WHERE t2.release_id != ? AND (r2.canon_id IN ({marks}) OR (r2.id IN ({marks}) AND r2.canon_id IS NULL))",
                [release_id] + chunk + chunk):
            other_dirs.setdefault(o["cid"], {})[naming.album_dir(o["name"], strip_markers(o["title"], release=True))] = o["title"]
        for f in conn.execute(
                f"SELECT {_CID.format('r2')} AS cid, f.id AS fid, f.path, f.recording_id AS rid, {_QSCORE} AS q, f.codec, f.bit_depth, f.sample_rate, f.bitrate, f.size "
                f"FROM recording r2 JOIN file f ON f.recording_id = r2.id "
                f"WHERE r2.canon_id IN ({marks}) OR (r2.id IN ({marks}) AND r2.canon_id IS NULL) ORDER BY f.id", chunk + chunk):
            key = (f["q"], f["bit_depth"] or 0, f["sample_rate"] or 0, f["bitrate"] or 0, f["codec"])
            folder = f["path"].rsplit("/", 1)[0] if "/" in f["path"] else ""
            if folder == own_dir or (f["rid"] in mine and folder not in other_dirs.get(f["cid"], {})):
                files.setdefault(f["cid"], []).append({"id": f["fid"], "codec": f["codec"], "lossy": f["q"] == 1, "size": f["size"] or 0})
            else:
                where = other_dirs.get(f["cid"], {}).get(folder) or (folder.rsplit("/", 1)[-1] if folder else None)
                elsewhere.setdefault(f["cid"], []).append({"id": f["fid"], "album": where})
                elsewhere_files.setdefault(f["cid"], []).append({"id": f["fid"], "path": f["path"], "album": where, "codec": f["codec"],
                                                                 "lossy": f["q"] == 1, "size": f["size"] or 0})
            if f["cid"] not in best or key[:4] > best[f["cid"]][:4]:
                best[f["cid"]] = key
    tracks = []
    for r in rows:
        b = best.get(r["cid"])
        if b is None:
            state, label = "missing", "Missing"
        else:
            state = "lossy" if b[0] == 1 else "lossless"
            label = quality.describe(b[4], b[2] or None, b[1] or None, b[3] or None) or QUALITY[b[0]][1]
        tracks.append({"disc": r["disc"], "number": r["number"], "title": r["title"], "duration_s": r["duration_s"],
                       "cluster": r["cid"], "state": state, "q_label": label,
                       "files": files.get(r["cid"], []), "lossy_ids": [f["id"] for f in files.get(r["cid"], []) if f["lossy"]],
                       "elsewhere": elsewhere.get(r["cid"], []), "elsewhere_files": elsewhere_files.get(r["cid"], [])})
    own_ids = list(dict.fromkeys(f["id"] for t in tracks for f in t["files"]))
    far = list({f["id"]: f for t in tracks for f in t["elsewhere_files"]}.values())
    file_ids, file_where = own_ids, []
    if not own_ids and far:                          # owned only through other editions: deleting the album means those files
        file_ids = [f["id"] for f in far]
        file_where = list(dict.fromkeys(f["album"] or "another album" for f in far))
    total, owned = len(cids), sum(1 for c in cids if c in best)
    return {"release": rel["id"], "title": rel["title"], "artist": {"id": rel["artist_id"], "name": rel["artist"]},
            "date": rel["date"], "num_tracks": rel["num_tracks"], "total": total, "owned": owned,
            "own": "none" if not owned else "all" if owned >= total else "some", "tracks": tracks,
            "file_ids": file_ids, "file_where": file_where}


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


def artist_art(conn: sqlite3.Connection | None, artist_id: int | None = None) -> dict[int, int]:
    """{artist_id: release_id}: the release whose cover stands for an artist, the one you own most of that has art.
    Artists without one are left out and keep their sprite."""
    if conn is None:
        return {}
    only, args = ("AND r.artist_id = ? ", (artist_id,)) if artist_id is not None else ("", ())
    try:
        rows = conn.execute("SELECT r.artist_id AS aid, r.id AS rid FROM file f JOIN track t ON t.recording_id = f.recording_id "
                            "JOIN release r ON r.id = t.release_id WHERE r.cover IS NOT NULL AND r.role = 'own' "
                            f"AND r.hidden_reason IS NULL {only}GROUP BY r.id ORDER BY COUNT(*), r.id", args).fetchall()
    except sqlite3.Error:
        return {}
    return {r["aid"]: r["rid"] for r in rows}        # sorted by how much you own: the last one of an artist wins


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
    elif sort in ("added", "played"):
        by = artist_added(conn) if sort == "added" else artist_plays(conn)
        rows.sort(key=lambda r: (-by.get(r["artist_id"], 0), r["artist"].lower()))
    return rows


def artist_added(conn: sqlite3.Connection) -> dict[int, int]:
    """{artist_id: when their newest file arrived, in seconds since 1970}."""
    return dict(conn.execute("SELECT artist_id, CAST(MAX(mtime) AS INTEGER) FROM file WHERE artist_id IS NOT NULL AND mtime > 0 GROUP BY 1").fetchall())


def artist_plays(conn: sqlite3.Connection) -> dict[int, int]:
    """{artist_id: plays in the last year}, for the artists ListenBrainz has counted; empty without it."""
    try:
        return dict(conn.execute("SELECT a.id, p.plays FROM artist_play p JOIN artist a ON a.norm_name = p.norm_name WHERE p.plays > 0").fetchall())
    except sqlite3.Error:
        return {}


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


_QUEUE_PLACE = re.compile(r"#(\d+)")  # a queued download's stage: "waiting in line (#3)"
_STAGE_COUNT = re.compile(r"(?<!peer )\b(\d+)\s*(?:/|of)\s*(\d+)")  # "downloading 3/12 - file": a manual download says how far it is ("peer 2 of 3" is not that)


def _job_extras(j: dict) -> dict:
    j["step"] = STAGES.index(j["stage"]) if j["stage"] in STAGES else None
    # a stage that is free text (not one of STAGES) may carry done/total: then a real bar, else the bar is indeterminate
    m = _STAGE_COUNT.search(j["stage"] or "") if j["step"] is None else None
    j["done"], j["total"] = (int(m.group(1)), int(m.group(2))) if m and int(m.group(2)) > 0 else (None, None)
    j["pct"] = min(100, j["done"] * 100 // j["total"]) if j["total"] else None
    j["stalled"] = j["state"] == "running" and j["idle"] > 600
    j["cancellable"] = j["kind"] == "fetch" and j["state"] in ("running", "queued")  # a manual download of `serve` (see inbox/server.py)
    j["cancelling"] = j["cancellable"] and (j["stage"] or "").startswith("cancelling")
    j["place"] = None  # 1-based place in the queue (queued downloads only; activity() fills it in)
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
    rank = 0
    for j in jobs:  # the place in line: the "#N" of the stage text when it has one, else the rank among the queued downloads by id
        if j["state"] == "queued" and j["kind"] == "fetch":
            rank += 1
            m = _QUEUE_PLACE.search(j["stage"] or "")
            j["place"] = int(m.group(1)) if m else rank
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
    return {"tidal": st["tidal"], "tidal_words": st["tidal_words"], "card": st["card"], "attention": len(box["cards"]),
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
    """Each registered card, newest first: when it was last seen, how its last sync went (from the event log) and what
    the picks would put on it (read-only: the same plan `cadence card plan` prints)."""
    if conn is None:
        return []
    from cadence.card import picks
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT uuid, label, capacity, budget, last_seen, "
            "CAST((julianday('now') - julianday(last_seen)) * 86400 AS INTEGER) AS seen_s FROM card "
            "ORDER BY last_seen DESC")]
        for r in rows:
            ev = conn.execute("SELECT at, data_json FROM event_log WHERE kind = 'card.sync' AND subject = ? "
                              "ORDER BY id DESC LIMIT 1", (r["uuid"],)).fetchone()
            try:
                d = json.loads(ev["data_json"] or "{}") if ev else None
            except ValueError:
                d = {}
            r["sync"] = ({**{k: d.get(k) for k in ("result", "free", "copied", "removed", "left", "legacy")}, "at": ev["at"]}
                         if d is not None else None)
            r["chosen"] = None
        if rows:
            p = picks.plan(conn)
            if p["budget"] and p["fits"]:
                for r in rows:
                    r["chosen"] = {"albums": len(p["fits"]), "bytes": p["bytes"], "budget": p["budget"]}
    except sqlite3.Error:
        return []
    return rows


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


CARD_RECENT_S = 6 * 3600  # a finished, failed or removed card stays on the page this long, then the panel goes quiet
_CARD_TAGS = {"waiting": "NEEDS YOU", "requested": "WORKING", "ready": "WORKING", "copying": "COPYING", "done": "DONE",
              "failed": "FAILED", "gone": "REMOVED"}


def card_session(conn: sqlite3.Connection | None) -> dict | None:
    """The card plugged into the Mac and how far its sync is, as plain words for the "Copying to the card" panel.
    None without a ledger or when the card tables cannot be read; state "none" (and show False) when there is nothing to
    say. Read-only: the answer comes from cadence.card.session.current()."""
    if conn is None:
        return None
    from cadence.card import picks, session
    try:
        c = session.current(conn)
    except sqlite3.Error:
        return None
    out = {"state": "none", "show": False, "active": False, "can_sync": False, "tag": "", "title": "", "status": "",
           "note": "", "label": "", "free": None, "capacity": None, "wait_min": None, "progress": None}
    if not c or (c["state"] in ("done", "failed", "gone") and (c["age"] or 0) > CARD_RECENT_S):
        return out
    st, msg = c["state"], (c["message"] or "").strip()
    out.update(state=st, show=True, active=bool(c["plugged"]), can_sync=st == "waiting", tag=_CARD_TAGS.get(st, ""),
               label=c["label"] or "Card", free=picks.human(c["free"]) if c["free"] is not None else None,
               capacity=picks.human(c["capacity"]) if c["capacity"] else None)
    if st == "waiting":
        out["title"] = "Card plugged in"
        out["status"] = "Press Sync to card and Cadence will build the files, then copy."
        left = c["wait_left"] or 0
        out["wait_min"] = max(1, -(-left // 60)) if left else 0
        # what a failed or restarted build left behind (the server's own words), not the helper's default silence
        out["note"] = msg if msg and msg != "preparing the files on the server" else ""
    elif st == "requested":
        out["title"] = "Getting the card ready"
        out["status"] = "Building the files on the server…"
    elif st == "ready":
        out["title"] = "Getting the card ready"
        out["status"] = "The files are ready. Copying starts in a moment."
    elif st == "copying":
        out["title"] = "Copying to the card"
        out["status"] = "Keep the card plugged in until this finishes."
        p = c["progress"]
        if p:
            done, total, bd, bt = p["done"] or 0, p["total"] or 0, p["bytes"] or 0, p["bytes_total"] or 0
            pct = min(100, round(100 * bd / bt)) if bt else min(100, round(100 * done / total)) if total else 0
            out["progress"] = {"done": done, "total": total, "pct": pct, "bytes": picks.human(bd),
                               "bytes_total": picks.human(bt) if bt else None,
                               "file": (p["file"] or "").replace("\\", "/").rsplit("/", 1)[-1],
                               "stale": (p["age_s"] or 0) > 90}  # the helper sends one every ~2 s: silence means it stopped
    elif st == "done":
        out["title"] = "Card synced"
        out["status"] = (msg.rstrip(".") + ". " if msg else "") + "Run Update media library on the player."
    elif st == "failed":
        out["title"] = "The copy did not finish"
        out["status"] = (msg.rstrip(".") + ". " if msg else "") + "Plug the card in again to retry."
    else:  # gone
        out["title"] = "The card was removed"
        out["status"] = (msg.rstrip(".") + ". " if msg else "") + "Plug it in again to sync."
    return out


def artist_index(conn: sqlite3.Connection | None) -> list[dict]:
    """Small list for the search (Ctrl K): id, name, how much is missing, and a release whose cover stands for them."""
    if conn is None:
        return []
    try:
        art = dict(conn.execute("SELECT artist_id, MAX(id) FROM release WHERE cover IS NOT NULL GROUP BY artist_id").fetchall())
    except sqlite3.Error:
        art = {}
    return [{"id": r["artist_id"], "name": r["artist"], "owned": r["recordings_owned"],
             "total": r["recordings_total"], "missing": r["missing"], "cover": art.get(r["artist_id"], 0)} for r in report.library_summary(conn)]


def random_artist(conn: sqlite3.Connection | None) -> int | None:
    """'Cast a net': a random artist that has something missing, else any artist."""
    import random
    rows = artist_index(conn)
    pool = [r for r in rows if r["missing"]] or rows
    return random.choice(pool)["id"] if pool else None


# ---- Add: find an album (library side; the catalogue side is forwarded to `cadence serve`, see serve_link.py) ----

FIND_SCAN_MAX = 3000   # ledger releases looked at for one search (the text filter runs in Python after a LIKE prefilter)
FIND_MAX = 48          # releases shown


def _like(token: str) -> str:
    return "%" + token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def find_releases(conn: sqlite3.Connection | None, q: str = "", artist: str | None = None, album: str | None = None,
                  limit: int = FIND_MAX) -> list[dict]:
    """Ledger releases (role own, not hidden) for the Add page, editions of one album folded into one row (the edition you
    own most of). Free text `q` must have every word in "artist title"; with `artist` (and `album`) the artist must be that
    artist (same normalised name) and the title must hold the album's words. Each row: id, title, artist, artist_id, date,
    year, type, editions, key (catalog.suggest.album_key, to drop the same album from the catalogue results) and the
    ownership dot fields (own: all/some/none, owned, total, q, q_label)."""
    from cadence.catalog.suggest import album_key
    from cadence.identity.normalize import fold, norm_artist
    if conn is None:
        return []
    want_artist = norm_artist(artist) if artist else ""
    words = fold(album if artist else q).split() if (album or not artist) else []
    probe = max(words, key=len) if words else want_artist
    if not probe:
        return []
    col = "a.norm_name" if not words else ("r.norm_title" if artist else None)
    if col:
        where, args = f"{col} LIKE ? ESCAPE '\\'", [_like(probe)]
    else:
        where, args = "(r.norm_title LIKE ? ESCAPE '\\' OR a.norm_name LIKE ? ESCAPE '\\')", [_like(probe)] * 2
    rows = conn.execute(
        "SELECT r.id, r.title, r.type, r.release_date AS date, a.id AS artist_id, a.name AS artist FROM release r "
        f"JOIN artist a ON a.id = r.artist_id WHERE r.role = 'own' AND r.hidden_reason IS NULL AND {where} "
        "ORDER BY r.id LIMIT ?", args + [FIND_SCAN_MAX]).fetchall()
    hits = []
    for r in rows:
        if want_artist and norm_artist(r["artist"]) != want_artist:
            continue
        text = fold(f"{r['title']}" if artist else f"{r['artist']} {r['title']}").split()
        if words and not all(any(t.startswith(w) for t in text) for w in words):
            continue
        hits.append(dict(r))
    facts = _release_facts(conn, [h["id"] for h in hits])
    groups: dict[tuple, dict] = {}
    for h in hits:
        h.update(_dot(facts[h["id"]]))
        h["year"] = (h["date"] or "")[:4] or None
        h["key"] = "|".join(album_key(h["artist"], h["title"]))
        g = groups.get((h["artist_id"], h["key"]))
        if g is None:
            groups[(h["artist_id"], h["key"])] = {**h, "editions": 1}
            continue
        g["editions"] += 1
        if (h["owned"], h["q"] or 0, h["total"]) > (g["owned"], g["q"] or 0, g["total"]):
            groups[(h["artist_id"], h["key"])] = {**h, "editions": g["editions"]}
    out = list(groups.values())
    if album:  # a picked album: the album itself (any edition) when the ledger has it, not every title that holds its words
        same = [h for h in out if h["key"].split("|", 1)[1] == album_key("", album)[1]]
        out = same or out
    fq = fold(album or q or "")

    def rank(h):
        exact = fold(h["title"]) == fq or fold(f"{h['artist']} {h['title']}") == fq
        return (not exact, {"album": 0, "ep": 1, "compilation": 2, "single": 3}.get(h["type"], 4), len(h["title"]),
                -(int(h["year"] or 0)))
    out.sort(key=rank)
    return out[:limit]


def find_artists(conn: sqlite3.Connection | None, q: str, limit: int = 4) -> list[dict]:
    """Ledger artists whose name holds every word of q (a name that starts with it first): id, name, releases."""
    from cadence.identity.normalize import fold, norm_artist
    if conn is None or not fold(q):
        return []
    words = fold(q).split()
    rows = conn.execute("SELECT a.id, a.name, (SELECT COUNT(*) FROM release r WHERE r.artist_id = a.id AND r.role = 'own' "
                        "AND r.hidden_reason IS NULL) AS releases FROM artist a WHERE a.norm_name LIKE ? ESCAPE '\\' LIMIT 400",
                        (_like(max(words, key=len)),)).fetchall()
    fq, nq = fold(q), norm_artist(q)
    out = [dict(r) for r in rows if all(any(t.startswith(w) for t in fold(r["name"]).split()) for w in words)]
    out.sort(key=lambda r: (norm_artist(r["name"]) != nq, not fold(r["name"]).startswith(fq), -r["releases"], r["name"].lower()))
    return out[:limit]


def photo_ref(conn: sqlite3.Connection | None, artist_id: int) -> str | None:
    """"artist/<id>", the picture name the page asks /cover/ for when this artist can have a photo (they have a MusicBrainz
    id), else None."""
    row = conn.execute("SELECT mbid FROM artist WHERE id = ?", (artist_id,)).fetchone() if conn is not None else None
    return f"artist/{artist_id}" if row and row["mbid"] else None


def add_suggest_library(conn: sqlite3.Connection | None, q: str, photos: bool = False) -> list[dict]:
    """The instant half of the Add page's type-ahead: up to 5 albums and 3 artists already in the ledger."""
    out = [{"kind": "album", "title": r["title"], "artist": r["artist"], "year": r["year"], "type": r["type"],
            "key": r["key"], "own": r["own"], "owned": r["owned"], "total": r["total"], "id": r["id"]}
           for r in find_releases(conn, q, limit=5)]
    out += [{"kind": "artist", "name": a["name"], "id": a["id"], "releases": a["releases"], "art_id": (photos and photo_ref(conn, a["id"])) or artist_cover(conn, a["id"])}
            for a in find_artists(conn, q, 3)]
    return out


def artist_cover(conn: sqlite3.Connection | None, artist_id: int) -> int | None:
    """A release of this artist whose cover the page can show (the one you own most of, with a cover id first), or None."""
    if conn is None:
        return None
    row = conn.execute("SELECT rel.id FROM release rel WHERE rel.artist_id = ? AND rel.role = 'own' "
                       "ORDER BY (rel.cover IS NOT NULL) DESC, (SELECT COUNT(*) FROM track t JOIN file f ON f.recording_id = t.recording_id "
                       "WHERE t.release_id = rel.id) DESC, rel.release_date DESC, rel.id LIMIT 1", (artist_id,)).fetchone()
    return row[0] if row else None


def add_downloads(conn: sqlite3.Connection | None) -> dict:
    """The Add page's downloads strip: downloads running or waiting (the serve download line's `job` rows) and the last
    few that finished. {"jobs": [...], "recent": [...], "busy": bool}; each job as on the Activity page."""
    act = activity(conn, limit=12)
    jobs = [j for j in act["jobs"] if j["kind"] == "fetch"]
    recent = [j for j in act["recent"] if j["kind"] == "fetch"][:4]
    return {"jobs": jobs, "recent": recent, "busy": bool(act["jobs"]), "stages": act["stages"]}


def fold_eq(a: str | None, b: str | None) -> bool:
    """The same artist name once normalised ("The Beatles" == "beatles")."""
    from cadence.identity.normalize import norm_artist
    return bool(a and b) and norm_artist(a) == norm_artist(b)
