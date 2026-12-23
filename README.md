# Cadence

**A self-hosted music library manager: a SQLite ledger of what you own, a catalogue to compare it against, and a planner that works out what is missing and fetches it, lossless only.**

Cadence is a personal project that grew out of running a large FLAC library on a home server (Unraid). It replaces a Lidarr-style stack with one auditable ledger and a "dry run by default" workflow. It also drives a small web UI (a pixel-art koi pond), a Soulseek/slskd fallback behind a VPN kill switch, and one-way sync to a portable player's microSD card.

<!-- screenshots: add images under docs/img/ and uncomment
![Library page](docs/img/library.png)
![Player / card page](docs/img/player.png)
-->
> Screenshots: _placeholder, add `docs/img/library.png` and `docs/img/player.png`._

## Features

- **Ledger.** SQLite database (versioned migrations in `cadence/ledger/migrations/`) recording every file, recording, release group and artist, with no-clobber placement and a full event log.
- **Identity matching.** Normalisation, release grouping, alias handling and a fuzzy matcher link files on disk to catalogue recordings; ambiguous matches go to a review queue instead of being guessed.
- **Catalogue sync.** Pulls an artist's catalogue from Tidal (and gap reports from MusicBrainz) so "owned vs missing" is a query, not a guess.
- **Planner and fetcher.** `cadence fetch` prints a plan and touches nothing; `--execute` downloads, verifies (ffmpeg, FLAC signature, spectral fake-FLAC check) and places files.
- **Lossless gate with fallbacks.** If a source serves lossy audio, Cadence tries other editions, then OrpheusDL and Soulseek (slskd behind gluetun with a VPN gate), and only then holds the file in staging.
- **Request flow.** Plain-words requests ("get the new ... album") become plans you approve from the web UI or an ntfy push; Home Assistant can post requests to the API.
- **Release watcher.** Follow artists and get new releases offered for approval; nothing downloads without a go-ahead.
- **Web UI.** FastAPI + Jinja + htmx PWA: Home (what needs you, new releases), Library, Artist, Album, Add, Activity, Lossy, Diagnostics and a Player card page for the card meter and card picks.
- **Portable-player card sync.** Choose albums by checkbox against a size budget, build a card-ready copy (16-bit FLAC, clean tags, baseline covers) and rsync it to the card with a macOS launchd agent that only writes to a marked card and never deletes.
- **Media-server hooks.** After files land: Music Assistant, Jellyfin, Navidrome and Home Assistant are told.
- **Operations.** Library rescan, integrity-checked ledger backups, health alerts, scheduled-job container wrapper, optional local-LLM suggestions (suggest-only; you accept).

## Architecture

```
            Tidal / MusicBrainz            slskd (+ gluetun VPN)     OrpheusDL
                   |                              |                      |
                   v                              v                      v
  cadence/sources  ---->  cadence/fetch (plan -> gate -> stream/fallback -> place)
        |                         |
        v                         v
  cadence/catalog          cadence/ledger  <----  cadence/identity (match files <-> recordings)
        |                    (SQLite, migrations, naming, quality)
        +---------------------------+
                                    |
        cadence/cli.py  <-----------+-----------> cadence/web (FastAPI UI)  /  cadence/inbox (requests API, ntfy)
                                    |
                           cadence/card -> deploy/mac (rsync to the player's card)
```

| Path | What it holds |
|---|---|
| `cadence/` | the package: `cli`, `sources/` (the only Tidal/MusicBrainz imports), `gate/`, `identity/`, `catalog/`, `fetch/`, `ledger/`, `card/`, `assist/`, `inbox/`, `web/` |
| `tests/` | ~1,000 tests with fakes; no live network |
| `deploy/` | `install.sh` + `docker/` (new-server install, with `compose.yaml` and `Dockerfile` at the top), scripts for the Unraid server (`cadence/`, `slskd/`) and the Mac card-sync agent (`mac/`) |
| `docs/` | [PROJECT.md](docs/PROJECT.md) (full reference), [FALLBACK_SPEC.md](docs/FALLBACK_SPEC.md), [PRODUCTION.md](docs/PRODUCTION.md), [FIIO.md](docs/FIIO.md), [HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md), [LOCAL_MODEL.md](docs/LOCAL_MODEL.md), `archive/` (older snapshots) |
| `m1/`, `spikes/` | the library-scan script and early experiments |
| `DESIGN.md` | the original design document (partly historical) |

## Install on a server

With Docker on any Linux host: `git clone` this repo and run `deploy/install.sh --library /path/to/music`. It builds the image, creates the ledger and starts the API, the web UI and the scheduled jobs. See [docs/INSTALL.md](docs/INSTALL.md). (The Unraid-specific release scripts are in [docs/DEPLOY.md](docs/DEPLOY.md).)

## Setup (development)

Needs Python 3.11+ and ffmpeg.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,web]'
.venv/bin/python -m pytest -q          # no network needed
.venv/bin/python -m cadence --help
```

Configuration is by flags or environment variables only. Copy [`.env.example`](.env.example) to `cadence.env`, fill in your own values and keep it out of git (`*.env` is ignored). The full variable reference is in [docs/PROJECT.md](docs/PROJECT.md#10-cli-and-configuration).

Typical flow (every step has `--help`):

```bash
cadence init                              # create / migrate the ledger
python m1/scan_library.py ...             # scan an existing library to JSONL (see docs)
cadence import-legacy library_scan.jsonl  # import the scan
cadence sync-catalog --artist "Name"      # pull catalogues (network, rate-gated)
cadence sync-catalog --providers tidal,mb,ytm --sample 10 --report r.md
                                          # DRY RUN: the three-provider discography, writes nothing
cadence sync-catalog --providers tidal,mb,ytm --artist "Name" --execute
                                          # write it (Tidal joint albums count, MusicBrainz / YouTube Music fill gaps)
cadence link --rematch                    # match files to recordings
cadence report --artist "Name"            # what is owned / missing
cadence fetch --artist "Name"             # DRY RUN: prints the plan, touches nothing
cadence fetch --artist "Name" --execute   # really download and place files
cadence serve                             # request API, card page, search page
python -m cadence.web                     # the web UI
```

## Safety rules the code is built around

1. Never delete or overwrite a user file (placement is no-clobber; replacements would go through a trash directory).
2. Dry run is the default for every stage that changes anything.
3. No download without an explicit `--execute` or approval.
4. Secrets are never stored in the repo and never printed.
5. Soulseek traffic only ever leaves through the VPN container; if the VPN is down, the stage stops.

## Status

Personal project in active use by its author; APIs and schema change without notice. The Tidal, OrpheusDL and Soulseek integrations talk to third-party services under their own terms: use them only with accounts and content you are entitled to use. This repository is provided as-is, without any commitment to support.

## License

[MIT](LICENSE)
