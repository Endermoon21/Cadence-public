# Installing Cadence on a new server

All you need is a Linux machine with Docker (Engine 23+ with the `compose` plugin). You don't have to put anything else
on it. Python, ffmpeg and every dependency live in the image.

```sh
git clone https://github.com/Endermoon21/cadence && cd cadence
deploy/install.sh --library /mnt/music --tidal-token ~/token.json
```

That one command does the whole setup. It checks Docker, creates the folders, writes a private `.env` with a fresh API
key, builds the image, creates (or migrates) the ledger and starts three containers:

| Service | What it is | Port |
|---|---|---|
| `serve` | request API, ntfy Approve/Reject buttons, downloads, the card page | 8765 |
| `web` | the koi-pond web UI (reads the library read-only) | 8484 |
| `jobs` | backup (03:15), library scan (03:45), release watcher (06:00), digest (08:00), health alerts (every 15 min); the same jobs `deploy/cadence/cadence-job.sh` runs from Unraid |  |

You can run it again whenever you want. A second run keeps your `.env`, secrets, ledger and library, rebuilds the image
from whatever you have checked out and restarts what changed. **That's also how you update:**
`git pull && deploy/install.sh`.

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

**The web UI has no login.** So by default it only listens on `127.0.0.1`. If you want it on your phone, bind to a LAN or
Tailscale address (`--bind tailscale`). Never a public one. The catch with Tailscale is that the address only exists once
Tailscale is up, so after a reboot, if Docker started first, run `docker compose up -d` again.

## What goes where

```
cadence/                  this checkout: compose.yaml, Dockerfile, .env (chmod 600, never committed)
ROOT/data/                the ledger cadence.db, backups/ (newest 14), covers/
ROOT/secrets/             token.json (the Tidal session), and the Soulseek/VPN files if enabled
ROOT/staging, trash/, podcasts/, music-dsd/
LIBRARY                   your music (mounted at /library; read-only for web and jobs)
```

Everything the containers use is a plain folder. So if you copy `ROOT` and your library, you have a complete backup.

`.env` holds the API key and your optional settings (ntfy, Music Assistant, Jellyfin, Navidrome, Home Assistant, local
LLM). The commented lines show you the names, and `.env.example` and `docs/PROJECT.md` section 10 explain them. After a
change, `docker compose up -d` applies it. Don't set `CADENCE_DB`, `CADENCE_LIBRARY` and friends in there, because
`compose.yaml` already fixes the paths inside the containers.

## The Tidal session

Cadence reads a `tidal-dl-ng` login file. Log in with `tidal-dl-ng` once, on any machine, and give the `token.json` you
get to `--tidal-token` (or drop it in `ROOT/secrets/token.json`). Without it the web UI and the ledger still work, but
catalogue sync and Tidal downloads don't. The file is a secret. It's never read into `.env` and never logged.

## Bringing in your music

`docker compose exec serve python -m cadence scan --execute` records the files that are already in your library. Leave off
`--execute` and it's a dry run. The nightly job keeps doing it after that. Then run `sync-catalog`, `link --rematch` and
`report`, like in the README. Every command looks like `docker compose exec serve python -m cadence ...`, and `fetch` and
friends are dry runs until you add `--execute`.

## Moving from another server (for example the Unraid box)

1. On the old server, take a clean copy of the ledger: `cadence backup` (it writes `data/backups/cadence-<time>.db`).
2. Put your music on the new server. Inside the containers the library is always `/library`, so the paths in the ledger
   still work whatever you call the folder on the host.
3. `deploy/install.sh --library /mnt/music --ledger cadence-<time>.db --tidal-token token.json`.

On first start the ledger is migrated to the current schema, after a backup is saved beside it. And if a server already
has a ledger, `--ledger` never overwrites it.

## Soulseek fallback (optional)

`--with-soulseek` adds `gluetun` (WireGuard) and `slskd`. slskd borrows gluetun's network, so every Soulseek packet goes
out through the VPN and nothing else can. If the tunnel drops, slskd has no network at all. You need two accounts. First,
a WireGuard VPN (Mullvad by default; `VPN_SERVICE_PROVIDER` and `VPN_SERVER_COUNTRIES` in `.env` change that, and the
gluetun wiki covers other providers). Second, a Soulseek account. For the first run, give the details in the shell:

```sh
WIREGUARD_PRIVATE_KEY=... WIREGUARD_ADDRESSES=10.x.x.x/32 \
SLSKD_SLSK_USERNAME=... SLSKD_SLSK_PASSWORD=... \
deploy/install.sh --with-soulseek
```

Or fill them in `ROOT/secrets/gluetun.env` and `slskd.env` and run the command again. Those two files are created for you
with generated API keys and a generated slskd web password. Until all four values are set, Soulseek is configured but not
started, and the command tells you. You can check with `docker compose exec serve python -m cadence fallbacks`, and
slskd's web UI is on port 5030.

This is the compose version of `deploy/slskd/run-slskd.sh`, with the same catches. There's no port forwarding with
Mullvad, and a wrong Soulseek password looks healthy but never logs in.

## Day to day

```sh
docker compose ps                       # state and health
docker compose logs -f --tail 50 serve  # or web, jobs
docker compose restart serve
docker compose down                     # stop everything; data stays
```

After a reboot the containers come back by themselves (`restart: unless-stopped`).

## Troubleshooting

* *cannot talk to the Docker daemon*: start Docker, add yourself to the `docker` group, or use `sudo`.
* *not healthy after 2 minutes*: look at `docker compose logs --tail 50 serve web`.
* *`serve: set CADENCE_API_KEY`*: either `.env` is missing or its key is under 24 characters. Delete the line and run
  `deploy/install.sh` to get a new one. The catch is that anything using the old key has to be updated.
* *placing files fails*: `CADENCE_UID` has to be able to write to the library and staging folders, and they have to allow
  hard links (some network mounts don't). A fetch checks hard links before it contacts Tidal, and tells you.
* The Unraid scripts (`deploy/deploy.sh`, `docs/DEPLOY.md`) haven't changed and still deploy the Unraid server. This
  install path doesn't touch them, and they don't need it.
