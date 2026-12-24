"""A local model's suggestions for the files `cadence link` wouldn't guess about (link_review).

For each review row the model sees the file's tags, path and length, plus each candidate recording and the releases
it's on. It can pick one candidate or none.

Then the pick gets checked against hard facts, and it's dropped if it fails any of them. First, it has to be one of the
candidates. Second, if both sides have an ISRC, they have to agree. Last off, the lengths have to be within 3 s. What
survives is stored as a pending suggestion. Nothing in the ledger changes until you accept it.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

from cadence.assist.llm import LLMError
from cadence.ledger.db import log_event

DURATION_TOLERANCE_S = 3
SYSTEM = ("You match one audio file from a personal music library to the recording it is, choosing only among the "
          "numbered candidates given. Use the file's title, album, track number, path and length. Different versions "
          "(live, remix, demo, acoustic, remaster of a different take) are different recordings. If no candidate "
          "clearly fits, choose null. Answer with JSON only: "
          '{"recording_id": <one candidate id or null>, "confidence": <0..1>, "reason": "<one short sentence>"}')


def _isrc(code: str | None) -> str:
    return re.sub(r"[\s-]", "", code or "").upper()


def _candidate_facts(conn, rec_id: int) -> dict:
    r = conn.execute("SELECT id, title, variant, isrc, duration_s FROM recording WHERE id = ?", (rec_id,)).fetchone()
    on = [f"{t['rtitle']} ({(t['release_date'] or '')[:4] or '?'}, {t['type']}) track {t['disc']}-{t['number']}"
          for t in conn.execute("SELECT rel.title AS rtitle, rel.release_date, rel.type, t.disc, t.number FROM track t "
                                "JOIN release rel ON rel.id = t.release_id WHERE t.recording_id = ? "
                                "ORDER BY rel.release_date LIMIT 6", (rec_id,))]
    return {"id": r["id"], "title": r["title"], "version": r["variant"], "isrc": r["isrc"],
            "length_s": r["duration_s"], "on": on} if r else {}


def _prompt(f, cands: list[dict]) -> str:
    file_facts = {"path": f["path"], "title": f["tag_title"], "album": f["tag_album"], "album_artist": f["tag_albumartist"],
                  "track": f["tag_track"], "disc": f["tag_disc"], "isrc": f["tag_isrc"],
                  "length_s": round(f["duration_s"]) if f["duration_s"] else None}
    return json.dumps({"file": file_facts, "candidates": cands}, ensure_ascii=False)


def check(f, pick: dict | None) -> str | None:
    """Why the model's pick contradicts the file (None when it does not)."""
    if pick is None:
        return None
    if f["tag_isrc"] and pick.get("isrc") and _isrc(f["tag_isrc"]) != _isrc(pick["isrc"]):
        return "ISRC differs"
    if f["duration_s"] and pick.get("length_s") and abs(f["duration_s"] - pick["length_s"]) > DURATION_TOLERANCE_S:
        return "length differs by more than 3 s"
    return None


def suggest(conn: sqlite3.Connection, llm, artist_id: int | None = None, limit: int | None = None,
            progress=None) -> dict:
    """Ask the model about review rows that have no pending suggestion yet. Returns counts: suggested, none (the model
    chose no candidate), rejected (its answer failed a check), errors."""
    rows = conn.execute(
        "SELECT f.*, lr.candidates FROM link_review lr JOIN file f ON f.id = lr.file_id "
        "WHERE (?1 IS NULL OR f.artist_id = ?1) AND NOT EXISTS (SELECT 1 FROM assist_suggestion s WHERE s.file_id = f.id "
        "AND s.kind = 'link' AND s.state = 'pending') ORDER BY f.path", (artist_id,)).fetchall()
    rows = rows[:limit] if limit else rows
    out = {"asked": 0, "suggested": 0, "none": 0, "rejected": 0, "errors": 0}
    for f in rows:
        cands = [c for c in (_candidate_facts(conn, c["recording_id"]) for c in json.loads(f["candidates"])) if c]
        if not cands:
            continue
        out["asked"] += 1
        try:
            ans = llm.json(SYSTEM, _prompt(f, cands))
        except LLMError as exc:
            out["errors"] += 1
            if progress:
                progress(f["path"], f"error: {exc}")
            continue
        rid, by_id = ans.get("recording_id"), {c["id"]: c for c in cands}
        if isinstance(rid, str) and rid.strip().isdigit():
            rid = int(rid)
        pick = by_id.get(rid) if isinstance(rid, int) else None
        if rid is not None and pick is None:
            problem = "not one of the candidates"
        else:
            problem = check(f, pick)
        reason = str(ans.get("reason") or "").strip()[:300] or "no reason given"
        try:
            conf = max(0.0, min(1.0, float(ans.get("confidence"))))
        except (TypeError, ValueError):
            conf = None
        if problem:
            out["rejected"] += 1
            log_event(conn, "assist.rejected", f["path"], f"Model suggestion for {f['path']} dropped: {problem}",
                      {"file_id": f["id"], "answer": ans, "problem": problem, "model": llm.model})
            conn.commit()
            if progress:
                progress(f["path"], f"dropped ({problem})")
            continue
        conn.execute("INSERT INTO assist_suggestion(kind, file_id, recording_id, confidence, reason, model) "
                     "VALUES ('link', ?, ?, ?, ?, ?)", (f["id"], pick["id"] if pick else None, conf, reason, llm.model))
        conn.commit()
        out["suggested" if pick else "none"] += 1
        if progress:
            progress(f["path"], (f"-> {pick['id']} {pick['title']}" if pick else "-> none of them") +
                     (f" ({conf:.0%})" if conf is not None else "") + f": {reason}")
    return out


def pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT s.*, f.path, r.title AS rec_title FROM assist_suggestion s JOIN file f ON f.id = s.file_id "
                        "LEFT JOIN recording r ON r.id = s.recording_id WHERE s.state = 'pending' AND s.kind = 'link' "
                        "ORDER BY f.path"
                        ).fetchall()


class NotApplicable(Exception):
    pass


def accept(conn: sqlite3.Connection, sid: int) -> str:
    """Apply a pending link suggestion: the file is linked to that recording as match='manual' (which `link` never
    changes) and its review row is cleared. Only the ledger changes; no file is touched."""
    s = conn.execute("SELECT * FROM assist_suggestion WHERE id = ?", (sid,)).fetchone()
    if s is None or s["state"] != "pending":
        raise NotApplicable("no pending suggestion with that id")
    if s["recording_id"] is None:
        raise NotApplicable("this suggestion is 'none of the candidates'; dismiss it or link by hand")
    review = conn.execute("SELECT candidates FROM link_review WHERE file_id = ?", (s["file_id"],)).fetchone()
    if review is None or s["recording_id"] not in {c["recording_id"] for c in json.loads(review["candidates"])}:
        conn.execute("UPDATE assist_suggestion SET state = 'stale' WHERE id = ?", (sid,))
        conn.commit()
        raise NotApplicable("the file is no longer under review with that candidate (re-run link); marked stale")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute("UPDATE file SET recording_id = ?, match = 'manual', match_score = NULL WHERE id = ?",
                 (s["recording_id"], s["file_id"]))
    conn.execute("DELETE FROM link_review WHERE file_id = ?", (s["file_id"],))
    conn.execute("UPDATE assist_suggestion SET state = 'accepted', decided_at = ? WHERE id = ?", (now, sid))
    path = conn.execute("SELECT path FROM file WHERE id = ?", (s["file_id"],)).fetchone()[0]
    log_event(conn, "assist.accepted", path, f"Linked {path} to recording {s['recording_id']} (suggested by "
              f"{s['model']}, accepted by the owner)", {"suggestion_id": sid, "file_id": s["file_id"],
                                                         "recording_id": s["recording_id"]})
    conn.commit()
    return path


def dismiss(conn: sqlite3.Connection, sid: int) -> None:
    cur = conn.execute("UPDATE assist_suggestion SET state = 'dismissed', decided_at = ? WHERE id = ? AND state = 'pending'",
                       (datetime.now(timezone.utc).isoformat(timespec="seconds"), sid))
    conn.commit()
    if cur.rowcount != 1:
        raise NotApplicable("no pending suggestion with that id")
