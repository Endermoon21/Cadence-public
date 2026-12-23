#!/bin/bash
# Run one Cadence command on a schedule (Unraid User Scripts), in a throw-away container with the same user, mounts
# and environment as cadence-serve, so it works even when serve is down. A failure is logged and alerted:
# `cadence health --record-failure JOB:EXIT --send` (exit 3 = Tidal gate paused and 4 = another fetch running are
# normal and not alerted). `card progress` (the Mac card helper's live progress, every few seconds) is best effort: it is
# never recorded or alerted whatever its exit code, and it goes through `docker exec cadence-serve` when serve is running
# (no new container for each call), else through the throw-away container like everything else.
#
#   cadence-job.sh backup                    daily   (keeps the newest 14 in /app/data/backups)
#   cadence-job.sh scan --execute            nightly (records files added by hand; the library is mounted read-only)
#   cadence-job.sh for-you --refresh         daily   (picks new music from what you play; needs CADENCE_LISTENBRAINZ_TOKEN)
#   cadence-job.sh watch                     daily   (offers new releases of followed artists; downloads nothing)
#   cadence-job.sh digest --send             daily
#   cadence-job.sh health --send             every 15 min (set CADENCE_HEALTH_URL in cadence.env to check serve)
#
# fetch --execute and upgrade --execute stay manual (the owner's go-ahead is per run).
set -uo pipefail

[ $# -ge 1 ] || { echo "usage: $0 COMMAND [ARGS...]" >&2; exit 2; }
APPDATA=${CADENCE_APPDATA:-/mnt/cache/appdata/cadence}
LIBRARY=${CADENCE_HOST_LIBRARY:-/mnt/user/Movies_TV/Music}
STAGING=${CADENCE_HOST_STAGING:-/mnt/user/Movies_TV/_fetch_staging}
IMAGE=${CADENCE_IMAGE:-ytdlp-fallback:local}
DB=$(sed -n 's/^CADENCE_DB=//p' "$APPDATA/cadence.env" 2>/dev/null | tail -1)
DB=${DB:-/app/data/cadence.db}

case "$1" in  # only fetch-like commands get the library writable
  fetch|upgrade|grab|requests) LIB_MODE=rw ;;
  *) LIB_MODE=ro; case "$1 ${2:-}" in "artist merge"|"get-album "*|"trash move"|"trash restore") LIB_MODE=rw ;; esac ;;  # these write files (dry run by default); trash list|show|empty keep it ro
esac

SLSKD_DOWNLOADS=${CADENCE_HOST_SLSKD_DOWNLOADS:-/mnt/user/Movies_TV/_slskd/downloads}
TRASH=${CADENCE_HOST_TRASH:-/mnt/user/Movies_TV/_quarantine/cadence-trash}
extra=()
[ "$1" = trash ] && [ -d "$TRASH" ] && extra+=(-v "$TRASH:/trash" -e CADENCE_TRASH=/trash)  # only `cadence trash ...` gets the quarantine folder, read-write
[ -d "$SLSKD_DOWNLOADS" ] && extra+=(-v "$SLSKD_DOWNLOADS:/slskd-downloads:ro")  # CADENCE_SLSKD_DOWNLOADS=/slskd-downloads
case "$1 ${2:-}" in  # the Mac card helper sends the albums on the card on stdin
  "card plugged"|"card albums") extra+=(-i) ;;
esac

job() {
  docker run --rm --entrypoint "" --user 99:100 -e HOME=/tmp -e PYTHONPATH=/app/.pydeps:/app -e PYTHONUNBUFFERED=1 \
    -e CADENCE_TIDAL_TOKEN=/app/secrets/token.json -e CADENCE_DB="$DB" \
    -e CADENCE_LIBRARY=/library -e CADENCE_STAGING=/staging \
    --env-file "$APPDATA/cadence.env" \
    -v "$APPDATA:/app" -v "$LIBRARY:/library:$LIB_MODE" -v "$STAGING:/staging" "${extra[@]}" \
    "$IMAGE" python3 -m cadence "$@"
}

progress=0
[ "$1 ${2:-}" = "card progress" ] && progress=1
if [ $progress = 1 ] && [ -n "$(docker ps -q --filter name='^cadence-serve$' --filter status=running 2>/dev/null)" ]; then
  docker exec cadence-serve python3 -m cadence "$@"
  code=$?
else
  job "$@"
  code=$?
fi
if [ "$1" = health ]; then
  exit $code  # health reports its own problems
fi
if [ $progress = 1 ]; then
  exit $code  # a lost progress figure is not worth a failure event or a notification
fi
case $code in
  0|3|4) exit $code ;;
esac
echo "cadence $1 exited $code; recording it and alerting" >&2
job health --record-failure "$1:$code" --send >/dev/null || true
exit $code
