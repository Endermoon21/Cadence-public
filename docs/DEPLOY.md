# Deploying Cadence to Unraid

> Setting up a **new** server (any Linux host with Docker)? You want `deploy/install.sh`: see [INSTALL.md](INSTALL.md). This page is
> about getting new code onto the Unraid install you already have.

It's one command, run from a checkout on the Mac. Any machine works as long as it can `ssh` to Unraid without a prompt (set `CADENCE_DEPLOY_HOST`, e.g. `root@192.168.1.10`, or put it in `~/.config/cadence-deploy/config`):

```sh
deploy/deploy.sh            # checks only: builds the release from origin/main, copies it over, runs every check, changes nothing live
deploy/deploy.sh --apply    # the same, then backs up, swaps the code, migrates, restarts, verifies
deploy/deploy.sh --status   # what is live, the containers, the last releases
deploy/deploy.sh --rollback             # put the previous code back
deploy/deploy.sh --rollback --with-db   # ...and the ledger as it was before that release
```

`origin/main` is the source of truth. What runs on Unraid is always a commit from it, and you can read which one in
`/mnt/cache/appdata/cadence/VERSION`. `--ref REF` deploys another branch, tag or sha. Only committed, tracked files go
to the server. `data/`, `secrets/`, `*.env`, logs and anything else there that isn't in git are never touched.

## What `--apply` does

1. **Builds the release**: a `git archive` of the commit with its sha256, copied to `$APPDATA/.deploy/` and checked there.
2. **Runs the checks on Unraid**, using the release's own `deploy/cadence/apply-release.sh`, so you always get the new
   checks. If one fails, it stops before touching anything. The table below lists them.
3. **Stops** `cadence-serve` and `cadence-web`, so you get a few seconds of downtime.
4. **Backs up** the ledger (SQLite online backup, integrity-checked, schema version verified) and every code file the
   release is about to overwrite or remove, into `.deploy/releases/<time>-<sha>/` (the newest 5 are kept).
5. **Copies the release over the code** and checks every file against the release's checksums.
6. **Migrates and starts serve** with `deploy/cadence/run-cadence-serve.sh --apply` (which also takes its own
   `cadence.db.bak-v<old>-<time>` copy), then restarts `cadence-web`.
7. **Verifies** that both containers answer and the ledger is at the release's newest migration.
8. If anything after step 3 fails, it **puts everything back by itself**: the old code, the ledger from the backup, and
   the old containers. The ledger the failed release made is kept as `ledger-before-restore.db` in the release folder.
   You're never left half-applied.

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

Migrations are `cadence/ledger/migrations/NNN_name.sql`, applied in order, once. Before you number a new one, look at
`origin/main` for the highest number and use the next. Once a migration is merged you never edit or renumber it (the
check above refuses it). Tests ask `db.head()` for the newest number, so there's no number to bump in them.

## Rolling back

* **Automatic**: during `--apply`, see step 8.
* **Later**: `deploy/deploy.sh --rollback` puts the previous release's code back and restarts. The ledger stays as it
  is, because a migration only adds things, so the old code can normally read a newer ledger. If the old code won't start
  on it, `--rollback --with-db` restores the ledger from before the release. The catch is that you lose every change made
  to the ledger since (new follows, picks, job rows).
* **By hand** (if the script itself is broken): look in `.deploy/releases/<newest>/`. You'll find `prev-code.tgz` (untar
  it over `/mnt/cache/appdata/cadence`), `added.list` (delete those files), `cadence.db` (the ledger before the release;
  stop everything, remove `data/cadence.db-wal` and `-shm`, copy it over `data/cadence.db`) and `old.manifest`. Then run
  `deploy/cadence/run-cadence-serve.sh --apply` and `docker restart cadence-web`.

## Deploying without the Mac

You don't have to run `deploy.sh` yourself. Unraid can watch GitHub and deploy on its own. It's the same
`apply-release.sh` doing the work, so you get the same checks, the same backup and the same automatic rollback. Only
the "fetch the release and call it" part moves from the Mac to Unraid.

**How it knows a commit is safe.** When the tests pass on `main`, a CI job (`mark-green` in `.github/workflows/ci.yml`)
moves a branch called `green` to that commit. Unraid only ever follows `green`, so it never sees a commit whose tests
failed, and it doesn't need to ask GitHub anything. It just runs `git fetch`.

In this public copy the `mark-green` job is not included, so there is no `green` branch. To use the auto-updater, add
that job back (or point the updater at `main`) in your own fork.

Every 5 minutes it does this (`deploy/cadence/auto-update.sh`):

1. Fetches `main` and `green` from GitHub over ssh, with a read-only deploy key. If `green` is what's already live, it
   stops.
2. Checks that the live commit is in `green`'s history. If it isn't, someone deployed another branch by hand, and it
   won't overwrite that. It messages you instead.
3. Hands the commit to `apply-release.sh --auto --apply`.
4. If `main` has been ahead of `green` for 45 minutes, the tests didn't pass. It tells you once and does nothing.

### What it deploys by itself, and what it holds for you

It only ships by itself when that's safe with nobody watching.

| The release... | What happens |
|---|---|
| changes code under `cadence/` and nothing risky | deployed, and you get a ntfy message |
| has a database migration | **held**: you get a message and nothing is touched |
| changes `Dockerfile`, `pyproject.toml` or `deploy/cadence/` | **held**: that's the machinery itself (or a new dependency) |
| changes only docs, tests or the Mac scripts | nothing to deploy, so nothing restarts |
| arrives while a download is running, or another deploy has the lock | waits, and tries again 5 minutes later |
| fails a check, or doesn't come up healthy | rolled back (code and ledger), you get a message, and it isn't tried again until there's a newer green commit |

When something is held, look at what changed. Then you can say yes in either of two ways:

```sh
/mnt/cache/appdata/cadence/deploy/cadence/auto-update.sh --approve    # on Unraid
deploy/deploy.sh --apply                                              # from a checkout, like before
```

Either one runs the full deploy with the backup, and once it's live the held release drops off the waiting list.

### The switches

```sh
auto-update.sh --status     # what's live, paused or not, what's waiting for you
auto-update.sh --pause      # stop deploying (do this before you deploy by hand and don't want it to jump in)
auto-update.sh --resume
auto-update.sh --check      # one pass that only runs the checks: changes nothing, sends nothing
auto-update.sh --retry      # forget that the newest green commit was rejected and try it again
```

A manual `deploy.sh --rollback` pauses it by itself. Otherwise it would see `green` is ahead of what you just rolled
back to, and put the bad release straight back. Run `--resume` when you're ready.

### Setting it up (once)

1. **Get the script onto Unraid.** The updater ships inside a release, so the first time (and only the first time) you
   deploy the ordinary way: `deploy/deploy.sh --apply` from a checkout. The `green` branch appears the first time CI
   passes on `main` after this is merged.
2. **Make a deploy key on Unraid:**
   ```sh
   ssh-keygen -t ed25519 -N "" -C "cadence-unraid-deploy" -f /mnt/cache/appdata/cadence/secrets/deploy_key
   chmod 600 /mnt/cache/appdata/cadence/secrets/deploy_key
   cat /mnt/cache/appdata/cadence/secrets/deploy_key.pub
   ```
3. **Add the public key on GitHub:** the repo's Settings, Deploy keys, Add deploy key. Paste the `.pub` line and leave
   **Allow write access unticked**. That key can read this one repo and do nothing else. It isn't tied to your account
   and it doesn't expire.
4. **Try it by hand:** `auto-update.sh --check`. It should say "up to date", or tell you what it would do. The first run
   pulls the `alpine/git` image (about 40 MB) and asks ssh to trust github.com's key.
5. **Schedule it.** In User Scripts, add `/mnt/cache/appdata/cadence/deploy/cadence/auto-update.sh` with the custom
   schedule `*/5 * * * *`.

You can change things in `/mnt/cache/appdata/cadence/deploy.env` (all optional): `CADENCE_DEPLOY_REMOTE` (the repo's ssh
address), `CADENCE_DEPLOY_KEY` (where the key is), `CADENCE_DEPLOY_RED_AFTER_MIN` (45) and `CADENCE_GIT_IMAGE`
(`alpine/git`).

The messages go to the ntfy topic already in `cadence.env`. If there's no topic, it still works, you just have to look
at the User Scripts log. Its own state lives in `.deploy/auto/` (`repo.git`, `paused`, `awaiting`, `rejected`,
`last-run.log`).

### What it can't do

* It won't deploy a migration without you. That's on purpose. A migration is the one thing a rollback can't fully undo
  if a lot happens before you notice.
* It can't deploy while GitHub is down. The log tells you, and the live code keeps running.
* It doesn't touch the Mac scripts, `slskd` or `cadence.env`, just like `deploy.sh`.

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
  .deploy/auto/           the automatic updater's state (paused, awaiting, rejected, last-run.log)
  data/cadence.db         the ledger (never in a release)
  cadence.env, web.env, deploy.env, secrets/   never in a release (the deploy key is in secrets/)
```

## What this does not deploy

* `deploy/mac/*` (the card sync helper): it runs on the Mac, so copy it by hand (`docs/PRODUCTION.md`, "Card copy on the
  Mac").
* `deploy/slskd/run-slskd.sh`: the Soulseek/VPN containers. If you change it, run it by hand.
* Cron entries and Unraid User Scripts (the `auto-update.sh` schedule is one: see "Deploying without the Mac").
* Changes to `cadence.env` / `web.env` (secrets are never in git).

## Needs on Unraid

You need `sqlite3`, `flock`, `tar`, `sha256sum`, `docker`, the image `ytdlp-fallback:local`, and an ssh key that works
without a prompt. Nothing else gets installed.

## Tests

`tests/test_auto_update.py` runs `auto-update.sh` the same way, against a fake GitHub (a bare git repo with `main` and
`green` branches) and a fake ntfy. Here's what it proves:

- a migration is held, and `--approve` ships it
- a code-only commit goes out by itself
- a commit that isn't green is never deployed
- a live commit that isn't in `green` is left alone
- a busy server waits
- a broken release is rolled back and not retried
- a docs-only commit does nothing
- a manual rollback pauses it

`tests/test_deploy_release.py` runs the real scripts under bash against a fake Unraid (a temp appdata, a real SQLite
ledger, a fake `docker` and `ssh`). It checks that the checks change nothing and that apply migrates and swaps. It also
checks what gets refused: a release that's older than the ledger, renumbers a migration, disagrees with hand edits or
meets a running download. Last off, a release that doesn't come up healthy rolls itself back, and manual rollback works
with and without the ledger.
