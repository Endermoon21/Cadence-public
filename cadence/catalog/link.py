"""Links your library files to catalog recordings. It never touches match='manual'."""
from __future__ import annotations

import json
import sqlite3

from cadence.identity.distance import FileInfo, RecInfo, ReleaseSlot, parse_index
from cadence.identity.matcher import AmbiguousMatch, FileFacts, RecCandidate, match_file
from cadence.identity.normalize import fold, norm_title
from cadence.ledger import db

HOLD_KEY = "link.hold_files"  # setting: JSON array of file ids that link never touches
DISTANCE_EVENT = "link.distance"          # event_log kind: what `link --distance --execute` linked (the audit)
DISTANCE_UNDO_EVENT = "link.distance_undo"
AUDIT_CAP = 2000                          # most file links one audit event lists


_OWN = ("SELECT id FROM recording WHERE artist_id = ?1 UNION SELECT t.recording_id FROM track t "
        "JOIN release r ON r.id = t.release_id WHERE r.artist_id = ?1")


def _candidates(conn: sqlite3.Connection, artist_id: int, with_distance: bool = False) -> list[RecCandidate]:
    """Recordings of the artist's own releases or credited to them. Recordings are shared by ISRC across
    artists (a collab single and the other artist's album), so recording.artist_id alone is not enough.
    `with_distance` also loads what the distance tier compares (titles, artist names and aliases, release slots)."""
    releases: dict[int, set[str]] = {}
    for r in conn.execute("SELECT t.recording_id, rel.norm_title FROM track t "
                          "JOIN release rel ON rel.id = t.release_id WHERE t.recording_id IN "
                          "(SELECT id FROM recording WHERE artist_id = ?1 UNION "
                          " SELECT t2.recording_id FROM track t2 JOIN release r2 ON r2.id = t2.release_id "
                          " WHERE r2.artist_id = ?1)", (artist_id,)):
        releases.setdefault(r["recording_id"], set()).add(r["norm_title"])
    info = _distance_info(conn, artist_id) if with_distance else {}
    return [RecCandidate(r["id"], r["isrc"], r["norm_title"], r["duration_s"],
                         frozenset(releases.get(r["id"], ())), r["cid"], info.get(r["id"]))
            for r in conn.execute("SELECT id, isrc, norm_title, duration_s, COALESCE(canon_id, id) AS cid "
                                  "FROM recording WHERE id IN "
                                  "(SELECT id FROM recording WHERE artist_id = ?1 UNION "
                                  " SELECT t.recording_id FROM track t JOIN release r ON r.id = t.release_id "
                                  " WHERE r.artist_id = ?1) ORDER BY id", (artist_id,))]


def _names(conn: sqlite3.Connection, artist_id: int) -> list[str]:
    """An artist's name and every alias of it (alias_norm is already normalised; the distance folds both anyway)."""
    row = conn.execute("SELECT name FROM artist WHERE id = ?", (artist_id,)).fetchone()
    return ([row["name"]] if row else []) + [r["alias_norm"] for r in conn.execute(
        "SELECT alias_norm FROM artist_alias WHERE artist_id = ? ORDER BY alias_norm", (artist_id,))]


def _distance_info(conn: sqlite3.Connection, artist_id: int) -> dict[int, RecInfo]:
    slots: dict[int, list[ReleaseSlot]] = {}
    for r in conn.execute(
            "SELECT t.recording_id, rel.title, t.disc, t.number, (SELECT COUNT(*) FROM track t3 "
            "WHERE t3.release_id = t.release_id AND (t3.disc < t.disc OR (t3.disc = t.disc AND t3.number <= t.number))) "
            "AS overall FROM track t JOIN release rel ON rel.id = t.release_id WHERE t.recording_id IN "
            f"({_OWN}) ORDER BY rel.id, t.disc, t.number", (artist_id,)):
        slots.setdefault(r["recording_id"], []).append(ReleaseSlot(r["title"], r["disc"], r["number"], r["overall"]))
    owner = _names(conn, artist_id)
    names: dict[int, list[str]] = {}
    out = {}
    for r in conn.execute(f"SELECT id, title, version, artist_id, duration_s, COALESCE(canon_id, id) AS cid "
                          f"FROM recording WHERE id IN ({_OWN}) ORDER BY id", (artist_id,)):
        if r["artist_id"] not in names:
            names[r["artist_id"]] = _names(conn, r["artist_id"])
        title = r["title"]
        if r["version"] and fold(r["version"]) not in fold(title):
            title = f"{title} ({r['version']})"
        out[r["id"]] = RecInfo(r["id"], r["cid"], title, r["duration_s"],
                               tuple(dict.fromkeys([*names[r["artist_id"]], *owner])), tuple(slots.get(r["id"], ())))
    return out


def file_info(f) -> FileInfo:
    """The distance tier's view of a `file` row (needs tag_title, tag_artist, tag_albumartist, tag_album, duration_s,
    tag_track, tag_disc)."""
    return FileInfo(f["tag_title"] or "", tuple(x for x in (f["tag_artist"], f["tag_albumartist"]) if x),
                    f["tag_album"] or None, f["duration_s"], parse_index(f["tag_track"]), parse_index(f["tag_disc"]))


def held_files(conn: sqlite3.Connection) -> list[int]:
    """The file ids on the hold list (sorted, once each). A missing, empty or malformed setting is no holds."""
    try:
        ids = json.loads(db.get_setting(conn, HOLD_KEY) or "[]")
    except (TypeError, ValueError):
        return []
    return sorted({i for i in ids if type(i) is int}) if isinstance(ids, list) else []


def set_held_files(conn: sqlite3.Connection, ids) -> None:
    """Store the hold list (the caller commits)."""
    db.set_setting(conn, HOLD_KEY, json.dumps(sorted(set(ids))))


def link_files(conn: sqlite3.Connection, artist_id: int | None = None, rematch: bool = False,
               distance: bool = False) -> dict:
    """Match unmatched files (`rematch`: every file that is not manual) to recordings. Files on the hold list are left
    exactly as they are, with no review row, and counted as `held`.

    `distance` (off unless asked for) adds the last-resort distance tier for files that have no link yet and that no
    other tier matched; a strong result is stored as match='fuzzy' (the match CHECK has no 'distance' and there is no
    migration), counted under stats['distance'] (that key exists only when enabled), score = 1 - distance. Medium
    results are never stored (link_review has no 'close' reason): see `cadence link --distance-report`.
    stats['distance_links'] (with `distance`) lists what the tier linked, `{file_id, recording_id, distance}` (at most
    AUDIT_CAP; stats['distance'] is the true count). A file that already has a link keeps it when the distance tier
    still points at the same recording cluster (stats['distance_kept'], no review row); when it points elsewhere or
    nowhere the link is kept and queued as 'no_longer_matches', as without `distance`."""
    where = "match != 'manual'" if rematch else "match = 'unmatched'"
    args: list = []
    if artist_id is not None:
        where += " AND artist_id = ?"
        args.append(artist_id)
    files = conn.execute(f"SELECT id, artist_id, recording_id, tag_title, tag_album, tag_isrc, duration_s, "
                         f"tag_artist, tag_albumartist, tag_track, tag_disc FROM file "
                         f"WHERE artist_id IS NOT NULL AND {where} ORDER BY artist_id, id", args).fetchall()
    held = set(held_files(conn))  # read once per call
    kept = [f for f in files if f["id"] not in held]
    stats = {"files": len(kept), "isrc": 0, "fuzzy": 0, "unmatched": 0, "ambiguous": 0,
             "no_longer_matches": 0, "held": len(files) - len(kept)}
    if distance:
        stats.update(distance=0, distance_kept=0, distance_links=[])
    files = kept
    cands: dict[int, list[RecCandidate]] = {}
    for f in files:
        if f["artist_id"] not in cands:
            cands[f["artist_id"]] = _candidates(conn, f["artist_id"], distance)
        m = match_file(FileFacts(f["tag_title"] or "", f["duration_s"], f["tag_isrc"], f["tag_album"],
                                 file_info(f) if distance else None), cands[f["artist_id"]], distance=distance)
        if m is not None and not isinstance(m, AmbiguousMatch) and m.method == "distance" \
                and f["recording_id"] is not None:
            # a file that already has a link is never re-linked by the distance tier: it keeps its link when the tier
            # agrees (same recording cluster, the row stays exactly as it is) and otherwise it is a link that stopped
            # matching, as before
            cluster = {c.recording_id: c.cluster_key for c in cands[f["artist_id"]]}
            if f["recording_id"] in cluster and cluster[f["recording_id"]] == cluster[m.recording_id]:
                stats["distance_kept"] += 1
                conn.execute("DELETE FROM link_review WHERE file_id = ?", (f["id"],))
                continue
            m = None
        if isinstance(m, AmbiguousMatch):
            # Never guess between recordings: leave the file unlinked and queue it for review. A file that already
            # has a link keeps it (a tie must not take away what the user owns); the review row shows the tie.
            stats["ambiguous"] += 1
            by_id = {c.recording_id: c for c in cands[f["artist_id"]]}
            if f["recording_id"] is None:
                conn.execute("UPDATE file SET recording_id = NULL, match = 'unmatched', match_score = NULL "
                             "WHERE id = ?", (f["id"],))
            conn.execute("INSERT OR REPLACE INTO link_review(file_id, reason, candidates) VALUES (?, 'ambiguous', ?)",
                         (f["id"], json.dumps([{"recording_id": i, "norm_title": by_id[i].norm_title,
                                                "duration_s": by_id[i].duration_s, "score": m.score}
                                               for i in m.recording_ids])))
            continue
        conn.execute("DELETE FROM link_review WHERE file_id = ?", (f["id"],))
        if m is None and f["recording_id"] is not None:
            # A link that stops matching is never dropped silently: keep it (ownership stays) and queue a review.
            stats["no_longer_matches"] += 1
            same = [c for c in cands[f["artist_id"]] if c.norm_title == norm_title(f["tag_title"] or "")]
            conn.execute("INSERT OR REPLACE INTO link_review(file_id, reason, candidates) "
                         "VALUES (?, 'no_longer_matches', ?)",
                         (f["id"], json.dumps([{"recording_id": c.recording_id, "norm_title": c.norm_title,
                                                "duration_s": c.duration_s, "score": None} for c in same])))
            continue
        if m is None:
            stats["unmatched"] += 1
            conn.execute("UPDATE file SET recording_id = NULL, match = 'unmatched', match_score = NULL "
                         "WHERE id = ?", (f["id"],))
            continue
        stats[m.method] += 1
        if m.method == "distance" and len(stats["distance_links"]) < AUDIT_CAP:
            stats["distance_links"].append({"file_id": f["id"], "recording_id": m.recording_id,
                                            "distance": round(1 - m.score, 4)})
        conn.execute("UPDATE file SET recording_id = ?, match = ?, match_score = ? WHERE id = ?",
                     (m.recording_id, "fuzzy" if m.method == "distance" else m.method, m.score, f["id"]))
    stats["matched"] = stats["isrc"] + stats["fuzzy"] + stats.get("distance", 0)
    conn.commit()
    return stats


def distance_undo(conn: sqlite3.Connection, event_id: int, dry_run: bool = True) -> dict:
    """Reverse one `link --distance --execute` audit event (kind 'link.distance'): every file it linked goes back to
    match='unmatched', recording_id NULL, but only while it is still linked to the recording the event recorded (a file
    that was relinked, matched by hand or unlinked since is left alone and counted as skipped). `dry_run` (the default)
    only counts. Raises ValueError for an unknown event or one that is already undone. Commits when it writes."""
    row = conn.execute("SELECT data_json FROM event_log WHERE id = ? AND kind = ?", (event_id, DISTANCE_EVENT)).fetchone()
    if row is None:
        raise ValueError(f"event {event_id} is not a distance link event")
    for r in conn.execute("SELECT data_json FROM event_log WHERE kind = ?", (DISTANCE_UNDO_EVENT,)):
        try:
            undone = json.loads(r["data_json"] or "{}").get("event_id")
        except ValueError:
            continue
        if undone == event_id:
            raise ValueError(f"event {event_id} is already undone")
    data = json.loads(row["data_json"] or "{}")
    links = data.get("links") or []
    res = {"event_id": event_id, "listed": len(links), "total": data.get("total", len(links)), "files": 0,
           "skipped": 0, "dry_run": dry_run}
    for e in links:
        where = "id = ? AND recording_id = ? AND match = 'fuzzy'"
        if dry_run:
            n = conn.execute(f"SELECT COUNT(*) FROM file WHERE {where}", (e["file_id"], e["recording_id"])).fetchone()[0]
        else:
            n = conn.execute(f"UPDATE file SET recording_id = NULL, match = 'unmatched', match_score = NULL WHERE {where}",
                             (e["file_id"], e["recording_id"])).rowcount
        res["files"] += n
        res["skipped"] += 1 - n
    if not dry_run:
        db.log_event(conn, DISTANCE_UNDO_EVENT, data.get("artist"),
                     f"link --distance undo of event {event_id}: {res['files']} file(s) back to unmatched, "
                     f"{res['skipped']} skipped (changed since)", {"event_id": event_id, **res})
        conn.commit()
    return res
