# Cadence: going to production

State on 2026-11-03: 13 commits on top of `3fc133d`, none deployed. The Unraid ledger is at schema v6; this code
takes it to v14. Everything below was checked in a clean container with fakes for Tidal, slskd, ntfy and Docker, and
real ffmpeg. Nothing has run against the real services or the real library yet.

## What was checked

| Check | Result |
|---|---|
| Test suite | 924 tests pass on Python 3.11 and 3.13 (`requires-python` is now >= 3.11, since the image's Python is unknown) |
| v6 -> v14 upgrade | A 642-file, 30-artist ledger built and linked with the v6-era code (real FLAC 16/44.1 and 24/96, MP3, M4A files), then migrated: every artist, release, recording, track, file and source row identical afterwards, `integrity_check` ok, no foreign-key errors |
| Read-only commands on it | report, quality, card list/plan/build (dry), dupes, waiting, follows, fetch and upgrade (dry), search (no network), grab (dry), gate-status, audit-tags: all exit 0 |
| Card build on it | 39 files made (5 hi-res files to 16-bit), a second run finds all 39 up to date |
| `serve` on it | /healthz, the /card cookie flow, /search, a pick and a Home Assistant request all answer; the key never appears in the log; SIGTERM exits cleanly |
| Deploy script | `deploy/cadence/run-cadence-serve.sh` run against a fake `docker`: refuses a non-600 env file, checks pass, `--apply` backs up, migrates and starts. Never run on Unraid |

## Fixed in this pass

- **Migrations back up first.** Any command opens the ledger and migrates it, so the first command of a new version
  used to migrate with no copy. Now an existing ledger is copied beside itself first (`<db>.bak-v6-<UTC time>`, one
  self-contained file made with SQLite's online backup, never overwriting an earlier one).
- **One downloader at a time.** `fetch`, `upgrade`, approved requests and grabs share a lock beside the ledger.
  `fetch`/`upgrade` exit 4 when it is held (a cron job just tries again later); `serve` and `grab` wait.
- **Restarts lose nothing.** Approved requests still queued, or running when the server stopped, are queued again on
  start. `docker stop` shuts serve down cleanly.
- **Server.** An unexpected error answers 500 and is logged instead of dropping the connection; nosniff, no framing
  and no-referrer headers; the cookie routes need a JSON body and a same-origin Origin; 30 s socket timeout.
- **Card build.** State saved every 25 files and on any exit; no half-written file left after Ctrl-C; stops before
  the disk is full (and a dry run warns when the copy will not fit); a `..` or absolute path in the ledger is refused;
  M4A files get the same clean tags and baseline cover; the size estimate counts the embedded cover; a card
  directory that contains the library is refused.
- **Python 3.11.** One 3.12-only f-string removed.

## Deploy steps (each needs the owner's go-ahead)

1. Copy the code to `/mnt/cache/appdata/cadence` the usual way (tar from the Mac; back up the old code first).
2. Create `/mnt/cache/appdata/cadence/cadence.env` (chmod 600) as described in the script header. At least
   `CADENCE_API_KEY`; add `CADENCE_PUBLIC_URL` and the ntfy pair for the Approve buttons.
3. `deploy/cadence/run-cadence-serve.sh` (checks only). It reports the image's Python, tidalapi, mutagen, whether
   ffmpeg is there, where the ledger is, and which migrations are pending. Stop here if anything fails.
4. Make sure no fetch is running (`docker ps`), then `deploy/cadence/run-cadence-serve.sh --apply`. It backs up and
   migrates the ledger, then starts `cadence-serve` on the LAN address (`CADENCE_PUBLISH` adds Tailscale).
5. Dry runs from inside the container, e.g. `docker exec cadence-serve python3 -m cadence report`, `... fetch`,
   `... card plan`, `... watch --help`.
6. Fallbacks stay off until `deploy/slskd/run-slskd.sh` has run and the `CADENCE_SLSKD_*` / `CADENCE_GLUETUN_*`
   variables are in `cadence.env` (PROJECT.md §11.4).

Rollback: `docker rm -f cadence-serve`, put the old code back, and copy the `cadence.db.bak-v6-*` file over the
ledger (with nothing running). The new tables are only additions, so the v6 code also reads a v14 ledger, but the
backup is the clean way back.

## Schedules (Unraid User Scripts, once serve is up)

```sh
docker exec cadence-serve python3 -m cadence watch           # daily: offers new releases of followed artists
docker exec cadence-serve python3 -m cadence digest --send   # daily, if ntfy is set
```

`fetch --execute` and `upgrade --execute` stay manual. If they are ever scheduled, exit 4 means "another download was
running, nothing done".

## Not verified (needs the real thing)

- The `ytdlp-fallback:local` image's Python version, and that ffmpeg/ffprobe are on its PATH (step 3 tells).
- Real Tidal, slskd behind gluetun, OrpheusDL, ntfy buttons from the phone, Home Assistant's request call.
- The Echo Mini open questions in `docs/FIIO.md` (BOM in `.lrc`, track limit on firmware 4.0.0).
- A card build of the full ~139 GB library (time and the transcode load on the server).
