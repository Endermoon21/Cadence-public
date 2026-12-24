"""Alias and variant suggestions from the local model. It's also the one place where every kind of suggestion gets listed,
accepted or dismissed.

There are two kinds:

alias:   a tag-name artist that isn't matched to Tidal ("Neil Young & Crazy Horse", "NY") is probably another name for
         one that is. The model can only choose from a shortlist of matched artists that share a word with the name
         (or all of them, for very short names). Accepting runs `alias add`.
variant: a release you don't own whose title the rules didn't mark as a variant, but it is one ("Sped Up",
         "Taylor's Version", "8D Audio", "Karaoke"). The model can only name titles it was shown. Accepting hides the
         release from "missing" (hidden_reason 'variant (assist)', which a catalogue sync leaves alone).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from cadence.assist import links
from cadence.assist.links import NotApplicable
from cadence.assist.llm import LLMError
from cadence.catalog.alias import add_alias
from cadence.identity.normalize import fold, split_title
from cadence.ledger.db import log_event

HIDDEN_VARIANT = "variant (assist)"
BATCH = 25  # release titles per model call
SHORTLIST = 40

ALIAS_SYSTEM = ("You decide whether a name from music file tags is another way of writing one artist from a list "
                "(a band credit like 'X & The Band', an abbreviation, a misspelling, 'feat.' credits). Choose only a "
                "name from the list, exactly as written, or null if it is a different artist. Answer with JSON only: "
                '{"artist": <name from the list or null>, "confidence": <0..1>, "reason": "<one short sentence>"}')
VARIANT_SYSTEM = ("You are shown release titles of one artist. Pick the ones that are variant editions rather than the "
                  "artist's own regular release: sped up, slowed, reverb, 8D, nightcore, karaoke, instrumental-only, "
                  "acapella, re-recorded '(X's Version)', remix albums, live albums, lullaby or tribute versions. A "
                  "deluxe or remastered edition of a normal album is NOT a variant. Use titles exactly as given. "
                  'Answer with JSON only: {"variants": [{"title": "<exact title>", "label": "<2-3 words>"}]}')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pending_exists(conn, kind: str, col: str, value: int) -> bool:
    return conn.execute(f"SELECT 1 FROM assist_suggestion WHERE kind = ? AND {col} = ? AND state IN ('pending', "
                        "'dismissed')", (kind, value)).fetchone() is not None  # asked once: a dismissal is final


def _conf(ans: dict) -> float | None:
    try:
        return max(0.0, min(1.0, float(ans.get("confidence"))))
    except (TypeError, ValueError):
        return None


# ---- aliases ----

def _shortlist(name: str, matched: list[sqlite3.Row]) -> list[sqlite3.Row]:
    words = set(fold(name).split())
    hits = [a for a in matched if words & set(fold(a["name"]).split())]
    return (hits or (matched if len(fold(name)) <= 4 else []))[:SHORTLIST]


def suggest_aliases(conn: sqlite3.Connection, llm, limit: int | None = None, progress=None) -> dict:
    matched = conn.execute("SELECT id, name FROM artist WHERE tidal_match IN ('auto', 'manual') ORDER BY name").fetchall()
    loose = conn.execute(
        "SELECT a.id, a.name, COUNT(f.id) AS files FROM artist a JOIN file f ON f.artist_id = a.id "
        "WHERE a.tidal_match IN ('none', 'pending') GROUP BY a.id ORDER BY files DESC, a.name").fetchall()
    out = {"asked": 0, "suggested": 0, "none": 0, "rejected": 0, "errors": 0}
    for a in loose:
        if limit and out["asked"] >= limit:
            break
        if _pending_exists(conn, "alias", "artist_id", a["id"]):
            continue
        short = _shortlist(a["name"], matched)
        if not short:
            continue
        out["asked"] += 1
        try:
            ans = llm.json(ALIAS_SYSTEM, json.dumps({"tag_name": a["name"], "files": a["files"],
                                                     "artists": [s["name"] for s in short]}, ensure_ascii=False))
        except LLMError as exc:
            out["errors"] += 1
            if progress:
                progress(a["name"], f"error: {exc}")
            continue
        pick = ans.get("artist")
        by_name = {s["name"]: s for s in short}
        if pick is None:
            out["none"] += 1
            continue
        target = by_name.get(pick) if isinstance(pick, str) else None
        if target is None:
            out["rejected"] += 1
            log_event(conn, "assist.rejected", a["name"], f"Alias suggestion for '{a['name']}' dropped: not on the list",
                      {"artist_id": a["id"], "answer": ans, "model": llm.model})
            conn.commit()
            continue
        reason = str(ans.get("reason") or "").strip()[:300] or "no reason given"
        conn.execute("INSERT INTO assist_suggestion(kind, artist_id, target_artist_id, confidence, reason, model) "
                     "VALUES ('alias', ?, ?, ?, ?, ?)", (a["id"], target["id"], _conf(ans), reason, llm.model))
        conn.commit()
        out["suggested"] += 1
        if progress:
            progress(a["name"], f"-> alias of {target['name']}: {reason}")
    return out


# ---- variant releases ----

def suggest_variants(conn: sqlite3.Connection, llm, artist_id: int | None = None, limit: int | None = None,
                     progress=None) -> dict:
    """Ask about unowned, visible, own releases of matched artists whose titles the rules see as regular."""
    rows = conn.execute(
        "SELECT rel.id, rel.title, rel.version, rel.artist_id FROM release rel JOIN artist a ON a.id = rel.artist_id "
        "WHERE a.tidal_match IN ('auto', 'manual') AND rel.role = 'own' AND rel.hidden_reason IS NULL "
        "AND (?1 IS NULL OR rel.artist_id = ?1) AND NOT EXISTS (SELECT 1 FROM track t JOIN file f "
        "ON f.recording_id = t.recording_id WHERE t.release_id = rel.id) "
        "AND NOT EXISTS (SELECT 1 FROM assist_suggestion s WHERE s.kind = 'variant' AND s.release_id = rel.id) "
        "ORDER BY rel.artist_id, rel.title", (artist_id,)).fetchall()
    rows = [r for r in rows if split_title(r["title"], r["version"], release=True).variant is None]
    by_artist: dict[int, list] = {}
    for r in rows:
        by_artist.setdefault(r["artist_id"], []).append(r)
    out = {"asked": 0, "suggested": 0, "rejected": 0, "errors": 0}
    for aid, rels in by_artist.items():
        for i in range(0, len(rels), BATCH):
            if limit and out["asked"] >= limit:
                return out
            batch = rels[i:i + BATCH]
            out["asked"] += 1
            try:
                ans = llm.json(VARIANT_SYSTEM, json.dumps({"titles": [r["title"] for r in batch]}, ensure_ascii=False))
            except LLMError as exc:
                out["errors"] += 1
                if progress:
                    progress(f"artist {aid}", f"error: {exc}")
                continue
            by_title = {r["title"]: r for r in batch}
            for v in ans.get("variants") or []:
                title = v.get("title") if isinstance(v, dict) else None
                rel = by_title.pop(title, None) if isinstance(title, str) else None
                if rel is None:
                    out["rejected"] += 1
                    continue
                label = str(v.get("label") or "variant").strip()[:40]
                conn.execute("INSERT INTO assist_suggestion(kind, release_id, artist_id, label, reason, model) "
                             "VALUES ('variant', ?, ?, ?, ?, ?)",
                             (rel["id"], aid, label, f"'{rel['title']}' looks like a {label} edition", llm.model))
                out["suggested"] += 1
                if progress:
                    progress(rel["title"], f"-> variant ({label})")
            conn.commit()
    return out


# ---- every kind: list / accept / dismiss ----

def pending(conn: sqlite3.Connection) -> list[dict]:
    out = [{"id": r["id"], "kind": "link", "subject": r["path"],
            "proposal": (f"recording {r['recording_id']} '{r['rec_title']}'" if r["recording_id"]
                         else "none of the candidates"), "confidence": r["confidence"], "reason": r["reason"],
            "model": r["model"]} for r in links.pending(conn)]
    for r in conn.execute(
            "SELECT s.*, a.name AS alias_name, t.name AS target_name, rel.title AS release_title "
            "FROM assist_suggestion s LEFT JOIN artist a ON a.id = s.artist_id "
            "LEFT JOIN artist t ON t.id = s.target_artist_id LEFT JOIN release rel ON rel.id = s.release_id "
            "WHERE s.state = 'pending' AND s.kind IN ('alias', 'variant') ORDER BY s.kind, s.id"):
        if r["kind"] == "alias":
            out.append({"id": r["id"], "kind": "alias", "subject": r["alias_name"],
                        "proposal": f"alias of {r['target_name']}", "confidence": r["confidence"],
                        "reason": r["reason"], "model": r["model"]})
        else:
            out.append({"id": r["id"], "kind": "variant", "subject": f"{r['release_title']} ({r['alias_name']})",
                        "proposal": f"hide from missing as a {r['label']} edition", "confidence": r["confidence"],
                        "reason": r["reason"], "model": r["model"]})
    return out


def accept(conn: sqlite3.Connection, sid: int) -> str:
    """Apply one pending suggestion of any kind; a line saying what changed. Ledger only."""
    s = conn.execute("SELECT * FROM assist_suggestion WHERE id = ?", (sid,)).fetchone()
    if s is None or s["state"] != "pending":
        raise NotApplicable("no pending suggestion with that id")
    if s["kind"] == "link":
        return f"linked {links.accept(conn, sid)}"
    if s["kind"] == "alias":
        alias = conn.execute("SELECT name FROM artist WHERE id = ?", (s["artist_id"],)).fetchone()
        target = conn.execute("SELECT name FROM artist WHERE id = ?", (s["target_artist_id"],)).fetchone()
        res = add_alias(conn, alias["name"], target["name"], note=f"suggested by {s['model']}")
        if "error" in res:
            conn.rollback()
            raise NotApplicable(res["error"])
        text = f"'{alias['name']}' is now an alias of {target['name']} ({res['files']} file(s) moved)"
    else:
        rel = conn.execute("SELECT title, hidden_reason FROM release WHERE id = ?", (s["release_id"],)).fetchone()
        if rel["hidden_reason"] is None:
            conn.execute("UPDATE release SET hidden_reason = ?, updated_at = datetime('now') WHERE id = ?",
                         (HIDDEN_VARIANT, s["release_id"]))
        log_event(conn, "assist.variant_hidden", rel["title"], f"Hid '{rel['title']}' from missing as a {s['label']} "
                  f"edition (suggested by {s['model']}, accepted by the owner)", {"release_id": s["release_id"]})
        text = f"'{rel['title']}' is hidden from missing (undo: cadence assist unhide {s['release_id']})"
    conn.execute("UPDATE assist_suggestion SET state = 'accepted', decided_at = ? WHERE id = ?", (_now(), sid))
    conn.commit()
    return text


def dismiss(conn: sqlite3.Connection, sid: int) -> None:
    links.dismiss(conn, sid)


def unhide(conn: sqlite3.Connection, release_id: int) -> str:
    """Undo an accepted variant: only a release this assistant hid is shown again."""
    cur = conn.execute("UPDATE release SET hidden_reason = NULL, updated_at = datetime('now') WHERE id = ? AND "
                       "hidden_reason = ?", (release_id, HIDDEN_VARIANT))
    conn.commit()
    if cur.rowcount != 1:
        raise NotApplicable("that release was not hidden by the assistant")
    return f"release {release_id} counts as missing again"
