# Installing Cadence on a new server

Any Linux machine with Docker (Engine 23+ with the `compose` plugin) is enough. Nothing else is installed on the host:
Python, ffmpeg and every dependency live in the image.

```sh
git clone https://github.com/Endermoon21/cadence && cd cadence
deploy/install.sh --library /mnt/music --tidal-token ~/token.json
```

That one command checks Docker, creates the folders, writes a private `.env` with a fresh API key, builds the image,
creates (or migrates) the ledger and starts three containers:

| Service | What it is | Port |
|---|---|---|
| `serve` | request API, ntfy Approve/Reject buttons, downloads, the card page | 8765 |
| `web` | the koi-pond web UI (reads the library read-only) | 8484 |
| `jobs` | backup (03:15), library scan (03:45), release watcher (06:00), digest (08:00), health alerts (every 15 min); the same jobs `deploy/cadence/cadence-job.sh` runs from Unraid |  |

It is safe to run again. A second run keeps your `.env`, secrets, ledger and library, rebuilds the image from the current
checkout and restarts what changed. **That is also how you update:** `git pull && deploy/install.sh`.

## Options

```
--root DIR           where Cadence keeps its state (default ~/cadence-data)
--library DIR        your lossless music folder (default ROOT/music); must exist and allow hard links
--staging DIR        where downloads land first (default ROOT/staging); best on the same disk as the library
--bind ADDR          local (default, 127.0.0.1) | lan (0.0.0.0) | tailscale | an IPv4 address
--tidal-token FILE   a tidal-dl-ng token.json, copied to ROOT/secrets/token.json
--ledger FILE        start from an existing ledger (see "Moving from another server")
--with-soulseek      also run slskd behind a VPN kill switch (see below)
--uid N --gid N      run the containers as this user (default: you)
--tz ZONE            time zone of the scheduled jobs (default UTC)
--no-build           use the cadence:local image as it is; --no-start: stop before starting
```

**The web UI has no login.** The default binds to `127.0.0.1` only. For a phone, bind to a LAN or Tailscale address
(`--bind tailscale`); never to a public one. A Tailscale address only exists once Tailscale is up, so after a reboot
run `docker compose up -d` again if Docker started first.

## What goes where

```
cadence/                  this checkout: compose.yaml, Dockerfile, .env (chmod 600, never committed)
ROOT/data/                the ledger cadence.db, backups/ (newest 14), covers/
ROOT/secrets/             token.json (the Tidal session), and the Soulseek/VPN files if enabled
ROOT/staging, trash/, podcasts/, music-dsd/
LIBRARY                   your music (mounted at /library; read-only for web and jobs)
```

Everything the containers use is a plain folder, so a copy of `ROOT` plus your library is a complete backup.
`.env` holds the API key and your optional settings (ntfy, Music Assistant, Jellyfin, Navidrome, Home Assistant,
local LLM; the commented lines show the names, `.env.example` and `docs/PROJECT.md` section 10 describe them).
`docker compose up -d` applies a change to it. Do not set `CADENCE_DB`, `CADENCE_LIBRARY` and friends there:
`compose.yaml` fixes the paths inside the containers.

## The Tidal session

Cadence reads a `tidal-dl-ng` login file. Log in with `tidal-dl-ng` once on any machine and give the resulting
`token.json` to `--tidal-token` (or drop it in `ROOT/secrets/token.json`). Without it the web UI and the ledger work,
but catalogue sync and Tidal downloads do not. The file is a secret: it is never read into `.env`, never logged.

## Bringing in your music

`docker compose exec serve python -m cadence scan --execute` records the files already in the library (dry run without
`--execute`); the nightly job keeps doing it. Then `sync-catalog`, `link --rematch` and `report` as in the README.
Every command is `docker compose exec serve python -m cadence ...`; `fetch` and friends are dry runs until `--execute`.

## Moving from another server (for example the Unraid box)

1. On the old server, take a consistent copy of the ledger: `cadence backup` (it writes `data/backups/cadence-<time>.db`).
2. Put your music on the new server. Inside the containers the library is always `/library`, so the paths in the ledger
   stay valid whatever the host folder is called.
3. `deploy/install.sh --library /mnt/music --ledger cadence-<time>.db --tidal-token token.json`.

The ledger is migrated to the current schema on first start, after a backup beside it. A server that already has a
ledger is never overwritten by `--ledger`.

## Soulseek fallback (optional)

`--with-soulseek` adds `gluetun` (WireGuard) and `slskd`. slskd shares gluetun's network, so every Soulseek packet leaves
through the VPN and nothing else can: if the tunnel drops, slskd has no network at all. You need a WireGuard VPN account
(Mullvad by default; `VPN_SERVICE_PROVIDER` and `VPN_SERVER_COUNTRIES` in `.env` change that, see the gluetun wiki for
other providers) and a Soulseek account. Give the details in the shell for the first run:

```sh
WIREGUARD_PRIVATE_KEY=... WIREGUARD_ADDRESSES=10.x.x.x/32 \
SLSKD_SLSK_USERNAME=... SLSKD_SLSK_PASSWORD=... \
deploy/install.sh --with-soulseek
```

or fill them in `ROOT/secrets/gluetun.env` and `slskd.env` (created with generated API keys and a generated slskd web
password) and run the command again. Until all four are set, Soulseek is configured but not started, and the command
says so. Check with `docker compose exec serve python -m cadence fallbacks`; slskd's web UI is on port 5030.
This is the compose version of `deploy/slskd/run-slskd.sh`, and the same caveats hold (no port forwarding with Mullvad;
a wrong Soulseek password looks healthy but never logs in).

## Day to day

```sh
docker compose ps                       # state and health
docker compose logs -f --tail 50 serve  # or web, jobs
docker compose restart serve
docker compose down                     # stop everything; data stays
```

Containers restart by themselves after a reboot (`restart: unless-stopped`).

## Troubleshooting

* *cannot talk to the Docker daemon*: start Docker, or add yourself to the `docker` group, or use `sudo`.
* *not healthy after 2 minutes*: `docker compose logs --tail 50 serve web`.
* *`serve: set CADENCE_API_KEY`*: `.env` is missing or its key is under 24 characters; delete the line and run
  `deploy/install.sh` to get a new one (clients that used the old key must be updated).
* *placing files fails*: the library and staging folders must be writable by `CADENCE_UID` and allow hard links
  (not some network mounts); a fetch checks hard links before it contacts Tidal and says so.
* The Unraid scripts (`deploy/deploy.sh`, `docs/DEPLOY.md`) are unchanged and still deploy the Unraid server. This
  install path does not touch them, and they do not need it.
