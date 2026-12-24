#!/bin/bash
# Deploy Cadence from git by itself, with no Mac involved. Runs ON UNRAID every few minutes (User Scripts, custom
# schedule `*/5 * * * *`). It does the same thing deploy.sh does, only the other way round: instead of a machine pushing
# the release in, Unraid asks GitHub whether `main` has moved, and if it has and the tests passed, pulls it.
#
#   auto-update.sh             one pass (what the schedule runs)
#   auto-update.sh --check     the same, but only the checks: nothing is changed, recorded or sent
#   auto-update.sh --status    what is live, whether it is paused, what is waiting for you
#   auto-update.sh --approve [SHA]   deploy the release that is waiting for your OK (default: the one it told you about)
#   auto-update.sh --retry     forget that the newest main commit was rejected, so the next pass tries it again
#   auto-update.sh --pause | --resume
#
# What one pass does:
#   1 stops if paused;
#   2 fetches `main` and `green` from GitHub (git over ssh, with a read-only deploy key, run in a throw-away git
#     container). `green` is a branch the CI workflow moves to a commit only after its tests passed, so this script
#     never sees an untested commit; if `green` is already what is live, it stops;
#   3 stops unless the live commit is in green's history (someone deployed another branch by hand: it will not
#     overwrite that, it tells you);
#   4 hands that commit to apply-release.sh --auto --apply, which runs every check, and then the usual backup, swap,
#     migrate, health wait and automatic rollback. It deploys by itself only a release that is safe to ship
#     unattended. It holds, and messages you, when the release
#       - has a database migration, or
#       - changes Dockerfile, pyproject.toml or deploy/cadence/ (the machinery itself);
#     it waits when a download is running or another deploy holds the lock, and does nothing for a release that
#     changes no code that runs on Unraid (docs, tests, the Mac scripts);
#   5 a release that fails its checks, or fails to come up (and is rolled back), is remembered and not retried;
#     the next green commit gets a fresh try;
#   6 if main has been ahead of green for 45 minutes, the tests did not pass: it tells you once.
# A manual `deploy.sh --rollback` pauses it, so it cannot put back what you just took out: `--resume` when you are ready.
#
# Setup, once (docs/DEPLOY.md, "Deploying without the Mac"):
#   1 ssh-keygen -t ed25519 -N "" -f $APPDATA/secrets/deploy_key      (chmod 600), then paste deploy_key.pub into the
#     repository's Settings > Deploy keys, WITHOUT "Allow write access". That key can read this one repository, and
#     do nothing else.
#   2 optional $APPDATA/deploy.env:  CADENCE_DEPLOY_REMOTE=git@github.com:Endermoon21/cadence.git (the default)
#                                    CADENCE_DEPLOY_KEY=$APPDATA/secrets/deploy_key              (the default)
#                                    CADENCE_DEPLOY_RED_AFTER_MIN=45   CADENCE_GIT_IMAGE=alpine/git
#   Messages go to the ntfy topic in cadence.env (CADENCE_NTFY_URL, CADENCE_NTFY_TOPIC), when it has one.
#   State is in $APPDATA/.deploy/auto/: repo.git (a copy of the history), paused, seen, awaiting, rejected, notified,
#   known_hosts, last-run.log.
#
# The whole body is one function, so that a release that overwrites this very file while it runs cannot confuse bash.
set -uo pipefail

main() {
APPDATA=${CADENCE_APPDATA:-/mnt/cache/appdata/cadence}
IMAGE=${CADENCE_IMAGE:-ytdlp-fallback:local}
STATE=$APPDATA/.deploy
AUTO=$STATE/auto
CONF=$APPDATA/deploy.env

MODE=tick DRY=0 APPROVE_SHA=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) DRY=1 ;;
    --status) MODE=status ;;
    --approve) MODE=approve; case "${2:-}" in ""|--*) ;; *) APPROVE_SHA=$2; shift ;; esac ;;
    --retry) MODE=retry ;;
    --pause) MODE=pause ;;
    --resume) MODE=resume ;;
    -h|--help) sed -n '2,/^# The whole body/p' "$0" | sed '$d' | cut -c3-; return 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; return 2 ;;
  esac
  shift
done

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
conf() { sed -n "s/^$1=//p" "$CONF" 2>/dev/null | tail -1; }
envv() { sed -n "s/^$1=//p" "$APPDATA/cadence.env" 2>/dev/null | tail -1; }
live_sha() { cat "$APPDATA/VERSION" 2>/dev/null || true; }
short() { echo "${1:0:7}"; }
in_list() { [ -f "$AUTO/$1" ] && grep -q "^$2\b" "$AUTO/$1"; }

mkdir -p "$AUTO"

case "$MODE" in
  pause) : > "$AUTO/paused"; log "automatic deploys paused (auto-update.sh --resume to turn them back on)"; return 0 ;;
  resume) rm -f "$AUTO/paused"; log "automatic deploys resumed"; return 0 ;;
  status)
    echo "live commit:   $(live_sha | cut -c1-12)"
    echo "auto-deploy:   $([ -f "$AUTO/paused" ] && echo PAUSED || echo on)"
    echo "waiting on you: $([ -s "$AUTO/awaiting" ] && cat "$AUTO/awaiting" | cut -c1-12 || echo nothing)"
    echo "last looked at: $(cat "$AUTO/seen" 2>/dev/null | cut -c1-12)   last pass: $(cat "$AUTO/last-pass" 2>/dev/null || echo never)"
    echo "rejected (newest last):"; tail -5 "$AUTO/rejected" 2>/dev/null | sed 's/^/  /'
    [ -x "$APPDATA/deploy/cadence/apply-release.sh" ] && "$APPDATA/deploy/cadence/apply-release.sh" --status
    return 0 ;;
esac

# ---- one pass at a time (apply-release.sh has its own lock, a different file, for the swap itself)
exec 8> "$AUTO/lock"
flock -n 8 || { log "another pass is running; nothing to do"; return 0; }

REMOTE=$(conf CADENCE_DEPLOY_REMOTE); REMOTE=${REMOTE:-git@github.com:Endermoon21/cadence.git}
KEY=$(conf CADENCE_DEPLOY_KEY); KEY=${KEY:-$APPDATA/secrets/deploy_key}
RED_AFTER=$(conf CADENCE_DEPLOY_RED_AFTER_MIN); RED_AFTER=${RED_AFTER:-45}
GIT_IMAGE=$(conf CADENCE_GIT_IMAGE); GIT_IMAGE=${GIT_IMAGE:-alpine/git}
[ -f "$KEY" ] || { log "no deploy key at $KEY: nothing is set up yet (docs/DEPLOY.md, 'Deploying without the Mac')"; return 1; }
[ "$(stat -c %a "$KEY")" = 600 ] || { log "$KEY must be chmod 600"; return 1; }
export CADENCE_NTFY_URL; CADENCE_NTFY_URL=$(envv CADENCE_NTFY_URL)
export CADENCE_NTFY_TOPIC; CADENCE_NTFY_TOPIC=$(envv CADENCE_NTFY_TOPIC)
export CADENCE_NTFY_TOKEN; CADENCE_NTFY_TOKEN=$(envv CADENCE_NTFY_TOKEN)

# the notify helper is copied first: a release may replace the one in deploy/cadence while this pass is still running
cp -f "$(dirname "$0")/auto-update-notify.py" "$AUTO/notify.py" 2>/dev/null ||
  cp -f "$APPDATA/deploy/cadence/auto-update-notify.py" "$AUTO/notify.py" || { log "auto-update-notify.py is missing"; return 1; }

# Unraid has neither git nor python, so both run in throw-away containers
gitc() {
  docker run --rm --entrypoint "" -e HOME=/tmp \
    -e GIT_SSH_COMMAND="ssh -i /key -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/auto/known_hosts" \
    -v "$KEY:/key:ro" -v "$AUTO:/auto" "$GIT_IMAGE" git -c safe.directory='*' -C /auto/repo.git "$@"
}
helper_notify() {
  docker run --rm --entrypoint "" -e HOME=/tmp -e CADENCE_NTFY_URL -e CADENCE_NTFY_TOPIC -e CADENCE_NTFY_TOKEN \
    -v "$AUTO:/auto" "$IMAGE" python3 /auto/notify.py "$@"
}
sync_repo() {  # copy main and green from GitHub into $AUTO/repo.git (the whole history: it is small)
  [ -d "$AUTO/repo.git" ] || docker run --rm --entrypoint "" -v "$AUTO:/auto" "$GIT_IMAGE" git init -q --bare /auto/repo.git >/dev/null || return 1
  gitc fetch -q --no-tags "$REMOTE" '+refs/heads/main:refs/heads/main' >&2 || return 1
  gitc fetch -q --no-tags "$REMOTE" '+refs/heads/green:refs/heads/green' >&2 || GREEN_MISSING=1
  return 0
}
rev() { gitc rev-parse --verify -q "$1^{commit}" 2>/dev/null; }

notify() {  # notify KIND SHA TITLE MESSAGE [priority]: each kind of message about a commit is sent once
  [ "$DRY" = 1 ] && { log "(would tell you: $3: $4)"; return 0; }
  grep -qxF "$2:$1" "$AUTO/notified" 2>/dev/null && return 0
  echo "$2:$1" >> "$AUTO/notified"
  helper_notify --title "$3" --message "$4" --priority "${5:-default}" >/dev/null 2>&1 || true
}
remember() {  # remember FILE LINE (not in a dry run)
  [ "$DRY" = 1 ] || echo "$2" >> "$AUTO/$1"
}

# fetch SHA: the commit's files into $STAGE (what `git archive` gives), or return 1
fetch() {
  local sha=$1 tar
  tar="$AUTO/$sha.tar"
  STAGE="$STATE/stage-auto-$(short "$sha")"
  rm -rf "$STAGE" "$tar"; mkdir -p "$STAGE"
  gitc archive --format=tar "$sha" > "$tar" || { log "could not export $(short "$sha") from the copy of the repository"; rm -rf "$STAGE" "$tar"; return 1; }
  tar xf "$tar" -C "$STAGE" || { log "the export of $(short "$sha") is not a usable archive"; rm -rf "$STAGE" "$tar"; return 1; }
  rm -f "$tar"
}

# release SHA AUTO_FLAG: hand the staged commit to apply-release.sh; sets CODE and WHY
release() {
  local sha=$1 flag=$2 args
  args=(--stage "$STAGE" --sha "$sha" --apply)
  [ "$flag" = 1 ] && args+=(--auto)
  [ "$DRY" = 1 ] && args=(--stage "$STAGE" --sha "$sha" --auto)
  bash "$STAGE/deploy/cadence/apply-release.sh" "${args[@]}" 2>&1 | tee "$AUTO/last-run.log"
  CODE=${PIPESTATUS[0]}
  WHY=$(sed -n -e 's/^GATED: //p' -e 's/^FAIL: //p' -e 's/^nothing to deploy: //p' "$AUTO/last-run.log" | tail -1 | cut -c1-200)
  rm -rf "$STAGE"
}

LIVE=$(live_sha)
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$AUTO/last-pass"

# ---------------------------------------------------------------- --retry
if [ "$MODE" = retry ]; then
  sync_repo || { log "cannot reach GitHub (see above)"; return 1; }
  head=$(rev refs/heads/green)
  [ -f "$AUTO/rejected" ] && { grep -v "^$head\b" "$AUTO/rejected" > "$AUTO/rejected.new" || true; mv "$AUTO/rejected.new" "$AUTO/rejected"; }
  sed -i "/^$head:/d" "$AUTO/notified" 2>/dev/null || true
  [ "$(cat "$AUTO/seen" 2>/dev/null)" = "$head" ] && rm -f "$AUTO/seen"
  log "forgot what happened to $(short "$head"); the next pass tries it again"
  return 0
fi

# ---------------------------------------------------------------- --approve
if [ "$MODE" = approve ]; then
  sha=${APPROVE_SHA:-$(cat "$AUTO/awaiting" 2>/dev/null || true)}
  [ -n "$sha" ] || { log "nothing is waiting for your OK (give a full commit sha to deploy a particular one)"; return 1; }
  [ "${#sha}" = 40 ] || { log "give the full 40-character commit sha"; return 1; }
  log "deploying $(short "$sha") on your say-so"
  sync_repo || { log "cannot reach GitHub (see above)"; return 1; }
  fetch "$sha" || return 1
  release "$sha" 0
  if [ "$CODE" = 0 ]; then
    : > "$AUTO/awaiting"; log "deployed $(short "$sha")"
    notify deployed "$sha" "Cadence deployed" "Commit $(short "$sha") is live (approved by you)."
  else
    log "not deployed (exit $CODE): ${WHY:-see above}. If it was rolled back, the old code and ledger are running."
    notify failed-approved "$sha" "Cadence deploy failed" "Commit $(short "$sha") was not deployed: ${WHY:-see the log on Unraid}." high
  fi
  return $CODE
fi

# ---------------------------------------------------------------- a pass
[ -f "$AUTO/paused" ] && { log "paused (auto-update.sh --resume); nothing to do"; return 0; }
[ -n "$LIVE" ] || { log "no VERSION file: this server was never deployed with deploy.sh, so there is nothing to compare with"; return 1; }

GREEN_MISSING=0
sync_repo || { log "cannot reach GitHub (see above); trying again next time"; return 1; }
MAIN=$(rev refs/heads/main); HEAD=$(rev refs/heads/green)
[ -n "$HEAD" ] || { log "GitHub has no green branch yet: CI has not marked any commit as tested, so there is nothing to deploy"; return 0; }

# main ahead of green for a while: the tests have not passed on it
if [ -n "$MAIN" ] && [ "$MAIN" != "$HEAD" ] && ! gitc merge-base --is-ancestor "$MAIN" "$HEAD"; then
  age=$(( $(date +%s) - $(gitc log -1 --format=%ct "$MAIN") ))
  if [ "$age" -ge $((RED_AFTER * 60)) ]; then
    log "main ($(short "$MAIN")) is still not green after $((age / 60)) minutes: its tests did not pass"
    notify not-green "$MAIN" "Cadence: tests have not passed" "Commit $(short "$MAIN") on main has not gone green after $((age / 60)) minutes, so it is not deployed. Look at the tests on GitHub. A newer commit that passes gets deployed."
  else
    log "main ($(short "$MAIN")) is ahead of green: waiting for its tests"
  fi
fi

[ "$HEAD" = "$LIVE" ] && { log "up to date ($(short "$HEAD"))"; [ "$DRY" = 1 ] || : > "$AUTO/awaiting"; return 0; }
[ "$(cat "$AUTO/seen" 2>/dev/null)" = "$HEAD" ] && { log "$(short "$HEAD") changes nothing that runs here; nothing to do"; return 0; }
in_list rejected "$HEAD" && { log "$(short "$HEAD") was rejected earlier ($(grep "^$HEAD" "$AUTO/rejected" | tail -1 | cut -d' ' -f2- | cut -c1-80)); waiting for a newer commit (--retry to try it again)"; return 0; }
[ "$(cat "$AUTO/awaiting" 2>/dev/null)" = "$HEAD" ] && { log "$(short "$HEAD") is waiting for your OK (auto-update.sh --approve)"; return 0; }

if ! gitc merge-base --is-ancestor "$LIVE" "$HEAD"; then
  log "the live commit $(short "$LIVE") is not in green's history; not touching it"
  notify not-ahead "$HEAD" "Cadence auto-deploy is holding" "The code live on Unraid ($(short "$LIVE")) is not an ancestor of the tested main ($(short "$HEAD")), so something else was deployed by hand. Auto-deploy will not overwrite it. Deploy main by hand, or run auto-update.sh --approve $HEAD." high
  return 0
fi

log "green is at $(short "$HEAD"), live is $(short "$LIVE"): fetching it"
fetch "$HEAD" || return 1
release "$HEAD" 1
case "$CODE" in
  0) if [ "$DRY" = 1 ]; then log "(check only) every check passed; a real pass would deploy $(short "$HEAD")"
     else log "deployed $(short "$HEAD")"
          notify deployed "$HEAD" "Cadence deployed" "Commit $(short "$HEAD") is live."; fi ;;
  3) log "holding $(short "$HEAD") for you: $WHY"
     [ "$DRY" = 1 ] || echo "$HEAD" > "$AUTO/awaiting"
     notify gated "$HEAD" "Cadence is waiting for your OK" "Commit $(short "$HEAD") is not deployed yet: $WHY. When you are ready: auto-update.sh --approve on Unraid, or deploy/deploy.sh --apply from a checkout." ;;
  4) log "not now ($(short "$HEAD")): a download is running or another deploy holds the lock; trying again next time" ;;
  5) log "nothing to deploy for $(short "$HEAD") ($WHY)"; [ "$DRY" = 1 ] || echo "$HEAD" > "$AUTO/seen" ;;
  *) log "$(short "$HEAD") was not deployed (exit $CODE): ${WHY:-see $AUTO/last-run.log}"
     remember rejected "$HEAD ${WHY:-exit $CODE}"
     notify failed "$HEAD" "Cadence deploy failed" "Commit $(short "$HEAD") was not deployed: ${WHY:-see the log on Unraid}. $([ "$CODE" = 1 ] && echo 'It was rolled back: the old code and ledger are running.' || echo 'Nothing was changed.') It will not be retried until main has a newer green commit (auto-update.sh --retry to force it)." high ;;
esac
return 0
}
main "$@"; exit $?
