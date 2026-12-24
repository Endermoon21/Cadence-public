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
  <a href="https://cadence.endershare.org/">Docs site</a> ·
  <a href="https://cadence.endershare.org/map">Map</a> ·
  <a href="docs/INSTALL.md">Install</a> ·
  <a href="docs/PROJECT.md">Full reference</a>
</p>

![The home page of the koi web UI: the newest albums on a turning record](docs/img/home.png)

Cadence started because running a big FLAC library on a home server got messy. It does the job of a Lidarr-style stack, but everything it knows sits in one SQLite ledger that you can actually open and check. And it doesn't change anything until you tell it to: every stage that could is a **dry run by default**.

On top of that you get a pixel-art web UI, a Soulseek (slskd) source behind a VPN kill switch, and one-way sync to a portable player's microSD card.

## What it does

| | |
|---|---|
| **Knows what you own** | Every file, recording, release and artist is in one SQLite ledger, with an event log of what happened |
| **Knows what exists** | It pulls catalogues from Tidal, MusicBrainz and YouTube Music, so "what am I missing?" is a real query and not a guess |
| **Gets what's missing** | From Soulseek or Tidal. Then it checks the file (ffmpeg, FLAC signature, fake-FLAC check) and places it without overwriting anything |
| **Doesn't guess matches** | If a match is ambiguous, it waits in a review queue for you |
| **Shows it off** | A pixel-art web UI: a home record, your library as a mosaic, new releases, picks from what you play, the player card as a sea |
| **Lets you just ask** | Type a request in plain words, then approve the plan in the web UI or from an ntfy push |
| **Goes with you** | Pick albums against a size budget, and a clean 16-bit copy gets synced to the player's card |
| **Tells your servers** | Music Assistant, Jellyfin, Navidrome and Home Assistant hear about new files |
| **Looks after itself** | Rescans, checked ledger backups, health alerts and scheduled jobs |

![The library as a mosaic: every square is a song, the gaps are the ones you do not have](docs/img/library.png)

<sub>The screenshots use made-up demo data.</sub>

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

If you want to poke at it, the [**map**](https://cadence.endershare.org/map) is the same picture but built straight from the code. You can follow one album from search to the card, or click any module and see what leans on it.

![The map: search, download, library and card as sleeves on a turning record](docs/img/map.png)

The docs site also draws every note as one web. Open it and press **Ctrl + G** (**Cmd + G** on a Mac). Each colour is one package, so you can see who leans on who. The big dots in the middle are the ones everything goes through.

![Every note as a dot, coloured and clumped by package](docs/img/web.png)

## Quick start

**On a server** (any Linux box with Docker):

```bash
git clone https://github.com/Endermoon21/cadence && cd cadence
deploy/install.sh --library /path/to/music
```

That one script builds the image, creates the ledger and starts everything: the request API, the web UI and the scheduled jobs. If you get stuck, [docs/INSTALL.md](docs/INSTALL.md) walks through it.

**If you're working on the code** (you need Python 3.11+ and ffmpeg):

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,web]'
.venv/bin/python -m pytest -q          # no network needed
.venv/bin/python -m cadence --help
```

All the settings are flags and environment variables. Copy [`.env.example`](.env.example) to `cadence.env` and fill in your own values. Don't commit that file (git already ignores `*.env`).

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

## Safety rules

This is a tool that moves and downloads your music, so the scary thing would be it doing that when you didn't mean it to. The code is built around five rules to stop that:

1. **It never deletes or overwrites your files.** New files never replace old ones, and removals go through a trash.
2. **Dry run is the default** for anything that changes something.
3. **Nothing downloads** without `--execute` or your approval.
4. **Secrets stay out of the repo** and never get printed.
5. **Soulseek only goes through the VPN container.** If the VPN is down, it stops.

## Repository map

| Path | What it holds |
|---|---|
| [`cadence/`](cadence/) | the package: `cli`, `sources/`, `gate/`, `identity/`, `catalog/`, `fetch/`, `ledger/`, `card/`, `assist/`, `inbox/`, `web/` |
| [`tests/`](tests/) | the test suite, all with fakes: no live network |
| [`deploy/`](deploy/) | `install.sh` and `docker/` (new-server install, with `compose.yaml` and `Dockerfile` at the top), Unraid scripts (`cadence/`, `slskd/`), the Mac card-sync agent (`mac/`) |
| [`docs/`](docs/) | [PROJECT](docs/PROJECT.md), [INSTALL](docs/INSTALL.md), [DEPLOY](docs/DEPLOY.md), [PRODUCTION](docs/PRODUCTION.md), [FALLBACK_SPEC](docs/FALLBACK_SPEC.md), [HOME_ASSISTANT](docs/HOME_ASSISTANT.md), [FIIO](docs/FIIO.md), [HIBY](docs/HIBY.md), [LOCAL_MODEL](docs/LOCAL_MODEL.md) |
| [`site/`](site/) | the docs site (Quartz) and the map |
| [`brand/`](brand/) | the logo (gold, with teal and black alternates) and icons |
| `m1/`, `spikes/` | the library-scan script and early experiments |
| [`DESIGN.md`](DESIGN.md) | the original design document (partly historical) |

## Status

This is a personal project that I actually use, so APIs and the schema can change without notice. The Tidal, OrpheusDL and Soulseek integrations talk to other people's services under their rules, so only use them with accounts and content you're allowed to use. It's provided as-is, with no promise of support.

## License

[MIT](LICENSE). The bundled web fonts are under the SIL Open Font License.
