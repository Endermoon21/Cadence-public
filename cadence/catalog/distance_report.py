"""`cadence link --distance-report`: what the distance tier would say about every unlinked file.

It's read-only (only SELECTs, never writes, never commits). Files the existing tiers would match are counted separately,
so the verdict counts are about the files the distance tier would actually decide on.
"""
from __future__ import annotations

import sqlite3

import posixpath

from cadence.catalog.link import _candidates, file_info, held_files
from cadence.identity import distance as dist
from cadence.identity.matcher import AmbiguousMatch, FileFacts, match_file
from cadence.identity.normalize import norm_title

BINS = (0.04, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.75, 1.0)   # upper edges, inclusive
NO_CATALOGUE = "artist not in catalogue"


def _bin(d: float) -> int:
    return next((i for i, edge in enumerate(BINS) if d <= edge + 1e-9), len(BINS) - 1)


def distance_report(conn: sqlite3.Connection, artist_id: int | None = None, limit: int = 10) -> dict:
    where, args = "match = 'unmatched'", []
    if artist_id is not None:
        where += " AND artist_id = ?"
        args.append(artist_id)
    rows = conn.execute(f"SELECT * FROM file WHERE {where} ORDER BY artist_id, id", args).fetchall()
    held = set(held_files(conn))
    counts = {"strong": 0, "medium": 0, "none": 0}
    other = {"files": len(rows), "held": 0, "no_artist": 0, "linked_by_tiers": 0, "ambiguous_by_tiers": 0}
    hist = [0] * len(BINS)
    examples: dict[str, list[dict]] = {"strong": [], "medium": [], "none": []}
    no_catalogue: dict[str, int] = {}
    artists: dict[int, tuple[list, str]] = {}
    for f in rows:
        if f["id"] in held:
            other["held"] += 1
            continue
        if f["artist_id"] is None:
            other["no_artist"] += 1
            continue
        aid = f["artist_id"]
        if aid not in artists:
            name = conn.execute("SELECT name FROM artist WHERE id = ?", (aid,)).fetchone()["name"]
            artists[aid] = (_candidates(conn, aid, True), name)
        cands, aname = artists[aid]
        facts = FileFacts(f["tag_title"] or "", f["duration_s"], f["tag_isrc"], f["tag_album"], file_info(f))
        m = match_file(facts, cands)   # distance tier off: what the existing tiers say first
        if isinstance(m, AmbiguousMatch):
            other["ambiguous_by_tiers"] += 1
            continue
        if m is not None:
            other["linked_by_tiers"] += 1
            continue
        ms = dist.best_matches(facts.dist, [c.dist for c in cands if c.dist is not None])
        ex = {"file_id": f["id"], "path": f["path"], "folder": posixpath.dirname(f["path"]), "artist": aname,
              "tags": {"title": f["tag_title"], "artist": f["tag_artist"], "albumartist": f["tag_albumartist"],
                       "album": f["tag_album"], "track": f["tag_track"], "disc": f["tag_disc"],
                       "duration_s": f["duration_s"]}}
        if not ms:
            counts["none"] += 1
            no_catalogue[aname] = no_catalogue.get(aname, 0) + 1
            examples["none"].append({**ex, "distance": None, "best": None, "reason": NO_CATALOGUE})
            continue
        top = ms[0]
        by_id = {c.dist.recording_id: c.dist for c in cands if c.dist is not None}
        rec = by_id[top.recording_id]
        counts[top.verdict] += 1
        hist[_bin(top.distance)] += 1
        examples[top.verdict].append({
            **ex, "distance": round(top.distance, 4), "reason": top.reason or "",
            "guards": list(top.guards), "parts": {k: round(v, 3) for k, v in top.parts.items()},
            "best": {"recording_id": rec.recording_id, "title": rec.title, "artist": rec.names[0] if rec.names else None,
                     "release": top.release or (rec.releases[0].title if rec.releases else None),
                     "duration_s": rec.duration_s},
            "runner_up": ({"recording_id": ms[1].recording_id, "distance": round(ms[1].distance, 4)}
                          if len(ms) > 1 else None)})
    for v, lst in examples.items():   # nearest first; a catalogue-less artist has no distance, sort it last
        lst.sort(key=lambda e: (e["distance"] is None, e["distance"] or 0.0, e["path"]))
        del lst[max(0, limit):]
    split = _linked_split(conn, artist_id, held, artists, limit)
    return {"counts": counts, **other, "linked_split": split, "histogram": [{"max_distance": e, "count": n} for e, n in zip(BINS, hist)],
            "thresholds": {"strong": dist.STRONG, "medium": dist.MEDIUM, "gap": dist.GAP},
            "artist_not_in_catalogue": dict(sorted(no_catalogue.items(), key=lambda kv: (-kv[1], kv[0]))),
            "examples": examples}


def _linked_split(conn, artist_id, held, artists, limit) -> dict:
    """Files that ARE linked (isrc / fuzzy / manual), by how they were linked: how many also have a same-title recording of
    the same artist in a *different* cluster within 2 s / 10 s of the file's length (the link is to one cluster, an equally
    good twin sits in another: the size of the grouping-widening question). Read-only."""
    where, args = "recording_id IS NOT NULL AND artist_id IS NOT NULL AND match != 'unmatched'", []
    if artist_id is not None:
        where += " AND artist_id = ?"
        args.append(artist_id)
    by = {}
    examples: list[dict] = []
    for f in conn.execute(f"SELECT * FROM file WHERE {where} ORDER BY artist_id, id", args):
        if f["id"] in held:
            continue
        aid = f["artist_id"]
        if aid not in artists:
            artists[aid] = (_candidates(conn, aid, True), conn.execute("SELECT name FROM artist WHERE id = ?",
                                                                       (aid,)).fetchone()["name"])
        cands = artists[aid][0]
        row = conn.execute("SELECT COALESCE(canon_id, id) AS cid FROM recording WHERE id = ?",
                           (f["recording_id"],)).fetchone()
        mine = row["cid"] if row else f["recording_id"]
        t = by.setdefault(f["match"], {"linked": 0, "other_cluster_2s": 0, "other_cluster_10s": 0})
        t["linked"] += 1
        title = norm_title(f["tag_title"] or "")
        gaps = [abs(f["duration_s"] - c.duration_s) for c in cands
                if f["duration_s"] is not None and c.duration_s is not None and c.norm_title == title
                and c.cluster_key != mine]
        if gaps and min(gaps) <= 10:
            t["other_cluster_10s"] += 1
            t["other_cluster_2s"] += min(gaps) <= 2
            if len(examples) < limit:
                twin = min((c for c in cands if c.norm_title == title and c.cluster_key != mine
                            and f["duration_s"] is not None and c.duration_s is not None),
                           key=lambda c: (abs(f["duration_s"] - c.duration_s), c.recording_id))
                examples.append({"file_id": f["id"], "path": f["path"], "folder": posixpath.dirname(f["path"]),
                                 "match": f["match"], "linked_recording": f["recording_id"],
                                 "twin_recording": twin.recording_id, "gap_s": round(min(gaps), 2)})
    return {"by_match": dict(sorted(by.items())), "examples": examples}


def format_distance_report(r: dict) -> str:
    c, t = r["counts"], r["thresholds"]
    out = [f"link --distance-report: {r['files']} unlinked file(s); read-only, nothing written",
           f"  strong (<= {t['strong']}, would auto-link with --distance --execute): {c['strong']}",
           f"  medium (<= {t['medium']}, report only: no review reason exists for it): {c['medium']}",
           f"  none (> {t['medium']} or no candidates): {c['none']}"]
    skipped = [f"{r[k]} {k.replace('_', ' ')}" for k in ("linked_by_tiers", "ambiguous_by_tiers", "no_artist", "held") if r[k]]
    if skipped:
        out.append("  not counted above: " + ", ".join(skipped) + " (the existing tiers decide those)")
    out.append("best distance per file (files with at least one candidate):")
    top = max([h["count"] for h in r["histogram"]] + [1])
    lo = 0.0
    for h in r["histogram"]:
        out.append(f"  {lo:>4.2f} - {h['max_distance']:<4.2f} {h['count']:>5}  {'#' * round(30 * h['count'] / top)}")
        lo = h["max_distance"]
    if r["artist_not_in_catalogue"]:
        out.append(f"{NO_CATALOGUE} (no recordings at all; likely live albums / compilations): "
                   + ", ".join(f"{a} ({n})" for a, n in r["artist_not_in_catalogue"].items()))
    for v in ("strong", "medium", "none"):
        ex = r["examples"][v]
        if not ex:
            continue
        out.append(f"{v}: top {len(ex)} of {c[v]}")
        for e in ex:
            tg = e["tags"]
            out.append(f"  {e['path']}")
            out.append(f"    folder: {e['folder'] or '.'}")
            out.append(f"    tags: {tg['title']!r} / {tg['artist'] or tg['albumartist']!r} / {tg['album']!r} / "
                       f"#{tg['track'] or '-'} disc {tg['disc'] or '-'} / {tg['duration_s']}s")
            b = e["best"]
            if b is None:
                out.append(f"    best: none ({e['reason']})")
                continue
            note = "".join(f"  [{x}]" for x in (e["reason"], *e["guards"]) if x)
            out.append(f"    best: d={e['distance']:.4f}  {b['title']!r} / {b['artist']!r} / {b['release']!r} / "
                       f"{b['duration_s']}s  (recording {b['recording_id']}){note}")
    ls = r["linked_split"]
    out.append("linked files with a same-title recording of the same artist in another cluster (gap = length difference):")
    for m, t in ls["by_match"].items():
        out.append(f"  {m}: {t['linked']} linked, {t['other_cluster_2s']} within 2 s, {t['other_cluster_10s']} within 10 s")
    for e in ls["examples"]:
        out.append(f"    {e['path']} ({e['match']}): linked {e['linked_recording']}, twin {e['twin_recording']}, "
                   f"gap {e['gap_s']}s")
    return "\n".join(out)
