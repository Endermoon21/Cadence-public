"""The `python -m cadence ...` command line."""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import re
import shutil
import signal
import sqlite3
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from cadence import report
from cadence.catalog.alias import add_alias, list_aliases, remove_alias
from cadence.catalog.candidates import format_result, pending_artists, run_candidates
from cadence.audit import flac_sig
from cadence.catalog import mb_gaps
from cadence.catalog.groups import regroup_all, regroup_artist
from cadence.catalog.distance_report import distance_report, format_distance_report
from cadence.catalog.link import DISTANCE_EVENT, distance_undo, held_files, link_files, set_held_files
from cadence.catalog.sync import clear_cache, covers_due, pending_work, sync_all, sync_artist, sync_covers
from cadence.fetch.fallback import NAMES as FALLBACK_NAMES, fallbacks_from_env
from cadence.fetch import wait
from cadence.fetch.plan import plan_missing
from cadence.fetch.run import DEFAULT_QUALITY, LOSSLESS, _report_plan, fetch_items, held_items
from cadence.fetch.stream import QUALITIES, ext_for_quality
from cadence.gate.bucket import Gate, GatePaused
from cadence.identity.normalize import is_various, norm_artist
from cadence.ledger import db
from cadence.ledger.legacy import import_scan
from cadence.ledger.quality import backfill_quality, format_summary as format_quality, quality_summary
from cadence.sources.musicbrainz import MusicBrainz
from cadence.tags.albumartist import audit_albumartist, format_audit

EXIT_PAUSED = 3
SOURCES = ("tidal", "soulseek", "soulseek-first")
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


def _providers(text: str) -> list[str]:
    from cadence.catalog.discography import PROVIDERS
    got = [p.strip() for p in text.split(",") if p.strip()]
    bad = [p for p in got if p not in PROVIDERS]
    if bad or not got:
        raise argparse.ArgumentTypeError(f"providers are {', '.join(PROVIDERS)} (comma-separated)")
    return list(dict.fromkeys(got))


def _sample(conn, n: int) -> list[str]:
    """n artists with a trusted Tidal id, spread evenly from the one with the most own releases down."""
    rows = conn.execute(
        "SELECT a.name, (SELECT COUNT(*) FROM release r WHERE r.artist_id = a.id AND r.role = 'own') AS n FROM artist a "
        "WHERE a.tidal_match IN ('auto', 'manual') AND a.tidal_id IS NOT NULL ORDER BY n DESC, a.norm_name").fetchall()
    rows = [r for r in rows if r["n"] > 0]
    if len(rows) <= n:
        return [r["name"] for r in rows]
    step = len(rows) / n
    return [rows[int(i * step)]["name"] for i in range(n)]


def add_three_providers(conn, artist_id: int, on_lane=None) -> dict:
    """serve's Add page, after the Tidal catalogue is in: the artist's MusicBrainz and YouTube Music discographies, merged
    into the ledger (discography.sync_three). Clients cache into this connection, so a retried lane is cheap."""
    from cadence.catalog import discography as disco
    from cadence.sources.ytm import YtmClient
    return disco.sync_three(conn, artist_id, MusicBrainz(conn), YtmClient(conn=conn), on_lane=on_lane)


def cmd_discography_cleanup(args, conn) -> int:
    """`discography-cleanup --artist NAME`: hide the compilations and "other" releases an unfiltered three-provider sync added.
    A dry run lists them; --execute hides them (hidden_reason 'type_filtered', nothing deleted); --undo shows them again."""
    from collections import Counter

    from cadence.catalog import discography as disco
    from cadence.ledger.db import log_event
    code = 0
    for name in args.artist:
        row = _artist_by_name(conn, name)
        if row is None:
            print(f"{name}: not in the ledger")
            code = 1
            continue
        if args.undo:
            n = disco.unhide_filtered(conn, row["id"]) if args.execute else conn.execute(
                "SELECT COUNT(*) FROM release WHERE artist_id = ? AND hidden_reason = ?",
                (row["id"], disco.TYPE_FILTERED)).fetchone()[0]
            print(f"{row['name']}: {n} release(s) {'shown again' if args.execute else 'would be shown again'}")
            if args.execute:
                log_event(conn, "catalog.discography", row["name"], f"Showed {n} type-filtered release(s) again", {"n": n})
                conn.commit()
            continue
        found = disco.unwanted_releases(conn, row["id"])
        kinds = Counter(r["type"] for r in found)
        print(f"{row['name']}: {len(found)} release(s) to hide"
              + (" (" + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) + ")" if found else ""))
        if not args.brief:
            for r in found:
                print(f"  - {r['title']} ({(r['release_date'] or 'no date')[:10]}, {r['type']})")
        if args.execute and found:
            n = disco.hide_unwanted(conn, row["id"])
            log_event(conn, "catalog.discography", row["name"], f"Hid {n} compilation/other release(s) the type filter "
                      "would not have added", {"n": n})
            conn.commit()
            print(f"{row['name']}: hid {n}")
    if not args.execute:
        print("discography-cleanup: dry run, nothing written; add --execute to write it")
    return code


def cmd_discography(args, conn) -> int:
    """`sync-catalog --providers tidal,mb,ytm`: the three-provider discography. A dry run (the default) calls no Tidal
    and writes nothing, not even a response cache; --execute syncs Tidal (joint albums count), then writes the merge."""
    from cadence.catalog import discography as disco
    from cadence.sources.ytm import YtmClient
    providers = args.providers
    names = list(args.artist)
    if args.sample:
        names += [n for n in _sample(conn, args.sample) if n not in names]
    if not names and args.all:
        names = [r["name"] for r in conn.execute("SELECT name FROM artist ORDER BY norm_name")]
    if not names:
        print("sync-catalog: give --artist NAME (repeatable), --sample N or --all", file=sys.stderr)
        return 2
    given = {}
    if args.mbid or args.ytm_channel:
        if len(names) != 1:
            print("sync-catalog: --mbid / --ytm-channel need exactly one --artist", file=sys.stderr)
            return 2
        given = {"mb": args.mbid, "ytm": args.ytm_channel}
    cache = conn if args.execute else None   # a dry run leaves even the response cache alone
    mb = MusicBrainz(cache) if "mb" in providers else None
    ytm = YtmClient(conn=cache) if "ytm" in providers else None
    catalog = None
    if args.execute and "tidal" in providers:
        catalog, code = _tidal_catalog(conn, args, "sync-catalog")
        if catalog is None:
            return code
        catalog.max_calls = args.max_calls
    lines = [f"# Discography {'sync' if args.execute else 'dry run'}: {', '.join(disco.LABEL[p] for p in providers)}", ""]
    failed = 0
    for name in names:
        row = _artist_by_name(conn, name)
        if row is None:
            print(f"{name}: not in the ledger")
            failed += 1
            continue
        if catalog is not None and row["tidal_match"] in ("auto", "manual") and row["tidal_id"] is not None:
            try:
                st = sync_artist(conn, catalog, row, collabs=True)
                disco.record_tidal(conn, row, "ok", st["own"])
                folded = disco.fold_into_tidal(conn, row["id"])
                conn.commit()
                if folded:
                    print(f"{row['name']}: {folded} release(s) Tidal now lists too were folded into Tidal's")
            except GatePaused as p:
                conn.rollback()
                print(f"gate paused until {p.until.isoformat()}: {p.reason}")
                return EXIT_PAUSED
            except Exception as exc:
                conn.rollback()
                disco.record_tidal(conn, row, "error", error=f"{type(exc).__name__}: {str(exc)[:150]}")
                conn.commit()
                print(f"{row['name']}: Tidal failed ({type(exc).__name__}); MusicBrainz and YouTube Music go on")
            row = _artist_by_name(conn, name)
        plan = disco.plan_artist(conn, row, mb, ytm, given=given, tidal_preview=not args.execute)
        if args.execute:
            disco.apply(conn, plan)
        out = disco.report_lines(plan, detail=not args.brief)
        lines += out
        print("\n".join(out), flush=True)
        failed += any(p.state == "error" for p in plan.pins.values())
    if args.report:
        try:
            with open(args.report, "x", encoding="utf-8") as f:   # never replaces an existing file
                f.write("\n".join(lines))
        except FileExistsError:
            print(f"sync-catalog: {args.report} already exists; not overwriting it", file=sys.stderr)
            return 2
        print(f"sync-catalog: report written to {args.report}")
    if not args.execute:
        print("sync-catalog: dry run, nothing written; add --execute to write it")
    return 1 if failed else 0


def cmd_sync_catalog(args, conn) -> int:
    if args.providers != ["tidal"] or args.sample or args.execute:
        return cmd_discography(args, conn)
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


def cmd_covers(args, conn) -> int:
    """`covers sync`: store Tidal's cover ids on releases already in the ledger (their listing only; no track calls)."""
    rows, known = covers_due(conn, args.artist)
    if not known:
        print(f"{args.artist}: not in the ledger (import-legacy first)")
        return 1
    if not args.execute:
        from cadence.sources.tidal import RELEASE_FILTERS  # imports tidalapi; no network
        print(f"covers sync: {len(rows)} artist(s) would be refreshed, about {len(rows) * len(RELEASE_FILTERS)} Tidal "
              f"call(s) ({len(RELEASE_FILTERS)} listings each, at least one page each); dry run; add --execute")
        return 0
    if not rows:
        print("covers sync: nothing to refresh; not contacting Tidal")
        return 0
    catalog, code = _tidal_catalog(conn, args, "covers sync")
    if catalog is None:
        return code

    def line(e: dict) -> None:
        print(f"artist {e['i']}/{e['total']}: " + (f"{e['artist']}: error, {e['error']}" if "error" in e
                                                  else f"{e['artist']}: {e['covers']} covers"), flush=True)
    res = sync_covers(conn, catalog, rows, args.max_calls, progress=line)
    have, lack = conn.execute("SELECT COUNT(cover), COUNT(*) - COUNT(cover) FROM release").fetchone()
    db.log_event(conn, "covers.sync", args.artist,
                 f"Cover ids from Tidal: {res['done']} artist(s) refreshed, {res['covers']} release(s) updated, "
                 f"{res['left']} left, stopped={res['stopped']}; {have} release(s) with a cover, {lack} without",
                 {**res, "with_cover": have, "without_cover": lack})
    conn.commit()
    print(f"covers sync: {res['done']} artist(s) done, {res['errors']} error(s), {res['calls']} gate calls, "
          f"stopped={res['stopped']}; {have} release(s) have a cover, {lack} still without")
    if res["stopped"] == "paused":
        print(f"gate paused until {res['until']}")
        return EXIT_PAUSED
    if res["stopped"] == "budget":
        print(f"call budget of {args.max_calls} reached with {res['left']} artist(s) left; run it again to carry on")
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
    source = getattr(args, "source", "tidal")
    if source in ("soulseek", "soulseek-first"):  # soulseek: nothing below may reach Tidal
        if args.quality not in LOSSLESS:
            print(f"fetch: --source {source} needs a lossless --quality ({args.quality} would be lossy)", file=sys.stderr)
            return 2
        if source == "soulseek":
            fallbacks = [f for f in fallbacks if f.name == "soulseek"]  # orpheus (possibly Tidal) never runs
        if not any(f.name == "soulseek" for f in fallbacks):
            if source == "soulseek-first":
                print("fetch: --source soulseek-first needs CADENCE_FALLBACKS=soulseek (or --fallback soulseek); "
                      "using tidal", file=sys.stderr)
                source = "tidal"
            else:
                print("fetch: --source soulseek needs CADENCE_FALLBACKS=soulseek (or --fallback soulseek)", file=sys.stderr)
                return 2
    if source == "soulseek":
        if getattr(args, "hold_lossy", False):
            print("fetch: --hold-lossy is ignored with --source soulseek (no lossy file is ever downloaded)")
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
              f"staging; only those are tried, and "
              + {"soulseek": "Soulseek is", "soulseek-first": "Soulseek is asked first, then Tidal is"}.get(source, "Tidal is")
              + " asked again for each")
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
        if source == "soulseek":
            print("source: soulseek (Tidal is not contacted)")
        elif source == "soulseek-first":
            print("source: soulseek first, then Tidal")
        print("fallbacks: " + (", ".join(f.name for f in fallbacks) + (
            " (the only source; not contacted in a dry run)" if source == "soulseek" else
            " (soulseek is asked for every track first; the others only for tracks Tidal serves lossy; not contacted in "
            "a dry run)" if source == "soulseek-first" else " (asked before any lossy download, only for tracks Tidal "
            "serves lossy; not contacted in a dry run)") if fallbacks else
                               "none (a track Tidal serves only lossy is held in staging)"))
        fetch_items(conn, None, None, items, staging, library, dry_run=True, quality=args.quality, plan=plan)
        return 0
    from cadence.fetch import lock
    try:
        with lock.held(conn, wait=False):
            return _fetch_execute(args, conn, plan, items, staging, library, fallbacks, source)
    except lock.Busy as exc:
        print(f"{getattr(args, 'cmd', 'fetch')}: {exc}; nothing done (try again when it has finished)",
              file=sys.stderr)
        return EXIT_BUSY


def _tidal_or_none(conn) -> tuple[Gate | None, object, str | None, bool]:
    """(gate, session, why not, paused): a logged-in Tidal session, or (None, None, the reason, whether it is a paused
    gate rather than a failed login). For soulseek-first, which has a Soulseek pass to run without Tidal."""
    gate = _gate(conn)
    if until := gate.paused_until():
        return None, None, f"gate paused until {until.isoformat()}", True
    token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
    try:
        return gate, _login(gate, token), None, False
    except GatePaused as p:
        return None, None, f"gate paused until {p.until.isoformat()}: {p.reason}", True
    except Exception as exc:
        return None, None, f"cannot start Tidal session: {exc}", False


def _fetch_execute(args, conn, plan, items, staging, library, fallbacks, source="tidal") -> int:
    gate = session = None  # --source soulseek: no Tidal gate, token or session at all
    tidal_down = tidal_paused = False  # soulseek-first without Tidal: the Soulseek pass runs, its misses are not tried
    if source == "soulseek-first":
        gate, session, why, tidal_paused = _tidal_or_none(conn)
        if why:
            tidal_down = True
            print(f"Tidal skipped ({why}); Soulseek is still tried, its misses are not tried on Tidal",
                  file=sys.stdout if tidal_paused else sys.stderr)
    elif source != "soulseek":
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
                      fallbacks=fallbacks, retry_held=args.retry_held, hold_lossy=args.hold_lossy, source=source)
    _fill_placed(conn, res.get("placed_dirs"))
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
    # Soulseek was off for some tracks: not a plain success (soulseek-first sent those to Tidal, unless Tidal was skipped)
    unsearched = (source == "soulseek" or tidal_down) and bool(res.get("vpn_down") and res.get("unsearched"))
    if unsearched:
        print(f"fetch: --source {source}: the VPN was down for {res['unsearched']} track(s)"
              + (" and Tidal was skipped" if tidal_down else "") + "; they were not searched", file=sys.stderr)
    if (res["stopped"] or res["failed"] or res["conflict"] or res.get("blocked") or res.get("unrecorded")
            or unsearched or (tidal_down and not tidal_paused)):  # a failed Tidal login is an error, a pause is not
        return 1
    return EXIT_PAUSED if tidal_paused and (res["no_lossless"] or res["held_lossy"]) else 0  # the misses wait for Tidal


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


def cmd_metadata_audit(args, conn) -> int:
    """`metadata audit`: how many artists, releases, files and folders lack ids, dates, genres or covers (read-only)."""
    from cadence.catalog import metadata
    res = metadata.audit(conn)
    disk = rows = None
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if library:
        if not Path(library).is_dir():
            print(f"metadata audit: {library} is not a folder", file=sys.stderr)
            return 2
        rows = metadata.audit_folders(conn, Path(library), args.artist)
        disk = metadata.summarize_folders(rows)
    print(metadata.format_audit(res, disk))
    if args.csv:
        if rows is None:
            print("metadata audit: --csv needs the library (set CADENCE_LIBRARY or pass --library DIR)", file=sys.stderr)
            return 2
        try:
            metadata.write_csv(rows, Path(args.csv))
        except FileExistsError:
            print(f"metadata audit: {args.csv} already exists; not overwriting it", file=sys.stderr)
            return 2
        print(f"metadata audit: report written to {args.csv}")
    return 0


MB_BUSY_RETRIES = 2   # extra tries of a folder when MusicBrainz answers 503 / 429 (after the client's own retries)
MB_BUSY_WAIT = 45.0   # seconds, times the attempt number


def cmd_metadata_fill(args, conn) -> int:
    """`metadata fill`: covers from the Cover Art Archive, and with --tags / --embed year, genre and pictures in the files,
    for albums that lack them. Dry run unless --execute (which backs up the ledger first)."""
    import urllib.error
    from cadence.catalog import metadata, onadd
    from cadence.sources.coverart import CoverArt
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library or not Path(library).is_dir():
        print("metadata fill: set CADENCE_LIBRARY or pass --library DIR", file=sys.stderr)
        return 2
    lib = Path(library)
    opts = metadata.Options(covers=not args.no_covers, tags=args.tags, embed=args.embed, ledger=not args.no_ledger)
    if not (opts.covers or opts.tags or opts.embed):
        print("metadata fill: nothing to do (--no-covers without --tags or --embed)", file=sys.stderr)
        return 2
    todo = [f for f in metadata.folders(conn, args.artist) if not f.skip
            and (not args.album or norm_artist(args.album) in norm_artist(f.title or ""))]
    backup_dir = Path(os.environ.get("CADENCE_BACKUP_DIR") or Path(_db_path()).expanduser().parent / "backups")
    journal = None
    if args.execute:
        from cadence.catalog import ytm_match
        try:
            path = ytm_match.make_backup(conn, backup_dir, prefix="metadata-fill")
            journal, jpath = metadata.journal_writer(backup_dir)
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            print(f"metadata fill: cannot back up the ledger first ({exc}); nothing changed", file=sys.stderr)
            return 1
        print(f"metadata fill: ledger backed up to {path}; every change is logged in {jpath}")
    # a dry run builds the MusicBrainz client without the ledger, so not even its response cache is written
    mb = MusicBrainz(conn if args.execute else None)
    caa = CoverArt()
    fallback = onadd.tidal_cover(conn)     # the ledger's Tidal cover, for albums the archive has nothing for
    tally: Counter = Counter()
    print(f"metadata fill{'' if args.execute else ' (dry run)'}: {len(todo)} folder(s) to check"
          + (f", stopping after {args.limit} that need MusicBrainz" if args.limit else "") + " "
          f"(covers {'on' if opts.covers else 'off'}, tags {'on' if opts.tags else 'off'}, embed {'on' if opts.embed else 'off'}); "
          "about one MusicBrainz request a second", flush=True)
    stopped = None
    looked = 0
    try:
        for i, f in enumerate(todo, 1):
            if args.limit and looked >= args.limit:
                break
            tag = f"[{i}/{len(todo)}] {f.artist} / {f.title}:"
            try:
                for attempt in range(MB_BUSY_RETRIES + 1):
                    try:
                        p = metadata.plan_folder(conn, lib, f, opts, mb, caa, fallback)
                        break
                    except urllib.error.HTTPError as exc:       # 503 / 429 after the client's own retries: MusicBrainz is busy
                        if exc.code not in (429, 502, 503, 504) or attempt == MB_BUSY_RETRIES:
                            raise
                        print(f"{tag} MusicBrainz is busy (HTTP {exc.code}); waiting {MB_BUSY_WAIT:.0f}s", flush=True)
                        time.sleep(MB_BUSY_WAIT * (attempt + 1))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                tally["error"] += 1
                print(f"{tag} error: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
                    stopped = "network"
                    break
                continue
            tally[p.status] += 1
            if p.status not in ("complete", "skipped", "local"):
                looked += 1
            acts = p.actions()
            if not acts:
                if p.status not in ("complete", "skipped"):
                    print(f"{tag} {p.status}: {p.note}", flush=True)
                continue
            if args.execute:
                from cadence.fetch import lock
                with lock.held(conn, wait=True, on_wait=lambda: print("    waiting for another fetch to finish", flush=True)):
                    res = metadata.apply_folder(conn, lib, p, journal)
                tally["covers written"] += 1 if res["cover"] else 0
                tally["files changed"] += len(res["files"])
                tally["ledger changes"] += len(res["ledger"])
                db.log_event(conn, "metadata.fill", f.artist, f"{f.title}: " + "; ".join(acts),
                             {"dir": f.dir, "group": p.group, "files": len(res["files"]), "cover": res["cover"],
                              "ledger": res["ledger"]})
                conn.commit()
                print(f"{tag} " + "; ".join(acts) + (f" (errors: {'; '.join(res['errors'][:2])})" if res["errors"] else ""), flush=True)
            else:
                tally["covers found"] += 1 if p.cover and "cover" in p.need else 0
                print(f"{tag} would " + "; ".join(acts), flush=True)
    finally:
        if journal:
            journal.close()
    summary = ", ".join(f"{k} {v}" for k, v in sorted(tally.items()) if v)
    print(f"metadata fill{'' if args.execute else ' (dry run)'}: {summary or 'nothing to do'}"
          + (f"; stopped early ({stopped}); run it again to carry on" if stopped else "")
          + ("" if args.execute else "; add --execute to write"))
    return 1 if stopped else 0


def _ytm_client(conn):
    from cadence.sources.ytm import YtmClient
    return YtmClient(conn=conn)


def _ytm_backup(conn) -> Path | None:
    """The pre-change ledger copy for ytm-match --execute / --undo --execute; None (after a message) when it fails."""
    from cadence.catalog import ytm_match
    folder = os.environ.get("CADENCE_BACKUP_DIR") or str(Path(_db_path()).expanduser().parent / "backups")
    try:
        path = ytm_match.make_backup(conn, folder)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        print(f"ytm-match: cannot back up the ledger first ({exc}); nothing changed", file=sys.stderr)
        return None
    print(f"ytm-match: ledger backed up to {path}")
    return path


def cmd_ytm_match(args, conn) -> int:
    from cadence.catalog import ytm_match
    from cadence.sources.ytm import YtmUnavailable
    if args.batch is not None and not args.undo:
        print("ytm-match: --batch needs --undo", file=sys.stderr)
        return 2
    if args.undo and (args.artist or args.album or args.limit or args.csv):
        print("ytm-match: --undo takes only --batch and --execute", file=sys.stderr)
        return 2
    if args.execute:   # another process (a long fetch) may be writing the ledger: wait for it, 30 s per statement
        ytm_match.widen_busy_timeout(conn)
    if args.undo:
        if args.execute and ytm_match.undo(conn, args.batch, dry_run=True)["events"] and _ytm_backup(conn) is None:
            return 1
        res = ytm_match.undo(conn, args.batch, dry_run=not args.execute)
        what = f"batch {args.batch}" if args.batch is not None else "all batches"
        if not res["events"]:
            print(f"ytm-match: nothing to undo for {what}")
            return 0
        print(f"ytm-match: undo {what} {'done' if args.execute else '(dry run, nothing written; add --execute)'}: "
              f"{res['files']} file(s) back to unmatched, {res['tracks']} track(s), {res['recordings']} recording(s), "
              f"{res['releases']} release(s) removed, {res['review_rows']} link-review row(s) cleared")
        for k in res["kept"]:
            print(f"  kept: {k}")
        for i, msg in res["errors"]:
            print(f"ytm-match: undo of event {i} failed: {msg}", file=sys.stderr)
        if res["regroup_error"]:
            print(f"ytm-match: regroup failed: {res['regroup_error']}", file=sys.stderr)
        return 1 if res["errors"] or res["regroup_error"] else 0
    if args.csv and Path(args.csv).exists():
        print(f"ytm-match: {args.csv} already exists; not overwriting it", file=sys.stderr)
        return 2
    try:
        proposals = ytm_match.plan(conn, _ytm_client(conn), args.artist, args.album, args.limit, args.skip_pending)
    except YtmUnavailable as exc:
        print(f"ytm-match: {exc}", file=sys.stderr)
        return 1
    for p in proposals:
        print(ytm_match.format_proposal(p))
    print(ytm_match.format_summary(proposals))
    left_out = ytm_match.pending_left_out(conn, args.artist, args.album) if args.skip_pending else []
    if args.skip_pending:
        print(f"ytm-match: {ytm_match.format_pending(left_out)}")
    held = ytm_match.review_held(conn, args.artist, args.album)
    if held:
        print(f"ytm-match: {held} unmatched file(s) left out because `cadence link` queued them for review "
              "(see `cadence link --review`)")
    touched = {p.artist_id for p in proposals if p.applicable}
    if touched:
        print(f"ytm-match: --execute also recomputes release groups and recording clusters (regroup) for "
              f"{len(touched)} touched artist(s)")
    if args.csv:
        try:
            ytm_match.write_csv(proposals, Path(args.csv), left_out)
        except FileExistsError:
            print(f"ytm-match: {args.csv} already exists; not overwriting it", file=sys.stderr)
            return 2
    failed = any(p.error for p in proposals)
    if not args.execute:
        print("ytm-match: dry run; the ledger is unchanged (only cached YouTube answers were stored). "
              "--execute applies the apply-able albums; --undo reverses them")
        return 1 if failed else 0
    if not any(p.applicable for p in proposals):
        print("ytm-match: nothing to apply")
        return 1 if failed else 0
    if _ytm_backup(conn) is None:
        return 1
    res = ytm_match.apply(conn, proposals)
    print(f"ytm-match: batch {res['batch']}: {res['files']} file(s) linked (fuzzy) in {res['albums']} album(s); "
          f"{res['releases_created']} release(s) created, {res['releases_reused']} reused, {res['tracks_created']} "
          f"track(s) recorded; undo with `cadence ytm-match --undo --batch {res['batch']} --execute`")
    if res["editions_skipped"]:
        print(f"ytm-match: {len(res['editions_skipped'])} album(s) skipped (several YouTube editions, not supported "
              "by --execute): " + "; ".join(res["editions_skipped"]))
    if res["foreign_files"]:
        print(f"ytm-match: {res['foreign_files']} explained file(s) skipped: they belong to a different ledger artist")
    for label, msg in res["conflicts"]:
        print(f"ytm-match: {label}: skipped, conflict: {msg}", file=sys.stderr)
    if res["stale"]:
        print(f"ytm-match: {len(res['stale'])} album(s) skipped (their files are no longer unmatched): "
              + "; ".join(res["stale"]))
    for label, msg in res["errors"]:
        print(f"ytm-match: {label}: rolled back: {msg}", file=sys.stderr)
    if res["regroup_error"]:
        print(f"ytm-match: regroup failed: {res['regroup_error']}", file=sys.stderr)
    return 1 if failed or res["errors"] or res["conflicts"] or res["regroup_error"] else 0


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
    if args.hold or args.unhold or args.held:
        return _link_hold(args, conn, artist_id)
    if args.distance_undo is not None:
        return _link_distance_undo(args, conn)
    if args.execute and not args.distance:
        print("link: --execute only goes with --distance or --distance-undo (plain `link` has always written)",
              file=sys.stderr)
        return 1
    if args.distance_report or (args.distance and not args.execute):
        rep = distance_report(conn, artist_id, args.limit)   # SELECTs only
        print(json.dumps(rep, indent=2) if args.json else format_distance_report(rep))
        if not args.distance_report:
            print("link --distance: dry run, nothing written (add --execute to link the strong ones)")
        return 0
    s = link_files(conn, artist_id, args.rematch, args.distance)
    audit = s.pop("distance_links", [])   # what the distance tier linked: its own event (the undo reads it)
    held = f", {s['held']} held" if s["held"] else ""
    dmsg = f", {s['distance']} by distance" if args.distance else ""
    if audit:
        cur = conn.execute("INSERT INTO event_log(kind, subject, message, data_json) VALUES (?, ?, ?, ?)",
                           (DISTANCE_EVENT, args.artist, f"link --distance: {s['distance']} file(s) linked",
                            json.dumps({"artist": args.artist, "total": s["distance"], "links": audit})))
        audit_id = cur.lastrowid
    db.log_event(conn, "match", args.artist, f"link: {s['matched']} of {s['files']} file(s) matched "
                 f"({s['isrc']} by ISRC, {s['fuzzy']} by title+duration{dmsg}), {s['unmatched']} unmatched, "
                 f"{s['ambiguous']} ambiguous, {s['no_longer_matches']} no longer matching (link kept){held}", s)
    conn.commit()
    print(f"link: {s['files']} files, {s['matched']} matched ({s['isrc']} isrc, {s['fuzzy']} fuzzy{dmsg}), "
          f"{s['unmatched']} unmatched, {s['ambiguous']} ambiguous, {s['no_longer_matches']} no longer matching{held}"
          + ("; see `cadence link --review`" if s["ambiguous"] or s["no_longer_matches"] else ""))
    if audit:
        print(f"link --distance: undo with `cadence link --distance-undo {audit_id} --execute`"
              + (f" (the audit lists {len(audit)} of {s['distance']} files)" if len(audit) < s["distance"] else ""))
    return 0


def _link_distance_undo(args, conn) -> int:
    """`link --distance-undo EVENT_ID`: a dry run unless --execute (then the ledger is backed up first, as for ytm-match)."""
    from cadence.catalog import ytm_match
    try:
        res = distance_undo(conn, args.distance_undo, dry_run=True)
        if args.execute:
            folder = os.environ.get("CADENCE_BACKUP_DIR") or str(Path(_db_path()).expanduser().parent / "backups")
            try:
                print(f"link: ledger backed up to {ytm_match.make_backup(conn, folder)}")
            except (OSError, RuntimeError, sqlite3.Error) as exc:
                print(f"link: cannot back up the ledger first ({exc}); nothing changed", file=sys.stderr)
                return 1
            res = distance_undo(conn, args.distance_undo, dry_run=False)
    except ValueError as exc:
        print(f"link: {exc}", file=sys.stderr)
        return 1
    print(f"link --distance-undo {args.distance_undo} {'done' if args.execute else '(dry run, nothing written; add --execute)'}: "
          f"{res['files']} file(s) back to unmatched, {res['skipped']} skipped (no longer linked to that recording)"
          + (f"; the audit lists {res['listed']} of {res['total']} files" if res["listed"] < res["total"] else ""))
    return 0


def _link_hold(args, conn, artist_id) -> int:
    """`link --hold / --unhold / --held`: the hold list (files `link` and `scan` never match). Only --held is read-only."""
    ids = held_files(conn)
    if args.held:
        shown = 0
        for i in ids:
            f = conn.execute("SELECT path, match, artist_id FROM file WHERE id = ?", (i,)).fetchone()
            if artist_id is not None and (f is None or f["artist_id"] != artist_id):
                continue
            print(f"{i}  {f['path']}  {f['match']}" if f else f"{i}  (no such file)")
            shown += 1
        print(f"link --held: {shown} file(s) held")
        return 0
    want = sorted(set(args.hold or args.unhold))
    if args.hold:
        unknown = [i for i in want if conn.execute("SELECT 1 FROM file WHERE id = ?", (i,)).fetchone() is None]
        if unknown:
            print(f"link --hold: no file with id {', '.join(map(str, unknown))}; nothing changed", file=sys.stderr)
            return 1
        new = sorted(set(ids) | set(want))
    else:
        new = [i for i in ids if i not in want]
    set_held_files(conn, new)
    kind = "link.hold" if args.hold else "link.unhold"
    db.log_event(conn, kind, args.artist, f"{kind.replace('.', ' ')}: file id(s) {', '.join(map(str, want))}; "
                 f"{len(new)} held now", {"ids": want, "held": new})
    conn.commit()
    print(f"link --{'hold' if args.hold else 'unhold'}: id(s) {', '.join(map(str, want))}; {len(new)} file(s) held now")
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


def _short(mbid: str | None) -> str:
    return (mbid or "")[:8]


def _same_person(conn, info: dict, own_id: int) -> list:
    """Other ledger artists that carry this MusicBrainz id or one of its names (as their name or an alias): the artist
    probably exists twice. (`artistid.find_existing` answers None for exactly this case, so it is not used.)"""
    from cadence.catalog import artistid
    found = {r["id"]: r for r in conn.execute("SELECT * FROM artist WHERE mbid = ? AND id != ?", (info["mbid"], own_id))}
    for name in artistid._names(info, hints=False):  # (a "Search hint" is not a name)
        keys = sorted(artistid._keys(name))
        marks = ",".join("?" * len(keys))
        for r in conn.execute(f"SELECT * FROM artist WHERE id != ? AND norm_name IN ({marks}) UNION "
                              f"SELECT a.* FROM artist_alias al JOIN artist a ON a.id = al.artist_id "
                              f"WHERE a.id != ? AND al.alias_norm IN ({marks})", (own_id, *keys, own_id, *keys)):
            found[r["id"]] = r
    return list(found.values())


def cmd_artist_identify(args, conn) -> int:
    """MusicBrainz identity for artists that have none (mbid + every spelling as an alias). Dry run unless --execute."""
    from cadence.catalog import artistid
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"artist identify: no artist '{args.artist}'", file=sys.stderr)
            return 1
        rows = [row]
    else:
        rows = [r for r in conn.execute("SELECT * FROM artist WHERE mbid IS NULL OR mbid = '' ORDER BY id")
                if not is_various(r["name"])]
    skip = {str(x).strip().lower() for x in getattr(args, "skip", None) or []}
    rows = [r for r in rows if str(r["id"]) not in skip and r["norm_name"] not in {norm_artist(x) for x in skip}]
    skip_aliases = frozenset(norm_artist(x) for x in getattr(args, "skip_alias", None) or [])
    if args.limit:
        rows = rows[:args.limit]
    mb = MusicBrainz(conn)
    tally = {"linked": 0, "ambiguous": 0, "none": 0, "error": 0}
    pairs: set[tuple[int, int]] = set()
    print(f"artist identify{'' if args.execute else ' (dry run)'}: {len(rows)} artist(s) to ask MusicBrainz about "
          "(about one request per second each)", flush=True)
    done = 0
    try:
        for done, r in enumerate(rows, 1):
            diag: dict = {}
            info, warning = artistid.identify(conn, mb, r["name"], diag)
            tag = f"[{done}/{len(rows)}] {r['id']} {r['name']}:"
            if warning:
                tally["error"] += 1
                print(f"{tag} error: {warning}", flush=True)
            elif info is None:
                kind = "ambiguous" if diag.get("matched", 0) > 1 else "none"
                tally[kind] += 1
                print(f"{tag} {kind}" + (" (more than one MusicBrainz artist is exactly this name; nothing linked)"
                                         if kind == "ambiguous" else " (MusicBrainz has no artist of exactly this name)"),
                      flush=True)
            elif r["mbid"] and r["mbid"] != info["mbid"]:
                tally["error"] += 1
                print(f"{tag} error: it has mbid {_short(r['mbid'])} but MusicBrainz says {_short(info['mbid'])} "
                      f"'{info['name']}'; nothing changed", flush=True)
            else:
                tally["linked"] += 1
                others = _same_person(conn, info, r["id"])
                if args.execute:
                    from cadence.fetch import lock
                    with lock.held(conn, wait=True, on_wait=lambda: print("    waiting for another fetch to finish",
                                                                         flush=True)):  # (held only while writing)
                        got = artistid.link_identity(conn, r["id"], info, skip_aliases=skip_aliases)
                        db.log_event(conn, "artist.identify", r["name"],
                                     f"'{r['name']}' is MusicBrainz artist {info['mbid']} '{info['name']}': "
                                     f"{len(got['aliases'])} alias(es) added", {"mbid": info["mbid"], "name": info["name"],
                                                                               **{k: got[k] for k in ("aliases", "collisions", "taken", "skipped")}})
                        conn.commit()
                else:
                    got = artistid.link_identity(conn, r["id"], info, dry=True, skip_aliases=skip_aliases)  # writes nothing
                verb = "added" if args.execute else "would be added"
                note = f"{len(got['aliases'])} alias(es) {verb}" + (f" ({'; '.join(got['aliases'])})" if got["aliases"] else "")
                if got["skipped"]:
                    note += "; left out: " + ", ".join(f"{a} ({why})" for a, why in got["skipped"])
                if got["collisions"]:
                    note += f", not taken (another artist's name): {', '.join(got['collisions'])}"
                if got["taken"]:
                    note += f"; {got['taken']} file(s) tagged with those names {'moved' if args.execute else 'would move'} here"
                print(f"{tag} linked to {info['mbid']} '{info['name']}', {note}", flush=True)
                for o in others:
                    pairs.add(tuple(sorted((r["id"], o["id"]))))
                    print(f"    DUPLICATE PAIR: {r['id']} '{r['name']}' and {o['id']} '{o['name']}' look like one person; "
                          f"{'the identity is recorded but ' if args.execute else ''}nothing is merged. See `cadence artist "
                          "duplicates`, then `cadence artist merge FROM TO`", flush=True)
    except KeyboardInterrupt:
        print(f"artist identify: stopped after {done - 1} of {len(rows)}; what was linked is kept", file=sys.stderr)
        conn.rollback()
        return 130
    print(f"artist identify: {tally['linked']} linked, {tally['ambiguous']} ambiguous, {tally['none']} none, "
          f"{tally['error']} error(s)" + ("" if args.execute else "; dry run, nothing recorded (add --execute)"))
    if pairs:
        print(f"artist identify: {len(pairs)} possible duplicate pair(s): run `cadence artist duplicates`")
    return 1 if tally["error"] else 0


def cmd_artist_match(args, conn) -> int:
    """Tidal, YouTube Music and MusicBrainz ids for artists that lack one (catalog/artistids.py). Only an exact, single match
    is ever recorded; anything else is shown (dry run, the default: no ledger write, not even a response cache) or left
    'ambiguous'. Network: the platforms asked."""
    from cadence.catalog import artistid, artistids, discography
    from cadence.sources.ytm import YtmClient
    if args.artist:
        row = _artist_by_name(conn, args.artist)
        if row is None:
            print(f"artist match: no artist '{args.artist}'", file=sys.stderr)
            return 1
        rows = [row]
    else:
        rows = [r for r in conn.execute(
            "SELECT * FROM artist a WHERE (tidal_id IS NULL OR tidal_match NOT IN ('auto', 'manual') "
            "OR ytm_channel_id IS NULL OR ytm_channel_id = '' OR mbid IS NULL OR mbid = '') "
            "AND (EXISTS (SELECT 1 FROM file f WHERE f.artist_id = a.id) OR EXISTS "
            "(SELECT 1 FROM release r WHERE r.artist_id = a.id)) ORDER BY id") if not is_various(r["name"])]
    if args.limit:
        rows = rows[:args.limit]
    wanted = set(args.providers)
    cache = conn if args.execute else None
    mb = MusicBrainz(cache) if "mb" in wanted else None
    ytm = YtmClient(conn=cache) if "ytm" in wanted else None
    tidal = None
    if "tidal" in wanted:
        tidal, code = _tidal_catalog(conn, args, "artist match")
        if tidal is None:
            return code
    print(f"artist match{'' if args.execute else ' (dry run)'}: {len(rows)} artist(s)", flush=True)
    for n, r in enumerate(rows, 1):
        tag = f"[{n}/{len(rows)}] {r['id']} {r['name']}:"
        have = {"tidal": r["tidal_id"] is not None and r["tidal_match"] in ("auto", "manual"),
                "ytm": bool(r["ytm_channel_id"]), "mb": bool(r["mbid"])}
        if args.execute:
            notes = artistids.match_platforms(conn, r["id"], tidal=tidal if not have["tidal"] else None,
                                              tidal_new=True, ytm=ytm if not have["ytm"] else None,
                                              mb=mb if not have["mb"] else None)
            print(f"{tag} " + ("; ".join(notes) if notes else "matched"), flush=True)
            continue
        parts = []
        if tidal is not None and not have["tidal"]:
            try:
                state, tid, cands = artistids.tidal_evidence(conn, tidal, r)
                parts.append(f"Tidal: {state}" + (f" {tid}" if tid else "")
                             + (" " + str([(c["id"], c["name"], c["overlap"]) for c in cands]) if cands else "")
                             + (" (would be linked)" if state == "auto" else " (needs a choice)" if state == "ambiguous" else ""))
            except Exception as exc:
                parts.append(f"Tidal: error {type(exc).__name__}")
        if ytm is not None and not have["ytm"]:
            p = artistids.ytm_evidence(conn, ytm, r)
            parts.append(f"YouTube Music: {p.state}" + (f" {p.id} ({p.how}, {p.overlap} shared)" if p.id else "")
                         + (f" {[(c['id'], c['name'], c['overlap']) for c in p.candidates]}" if p.candidates else "")
                         + (f" {p.error}" if p.error else ""))
        if mb is not None and not have["mb"]:
            info, warning = artistid.identify(conn, mb, r["name"])
            parts.append("MusicBrainz: " + (warning or (f"{info['mbid']} '{info['name']}'" if info else "no single exact artist")))
        print(f"{tag} " + (" | ".join(parts) or "nothing missing"), flush=True)
    if not args.execute:
        print("artist match: dry run, nothing recorded (add --execute)")
    return 0


def cmd_artist_duplicates(args, conn) -> int:
    from cadence.catalog import artistmerge
    groups = artistmerge.suggestions(conn)
    for n, g in enumerate(groups, 1):
        print(f"group {n}: " + "; ".join(g["reasons"]))
        for a in g["artists"]:
            print(f"  {a['id']:>5}  {a['name']}   files {a['files']}, releases {a['releases']}"
                  + (f", tidal {a['tidal_id']}" if a["tidal_id"] is not None else "")
                  + (f", mbid {_short(a['mbid'])}" if a["mbid"] else "") + ("   <- keep" if a["id"] == g["to"] else ""))
        for c in g["commands"]:
            print(f"  {c}")
        for note in g["notes"]:
            print(f"  (not suggested: {note})")
    if not groups:
        print("artist duplicates: none")
    return 0


def _backup_before(conn, what: str) -> Path | None:
    """cadence-before-<what>-<UTC time>.db in the backup folder; None (after a message) when it fails."""
    from datetime import datetime, timezone
    folder = Path(os.environ.get("CADENCE_BACKUP_DIR") or Path(_db_path()).expanduser().parent / "backups")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return db.backup(conn, folder / f"cadence-before-{what}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.db")
    except (OSError, sqlite3.Error) as exc:
        print(f"{what}: cannot back up the ledger first ({exc}); nothing changed", file=sys.stderr)
        return None


def _print_merge_plan(pl: dict) -> None:
    f, t = pl["from"], pl["to"]
    print(f"artist merge: {f['id']} '{f['name']}'  ->  {t['id']} '{t['name']}'   (library {pl['library']})")
    for r in pl["refusals"]:
        print(f"  REFUSED: {r}")
    if pl["refusals"]:
        return
    if pl.get("pending"):
        print("  (an earlier run of this merge was cut short: this finishes it)")
    print(f"releases to repoint: {len(pl['releases'])}")
    for r in pl["releases"]:
        print(f"  release {r['id']}: {r['title']}" + (f" ({r['version']})" if r["version"] else ""))
    kinds: dict[str, int] = {}
    for e in pl["files"]:
        kinds[e["action"]] = kinds.get(e["action"], 0) + 1
    print(f"files: {len(pl['files'])} (" + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) + ")")
    for e in pl["files"]:
        line = f"  {e['action']:<8} {e['old']}" + (f"  ->  {e['new']}" if e["new"] and e["new"] != e["old"] else "")
        print(line + (f"   [{e['reason']}]" if e["reason"] else ""))
        for tag, key in (("ALBUMARTIST", "albumartist"), ("ARTIST", "artist")):
            if e["tags"] and e["tags"][key]:
                old, new = e["tags"][key]
                print(f"           tag {tag}: {old} -> {new}")
    if pl["references"]:
        print("other rows that point at it: " + ", ".join(f"{k} {n}" for k, n in sorted(pl["references"].items())))
    if pl["copy"]:
        print("TO takes: " + ", ".join(f"{k} {v}" for k, v in pl["copy"].items()))
    side = [x for x in pl["sidecars"]]
    if side:
        print(f"sidecars (files the ledger does not know, they travel with the album): {len(side)}")
        for x in side:
            print(f"  {x['action']:<8} {x['old']}" + (f"  ->  {x['new']}" if x["action"] == "move" else f"   [{x['reason']}]"))
    for line in _stay_lines(pl["stay"], f["name"], t["name"]):
        print(line)
    print(f"card picks to rewrite: {len(pl['picks'])}")
    for p in pl["picks"]:
        print(f"  {p['scope']} '{p['key']}' -> '{p['new']}': {p['action']}")
    print(f"aliases: '{f['name']}' becomes an alias of '{t['name']}'; {pl['alias_rows']} alias row(s) of {f['name']} move over")
    if pl["leftover_dirs"]:
        print("library folders that stay (they hold other files): " + ", ".join(pl["leftover_dirs"]))
    print(f"final: artist {f['id']} '{f['name']}' is deleted" if pl["delete_from"] else
          f"final: artist {f['id']} '{f['name']}' stays until the skipped file(s) are dealt with and the merge is run again")


def _abandon_pending(args, conn) -> int:
    from cadence.catalog import artistmerge as am
    from cadence.fetch import lock
    pend = am.pending(conn)
    if pend is None:
        print("artist merge: no unfinished merge is saved; nothing to clear")
        return 0
    print(f"artist merge: the saved intent is the merge of '{pend['from_name']}' (id {pend['from_id']}) into "
          f"'{pend['to_name']}' (id {pend['to_id']}): {len(pend['moved'])} file(s) had been moved, "
          f"{len(pend['picks'])} card pick(s) and {len(pend['lossless'])} folder(s) of lossless_wait still to rewrite")
    if not args.execute:
        print("artist merge: dry run; --abandon-pending --execute clears it (no file is touched, nothing is undone)")
        return 0
    try:
        with lock.held(conn, wait=False):
            if _backup_before(conn, "artist-merge-abandon") is None:
                return 1
            am.abandon(conn)
            conn.commit()
    except lock.Busy as exc:
        print(f"artist merge: {exc}; nothing done", file=sys.stderr)
        return EXIT_BUSY
    print("artist merge: the saved intent is cleared; files and the ledger are as they are")
    return 0


def _stay_lines(stay: dict, frm: str, to: str) -> list[str]:
    """What the owner must know about files that do not move."""
    out = []
    if stay.get("missing"):
        out.append(f"  {stay['missing']} file(s) stay at their old path (they are not on disk): their rows will belong to "
                   f"'{to}' but still point at the old folder, and the card picks for those albums stay keyed on the old folder")
    if stay.get("skipped"):
        out.append(f"  {stay['skipped']} file(s) are skipped and stay where they are: their rows stay with '{frm}' (so '{frm}' "
                   "is kept) until you deal with them and run the same command again")
    return out


def cmd_artist_merge(args, conn) -> int:
    from cadence.catalog import artistmerge as am
    from cadence.fetch import lock
    if args.abandon_pending:
        return _abandon_pending(args, conn)
    if not args.source or not args.target:
        print("artist merge: give FROM and TO (or --abandon-pending --execute)", file=sys.stderr)
        return 2
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library:
        print("artist merge: set CADENCE_LIBRARY or pass --library DIR", file=sys.stderr)
        return 1
    if any(ord(c) < 32 for c in f"{args.source}{args.target}"):
        print("artist merge: a name holds a control character (a NUL or a newline): use the artist id", file=sys.stderr)
        return 1
    finishing = None  # the saved intent of an unfinished merge whose FROM is already gone
    try:
        to = am.resolve(conn, args.target)
        try:
            frm = am.resolve(conn, args.source)
        except am.MergeError:
            pend = am.pending(conn)
            if am.pending_matches(pend, args.source, to):
                frm, finishing = None, pend
            elif (done := am.already_merged(conn, args.source, to)) is not None:
                print(f"artist merge: '{args.source}' was already merged into '{done['to']['name']}' (id {done['to']['id']}): "
                      "nothing to do")
                return 0
            else:
                raise
        pl = am.plan(conn, library, frm, to, args.allow_missing, am.pending(conn)) if frm is not None else None
    except am.MergeError as exc:
        print(f"artist merge: {exc}", file=sys.stderr)
        return 1
    if not args.execute:
        if finishing:
            print(f"artist merge: an earlier merge of '{finishing['from_name']}' into '{to['name']}' is unfinished (the "
                  "artist is gone; the card picks, alias, log and empty folders are left): add --execute to finish it")
            return 0
        _print_merge_plan(pl)
        print("artist merge: dry run, nothing written (add --execute)" if not pl["refusals"] else "artist merge: refused")
        return 1 if pl["refusals"] else 0
    try:
        with lock.held(conn, wait=False):
            if finishing is None:
                frm, to = am.resolve(conn, frm["id"]), am.resolve(conn, to["id"])  # (re-read under the lock)
                pl = am.plan(conn, library, frm, to, args.allow_missing, am.pending(conn))
                if pl["refusals"]:
                    _print_merge_plan(pl)
                    print("artist merge: refused; nothing changed", file=sys.stderr)
                    return 1
            other = am.pending(conn)
            if other and not (finishing or am._is_pair(other, frm, to)):  # (before anything is written, backup included)
                print(f"artist merge: an earlier merge of '{other['from_name']}' (id {other['from_id']}) into "
                      f"'{other['to_name']}' (id {other['to_id']}) is unfinished: run `cadence artist merge {other['from_id']} "
                      f"{other['to_id']} --execute` first, or give it up with `cadence artist merge --abandon-pending --execute`; "
                      "nothing changed", file=sys.stderr)
                return 1
            saved = _backup_before(conn, "artist-merge")
            if saved is None:
                return 1
            print(f"artist merge: ledger backed up to {saved}")
            res = (am.finish(conn, library, to) if finishing else
                   am.execute(conn, library, frm, to, allow_missing=args.allow_missing))
    except lock.Busy as exc:
        print(f"artist merge: {exc}; nothing done (try again when it has finished)", file=sys.stderr)
        return EXIT_BUSY
    except am.MergeError as exc:
        print(f"artist merge: {exc}", file=sys.stderr)
        return 1
    name = finishing["from_name"] if finishing else frm["name"]
    print(f"artist merge: {res['moved']} file(s) moved, {res['adopted']} adopted, {res['repointed']} repointed, "
          f"{res['sidecars']} sidecar(s) moved, {len(res['missing'])} not in the library, {res['picks']} card pick(s) rewritten, "
          f"{len(res['removed_dirs'])} empty folder(s) removed" + (f", {res['orphans']} leftover temporary file(s) deleted"
                                                                    if res.get("orphans") else ""))
    for line in _stay_lines({"missing": len(res["missing"]), "skipped": len([x for x in res["skipped"] if x[0] != "(alias)"])},
                            name, to["name"]):
        print(line)
    for old, why in res["skipped"]:
        print(f"  skipped {old}: {why}")
    for old, why in res["failed"]:
        print(f"  FAILED {old}: {why}", file=sys.stderr)
    for old in res["missing"]:
        print(f"  not in the library (row kept as is): {old}")
    for note in res["picks_dropped"]:
        print(f"  card pick dropped, the target already had a rule: {note}")
    if res.get("alias_error"):
        print(f"  alias not added: {res['alias_error']}")
    if res["deleted"]:
        print(f"artist merge: '{name}' is merged into '{to['name']}' and removed; run `cadence regroup --artist "
              f"'{to['name']}'` to regroup its releases")
        return 0
    print(f"artist merge: '{name}' is kept: deal with the skipped/failed file(s), then run the same command again",
          file=sys.stderr)
    return 1


# ---- trash: lossy library files moved to a quarantine folder (restorable); only `trash empty` deletes ----

TRASH_IDS_MAX = 5000


def _id_list(text: str) -> list[int]:
    """`--ids 1,2,3`: comma-separated positive whole numbers, no blanks, no duplicates, at most TRASH_IDS_MAX."""
    parts = text.split(",")
    if not all(re.fullmatch(r"[1-9][0-9]{0,14}", p) for p in parts):
        raise argparse.ArgumentTypeError(f"{text!r}: expected positive whole numbers separated by commas, like 1,2,3")
    ids = [int(p) for p in parts]
    if len(set(ids)) != len(ids):
        raise argparse.ArgumentTypeError(f"{text!r}: an id is listed twice")
    if len(ids) > TRASH_IDS_MAX:
        raise argparse.ArgumentTypeError(f"at most {TRASH_IDS_MAX} ids")
    return ids


def _non_negative(v: str) -> int:
    n = int(v)
    if n < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return n


def _trash_root(cmd: str) -> str | None:
    """$CADENCE_TRASH when it is an existing folder; else None after a one-line error."""
    root = os.environ.get("CADENCE_TRASH")
    if not root or not os.path.isdir(root):
        print(f"{cmd}: set CADENCE_TRASH to the trash folder (an existing directory)"
              + (f"; {root!r} is not one" if root else ""), file=sys.stderr)
        return None
    return root


def _under_prefix(text: str) -> str | None:
    """The library-relative folder `--under` names ('Artist/Album', a trailing slash allowed), None when it is hostile:
    absolute, an empty / '.' / '..' part, or a control character."""
    s = text.rstrip("/")
    if not s or s.startswith("/") or any(ord(c) < 32 for c in s) or any(p in ("", ".", "..") for p in s.split("/")):
        return None
    return s


def _trash_selection(conn, args) -> list[int] | str:
    """The file ids to quarantine, or an error message."""
    if args.ids is not None:
        return args.ids
    if args.artist_id is not None:
        if conn.execute("SELECT 1 FROM artist WHERE id = ?", (args.artist_id,)).fetchone() is None:
            return f"no artist {args.artist_id}"
        rows = conn.execute("SELECT id FROM file WHERE artist_id = ? AND lossy = 1 ORDER BY path", (args.artist_id,))
    else:
        prefix = _under_prefix(args.under)
        if prefix is None:
            return f"--under {args.under!r}: give a folder inside the library, like 'Artist/Album' (no '..', no leading '/')"
        folder = prefix + "/"   # a path-component boundary: 'Artist/Alb' must not match 'Artist/Album 2'
        rows = conn.execute("SELECT id FROM file WHERE lossy = 1 AND substr(path, 1, ?) = ? ORDER BY path",
                            (len(folder), folder))
    ids = [r["id"] for r in rows]
    return ids if ids else "no lossy file matches"


def _trash_rate(i: dict) -> str:
    b = i["bitrate"]
    return f"{i['codec'] or '?'}" + (f"/{round(b / 1000) if b >= 1000 else b}k" if b else "")


def cmd_trash_move(args, conn) -> int:
    from cadence.fetch import lock
    from cadence.ledger import trash
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library:
        print("trash move: set CADENCE_LIBRARY or pass --library DIR", file=sys.stderr)
        return 1
    root = _trash_root("trash move")
    if root is None:
        return 1
    ids = _trash_selection(conn, args)
    if isinstance(ids, str):
        print(f"trash move: {ids}", file=sys.stderr)
        return 2 if ids.startswith("--under") else 1
    try:
        pl = trash.move(conn, library, root, ids, dry_run=True)["plan"]
    except trash.TrashError as exc:
        print(f"trash move: {exc}", file=sys.stderr)
        return 1
    for i in pl["items"]:
        if i["problem"]:
            print(f"{i['id']:>7}  {i['path'] or '(no such file)'}  SKIPPED: {i['problem']}")
        else:
            print(f"{i['id']:>7}  {i['path']}  {_trash_rate(i)}  {picks_human(i['size'])}  "
                  f"lossless copy: {'yes' if i['twin'] else 'no'}")
    print(f"trash move: {pl['files']} file(s), {picks_human(pl['bytes'])}" + (f", {pl['problems']} skipped" if pl["problems"] else ""))
    if pl["no_twin"]:
        print(f"WARNING: {pl['no_twin']} file(s) have no lossless copy: those tracks will be missing from the library")
    if not pl["files"]:
        print("trash move: nothing can be moved", file=sys.stderr)
        return 1
    if not args.execute:
        print("trash move: nothing was changed: add --execute to move them")
        return 0
    try:
        with lock.held(conn, wait=False):
            res = trash.move(conn, library, root, ids, note=args.note, dry_run=False)   # backs the ledger up first
    except lock.Busy as exc:
        print(f"trash move: {exc}; nothing done (try again when it has finished)", file=sys.stderr)
        return EXIT_BUSY
    except trash.TrashError as exc:
        print(f"trash move: {exc}", file=sys.stderr)
        return 1
    print(f"trash move: batch {res['batch']}: {res['moved']} file(s) moved, {picks_human(res['bytes'])}, "
          f"{len(res['failed'])} failed")
    for s in res["skipped"]:
        print(f"  skipped {s['path']}: {s['problem']}")
    for f in res["failed"]:
        print(f"  FAILED {f['path']}: {f['error']}", file=sys.stderr)
    if res["batch"]:
        print(f"trash move: undo with `cadence trash restore --batch {res['batch']} --execute`")
    return 1 if res["failed"] else 0


def cmd_trash_list(args, conn) -> int:
    from cadence.ledger import trash
    rows = trash.list_batches(conn)
    for b in rows:
        print(f"{b['id']:>5}  {b['created_at']}  {b['n_files']:>5} file(s)  {picks_human(b['bytes']):>9}  {b['state']}"
              + (f"  {b['note']}" if b["note"] else ""))
    if not rows:
        print("trash list: no batches")
    return 0


def cmd_trash_show(args, conn) -> int:
    from cadence.ledger import trash
    try:
        b = trash.show_batch(conn, args.batch_id)
    except trash.TrashError as exc:
        print(f"trash show: {exc}", file=sys.stderr)
        return 1
    print(f"batch {b['id']}: {b['created_at']}, {b['n_files']} file(s), {picks_human(b['bytes'])}, {b['state']}"
          + (f", {b['note']}" if b["note"] else ""))
    for i in b["items"]:
        print(f"{i['id']:>7}  {i['state']:<8}  {picks_human(i['size']):>9}  {i['path']}")
    return 0


def cmd_trash_restore(args, conn) -> int:
    from cadence.ledger import trash
    from cadence.fetch import lock
    library = args.library or os.environ.get("CADENCE_LIBRARY")
    if not library:
        print("trash restore: set CADENCE_LIBRARY or pass --library DIR", file=sys.stderr)
        return 1
    root = _trash_root("trash restore")
    if root is None:
        return 1
    try:
        with (lock.held(conn, wait=False) if args.execute else contextlib.nullcontext()):   # a real run writes library paths
            res = trash.restore(conn, library, root, batch_id=args.batch, item_ids=args.items, dry_run=True)
            if args.execute and res["restored"]:
                if _backup_before(conn, "trash-restore") is None:
                    return 1
                res = trash.restore(conn, library, root, batch_id=args.batch, item_ids=args.items, dry_run=False)
    except lock.Busy as exc:
        print(f"trash restore: {exc}; nothing done (try again when it has finished)", file=sys.stderr)
        return EXIT_BUSY
    except trash.TrashError as exc:
        print(f"trash restore: {exc}", file=sys.stderr)
        return 1
    for s in res["skipped"]:
        print(f"  skipped {s['path']}: {s['reason']}")
    print(f"trash restore: {res['restored']} file(s) " + ("restored" if args.execute else "would be restored")
          + f", {len(res['skipped'])} skipped")
    if not args.execute:
        print("trash restore: nothing was changed: add --execute to restore them")
    return 0


def cmd_trash_empty(args, conn) -> int:
    from cadence.ledger import trash
    from cadence.fetch import lock
    root = _trash_root("trash empty")
    if root is None:
        return 1
    try:
        with (lock.held(conn, wait=False) if args.execute else contextlib.nullcontext()):
            res = trash.empty(conn, root, older_than_days=args.older_than, dry_run=True)
            if args.execute and res["files"]:
                if _backup_before(conn, "trash-empty") is None:
                    return 1
                res = trash.empty(conn, root, older_than_days=args.older_than, dry_run=False)
    except lock.Busy as exc:
        print(f"trash empty: {exc}; nothing done (try again when it has finished)", file=sys.stderr)
        return EXIT_BUSY
    except trash.TrashError as exc:
        print(f"trash empty: {exc}", file=sys.stderr)
        return 1
    print(f"trash empty: {res['files']} file(s), {picks_human(res['bytes'])} "
          + ("permanently deleted" if args.execute else "would be permanently deleted")
          + f" (batches at least {args.older_than} day(s) old)"
          + (f"; {res['missing']} already missing from the trash" if res["missing"] else ""))
    if not args.execute:
        print("trash empty: nothing was changed: add --execute to delete them for good")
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


def _fill_placed(conn, dirs, out=print) -> dict | None:
    """Cover, year, genre and release date for the album folders a grab just placed (catalog/onadd.py), before the media servers
    are told. On unless CADENCE_FILL_ON_ADD=0; never fails the run."""
    from cadence.catalog import onadd
    library = os.environ.get("CADENCE_LIBRARY")
    if not dirs or not library or not onadd.enabled():
        return None
    try:
        from cadence.ledger.db import log_event
        from cadence.sources.coverart import CoverArt
        res = onadd.fill_placed(conn, library, dirs, mb=MusicBrainz(conn), caa=CoverArt(), out=out)
        if res["covers"] or res["tags"] or res["ledger"] or res["errors"]:
            log_event(conn, "album.metadata", ", ".join(sorted(dirs))[:200],
                      f"Metadata for {res['folders']} album folder(s): {res['covers']} cover(s), {res['tags']} file(s) tagged, "
                      f"{res['ledger']} ledger change(s)" + (f", {len(res['errors'])} problem(s)" if res["errors"] else ""), res)
            conn.commit()
        return res
    except Exception as exc:
        out(f"metadata: skipped ({type(exc).__name__}: {str(exc)[:120]})")
        return None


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
          f"{res['imported']['artists_created']} new artist(s); linked {s['matched']} of {s['files']} unlinked file(s)"
          + (f", {s['held']} held (`cadence link --held`)" if s.get("held") else ""))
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


def cmd_for_you(args, conn) -> int:
    from cadence.catalog import foryou
    from cadence.sources.listenbrainz import ListenBrainz, TokenRefused
    if args.dismiss is not None:
        label = foryou.dismiss(conn, args.dismiss)
        print(f"not for you: {label}" if label else f"no pick {args.dismiss}")
        return 0 if label else 1
    if args.restore:
        n = foryou.restore(conn, args.restore)
        print(f"{args.restore} can be picked again" if n else f"{args.restore!r} was not dismissed")
        return 0 if n else 1
    if args.refresh:
        lb = ListenBrainz.from_env(conn)
        if lb is None:
            print("for-you: set CADENCE_LISTENBRAINZ_TOKEN (your user token from listenbrainz.org/settings)", file=sys.stderr)
            return 2
        try:
            st = foryou.refresh(conn, lb)
        except TokenRefused as exc:
            print(f"for-you: {exc}", file=sys.stderr)
            return 2
        for place, note in st["sources"].items():
            print(f"{place}: {note}")
        if st["error"]:
            print(f"{st['error']}; keeping the {st['count']} picks there are")
    got = foryou.current(conn)
    for p in got["picks"]:
        who = " and ".join(b["name"] for b in p["because"][:2])
        verb = "play" if p["because"][0]["plays"] else "have"
        print(f"{p['id']:>4}  {p['artist']} - {p['album']}{' (' + p['year'] + ')' if p['year'] else ''}: because you {verb} {who}")
    if not got["picks"]:
        print("no picks yet" + ("" if args.refresh else " (cadence for-you --refresh)"))
    return 0


@functools.cache
def _source_named(value: str) -> str:
    """`value` if it names a source, else tidal; cached, so a value that names none warns once per process."""
    if value and value not in SOURCES:
        print(f"CADENCE_SOURCE={value!r} ignored: not one of {', '.join(SOURCES)}; using tidal", file=sys.stderr)
    return value if value in SOURCES else "tidal"


def _default_source() -> str:
    """$CADENCE_SOURCE when it names a source, else tidal (a value that names none is ignored with a warning)."""
    return _source_named(os.environ.get("CADENCE_SOURCE", "").strip())


def _request_runner(quality: str):
    """(run_fetch(conn, items) -> fetch_items result, error): the real run behind an approval. Paths, fallbacks and the
    source ($CADENCE_SOURCE) come from the environment, checked now so a mistake shows before anything is approved."""
    library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
    if not library or not staging:
        return None, "set CADENCE_LIBRARY and CADENCE_STAGING (approved requests are fetched there)"
    names = [n.strip() for n in os.environ.get("CADENCE_FALLBACKS", "").split(",") if n.strip()]
    fallbacks, err = fallbacks_from_env(names)
    if err:
        return None, err
    source = _default_source()
    if source != "tidal" and not (quality in LOSSLESS and any(f.name == "soulseek" for f in fallbacks)):
        if source == "soulseek":
            return None, "CADENCE_SOURCE=soulseek needs a lossless quality and CADENCE_FALLBACKS=soulseek"
        print("request: CADENCE_SOURCE=soulseek-first needs a lossless quality and CADENCE_FALLBACKS=soulseek; "
              "using tidal", file=sys.stderr)
        source = "tidal"

    def run_fetch(conn, items, *, cancel=None, out=functools.partial(print, flush=True), artists=None):
        from cadence.fetch import getalbum
        with getalbum._held(conn, wait=True, on_wait=lambda: out("request: waiting for another fetch to finish"), cancel=cancel,
                            artists=artists):
            gate = session = why = None
            if source == "soulseek-first":  # Soulseek still runs when Tidal is paused or the login fails
                gate, session, why, _ = _tidal_or_none(conn)
                if why:
                    out(f"request: Tidal skipped ({why}); only Soulseek is tried")
            elif source != "soulseek":
                gate = _gate(conn)
                if until := gate.paused_until():
                    raise RuntimeError(f"Tidal gate paused until {until.isoformat()}")
                token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
                session = _login(gate, token)
            fresh, _ = fallbacks_from_env(names)  # per run: a VPN marked down in one run is asked again in the next
            if source == "soulseek":
                fresh = [f for f in fresh if f.name == "soulseek"]  # orpheus (possibly Tidal) never runs
            res = fetch_items(conn, session, gate, items, staging, library, dry_run=False, quality=quality,
                              fallbacks=fresh, source=source, cancel=cancel, out=out)
            if why and res.get("tidal_skipped"):  # misses were left because Tidal was not asked: the request says so
                res["tidal_skipped"] = why
            _fill_placed(conn, res.get("placed_dirs"), out=out)
            _announce(conn, res.get("placed_dirs"))
            return res
    return run_fetch, None


def _discography_setup(conn, quality: str):
    """(gate, session, fallbacks, staging, library) for a queued discography: Tidal first (the gate and the login), the
    CADENCE_FALLBACKS only for tracks Tidal serves lossy. Raises RuntimeError for a missing setting; GatePaused when the gate is paused."""
    library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
    if not library or not staging:
        raise RuntimeError("set CADENCE_LIBRARY and CADENCE_STAGING on the server")
    fallbacks, err = fallbacks_from_env([n.strip() for n in os.environ.get("CADENCE_FALLBACKS", "").split(",") if n.strip()])
    if err:
        raise RuntimeError(err)
    gate = _gate(conn)
    if until := gate.paused_until():
        raise GatePaused(until, "Tidal gate paused")
    token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
    return gate, _login(gate, token), fallbacks, staging, library


DISCO_MIN_FREE_BYTES = 5 * 2**30  # a discography run needs at least this much free in staging and the library before each album
DISCO_BYTES_PER_SECOND = 200_000  # rough size of lossless audio (hi-res included): an album's expected size, from its durations


def _disco_low_disk(paths, items) -> bool:
    """True when staging or the library has less free than max(DISCO_MIN_FREE_BYTES, 2 x the album's expected size). A path that
    cannot be measured is not held against the run."""
    need = max(DISCO_MIN_FREE_BYTES, 2 * DISCO_BYTES_PER_SECOND * sum(i.duration_s or 0 for i in items))
    for path in dict.fromkeys(str(p) for p in paths):
        try:
            if shutil.disk_usage(path).free < need:
                return True
        except OSError:
            continue
    return False


def fetch_discography(conn, artist_id: int, types, *, quality: str = "LOSSLESS", cancel=None, stage=lambda text: None,
                      out=print, fetch=fetch_items, setup=None) -> dict:
    """A queued "download this artist's whole discography" (the server's /artist/queue). Under the fetch lock, published for
    `artist_id` alone (a delete of another artist's files still goes through), it plans AT RUN TIME (plan.discography_items: scope 'all',
    cut to `types`, minus tracks parked by the lossless wait and FiiO-only ones, so a re-queue only gets what is still missing; more
    than the server's album / track caps now is a stop 'too big now'), then fetches one release at a time, oldest first, with
    `fetch` (fetch_items): `stage` says "album k/N: title (x of M tracks)". `cancel` is looked at between albums (and by
    `fetch` between tracks): Cancelled is raised with the counts so far, and what was placed stays. A failed album is counted
    and the next one goes on. A Tidal rate pause (a GatePaused or fetch's stopped 'paused') ends the run cleanly: queue it
    again to continue. One run does at most DISCO_ALBUMS_PER_RUN albums (the lock is not held for hours): then it ends 'done'
    and says to queue it again. Before each album the free space of staging and the library is checked (`_disco_low_disk`): too
    little is a clean stop. An album counts as done when a track was placed or none was missed, else as failed. Returns {albums,
    albums_total, tracks, placed, missed, failed_albums, paused, capped, stopped, summary, failure}; `failure` is set only when nothing
    at all was placed and something was missed (or the run stopped first)."""
    from cadence.fetch import getalbum
    from cadence.fetch.cancel import Cancelled, is_cancelled
    from cadence.fetch.plan import discography_items
    from cadence.inbox import server as srv  # (its caps are read when the run starts, as the queue's are)
    res = {"albums": 0, "albums_total": 0, "tracks": 0, "placed": 0, "missed": 0, "failed_albums": 0, "paused": False,
           "capped": False, "stopped": None, "summary": "", "failure": None}
    dirs: list[str] = []

    def say(text: str) -> None:  # (a cancel has said "cancelling...": the next album's text must not overwrite it)
        if not is_cancelled(cancel):
            stage(text)

    def absorb(r: dict) -> tuple[int, int]:  # (placed, missed) of this result, added to the totals
        placed = (r.get("placed") or 0) + (r.get("unrecorded") or 0)
        missed = sum(r.get(k) or 0 for k in ("failed", "blocked", "no_lossless", "held_lossy", "conflict"))  # (skipped_dest is not a miss)
        res["placed"] += placed
        res["missed"] += missed
        dirs.extend(d for d in r.get("placed_dirs") or [] if d not in dirs)
        return placed, missed
    try:
        with getalbum._held(conn, wait=True, on_wait=lambda: out("discography: waiting for another fetch to finish"),
                            cancel=cancel, artists={artist_id}):
            say("planning")
            plan_items, _ = discography_items(conn, artist_id, types, lossless=quality in LOSSLESS)
            groups: dict[int, list] = {}
            for it in plan_items:  # (plan order: oldest release first, then disc and track)
                groups.setdefault(it.release_id, []).append(it)
            res.update(albums_total=len(groups), tracks=len(plan_items))
            if len(groups) > srv.DISCO_ALBUMS_MAX or len(plan_items) > srv.DISCO_TRACKS_MAX:  # the ledger changed while it waited
                res["stopped"] = "too_big"
                groups = {}
            try:
                gate, session, fallbacks, staging, library = (setup or _discography_setup)(conn, quality) if groups else (None,) * 5
            except GatePaused:
                res["paused"] = True
                groups = {}
            seen_tracks, n_run = 0, min(len(groups), srv.DISCO_ALBUMS_PER_RUN)
            for k, items in enumerate(groups.values(), 1):
                if is_cancelled(cancel):
                    raise Cancelled(result=dict(res))
                if res["albums"] + res["failed_albums"] >= srv.DISCO_ALBUMS_PER_RUN:
                    res["capped"] = True
                    break
                if _disco_low_disk((staging, library), items):
                    res["stopped"] = "disk"
                    out(f"discography: stopping before {items[0].release}: low disk space")
                    break
                head, done = f"album {k}/{n_run}: {items[0].release}", [0]
                say(f"{head} ({seen_tracks} of {res['tracks']} tracks)")

                def album_out(*words, head=head, done=done, base=seen_tracks):  # one "  <status>  <file>" line per track dealt with
                    out(*words)
                    m = re.match(r"  ([a-z_]+)\s", str(words[0])) if words else None
                    if m and m.group(1) not in ("stopped", "remaining"):
                        done[0] += 1
                        say(f"{head} ({base + min(done[0], len(items))} of {res['tracks']} tracks)")
                try:
                    r = fetch(conn, session, gate, items, staging, library, dry_run=False, quality=quality,
                              fallbacks=fallbacks, source="tidal", cancel=cancel, out=album_out)
                except Cancelled as exc:
                    absorb(exc.result or {})
                    raise Cancelled(result=dict(res)) from None
                except GatePaused:
                    res["paused"] = True
                    break
                except Exception as exc:  # this album is lost, the next one goes on
                    conn.rollback()
                    res["failed_albums"] += 1
                    res["missed"] += len(items)
                    out(f"discography: {items[0].release}: {type(exc).__name__}: {str(exc)[:200]}")
                    seen_tracks += len(items)
                    continue
                placed, missed = absorb(r)
                if r.get("stopped") == "paused":
                    res["paused"] = True
                    break
                if r.get("stopped"):  # auth / network / setup: more albums would only fail the same way
                    res["stopped"] = r["stopped"]
                    break
                if placed or not missed:
                    res["albums"] += 1
                else:  # nothing placed and something missed: this album failed, the next one goes on
                    res["failed_albums"] += 1
                seen_tracks += len(items)
    finally:
        if dirs:
            if not is_cancelled(cancel):  # you asked it to stop: `metadata fill` can do these later
                say("adding covers, years and genres")
                _fill_placed(conn, dirs, out=out)
            try:
                _announce(conn, dirs, out=out)
            except Exception:
                pass  # a courtesy: it must not hide the run's own outcome
    n, total, why = res["albums"], res["albums_total"], {"auth": "Tidal rejected the login", "network": "network trouble",
                                                          "setup": "a setting is missing", "disk": "low disk space",
                                                          "too_big": "too big now: narrow the types"}.get(res["stopped"], res["stopped"])
    if res["paused"]:
        res["summary"] = f"paused by Tidal rate limit, {n} of {total} albums done: queue it again to continue"
    elif res["capped"]:
        res["summary"] = (f"{n} albums done, {res['placed']} tracks placed; {total - n} albums left: queue it again to continue")
    elif res["stopped"] == "disk":
        res["summary"] = f"stopped: low disk space, {n} of {total} albums done"
    elif res["stopped"] == "too_big":
        res["summary"] = "stopped: too big now: narrow the types"
    elif res["stopped"]:
        res["summary"] = f"stopped ({why}), {n} of {total} albums done: queue it again to continue"
    elif not total:
        res["summary"] = "nothing left to download"
    else:
        res["summary"] = f"{n} albums done, {res['placed']} tracks placed, {res['missed']} missed" \
                         + (f", {res['failed_albums']} albums failed" if res["failed_albums"] else "")
    if res["paused"]:
        pass  # a rate pause is not a failure, whatever was missed before it
    elif not res["placed"] and res["missed"]:
        res["failure"] = f"nothing was placed, {res['missed']} missed"
    elif not res["placed"] and res["stopped"]:
        res["failure"] = f"stopped ({why}) before anything was placed"
    return res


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
        return 0 if "error" not in res and not res.get("failed") and not res.get("stopped") \
            and not res.get("tidal_skipped") else 1
    for r in store.recent(conn, args.limit):
        print(f"{r['id']:>5}  {r['state']:<9} {r['created_at']}  {r['text']}\n       {r['summary']}")
    return 0


def _print_art_plan(pl: dict) -> None:
    ep = pl["episodes"]
    print(f"podcasts import-jellyfin: {pl['show']['name']} ({pl['show']['folder']}): {ep['matched']} of {ep['jellyfin']} Jellyfin "
          f"episode(s) match {ep['cadence']} in Cadence")
    for what, rows in (("only in Cadence", ep["only_in_cadence"]), ("only in Jellyfin", ep["only_in_jellyfin"])):
        if rows:
            print(f"  {len(rows)} {what}: " + ", ".join(rows[:5]) + (" ..." if len(rows) > 5 else ""))
    print(f"  titles to change: {len(pl['titles'])}")
    for t in pl["titles"]:
        print(f"    {t['old']!r} -> {t['new']!r}")
    print(f"  published dates to set: {len(pl['published'])}" + (f" (e.g. {pl['published'][0]['new']})" if pl["published"] else ""))
    for n in pl["normalisations"]:
        print(f"  author {n['from']!r} -> {n['to']!r} ({n['count']} episode(s))")
    by = {}
    for j in pl["images"]:
        by[j["action"]] = by.get(j["action"], 0) + 1
    print(f"  images: {pl['image_count']} to copy ({picks_human(pl['image_bytes'])}) into {pl['art_dir']}; "
          + ", ".join(f"{n} {a}" for a, n in sorted(by.items())) + f"; meta.json {pl['sidecar_state']}")
    for j in pl["images"]:
        if j["action"] == "differs":
            print(f"    kept (differs, use --overwrite): {j['name']}")
    for m in pl["missing"]:
        print(f"  missing image: {m['what']}: {m['path']} ({m['why']})")
    for p in pl["problems"]:
        print(f"  note: {p}")


def cmd_podcasts_import_jellyfin(args, conn) -> int:
    from cadence import podcast_art
    art_root = args.art_root or podcast_art.default_art_root(_db_path())
    try:
        data = podcast_art.read_jellyfin(args.jellyfin_db, args.jellyfin_metadata, args.show)
        if not args.execute:
            _print_art_plan(podcast_art.plan_import(conn, data, art_root, overwrite=args.overwrite))
            print("podcasts import-jellyfin: dry run, nothing changed (add --execute)")
            return 0
        res = podcast_art.apply_import(conn, data, art_root, overwrite=args.overwrite,
                                       backup=lambda: _backup_before(conn, "podcast-import"))
    except podcast_art.ArtError as exc:
        print(f"podcasts import-jellyfin: {exc}", file=sys.stderr)
        return 1
    _print_art_plan(res["plan"])
    print(f"podcasts import-jellyfin: {res['titles_changed']} title(s), {res['published_set']} date(s) set; images: "
          f"{res['copied']} copied, {res['overwritten']} overwritten (old kept as .bak-<time>), {res['same']} identical, "
          f"{res['kept_different']} kept; meta.json {res['sidecar']}" + (f"; ledger backed up to {res['backup']}" if res["backup"] else ""))
    return 0


def cmd_podcasts_art_status(args, conn) -> int:
    from cadence import podcast_art
    art_root = args.art_root or podcast_art.default_art_root(_db_path())
    if conn.execute("SELECT 1 FROM podcast_show WHERE folder = ?", (args.show,)).fetchone() is None:
        print(f"podcasts art-status: {args.show!r} is not a registered podcast show", file=sys.stderr)
        return 1
    meta = podcast_art.read_sidecar(art_root, args.show)
    if meta is None:
        print(f"podcasts art-status: {args.show}: no meta.json in {os.path.join(art_root, args.show)} (nothing imported yet)")
        return 0
    art_dir = os.path.join(art_root, args.show)
    names = [meta["show"].get("poster"), meta["show"].get("backdrop"), *meta["seasons"].values(),
             *(e.get("poster") for e in meta["episodes"].values())]
    names = [n for n in names if n]
    gone = [n for n in names if not os.path.isfile(os.path.join(art_dir, n))]
    print(f"podcasts art-status: {args.show}: source {meta.get('source')}, imported at {meta.get('imported_at')}; "
          f"{len(meta['seasons'])} season poster(s), {len(meta['episodes'])} episode(s) "
          f"({sum(1 for e in meta['episodes'].values() if e.get('poster'))} with a poster); "
          f"show poster {'yes' if podcast_art.show_poster(art_root, args.show) else 'no'}; "
          f"{len(names) - len(gone)} of {len(names)} image file(s) present" + (f"; MISSING: {', '.join(gone[:5])}" if gone else ""))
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
    tidal_add = TidalAdd()
    inbox = Inbox(lambda: db.connect(path), key, run_fetch=run_fetch, notifier=notifier,
                  public_url=os.environ.get("CADENCE_PUBLIC_URL"), quality=args.quality,
                  include_variants=args.include_variants, log=lambda m: print(m, file=sys.stderr, flush=True), llm=llm,
                  manual=ManualSources(args.quality if args.quality in LOSSLESS else "LOSSLESS"), adder=tidal_add,
                  card_builder=CardBuild(), finder=AlbumFinder(tidal_add), suggester=_suggester(tidal_add),
                  trash_root=os.environ.get("CADENCE_TRASH") or None,
                  discography=functools.partial(fetch_discography, quality=args.quality if args.quality in LOSSLESS else "LOSSLESS"),
                  add_discography=add_three_providers)
    if inbox.suggester is not None:
        inbox.suggester.log = inbox.log   # a catalogue that fails to answer a suggestion is named in serve's log
    httpd = serve(inbox, args.bind, args.port)
    print(f"serve: listening on http://{args.bind}:{httpd.server_address[1]}"
          + ("" if notifier else " (no ntfy configured: approve with `cadence requests --approve ID`)"), flush=True)
    inbox.resume()
    inbox.watch_wishes()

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

    def session(self, conn, force: bool = False):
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

    def grab(self, conn, result_id: int, out=print, only=None, cancel=None, progress=None) -> dict:
        """`cancel` (fetch/cancel.py: an Event-like with is_set(); None = never) is looked at while waiting for the fetch
        lock and all through the download; a cancelled grab raises Cancelled (what it placed stays, and is announced).
        `progress(done, total)`: called as the tracks finish (counted from the lines `manual.grab` prints)."""
        from cadence.fetch import manual
        library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
        if not library or not staging:
            raise manual.SearchError("set CADENCE_LIBRARY and CADENCE_STAGING")
        from cadence.fetch import getalbum
        from cadence.fetch.cancel import Cancelled
        release_id, r = manual.get(conn, result_id)
        owner = conn.execute("SELECT artist_id FROM release WHERE id = ?", (release_id,)).fetchone()
        artists = {owner[0]} if owner and owner[0] is not None else None   # who it will place files for (None: unknown)
        self.notes = []
        if progress is not None:
            try:
                total = len(manual.grab_items(conn, result_id, self.quality, only,
                                              self.dsd_dir() if r.kind == "dsd" else None)[1])
            except manual.SearchError:
                total = 0  # manual.grab says why, below
            seen, say = [0], out

            def out(*words):  # one "  <status>  <file>" line per track that has been dealt with
                say(*words)
                m = re.match(r"  ([a-z_]+)\s", str(words[0])) if words else None
                if m and m.group(1) not in ("stopped", "remaining"):
                    seen[0] += 1
                    progress(min(seen[0], total), total)   # (a stray indented line must not push it past total)
        try:
            with getalbum._held(conn, wait=True, on_wait=lambda: out("grab: waiting for another fetch to finish"),
                                cancel=cancel, artists=artists):
                if progress is not None:
                    progress(0, total)   # the lock is ours: the stage stops saying it is waiting
                res = manual.grab(conn, result_id, quality=self.quality, staging=staging, library=library,
                                  gate=_gate(conn), session=self.session(conn, True) if r.source == "tidal" else None,
                                  soulseek=self.soulseek(True) if r.source == "soulseek" else None, out=out, only=only,
                                  cancel=cancel, dsd_dir=self.dsd_dir() if r.kind == "dsd" else None)
        except Cancelled as exc:
            try:
                _announce(conn, (exc.result or {}).get("placed_dirs"), out=out)
            except Exception:
                pass  # the announcement is a courtesy: Cancelled must reach the caller as Cancelled, not as this failure
            raise
        if r.kind != "dsd":  # a DSD copy lives outside the library, in the folder for the HiBy
            _fill_placed(conn, res.get("placed_dirs"), out=out)
        _announce(conn, res.get("placed_dirs"), out=out)
        return {k: v for k, v in res.items() if k in _COUNTS and v}


class CardBuild:
    """The card page's "Get the card ready" button: `card build --execute --prune`, as on the command line. Prune only
    removes files Cadence made in the card copy for albums no longer ticked, so an untick also leaves the card."""

    def __call__(self, conn, progress) -> dict:
        from cadence.card import fiio
        library, out = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_CARD_DIR")
        if not library or not out:
            raise RuntimeError("set CADENCE_LIBRARY and CADENCE_CARD_DIR on the server: the card copy is built there")
        lib_real, out_real = os.path.realpath(library), os.path.realpath(out)
        if os.path.commonpath([lib_real, out_real]) in (lib_real, out_real):
            raise RuntimeError("CADENCE_CARD_DIR must be outside the library (and not contain it)")
        return fiio.build(conn, library, out, execute=True, prune=True, progress=progress)


class TidalAdd:
    """What the /add page of `serve` needs: a Tidal catalogue (logged in on first use, through the gate, with a call
    budget per add) and the status of the other sources."""
    MAX_CALLS = 300  # gate calls one add may make (a large catalogue is about 10-60)

    def __init__(self):
        self._session = None
        self._login_lock = threading.Lock()

    def paused_until(self, conn):
        return _gate(conn).paused_until()

    def catalog(self, conn):
        from cadence.sources.tidal import CatalogCache, TidalCatalog  # imports tidalapi
        gate = _gate(conn)
        with self._login_lock:
            if self._session is None:
                token = os.path.expanduser(os.environ.get("CADENCE_TIDAL_TOKEN", "~/.config/tidal_dl_ng/token.json"))
                self._session = _login(gate, token)
        return TidalCatalog(self._session, gate, CatalogCache(conn), self.MAX_CALLS)

    def status(self) -> list:
        from cadence.catalog.add import source_status
        return source_status()


class _LazyTidal:
    """Tidal for find-album: the session is opened (through the gate) on the first question, and a paused gate raises
    GatePaused there, so find_album reports Tidal as skipped and goes on with the other sources. Used by one worker thread:
    with `conn` None it opens its own ledger connection on first use (a sqlite connection belongs to one thread) and
    `close()` closes it."""

    def __init__(self, adder: "TidalAdd", conn=None):
        self._adder, self._conn, self._catalog, self._own = adder, conn, None, conn is None

    def _cat(self):
        if self._catalog is None:
            if self._conn is None:
                self._conn = db.connect(_db_path())
            if until := self._adder.paused_until(self._conn):
                raise GatePaused(until, "the Tidal gate is paused")
            self._catalog = self._adder.catalog(self._conn)
        return self._catalog

    def search_albums(self, query: str):
        return self._cat().search_albums(query)

    def release_tracks(self, tidal_id: int):
        return self._cat().release_tracks(tidal_id)

    def search_artists(self, query: str):
        return self._cat().search_artists(query)

    def close(self) -> None:
        if self._own and self._conn is not None:
            self._conn.close()


def _own_client(make):
    """A Lazy for albumsearch: `make(conn)` runs in the worker's thread with a ledger connection of its own (for the
    catalogue caches), closed when the worker is done."""
    from cadence.fetch import albumsearch

    def build():
        conn = db.connect(_db_path())
        client = make(conn)
        try:
            client._owned_conn = conn
        except AttributeError:
            pass
        return client
    return albumsearch.Lazy(build, lambda c: getattr(c, "_owned_conn", None) and c._owned_conn.close())


def _suggester(adder: "TidalAdd"):
    """The Add page's type-ahead for `serve`: Tidal (through its gate), MusicBrainz and YouTube Music, each client opened in
    the thread that asks it with a ledger connection of its own (for the catalogue caches) and closed after."""
    from cadence.catalog import suggest
    from cadence.sources.musicbrainz import MusicBrainz
    from cadence.sources.ytm import YtmClient

    def own(make):
        def open_client():
            conn = db.connect(_db_path())
            try:
                return make(conn), conn.close
            except BaseException:
                conn.close()
                raise
        return open_client

    def tidal():
        t = _LazyTidal(adder, None)
        try:
            return t._cat(), t.close
        except BaseException:
            t.close()
            raise
    return suggest.Suggester({"tidal": suggest.tidal_fetcher(tidal),
                              "musicbrainz": suggest.musicbrainz_fetcher(own(lambda c: MusicBrainz(c))),
                              "ytm": suggest.ytm_fetcher(own(lambda c: YtmClient(conn=c)))})


class AlbumFinder:
    """What `find-album` and the /find page of `serve` need from the environment: Soulseek (the fallback, from
    CADENCE_FALLBACKS' settings), YouTube Music, MusicBrainz and Tidal, each opened on first use in its own thread with its
    own ledger connection. Read-only. Finished, complete searches are kept in memory for RESULT_TTL_S, keyed by the
    normalised query and options (never a failed or partial one), so repeating or re-opening a search is instant."""
    RESULT_TTL_S = 600
    MAX_CACHED = 50

    def __init__(self, adder: "TidalAdd | None" = None, clock=None):
        import time as _time
        self.adder = adder or TidalAdd()
        self.clock = clock or _time.monotonic
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self._cache_lock = threading.Lock()

    @staticmethod
    def _key(query, artist, album, soulseek, catalog, limit, alt: str | None = None) -> tuple:
        """`alt`: the extra Soulseek search text (another name of the artist), so a kept result is never served after the
        ledger learned a new name for the artist."""
        from cadence.identity.normalize import fold
        return (fold(query or ""), fold(artist or ""), fold(album or ""), bool(soulseek), bool(catalog), int(limit),
                fold(alt or ""))

    @staticmethod
    def cacheable(res: dict) -> bool:
        """A search that completed: not failed, Soulseek answered in full (or was not asked), every catalogue source that is set
        up answered in full (not partial, skipped, timed out or failed)."""
        sl = res["soulseek"]
        return (not res["failed"] and sl["state"] in ("ok", "skipped") and not sl.get("partial")
                and all(v["state"] in ("ok", "not configured") for v in res["catalog"]["sources"].values()))

    def search(self, conn, query: str, artist: str | None = None, album: str | None = None, *, soulseek: bool = True,
               catalog: bool = True, limit: int = 15, fresh: bool = False, on_update=None) -> dict:
        import copy
        from cadence.fetch import albumsearch
        from cadence.sources.musicbrainz import MusicBrainz
        from cadence.sources.ytm import YtmClient
        text = f"{artist} {album}" if artist and album else (query or " ".join(x for x in (artist, album) if x))
        key = self._key(query, artist, album, soulseek, catalog, limit,
                        albumsearch.alt_search_text(conn, text, artist, album) if soulseek else None)
        now = self.clock()
        if not fresh:
            with self._cache_lock:
                hit = self._cache.get(key)
            if hit and now - hit[0] <= self.RESULT_TTL_S:
                res = copy.deepcopy(hit[1])
                res["cached"] = {"age_s": int(now - hit[0])}
                return res
        sl, problem = None, None
        if soulseek:
            fbs, err = fallbacks_from_env(["soulseek"])  # a fresh one each time: it remembers a VPN outage only for its life
            sl = fbs[0] if fbs and not err else None
            problem = err or (None if fbs else "no Soulseek settings found")
        res = albumsearch.find_album(
            query, artist=artist, album=album, soulseek=sl, soulseek_problem=problem,
            tidal=albumsearch.Lazy(lambda: _LazyTidal(self.adder, None), lambda c: getattr(c, "close", lambda: None)()) if catalog else None,
            ytm=_own_client(lambda c: YtmClient(conn=c)) if catalog else None,
            musicbrainz=_own_client(lambda c: MusicBrainz(c)) if catalog else None,
            use_soulseek=soulseek, use_catalog=catalog, limit=limit, on_update=on_update, conn=conn)
        if self.cacheable(res):
            with self._cache_lock:
                self._cache[key] = (self.clock(), copy.deepcopy(res))
                while len(self._cache) > self.MAX_CACHED:
                    self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
        return res

    @staticmethod
    def _mb(conn):
        """MusicBrainz for the artist lookup of an external album (cached in the ledger, paced, on the caller's connection)."""
        from cadence.sources.musicbrainz import MusicBrainz
        return MusicBrainz(conn)

    @staticmethod
    def _ytm(conn):
        """YouTube Music for matching a new artist's channel (cached in the ledger); None when it cannot be built."""
        try:
            from cadence.sources.ytm import YtmClient
            return YtmClient(conn=conn)
        except Exception:
            return None

    def _dirs(self) -> tuple[str, str]:
        from cadence.fetch.getalbum import GetAlbumError
        library, staging = os.environ.get("CADENCE_LIBRARY"), os.environ.get("CADENCE_STAGING")
        if not library or not staging:
            raise GetAlbumError("set CADENCE_LIBRARY and CADENCE_STAGING (the album is placed there)")
        return library, staging

    def preview(self, conn, result: dict, folder: int, candidate: int | None = None, source: str | None = None,
                override: bool = False) -> dict:
        """What getting this folder as an album would do (read-only; see fetch/getalbum.py)."""
        from cadence.fetch import getalbum
        library, staging = self._dirs()
        return getalbum.preview(conn, result, folder, candidate, library=library, staging=staging, source=source,
                                override=override, musicbrainz=self._mb(conn))

    def preview_tidal(self, conn, result: dict, candidate: int | None = None) -> dict:
        """What getting the album from Tidal (no usable Soulseek copy) would do (read-only, no Tidal call; fetch/gettidal.py)."""
        from cadence.fetch import gettidal
        library, staging = self._dirs()
        return gettidal.preview(conn, result, candidate, library=library, staging=staging)

    def get_tidal(self, conn, result: dict, candidate: int | None = None, progress=None, out=print, cancel=None, setup=None) -> dict:
        """Add the album to the ledger and fetch its missing tracks from Tidal; the media servers are told after. `cancel`: as `get`."""
        from cadence.fetch import gettidal
        from cadence.fetch.cancel import Cancelled
        library, staging = self._dirs()
        try:
            summary = gettidal.execute(conn, result, candidate, library=library, staging=staging, setup=setup or _discography_setup,
                                       progress=progress, out=out, cancel=cancel)
        except Cancelled as exc:
            try:
                _announce(conn, (exc.result or {}).get("placed_dirs"), out=out)
            except Exception:
                pass  # the announcement is a courtesy: Cancelled must reach the caller as Cancelled, not as this failure
            raise
        summary["metadata"] = _fill_placed(conn, summary.get("placed_dirs"), out=out)
        _announce(conn, summary.get("placed_dirs"), out=out)
        return summary

    def pin_candidate(self, conn, result: dict, candidate: int) -> dict:
        """Compare the search's folders against the catalogue release `candidate`, reading its tracklist first when the search did
        not (see albumsearch.pin_candidate). Works on `result` as given: the caller passes a copy. MusicBrainz and YouTube Music
        tracklists are read here (cached in the ledger, paced); a Tidal release is not, because its tracklist needs the gate."""
        from cadence.fetch import albumsearch
        from cadence.fetch.getalbum import GetAlbumError
        from cadence.sources.musicbrainz import MusicBrainz
        from cadence.sources.ytm import YtmClient

        def fetch(stub: dict) -> dict:
            makers = {"musicbrainz": lambda: MusicBrainz(conn), "ytm": lambda: YtmClient(conn=conn)}
            if stub["source"] not in makers:
                raise GetAlbumError("this release's tracklist can only be read for MusicBrainz and YouTube Music releases: "
                                    "search again to have Tidal's read")
            try:
                _, read = albumsearch.ADAPTERS[stub["source"]](makers[stub["source"]](), result.get("text") or "",
                                                               result.get("artist"), result.get("album"))
                return read(stub)
            except Exception as exc:
                raise GetAlbumError(f"could not read the tracklist of '{stub['title']}' ({type(exc).__name__}: "
                                    f"{albumsearch.clean(exc, 120)})") from None
        try:
            return albumsearch.pin_candidate(result, candidate, fetch)
        except ValueError as exc:
            raise GetAlbumError(str(exc)) from None

    def get(self, conn, result: dict, folder: int, candidate: int | None = None, source: str | None = None,
            override: bool = False, progress=None, out=print, cancel=None) -> dict:
        """Add the album to the ledger and download the folder's matched files; the media servers are told after.
        `cancel` (fetch/cancel.py; None = never): a cancelled get raises Cancelled (what it placed stays, and is announced)."""
        from cadence.fetch import getalbum
        from cadence.fetch.cancel import Cancelled
        library, staging = self._dirs()
        fbs, err = fallbacks_from_env(["soulseek"])
        if err or not fbs:
            raise getalbum.GetAlbumError(f"Soulseek is not set up: {err or 'no Soulseek settings found'}")
        try:
            summary = getalbum.execute(conn, result, folder, candidate, library=library, staging=staging, soulseek=fbs[0],
                                       source=source, override=override, progress=progress, out=out,
                                       musicbrainz=self._mb(conn), cancel=cancel,
                                       tidal=_LazyTidal(self.adder, conn) if self.adder is not None else None,
                                       ytm=self._ytm(conn))
        except Cancelled as exc:
            try:
                _announce(conn, (exc.result or {}).get("placed_dirs"), out=out)
            except Exception:
                pass  # the announcement is a courtesy: Cancelled must reach the caller as Cancelled, not as this failure
            raise
        summary["metadata"] = _fill_placed(conn, summary.get("placed_dirs"), out=out)
        _announce(conn, summary.get("placed_dirs"), out=out)
        return summary


def cmd_get_album(args, conn) -> int:
    import shlex
    from cadence.catalog import addalbum
    from cadence.fetch import getalbum
    query = (args.query or "").strip()
    if not query:
        print("get-album: give a QUERY (\"artist album\") and --pick N", file=sys.stderr)
        return 2
    if args.execute and args.dry_run:
        print("get-album: --dry-run and --execute exclude each other", file=sys.stderr)
        return 2
    if args.execute and not args.expect:
        print("get-album: --execute needs --expect PEER:FOLDER, the exact folder you checked (the dry run prints the text "
              "to copy)", file=sys.stderr)
        return 2
    finder = AlbumFinder()
    try:
        finder._dirs()  # the environment first: a run that cannot place anything should not search at all
    except getalbum.GetAlbumError as exc:
        print(f"get-album: {exc}", file=sys.stderr)
        return 1
    res = finder.search(conn, query, args.artist, args.album)
    folders = res["soulseek"]["folders"]
    if not 1 <= args.pick <= len(folders):
        print(f"get-album: --pick {args.pick}: the search found {len(folders)} folder(s) (run `find-album` to see them)",
              file=sys.stderr)
        return 1
    source = {"mb": "musicbrainz"}.get(args.identity, args.identity)
    expected = getalbum.expectation(folders[args.pick - 1])
    paused = res["catalog"]["gate_until"]
    try:
        pv = finder.preview(conn, res, args.pick - 1, None, source, args.override)
        print(getalbum.format_preview(pv))
        if paused and not args.identity:
            print("  note: Tidal is paused, so the identity above may not be Tidal's: --execute needs an explicit --identity")
        if not args.execute:
            print(f"get-album: dry run; nothing was written. To do it for real add: --execute --expect {shlex.quote(expected)}")
            return 0 if pv["can_execute"] else 1
        if args.expect != expected:
            print(f"get-album: the search no longer shows the folder you checked at --pick {args.pick}: expected "
                  f"{args.expect!r}, found {expected!r}; nothing was done", file=sys.stderr)
            return 1
        if paused and not args.identity:
            print("get-album: Tidal is paused, so the album's identity cannot be settled automatically: give --identity "
                  "tidal|ytm|mb", file=sys.stderr)
            return 1
        summary = finder.get(conn, res, args.pick - 1, None, source, args.override,
                             progress=lambda d, t, p: print(f"  {d}/{t} {p}", flush=True) if p else None)
    except (getalbum.GetAlbumError, addalbum.AlbumAddError) as exc:
        print(f"get-album: {exc}", file=sys.stderr)
        return 1
    print(f"get-album: {summary['placed']} of {summary['to_download']} file(s) placed ({summary['adopted']} adopted), "
          f"{summary['missed']} missed, {summary['failed']} failed, {summary['conflict']} conflict(s), "
          f"{summary['not_in_folder']} track(s) not in the folder; release {summary['release_id']}")
    return 0 if summary["placed"] and not summary["stopped"] and not summary["unrecorded"] else 1


def cmd_find_album(args, conn) -> int:
    from cadence.fetch import albumsearch
    query = (args.query or "").strip()
    if not query and not (args.artist and args.album):
        print("find-album: give a QUERY (\"artist album\"), or --artist and --album", file=sys.stderr)
        return 2
    if args.no_soulseek and args.no_catalog:
        print("find-album: --no-soulseek and --no-catalog leave nothing to search", file=sys.stderr)
        return 2
    res = AlbumFinder().search(conn, query, args.artist, args.album, soulseek=not args.no_soulseek,
                               catalog=not args.no_catalog, limit=args.limit)
    print(json.dumps(res, indent=2) if args.json else albumsearch.format_text(res))
    if res["failed"]:
        print("find-album: every source that was asked failed", file=sys.stderr)
        return 1
    return EXIT_PAUSED if res["catalog"]["gate_until"] else 0  # 3: Tidal was skipped (its gate is paused), the rest ran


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


GRAB_TRACKS_MAX = 200


def _track_ids(text: str) -> list[int]:
    """`--tracks 12,15,18`: comma-separated positive whole numbers, no blanks, no duplicates, at most GRAB_TRACKS_MAX."""
    parts = text.split(",")
    if not all(re.fullmatch(r"[1-9][0-9]{0,14}", p) for p in parts):
        raise argparse.ArgumentTypeError(f"{text!r}: expected positive whole numbers separated by commas, like 12,15,18")
    ids = [int(p) for p in parts]
    if len(set(ids)) != len(ids):
        raise argparse.ArgumentTypeError(f"{text!r}: a track id is listed twice")
    if len(ids) > GRAB_TRACKS_MAX:
        raise argparse.ArgumentTypeError(f"at most {GRAB_TRACKS_MAX} track ids")
    return ids


def cmd_grab(args, conn) -> int:
    from cadence.fetch import manual
    only = getattr(args, "tracks", None)
    try:
        _, found = manual.get(conn, args.id)
        r, items = manual.grab_items(conn, args.id, args.quality, only,
                                     ManualSources.dsd_dir() if found.kind == "dsd" else None)
    except manual.SearchError as exc:
        print(f"grab: {exc}", file=sys.stderr)
        return 1
    ext = ".dsf" if r.kind == "dsd" else ".flac"
    print(f"grab: {r.source} '{r.label}': {len(items)} " + ("track(s) for the DSD copy" if r.kind == "dsd"
                                                           else "missing track(s)"))
    for i in items:
        print(f"  {i.target(ext)}" + (f"  [tidal {i.tidal_track_id}]" if r.source == "tidal" else "")
              + f"  (track {manual._cluster(conn, i.recording_id)})")
    if not args.execute:
        print("grab: dry run; nothing downloaded (add --execute)")
        return 0
    try:
        res = ManualSources(args.quality).grab(conn, args.id, **({"only": only} if only else {}))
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


def _card_seen(args, conn) -> int:
    """Record that the Mac helper saw the card: one ledger row and one event, no files."""
    import re
    uuid = args.uuid.strip()
    label = "".join(ch for ch in args.label if ch.isprintable()).strip()  # a volume name: no control characters
    if not uuid or len(uuid) > 64 or not re.fullmatch(r"[A-Za-z0-9-]+", uuid):
        print("card: --uuid must be 1-64 letters, digits or dashes", file=sys.stderr)
        return 2
    if len(label) > 80:
        print("card: --label is longer than 80 characters", file=sys.stderr)
        return 2
    nums = {"capacity": args.capacity, "free": args.free, "copied": args.copied, "removed": args.removed,
            "left": args.left, "legacy": args.legacy}
    bad = [k for k, v in nums.items() if v is not None and not 0 <= v <= 2**62]
    if bad:
        print(f"card: --{bad[0]} must be between 0 and 2**62", file=sys.stderr)
        return 2
    conn.execute("INSERT INTO card(uuid, label, capacity, last_seen) VALUES (?, ?, ?, datetime('now')) "
                 "ON CONFLICT(uuid) DO UPDATE SET label=COALESCE(NULLIF(excluded.label, ''), label), "
                 "capacity=COALESCE(NULLIF(excluded.capacity, 0), capacity), "
                 "last_seen=datetime('now')", (uuid, label, args.capacity))
    msg = f"Card '{label}' synced: {args.result}"
    if args.result == "ok":
        msg += f", {args.copied or 0} copied, {args.removed or 0} removed, {args.left or 0} left alone"
    db.log_event(conn, "card.sync", uuid, msg, {"result": args.result, "free": args.free, "copied": args.copied,
                                                "removed": args.removed, "left": args.left, "legacy": args.legacy})
    from cadence.card import session
    if args.result == "ok":
        c, r = args.copied or 0, args.removed or 0
        session.set_state(conn, uuid, "done", f"{c} file{'' if c == 1 else 's'} copied, {r} removed")
    else:
        session.set_state(conn, uuid, "failed", "the copy to the card failed; see the log on the Mac")
    conn.commit()
    print(f"card: saw '{label}' ({args.result})")
    return 0


def _card_session(args, conn) -> int:
    """The Mac helper's side of the plug-in-first sync (see cadence/card/session.py); writes the ledger only."""
    import time
    from cadence.card import session
    try:
        if args.sub in ("plugged", "albums"):
            skipped: list = []
            albums = session.parse_albums(sys.stdin.read(64 * 1024 * 1024), skipped)
            if skipped:  # only not shown or selectable here: the folders themselves are never touched
                print(f"card: skipped {len(skipped)} album folder(s) with an unusual name (left alone on the card)",
                      file=sys.stderr)
            if args.sub == "albums":
                session.store_albums(conn, args.uuid, albums)
                conn.commit()
                print(f"card: {len(albums)} album(s) on the card")
                return 0
            label = "".join(ch for ch in args.label if ch.isprintable()).strip()
            session.plugged(conn, args.uuid, label, args.capacity, args.free, albums, args.wait)
            print(f"card: '{label}' plugged in with {len(albums)} album(s); waiting for the card page")
            return 0
        if not session.UUID.fullmatch(args.uuid):
            raise session.SessionError("the card id must be 1-64 letters, digits or dashes")
        if args.sub == "progress":  # best effort: a missing or finished session is only a line on stderr, never a failure
            try:
                stored = session.progress(conn, args.uuid, args.done, args.total, args.bytes, args.bytes_total, args.file)
            except session.SessionError:
                raise
            except Exception as exc:  # a locked ledger (sqlite3.Error) or anything else: the helper just sends the next one
                print(f"card: progress not stored ({type(exc).__name__}: {str(exc)[:150]})", file=sys.stderr)
                return 0
            if not stored:
                print("card: no copying session for this card; progress not stored", file=sys.stderr)
            return 0
        if args.sub == "gone":
            # After `go` the session is 'copying': a card pulled or swapped then ends it as well, or the page would say
            # "Copying" until the session goes stale (3 hours).
            if not session.set_state(conn, args.uuid, "gone", "the card was removed during the copy",
                                     only_from=("copying",)):
                session.set_state(conn, args.uuid, "gone", "the card was removed before it was synced",
                                  only_from=("waiting", "requested", "ready"))
            return 0
        end = time.monotonic() + args.timeout
        while True:  # card wait
            answer = session.poll(conn, args.uuid)
            if answer != "wait" or time.monotonic() >= end:
                break
            time.sleep(args.every)
        print(f"card: {answer}")  # go, timeout, none, stop (a build that never finished: copy nothing) or wait
        return 3 if answer == "wait" else 0  # 3 is not an alert in cadence-job.sh; the word says which
    except session.SessionError as exc:
        print(f"card: {exc}", file=sys.stderr)
        return 2


def cmd_card(args, conn) -> int:
    from cadence.card import devices, picks
    if args.sub == "seen":
        return _card_seen(args, conn)
    if args.sub in ("plugged", "albums", "wait", "gone", "progress"):
        return _card_session(args, conn)
    try:
        if args.sub == "device":
            if args.device_id:
                dev = devices.set_device(conn, args.device_id)
                print(f"card: player is now {dev.label}")
            else:
                cur = devices.device(conn)
                print(f"card: player is {cur.label} ({cur.id})")
                for d in devices.DEVICES.values():
                    print(f"  {'*' if d.id == cur.id else ' '} {d.id:<14} {d.label}")
            return 0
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
            print("card: lossless albums go on the card as " + (devices.device(conn).hires_text
                                                                 if args.fmt == "flac" else "MP3 V0 (space mode)"))
            return 0
        elif args.sub == "build":
            return _card_build(args, conn)
        elif args.sub == "default":
            picks.set_default(conn, args.mode)
            print(f"card: albums without a rule are {'on' if args.mode == 'include' else 'off'} the card")
            return 0
    except (picks.PickError, ValueError) as exc:
        print(f"card: {exc}", file=sys.stderr)
        return 1
    p = picks.plan(conn)
    if not (args.sub == "plan" and args.files):  # --files is a bare path list
        print(f"card: {p['label']} ({p['device']})")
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
    if p["warn"]:
        print(f"card: warning: {p['warn']}", file=sys.stderr)
    return 0


def _card_build(args, conn) -> int:
    from cadence.card import devices, fiio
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
        if what in ("foreign", "failed", "missing", "pruned", "warning") or shown[0] < args.show:
            print(f"  {what:<9} {rel}")
            shown[0] += what not in ("foreign", "failed", "missing", "pruned", "warning")
    try:
        res = fiio.build(conn, library, out, execute=args.execute, prune=args.prune, progress=progress)
    except RuntimeError as exc:
        print(f"card: {exc}", file=sys.stderr)
        return 2
    p = fiio.profile(conn)
    dev = devices.device(conn)
    print(f"card build for {dev.label} ({p.format}, covers {p.cover_px}px; "
          f"{dev.hires_text if p.format == 'flac' else 'MP3 V0'}): " + ", ".join(f"{v} {k.replace('_', ' ')}"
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
    if p.playlists:
        print(f"card: {res['playlists']} playlist(s) " + ("written or kept in playlist_data" if args.execute
                                                         else "would be written to playlist_data"))
    if args.execute and not res["no_space"]:
        print(f"card: {dev.refresh_hint}")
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
    s.add_argument("--providers", type=_providers, default=["tidal"], metavar="tidal,mb,ytm",
                   help="with mb and/or ytm: the three-provider discography (dry run unless --execute)")
    s.add_argument("--execute", action="store_true", help="write the three-provider discography")
    s.add_argument("--sample", type=_at_least_one, default=0, metavar="N",
                   help="also N artists spread over the library (for the dry-run report)")
    s.add_argument("--mbid", help="MusicBrainz artist id to use (one --artist only)")
    s.add_argument("--ytm-channel", help="YouTube Music channel id to use (one --artist only)")
    s.add_argument("--report", metavar="FILE.md", help="also write the report to a new file")
    s.add_argument("--brief", action="store_true", help="counts only, no release lines")
    s.set_defaults(fn=cmd_sync_catalog)

    s = sub.add_parser("discography-cleanup", help="hide the compilations and 'other' releases an unfiltered "
                       "sync-catalog --providers run added (dry run unless --execute; nothing is deleted)")
    s.add_argument("--artist", action="append", required=True, metavar="NAME")
    s.add_argument("--execute", action="store_true", help="really hide them (or, with --undo, show them again)")
    s.add_argument("--undo", action="store_true", help="show again what this command hid")
    s.add_argument("--brief", action="store_true", help="counts only, no release lines")
    s.set_defaults(fn=cmd_discography_cleanup)

    cov = sub.add_parser("covers", help="album art ids from Tidal").add_subparsers(dest="sub", required=True)
    s = cov.add_parser("sync", help="store Tidal cover ids on releases already in the ledger; --execute makes Tidal "
                                    "metadata calls (listings only), dry run without it")
    s.add_argument("--artist", metavar="NAME", help="only this artist (refreshed even if its releases have covers)")
    s.add_argument("--max-calls", type=_at_least_one, default=800, help="Tidal call budget for the run (default 800)")
    s.add_argument("--execute", action="store_true", help="really ask Tidal and write the cover ids")
    s.set_defaults(fn=cmd_covers, interval=2.0, burst=3)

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
    default_source = _default_source()  # once: a bad $CADENCE_SOURCE warns once, not per command
    s.add_argument("--source", choices=SOURCES, default=default_source,
                   help="soulseek: Soulseek (needs CADENCE_FALLBACKS=soulseek) is the only source and Tidal is never "
                        "contacted; soulseek-first: every track is tried on Soulseek first, only its misses go to Tidal "
                        f"(default: $CADENCE_SOURCE, else tidal; now {default_source})")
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
    s.add_argument("--source", choices=SOURCES, default=default_source, help="as for fetch (default: $CADENCE_SOURCE, "
                                                                                 f"else tidal; now {default_source})")
    s.set_defaults(fn=cmd_fetch, upgrade=True, release=None, scope="all", include_variants=True, hold_lossy=False,
                   retry_held=False)

    s = sub.add_parser("find-album", help="search one album: Soulseek folders first (scored for completeness against the "
                                          "tracklist from Tidal / YouTube Music / MusicBrainz). Read-only; downloads nothing")
    s.add_argument("query", nargs="?", default="", metavar="QUERY", help='free text, e.g. "neil young harvest"')
    s.add_argument("--artist", metavar="A", help="with --album: search exactly this artist and album")
    s.add_argument("--album", metavar="B")
    s.add_argument("--no-soulseek", action="store_true", help="only identify the album in the catalogues")
    s.add_argument("--no-catalog", action="store_true", help="only the Soulseek folders, completeness unknown")
    s.add_argument("--limit", type=_at_least_one, default=15, metavar="N", help="folders to show (default 15)")
    s.add_argument("--json", action="store_true", help="the whole result as JSON")
    s.set_defaults(fn=cmd_find_album)

    s = sub.add_parser("get-album", help="search like find-album, then add the album of the PICKed Soulseek folder to the library "
                                         "(dry run unless --execute): identity from Tidal, YouTube Music or MusicBrainz, files from the folder")
    s.add_argument("query", nargs="?", default="", metavar="QUERY", help='the search, e.g. "neil young harvest"')
    s.add_argument("--artist", metavar="A")
    s.add_argument("--album", metavar="B")
    s.add_argument("--pick", type=_at_least_one, required=True, metavar="N", help="the folder's number in find-album's list")
    s.add_argument("--identity", choices=("tidal", "ytm", "mb"), help="take the album's identity from this source (default: "
                                                                    "the first that identified it: tidal, ytm, mb)")
    s.add_argument("--override", action="store_true", help="also take a folder of more than 150 files or 4 GiB")
    s.add_argument("--expect", metavar="PEER:FOLDER", help="with --execute: the folder you checked in the dry run "
                                                          "(it prints the text); refused when the search no longer shows it")
    s.add_argument("--dry-run", action="store_true", help="the default: show what would happen and write nothing")
    s.add_argument("--execute", action="store_true", help="really add the album and download the files")
    s.set_defaults(fn=cmd_get_album)

    s = sub.add_parser("cache-clear", help="forget cached Tidal responses")
    s.add_argument("--artist", metavar="NAME")
    s.set_defaults(fn=cmd_cache_clear)

    s = sub.add_parser("link", help="match files to recordings")
    s.add_argument("--artist")
    one = s.add_mutually_exclusive_group()
    one.add_argument("--rematch", action="store_true")
    one.add_argument("--review", action="store_true", help="list files held back for review (changes nothing)")
    one.add_argument("--hold", type=int, nargs="+", metavar="ID",
                     help="never match these file ids (the hold list); see --held")
    one.add_argument("--unhold", type=int, nargs="+", metavar="ID", help="take these file ids off the hold list")
    one.add_argument("--held", action="store_true", help="list the held files with their match state (changes nothing)")
    one.add_argument("--distance-report", action="store_true",
                     help="what the distance matcher says about every unlinked file (read-only, writes nothing)")
    s.add_argument("--distance", action="store_true",
                   help="also try the distance matcher (off by default) on files nothing else matched; "
                        "a dry run (the report) unless --execute")
    one.add_argument("--distance-undo", type=int, metavar="EVENT_ID",
                     help="reverse what a `link --distance --execute` run linked (the event id it printed): "
                          "a dry run unless --execute")
    s.add_argument("--execute", action="store_true",
                   help="with --distance: really link the strong matches; with --distance-undo: really undo")
    s.add_argument("--limit", type=int, default=10, metavar="N", help="with the report: examples per verdict (10)")
    s.add_argument("--json", action="store_true", help="with the report: JSON instead of text")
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
    s = art.add_parser("identify", help="ask MusicBrainz who artists with no MusicBrainz id are and record it (the id and "
                                        "every spelling as an alias). Network: MusicBrainz only. Dry run unless --execute")
    s.add_argument("--artist", metavar="NAME", help="only this artist (also when it already has an id)")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="ask about at most N artists")
    s.add_argument("--skip", action="append", default=[], metavar="ID_OR_NAME",
                   help="leave this artist out (repeatable): MusicBrainz named someone else")
    s.add_argument("--skip-alias", action="append", default=[], metavar="NAME",
                   help="never record this MusicBrainz name as an alias (repeatable)")
    s.add_argument("--execute", action="store_true", help="record what MusicBrainz says (the default only shows it)")
    s.set_defaults(fn=cmd_artist_identify)
    s = art.add_parser("match", help="record the Tidal, YouTube Music and MusicBrainz ids of artists that lack one, only "
                                     "where exactly one candidate is the artist. Dry run unless --execute")
    s.add_argument("--artist", metavar="NAME", help="only this artist")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="at most N artists")
    s.add_argument("--providers", type=_providers, default=["tidal", "mb", "ytm"],
                   help="comma list of tidal,mb,ytm (default all three)")
    s.add_argument("--max-calls", type=_at_least_one, default=150, help="Tidal call budget (default 150)")
    s.add_argument("--interval", type=_positive_float, default=2.0)
    s.add_argument("--burst", type=_at_least_one, default=3)
    s.add_argument("--execute", action="store_true", help="record the matches (the default only shows them)")
    s.set_defaults(fn=cmd_artist_match)
    art.add_parser("duplicates", help="artists that are probably one (no network), with the merge command to run"
                   ).set_defaults(fn=cmd_artist_duplicates)
    s = art.add_parser("merge", help="move everything of artist FROM (id or exact name) to artist TO and remove FROM: "
                                     "releases, files (moved in the library and retagged), card picks. Dry run unless --execute")
    s.add_argument("source", metavar="FROM", nargs="?")
    s.add_argument("target", metavar="TO", nargs="?")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--abandon-pending", action="store_true", help="give up an unfinished merge: clears its saved intent "
                   "(prints what it was), touches no file. Needs --execute; FROM and TO are not given")
    s.add_argument("--allow-missing", action="store_true", help="merge even though some files of FROM are not in the "
                   "library (an unmounted share looks the same: check first); their rows are kept as they are")
    s.add_argument("--execute", action="store_true", help="really merge (the ledger is backed up first)")
    s.set_defaults(fn=cmd_artist_merge)

    tr = sub.add_parser("trash", help="quarantine lossy library files (restorable); only `trash empty` deletes"
                        ).add_subparsers(dest="sub", required=True)
    s = tr.add_parser("move", help="move lossy files to the trash folder ($CADENCE_TRASH) and drop their ledger rows. "
                                   "Dry run unless --execute")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--ids", type=_id_list, metavar="1,2,3", help="these file ids (lossy ones only)")
    g.add_argument("--artist-id", type=_at_least_one, metavar="N", help="every lossy file of this artist")
    g.add_argument("--under", metavar="ARTIST/ALBUM", help="every lossy file in this library folder")
    s.add_argument("--note", metavar="TEXT", help="a note kept with the batch")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--execute", action="store_true", help="really move them (the ledger is backed up first)")
    s.set_defaults(fn=cmd_trash_move)
    tr.add_parser("list", help="the trash batches").set_defaults(fn=cmd_trash_list)
    s = tr.add_parser("show", help="the files of one trash batch")
    s.add_argument("batch_id", type=_at_least_one, metavar="BATCH_ID")
    s.set_defaults(fn=cmd_trash_show)
    s = tr.add_parser("restore", help="put trashed files (and their ledger rows) back. Dry run unless --execute")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--batch", type=_at_least_one, metavar="N", help="every file still in this batch")
    g.add_argument("--items", type=_id_list, metavar="1,2", help="these trash item ids (see `trash show`)")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--execute", action="store_true", help="really restore (the ledger is backed up first)")
    s.set_defaults(fn=cmd_trash_restore)
    s = tr.add_parser("empty", help="PERMANENTLY delete trashed files of batches at least DAYS old (the only delete). "
                                    "Dry run unless --execute")
    s.add_argument("--older-than", type=_non_negative, required=True, metavar="DAYS")
    s.add_argument("--execute", action="store_true", help="really delete them for good (the ledger is backed up first)")
    s.set_defaults(fn=cmd_trash_empty)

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
    s.add_argument("--tracks", type=_track_ids, metavar="ID,ID,...",
                   help="fetch only these of the tracks the result covers: comma-separated track ids (the ids the "
                        "dry run lists; at most 200); default: all of them")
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

    card = sub.add_parser("card", help="choose what goes on the player's card (HiBy R3 Pro II or FiiO; ledger only; "
                                       "nothing is copied or deleted)").add_subparsers(dest="sub", required=True)
    s = card.add_parser("device", help="show or set the player the card commands act on (default hiby_r3proii)")
    s.add_argument("device_id", nargs="?", metavar="ID", help="hiby_r3proii or fiio; without it, show the current one")
    s.set_defaults(fn=cmd_card)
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
    s = card.add_parser("format", help="how lossless albums go on the card: flac (default: kept up to what the "
                                       "player plays, FiiO: 16-bit 44.1/48 kHz) or mp3 (V0, to fit more)")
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
    s = card.add_parser("seen", help="record that the card was seen and how its sync went (the Mac helper calls "
                                     "this); writes the ledger only, no files, and is not a dry run")
    s.add_argument("--uuid", required=True, help="the card's id (the content of its .cadence-card file)")
    s.add_argument("--label", required=True, help="the volume name")
    s.add_argument("--capacity", type=int, required=True, metavar="BYTES")
    s.add_argument("--free", type=int, metavar="BYTES")
    s.add_argument("--result", choices=("ok", "failed"), required=True)
    for k in ("copied", "removed", "left"):
        s.add_argument(f"--{k}", type=int, metavar="N")
    s.add_argument("--legacy", type=int, metavar="BYTES", help="bytes under the card's Music folder that Cadence did "
                                                               "not put there and does not manage")
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("plugged", help="the Mac helper: the card is plugged in; the albums on it (JSON) on stdin. "
                                        "The FiiO page then shows them and offers Sync to card")
    s.add_argument("--uuid", required=True)
    s.add_argument("--label", required=True)
    s.add_argument("--capacity", type=int, required=True, metavar="BYTES")
    s.add_argument("--free", type=int, metavar="BYTES")
    s.add_argument("--wait", type=int, default=30 * 60, metavar="SECONDS",
                   help="how long the helper waits for the page before copying the saved picks (default 1800)")
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("albums", help="the Mac helper: the albums on the card after a sync (JSON on stdin)")
    s.add_argument("--uuid", required=True)
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("wait", help="the Mac helper: wait for Sync to card. Prints go, timeout (the page did not "
                                     "answer in time: copy the saved picks) or none (copy now) and exits 0; prints "
                                     "wait and exits 3 when it should ask again")
    s.add_argument("--uuid", required=True)
    s.add_argument("--timeout", type=float, default=20.0, metavar="SECONDS")
    s.add_argument("--every", type=float, default=1.0, metavar="SECONDS", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("progress", help="the Mac helper: how far the copy to the card is (the FiiO page shows it). "
                                         "Prints nothing; a missing or finished session is only a note on stderr")
    s.add_argument("--uuid", required=True)
    for k in ("done", "total", "bytes", "bytes-total"):
        s.add_argument(f"--{k}", type=int, required=True, metavar="N")
    s.add_argument("--file", default="", metavar="NAME", help="the file being copied")
    s.set_defaults(fn=cmd_card)
    s = card.add_parser("gone", help="the Mac helper: the card was removed while it waited")
    s.add_argument("--uuid", required=True)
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

    meta = sub.add_parser("metadata", help="gaps in artist / album metadata and covers: audit, then fill"
                          ).add_subparsers(dest="sub", required=True)
    s = meta.add_parser("audit", help="count artists, releases, files and folders lacking ids, dates, genres or covers "
                        "(read-only; no network)")
    s.add_argument("--library", metavar="DIR", help="also read the files of each folder (until a picture is found); default: $CADENCE_LIBRARY if set")
    s.add_argument("--artist", metavar="NAME", help="only this artist's folders (with a library)")
    s.add_argument("--csv", metavar="FILE", help="write one row per folder (needs the library); refuses to replace a file")
    s.set_defaults(fn=cmd_metadata_audit)
    s = meta.add_parser("fill", help="fill the gaps from MusicBrainz, the Cover Art Archive and the ledger's Tidal covers (network; dry run unless "
                        "--execute). Never changes a tag, picture or date that is already there")
    s.add_argument("--library", metavar="DIR", help="default: $CADENCE_LIBRARY")
    s.add_argument("--artist", metavar="NAME", help="only this artist")
    s.add_argument("--album", metavar="TEXT", help="only albums whose title contains TEXT")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="stop after N folders that needed MusicBrainz (folders that are already complete do not count)")
    s.add_argument("--no-covers", action="store_true", help="do not fetch covers")
    s.add_argument("--tags", action="store_true", help="also write a missing year and genre tag into the files")
    s.add_argument("--embed", action="store_true", help="also embed the cover into files that carry no picture")
    s.add_argument("--no-ledger", action="store_true", help="do not fill release dates or MusicBrainz links in the ledger "
                   "(files only; --execute still logs one event per album)")
    s.add_argument("--execute", action="store_true", help="write (backs up the ledger first, logs every change)")
    s.set_defaults(fn=cmd_metadata_fill)

    s = sub.add_parser("ytm-match", help="recognise unmatched library files by their album on YouTube Music "
                       "(network, read-only metadata; dry run unless --execute; --undo reverses a batch)")
    s.add_argument("--artist", metavar="NAME", help="only albums of this artist")
    s.add_argument("--album", metavar="TEXT", help="only albums whose title contains TEXT")
    s.add_argument("--limit", type=_at_least_one, metavar="N", help="at most N albums")
    s.add_argument("--csv", metavar="FILE", help="write a report; refuses to replace an existing file")
    s.add_argument("--skip-pending", action="store_true",
                   help="leave out artists whose Tidal catalog is not synced yet (tidal_match = pending); no effect "
                        "with --undo")
    s.add_argument("--execute", action="store_true", help="record the matches (backs up the ledger first)")
    s.add_argument("--undo", action="store_true", help="reverse the ytm-match batches (dry run unless --execute)")
    s.add_argument("--batch", type=_at_least_one, metavar="N", help="with --undo: only this batch")
    s.set_defaults(fn=cmd_ytm_match)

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
    s = sub.add_parser("for-you", help="music picked from what you play; --refresh asks ListenBrainz again",
                       description="Artists you do not have and albums you miss, picked from what you play on ListenBrainz "
                       "(CADENCE_LISTENBRAINZ_TOKEN), Music Assistant (CADENCE_MA_URL, CADENCE_MA_TOKEN) and Jellyfin "
                       "(CADENCE_JELLYFIN_URL, CADENCE_JELLYFIN_TOKEN, CADENCE_JELLYFIN_USER). Downloads nothing and sends "
                       "no plays anywhere.")
    s.add_argument("--refresh", action="store_true", help="pick again now (network; about a minute the first time)")
    s.add_argument("--dismiss", type=int, metavar="ID", help="not for me: never pick this again")
    s.add_argument("--restore", metavar="NAME", help="take a dismissal back")
    s.set_defaults(fn=cmd_for_you)
    pod = sub.add_parser("podcasts", help="podcast art and custom metadata (see docs/PROJECT.md 8.13)"
                         ).add_subparsers(dest="sub", required=True)
    s = pod.add_parser("import-jellyfin", help="pull a show's titles, dates and art from a Jellyfin database (read-only). "
                                               "Dry run unless --execute")
    s.add_argument("--show", required=True, metavar="FOLDER", help="the registered show's folder name")
    s.add_argument("--jellyfin-db", required=True, metavar="PATH", help="jellyfin.db (a copy is safest; opened read-only)")
    s.add_argument("--jellyfin-metadata", required=True, metavar="DIR", help="the host folder that Jellyfin's "
                   "/config/data/metadata (and %%MetadataPath%%) is")
    s.add_argument("--art-root", metavar="DIR", help="default: $CADENCE_PODCAST_ART, else podcast-art/ beside the ledger")
    s.add_argument("--execute", action="store_true", help="really import (the ledger is backed up first)")
    s.add_argument("--overwrite", action="store_true", help="replace art files that differ (the old one is kept as .bak-<time>)")
    s.set_defaults(fn=cmd_podcasts_import_jellyfin)
    s = pod.add_parser("art-status", help="is there imported art for a show (read-only)")
    s.add_argument("--show", required=True, metavar="FOLDER")
    s.add_argument("--art-root", metavar="DIR", help="default: $CADENCE_PODCAST_ART, else podcast-art/ beside the ledger")
    s.set_defaults(fn=cmd_podcasts_art_status)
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
    try:
        conn = _open()
    except Exception as exc:
        if args.cmd == "card" and getattr(args, "sub", None) == "progress":  # best effort, even when the ledger is locked
            print(f"card: progress not stored ({type(exc).__name__}: {str(exc)[:150]})", file=sys.stderr)
            return 0
        raise
    try:
        return args.fn(args, conn)
    finally:
        conn.close()
