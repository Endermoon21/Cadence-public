#!/bin/bash
# `cadence serve` as a long-running container on Unraid: the Home Assistant / ntfy endpoint, the /card page and the
# /search page. Same pattern as deploy/slskd/run-slskd.sh (no compose plugin on Unraid).
#
#   run-cadence-serve.sh           checks only: image, Python, ffmpeg, dependencies, ledger, schema; changes nothing
#   run-cadence-serve.sh --apply   the checks, then migrate the ledger (Cadence backs it up first, beside itself, as
#                                  <db>.bak-v<old>-<time>) and (re)start the cadence-serve container
#
# Secrets (chmod 600, never in git, never printed by this script):
#   $APPDATA/cadence.env   read by the container (docker --env-file), one VAR=value per line:
#     CADENCE_API_KEY=...           24+ random characters; Home Assistant sends it as a Bearer token
#     CADENCE_PUBLIC_URL=...        the address the phone reaches serve at (for the ntfy Approve / Reject buttons)
#     CADENCE_NTFY_URL=...  CADENCE_NTFY_TOPIC=...  (CADENCE_NTFY_TOKEN=...)   optional, both or neither
#     CADENCE_FALLBACKS=..., CADENCE_SLSKD_*, CADENCE_GLUETUN_*, CADENCE_ORPHEUS_*   optional (docs/PROJECT.md §10)
#     CADENCE_DB=/app/data/cadence.db   only if the ledger is not at that default
#   $APPDATA/secrets/token.json   the Tidal session (mounted read-write: tidalapi refreshes it)
#
# Ports: CADENCE_PUBLISH lists host address:port pairs to publish 8765 on (required: your LAN address). Add the
# Tailscale address for the phone away from home, e.g. CADENCE_PUBLISH="192.168.1.10:8765 100.64.0.10:8765"; Docker
# can only bind a Tailscale address once Tailscale is up, so after a reboot rerun this script if it is not.
#
# Never touches a container it did not create (label cadence.managed=serve). The container runs as 99:100 like the
# others, restart=unless-stopped, and `docker stop` shuts serve down cleanly (an approved request it was running is
# queued again on the next start; anything already placed counts as existing).
set -euo pipefail

case "${1:-}" in
  "") APPLY=0 ;;
  --apply) APPLY=1 ;;
  *) echo "usage: $0 [--apply]" >&2; exit 2 ;;
esac
[ $# -le 1 ] || { echo "usage: $0 [--apply]" >&2; exit 2; }

APPDATA=${CADENCE_APPDATA:-/mnt/cache/appdata/cadence}
LIBRARY=${CADENCE_HOST_LIBRARY:-/mnt/user/Movies_TV/Music}
STAGING=${CADENCE_HOST_STAGING:-/mnt/user/Movies_TV/_fetch_staging}
SLSKD_DOWNLOADS=/mnt/user/Movies_TV/_slskd/downloads   # mounted read-only when it exists
TRASH=${CADENCE_HOST_TRASH:-/mnt/user/Movies_TV/_quarantine/cadence-trash}   # quarantine for lossy files, mounted at /trash when it exists
PODCASTS=${CADENCE_HOST_PODCASTS:-/mnt/user/Movies_TV/Podcasts}   # podcast files, kept apart from the music library; mounted at /podcasts when it exists
DSD=${CADENCE_HOST_DSD:-/mnt/user/Movies_TV/Music_DSD}  # the DSD copy for the HiBy (outside the library); mounted
                                                        # read-write as /dsd (CADENCE_DSD_DIR) when it exists
IMAGE=${CADENCE_IMAGE:-ytdlp-fallback:local}
# Host address:port pairs to publish 8765 on: CADENCE_PUBLISH, else the ones the running (or stopped) serve container
# already has, so a redeploy keeps its addresses without any written into this script.
PUBLISH=${CADENCE_PUBLISH:-$(docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' cadence-serve 2>/dev/null || true)}
PUBLISH=$(echo $PUBLISH | sed -E "s/(^| ):/\1/g")  # an all-addresses binding has no HostIp
[ -n "$PUBLISH" ] || { echo 'FAIL: set CADENCE_PUBLISH to the host address:port pairs to publish on, e.g. "192.168.1.10:8765"' >&2; exit 2; }
NAME=cadence-serve
LABEL=cadence.managed=serve

fail() { echo "FAIL: $*" >&2; exit 2; }
ok() { echo "ok:   $*"; }

[ -f "$APPDATA/cadence.env" ] || fail "missing $APPDATA/cadence.env (see the header)"
[ "$(stat -c %a "$APPDATA/cadence.env")" = 600 ] || fail "$APPDATA/cadence.env must be chmod 600"
grep -Eq '^CADENCE_API_KEY=.{24,}$' "$APPDATA/cadence.env" || fail "CADENCE_API_KEY in cadence.env must be 24+ characters"
[ -f "$APPDATA/secrets/token.json" ] || fail "missing $APPDATA/secrets/token.json (the Tidal session)"
for d in "$LIBRARY" "$STAGING"; do [ -d "$d" ] || fail "missing directory $d"; done
ok "secrets present (values not read)"

DB=$(sed -n 's/^CADENCE_DB=//p' "$APPDATA/cadence.env" | tail -1)
DB=${DB:-/app/data/cadence.db}
case "$DB" in /app/*) ;; *) fail "CADENCE_DB must be under /app (the mounted $APPDATA), got $DB" ;; esac
HOST_DB="$APPDATA/${DB#/app/}"
[ -f "$HOST_DB" ] || fail "no ledger at $HOST_DB; refusing to start one from scratch (set CADENCE_DB in cadence.env)"
ok "ledger $HOST_DB"

docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "image $IMAGE not found"
if docker inspect "$NAME" >/dev/null 2>&1 && \
   [ "$(docker inspect -f '{{ index .Config.Labels "cadence.managed" }}' "$NAME")" != serve ]; then
  fail "a container named $NAME exists that this script did not create; remove or rename it first"
fi

run_once() {  # a throw-away container with the same user, mounts and environment as serve
  docker run --rm -i --entrypoint "" --user 99:100 -e HOME=/tmp -e PYTHONPATH=/app/.pydeps:/app \
    -e CADENCE_TIDAL_TOKEN=/app/secrets/token.json -e CADENCE_DB="$DB" \
    -e CADENCE_LIBRARY=/library -e CADENCE_STAGING=/staging \
    -v "$APPDATA:/app" -v "$LIBRARY:/library:ro" "$IMAGE" "$@"
}

# Preflight inside the image: Python, dependencies, ffmpeg, and the ledger's schema (opened read-only).
run_once python3 - "$DB" <<'EOF' || fail "preflight in $IMAGE failed (above)"
import shutil, sqlite3, sys
assert sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}: Cadence needs 3.11 or newer"
import mutagen, tidalapi  # noqa: F401
from cadence.ledger import db
for tool in ("ffmpeg", "ffprobe"):
    assert shutil.which(tool), f"{tool} is not on PATH in the image"
conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
current, todo = db.pending(conn)
print(f"ok:   Python {sys.version.split()[0]}, tidalapi {tidalapi.__version__}, mutagen {mutagen.version_string}, "
      "ffmpeg found")
print(f"ok:   schema v{current}" + (f"; migrations {todo[0]}-{todo[-1]} will be applied (after a backup)" if todo
                                   else ", up to date"))
EOF

ports=()
for p in $PUBLISH; do ports+=(-p "$p:8765"); done
mounts=(-v "$APPDATA:/app" -v "$LIBRARY:/library" -v "$STAGING:/staging")
[ -d "$SLSKD_DOWNLOADS" ] && mounts+=(-v "$SLSKD_DOWNLOADS:/slskd-downloads:ro")
trashenv=()
if [ -d "$TRASH" ]; then mounts+=(-v "$TRASH:/trash"); trashenv=(-e CADENCE_TRASH=/trash); fi
podenv=()
if [ -d "$PODCASTS" ]; then mounts+=(-v "$PODCASTS:/podcasts"); podenv=(-e CADENCE_PODCASTS=/podcasts); fi
case "$DSD/" in "$LIBRARY"/*) fail "CADENCE_HOST_DSD ($DSD) must be outside the library ($LIBRARY)" ;; esac
[ -d "$DSD" ] && mounts+=(-v "$DSD:/dsd" -e CADENCE_DSD_DIR=/dsd)

if [ $APPLY = 0 ]; then
  echo "checks passed. --apply would: migrate the ledger (backed up first), then (re)start $NAME publishing $PUBLISH"
  exit 0
fi

# Stop the old server before migrating, so old code never writes to a ledger the new code has migrated. (A fetch
# running in another container should be finished first: check `docker ps` before --apply.)
docker rm -f "$NAME" >/dev/null 2>&1 || true
run_once python3 -m cadence init

docker run -d --name "$NAME" --label "$LABEL" --restart unless-stopped --entrypoint "" --user 99:100 \
  -e HOME=/tmp -e PYTHONPATH=/app/.pydeps:/app -e PYTHONUNBUFFERED=1 \
  -e CADENCE_TIDAL_TOKEN=/app/secrets/token.json -e CADENCE_DB="$DB" \
  -e CADENCE_LIBRARY=/library -e CADENCE_STAGING=/staging ${trashenv[@]+"${trashenv[@]}"} ${podenv[@]+"${podenv[@]}"} \
  --env-file "$APPDATA/cadence.env" \
  "${mounts[@]}" "${ports[@]}" \
  --health-cmd 'python3 -c "import urllib.request; urllib.request.urlopen(\"http://127.0.0.1:8765/healthz\", timeout=5)"' \
  --health-interval 60s --health-retries 3 \
  --log-opt max-size=10m --log-opt max-file=3 \
  "$IMAGE" python3 -m cadence serve --bind 0.0.0.0 --port 8765 >/dev/null

for i in $(seq 1 30); do
  docker exec "$NAME" python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8765/healthz", timeout=2)' \
    >/dev/null 2>&1 && break
  [ "$i" = 30 ] && { echo "$NAME did not answer /healthz within 60 s: docker logs $NAME" >&2; exit 1; }
  sleep 2
done
echo "started $NAME on $PUBLISH. Logs: docker logs -f $NAME"
