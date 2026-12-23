#!/bin/sh
# The scheduled jobs of a compose install (the `jobs` service): the same commands deploy/cadence/cadence-job.sh runs
# from Unraid User Scripts. Each runs once a day after its time (so one missed while the container was down is made up
# on the next start), health every 15 minutes. A failed job is recorded and alerted like cadence-job.sh does; exit 3
# (Tidal gate paused) and 4 (another fetch running) are normal and not alerted.
#
#   backup 03:15   scan --execute 03:45   for-you --refresh 05:00   watch 06:00   digest --send 08:00   health --send every 15 min
#
# for-you only runs when CADENCE_LISTENBRAINZ_TOKEN is set (it picks new music from what you play; downloads nothing).
# digest and health only run when CADENCE_NTFY_URL and CADENCE_NTFY_TOPIC are set (they have nowhere to send to).
# Times follow the container's TZ (CADENCE_TZ in .env). Override a time with e.g. CADENCE_JOB_BACKUP_AT=0230;
# set CADENCE_JOBS=off to make this container idle (jobs are then yours to schedule).
set -u

STAMPS=${CADENCE_STAMPS:-/data/.scheduler}   # on the data volume, so a restart does not repeat the day's jobs
mkdir -p "$STAMPS"
[ "${CADENCE_JOBS:-on}" = off ] && { echo "scheduler: CADENCE_JOBS=off, idling"; exec sleep infinity; }

run_job() {  # run_job NAME ARGS...: run `cadence ARGS`, alerting on failure
  name=$1; shift
  echo "scheduler: $(date '+%F %T') cadence $*"
  python -m cadence "$@"
  code=$?
  case $code in
    0|3|4) return 0 ;;
  esac
  echo "scheduler: cadence $* exited $code; recording it" >&2
  [ "$name" = health ] || python -m cadence health --record-failure "$name:$code" --send >/dev/null 2>&1 || true
}

ntfy_on() { [ -n "${CADENCE_NTFY_URL:-}" ] && [ -n "${CADENCE_NTFY_TOPIC:-}" ]; }

daily() {  # daily NAME HHMM ARGS...: once a day, any time after HHMM
  name=$1 at=$2; shift 2
  now=$(date +%H%M); today=$(date +%F)
  [ "$now" -ge "$at" ] || return 0
  [ "$(cat "$STAMPS/$name" 2>/dev/null)" = "$today" ] && return 0
  echo "$today" > "$STAMPS/$name"   # stamp first: a job that crashes the container must not loop
  run_job "$name" "$@"
}

every_15_min() {
  last=$(cat "$STAMPS/health" 2>/dev/null || echo 0); now=$(date +%s)
  [ $((now - last)) -ge 900 ] || return 0
  echo "$now" > "$STAMPS/health"
  run_job health health --send
}

date +%s > "$STAMPS/health"   # the first health check is 15 min after start, when serve is up
echo "scheduler: started ($(date '+%F %T %Z'))"
while :; do
  daily backup  "${CADENCE_JOB_BACKUP_AT:-0315}"  backup
  daily scan    "${CADENCE_JOB_SCAN_AT:-0345}"    scan --execute
  [ -n "${CADENCE_LISTENBRAINZ_TOKEN:-}" ] && daily for-you "${CADENCE_JOB_FOR_YOU_AT:-0500}" for-you --refresh
  daily watch   "${CADENCE_JOB_WATCH_AT:-0600}"   watch
  ntfy_on && daily digest "${CADENCE_JOB_DIGEST_AT:-0800}" digest --send
  ntfy_on && every_15_min
  sleep 60
done
