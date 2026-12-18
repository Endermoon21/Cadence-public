# Deploying Cadence to Unraid

> Setting up a **new** server (any Linux host with Docker)? Use `deploy/install.sh`: see [INSTALL.md](INSTALL.md). This page is
> about releasing new code to the existing Unraid install.

One command, from a checkout on the Mac (or any machine that can `ssh` to Unraid (set `CADENCE_DEPLOY_HOST`, e.g. `root@192.168.1.10`, or put it in `~/.config/cadence-deploy/config`) without a prompt):

```sh
deploy/deploy.sh            # checks only: builds the release from origin/main, copies it over, runs every check, changes nothing live
deploy/deploy.sh --apply    # the same, then backs up, swaps the code, migrates, restarts, verifies
deploy/deploy.sh --status   # what is live, the containers, the last releases
deploy/deploy.sh --rollback             # put the previous code back
deploy/deploy.sh --rollback --with-db   # ...and the ledger as it was before that release
```

`origin/main` is the source of truth: what runs on Unraid is a commit of it (the commit id is in
`/mnt/cache/appdata/cadence/VERSION`). `--ref REF` deploys another branch, tag or sha. Only committed, tracked files go
to the server; `data/`, `secrets/`, `*.env`, logs and anything else there that is not in git are never touched.

## What `--apply` does

1. **Builds the release**: `git archive` of the commit, with its sha256, copied to `$APPDATA/.deploy/` and checked there.
2. **Runs the checks on Unraid** (the release's own `deploy/cadence/apply-release.sh`, so the checks are always the new ones).
   Any failure stops before anything is touched. See the table below.
3. **Stops** `cadence-serve` and `cadence-web` (a few seconds of downtime).
4. **Backs up** the ledger (SQLite online backup, integrity-checked, schema version verified) and every code file the
   release will overwrite or remove, into `.deploy/releases/<time>-<sha>/` (the newest 5 are kept).
5. **Copies the release over the code** and verifies every file against the release's checksums.
6. **Migrates and starts serve** with `deploy/cadence/run-cadence-serve.sh --apply` (which also takes its own
   `cadence.db.bak-v<old>-<time>` copy), then restarts `cadence-web`.
7. **Verifies**: both containers answer, the ledger is at the release's newest migration.
8. If anything after step 3 fails, it **puts everything back by itself**: old code, the ledger from the backup, and
   restarts the old containers. The ledger the failed release produced is kept as `ledger-before-restore.db` in the
   release folder. Nothing is half-applied.

## The checks, and what to do when one stops you

| It says | Meaning | What to do |
|---|---|---|
| `first deploy: nothing records what is on Unraid` | There is no record yet of what the server's code is, so edits made on the server could not be told apart | Once only: `deploy/deploy.sh --baseline origin/unraid-live-snapshot-2026-11-24 --apply`. The baseline is the git ref whose files are on Unraid now. |
| `the release is OLDER than the ledger` | The ledger has a schema version the release has no migration for (e.g. deploying `release` when the ledger is at v21) | Deploy a newer release. Never run old code on a newer ledger. |
| `a migration changed or was renumbered after it ran` | A migration number that is already applied is a different file in the release (two different `015`s) | Renumber the new migration to the next free number; never edit or renumber a migration that has been deployed. |
| `the server's code was changed outside a release` | Files on Unraid differ from the last release (an edit by hand, or an old file copied over) | Read the listed files. Commit what should stay, then deploy; or `--force-drift` to overwrite them (they are backed up in `prev-code.tgz`). |
| `something is downloading` | A fetch container runs, or serve has queued/running downloads | Wait, or `--force-busy` (serve queues unfinished grabs again on start). |
| `the release does not run in ytdlp-fallback:local` | The release does not import in the image (a missing dependency, a syntax error) | Fix the code; the traceback is printed. |
| secrets, ledger, disk | `cadence.env`/`web.env` not chmod 600, ledger missing or failing `integrity_check`, not enough free space | Fix on Unraid. |

## Adding a migration

Migrations are `cadence/ledger/migrations/NNN_name.sql`, applied in order, once. Before numbering a new one, look at
`origin/main` for the highest number and use the next. Once a migration is merged it is never edited or renumbered
(the check above refuses it). Tests ask `db.head()` for the newest number, so there is no number to bump in them.

## Rolling back

* **Automatic**: during `--apply`, see step 8.
* **Later**: `deploy/deploy.sh --rollback` puts the previous release's code back and restarts. The ledger stays as it
  is: a migration only adds things, so the old code normally reads a newer ledger. If the old code will not start on it,
  `--rollback --with-db` restores the ledger from before the release; that loses every change made to the ledger since
  (new follows, picks, job rows).
* **By hand** (the script itself is broken): in `.deploy/releases/<newest>/` are `prev-code.tgz` (untar it over
  `/mnt/cache/appdata/cadence`), `added.list` (delete those files), `cadence.db` (the ledger before the release; stop
  everything, remove `data/cadence.db-wal` and `-shm`, copy it over `data/cadence.db`), and `old.manifest`. Then
  `deploy/cadence/run-cadence-serve.sh --apply` and `docker restart cadence-web`.

## What is on the server

```
/mnt/cache/appdata/cadence/
  VERSION                 the git commit that is live
  cadence/ deploy/ docs/ tests/ ...   the release's files (the containers run this folder, mounted at /app)
  .deploy/
    current-release       name of the live release folder
    current.manifest      sha256 of every file the live release put there (the drift check compares against it)
    history.log           one line per applied release
    releases/<time>-<sha>/   meta, cadence.db (ledger backup), prev-code.tgz, old/new.manifest, added/removed.list
  data/cadence.db         the ledger (never in a release)
  cadence.env, web.env, secrets/   never in a release
```

## What this does not deploy

* `deploy/mac/*` (the card sync helper): run on the Mac, copy by hand (`docs/PRODUCTION.md`, "Card copy on the Mac").
* `deploy/slskd/run-slskd.sh`: the Soulseek/VPN containers; run it by hand after changing it.
* Cron entries and Unraid User Scripts.
* Changes to `cadence.env` / `web.env` (secrets are never in git).

## Needs on Unraid

`sqlite3`, `flock`, `tar`, `sha256sum`, `docker`, and the image `ytdlp-fallback:local`; an ssh key that works without a
prompt. Nothing else is installed.

## Tests

`tests/test_deploy_release.py` runs the real scripts under bash against a fake Unraid (a temp appdata, a real SQLite
ledger, a fake `docker` and `ssh`): checks change nothing, apply migrates and swaps, a release that is older than the
ledger / renumbers a migration / disagrees with hand edits / meets a running download is refused, a release that does not
come up healthy rolls itself back, manual rollback with and without the ledger.
