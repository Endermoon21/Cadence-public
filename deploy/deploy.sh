#!/bin/bash
# One command to put Cadence code from git onto Unraid. Run it from a checkout, on the Mac (or anywhere with git, ssh
# and tar that can ssh to Unraid without a prompt).
#
#   deploy/deploy.sh                       checks only: builds the release from origin/main, copies it to Unraid, runs
#                                          every check there, changes nothing that is live
#   deploy/deploy.sh --apply               the same, then backs up, swaps the code, migrates and restarts (and puts
#                                          everything back by itself if the new code does not come up healthy)
#   deploy/deploy.sh --rollback            put the previous release's code back (add --with-db for the ledger too)
#   deploy/deploy.sh --status              what is live, the containers, the last releases
#
#   --ref REF         deploy this git ref instead of origin/main (a branch, tag or sha; must exist in this checkout)
#   --baseline REF    FIRST deploy only: the git ref whose code is what Unraid runs now, so edits made on the server
#                     can be told from the release (origin/unraid-live-snapshot-2026-11-24 for the first deploy)
#   --no-fetch        do not `git fetch origin` first
#   --force-drift, --force-busy, --skip-web   passed on to Unraid (see apply-release.sh --help)
#
# The release is `git archive` of one commit, so only committed, tracked files ever go to the server; data/, secrets/,
# *.env, logs and scratch files there are never touched. The commit goes in $APPDATA/VERSION on the server.
#
# Configuration (environment, or ~/.config/cadence-deploy/config which is sourced if present):
#   CADENCE_DEPLOY_HOST   ssh target (required), e.g. root@192.168.1.10
#   CADENCE_APPDATA       code folder on Unraid, default /mnt/cache/appdata/cadence
set -euo pipefail

CONF=${CADENCE_DEPLOY_CONFIG:-$HOME/.config/cadence-deploy/config}
# shellcheck disable=SC1090
[ -f "$CONF" ] && . "$CONF"
HOST=${CADENCE_DEPLOY_HOST:-}
APPDATA=${CADENCE_APPDATA:-/mnt/cache/appdata/cadence}
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST")
ROOT=$(cd "$(dirname "$0")/.." && pwd)

REF=origin/main BASELINE="" FETCH=1 APPLY=0 ACTION=deploy PASS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1 ;;
    --ref) REF=${2:?}; shift ;;
    --baseline) BASELINE=${2:?}; shift ;;
    --no-fetch) FETCH=0 ;;
    --rollback) ACTION=rollback ;;
    --status) ACTION=status ;;
    --with-db|--force-drift|--force-busy|--skip-web) PASS+=("$1") ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d' | cut -c3-; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

die() { echo "deploy: $*" >&2; exit 1; }
[ -n "$HOST" ] || die "set CADENCE_DEPLOY_HOST to the ssh target, e.g. root@192.168.1.10 (or put it in $CONF)"
hash256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
remote() { "${SSH[@]}" "$@"; }

"${SSH[@]}" true 2>/dev/null || die "cannot ssh to $HOST without a prompt (check the key, and that Unraid is on)"

REMOTE_SCRIPT="$APPDATA/deploy/cadence/apply-release.sh"
case "$ACTION" in
  status)
    remote "[ -x '$REMOTE_SCRIPT' ] && '$REMOTE_SCRIPT' --status || echo 'apply-release.sh is not on Unraid yet: nothing has been deployed with this tool'"
    exit 0 ;;
  rollback)
    [ "$APPLY" = 1 ] && die "--rollback does not take --apply"
    remote "'$REMOTE_SCRIPT' --rollback ${PASS[*]:-}"
    exit $? ;;
esac

cd "$ROOT"
git rev-parse --git-dir >/dev/null 2>&1 || die "run this from a git checkout of cadence"
[ "$FETCH" = 1 ] && { git fetch -q origin || die "git fetch origin failed (use --no-fetch to deploy what you have)"; }
SHA=$(git rev-parse --verify "$REF^{commit}" 2>/dev/null) || die "unknown ref $REF"
SHORT=${SHA:0:7}
echo "release: $(git log -1 --format='%h %s' "$SHA")"
if [ "$REF" = origin/main ] && [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "note: this checkout has uncommitted changes; they are NOT in the release (it is the commit $SHORT)"
fi

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
git archive --format=tar.gz -o "$TMP/release.tgz" "$SHA"
SUM=$(cd "$TMP" && hash256 release.tgz | cut -d' ' -f1)

BASE_ARGS=""
if [ -n "$BASELINE" ]; then
  BSHA=$(git rev-parse --verify "$BASELINE^{commit}" 2>/dev/null) || die "unknown baseline ref $BASELINE"
  mkdir "$TMP/base"; git archive "$BSHA" | tar -x -C "$TMP/base"
  (cd "$TMP/base" && find . -type f -not -path './cadence.egg-info/*' -not -path '*/__pycache__/*' -not -name '._*' |
     sed 's|^\./||' | LC_ALL=C sort | while IFS= read -r f; do hash256 "$f"; done) > "$TMP/baseline.manifest"
  echo "baseline: ${BSHA:0:7} ($(wc -l < "$TMP/baseline.manifest" | tr -d ' ') files)"
fi

STAGE="$APPDATA/.deploy/stage-$SHORT"
remote "mkdir -p '$APPDATA/.deploy/incoming' && rm -rf '$STAGE' && mkdir -p '$STAGE' && cat > '$APPDATA/.deploy/incoming/$SHORT.tgz'" < "$TMP/release.tgz"
GOT=$(remote "sha256sum '$APPDATA/.deploy/incoming/$SHORT.tgz'" | cut -d' ' -f1)
[ "$GOT" = "$SUM" ] || die "the copy on Unraid does not match (sha256 $GOT, expected $SUM); nothing was changed"
remote "tar xzf '$APPDATA/.deploy/incoming/$SHORT.tgz' -C '$STAGE'"
if [ -n "$BASELINE" ]; then
  remote "cat > '$APPDATA/.deploy/baseline.manifest'" < "$TMP/baseline.manifest"
  BASE_ARGS="--baseline-manifest '$APPDATA/.deploy/baseline.manifest'"
fi

ARGS="--stage '$STAGE' --sha $SHA $BASE_ARGS ${PASS[*]:-}"
[ "$APPLY" = 1 ] && ARGS="$ARGS --apply"
# the release's own apply-release.sh does the work, so the checks and the swap are always the release's version
set +e
remote "bash '$STAGE/deploy/cadence/apply-release.sh' $ARGS"
code=$?
set -e
remote "rm -rf '$STAGE'" || true
if [ $code -ne 0 ]; then echo "deploy: not done (exit $code); see above. Nothing is half-applied: a failed apply puts everything back." >&2; fi
if [ $code -eq 0 ] && [ "$APPLY" = 0 ]; then echo "Checks passed. Run again with --apply to deploy $SHORT."; fi
exit $code
