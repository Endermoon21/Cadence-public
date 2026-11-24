# Handoff: Cadence, for a Claude instance with the code only

Written 2026-11-03, updated 2026-11-04 (branch `handoff-continue`). You have the repository and nothing else: no server, no Tidal, no Soulseek, no card, no
secrets. That is on purpose. Everything below is about what you can do safely from raw code, and what you must
leave for the owner ("the owner") or an instance that has access.

## Read first, in this order

1. `docs/PROJECT.md`: the complete reference (architecture, data model, every command, decisions, known issues).
2. `docs/PRODUCTION.md`: what was deployed, what was checked, what was never verified.
3. `docs/FIIO.md`: the Echo Mini card (what the player needs, what `card build` makes).
4. `docs/ADD_FROM_INDEXERS_PLAN.md`: the next feature, planned only.
5. This file for the state of the branch.

`DESIGN.md` is the original design; its header and Python version (3.12 + tiddl) are out of date.

## Hard rules (the owner's, apply to you too)

- Never print, paste or commit a secret. Configuration is by environment variable names only (`CADENCE_API_KEY`,
  `CADENCE_TIDAL_TOKEN`, `CADENCE_NTFY_*`, and so on). No key, token, password or address of a private host goes in
  code, tests, docs or commit messages.
- Dry run by default for anything that writes outside the ledger. Never add code that downloads, deletes or overwrites
  by default. `fetch --execute`, `upgrade --execute` and `grab --execute` are the owner's go-ahead, never automatic.
- Never delete or overwrite a file the owner put somewhere (library or card). The card helper's whole design is
  built on this.
- Do not push to GitHub, open or merge a PR, or deploy. Leave commits on a local branch and tell the owner.
- Tests use fakes. Nothing in the suite may touch the network, Tidal, a real card, or `/Volumes`.
- `cadence.egg-info/` is tracked and always shows as modified. Never stage it.

## Set up and run the tests

Python 3.11 or newer (the deployed image has 3.12).

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,web]'
python -m pytest -q          # 1,220 tests, around three minutes (6 skip without exFAT / as root)
```

A few tests start a real server on a loopback port, and `tests/test_card_sync_script.py` runs the Mac script under
`/bin/bash` with a fake `/Volumes`, a fake `ssh` and the system `rsync`. If your sandbox forbids binding a local port,
those fail with a permission error; that is the sandbox, not the code. If you have several checkouts, run with
`PYTHONPATH=$PWD` so the editable install does not import another tree.

## Where the code is

- Branch `handoff-continue`, on top of `fix-image-entrypoint` (ca40efd), which is based on `release`
  (d0ff3d1). Local only, not pushed. The bundle `cadence-handoff-continue-<tip>.bundle` holds ca40efd..<tip> (the tip is this file's commit):
  fetch it into a clone that already has ca40efd (`git fetch <bundle> handoff-continue`), or apply the patches in
  `patches/` with `git am` on top of ca40efd.
- GitHub (private): `release` is pushed and PR #1 is open and unmerged. This branch is ahead of it.

What this branch adds on top of `release`, in order:

| Commit | What |
|---|---|
| 4e500e4 | Deploy scripts clear the image's ENTRYPOINT (`--entrypoint ""`); without it the preflight ran `fallback.py`. |
| 8f72b8d | Mac card helper becomes a sync (removes only what Cadence copied and no longer chose). |
| 012905e | Local model default is Qwen3.5 4B with thinking off (`CADENCE_LLM_THINK=1` turns it back on). |
| 081c973 | Web UI album art: `release.cover` (migration 015), `covers sync`, cached `/cover/<id>.jpg`. |
| d7788ee | Web server reads the library for art only when `CADENCE_COVERS_LOCAL=1` (a page view must not wake array disks). |
| 060353c, e1be2a4 | `card seen`: the Mac helper reports the card; the FiiO page shows it. Merge of the other session's branch. |
| (later) | Key form on the locked `/card` page (`POST /card/login`), `card seen --legacy`, helper rewrite for `Music/`, docs. See `git log`. |
| ccd3724 (`handoff-continue` from here) | Card helper: the three open defects, a rsync 3.x exit-23 bug, a stale state fetch and an exFAT report bug, each with a failing-first test. |
| 538b88f | Add from indexers phase 1 on `serve`'s `/add` (fakes only). |
| 9b6d60e | Clearer wording and buttons on the Add, Find files and FiiO card pages (owner: "a new user should infer what everything does"). |
| d1154cb | `serve`'s pages in the web UI's koi-pond look: `serve` hands out `/static/tokens.css` and `/static/fonts/*.woff2` (strict allowlist). |
| 0d7ab93 | `POST/GET /card/build`: build the card copy from `serve` in the background (`CardBuild` in `cli.py`: execute + prune). |
| 216be04 | Plug-in-first card sync (schema v16), below. |
| (review fixes) | Two independent reviews of the commits above, then fixes with a failing-first test each; see "Review fixes" below. |

## State of each area

**Album art.** Built, reviewed, tested, deployed. The ledger holds Tidal cover ids for about 20,000 of 22,900 releases
(the rest need another `covers sync --execute` run, which resumes where it stopped). Images are fetched lazily from
Tidal's image CDN and cached on disk by the web server.

**Card (FiiO Echo Mini).** Picks, budget, `card build` and the `/card` page exist and are tested. The Mac helper
(`deploy/mac/cadence-card-sync.sh`) was rewritten in this stretch so that it:
- copies into `Music/` on the card (`CARD_DEST`), because the owner's card already holds 113 GB of their own music
  in `Music/` and has about 5 GiB free;
- never overwrites a file it did not make, checks free space first, and has a report-only `--migrate` and a deliberate
  `--migrate --execute` that replaces the owner's files at Cadence's paths (each logged) and deletes nothing;
- keeps its own record of what it made (`state-last.json` plus a `state-last.meta` sidecar naming the card and the
  destination).
It went through two independent reviews that found real overwrite and state-bookkeeping bugs; the fixes and a test
for each are in `tests/test_card_sync_script.py`. **It has never run against the real card or the real server.** It
was only run under macOS's openrsync on a laptop, never with Homebrew rsync 3.x, and not on exFAT (case-insensitive
names and Unicode normalisation were reasoned about, not tested on exFAT). Treat it as data-loss-sensitive: add
a failing test before changing any rule.

Card helper defects found by the third review, and what happened to them (2026-11-03, branch `handoff-continue`; each
fix has a test that fails on the old script):
1. Free-space check: fixed. The planning dry run now asks rsync for each file's size (`--out-format='%i %l %n'`), so
   an unlisted file rsync would copy counts and a state entry the source lacks does not. An rsync that rejects that
   option (exit 1) is asked again with `-i` and the check falls back to the state's sizes (logged).
2. Lock: fixed by replacing the lock folder with a kernel `flock` on `lock.flock`, held on fd 9 for the life of the
   script (taken through python3's `fcntl`). The kernel drops it on any exit, so there is no stale lock to take over
   and no pid to be reused. rsync and ssh run with fd 9 closed (an ssh ControlPersist master cannot keep it). A lock
   folder left by an older version is honoured only while its pid is alive *and* its command line names this script.
3. Testing: GNU rsync 3.2.7 is now covered by the whole suite on Linux, and found a real bug (fixed): rsync 3.x exits
   23 in the planning dry run when a folder of yours sits where Cadence needs a file, so a good pass was reported
   failed. An exit 23 whose only complaints are about such folders now counts as complete. A real exFAT volume
   (exfat-fuse on a loop device) runs `tests/test_card_sync_exfat.py` (opt-in, `CADENCE_TEST_EXFAT=<folder>`), which
   found two more: the server state was fetched with `rsync -t` into the previous copy, so a new state of the same
   size and second was skipped (a case-only rename did it; now removed before each fetch, which also affects every
   filesystem), and the legacy list counted Cadence's own file as yours when your folder differs only in case (report
   only; fixed). Non-UTF-8 names are tested on Linux. Still not tested: macOS openrsync with `--out-format` (the
   fallback covers a refusal), `--files-from` with a remote ssh source, Unicode normalisation (Linux exFAT keeps NFC
   and NFD apart), launchd, and the real card.

**Plug-in-first card sync (216be04, the owner's design: "detect the card, list the albums on it, remember what was
last synced, let me select, then sync; straightforward").** On mount the Mac helper reads the `Artist/Album` folders
under `Music/` (files, bytes, whether Cadence made them, from its trusted state) and sends them with
`card plugged` (JSON on stdin; `cadence-job.sh` now passes stdin with `-i` for that command and `card albums`). It then
polls `card wait` (exit 3 = ask again, so the wrapper does not alert) until the FiiO page's **Sync to card** has built
the card copy (`card_session` 'ready'), copies, reports with `card seen` (session 'done'/'failed') and sends the new
list (`card albums`). No answer in `WAIT_MIN` minutes (default 30), an unreachable server, `WAIT_MIN=0`, `REPORT=0`,
`--dry-run` and `--migrate` keep the old copy-at-once pass; removing the card while it waits sends `card gone` and
copies nothing. The page labels every album *on card*, *will be added*, *will be removed* or *yours, stays*, lists
card albums that are not in the library (never touched), and has "Tick what's already on the card". Code:
`cadence/card/session.py`, `cadence/inbox/server.py` (`/card/status`, `/card/sync`, `/card/keep`), `cadence/card/page.py`,
the helper's `wait_for_page`. Tests: `tests/test_card_session.py` and `tests/test_card_sync_wait.py` (the real helper
under bash with a fake ssh that runs the real `cadence card ...` against a test ledger). Never run on the real Mac,
card or server.

**Web UI.** Read-only by design (ledger opened `mode=ro`, no login, no Tidal session). `/add` only searches artists
already in the ledger. Everything that writes or talks to Tidal lives on `cadence serve` (the `inbox/` package),
behind `CADENCE_API_KEY` as a cookie or a Bearer token.

**Fetching.** Never run for real in production. Lossless entitlement of the owner's Tidal account is unconfirmed
(see `docs/PROJECT.md` section 9). The OrpheusDL and Soulseek fallbacks are coded and unit-tested but not set up on
the server (no module and credentials for OrpheusDL, no VPN key for slskd).

**Add from indexers.** `docs/ADD_FROM_INDEXERS_PLAN.md`. Phase 1 (Tidal artist search, add-to-ledger with a catalogue
sync on `serve`'s `/add`, status chips for Soulseek and OrpheusDL, the link from the web UI) is built on branch
`handoff-continue` with fakes (`tests/test_add.py`); see `PROJECT.md` 8.11. Never run against real Tidal. Phases 2-4
are not written.

## Review fixes (2026-11-04, branch `review-fixes`)

Two reviewers read everything after ca40efd; a third attacked the fixes. What changed, all with a test that fails on the
old code unless a comment in the test says it is a regression guard:

- **Mac helper, data safety.** The card's mark is compared to the expected id inside the wait loop and again before the
  prune, the rsync plan and the copy (a card swapped in while it waited, or during the state fetch, was pruned using the
  other card's record). Unreadable free space now refuses the pass instead of skipping the check. In the rsync fallback
  (no `--out-format`) a planned file whose size is not in the state refuses the pass. The helper never creates the volume
  folder itself.
- **Waiting.** ssh stdout only, the answer is the last non-blank line matched whole (`go`, `timeout`, `none`, `stop`, with
  or without `card: `). A failed `card wait` never starts a copy: it retries with growing sleeps (cap 60 s), gives up after
  20 consecutive non-255 failures, and `WAIT_MAX_MIN` (default 180) ends the wait with nothing copied or pruned. A request
  the server gave up on answers `stop`: the helper copies and prunes nothing, and `stop` repeats for that session until the card is plugged in again (a lost reply
cannot turn into a stale copy). Server text never goes into the notification and is sanitised before it reaches the log. Numbers like `WAIT_MIN=08` are decimal.
- **Server.** A `requested` card session is reset to `waiting` at serve start and failed after two hours without build
  progress (the build refreshes it every 30 s); `card gone` also ends a `copying` session; a failed build keeps the wait
  open and its message visible; Sync during an old build says so instead of claiming success; one odd album folder name is
  skipped instead of dropping the whole list (a skipped album is still protected: the helper decides protection from the
  card, not from that list).
- **Add.** A failed connect or thread start ends the job as failed instead of wedging later adds; an artist added earlier
  whose catalogue sync was cut short can be finished (a "Finish adding" button, no duplicate artist); an id-less Tidal
  result is skipped; control and bidi characters are stripped from names; ids above 2**63-1 and huge job numbers are
  refused cleanly; the "other albums" link is URL-encoded.

Still open: the helper's free-space fallback trusts a state size that is smaller than the real file (only for an rsync that
cannot report sizes; macOS's can); exFAT cluster rounding is not counted in the free-space check; the cached Tidal session
on `serve` is never refreshed (a restart fixes it); Homebrew rsync 3.x on the Mac, launchd and the real card are still
untested.

## What you cannot verify, so do not claim

- Anything involving real Tidal, slskd, OrpheusDL, ntfy, Home Assistant, Jellyfin, Navidrome or Music Assistant.
- The Approve and Reject buttons from a phone.
- The plug-in-first flow end to end: `card plugged` through the real `cadence-job.sh` and `docker run -i`, a 30-minute
  ssh polling loop under launchd, the page on a phone while the Mac waits, and how long `Sync to card`'s build takes on
  the real library (the first build transcodes every hi-res album).
- The card helper on macOS with launchd, Homebrew rsync, or the real exFAT card, and the player itself (`docs/FIIO.md`
  lists its open questions).
- That the web UI's "Tidal gate COOLING" badge agrees with `gate-status` (the owner saw the badge say cooling while
  the command said open; the cause was not found).

When you finish something, say which of these you could not check.

## Deploying (for whoever has access, not you)

Use `deploy/deploy.sh` (`docs/DEPLOY.md`). The notes below are the reasoning it encodes.

- Deploy the server code before the Mac helper: the helper's report now sends `card seen --legacy`, and the new helper
  calls `card plugged` / `wait` / `albums` / `gone`, which need schema v16 (`run-cadence-serve.sh --apply` backs up and
  migrates) and the new `deploy/cadence/cadence-job.sh` (stdin for `card plugged`). An old server only makes the
  helper log the failure and copy at once, as before.
- `serve` now builds the card copy (Sync to card), so its container needs `CADENCE_LIBRARY` (read-only is enough),
  `CADENCE_CARD_DIR` (the folder the Mac's `CARD_SRC` points at) and ffmpeg.
- Do not copy whole files from an older checkout over a deployed tree. Another Claude session once overwrote
  `cli.py`, `web/data.py`, `web/templates/fiio.html` and `docs/PRODUCTION.md` on the server and removed a newly added
  command. This branch already contains that session's work (merge e1be2a4); a deploy from this branch is complete.
- Deploy shape: a `git archive` tarball with a sha256, a backup of the old code, then
  `deploy/cadence/run-cadence-serve.sh` (checks only) and `--apply` (backs up and migrates the ledger, restarts
  `serve`). All Cadence `docker run` commands need `--entrypoint ""` because the image has its own ENTRYPOINT.
- Run new CLI commands with a plain `docker run` first, not through `deploy/cadence/cadence-job.sh`: the wrapper
  records any non-zero exit as a failed job and sends a phone alert.

## Suggested order of work

1. Read `git log` and the diff of the card helper; run the whole suite; fix anything red.
2. If you have time for the helper: more adversarial tests (exFAT-like case folding, an interrupted copy, a source that
   changes during a pass). Do not loosen a safety rule to make a test pass.
3. Build phase 1 of the Add plan with fakes, as the plan describes, behind the existing key check.
4. Keep `docs/PROJECT.md` current (it is the single reference); add a line to its decisions log for anything
   you decide.

## Things that tripped earlier work

- Tidal bans on bursts: every Tidal call goes through the gate (`gate/bucket.py`). Do not add a call that bypasses it.
- `sources/tidal.py` is the only module that may import `tidalapi`.
- Folder layout is `Artist/Album/NN - Title.ext`; the card scripts depend on it. Do not change it.
- The web server must stay read-only and must not read the library by default.
- `release.cover` ids are validated as UUIDs and the image URL is built from the id alone; do not build a URL from
  any other field.
- One test is timing-sensitive: `tests/test_assist_more.py::test_the_models_opening_is_kept_only_when_its_numbers_are_facts`
  failed once in about five full runs and passes alone every time (the digest looks at event timestamps stored with
  one-second resolution). Re-run it on its own before suspecting your change; fixing the flake properly means freezing
  the clock in that test.
