"""`python -m cadence ...` command line."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import sqlite3
import sys
import threading
from pathlib import Path

from cadence import report
from cadence.catalog.alias import add_alias, list_aliases, remove_alias
from cadence.catalog.candidates import format_result, pending_artists, run_candidates
from cadence.audit import flac_sig
from cadence.catalog import mb_gaps
from cadence.catalog.groups import regroup_all, regroup_artist
from cadence.catalog.link import link_files
from cadence.catalog.sync import clear_cache, pending_work, sync_all
from cadence.fetch.fallback import NAMES as FALLBACK_NAMES, fallbacks_from_env
from cadence.fetch import wait
from cadence.fetch.plan import plan_missing
from cadence.fetch.run import DEFAULT_QUALITY, LOSSLESS, _report_plan, fetch_items, held_items
from cadence.fetch.stream import QUALITIES, ext_for_quality
from cadence.gate.bucket import Gate, GatePaused
from cadence.identity.normalize import norm_artist
from cadence.ledger import db
from cadence.ledger.legacy import import_scan
from cadence.ledger.quality import backfill_quality, format_summary as format_quality, quality_summary
from cadence.sources.musicbrainz import MusicBrainz
from cadence.tags.albumartist import audit_albumartist, format_audit

EXIT_PAUSED = 3
EXIT_BUSY = 4  # another fetch, upgrade or grab holds the ledger's fetch lock
DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "cadence.db"  # project root, not the cwd


def _db_path() -> str:
    return os.environ.get("CADENCE_DB") or str(DEFAULT_DB)


def _open() -> sqlite3.Connection:
    """The ledger, migrated to the current schema. An existing ledger is backed up beside itself first
    (`<db>.bak-v<old>-<UTC time>`), so a new version's first command never migrates without a copy to go back to."""
    conn = db.connect(_db_path())
    current, todo = db.pending(conn)
    if todo and current > 0:
        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        saved = db.backup(conn, f"{_db_path()}.bak-v{current}-{stamp}")
        print(f"ledger: schema v{current} -> v{todo[-1]}; backed up first to {saved}", file=sys.stderr)
    db.migrate(conn)
    return conn


def _gate(conn: sqlite3.Connection, interval: float = 2.0, burst: int = 3) -> Gate:
    def save(key: str, value: str) -> None:
        db.set_setting(conn, key, value)
        conn.commit()  # a pause must survive even if the run dies right after
    return Gate("tidal", interval, burst, load_state=lambda k: db.get_setting(conn, k), save_state=save)


def _artist_by_name(conn: sqlite3.Connection, name: str):
    return conn.execute("SELECT * FROM artist WHERE norm_name = ?", (norm_artist(name),)).fetchone()


def cmd_init(args, conn) -> int:
    print("ledger ready:", _db_path())
    return 0


def cmd_import_legacy(args, conn) -> int:
    s = import_scan(conn, args.path)
    print(f"import-legacy: {s['rows']} rows, {s['files_new']} new files, {s['files_updated']} updated, "
          f"{s['artists_created']} new artists, {s['files_without_artist']} without artist")
    return 0


def _line(e: dict) -> str:
    if e["status"] == "synced":
        return (f"{e['artist']}: synced, {e['own']} own + {e['appears_on']} appears-on release(s), "
                f"{e['tracks']} track(s), {e['recordings_new']} new recording(s)"
                + (f", {e['hidden']} no longer listed" if e["hidden"] else "")
                + (f", {e['release_missing']} release(s) without tracks (404)" if e["release_missing"] else ""))
    if e["status"] == "ambiguous":
        return (f"{e['artist']}: ambiguous: {e['candidates']} candidates, "
                f"run `cadence artist set-tidal \"{e['artist']}\" ID`")
    if e["status"] == "error":
        return f"{e['artist']}: error, {e['error']}"
    return f"{e['artist']}: {e['status']}"


def _login(gate: Gate, token: str):
    """Log in through the gate: load_oauth_session makes a few Tidal calls, and a 429 there must pause us."""
    from cadence.sources.tidal import load_session  # imports tidalapi
    return gate.call(load_session, token)


def _tidal_catalog(conn, args, cmd: str):
    """(catalog, None) once logged in, or (None, exit code) when the gate is paused or the login fails."""
    gate = _gate(conn, args.interval, args.burst)
    until = gate.paused_until()
    if until:
        print(f"gate paused until {until.isoformat()}; not touching Tidal")
        return None, EXIT_PAUSED
    from cadence.sources.tidal import CatalogCache, TidalCatalog  # imports tidalapi
    token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
    try:
        return TidalCatalog(_login(gate, token), gate, CatalogCache(conn), args.max_calls), None
    except GatePaused as p:
        print(f"gate paused until {p.until.isoformat()}: {p.reason}")
        return None, EXIT_PAUSED
    except Exception as exc:
        print(f"{cmd}: cannot start Tidal session: {exc}", file=sys.stderr)
        return None, 1


def cmd_sync_catalog(args, conn) -> int:
    if not args.all and not args.artist:
        print("sync-catalog: give --artist NAME (repeatable) or --all", file=sys.stderr)
        return 2
    work = pending_work(conn, None if args.all else args.artist, args.force)
    if work["due"] == 0:  # decide before logging in: no work means no Tidal calls at all
        for n in work["unknown"]:
            print(f"{n}: not in the ledger (import-legacy first)")
        print(f"sync-catalog: nothing due ({work['skipped']} synced within 7 days, {work['ambiguous']} "
              f"ambiguous, {work['unresolved']} unresolved); not contacting Tidal")
        return 0
    catalog, code = _tidal_catalog(conn, args, "sync-catalog")
    if catalog is None:
        return code
    res = sync_all(conn, catalog, None if args.all else args.artist, args.max_calls, args.force,
                   progress=lambda e: print(_line(e), flush=True))
    for n in res["unknown"]:
        print(f"{n}: not in the ledger (import-legacy first)")
    print(f"sync-catalog: {res['synced']} synced, {res['skipped']} skipped, {res['unresolved']} unresolved, "
          f"{res['ambiguous']} ambiguous, {res['errors']} errors, {res['release_missing']} release(s) "
          f"without tracks, {res['calls']} gate calls, "
          f"stopped={res['stopped']}")
    if res["stopped"] == "paused":
        print(f"gate paused until {res['until']}")
        return EXIT_PAUSED
    if res["stopped"] == "auth":
        print("Tidal rejected our login (401). Refresh it by running tidal-dl-ng once, then re-run.",
              file=sys.stderr)
    return 1 if res["stopped"] in ("network", "auth") else 0


def cmd_candidates(args, conn) -> int:
    rows, unknown, other = pending_artists(conn, args.artist)
    notes = [f"{n}: not in the ledger (import-legacy first)" for n in unknown] + \
            [f"{r['name']}: not ambiguous (tidal_match={r['tidal_match']}); skipped" for r in other]
    if not args.json:
        print(*notes, sep="\n", end="\n" if notes else "")
    if not rows:  # decide before logging in: no work means no Tidal calls at all
        print(json.dumps({"artists": [], "notes": notes, "stopped": None}, indent=2) if args.json
              else "candidates: no ambiguous artists to compare; not contacting Tidal")
        return 0
    catalog, code = _tidal_catalog(conn, args, "candidates")
    if catalog is None:
        return code
    mb = MusicBrainz(conn) if args.musicbrainz else None
    res = run_candidates(conn, catalog, rows, progress=None if args.json else
                         lambda r: print(format_result(r) + "\n", flush=True), mb=mb)
    if args.json:
        print(json.dumps({**res, "notes": notes}, indent=2))
    else:
        print(f"candidates: {len(res['artists'])} artist(s), "
              f"{sum(r['recommendation'] is not None for r in res['artists'])} with a suggestion, "
              f"{res['calls']} gate calls, stopped={res['stopped']}")
    if res["stopped"] == "paused":
        print(f"gate paused until {res['until']}", file=sys.stderr if args.json else sys.stdout)
        return EXIT_PAUSED
    if res["stopped"] == "auth":
        print("Tidal rejected our login (401). Refresh it by running tidal-dl-ng once, then re-run.",
              file=sys.stderr)
    return 1 if res["stopped"] in ("network", "auth") else 0


def _fetch_scope(conn, args) -> tuple[int | None, int | None, str | None]:
    """(artist_id, release_id, error) for --artist / --release (a Tidal release id)."""
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        return (row["id"], None, None) if row else (None, None, f"no artist '{args.artist}'")
    if args.release:
        row = conn.execute("SELECT release_id FROM release_source WHERE provider = 'tidal' AND provider_ref = ?",
                           (str(args.release),)).fetchone()
        return (None, row[0], None) if row else (None, None, f"no release with Tidal id {args.release} in the ledger")
    return None, None, None


def cmd_fetch(args, conn) -> int:
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    staging = args.staging or os.environ.get("CADENCE_STAGING")
    needs_staging = args.execute or args.retry_held  # --retry-held looks for the held copies even in a dry run
    if not library or (needs_staging and not staging):
        print("fetch: set CADENCE_LIBRARY" + (" and CADENCE_STAGING" if needs_staging else "")
              + " (or --library / --staging)", file=sys.stderr)
        return 2
    if args.retry_held and args.quality not in LOSSLESS:
        print(f"fetch: --retry-held needs a lossless --quality (held copies only exist for lossless requests; "
              f"{args.quality} would place the lossy file)", file=sys.stderr)
        return 2
    names = args.fallback or [n.strip() for n in os.environ.get("CADENCE_FALLBACKS", "").split(",") if n.strip()]
    fallbacks, err = fallbacks_from_env(names)
    if err:  # also in a dry run, so a mistake shows before --execute
        print(f"fetch: {err}", file=sys.stderr)
        return 2
    artist_id, release_id, err = _fetch_scope(conn, args)
    if err:
        print(f"fetch: {err}", file=sys.stderr)
        return 1
    plan = plan_missing(conn, artist_id, release_id, args.include_variants, ext_for_quality(args.quality), args.scope,
                        upgrade_lossy=getattr(args, "upgrade", False))
    planned = plan.items
    if getattr(args, "upgrade", False):
        print(f"upgrade: {len(planned)} track(s) owned only as lossy files; a lossless copy goes beside each one found "
              "(the lossy file is never removed: `cadence dupes` lists it afterwards)")
    if args.retry_held:
        planned = held_items(plan.items, staging)
        print(f"fetch: --retry-held: {len(planned)} of {len(plan.items)} planned item(s) have a lossy copy held in "
              f"staging; only those are tried, and Tidal is asked again for each")
    elif not getattr(args, "ignore_wait", False) and args.quality in LOSSLESS:
        planned, waits = wait.split_due(conn, planned)
        if waits:
            nxt = min(d for _, d in waits)
            print(f"{getattr(args, 'cmd', 'fetch')}: {len(waits)} track(s) had no lossless copy anywhere within the last "
                  f"{wait.retry_days(conn)} days and wait (next try {nxt}; --ignore-wait tries them now)")
    items = planned[:args.limit] if args.limit else planned
    if len(items) < len(planned):
        print(f"fetch: --limit {args.limit}: {len(planned) - len(items)} planned item(s) not attempted")
    if args.scope == "all" and release_id is None:
        print(f"WARNING: --scope all plans {len(items)} track(s) across {len({i.album_dir for i in items})} release(s), "
              "including whole releases you do not own at all (default scope is partial)")
    if fallbacks and args.quality not in ("LOSSLESS", "HI_RES_LOSSLESS"):
        print(f"fallbacks are unused at {args.quality} (they only run for lossless requests)")
    if not args.execute:
        print("fallbacks: " + (", ".join(f.name for f in fallbacks) + " (asked before any lossy download, only for "
                               "tracks Tidal serves lossy; not contacted in a dry run)" if fallbacks else
                               "none (a track Tidal serves only lossy is held in staging)"))
        fetch_items(conn, None, None, items, staging, library, dry_run=True, quality=args.quality, plan=plan)
        return 0
    from cadence.fetch import lock
    try:
        with lock.held(conn, wait=False):
            return _fetch_execute(args, conn, plan, items, staging, library, fallbacks)
    except lock.Busy as exc:
        print(f"{getattr(args, 'cmd', 'fetch')}: {exc}; nothing done (try again when it has finished)",
              file=sys.stderr)
        return EXIT_BUSY


def _fetch_execute(args, conn, plan, items, staging, library, fallbacks) -> int:
    gate = _gate(conn)
    until = gate.paused_until()
    if until:
        _report_plan(plan, items, print)  # the plan is built: show its skips and collisions before stopping
        print(f"gate paused until {until.isoformat()}; not touching Tidal")
        return EXIT_PAUSED
    token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
    try:
        session = _login(gate, token)
    except GatePaused as p:
        _report_plan(plan, items, print)
        print(f"gate paused until {p.until.isoformat()}: {p.reason}")
        return EXIT_PAUSED
    except Exception as exc:
        _report_plan(plan, items, print)
        print(f"fetch: cannot start Tidal session: {exc}", file=sys.stderr)
        return 1
    res = fetch_items(conn, session, gate, items, staging, library, dry_run=False, quality=args.quality, plan=plan,
                      fallbacks=fallbacks, retry_held=args.retry_held, hold_lossy=args.hold_lossy)
    _announce(conn, res.get("placed_dirs"))
    if res["stopped"] == "paused":
        print(f"gate paused until {res['until']}")
    if res["stopped"] == "auth":
        print("Tidal rejected our login (401). Refresh it by running tidal-dl-ng once, then re-run.", file=sys.stderr)
    if res["conflict"]:  # also when a pause follows: a conflict counted earlier in the run is still reported
        print(f"fetch: {res['conflict']} target(s) taken by files the ledger does not link to the track"
              + ("" if res["stopped"] == "paused" else ": exit 1"), file=sys.stderr)
    if res["stopped"] == "paused":
        return EXIT_PAUSED
    if res.get("blocked"):
        print(f"fetch: {res['blocked']} track(s) refused by Tidal (401) for this account: exit 1", file=sys.stderr)
    if res.get("unrecorded"):
        print(f"fetch: {res['unrecorded']} file(s) placed but not recorded in the ledger; run import-legacy: exit 1",
              file=sys.stderr)
    return 1 if res["stopped"] or res["failed"] or res["conflict"] or res.get("blocked") or res.get("unrecorded") else 0


def cmd_quality(args, conn) -> int:
    filled = backfill_quality(conn)  # derived from stored codec facts; no file IO
    conn.commit()
    print(f"quality: {filled} file(s) filled in from stored codec facts" if filled else "quality: nothing to fill in")
    print(format_quality(quality_summary(conn)))
    return 0


def cmd_dr(args, conn) -> int:
    import shutil
    from cadence.ledger import dynamic
    artist_id = None
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"dr: no artist '{args.artist}'", file=sys.stderr)
            return 1
        artist_id = row["id"]
    if not args.report:
        library = args.library or os.environ.get("CADENCE_LIBRARY")
        ffmpeg = shutil.which("ffmpeg")
        if not library or not ffmpeg:
            print("dr: needs CADENCE_LIBRARY (or --library) and ffmpeg on PATH", file=sys.stderr)
            return 2
        res = dynamic.scan(conn, Path(library), ffmpeg, artist_id, args.limit, args.remeasure,
                           progress=lambda path, dr: print(f"  DR {dr if dr is not None else '?':>4}  {path}",
                                                           flush=True))
        print(f"dr: {res['measured']} measured, {res['unmeasurable']} not measurable, {res['missing']} missing on disk "
              "(files are only read)")
    albums = dynamic.album_report(conn, artist_id)
    for a in albums[:args.top]:
        print(f"  DR {a['dr']:>4} (min {a['min']:>4}, {a['files']:>2} files){'  brick-walled' if a['brickwalled'] else ''}"
              f"  {a['album']}")
    for e in dynamic.edition_report(conn, artist_id):
        if e["spread"] >= 2:
            print(f"  editions of '{e['title']}': " + ", ".join(f"DR {dr} {p}" for p, dr in e["files"]))
    return 0


def cmd_assist_links(args, conn) -> int:
    from cadence.assist import links
    from cadence.assist.llm import from_env
    llm, err = from_env()
    if err:
        print(f"assist: {err}", file=sys.stderr)
        return 2
    artist_id = None
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"assist: no artist '{args.artist}'", file=sys.stderr)
            return 1
        artist_id = row["id"]
    res = links.suggest(conn, llm, artist_id, args.limit, progress=lambda path, msg: print(f"  {path}  {msg}", flush=True))
    print(f"assist: asked about {res['asked']} file(s): {res['suggested']} suggestion(s), {res['none']} 'none of them', "
          f"{res['rejected']} dropped by the checks, {res['errors']} error(s). Nothing is changed until you accept: "
          "`cadence assist list`, then `cadence assist accept ID`")
    return 1 if res["errors"] and not (res["suggested"] or res["none"]) else 0


def _llm_optional():
    """(model or None, error): None without an error when no model is configured; an error when it is half set."""
    from cadence.assist.llm import from_env
    if not os.environ.get("CADENCE_LLM_URL") and not os.environ.get("CADENCE_LLM_MODEL"):
        return None, None
    return from_env()


def _assist_run(args, conn, what: str) -> int:
    from cadence.assist import library
    from cadence.assist.llm import from_env
    llm, err = from_env()
    if err:
        print(f"assist: {err}", file=sys.stderr)
        return 2
    show = lambda subject, msg: print(f"  {subject}  {msg}", flush=True)  # noqa: E731
    if what == "aliases":
        res = library.suggest_aliases(conn, llm, args.limit, progress=show)
    else:
        artist_id = None
        if args.artist:
            row = _artist_by_name(conn, args.artist)
            if row is None:
                print(f"assist: no artist '{args.artist}'", file=sys.stderr)
                return 1
            artist_id = row["id"]
        res = library.suggest_variants(conn, llm, artist_id, args.limit, progress=show)
    print(f"assist {what}: " + ", ".join(f"{v} {k}" for k, v in res.items())
          + ". Nothing changes until you accept: `cadence assist list`, then `cadence assist accept ID`")
    return 1 if res["errors"] and not res["suggested"] else 0


def cmd_assist_aliases(args, conn) -> int:
    return _assist_run(args, conn, "aliases")


def cmd_assist_variants(args, conn) -> int:
    return _assist_run(args, conn, "variants")


def cmd_assist_list(args, conn) -> int:
    from cadence.assist import library
    rows = library.pending(conn)
    for r in rows:
        conf = f"{r['confidence']:.0%}" if r["confidence"] is not None else "?"
        print(f"{r['id']:>5}  [{r['kind']}] {r['subject']}\n       -> {r['proposal']} ({conf}, {r['model']}): "
              f"{r['reason']}")
    print(f"assist: {len(rows)} pending suggestion(s)")
    return 0


def cmd_assist_decide(args, conn) -> int:
    from cadence.assist import library
    try:
        if args.decision == "accept":
            print(f"assist: {library.accept(conn, args.id)}")
        elif args.decision == "unhide":
            print(f"assist: {library.unhide(conn, args.id)}")
        else:
            library.dismiss(conn, args.id)
            print(f"assist: suggestion {args.id} dismissed")
    except library.NotApplicable as exc:
        print(f"assist: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_digest(args, conn) -> int:
    from datetime import datetime, timedelta, timezone
    from cadence.assist import digest
    llm, err = _llm_optional()
    if err:
        print(f"digest: {err}", file=sys.stderr)
        return 2
    notifier = None
    if args.send:
        notifier, err = _notifier(buttons=False)
        if err or notifier is None:
            print(f"digest: {err or 'set CADENCE_NTFY_URL and CADENCE_NTFY_TOPIC to send it'}", file=sys.stderr)
            return 2
    since = datetime.now(timezone.utc) - timedelta(hours=args.hours) if args.hours else None
    title, message = digest.build(conn, llm, since)
    print(f"{title}\n{message}")
    if notifier:
        try:
            notifier.send(title, message, [], ["fish"])
        except Exception as exc:
            print(f"digest: not sent: {exc}", file=sys.stderr)
            return 1
        digest.mark_sent(conn)
        print("digest: sent")
    return 0


def cmd_flac_check(args, conn) -> int:
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library or not Path(library).is_dir():
        print("flac-check: set CADENCE_LIBRARY or pass --library DIR", file=sys.stderr)
        return 2
    root = Path(library)
    rows = flac_sig.scan(root, deep=args.deep)  # read-only: no file is written, renamed or repaired
    bad = [r for r in rows if r.status != "ok"]
    for r in bad:
        print(f"{r.status:13} {os.path.relpath(r.path, root)}  {r.detail}")
    print(flac_sig.summary(rows))
    if args.csv:
        try:
            flac_sig.write_csv(rows, Path(args.csv), root)
        except FileExistsError:
            print(f"flac-check: {args.csv} already exists; not overwriting it", file=sys.stderr)
            return 2
        print(f"flac-check: report written to {args.csv}")
    return 1 if bad else 0


def cmd_mb_gaps(args, conn) -> int:
    mb = MusicBrainz(conn)
    results = [mb_gaps.gaps(conn, mb, a, args.mbid if len(args.artist) == 1 else None) for a in args.artist]
    for r in results:
        print(mb_gaps.format_gaps(r))
    if args.csv:
        try:
            mb_gaps.write_csv(results, Path(args.csv))
        except FileExistsError:
            print(f"mb-gaps: {args.csv} already exists; not overwriting it", file=sys.stderr)
            return 2
    return 1 if any(r["error"] for r in results) else 0


def cmd_audit_tags(args, conn) -> int:
    print(format_audit(audit_albumartist(conn)))  # read-only: nothing is written to files or the ledger
    return 0


def cmd_cache_clear(args, conn) -> int:
    row = None
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None or row["tidal_id"] is None:
            print(f"cache-clear: '{args.artist}' is not in the ledger or has no Tidal id", file=sys.stderr)
            return 1
    n = clear_cache(conn, row)
    print(f"cache-clear: {n} cached response(s) deleted" + (f" for {row['name']}" if row else ""))
    return 0


def cmd_link(args, conn) -> int:
    artist_id = None
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"link: no artist '{args.artist}'", file=sys.stderr)
            return 1
        artist_id = row["id"]
    if args.review:
        return _print_link_review(conn, artist_id)
    s = link_files(conn, artist_id, args.rematch)
    db.log_event(conn, "match", args.artist, f"link: {s['matched']} of {s['files']} file(s) matched "
                 f"({s['isrc']} by ISRC, {s['fuzzy']} by title+duration), {s['unmatched']} unmatched, "
                 f"{s['ambiguous']} ambiguous, {s['no_longer_matches']} no longer matching (link kept)", s)
    conn.commit()
    print(f"link: {s['files']} files, {s['matched']} matched ({s['isrc']} isrc, {s['fuzzy']} fuzzy), "
          f"{s['unmatched']} unmatched, {s['ambiguous']} ambiguous, {s['no_longer_matches']} no longer matching"
          + ("; see `cadence link --review`" if s["ambiguous"] or s["no_longer_matches"] else ""))
    return 0


def _print_link_review(conn, artist_id) -> int:
    """Read-only: one line per file `link` would not guess for."""
    rows = conn.execute("SELECT f.path, f.recording_id, r.reason, r.candidates FROM link_review r "
                        "JOIN file f ON f.id = r.file_id "
                        "WHERE ?1 IS NULL OR f.artist_id = ?1 ORDER BY f.path", (artist_id,)).fetchall()
    for r in rows:
        cands = " | ".join(f"{c['recording_id']}  {c['norm_title']}  {c['duration_s']}  "
                           f"{'-' if c['score'] is None else c['score']}" for c in json.loads(r["candidates"]))
        state = "unlinked" if r["recording_id"] is None else f"linked to {r['recording_id']}"
        print(f"{r['path']}  {r['reason']}  {state}  {cands}")
    print(f"link --review: {len(rows)} file(s) need review")
    return 0


def cmd_regroup(args, conn) -> int:
    row = _artist_by_name(conn, args.artist) if args.artist else None
    if args.artist and row is None:
        print(f"regroup: no artist '{args.artist}'", file=sys.stderr)
        return 1
    s = regroup_artist(conn, row["id"]) if row else regroup_all(conn)
    conn.commit()
    print(f"regroup: {s['recordings']} recordings -> {s['clusters']} clusters, {s['groups']} release groups")
    return 0


def cmd_report(args, conn) -> int:
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"report: no artist '{args.artist}'", file=sys.stderr)
            return 1
        data = report.artist_report(conn, row["id"])
        print(json.dumps(data, indent=2) if args.json else report.format_artist_report(data))
    else:
        rows = report.library_summary(conn)
        print(json.dumps(rows, indent=2) if args.json else report.format_summary(rows))
    return 0


def cmd_set_tidal(args, conn) -> int:
    row = _artist_by_name(conn, args.name)
    if row is None:
        print(f"artist set-tidal: no artist '{args.name}'", file=sys.stderr)
        return 1
    try:
        conn.execute("UPDATE artist SET tidal_id = ?, tidal_match = 'manual', tidal_candidates = NULL, "
                     "catalog_synced_at = NULL WHERE id = ?", (args.tidal_id, row["id"]))
    except sqlite3.IntegrityError:
        conn.rollback()
        print(f"artist set-tidal: tidal id {args.tidal_id} already belongs to another artist", file=sys.stderr)
        return 1
    db.log_event(conn, "artist.resolve", row["name"],
                 f"Tidal id for '{row['name']}' set manually to {args.tidal_id}", {"tidal_id": args.tidal_id})
    conn.commit()
    print(f"{row['name']}: tidal id {args.tidal_id} (manual)")
    return 0


def cmd_alias_add(args, conn) -> int:
    r = add_alias(conn, args.alias, args.target, args.note)
    if "error" in r:
        conn.rollback()
        print(f"alias add: {r['error']}", file=sys.stderr)
        return 1
    conn.commit()
    print(f"alias: '{r['alias']}' -> {r['artist']}: {r['files']} file(s) tagged so, {r['reset']} link(s) reset"
          + ("; run `cadence link`" if r["reset"] else ""))
    return 0


def cmd_alias_list(args, conn) -> int:
    rows = list_aliases(conn)
    for r in rows:
        print(f"{r['alias_norm']} -> {r['artist']}" + (f"  ({r['note']})" if r["note"] else ""))
    if not rows:
        print("alias: none")
    return 0


def cmd_alias_remove(args, conn) -> int:
    r = remove_alias(conn, args.alias)
    if "error" in r:
        print(f"alias remove: {r['error']}", file=sys.stderr)
        return 1
    conn.commit()
    print(f"alias: '{r['alias']}' removed; its files stay with {r['artist']} until `cadence import-legacy` is re-run")
    return 0


def cmd_gate_status(args, conn) -> int:
    until = _gate(conn).paused_until()
    print(f"tidal gate: paused until {until.isoformat()}" if until else "tidal gate: open")
    return 0


# ---- requests (voice / Home Assistant / CLI) ----

def _notifier(buttons: bool = True):
    """(Ntfy or None, error). CADENCE_NTFY_URL + CADENCE_NTFY_TOPIC turn notifications on; buttons then need
    CADENCE_PUBLIC_URL (how the phone reaches `cadence serve`). CADENCE_NTFY_TOKEN is optional."""
    from cadence.inbox.ntfy import Ntfy
    url, topic = os.environ.get("CADENCE_NTFY_URL"), os.environ.get("CADENCE_NTFY_TOPIC")
    if not url and not topic:
        return None, None
    if not (url and topic):
        return None, "set both CADENCE_NTFY_URL and CADENCE_NTFY_TOPIC (or neither)"
    if buttons and not os.environ.get("CADENCE_PUBLIC_URL"):
        return None, "CADENCE_PUBLIC_URL is needed for the Approve / Reject buttons (the address of `cadence serve`)"
    return Ntfy(url, topic, os.environ.get("CADENCE_NTFY_TOKEN") or None), None


_COUNTS = ("placed", "exists", "conflict", "held_lossy", "no_lossless", "via_fallback", "blocked", "failed",
           "unrecorded", "missed", "stopped")


def _announce(conn, dirs, out=print) -> None:
    """Media-server rescans for the album folders a run placed files in (cadence/hooks.py); never fails the run."""
    if dirs:
        from cadence import hooks
        hooks.announce(conn, list(dirs), out=out)


def cmd_scan(args, conn) -> int:
    from cadence.ledger import scan
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library:
        print("scan: set CADENCE_LIBRARY (or --library)", file=sys.stderr)
        return 2
    if args.forget_missing and not args.execute:
        print("scan: --forget-missing only acts with --execute; showing what is gone", file=sys.stderr)
    shown = {"new": 0, "changed": 0, "gone": 0}

    def progress(kind, rel):
        if kind == "unreadable" or shown.get(kind, 0) < args.show:
            print(f"  {kind:<10} {rel}")
            shown[kind] = shown.get(kind, 0) + 1
    try:
        res = scan.scan(conn, library, execute=args.execute, forget_missing=args.forget_missing, progress=progress)
    except FileNotFoundError as exc:
        print(f"scan: {exc}", file=sys.stderr)
        return 2
    print(f"scan: {res['new']} new, {res['changed']} changed, {res['unchanged']} unchanged, {res['gone']} gone"
          + (f", {res['unreadable']} unreadable (recorded without tags)" if res["unreadable"] else ""))
    if not args.execute:
        if res["new"] or res["changed"] or res["gone"]:
            print("scan: dry run; nothing recorded (add --execute)")
        return 0
    s = res["linked"]
    print(f"scan: recorded {res['imported']['files_new']} new and {res['imported']['files_updated']} changed file(s), "
          f"{res['imported']['artists_created']} new artist(s); linked {s['matched']} of {s['files']} unlinked file(s)")
    if res["gone"]:
        print(f"scan: {res['forgotten']} ledger row(s) of missing files removed" if res["forgotten"] else
              f"scan: {res['gone']} file(s) in the ledger are no longer in the library (rows kept; "
              "--forget-missing removes the rows, never a file)")
    return 0


def cmd_backup(args, conn) -> int:
    from cadence import ops
    folder = args.dir or os.environ.get("CADENCE_BACKUP_DIR") or str(Path(_db_path()).expanduser().parent / "backups")
    try:
        res = ops.backup(conn, folder, keep=args.keep)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"backup: {exc}", file=sys.stderr)
        return 1
    print(f"backup: {res['path']}" + (f" ({len(res['removed'])} older backup(s) removed, {args.keep} kept)"
                                      if res["removed"] else ""))
    return 0


def cmd_health(args, conn) -> int:
    from cadence import ops
    if args.record_failure:
        job, _, code = args.record_failure.rpartition(":")
        ops.record_failure(conn, job or args.record_failure, int(code) if code.isdigit() else -1)
    notifier = None
    if args.send:
        notifier, err = _notifier(buttons=False)
        if err or notifier is None:
            print(f"health: {err or 'set CADENCE_NTFY_URL and CADENCE_NTFY_TOPIC to send'}", file=sys.stderr)
            return 2
    res = ops.check(conn, url=args.url or os.environ.get("CADENCE_HEALTH_URL"),
                    library=os.environ.get("CADENCE_LIBRARY"))
    for p in res["problems"]:
        print(f"  problem  {p}")
    for n in res["notes"]:
        print(f"  note     {n}")
    try:
        sent = ops.report(conn, res, notifier)
    except RuntimeError as exc:  # ntfy unreachable: say so, the problems are printed above
        print(f"health: alert not sent: {exc}", file=sys.stderr)
        sent = None
    print(f"health: {len(res['problems'])} problem(s)" + (f"; sent '{sent}'" if sent else ""))
    return 1 if res["problems"] else 0


def cmd_fallbacks(args, conn) -> int:
    """Are the fallbacks ready? Runs each one's preflight (VPN, slskd, OrpheusDL install); downloads nothing."""
    names = args.names or [n.strip() for n in os.environ.get("CADENCE_FALLBACKS", "").split(",") if n.strip()]
    if not names:
        print("fallbacks: none configured (set CADENCE_FALLBACKS=soulseek,orpheus, or name them here)")
        return 0
    found, err = fallbacks_from_env(names)
    if err:
        print(f"fallbacks: {err}", file=sys.stderr)
        return 2
    code = 0
    for fb in found:
        try:
            problem = fb.check()
        except Exception as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            print(f"  {fb.name:<9} NOT READY: {problem}")
            code = 1
        elif reason := getattr(fb, "disabled", None):
            print(f"  {fb.name:<9} off: {reason}")
            code = 1
        else:
            ip = getattr(fb, "public_ip", None)
            print(f"  {fb.name:<9} ready" + (f" (VPN up, public IP {ip})" if ip else ""))
    print("fallbacks: " + ("all ready" if code == 0 else "not all ready") + "; nothing was downloaded")
    return code


def cmd_hooks(args, conn) -> int:
    from cadence import hooks
    found, err = hooks.from_env()
    if err:
        print(f"hooks: {err}", file=sys.stderr)
        return 2
    print("hooks: " + (", ".join(h.name for h in found) if found else "none configured (see `cadence hooks --help`)"))
    if args.send:
        if not found:
            return 1
        res = hooks.announce(conn, [args.send.strip("/")], found)
        return 0 if all(v.startswith("ok") for v in res.values()) else 1
    if found:
        print("hooks: --send 'Artist/Album' calls each one now for that folder")
    return 0


def _request_runner(quality: str):
    """(run_fetch(conn, items) -> fetch_items result, error): the real run behind an approval. Paths and fallbacks
    come from the environment, checked now so a mistake shows before anything is approved."""
    library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
    if not library or not staging:
        return None, "set CADENCE_LIBRARY and CADENCE_STAGING (approved requests are fetched there)"
    names = [n.strip() for n in os.environ.get("CADENCE_FALLBACKS", "").split(",") if n.strip()]
    fallbacks, err = fallbacks_from_env(names)
    if err:
        return None, err

    def run_fetch(conn, items):
        from cadence.fetch import lock
        with lock.held(conn, wait=True, on_wait=lambda: print("request: waiting for another fetch to finish",
                                                             flush=True)):
            gate = _gate(conn)
            if until := gate.paused_until():
                raise RuntimeError(f"Tidal gate paused until {until.isoformat()}")
            token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
            session = _login(gate, token)
            fresh, _ = fallbacks_from_env(names)  # per run: a VPN marked down in one run is asked again in the next
            res = fetch_items(conn, session, gate, items, staging, library, dry_run=False, quality=quality,
                              fallbacks=fresh)
            _announce(conn, res.get("placed_dirs"))
            return res
    return run_fetch, None


def cmd_request(args, conn) -> int:
    from cadence.inbox import flow
    notifier, err = (None, None) if args.no_notify else _notifier()
    llm, err2 = _llm_optional()
    if err or err2:
        print(f"request: {err or err2}", file=sys.stderr)
        return 2
    res = flow.submit(conn, args.text, source="cli", notifier=notifier, public_url=os.environ.get("CADENCE_PUBLIC_URL"),
                      quality=args.quality, include_variants=args.include_variants, llm=llm)
    if res["status"] == "not_understood":
        print(f"request: not understood: {res['reason']}", file=sys.stderr)
        return 1
    if res["status"] == "nothing_to_fetch":
        print(f"request: {res['summary']}")
        return 0
    print(f"request {res['id']} (pending): {res['summary']}")
    if notifier:
        print("request: notification " + ("sent" if res["notified"] is None else f"not sent: {res['notified']}"))
    print(f"approve with the notification's button, or: cadence requests --approve {res['id']}")
    return 0


def cmd_requests(args, conn) -> int:
    from cadence.inbox import flow, store
    if args.reject is not None or args.approve is not None:
        rid = args.approve if args.approve is not None else args.reject
        try:
            store.decide_locally(conn, rid, "approved" if args.approve is not None else "rejected")
        except store.Refused as exc:
            print(f"requests: {exc}", file=sys.stderr)
            return 1
        if args.reject is not None:
            print(f"request {rid}: rejected")
            return 0
        run_fetch, err = _request_runner(args.quality)
        if err:
            store.set_state(conn, rid, "pending")  # nothing ran: the request can still be approved once fixed
            print(f"requests: {err}", file=sys.stderr)
            return 2
        notifier, _ = _notifier()
        res = flow.execute(conn, rid, run_fetch, notifier=notifier, quality=args.quality)
        print(f"request {rid}: {res}")
        return 0 if "error" not in res and not res.get("failed") and not res.get("stopped") else 1
    for r in store.recent(conn, args.limit):
        print(f"{r['id']:>5}  {r['state']:<9} {r['created_at']}  {r['text']}\n       {r['summary']}")
    return 0


def cmd_serve(args, conn) -> int:
    from cadence.inbox.server import Inbox, serve
    key = os.environ.get("CADENCE_API_KEY")
    if not key or len(key) < 24:
        print("serve: set CADENCE_API_KEY (at least 24 characters; Home Assistant sends it as a Bearer token)",
              file=sys.stderr)
        return 2
    notifier, err = _notifier()
    run_fetch, err2 = _request_runner(args.quality)
    llm, err3 = _llm_optional()
    if err or err2 or err3:
        print(f"serve: {err or err2 or err3}", file=sys.stderr)
        return 2
    path = _db_path()
    inbox = Inbox(lambda: db.connect(path), key, run_fetch=run_fetch, notifier=notifier,
                  public_url=os.environ.get("CADENCE_PUBLIC_URL"), quality=args.quality,
                  include_variants=args.include_variants, log=lambda m: print(m, file=sys.stderr, flush=True), llm=llm,
                  manual=ManualSources(args.quality if args.quality in LOSSLESS else "LOSSLESS"))
    httpd = serve(inbox, args.bind, args.port)
    print(f"serve: listening on http://{args.bind}:{httpd.server_address[1]}"
          + ("" if notifier else " (no ntfy configured: approve with `cadence requests --approve ID`)"), flush=True)
    inbox.resume()

    def stop(signum, frame):  # docker stop sends SIGTERM: shut down like Ctrl-C, so the finally below runs
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        inbox.stop()
        httpd.server_close()
    return 0


class ManualSources:
    """What manual search and grab need from the environment, opened on first use: a Tidal session (through the gate)
    and the Soulseek fallback. Used by `search` / `grab` and by the /search page of `serve`."""

    def __init__(self, quality: str, tidal: bool = True, soulseek: bool = True):
        self.quality, self.want_tidal, self.want_soulseek = quality, tidal, soulseek
        self._session, self.notes = None, []
        self._login_lock = threading.Lock()  # a search and a grab run on different server threads

    def session(self, conn, force: bool = False):
        with self._login_lock:
            if self._session is None and (self.want_tidal or force):
                gate = _gate(conn)
                if until := gate.paused_until():
                    self.notes.append(f"Tidal gate paused until {until.isoformat()}: editions not probed")
                    return None
                token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
                try:
                    self._session = _login(gate, token)
                except Exception as exc:
                    self.notes.append(f"no Tidal session ({type(exc).__name__}): editions not probed")
            return self._session

    def soulseek(self, force: bool = False):
        """A fresh one each time: it remembers a VPN outage for its own lifetime only."""
        if not (self.want_soulseek or force):
            return None
        fbs, err = fallbacks_from_env(["soulseek"])
        if err:
            self.notes.append(f"Soulseek not searched: {err}")
            return None
        return fbs[0]

    @staticmethod
    def dsd_dir():
        """The DSD folder (CADENCE_DSD_DIR) or None when it is not set; a bad setting is a SearchError."""
        from cadence.fetch import dsd_copy, manual
        if not os.environ.get(dsd_copy.ENV):
            return None
        try:
            return dsd_copy.dsd_dir()
        except dsd_copy.DsdSetupError as exc:
            raise manual.SearchError(str(exc)) from None

    def search(self, conn, release_id: int, dsd: bool = False) -> dict:
        """`dsd`: a DSD search (Soulseek only, for the DSD copy in CADENCE_DSD_DIR)."""
        from cadence.fetch import manual
        from cadence.fetch.run import _resolve
        if dsd:
            from cadence.fetch import dsd_copy
            try:
                root = dsd_copy.dsd_dir()
            except dsd_copy.DsdSetupError as exc:
                raise manual.SearchError(str(exc)) from None
            res = manual.search(conn, release_id, quality=self.quality, soulseek=self.soulseek(True), dsd_dir=root)
            res["errors"] = self.notes + res["errors"]
            self.notes = []
            return res
        session = self.session(conn)
        gate = _gate(conn)
        probe = (lambda tid: _resolve(gate, session, tid, self.quality)) if session is not None else None
        res = manual.search(conn, release_id, quality=self.quality, probe=probe, soulseek=self.soulseek())
        res["errors"] = self.notes + res["errors"]
        self.notes = []
        return res

    def grab(self, conn, result_id: int, out=print, found=None) -> dict:
        """`found` is (release id, result) from a queued job; without it the stored result is looked up."""
        from cadence.fetch import manual
        library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
        if not library or not staging:
            raise manual.SearchError("set CADENCE_LIBRARY and CADENCE_STAGING")
        from cadence.fetch import lock
        _, r = found or manual.get(conn, result_id)
        # A Tidal grab shares the fetch lock (one Tidal downloader at a time, one rate gate). A Soulseek grab does not
        # use Tidal, so it runs beside a Tidal fetch; two Soulseek grabs are kept apart by the server's lane.
        guard = contextlib.nullcontext() if r.source == "soulseek" else lock.held(
            conn, wait=True, on_wait=lambda: out("grab: waiting for another fetch to finish"))
        with guard:
            res = manual.grab(conn, result_id, quality=self.quality, staging=staging, library=library,
                              gate=_gate(conn), session=self.session(conn, True) if r.source == "tidal" else None,
                              soulseek=self.soulseek(True) if r.source == "soulseek" else None, out=out, found=found,
                              dsd_dir=self.dsd_dir() if r.kind == "dsd" else None)
        _announce(conn, res.get("placed_dirs"), out=out)
        return {k: v for k, v in res.items() if k in _COUNTS and v}


def _find_release(conn, args):
    """(release row, error) from --release-id, or ARTIST + ALBUM (exact title first, then a title containing it)."""
    if args.release_id:
        row = conn.execute("SELECT * FROM release WHERE id = ?", (args.release_id,)).fetchone()
        return (row, None) if row else (None, f"no release {args.release_id}")
    if not args.artist or not args.album:
        return None, "give ARTIST and ALBUM, or --release-id"
    a = _artist_by_name(conn, args.artist)
    if a is None:
        return None, f"no artist '{args.artist}'"
    rows = conn.execute("SELECT * FROM release WHERE artist_id = ? AND role = 'own' ORDER BY release_date",
                        (a["id"],)).fetchall()
    want = args.album.casefold()
    exact = [r for r in rows if r["title"].casefold() == want]
    hits = exact or [r for r in rows if want in r["title"].casefold()]
    if len(hits) == 1 or (exact and len(hits) >= 1):
        return hits[0], None
    if not hits:
        return None, f"no release of {a['name']} called '{args.album}'"
    return None, "several releases match; pick one with --release-id:\n" + "\n".join(
        f"  {r['id']:>6}  {r['title']}  ({r['type']}, {r['release_date'] or 'no date'})" for r in hits)


def _result_lines(results) -> list[str]:
    from cadence.card.picks import human
    lines = [f"{'id':>6}  {'source':<9} {'tracks':>7}  {'size':>9}  {'quality':<22} result"]
    for r in results:
        lines.append(f"{r.id:>6}  {r.source:<9} {f'{r.covers}/{r.missing}':>7}  {human(r.size) if r.size else '-':>9}  "
                     f"{r.quality[:22]:<22} {r.label}" + (f"  [{', '.join(r.notes[:3])}]" if r.notes else ""))
        for why in r.rejections:
            lines.append(f"{'':>8}! {why}")
    return lines


def cmd_search(args, conn) -> int:
    from cadence.fetch import manual
    rel, err = _find_release(conn, args)
    if err:
        print(f"search: {err}", file=sys.stderr)
        return 1
    if args.dsd and args.no_soulseek:
        print("search: --dsd searches Soulseek only, so it cannot go with --no-soulseek", file=sys.stderr)
        return 2
    src = ManualSources(args.quality, tidal=not args.no_probe and not args.dsd, soulseek=not args.no_soulseek)
    try:
        res = src.search(conn, rel["id"], dsd=args.dsd)
    except manual.SearchError as exc:
        print(f"search: {exc}", file=sys.stderr)
        return 1
    what = "track(s) without a DSD copy" if args.dsd else "missing track(s)"
    print(f"search: {rel['title']} (release {rel['id']}): {len(res['items'])} {what}")
    for e in res["errors"]:
        print(f"search: {e}")
    if not res["items"]:
        print("search: every track already has a DSD copy" if args.dsd else "search: nothing missing on this release")
        return 0
    print(*_result_lines(res["results"]), sep="\n")
    print("grab one with: cadence grab ID (dry run), then cadence grab ID --execute")
    return 0


def cmd_grab(args, conn) -> int:
    from cadence.fetch import manual
    try:
        _, found = manual.get(conn, args.id)
        r, items = manual.grab_items(conn, args.id, args.quality,
                                     dsd_dir=ManualSources.dsd_dir() if found.kind == "dsd" else None)
    except manual.SearchError as exc:
        print(f"grab: {exc}", file=sys.stderr)
        return 1
    ext = ".dsf" if r.kind == "dsd" else ".flac"
    print(f"grab: {r.source} '{r.label}': {len(items)} " + ("track(s) for the DSD copy" if r.kind == "dsd"
                                                           else "missing track(s)"))
    for i in items:
        print(f"  {i.target(ext)}" + (f"  [tidal {i.tidal_track_id}]" if r.source == "tidal" else ""))
    if not args.execute:
        print("grab: dry run; nothing downloaded (add --execute)")
        return 0
    try:
        res = ManualSources(args.quality).grab(conn, args.id)
    except manual.SearchError as exc:
        print(f"grab: {exc}", file=sys.stderr)
        return 2
    print(f"grab: {res}")
    return 0 if not res.get("stopped") and not res.get("failed") else 1


def cmd_follow(args, conn) -> int:
    from cadence.inbox import watch
    if args.cmd == "follows":
        rows = watch.followed(conn)
        for r in rows:
            print(f"{r['name']}" + ("" if r["tidal_match"] in ("auto", "manual") else "  (not matched to Tidal: "
                                     "not watched until `cadence artist set-tidal`)"))
        print(f"follows: {len(rows)} artist(s)")
        return 0
    code = 0
    for name in args.names:
        row = _artist_by_name(conn, name)
        if row is None:
            print(f"{args.cmd}: no artist '{name}'", file=sys.stderr)
            code = 1
            continue
        watch.follow(conn, row["id"], args.cmd == "follow")
        print(f"{args.cmd}: {row['name']}")
    return code


def cmd_watch(args, conn) -> int:
    from cadence.inbox import watch
    rows = watch.followed(conn)
    if not rows:
        print("watch: no followed artists (cadence follow NAME)")
        return 0
    notifier, err = (None, None) if args.no_notify else _notifier()
    if err:
        print(f"watch: {err}", file=sys.stderr)
        return 2
    code = 0
    if not args.no_sync:
        catalog, code = _tidal_catalog(conn, args, "watch")
        if catalog is None:
            return code
        res = sync_all(conn, catalog, [r["name"] for r in rows], args.max_calls, force=True,
                       progress=lambda e: print(_line(e), flush=True))
        if res["stopped"]:
            print(f"watch: catalogue sync stopped ({res['stopped']}); offering what the ledger already has")
            code = EXIT_PAUSED if res["stopped"] == "paused" else 1
    res = watch.check(conn, quality=args.quality, notifier=notifier, public_url=os.environ.get("CADENCE_PUBLIC_URL"),
                      include_variants=args.include_variants, recent_days=args.recent_days)
    if res["first_run"]:
        print("watch: first run: starting point set; releases that appear from now on are offered")
        return code
    for e in res["offered"]:
        print(f"request {e['id']} (pending): {e['summary']}")
    for e in res["owned"]:
        print(f"watch: {e['title']} by {e['artist']}: {e['summary']}")
    print(f"watch: {len(res['offered'])} new release(s) offered since {res['since']}"
          + (" (approve with the notification, or cadence requests --approve ID)" if res["offered"] else ""))
    return code


def cmd_dupes(args, conn) -> int:
    from cadence.card.picks import human
    from cadence.ledger import dupes
    artist_id = None
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"dupes: no artist '{args.artist}'", file=sys.stderr)
            return 1
        artist_id = row["id"]
    groups = dupes.find(conn, artist_id, args.all)
    label = {"lossy_twin": "lossy copy beside a lossless one", "same_album": "twice in one album folder",
             "editions": "on several releases"}
    for g in groups:
        if args.paths:
            for f in g.extra:
                print(f["path"])
            continue
        print(f"{g.artist} / {g.title}: {label[g.kind]}")
        print(f"  keep       {g.keep['path']}  ({dupes.describe(g.keep)})")
        for f in g.extra:
            print(f"  could go   {f['path']}  ({dupes.describe(f)}, {human(f['size'] or 0)})")
    if not args.paths:
        print(f"dupes: {len(groups)} recording(s) held more than once, {human(sum(g.reclaim for g in groups))} could "
              "be freed; nothing was changed (only linked files are compared; --all adds the same song on several "
              "releases)")
    return 0


def cmd_waiting(args, conn) -> int:
    if args.days is not None:
        db.set_setting(conn, wait.DAYS_KEY, str(args.days))
        conn.commit()
    days = wait.retry_days(conn)
    due = wait.waiting(conn)
    rows = conn.execute("SELECT * FROM lossless_wait ORDER BY last_at").fetchall()
    for r in rows:
        when = f"next try {due[r['tidal_track_id']]}" if r["tidal_track_id"] in due else "due now"
        print(f"{r['kind']:<8} {r['path']}  ({r['tries']} tr{'y' if r['tries'] == 1 else 'ies'}, last {r['last_at']}, "
              f"{when})")
    print(f"waiting: {len(rows)} track(s) with no lossless copy found yet, {len(due)} inside the {days}-day wait")
    return 0


def _card_target(args) -> tuple[str, str]:
    return ("album", f"{args.artist}/{args.album}") if args.album else ("artist", args.artist)


def cmd_card(args, conn) -> int:
    from cadence.card import picks
    try:
        if args.sub in ("pick", "drop", "clear"):
            scope, key = _card_target(args)
            print("card: " + picks.pick(conn, scope, key, {"pick": "include", "drop": "exclude"}.get(args.sub)))
        elif args.sub == "budget":
            picks.set_budget(conn, None if args.size.lower() == "none" else picks.parse_size(args.size))
            print(f"card: budget {picks.human(picks.budget(conn))}")
            return 0
        elif args.sub == "format":
            from cadence.card import fiio
            fiio.set_format(conn, args.fmt)
            print("card: lossless albums go on the card as " + ("FLAC, hi-res reduced to 16-bit 44.1/48 kHz"
                                                                 if args.fmt == "flac" else "MP3 V0 (space mode)"))
            return 0
        elif args.sub == "build":
            return _card_build(args, conn)
        elif args.sub == "default":
            picks.set_default(conn, args.mode)
            print(f"card: albums without a rule are {'on' if args.mode == 'include' else 'off'} the card")
            return 0
    except picks.PickError as exc:
        print(f"card: {exc}", file=sys.stderr)
        return 1
    p = picks.plan(conn)
    if args.sub == "list":
        want = (args.artist or "").casefold()
        for a in p["albums"]:
            if want and want not in a.artist.casefold():
                continue
            mark = "x" if a.chosen else " "
            flag = "  won't fit" if a.chosen and a.fits is False else ""
            print(f"[{mark}] {a.key}  ({a.files} files, {picks.human(a.bytes)}, by {a.why}){flag}")
    elif args.sub == "plan" and args.files:
        for f in picks.manifest(conn)["files"]:
            print(f["path"])
        return 0
    elif args.sub == "plan":
        for a in p["chosen"]:
            mark = "fits     " if a.fits else "won't fit"
            print(f"{mark}  {a.key}  ({picks.human(a.bytes)}, by {a.why})")
    print(f"card: {len(p['fits'])} album(s), {picks.human(p['bytes'])} of {picks.human(p['budget'])}, "
          f"{p['tracks']} of {p['max_tracks']} tracks"
          + (f"; {len(p['wont_fit'])} chosen album(s) won't fit: " + ", ".join(a.key for a in p["wont_fit"][:10])
             + (" ..." if len(p["wont_fit"]) > 10 else "") if p["wont_fit"] else "")
          + f"; albums without a rule are {'on' if p['default'] == 'include' else 'off'} the card")
    return 0


def _card_build(args, conn) -> int:
    from cadence.card import fiio
    library, out = os.environ.get("CADENCE_LIBRARY"), args.out or os.environ.get("CADENCE_CARD_DIR")
    if not library or not out:
        print("card: set CADENCE_LIBRARY and CADENCE_CARD_DIR (or --out): the card copy is built there", file=sys.stderr)
        return 2
    lib_real, out_real = os.path.realpath(library), os.path.realpath(out)
    if os.path.commonpath([lib_real, out_real]) in (lib_real, out_real):
        print("card: the card directory must be outside the library (and not contain it)", file=sys.stderr)
        return 2
    shown = [0]

    def progress(what, rel):
        if what in ("foreign", "failed", "missing", "pruned") or shown[0] < args.show:
            print(f"  {what:<9} {rel}")
            shown[0] += what not in ("foreign", "failed", "missing", "pruned")
    try:
        res = fiio.build(conn, library, out, execute=args.execute, prune=args.prune, progress=progress)
    except RuntimeError as exc:
        print(f"card: {exc}", file=sys.stderr)
        return 2
    p = fiio.profile(conn)
    print(f"card build ({p.format}, covers {p.cover_px}px): " + ", ".join(f"{v} {k.replace('_', ' ')}"
                                                                         for k, v in res.items() if k != "bytes" and v)
          + f"; card copy {picks_human(res['bytes'])}" + ("" if args.execute else " (estimated; dry run: add --execute)"))
    if res["no_space"]:
        print(f"card: stopped early, the disk holding {out} is nearly full; free space and run it again "
              "(what was made is kept)", file=sys.stderr)
    elif not args.execute and res["would_make"]:
        probe = Path(out)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        free = shutil.disk_usage(probe).free
        if free < res["bytes"]:
            print(f"card: the card copy needs about {picks_human(res['bytes'])} but {probe} has "
                  f"{picks_human(free)} free", file=sys.stderr)
    if res["foreign"]:
        print(f"card: {res['foreign']} file(s) already in {out} were not made by Cadence and were left alone")
    if res["stale"] and not args.prune:
        print(f"card: {res['stale']} file(s) Cadence made earlier are no longer chosen (--prune --execute removes them)")
    return 1 if res["failed"] or res["no_space"] else 0


def picks_human(n):
    from cadence.card.picks import human
    return human(n)


def _positive_float(v: str) -> float:
    f = float(v)
    if f <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return f


def _at_least_one(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cadence", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create / migrate the ledger").set_defaults(fn=cmd_init)

    s = sub.add_parser("import-legacy", help="import a library scan JSONL")
    s.add_argument("path")
    s.set_defaults(fn=cmd_import_legacy)

    s = sub.add_parser("sync-catalog", help="pull Tidal catalogs (network)")
    s.add_argument("--artist", action="append", default=[], metavar="NAME")
    s.add_argument("--all", action="store_true")
    s.add_argument("--max-calls", type=int, default=400)
    s.add_argument("--interval", type=_positive_float, default=2.0)
    s.add_argument("--burst", type=_at_least_one, default=3)
    s.add_argument("--force", action="store_true", help="re-sync artists synced within 7 days, ignoring the cache")
    s.set_defaults(fn=cmd_sync_catalog)

    s = sub.add_parser("candidates", help="compare ambiguous artists' Tidal profiles with owned albums (network)")
    s.add_argument("--artist", action="append", default=[], metavar="NAME")
    s.add_argument("--max-calls", type=int, default=150)
    s.add_argument("--interval", type=_positive_float, default=2.0)
    s.add_argument("--burst", type=_at_least_one, default=3)
    s.add_argument("--json", action="store_true")
    s.add_argument("--musicbrainz", action="store_true", help="tiebreak ties with MusicBrainz release groups (network)")
    s.set_defaults(fn=cmd_candidates)

    s = sub.add_parser("fetch", help="download missing tracks from Tidal (dry run unless --execute)")
    scope = s.add_mutually_exclusive_group()
    scope.add_argument("--artist", metavar="NAME")
    scope.add_argument("--release", type=int, metavar="TIDAL_RELEASE_ID")
    s.add_argument("--quality", choices=QUALITIES, default=DEFAULT_QUALITY)
    s.add_argument("--scope", choices=("partial", "all"), default="partial",
                   help="partial (default): only releases you already own something of; all: every unowned track "
                        "(ignored with --release)")
    s.add_argument("--staging", metavar="DIR", help="default: $CADENCE_STAGING")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--execute", action="store_true", help="really download and place files (network, writes)")
    s.add_argument("--limit", type=_at_least_one, metavar="N")
    s.add_argument("--include-variants", action="store_true", help="also fetch instrumentals, remixes, live ...")
    s.add_argument("--fallback", choices=FALLBACK_NAMES, action="append", metavar="{" + ",".join(FALLBACK_NAMES) + "}",
                   help="where to look for a lossless copy of a track Tidal serves lossy; repeatable, tried in order "
                        "(default: $CADENCE_FALLBACKS, a comma list)")
    s.add_argument("--hold-lossy", action="store_true",
                   help="when Tidal serves a track only lossy and every fallback misses, still download the lossy file "
                        "and hold it in staging (default: nothing is saved and the track stays missing)")
    s.add_argument("--retry-held", action="store_true",
                   help="only the tracks whose lossy copy is held in staging: ask Tidal again, then other editions, "
                        "then the fallbacks; a lossy answer keeps the held copy as it is")
    s.add_argument("--ignore-wait", action="store_true",
                   help="also try tracks that had no lossless copy less than lossless.retry_days (14) ago")
    s.set_defaults(fn=cmd_fetch, upgrade=False)

    s = sub.add_parser("upgrade", help="look for lossless copies of lossy library files (dry run unless --execute); "
                                       "the FLAC goes beside the lossy file, which is never removed")
    s.add_argument("--artist", metavar="NAME")
    s.add_argument("--quality", choices=("LOSSLESS", "HI_RES_LOSSLESS"), default="LOSSLESS")
    s.add_argument("--staging", metavar="DIR", help="default: $CADENCE_STAGING")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--execute", action="store_true", help="really download and place files (network, writes)")
    s.add_argument("--limit", type=_at_least_one, metavar="N")
    s.add_argument("--fallback", choices=FALLBACK_NAMES, action="append", metavar="{" + ",".join(FALLBACK_NAMES) + "}",
                   help="as for fetch (default: $CADENCE_FALLBACKS)")
    s.add_argument("--ignore-wait", action="store_true",
                   help="also try files whose last try found no lossless copy less than lossless.retry_days ago")
    s.set_defaults(fn=cmd_fetch, upgrade=True, release=None, scope="all", include_variants=True, hold_lossy=False,
                   retry_held=False)

    s = sub.add_parser("cache-clear", help="forget cached Tidal responses")
    s.add_argument("--artist", metavar="NAME")
    s.set_defaults(fn=cmd_cache_clear)

    s = sub.add_parser("link", help="match files to recordings")
    s.add_argument("--artist")
    s.add_argument("--rematch", action="store_true")
    s.add_argument("--review", action="store_true", help="list files held back for review (changes nothing)")
    s.set_defaults(fn=cmd_link)

    s = sub.add_parser("regroup", help="recompute release groups and recording clusters (no network)")
    s.add_argument("--artist")
    s.set_defaults(fn=cmd_regroup)

    s = sub.add_parser("report", help="what is owned / missing")
    s.add_argument("--artist")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_report)

    art = sub.add_parser("artist", help="artist maintenance").add_subparsers(dest="sub", required=True)
    s = art.add_parser("set-tidal", help="pin an artist to a Tidal id")
    s.add_argument("name")
    s.add_argument("tidal_id", type=int)
    s.set_defaults(fn=cmd_set_tidal)

    asg = sub.add_parser("assist", help="suggestions from a local language model (suggest-only; you accept)"
                         ).add_subparsers(dest="assist_cmd", required=True)
    s = asg.add_parser("links", help="ask the model about files `link --review` lists (network: the model only)")
    s.add_argument("--artist", metavar="NAME")
    s.add_argument("--limit", type=_at_least_one, metavar="N")
    s.set_defaults(fn=cmd_assist_links)
    s = asg.add_parser("aliases", help="tag-name artists not matched to Tidal that are probably another artist")
    s.add_argument("--limit", type=_at_least_one, metavar="N")
    s.set_defaults(fn=cmd_assist_aliases)
    s = asg.add_parser("variants", help="unowned releases that are variant editions (sped up, karaoke ...)")
    s.add_argument("--artist", metavar="NAME")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="model calls (25 titles each)")
    s.set_defaults(fn=cmd_assist_variants)
    asg.add_parser("list", help="pending suggestions of every kind").set_defaults(fn=cmd_assist_list)
    for verb, text, arg in (("accept", "apply a suggestion (ledger only)", "id"), ("dismiss", "drop a suggestion", "id"),
                            ("unhide", "show a release the assistant hid as missing again", "release_id")):
        s = asg.add_parser(verb, help=text)
        s.add_argument("id", type=int, metavar=arg.upper())
        s.set_defaults(fn=cmd_assist_decide, decision=verb)

    s = sub.add_parser("digest", help="what happened since the last digest; --send posts it to ntfy")
    s.add_argument("--send", action="store_true", help="send it (and remember when, for the next one)")
    s.add_argument("--hours", type=_at_least_one, metavar="N", help="cover the last N hours instead")
    s.set_defaults(fn=cmd_digest)

    al = sub.add_parser("alias", help="treat a tag name as another name for an artist").add_subparsers(
        dest="sub", required=True)
    s = al.add_parser("add", help="files tagged ALIAS belong to TARGET")
    s.add_argument("alias")
    s.add_argument("target")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_alias_add)
    al.add_parser("list", help="show aliases").set_defaults(fn=cmd_alias_list)
    s = al.add_parser("remove", help="forget an alias")
    s.add_argument("alias")
    s.set_defaults(fn=cmd_alias_remove)

    for verb, text in (("follow", "watch artists for new releases (cadence watch)"),
                       ("unfollow", "stop watching artists")):
        s = sub.add_parser(verb, help=text)
        s.add_argument("names", nargs="+", metavar="NAME")
        s.set_defaults(fn=cmd_follow)
    sub.add_parser("follows", help="list followed artists").set_defaults(fn=cmd_follow)
    s = sub.add_parser("watch", help="sync followed artists' catalogues and offer each new release as a request to "
                                     "approve (network: Tidal metadata; nothing is downloaded)")
    s.add_argument("--no-sync", action="store_true", help="only look at what the ledger already has")
    s.add_argument("--no-notify", action="store_true")
    s.add_argument("--recent-days", type=_at_least_one, default=60,
                   help="only releases dated within this many days count as new (default 60)")
    s.add_argument("--quality", choices=QUALITIES, default=DEFAULT_QUALITY)
    s.add_argument("--include-variants", action="store_true")
    s.add_argument("--max-calls", type=int, default=400)
    s.add_argument("--interval", type=_positive_float, default=2.0)
    s.add_argument("--burst", type=_at_least_one, default=3)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("search", help="manual search: what every source offers for one release's missing tracks "
                                      "(Tidal stream lookups and a Soulseek search; nothing is downloaded)")
    s.add_argument("artist", nargs="?")
    s.add_argument("album", nargs="?")
    s.add_argument("--release-id", type=int, metavar="ID", help="the ledger release id instead of ARTIST ALBUM")
    s.add_argument("--quality", choices=("LOSSLESS", "HI_RES_LOSSLESS"), default="LOSSLESS")
    s.add_argument("--no-probe", action="store_true", help="do not ask Tidal what each edition streams")
    s.add_argument("--no-soulseek", action="store_true")
    s.add_argument("--dsd", action="store_true", help="look for DSD (.dsf/.dff) on Soulseek for the DSD copy in "
                                                     "CADENCE_DSD_DIR (for the HiBy): every track without one, owned "
                                                     "in FLAC or not; the library is not touched")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("grab", help="fetch a manual search result's tracks (dry run unless --execute)")
    s.add_argument("id", type=int, help="the result id `search` printed")
    s.add_argument("--quality", choices=("LOSSLESS", "HI_RES_LOSSLESS"), default="LOSSLESS")
    s.add_argument("--execute", action="store_true", help="really download and place files (network, writes)")
    s.set_defaults(fn=cmd_grab)

    s = sub.add_parser("dupes", help="recordings held more than once and which copy to keep (read-only)")
    s.add_argument("--artist", metavar="NAME")
    s.add_argument("--all", action="store_true", help="also the same song on several releases (single and album)")
    s.add_argument("--paths", action="store_true", help="print only the paths that could go, one per line")
    s.set_defaults(fn=cmd_dupes)

    s = sub.add_parser("waiting", help="tracks with no lossless copy found yet, and when they are tried again")
    s.add_argument("--days", type=int, metavar="N", help="set the wait between tries (default 14)")
    s.set_defaults(fn=cmd_waiting)

    card = sub.add_parser("card", help="choose what goes on the FiiO card (ledger only; nothing is copied or deleted)"
                          ).add_subparsers(dest="sub", required=True)
    s = card.add_parser("list", help="every album folder, ticked or not, with sizes")
    s.add_argument("--artist", help="only artists whose folder name contains this")
    s.set_defaults(fn=cmd_card)
    for verb, text in (("pick", "put an artist (all albums) or one album on the card"),
                       ("drop", "keep an artist or one album off the card"),
                       ("clear", "forget the rule, so it follows its artist / the default again")):
        s = card.add_parser(verb, help=text)
        s.add_argument("artist", help="artist folder name, as in the library")
        s.add_argument("album", nargs="?", help="album folder name under it")
        s.set_defaults(fn=cmd_card)
    s = card.add_parser("budget", help="how much of the card to fill, e.g. 110G (or none)")
    s.add_argument("size")
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("default", help="whether albums without any rule go on the card")
    s.add_argument("mode", choices=("include", "exclude"))
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("format", help="how lossless albums go on the card: flac (default: 16-bit, 44.1/48 kHz) or "
                                       "mp3 (V0, to fit more)")
    s.add_argument("fmt", choices=("flac", "mp3"))
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("build", help="make the card-ready copy of the chosen albums (transcode, tags, covers, lyrics); "
                                      "dry run unless --execute")
    s.add_argument("--out", metavar="DIR", help="the card directory (default: $CADENCE_CARD_DIR), outside the library")
    s.add_argument("--execute", action="store_true", help="really write the files")
    s.add_argument("--prune", action="store_true", help="with --execute: remove files Cadence made for albums no "
                                                         "longer chosen (never anything it did not make)")
    s.add_argument("--show", type=int, default=20, metavar="N", help="list the first N files (default 20)")
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("plan", help="what fits the budget, in fill order; --files lists the files to copy")
    s.add_argument("--files", action="store_true")
    s.set_defaults(fn=cmd_card)

    sub.add_parser("quality", help="lossless / lossy file counts").set_defaults(fn=cmd_quality)

    s = sub.add_parser("dr", help="measure dynamic range of lossless library files (read-only) and list the most "
                                  "compressed albums and editions")
    s.add_argument("--artist", metavar="NAME")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="measure at most N files this run")
    s.add_argument("--remeasure", action="store_true", help="measure files that already have a DR too")
    s.add_argument("--report", action="store_true", help="only print the report from stored values")
    s.add_argument("--top", type=_at_least_one, default=20, help="albums listed (default 20, most compressed first)")
    s.set_defaults(fn=cmd_dr)
    sub.add_parser("audit-tags", help="album-artist tags that a primary-artist rule would change (read-only)"
                   ).set_defaults(fn=cmd_audit_tags)

    s = sub.add_parser("flac-check", help="report FLACs with no audio signature or a damaged header (read-only)")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--deep", action="store_true", help="also run `flac -t` on each file when flac is installed")
    s.add_argument("--csv", metavar="FILE", help="write a report; refuses to replace an existing file")
    s.set_defaults(fn=cmd_flac_check)

    s = sub.add_parser("mb-gaps", help="releases MusicBrainz lists that the ledger lacks (network, read-only)")
    s.add_argument("--artist", action="append", required=True, metavar="NAME")
    s.add_argument("--mbid", help="MusicBrainz artist id (single --artist only)")
    s.add_argument("--csv", metavar="FILE", help="write a report; refuses to replace an existing file")
    s.set_defaults(fn=cmd_mb_gaps)

    sub.add_parser("gate-status", help="show whether the Tidal gate is paused").set_defaults(fn=cmd_gate_status)

    s = sub.add_parser("request", help="plan a request like \"get the new Will Paquin album\" (dry run) and ask for "
                                       "approval")
    s.add_argument("text")
    s.add_argument("--quality", choices=QUALITIES, default=DEFAULT_QUALITY)
    s.add_argument("--include-variants", action="store_true")
    s.add_argument("--no-notify", action="store_true", help="do not send the ntfy notification")
    s.set_defaults(fn=cmd_request)

    s = sub.add_parser("requests", help="list requests, or approve / reject one (approving fetches it)")
    act = s.add_mutually_exclusive_group()
    act.add_argument("--approve", type=int, metavar="ID", help="approve and fetch now (network, writes)")
    act.add_argument("--reject", type=int, metavar="ID")
    s.add_argument("--limit", type=_at_least_one, default=20)
    s.add_argument("--quality", choices=QUALITIES, default=DEFAULT_QUALITY)
    s.set_defaults(fn=cmd_requests)

    s = sub.add_parser("scan", help="update the ledger from the library folder (files added by hand); dry run "
                                    "unless --execute")
    s.add_argument("--library", help="library root (default $CADENCE_LIBRARY)")
    s.add_argument("--execute", action="store_true", help="record new and changed files and link them")
    s.add_argument("--forget-missing", action="store_true", help="with --execute, drop ledger rows of files that are "
                   "gone from the library (the files are not touched)")
    s.add_argument("--show", type=int, default=20, help="paths to list per kind (default 20)")
    s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("backup", help="copy the ledger into the backup folder and keep the newest --keep copies")
    s.add_argument("--dir", help="backup folder (default $CADENCE_BACKUP_DIR, else backups/ beside the ledger)")
    s.add_argument("--keep", type=int, default=14, help="backups to keep (default 14); only cadence-<time>.db "
                   "files this command wrote are ever removed")
    s.set_defaults(fn=cmd_backup)
    s = sub.add_parser("health", help="is anything wrong (serve down, no backup, failures, gate paused, disk full)? "
                                      "exit 1 if so; --send alerts through ntfy")
    s.add_argument("--url", help="where serve answers (default $CADENCE_HEALTH_URL), e.g. http://192.168.1.10:8765")
    s.add_argument("--send", action="store_true", help="notify through ntfy when the problems change")
    s.add_argument("--record-failure", metavar="JOB:EXIT", help="log a failed scheduled job first (used by "
                   "deploy/cadence/cadence-job.sh)")
    s.set_defaults(fn=cmd_health)
    s = sub.add_parser("fallbacks", help="check that Soulseek (slskd behind the VPN) and OrpheusDL are ready; "
                                         "downloads nothing")
    s.add_argument("names", nargs="*", metavar="NAME",
                   help=f"which to check (default $CADENCE_FALLBACKS; known: {', '.join(FALLBACK_NAMES)})")
    s.set_defaults(fn=cmd_fallbacks)
    s = sub.add_parser("hooks", help="which media servers are told about new files; --send tests them",
                       description="Music Assistant (CADENCE_MA_URL, CADENCE_MA_TOKEN), Jellyfin (CADENCE_JELLYFIN_URL, "
                       "CADENCE_JELLYFIN_TOKEN, CADENCE_JELLYFIN_ROOT), Navidrome (CADENCE_NAVIDROME_URL, _USER, "
                       "_PASSWORD), Home Assistant (CADENCE_HA_WEBHOOK). Called after every run that placed files.")
    s.add_argument("--send", metavar="ARTIST/ALBUM", help="announce this library folder to every hook now")
    s.set_defaults(fn=cmd_hooks)
    s = sub.add_parser("serve", help="HTTP endpoint for Home Assistant requests and the ntfy Approve / Reject buttons")
    s.add_argument("--bind", default="127.0.0.1", help="address to listen on (default 127.0.0.1; use the LAN or "
                                                        "Tailscale address)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--quality", choices=QUALITIES, default=DEFAULT_QUALITY)
    s.add_argument("--include-variants", action="store_true")
    s.set_defaults(fn=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = _open()
    try:
        return args.fn(args, conn)
    finally:
        conn.close()
