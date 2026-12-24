#!/bin/bash
# Put the check runners on this machine, or update them: build the image, sign up any runner that isn't yet, start them.
# The first run needs a registration token (README.md says where to get one); it's only used here and never saved.
set -euo pipefail
cd "$(dirname "$0")"

docker compose build
for r in runner-1 runner-2 runner-3; do
  if docker compose run --rm -T --entrypoint test "$r" -f /state/.runner </dev/null; then continue; fi
  if [ -z "${RUNNER_TOKEN:-}" ]; then read -rsp "Registration token: " RUNNER_TOKEN; echo; fi
  export RUNNER_TOKEN
  docker compose run --rm -T -e RUNNER_TOKEN "$r" register
done
docker compose up -d
docker compose ps
