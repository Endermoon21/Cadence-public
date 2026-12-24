#!/usr/bin/env bash
# Build the whole docs site into site/public. The Docker image (site/Dockerfile) and GitHub's pull request check both
# run it, so what is checked is what is published. Needs python3, git, and Node 22.22 or newer.
set -euo pipefail

QUARTZ_VERSION=v5.6.0
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# the vault is outside the repository on purpose: Quartz skips git-ignored files
python3 "$root/site/build_site.py" --out "$work/vault"

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$QUARTZ_VERSION" \
  https://github.com/jackyzha0/quartz.git "$work/quartz"
cp -R "$root/site/quartz/static/." "$work/quartz/quartz/static/"
cp "$root/site/quartz/styles/custom.scss" "$work/quartz/quartz/styles/custom.scss"

cd "$work/quartz"
npm ci --no-audit --no-fund
npx quartz plugin install --config "$root/site/quartz.config.yaml"
python3 "$root/site/patch_graph.py" "$work/quartz"
npx quartz build --config "$root/site/quartz.config.yaml" --directory "$work/vault" --output "$root/site/public"
