#!/bin/bash
# Put one release of the Cadence code live on Unraid, with a backup, a migration check and a way back.
# Runs ON UNRAID, from the release's own staged tree. Normally you do not run it by hand: `deploy/deploy.sh` (on the
# Mac or any machine that can ssh to Unraid) builds the release from git, copies it over and calls this.
#
#   apply-release.sh --stage DIR --sha SHA                    checks only: changes nothing that is live
#   apply-release.sh --stage DIR --sha SHA --apply           the checks, then back up, swap the code, migrate, restart
#   apply-release.sh --rollback [--with-db]                   put the previous release back (the ledger too with --with-db)
#   apply-release.sh --status                                 what is live, the containers, the last releases
#
# Options: --auto                    for deploy/cadence/auto-update.sh (nobody is watching): the release must be one that is safe
#                                    to ship unattended, and "not now" gets its own exit code instead of a failure:
#                                      3  held for a person: a database migration, or a change to Dockerfile, pyproject.toml
#                                         or deploy/cadence/ (printed as "GATED: why"); a person approves it with
#                                         `auto-update.sh --approve` or by running deploy.sh --apply
#                                      4  not now: a download is running, or another deploy holds the lock; try again later
#                                      5  nothing to deploy: the release changes no code that runs on Unraid (docs, tests, Mac scripts)
#          --baseline-manifest FILE   first deploy only: sha256 list of what is live now (deploy.sh --baseline makes it)
#          --force-drift              deploy although files on Unraid differ from the last release (they are backed up)
#          --force-busy               deploy although downloads are queued or running (serve restarts them, see PRODUCTION.md)
#          --skip-web                 leave cadence-web alone
#
# What the checks refuse (each one is something that went wrong, or nearly did, by hand):
#   * the ledger is AHEAD of the release (it has a schema version the release has no migration file for): deploying
#     would run older code on a newer ledger;
#   * a migration file that is already applied differs from the release's file of the same number (a renumbered or
#     edited migration: two different 015s);
#   * files in the code folders differ from the last release (someone edited the server by hand, or copied an old file
#     over it): they would be silently overwritten;
#   * a download is running, or queued in serve;
#   * the release does not import in the image, or the secrets, ledger or disk space are not as needed.
#
# What --apply does, in order (anything failing after step 3 puts everything back and restarts the old code):
#   1 lock, 2 re-check, 3 stop serve and web, 4 back up the ledger (SQLite online backup, integrity-checked) and the
#   code files it will touch, 5 copy the release over the code (only the files in the release; data/, secrets/, *.env,
#   logs and anything not in git are never touched), 6 `run-cadence-serve.sh --apply` (migrates, starts serve),
#   7 restart cadence-web, 8 wait for both to be healthy and check the schema, 9 record the release.
# Everything lives under $APPDATA/.deploy/releases/<time>-<sha>/ (the newest 5 are kept).
set -uo pipefail

APPDATA=${CADENCE_APPDATA:-/mnt/cache/appdata/cadence}
IMAGE=${CADENCE_IMAGE:-ytdlp-fallback:local}
SERVE=cadence-serve
WEB=cadence-web
STATE=$APPDATA/.deploy
RELEASES=$STATE/releases
KEEP=${CADENCE_DEPLOY_KEEP:-5}
HEALTH_WAIT=${CADENCE_DEPLOY_HEALTH_WAIT:-120}
SERVE_URL=http://127.0.0.1:8765/healthz
WEB_URL=${CADENCE_WEB_URL:-http://127.0.0.1:8484/healthz}   # as seen inside the container (the same URL as its own healthcheck)

MODE=check STAGE="" SHA="" APPLY=0 AUTO=0 FORCE_DRIFT=0 FORCE_BUSY=0 SKIP_WEB=0 WITH_DB=0 BASELINE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --stage) STAGE=${2:?}; shift ;;
    --sha) SHA=${2:?}; shift ;;
    --apply) APPLY=1 ;;
    --auto) AUTO=1 ;;
    --rollback) MODE=rollback ;;
    --status) MODE=status ;;
    --with-db) WITH_DB=1 ;;
    --force-drift) FORCE_DRIFT=1 ;;
    --force-busy) FORCE_BUSY=1 ;;
    --skip-web) SKIP_WEB=1 ;;
    --baseline-manifest) BASELINE=${2:?}; shift ;;
    -h|--help) sed -n '2,/^set -uo/p' "$0" | sed '$d' | cut -c3-; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

say() { echo "$*"; }
ok() { echo "ok:   $*"; }
warn() { echo "WARN: $*" >&2; }
fail() { echo "FAIL: $*" >&2; exit 2; }
now() { date -u +%Y%m%dT%H%M%SZ; }

# ---------------------------------------------------------------- shared helpers
env_value() { sed -n "s/^$1=//p" "$APPDATA/cadence.env" 2>/dev/null | tail -1; }

DB=$(env_value CADENCE_DB); DB=${DB:-/app/data/cadence.db}
case "$DB" in /app/*) ;; *) fail "CADENCE_DB must be under /app (the mounted $APPDATA), got $DB" ;; esac
HOST_DB="$APPDATA/${DB#/app/}"

sql() { sqlite3 -readonly "$HOST_DB" "$1"; }
schema_max() { sql 'SELECT COALESCE(MAX(version), 0) FROM schema_version' 2>/dev/null || echo "?"; }

container_exists() { docker inspect "$1" >/dev/null 2>&1; }
container_running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }

probe() {  # probe NAME URL: the app answers inside its own container
  docker exec "$1" python3 -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1], timeout=5)" "$2" >/dev/null 2>&1
}
wait_healthy() {  # wait_healthy NAME URL: docker's healthcheck says healthy, or (its first probe is a minute away) the app answers
  local name=$1 url=$2 deadline=$((SECONDS + HEALTH_WAIT)) st
  while :; do
    container_running "$name" || { echo "$name is not running" >&2; return 1; }
    st=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null)
    [ "$st" = healthy ] && return 0
    probe "$name" "$url" && return 0
    [ "$SECONDS" -ge "$deadline" ] && { echo "$name is '$st' and does not answer $url after ${HEALTH_WAIT}s" >&2; return 1; }
    sleep 3
  done
}

# sha256 lines "<hash>  <path>" of the files under DIR (relative paths), skipping what is never code
manifest_of() {
  (cd "$1" && find . -type f -not -path './.git/*' -not -path '*/__pycache__/*' -not -name '*.pyc' \
      -not -path './cadence.egg-info/*' -not -name '._*' | sed 's|^\./||' | LC_ALL=C sort |
    while IFS= read -r f; do sha256sum "$f"; done)
}
paths_of() { awk '{ sub(/^[^ ]+  /, ""); print }' "$1" | LC_ALL=C sort; }

release_dirs() { ls -1d "$RELEASES"/[0-9]*-* 2>/dev/null | LC_ALL=C sort; }
meta_get() { sed -n "s/^$2=//p" "$1/meta" 2>/dev/null | tail -1; }
meta_set() {  # meta_set DIR KEY VALUE
  local tmp; tmp=$(mktemp)
  { grep -v "^$2=" "$1/meta" 2>/dev/null || true; echo "$2=$3"; } > "$tmp" && mv "$tmp" "$1/meta"
}
current_release() { [ -f "$STATE/current-release" ] && cat "$STATE/current-release"; }

mkdir -p "$STATE" "$RELEASES"

# ---------------------------------------------------------------- --status
if [ "$MODE" = status ]; then
  cur=$(current_release || true)
  echo "code on Unraid:  $(cat "$APPDATA/VERSION" 2>/dev/null || echo 'no VERSION file (never deployed with deploy.sh)')"
  echo "current release: ${cur:-none recorded}"
  echo "ledger schema:   v$(schema_max)   ($HOST_DB)"
  for c in "$SERVE" "$WEB"; do
    if container_exists "$c"; then
      echo "$c: $(docker inspect -f '{{.State.Status}} {{if .State.Health}}({{.State.Health.Status}}){{end}} since {{.State.StartedAt}}' "$c")"
    else echo "$c: no such container"; fi
  done
  echo "releases (newest last):"
  for d in $(release_dirs); do
    echo "  $(basename "$d")  status=$(meta_get "$d" status)  schema $(meta_get "$d" schema_before) -> $(meta_get "$d" schema_after)"
  done
  exit 0
fi

# one deploy at a time
exec 9> "$STATE/lock"
if ! flock -n 9; then
  [ "$AUTO" = 1 ] && { echo "another deploy or rollback is running (lock $STATE/lock): try again later" >&2; exit 4; }
  fail "another deploy or rollback is running (lock $STATE/lock)"
fi

# ---------------------------------------------------------------- restoring (used by --rollback and by a failed --apply)
restart_services() {  # start the code that is on disk now
  local rc=0
  say "starting $SERVE (run-cadence-serve.sh --apply)"
  if [ -x "$APPDATA/deploy/cadence/run-cadence-serve.sh" ]; then
    "$APPDATA/deploy/cadence/run-cadence-serve.sh" --apply || rc=1
  else
    docker restart "$SERVE" >/dev/null 2>&1 || rc=1
  fi
  if [ "$SKIP_WEB" = 0 ] && container_exists "$WEB"; then
    say "restarting $WEB"
    docker restart "$WEB" >/dev/null || rc=1
  fi
  wait_healthy "$SERVE" "$SERVE_URL" || rc=1
  [ "$SKIP_WEB" = 0 ] && container_exists "$WEB" && { wait_healthy "$WEB" "$WEB_URL" || rc=1; }
  return $rc
}

restore_release() {  # restore_release REL WITH_DB: undo what apply did, from the files in REL
  local rel=$1 with_db=$2 owner
  [ -f "$rel/prev-code.tgz" ] || fail "$rel has no prev-code.tgz: nothing to restore from"
  say "stopping $SERVE and $WEB"
  # stop, never remove: run-cadence-serve.sh reads the published ports off the serve container when CADENCE_PUBLISH is unset
  docker stop -t 30 "$SERVE" >/dev/null 2>&1 || true
  [ "$SKIP_WEB" = 0 ] && container_exists "$WEB" && docker stop -t 30 "$WEB" >/dev/null 2>&1 || true
  say "restoring the code files from $rel/prev-code.tgz"
  tar xzf "$rel/prev-code.tgz" -C "$APPDATA" || return 1
  if [ -f "$rel/added.list" ]; then  # files the release added: gone again (the release's own copy stays in git)
    while IFS= read -r f; do [ -n "$f" ] && rm -f "$APPDATA/$f"; done < "$rel/added.list"
  fi
  if [ -f "$rel/old.manifest" ]; then cp -p "$rel/old.manifest" "$STATE/current.manifest"; else rm -f "$STATE/current.manifest"; fi
  old_sha=$(meta_get "$rel" old_sha)
  if [ -n "$old_sha" ]; then echo "$old_sha" > "$APPDATA/VERSION"; else rm -f "$APPDATA/VERSION"; fi
  if [ "$with_db" = 1 ]; then
    [ -f "$rel/cadence.db" ] || return 1
    say "restoring the ledger from $rel/cadence.db (the ledger as it is now is kept as $rel/ledger-before-restore.db)"
    owner=$(stat -c %u:%g "$HOST_DB" 2>/dev/null || echo 99:100)
    cp -p "$rel/cadence.db" "$HOST_DB.restore" && chown "$owner" "$HOST_DB.restore" || return 1  # the copy is complete before anything moves
    mv "$HOST_DB" "$rel/ledger-before-restore.db" 2>/dev/null || true
    rm -f "$HOST_DB-wal" "$HOST_DB-shm"
    mv "$HOST_DB.restore" "$HOST_DB" || return 1
  fi
  restart_services
}

if [ "$MODE" = rollback ]; then
  rel=$(current_release || true)
  [ -n "$rel" ] && [ -d "$RELEASES/$rel" ] || fail "no current release is recorded; nothing to roll back (see --status)"
  rel=$RELEASES/$rel
  say "rolling back $(basename "$rel") ($([ "$WITH_DB" = 1 ] && echo "code and ledger" || echo "code only"))"
  now_schema=$(schema_max); was=$(meta_get "$rel" schema_before)
  if [ "$WITH_DB" = 0 ] && [ "$now_schema" != "$was" ]; then
    warn "the ledger is at v$now_schema and the release before this one ran it at v$was. The old code reads a newer ledger"
    warn "as long as the new migrations only added things, but if it does not start, rerun with --with-db (that loses every"
    warn "change made to the ledger since the backup of $(meta_get "$rel" started))."
  fi
  if restore_release "$rel" "$WITH_DB"; then
    meta_set "$rel" status rolled-back
    rm -f "$STATE/current-release"
    # a person backed this release out: the automatic updater must not put it (or anything else) back until told to
    mkdir -p "$STATE/auto"; : > "$STATE/auto/paused"
    echo "$(meta_get "$rel" sha) rolled back by hand" >> "$STATE/auto/rejected"
    say "automatic deploys are paused (auto-update.sh --resume turns them back on)"
    ok "rolled back; the old code is running. Details: $rel"
    exit 0
  fi
  fail "the rollback itself failed part-way; see above. Nothing was deleted: $rel holds the backups"
fi

# ---------------------------------------------------------------- checks
[ -d "$STAGE" ] || fail "--stage DIR (the extracted release) is required"
[ -n "$SHA" ] || fail "--sha is required"
[ -d "$STAGE/cadence/ledger/migrations" ] || fail "$STAGE does not look like a Cadence release (no cadence/ledger/migrations)"

say "release ${SHA:0:12}, live code: $(cat "$APPDATA/VERSION" 2>/dev/null || echo unknown)"
[ -f "$APPDATA/cadence.env" ] || fail "missing $APPDATA/cadence.env"
for f in cadence.env web.env; do
  [ -f "$APPDATA/$f" ] || continue
  [ "$(stat -c %a "$APPDATA/$f")" = 600 ] || fail "$APPDATA/$f must be chmod 600"
done
ok "secrets present, chmod 600 (values not read)"
[ -f "$HOST_DB" ] || fail "no ledger at $HOST_DB; refusing to start one from scratch (set CADENCE_DB in cadence.env)"
command -v sqlite3 >/dev/null || fail "sqlite3 is not installed on this host"
[ "$(sql 'PRAGMA integrity_check' 2>&1)" = ok ] || fail "the live ledger fails PRAGMA integrity_check; fix that before deploying"
ok "ledger $HOST_DB, schema v$(schema_max), integrity ok"

# --- migrations: the ledger must not be ahead of the release, and an applied migration must be the same file
NEW_MIG="$STAGE/cadence/ledger/migrations"
LIVE_MIG="$APPDATA/cadence/ledger/migrations"
applied=$(sql 'SELECT version FROM schema_version ORDER BY version')
pending=""
for f in $(ls "$NEW_MIG"/[0-9][0-9][0-9]_*.sql | LC_ALL=C sort); do
  v=$((10#$(basename "$f" | cut -c1-3)))
  # no pipe into grep -q: under pipefail, grep can exit first, printf dies of SIGPIPE and an applied version looks pending
  if ! grep -qx "$v" <<<"$applied"; then pending="$pending $v"; fi
done
for v in $applied; do
  nf=$(ls "$NEW_MIG"/$(printf '%03d' "$v")_*.sql 2>/dev/null | head -1)
  [ -n "$nf" ] || fail "the ledger has schema v$v applied but this release has no migration $(printf '%03d' "$v"): the release is OLDER than the ledger. Deploy a newer one (this is the 'two different 015s' case)"
  lf=$(ls "$LIVE_MIG"/$(printf '%03d' "$v")_*.sql 2>/dev/null | head -1)
  if [ -n "$lf" ]; then
    [ "$(basename "$nf")" = "$(basename "$lf")" ] && [ "$(sha256sum < "$nf")" = "$(sha256sum < "$lf")" ] ||
      fail "migration $(printf '%03d' "$v") is applied here as $(basename "$lf") but the release has $(basename "$nf") with other contents: a migration changed or was renumbered after it ran"
  fi
done
if [ -n "$pending" ]; then ok "migrations to apply (after a backup):${pending}"; else ok "no migrations to apply (ledger already at the release's head)"; fi

# --- nothing downloading
busy=""
for n in $(docker ps --format '{{.Names}}|{{.Image}}' 2>/dev/null | awk -F'|' -v img="$IMAGE" -v s="$SERVE" -v w="$WEB" '$2==img && $1!=s && $1!=w {print $1}'); do
  # A container of the same image that mounts no Cadence appdata (the old ytdlp-fallback daemon) runs no Cadence
  # code and holds no grab: it is not a download this deploy could cut short. One whose mounts can't be read counts.
  m=$(docker inspect -f '{{range .Mounts}}{{.Source}}|{{end}}' "$n" 2>/dev/null) || m="?"
  if [ "$m" != "?" ] && [ -n "$m" ] && ! grep -qF -e "$APPDATA" -e "${APPDATA#/mnt/*/}" <<<"$m"; then
    ok "ignored container $n: same image, but it mounts no Cadence appdata"; continue
  fi
  busy="$busy container:$n"
done
jobs=$(sql "SELECT COUNT(*) FROM job WHERE state IN ('queued','running')" 2>/dev/null || echo 0)
[ "${jobs:-0}" -gt 0 ] && busy="$busy ${jobs}-download-job(s)-in-serve"
AUTO_BUSY=0
if [ -n "$busy" ]; then
  if [ "$FORCE_BUSY" = 1 ]; then warn "busy, continuing because of --force-busy:$busy"
  elif [ "$AUTO" = 1 ]; then warn "something is downloading:$busy. The other checks still run; a deploy waits until it is done"; AUTO_BUSY=1
  else fail "something is downloading:$busy. Wait for it, or pass --force-busy (serve queues unfinished grabs again on start; a fetch container is not touched but old code would keep running in it)"; fi
else ok "no download is running or queued"; fi

# --- the code on Unraid is what the last release put there
OLD_MANIFEST=""
if [ -f "$STATE/current.manifest" ]; then OLD_MANIFEST="$STATE/current.manifest"
elif [ -n "$BASELINE" ] && [ -f "$BASELINE" ]; then OLD_MANIFEST="$BASELINE"
fi
if [ -z "$OLD_MANIFEST" ]; then
  fail "first deploy: nothing records what is on Unraid now, so edits made there cannot be detected. Run deploy.sh with --baseline <git ref of the code that is live> (e.g. origin/unraid-live-snapshot-2026-11-24)"
fi
drift=$(cd "$APPDATA" && sha256sum -c "$OLD_MANIFEST" 2>&1 |
  sed -n -e 's/^\(.*\): FAILED.*$/\1/p' -e 's/^sha256sum: \(.*\): No such file or directory$/\1/p' | sort -u)
if [ -n "$drift" ]; then
  echo "files on Unraid that differ from the last release ($(printf '%s\n' "$drift" | wc -l | tr -d ' ')):" >&2
  printf '%s\n' "$drift" | head -25 | sed 's/^/    /' >&2
  if [ "$FORCE_DRIFT" = 1 ]; then warn "continuing because of --force-drift (they are backed up in prev-code.tgz)"
  else fail "the server's code was changed outside a release. Look at the files above; commit what should stay, then deploy, or pass --force-drift to overwrite them (backed up first)"; fi
else ok "the code on Unraid matches the last release (${OLD_MANIFEST##*/})"; fi

# --- space
need_kb=$(( $(du -sk "$HOST_DB" | cut -f1) * 2 + 262144 ))
free_kb=$(df -Pk "$APPDATA" | awk 'NR==2 {print $4}')
[ "$free_kb" -gt "$need_kb" ] || fail "only $((free_kb / 1024)) MiB free on $APPDATA; need about $((need_kb / 1024)) MiB (ledger twice plus slack)"
ok "$((free_kb / 1024)) MiB free for the backups"

# --- the release imports in the image, against the live ledger
image_check() {
  docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "image $IMAGE not found" >&2; return 1; }
  docker run --rm -i --entrypoint "" --user 99:100 -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
    -e PYTHONPATH=/app/.pydeps:/app/.pydeps-web:/app -e CADENCE_TIDAL_TOKEN=/app/secrets/token.json -e CADENCE_DB="$DB" \
    -v "$APPDATA:/app:ro" -v "$STAGE/cadence:/app/cadence:ro" "$IMAGE" python3 - "$DB" <<'EOF'
import importlib, pkgutil, shutil, sqlite3, sys
assert sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}: Cadence needs 3.11 or newer"
import mutagen, tidalapi  # noqa: F401
import cadence
from cadence.ledger import db
for tool in ("ffmpeg", "ffprobe"):
    assert shutil.which(tool), f"{tool} is not on PATH in the image"
bad = []
for m in pkgutil.walk_packages(cadence.__path__, "cadence."):
    if m.name.endswith("__main__"):
        continue
    try:
        importlib.import_module(m.name)
    except Exception as e:  # report them all, not just the first
        bad.append(f"{m.name}: {type(e).__name__}: {e}")
assert not bad, "release does not import:\n  " + "\n  ".join(bad)
conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
current, todo = db.pending(conn)
print(f"ok:   image Python {sys.version.split()[0]}, release imports, ledger v{current}, head v{db.head()}"
      + (f", migrations {todo[0]}-{todo[-1]} pending" if todo else ""))
EOF
}
image_check || fail "the release does not run in $IMAGE (above)"

NEW_MANIFEST=$(mktemp); manifest_of "$STAGE" > "$NEW_MANIFEST"
NEW_COUNT=$(wc -l < "$NEW_MANIFEST" | tr -d ' ')
ok "release holds $NEW_COUNT files"

if [ "$AUTO" = 1 ]; then
  # what this release changes against the last one: new or different files, and files it drops
  CHANGED=$(mktemp)
  { comm -13 <(LC_ALL=C sort "$OLD_MANIFEST") <(LC_ALL=C sort "$NEW_MANIFEST") > "$CHANGED.lines"
    paths_of "$CHANGED.lines"
    comm -23 <(paths_of "$OLD_MANIFEST") <(paths_of "$NEW_MANIFEST"); } | LC_ALL=C sort -u > "$CHANGED"
  rm -f "$CHANGED.lines"
  why=""
  [ -n "$pending" ] && why="a database migration (v$(echo $pending | tr ' ' ','))"
  hit=$(grep -E '^(Dockerfile|pyproject\.toml|deploy/cadence/)' "$CHANGED" | head -3 | tr '\n' ' ')
  [ -n "$hit" ] && why="${why:+$why; }it changes ${hit% }"
  if [ -n "$why" ]; then
    echo "GATED: $why"
    rm -f "$NEW_MANIFEST" "$CHANGED"; exit 3
  fi
  if ! grep -qE '^(cadence/|deploy/cadence/|pyproject\.toml$)' "$CHANGED"; then
    echo "nothing to deploy: this release changes no code that runs on Unraid ($(wc -l < "$CHANGED" | tr -d ' ') files, none under cadence/)"
    rm -f "$NEW_MANIFEST" "$CHANGED"; exit 5
  fi
  rm -f "$CHANGED"
  if [ "$AUTO_BUSY" = 1 ]; then rm -f "$NEW_MANIFEST"; exit 4; fi
fi

if [ "$APPLY" = 0 ]; then
  say "checks passed. --apply would: stop $SERVE and $WEB, back up the ledger and the code files it touches, copy the $NEW_COUNT release files in, migrate, restart, verify, and roll back by itself if anything fails."
  rm -f "$NEW_MANIFEST"
  exit 0
fi

# ---------------------------------------------------------------- apply
REL=$RELEASES/$(now)-${SHA:0:7}; n=1
while ! mkdir "$REL" 2>/dev/null; do n=$((n + 1)); REL=$RELEASES/$(now)-${SHA:0:7}.$n; done
{
  echo "sha=$SHA"; echo "old_sha=$(cat "$APPDATA/VERSION" 2>/dev/null || true)"; echo "started=$(now)"
  echo "schema_before=$(schema_max)"; echo "status=applying"
} > "$REL/meta"
cp -p "$OLD_MANIFEST" "$REL/old.manifest"; cp -p "$NEW_MANIFEST" "$REL/new.manifest"
say "release folder: $REL"

# files the release will touch: everything in it, plus what the last release had (those the release drops)
paths_of "$OLD_MANIFEST" > "$REL/old.list"; paths_of "$NEW_MANIFEST" > "$REL/new.list"
comm -23 "$REL/old.list" "$REL/new.list" | grep -E '^(cadence|deploy)/' > "$REL/removed.list" || true   # code the release drops (docs/ is never removed)
: > "$REL/added.list"; : > "$REL/touch.list"
while IFS= read -r f; do
  if [ -e "$APPDATA/$f" ]; then echo "$f" >> "$REL/touch.list"; else echo "$f" >> "$REL/added.list"; fi
done < "$REL/new.list"
while IFS= read -r f; do [ -e "$APPDATA/$f" ] && echo "$f" >> "$REL/touch.list"; done < "$REL/removed.list"

abort_and_restore() {  # abort_and_restore WHY
  echo "FAIL: $1" >&2
  echo "putting everything back (code, and the ledger from the backup taken a minute ago)..." >&2
  meta_set "$REL" status failed
  if [ ! -f "$REL/prev-code.tgz" ]; then  # nothing was changed yet: just start what was stopped
    restart_services && meta_set "$REL" status failed-nothing-changed
    echo "NOTHING CHANGED: the old code and ledger are running again." >&2
    rm -f "$NEW_MANIFEST"; exit 1
  fi
  if restore_release "$REL" 1; then
    meta_set "$REL" status failed-rolled-back
    echo "ROLLED BACK: the old code and ledger are running again. Why the release failed: see above; the new ledger is $REL/ledger-before-restore.db" >&2
  else
    echo "ROLLBACK FAILED: look at $REL (backups are there) and docs/PRODUCTION.md 'by hand'." >&2
  fi
  rm -f "$NEW_MANIFEST"
  exit 1
}

say "1/6 stopping $SERVE and $WEB"
docker stop -t 30 "$SERVE" >/dev/null 2>&1 || true
[ "$SKIP_WEB" = 0 ] && container_exists "$WEB" && { docker stop -t 30 "$WEB" >/dev/null 2>&1 || true; }

say "2/6 backing up the ledger and the code files this release touches"
sqlite3 -readonly "$HOST_DB" ".backup '$REL/cadence.db'" || abort_and_restore "ledger backup failed"
[ "$(sqlite3 "$REL/cadence.db" 'PRAGMA integrity_check')" = ok ] || abort_and_restore "the ledger backup fails integrity_check"
[ "$(sqlite3 "$REL/cadence.db" 'SELECT COALESCE(MAX(version),0) FROM schema_version')" = "$(meta_get "$REL" schema_before)" ] ||
  abort_and_restore "the ledger backup is not at the schema version it was taken at"
if [ -s "$REL/touch.list" ]; then tar czf "$REL/prev-code.tgz" -C "$APPDATA" -T "$REL/touch.list" || abort_and_restore "code backup failed"
else tar czf "$REL/prev-code.tgz" -T /dev/null; fi
ok "backed up: ledger ($(du -h "$REL/cadence.db" | cut -f1)), $(wc -l < "$REL/touch.list" | tr -d ' ') code files"

say "3/6 copying the release over the code"
owner=$(stat -c %u:%g "$APPDATA/cadence" 2>/dev/null || echo 99:100)
cp -a "$STAGE"/. "$APPDATA"/ || abort_and_restore "copy failed"
# the managed files get the owner of the existing code folder (the container user), exactly the files of the release
while IFS= read -r f; do chown "$owner" "$APPDATA/$f"; done < "$REL/new.list"
while IFS= read -r f; do rm -f "$APPDATA/$f"; done < "$REL/removed.list"
find "$APPDATA/cadence" "$APPDATA/deploy" -type d -empty -delete 2>/dev/null || true
(cd "$APPDATA" && sha256sum -c --quiet "$NEW_MANIFEST") >/dev/null 2>&1 || abort_and_restore "the copied files do not match the release's checksums"
echo "$SHA" > "$APPDATA/VERSION"
ok "$NEW_COUNT files in place and verified; $(wc -l < "$REL/removed.list" | tr -d ' ') dropped"

say "4/6 migrating the ledger and starting $SERVE"
"$APPDATA/deploy/cadence/run-cadence-serve.sh" --apply || abort_and_restore "run-cadence-serve.sh --apply failed"

if [ "$SKIP_WEB" = 0 ] && container_exists "$WEB"; then
  say "5/6 restarting $WEB"
  docker restart "$WEB" >/dev/null || abort_and_restore "could not restart $WEB"
else
  say "5/6 (no $WEB container, or --skip-web)"
fi

say "6/6 waiting for the containers to be healthy and checking the schema"
wait_healthy "$SERVE" "$SERVE_URL" || abort_and_restore "$SERVE is not healthy"
[ "$SKIP_WEB" = 0 ] && container_exists "$WEB" && { wait_healthy "$WEB" "$WEB_URL" || abort_and_restore "$WEB is not healthy"; }
head_v=$(ls "$NEW_MIG"/[0-9][0-9][0-9]_*.sql | LC_ALL=C sort | tail -1 | xargs basename | cut -c1-3)
after=$(schema_max)
[ "$((10#$after))" = "$((10#$head_v))" ] || abort_and_restore "the ledger is at v$after but the release's head is v$((10#$head_v))"

cp -p "$NEW_MANIFEST" "$STATE/current.manifest"
echo "$(basename "$REL")" > "$STATE/current-release"
meta_set "$REL" schema_after "$after"; meta_set "$REL" status applied; meta_set "$REL" finished "$(now)"
echo "$(now) applied ${SHA:0:12} schema v$(meta_get "$REL" schema_before)->v$after $(basename "$REL")" >> "$STATE/history.log"
rm -f "$NEW_MANIFEST"

# keep the newest $KEEP release folders (the current one is always the newest applied)
n=0
for d in $(release_dirs | tac); do
  n=$((n + 1)); [ "$n" -gt "$KEEP" ] && [ "$(basename "$d")" != "$(current_release || true)" ] && rm -rf "$d"
done

ok "release ${SHA:0:12} is live. Schema v$after. Back out with: deploy.sh --rollback (code) or --rollback --with-db (code and ledger)"
exit 0
