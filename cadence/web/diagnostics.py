"""Diagnostics for the web UI: environment, ledger and folder health, recent problems, and a report that is safe to
paste into a bug report. Read-only: it opens nothing for writing and never reads a token or a credential file.

`scrub` is applied to every line that leaves the page: known folders become <library>, <staging>, <ledger> and <home>,
and anything shaped like a token, a long secret, an email address or a URL query string is removed."""
from __future__ import annotations

import datetime as dt
import os
import platform
import re
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

_TOKEN = re.compile(r"(?i)((?:bearer\s+|(?:access|refresh|id)[_-]?token\s*[=:]\s*|password\s*[=:]\s*|(?:api|secret)[_-]?key\s*[=:]\s*))[^\s\"']+")
_QUERY = re.compile(r"(https?://[^\s?\"']+)\?[^\s\"']+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG = re.compile(r"\b[A-Za-z0-9_+=-]{32,}\b")

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cadence-probe")
_CACHE: dict[str, tuple[float, dict]] = {}
PROBLEM_KINDS = ("%fail%", "%error%", "%429%", "%pause%", "%miss%", "%unreachable%")


def folders() -> list[tuple[str, str, str | None]]:
    """(label, placeholder, configured path) for the folders Cadence's fetch uses."""
    return [("Library", "<library>", os.environ.get("CADENCE_LIBRARY") or None),
            ("Staging", "<staging>", os.environ.get("CADENCE_STAGING") or None)]


def _known_paths(db_path: str | None) -> list[tuple[str, str]]:
    pairs = [(p, ph) for _, ph, p in folders() if p]
    if db_path:
        pairs += [(str(Path(db_path).expanduser().resolve().parent), "<ledger-folder>"), (str(db_path), "<ledger>")]
    pairs.append((str(Path.home()), "<home>"))
    return sorted({(p.rstrip("/\\"), ph) for p, ph in pairs if p and p not in ("/", "")}, key=lambda x: -len(x[0]))


def scrub(text, db_path: str | None = None) -> str:
    text = "" if text is None else str(text)
    for path, placeholder in _known_paths(db_path):
        text = text.replace(path, placeholder)
    text = _TOKEN.sub(lambda m: m.group(1) + "<redacted>", text)
    text = _QUERY.sub(lambda m: m.group(1) + "?<query removed>", text)
    text = _EMAIL.sub("<email>", text)
    return _LONG.sub("<redacted>", text)


def _probe(path: str) -> dict:
    p = Path(path).expanduser()
    out = {"exists": p.is_dir(), "readable": False, "writable": False, "free_gb": None}
    if out["exists"]:
        out["readable"] = os.access(p, os.R_OK | os.X_OK)
        out["writable"] = os.access(p, os.W_OK)
        try:
            out["free_gb"] = round(shutil.disk_usage(p).free / 1e9, 1)
        except OSError:
            pass
    return out


def check_folder(path: str | None, ttl: float = 15.0, timeout: float = 1.5) -> dict:
    """Health of one folder. A network share that hangs is reported as 'slow' after `timeout` seconds instead of
    freezing the page, and the answer is reused for `ttl` seconds."""
    if not path:
        return {"state": "unset"}
    now = time.monotonic()
    hit = _CACHE.get(path)
    if hit and now - hit[0] < ttl:
        return hit[1]
    fut = _POOL.submit(_probe, path)
    try:
        r = fut.result(timeout=timeout)
        state = "ok" if r["exists"] and r["readable"] else "unreachable"
        res = {"state": state, **r}
    except FutureTimeout:
        res = {"state": "slow"}
    except OSError:
        res = {"state": "unreachable"}
    _CACHE[path] = (now, res)
    return res


def alerts() -> list[dict]:
    """Banners for every page: a configured folder that cannot be reached. Quiet when nothing is configured."""
    out = []
    for label, _, path in folders():
        st = check_folder(path)["state"] if path else "unset"
        if st in ("unreachable", "slow"):
            out.append({"tone": "gold", "text": f"The {label.lower()} folder is {'not reachable' if st == 'unreachable' else 'not answering'}. "
                        "If it is a network share, check that it is mounted. Nothing was changed."})
    return out


def collect(conn: sqlite3.Connection | None, db_path: str | None) -> dict:
    """Everything the diagnostics page shows, already scrubbed."""
    try:
        from importlib.metadata import version
        ver = version("cadence")
    except Exception:  # noqa: BLE001 - a missing distribution is not worth a failed page
        ver = "unknown"
    d: dict = {"env": [("Cadence", ver), ("Python", sys.version.split()[0]), ("SQLite", sqlite3.sqlite_version),
                       ("Platform", f"{platform.system()} {platform.release()} {platform.machine()}")],
               "ledger": [], "folders": [], "problems": [], "days": problem_days(conn), "ledger_ok": conn is not None}
    for label, ph, path in folders():
        st = check_folder(path)
        d["folders"].append({"label": label, "state": st["state"], "free_gb": st.get("free_gb"), "writable": st.get("writable"),
                             "where": ph if path else "not set"})
    if conn is None:
        d["ledger"].append(("Ledger", "not found or unreadable"))
        return d
    try:
        q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        d["ledger"] = [("Schema version", q("SELECT COALESCE(MAX(version), 0) FROM schema_version")),
                       ("Artists", q("SELECT COUNT(*) FROM artist")), ("Releases", q("SELECT COUNT(*) FROM release")),
                       ("Recordings", q("SELECT COUNT(*) FROM recording")), ("Files", q("SELECT COUNT(*) FROM file")),
                       ("Lossy files held", q("SELECT COUNT(*) FROM file WHERE lossy = 1")),
                       ("Jobs running / queued / failed", " / ".join(
                           str(q(f"SELECT COUNT(*) FROM job WHERE state = '{st}'")) for st in ("running", "queued", "failed"))),
                       ("Log entries", q("SELECT COUNT(*) FROM event_log"))]
        if db_path and os.path.exists(db_path):
            d["ledger"].append(("Ledger size", f"{os.path.getsize(db_path) / 1e6:.1f} MB"))
        likes = " OR ".join("kind LIKE ?" for _ in PROBLEM_KINDS)
        for r in conn.execute(f"SELECT at, kind, subject, message FROM event_log WHERE {likes} ORDER BY id DESC LIMIT 15", PROBLEM_KINDS):
            d["problems"].append({"at": r["at"], "kind": r["kind"], "text": scrub(f"{r['message']}" + (f" ({r['subject']})" if r["subject"] else ""), db_path)})
        for r in conn.execute("SELECT updated_at AS at, kind, target, error, attempts FROM job WHERE state = 'failed' ORDER BY id DESC LIMIT 10"):
            d["problems"].append({"at": r["at"], "kind": f"job.{r['kind']}.failed", "text": scrub(f"{r['target']}: {r['error'] or 'no error recorded'} (attempt {r['attempts']})", db_path)})
    except sqlite3.Error as exc:
        d["ledger"].append(("Ledger", f"could not be read ({type(exc).__name__})"))
    d["problems"].sort(key=lambda p: p["at"], reverse=True)
    return d


def problem_days(conn: sqlite3.Connection | None, days: int = 14) -> list[dict]:
    """[{day, n}]: how many problems were logged on each of the last days (UTC), today last."""
    n: dict[str, int] = {}
    today = dt.datetime.now(dt.timezone.utc).date()
    first = (today - dt.timedelta(days - 1)).isoformat()
    if conn is not None:
        likes = " OR ".join("kind LIKE ?" for _ in PROBLEM_KINDS)
        try:
            for sql, args in ((f"SELECT date(at), COUNT(*) FROM event_log WHERE at >= ? AND ({likes}) GROUP BY 1", (first, *PROBLEM_KINDS)),
                              ("SELECT date(updated_at), COUNT(*) FROM job WHERE state = 'failed' AND updated_at >= ? GROUP BY 1", (first,))):
                for day, k in conn.execute(sql, args):
                    n[day] = n.get(day, 0) + k
        except sqlite3.Error:
            pass
    return [{"day": (d := (today - dt.timedelta(i)).isoformat()), "n": n.get(d, 0)} for i in range(days - 1, -1, -1)]


def health(d: dict, status: dict, linked: bool) -> list[dict]:
    """[{key, name, state, words}] for the page's lamps: ok, warn, or off for what is not set up or not known. The page asks
    about Soulseek itself (key slskd), because the answer can take a while."""
    size = dict(d["ledger"]).get("Ledger size")
    broken = any(k == "Ledger" for k, _ in d["ledger"])
    out = [{"key": "", "name": "Library database", "state": "warn" if broken or not d["ledger_ok"] else "ok",
            "words": "Cannot be read" if broken or not d["ledger_ok"] else f"Working, {size}" if size else "Working"}]
    for f in d["folders"]:
        words = {"ok": "Reachable", "unset": "Not set for this page", "slow": "Not answering"}.get(f["state"], "Cannot be reached")
        free = f", {f['free_gb']:,.0f} GB free" if f.get("free_gb") is not None else ""
        out.append({"key": "", "name": f"{f['label']} folder", "state": {"ok": "ok", "unset": "off"}.get(f["state"], "warn"), "words": words + free})
    out.append({"key": "slskd" if linked else "", "name": "Soulseek", "state": "off", "words": "Asking" if linked else "Not set up for this page"})
    t = status.get("tidal")
    out.append({"key": "", "name": "Tidal", "state": "ok" if t == "ok" else "warn" if t == "cooling" else "off",
                "words": "Working" if t == "ok" else "Asked for a pause, Cadence is waiting" if t == "cooling" else "Not used yet"})
    return out


def report_text(d: dict) -> str:
    """The scrubbed plain-text report: safe to paste into an issue."""
    lines = ["Cadence diagnostics (scrubbed: folders, tokens, emails and long secrets are removed)", ""]
    lines += [f"{k}: {v}" for k, v in d["env"]] + [""]
    lines += [f"{k}: {v}" for k, v in d["ledger"]] + [""]
    for f in d["folders"]:
        free = f" · {f['free_gb']} GB free" if f.get("free_gb") is not None else ""
        lines.append(f"{f['label']} folder: {f['state']}{free}{' · writable' if f.get('writable') else ''}")
    lines += ["", "Recent problems:"] + ([f"  {p['at']}  {p['kind']}  {p['text']}" for p in d["problems"]] or ["  none"])
    return "\n".join(lines) + "\n"
