#!/bin/bash
# `register` signs this runner up with GitHub (once, RUNNER_TOKEN in the environment); anything else runs it.
# The sign-up is kept in the /state volume, so a rebuilt container carries on as the same runner.
set -euo pipefail
cd /home/runner
FILES=(.runner .credentials .credentials_rsaparams)

if [ "${1:-}" = register ]; then
  ./config.sh --unattended --replace --url "${RUNNER_URL:?}" --token "${RUNNER_TOKEN:?}" --name "${RUNNER_NAME:?}" \
    --labels "${RUNNER_LABELS:?}" --work _work
  cp -p "${FILES[@]}" /state/
  exit 0
fi

[ -f /state/.runner ] || { echo "not registered yet: run deploy/runner/setup.sh" >&2; sleep 30; exit 1; }
for f in "${FILES[@]}"; do cp -p "/state/$f" .; done
exec ./run.sh
