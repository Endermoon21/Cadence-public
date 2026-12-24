> **This is a historical record (written 2026-11-03, when the ledger was at v6).** The numbers and the "Deploy steps" below
> are out of date, because Unraid has been running a newer lineage (schema v21) since. To deploy, use **`docs/DEPLOY.md`**
> (`deploy/deploy.sh`). The sections on schedules, the fallbacks and the Mac card copy are still accurate.

# Cadence: going to production

Here's where things stood on 2026-11-03: 14 commits on top of `3fc133d`, none of them deployed. The Unraid ledger was at
schema v6, and this code takes it to v14. Everything below was checked in a clean container with fakes for Tidal, slskd,
ntfy and Docker, plus real ffmpeg. The catch is that nothing had run against the real services or the real library yet.

## What was checked

| Check | Result |
|---|---|
| Test suite | 934 tests pass on Python 3.11 and 3.13 (`requires-python` is now >= 3.11, since the image's Python is unknown) |
| v6 -> v14 upgrade | A 642-file, 30-artist ledger built and linked with the v6-era code (real FLAC 16/44.1 and 24/96, MP3, M4A files), then migrated: every artist, release, recording, track, file and source row identical afterwards, `integrity_check` ok, no foreign-key errors |
| Read-only commands on it | report, quality, card list/plan/build (dry), dupes, waiting, follows, fetch and upgrade (dry), search (no network), grab (dry), gate-status, audit-tags: all exit 0 |
| Card build on it | 39 files made (5 hi-res files to 16-bit), a second run finds all 39 up to date |
| `serve` on it | /healthz, the /card cookie flow, /search, a pick and a Home Assistant request all answer; the key never appears in the log; SIGTERM exits cleanly |
| Deploy script | `deploy/cadence/run-cadence-serve.sh` run against a fake `docker`: refuses a non-600 env file, checks pass, `--apply` backs up, migrates and starts. Never run on Unraid |

## Fixed in this pass

- **Migrations back up first.** Any command opens the ledger and migrates it, so the first command of a new version used
  to migrate with no copy. Now the existing ledger is copied beside itself first (`<db>.bak-v6-<UTC time>`, one
  self-contained file made with SQLite's online backup, and it never overwrites an earlier one).
- **One downloader at a time.** `fetch`, `upgrade`, approved requests and grabs share a lock beside the ledger. If it's
  taken, `fetch`/`upgrade` exit 4 (a cron job just tries again later), while `serve` and `grab` wait.
- **Restarts lose nothing.** Approved requests that were still queued, or running when the server stopped, are queued
  again on start. `docker stop` shuts serve down cleanly.
- **Server.** An unexpected error now answers 500 and gets logged instead of dropping the connection. It sends nosniff,
  no framing and no-referrer headers, the cookie routes need a JSON body and a same-origin Origin, and sockets time out
  after 30 s.
- **Card build.** State is saved every 25 files and on any exit, Ctrl-C leaves no half-written file, and it stops before
  the disk is full (a dry run warns you if the copy won't fit). A `..` or absolute path in the ledger is refused, M4A
  files get the same clean tags and baseline cover, the size estimate counts the embedded cover, and a card directory
  that contains the library is refused.
- **Python 3.11.** One 3.12-only f-string was removed.

## Added for running unattended

- **Media servers hear about new files** (`cadence hooks`). After a fetch, approved request or grab places files, it
  tells Music Assistant `music/sync`, Jellyfin `Library/Media/Updated` for each album folder, Navidrome `startScan`, and
  a Home Assistant webhook if you want one. Each is on when its variables are in `cadence.env` (PROJECT.md §10). A
  failure is logged as `hook.failed` and never fails the fetch. `cadence hooks --send "Artist/Album"` tests them.
- **Files added by hand** (`cadence scan`). It walks the library (read-only), records new and changed files, links them,
  and lists the ones that are gone (their rows are kept unless you pass `--forget-missing`). It's a dry run unless you add
  `--execute`. On the realistic test ledger, an unchanged library scans as 642 unchanged.
- **Routine backups** (`cadence backup`). You get `backups/cadence-<time>.db` beside the ledger, integrity-checked, with
  the newest 14 kept. It only ever removes files with exactly that name pattern.
- **Alerts** (`cadence health --send`). You get an ntfy when serve stops answering, there's been no backup in 2 days, the
  Tidal gate is paused, failures were logged since the last check (fetch, request, hook, VPN down, a failed scheduled
  job), or the library disk has under 5 GiB free. Once per change, plus an all-clear.
- **Scheduled jobs** (`deploy/cadence/cadence-job.sh`). It runs a command in a throw-away container, so it works while
  serve is down. The library is read-only unless the command downloads, and a failed job is recorded and alerted.
- **Card copy on the Mac** (`deploy/mac/cadence-card-sync.sh` + launchd plist). When the marked Echo Mini card is mounted,
  it rsyncs the card copy from Unraid into `Music/`. It keeps files it didn't make, and only removes files it made for
  albums you've since unticked. Any other drive is ignored. It also reports the card to Cadence over ssh (`card seen`).
  This was tried with fake volumes on macOS against macOS's own rsync (openrsync), not Homebrew rsync 3.x and not the
  real card.
- **Fallback readiness** (`cadence fallbacks`). It runs the Soulseek and OrpheusDL preflights (VPN up and its public IP,
  slskd reachable, OrpheusDL installed) and downloads nothing.

## Deploy steps (each needs the owner's go-ahead)

1. Copy the code to `/mnt/cache/appdata/cadence` the usual way (tar from the Mac, after backing up the old code).
2. Create `/mnt/cache/appdata/cadence/cadence.env` (chmod 600) the way the script header describes. You need at least
   `CADENCE_API_KEY`. Add `CADENCE_PUBLIC_URL` and the ntfy pair if you want the Approve buttons.
3. Run `deploy/cadence/run-cadence-serve.sh` (checks only). It tells you the image's Python, tidalapi, mutagen, whether
   ffmpeg is there, where the ledger is, and which migrations are pending. If anything fails, stop here.
4. Make sure no fetch is running (`docker ps`), then run `deploy/cadence/run-cadence-serve.sh --apply`. It backs up and
   migrates the ledger, then starts `cadence-serve` on the LAN address (`CADENCE_PUBLISH` adds Tailscale).
5. Try dry runs from inside the container, e.g. `docker exec cadence-serve python3 -m cadence report`, `... fetch`,
   `... card plan`, `... watch --help`.
6. Set up the schedules below, then run `cadence-job.sh health` by hand once to see it come back clean.

### Turning the fallbacks on (needs you; each step is outward-facing)

1. Create the three slskd secret files (see the `deploy/slskd/run-slskd.sh` header) and run the script. Check that the
   exit IP in `docker logs gluetun-slskd` is Mullvad's and not your home address.
2. Add these to `cadence.env`: `CADENCE_FALLBACKS=soulseek`, `CADENCE_SLSKD_URL=http://192.168.1.10:5030`,
   `CADENCE_SLSKD_API_KEY` (the last part of `SLSKD_API_KEY`), `CADENCE_SLSKD_DOWNLOADS=/slskd-downloads`,
   `CADENCE_GLUETUN_URL=http://192.168.1.10:8010`, `CADENCE_GLUETUN_API_KEY` (the `gluetun-api.key` contents). Both
   scripts mount slskd's downloads read-only at `/slskd-downloads`.
3. OrpheusDL is optional. Install it with a Qobuz or Deezer module and that service's own login under
   `/mnt/cache/appdata/cadence/orpheus`, then set `CADENCE_ORPHEUS_DIR=/app/orpheus`, `CADENCE_ORPHEUS_MODULE=qobuz`,
   and add `orpheus` to `CADENCE_FALLBACKS`.
4. Run `docker exec cadence-serve python3 -m cadence fallbacks` until every line says ready.
5. For the 89 held AAC tracks, `... fetch --retry-held` (a dry run) shows them. Then add `--execute` with your go-ahead.

To roll back: `docker rm -f cadence-serve`, put the old code back, and copy the `cadence.db.bak-v6-*` file over the
ledger (with nothing running). The new tables only add things, so the v6 code can also read a v14 ledger, but the backup
is the clean way back.

## Schedules (Unraid User Scripts)

Copy `deploy/cadence/cadence-job.sh` to `/mnt/cache/appdata/cadence/` and schedule these:

```sh
/mnt/cache/appdata/cadence/cadence-job.sh backup            # daily, e.g. 03:00
/mnt/cache/appdata/cadence/cadence-job.sh scan --execute    # nightly, after any manual library changes
/mnt/cache/appdata/cadence/cadence-job.sh watch             # daily: offers new releases; downloads nothing
/mnt/cache/appdata/cadence/cadence-job.sh digest --send     # daily, if ntfy is set
/mnt/cache/appdata/cadence/cadence-job.sh health --send     # every 15 minutes (CADENCE_HEALTH_URL in cadence.env)
```

If you want Unraid to deploy `main` by itself, schedule `deploy/cadence/auto-update.sh` every 5 minutes (setup is in
[DEPLOY.md](DEPLOY.md), "Deploying without the Mac").

`fetch --execute` and `upgrade --execute` stay manual. If you ever schedule them, exit 4 means "another download was
running, nothing done", and the wrapper doesn't alert on it.

## Card copy on the Mac

```sh
mkdir -p ~/bin ~/.config/cadence-card && cp deploy/mac/cadence-card-sync.sh ~/bin/ && chmod +x ~/bin/cadence-card-sync.sh
echo 'CARD_SRC="root@192.168.1.10:/mnt/cache/appdata/cadence/card/"' > ~/.config/cadence-card/config
~/bin/cadence-card-sync.sh --init "/Volumes/NO NAME"     # once, with the Echo Mini card in
sed "s|HOME_DIR|$HOME|g" deploy/mac/cadence-card-sync.plist > ~/Library/LaunchAgents/com.cadence.card-sync.plist
launchctl load ~/Library/LaunchAgents/com.cadence.card-sync.plist
```

The ssh key to Unraid has to work without a prompt, because launchd can't answer one. Homebrew's rsync is used if you
have it (macOS's own rsync worked in the tests too). Set `CADENCE_CARD_DIR=/app/card` in `cadence.env` so `card build`
writes where the Mac reads. The FiiO card page's **Sync to card** button runs that build from `serve`
(`--execute --prune`, one at a time), so `serve` needs `CADENCE_LIBRARY`, `CADENCE_CARD_DIR` and ffmpeg too.

**Plug in first.** When you plug the card in, the helper sends its albums to Cadence (`card plugged`, which needs the
updated `cadence-job.sh`, because it passes stdin through for that command). Then it waits up to `WAIT_MIN` minutes
(30 by default) for you to press Sync to card on the FiiO page before it syncs the saved ticks. Deploy the server side
(schema v16) before the new helper on the Mac. With an old server, the helper just logs the failure and copies at once,
like before.

**Where it copies, and what it never touches.** The copy goes into `Music/` on the card (`CARD_DEST` in the config, and
`CARD_DEST=""` means the card root). A normal pass never overwrites a file that's already there that Cadence didn't make.
That file is yours, so it keeps it and logs it. It also checks first that the new bytes fit the card's free space (plus
`RESERVE_MB`, 256 by default), and copies nothing if they don't. The catch is that this check runs after the unticked
Cadence files are removed, so when it refuses, those removals have already happened (and they stay removed). Files under
`Music/` that Cadence doesn't manage are listed in `~/.config/cadence-card/legacy-not-chosen.txt` and never removed.

**Taking over an existing `Music/` (once).** `cadence-card-sync.sh --migrate` only reports: how many of your files
Cadence's copy would replace, the space change and the legacy list. `--migrate --execute` then replaces exactly those
files with Cadence's version (each one is written to `~/.config/cadence-card/migrated.log` first) and deletes nothing.
Only run it after you've read the report and built the card copy on Unraid (`card build --execute`).
If the log says "state from an older version of this script", the helper treats every file already on the card as yours
until you run `--migrate` and then `--migrate --execute`.

After each real pass the helper also reports the card to Cadence (`ssh $CARD_HOST $CARD_JOB card seen ...`), so the FiiO
page shows it. There are optional lines for the same config: `CARD_HOST` (default: the host part of `CARD_SRC`),
`CARD_JOB` (default `/mnt/cache/appdata/cadence/deploy/cadence/cadence-job.sh`) and `REPORT=0` to turn reporting off. A
report that fails is logged (`could not report the card to Cadence`) and never stops the copy.

## Not verified (needs the real thing)

- The `ytdlp-fallback:local` image's Python version, and whether ffmpeg/ffprobe are on its PATH (step 3 tells you).
- Real Tidal, slskd behind gluetun, OrpheusDL, ntfy buttons from the phone, and Home Assistant's request call.
- The `/add` page of `serve` (add an artist from Tidal) was tested with fakes only. The first real add makes real Tidal
  calls (one search, then about 10 to 60 for the catalogue, through the gate), so do it once with the owner watching.
- The Echo Mini open questions in `docs/FIIO.md` (BOM in `.lrc`, track limit on firmware 4.0.0).
- A card build of the full ~139 GB library (how long it takes, and the transcode load on the server).
- The hook calls against your versions of Music Assistant, Jellyfin and Navidrome. The endpoints follow their documented
  APIs, but the old `ma-sync.sh` / `jellyfin-sync.sh` scripts weren't there to compare. `cadence hooks --send` is the test.
- The Mac card helper on the real card and under launchd. So far it ran on macOS's openrsync with fake volumes, and on
  Linux with GNU rsync 3.2.7 and a real exFAT image through exfat-fuse. It never ran with a remote ssh source, with Unicode
  normalisation the way macOS does it, or on the card's own exFAT mount. We don't know if macOS openrsync accepts
  `--out-format`. If it doesn't, the log says "cannot list sizes in a dry run" and the free-space check uses the state's
  sizes.
