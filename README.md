<p align="center">
  <img src="brand/logo-loop.png" alt="Two pixel koi circling a record" width="192">
</p>

<h1 align="center">Cadence</h1>

<p align="center">
  <b>A self-hosted music library manager.</b><br>
  A ledger of the music you own, a catalogue to compare it against,<br>and a planner that fetches what is missing, lossless only.
</p>

<p align="center">
  <a href="https://github.com/Endermoon21/cadence/actions/workflows/tests.yml"><img src="https://github.com/Endermoon21/cadence/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-2E9C88" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-F4A640" alt="MIT license"></a>
</p>

<p align="center">
  <a href="https://endermoon21.github.io/cadence/">Docs site</a> ·
  <a href="https://endermoon21.github.io/cadence/map">Pond map</a> ·
  <a href="docs/INSTALL.md">Install</a> ·
  <a href="docs/PROJECT.md">Full reference</a>
</p>

![The home page of the koi web UI: the newest albums on a turning record](docs/img/home.png)

Cadence grew out of running a large FLAC library on a home server. It replaces a Lidarr-style stack with one auditable SQLite ledger and a **dry run by default** workflow. It drives a pixel-art web UI, a Soulseek (slskd) source behind a VPN kill switch, and one-way sync to a portable player's microSD card.

## What it does

| | |
|---|---|
| **Knows what you own** | Every file, recording, release and artist in one SQLite ledger with versioned migrations and an event log |
| **Knows what exists** | Catalogues from Tidal, MusicBrainz and YouTube Music, so "owned vs missing" is a query, not a guess |
| **Gets what is missing** | Soulseek or Tidal; verified with ffmpeg, a FLAC signature check and a spectral fake-FLAC check; placed without overwriting |
| **Keeps matching honest** | Fuzzy matching with a review queue: ambiguous matches wait for you instead of being guessed |
| **Shows it off** | A pixel-art web UI: a home record, the library as a mosaic, new releases, picks from what you play, the player card as a sea |
| **Lets you ask** | Plain-words requests become plans you approve in the web UI or from an ntfy push |
| **Goes with you** | Pick albums against a size budget; a clean 16-bit copy is synced to the player's card |
| **Tells your servers** | Music Assistant, Jellyfin, Navidrome and Home Assistant hear about new files |
| **Looks after itself** | Rescans, integrity-checked ledger backups, health alerts, scheduled jobs |

![The library as a mosaic: every square is a song, the gaps are the ones you do not have](docs/img/library.png)

<sub>Screenshots use made-up demo data.</sub>

## How it fits together

```mermaid
flowchart LR
  A[Tidal · MusicBrainz<br/>YouTube Music] --> S[sources/] --> C[catalog/] --> L[(ledger<br/>SQLite)]
  K[slskd behind a VPN] --> F[fetch/<br/>plan · lossless gate · place]
  S --> F --> L
  L <--> I[identity/]
  L --> W[web/ koi UI]
  L <--> R[inbox/ requests · ntfy]
  L --> D[card/] --> M[Mac helper<br/>rsync to the card]
```

The **pond map** is an interactive version of this, built from the code itself: follow one album from search to the card, or explore how every module depends on the others.

![The pond map: search, download, library and card as lily pads](docs/img/pond-map.png)

## Quick start

**On a server** (any Linux host with Docker):

```bash
git clone https://github.com/Endermoon21/cadence && cd cadence
deploy/install.sh --library /path/to/music
```

It builds the image, creates the ledger and starts the request API, the web UI and the scheduled jobs. Details in [docs/INSTALL.md](docs/INSTALL.md).

**For development** (Python 3.11+ and ffmpeg):

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,web]'
.venv/bin/python -m pytest -q          # no network needed
.venv/bin/python -m cadence --help
```

Configuration is flags and environment variables only. Copy [`.env.example`](.env.example) to `cadence.env`, fill in your own values and keep it out of git (`*.env` is ignored).

## A typical session

```bash
cadence init                              # create / migrate the ledger
python m1/scan_library.py ...             # scan an existing library to JSONL (see docs)
cadence import-legacy library_scan.jsonl  # import the scan
cadence sync-catalog --artist "Name"      # pull catalogues (network, rate-gated)
cadence link --rematch                    # match files to recordings
cadence report --artist "Name"            # what is owned / missing
cadence fetch --artist "Name"             # DRY RUN: prints the plan, touches nothing
cadence fetch --artist "Name" --execute   # really download and place files
cadence serve                             # request API, card page, search page
python -m cadence.web                     # the web UI
```

## Safety rules the code is built around

1. Never delete or overwrite a user file (placement is no-clobber; removal goes through a trash).
2. Dry run is the default for every stage that changes anything.
3. No download without an explicit `--execute` or approval.
4. Secrets are never stored in the repo and never printed.
5. Soulseek traffic only leaves through the VPN container; if the VPN is down, the stage stops.

## Repository map

| Path | What it holds |
|---|---|
| [`cadence/`](cadence/) | the package: `cli`, `sources/`, `gate/`, `identity/`, `catalog/`, `fetch/`, `ledger/`, `card/`, `assist/`, `inbox/`, `web/` |
| [`tests/`](tests/) | the test suite, all with fakes: no live network |
| [`deploy/`](deploy/) | `install.sh` and `docker/` (new-server install, with `compose.yaml` and `Dockerfile` at the top), Unraid scripts (`cadence/`, `slskd/`), the Mac card-sync agent (`mac/`) |
| [`docs/`](docs/) | [PROJECT](docs/PROJECT.md), [INSTALL](docs/INSTALL.md), [DEPLOY](docs/DEPLOY.md), [PRODUCTION](docs/PRODUCTION.md), [FALLBACK_SPEC](docs/FALLBACK_SPEC.md), [HOME_ASSISTANT](docs/HOME_ASSISTANT.md), [FIIO](docs/FIIO.md), [HIBY](docs/HIBY.md), [LOCAL_MODEL](docs/LOCAL_MODEL.md) |
| [`site/`](site/) | the docs site (Quartz) and the pond map |
| [`brand/`](brand/) | the logo (gold, with teal and black alternates) and icons |
| `m1/`, `spikes/` | the library-scan script and early experiments |
| [`DESIGN.md`](DESIGN.md) | the original design document (partly historical) |

## Status

A personal project in active use by its author; APIs and schema change without notice. The Tidal, OrpheusDL and Soulseek integrations talk to third-party services under their own terms: use them only with accounts and content you are entitled to use. Provided as-is, without any commitment to support.

## License

[MIT](LICENSE). The bundled web fonts are under the SIL Open Font License.
