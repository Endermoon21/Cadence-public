#!/bin/bash
# Every 3 days (cron on Unraid, see /etc/cron.d/root): retry the held lossy tracks for a lossless copy.
# One soulseek-first run: each held track is asked of Soulseek first (no Tidal contact), and only the misses go to Tidal.
# Only lossless results are ever placed: `fetch --retry-held` never writes a lossy file to the library. A lossy answer
# leaves the held copy in staging exactly as it was.
#   retry-held.sh            dry run: plans only, downloads nothing
#   retry-held.sh --execute  really fetch (what cron runs)
# Goes through cadence-job.sh, so the same container, mounts, Tidal gate and failure alert apply.
set -uo pipefail
JOB=/mnt/cache/appdata/cadence/deploy/cadence/cadence-job.sh
case "${1:-}" in
  "") X="" ;;
  --execute) X="--execute" ;;
  *) echo "usage: $0 [--execute]" >&2; exit 2 ;;
esac
echo "== retry-held (soulseek first, then Tidal) $(date -u +%FT%TZ) ${X:-(dry run)}"
"$JOB" fetch --retry-held --source soulseek-first $X
code=$?
echo "== retry-held done: exit=$code"
exit $code
