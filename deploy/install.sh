#!/bin/bash
# Put Cadence on a new server: one command, safe to run again (running it again is also how you update).
#
#   git clone https://github.com/Endermoon21/cadence && cd cadence
#   deploy/install.sh --library /mnt/music --tidal-token ~/token.json
#
# It checks Docker, creates the folders and a private .env (with a fresh API key), builds the image, creates or
# migrates the ledger, and starts serve (:8765), the web UI (:8484) and the scheduled jobs. Nothing outside the folders
# below and Docker is touched. A second run keeps your .env, secrets, ledger and library, rebuilds the image from the
# current checkout and restarts what changed.
#
#   --root DIR           where Cadence keeps its state (default ~/cadence-data):
#                          data/ (the ledger, backups, covers)  secrets/  staging/  trash/  podcasts/  music-dsd/
#   --library DIR        your lossless music folder (default ROOT/music). It must exist, be on a filesystem with hard
#                        links, and be writable by --uid. Staging is best on the same disk (--staging DIR).
#   --staging DIR        where downloads land first (default ROOT/staging)
#   --bind ADDR          local (127.0.0.1, default) | lan (0.0.0.0, every interface) | tailscale | an IP address.
#                        The web UI has no login: never expose it to the internet.
#   --tidal-token FILE   a tidal-dl-ng token.json (log in with tidal-dl-ng once, on any machine); copied to secrets/
#   --ledger FILE        start from an existing ledger (e.g. data/cadence.db from the old server); refused if this
#                        server already has one. The library must be mounted at the same place inside the container
#                        (it always is: /library), so the paths in the ledger stay valid.
#   --with-soulseek      also run slskd behind a VPN kill switch (gluetun). Needs a WireGuard VPN account; put the
#                        details in the shell (WIREGUARD_PRIVATE_KEY, WIREGUARD_ADDRESSES, SLSKD_SLSK_USERNAME,
#                        SLSKD_SLSK_PASSWORD) or in ROOT/secrets/gluetun.env and slskd.env, then run this again.
#   --uid N --gid N      run the containers as this user (default: you; 1000 when run as root)
#   --tz ZONE            time zone of the scheduled jobs (default UTC), e.g. Europe/London
#   --no-build           use the cadence:local image as it is (built or loaded by you), do not build
#   --no-start           everything except starting the containers
#   -h, --help
set -euo pipefail

cd "$(dirname "$0")/.."
REPO=$PWD

die() { echo "install: $*" >&2; exit 1; }
say() { echo "==> $*"; }
warn() { echo "warning: $*" >&2; }

ROOT="" LIBRARY="" STAGING="" BIND="" TIDAL_TOKEN="" LEDGER="" SOULSEEK=0 UID_="" GID_="" TZ_="" START=1 BUILD=1
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT=${2:?}; shift ;;
    --library) LIBRARY=${2:?}; shift ;;
    --staging) STAGING=${2:?}; shift ;;
    --bind) BIND=${2:?}; shift ;;
    --tidal-token) TIDAL_TOKEN=${2:?}; shift ;;
    --ledger) LEDGER=${2:?}; shift ;;
    --with-soulseek) SOULSEEK=1 ;;
    --uid) UID_=${2:?}; shift ;;
    --gid) GID_=${2:?}; shift ;;
    --tz) TZ_=${2:?}; shift ;;
    --no-build) BUILD=0 ;;
    --no-start) START=0 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d' | cut -c3-; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
  shift
done

# ---------------------------------------------------------------- Docker
command -v docker >/dev/null || die "Docker is not installed. On Debian/Ubuntu: https://docs.docker.com/engine/install/ (then run this again)."
docker compose version >/dev/null 2>&1 || die "the 'docker compose' plugin is missing (Docker Engine 23+ includes it): https://docs.docker.com/compose/install/linux/"
docker info >/dev/null 2>&1 || die "cannot talk to the Docker daemon. Is it running, and is your user in the 'docker' group (or run this with sudo)?"

# ---------------------------------------------------------------- .env helpers
ENV_FILE=$REPO/.env
env_get() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -1 || true; }
env_set() {  # env_set KEY VALUE: replace the line, or add it. VALUE may hold any character but a newline.
  local tmp; tmp=$(mktemp "$REPO/.env.XXXXXX")
  if grep -q "^$1=" "$ENV_FILE" 2>/dev/null; then
    K=$1 V=$2 awk 'BEGIN{FS=OFS="="; k=ENVIRON["K"]; v=ENVIRON["V"]} $1==k {print k "=" v; next} {print}' "$ENV_FILE" > "$tmp"
  else
    { cat "$ENV_FILE" 2>/dev/null; echo "$1=$2"; } > "$tmp"
  fi
  chmod 600 "$tmp"; mv "$tmp" "$ENV_FILE"
}
env_default() { [ -n "$(env_get "$1")" ] || env_set "$1" "$2"; }   # only when the key has no value yet
rand() { od -An -N"${1:-24}" -tx1 /dev/urandom | tr -d ' \n'; }       # 2 hex characters per byte
real_path() { (cd "$1" 2>/dev/null && pwd -P) || echo "$1"; }

# ---------------------------------------------------------------- the .env file
FIRST=0
if [ ! -f "$ENV_FILE" ]; then
  FIRST=1
  say "creating .env (private, never committed)"
  (umask 077; : > "$ENV_FILE")
  env_set CADENCE_API_KEY "$(rand 24)"
fi
chmod 600 "$ENV_FILE"

[ -n "$ROOT" ] && env_set CADENCE_ROOT "$(mkdir -p "$ROOT" && real_path "$ROOT")"
env_default CADENCE_ROOT "$HOME/cadence-data"
ROOT=$(env_get CADENCE_ROOT)
case "$ROOT" in /*) ;; *) die "CADENCE_ROOT in .env must be an absolute path, got $ROOT" ;; esac

UID_SET=0; { [ -n "$UID_" ] || [ -n "$GID_" ]; } && UID_SET=1
if [ -z "$UID_" ]; then UID_=${SUDO_UID:-$(id -u)}; [ "$UID_" != 0 ] || UID_=1000; fi
if [ -z "$GID_" ]; then GID_=${SUDO_GID:-$(id -g)}; [ "$GID_" != 0 ] || GID_=1000; fi
if [ "$FIRST" = 1 ] || [ "$UID_SET" = 1 ]; then env_set CADENCE_UID "$UID_"; env_set CADENCE_GID "$GID_"; fi
UID_=$(env_get CADENCE_UID); GID_=$(env_get CADENCE_GID)

[ -n "$TZ_" ] && env_set CADENCE_TZ "$TZ_"
env_default CADENCE_TZ UTC
[ -n "$LIBRARY" ] && env_set CADENCE_LIBRARY_DIR "$(real_path "$LIBRARY")"
[ -n "$STAGING" ] && env_set CADENCE_STAGING_DIR "$(real_path "$STAGING")"

BIND_FLAG=$BIND
if [ -n "$BIND" ]; then
  case "$BIND" in
    local) BIND=127.0.0.1 ;;
    lan) BIND=0.0.0.0 ;;
    tailscale) command -v tailscale >/dev/null || die "--bind tailscale: tailscale is not installed here"
               BIND=$(tailscale ip -4 | head -1); [ -n "$BIND" ] || die "tailscale has no IPv4 address (is it up?)" ;;
    *.*.*.*) ;;
    *) die "--bind takes local, lan, tailscale or an IPv4 address, got $BIND" ;;
  esac
  env_set CADENCE_BIND "$BIND"
fi
env_default CADENCE_BIND 127.0.0.1
BIND=$(env_get CADENCE_BIND)

# the address a phone should use (for the Approve / Reject buttons in ntfy messages)
host_ip() {
  case "$BIND" in
    0.0.0.0) hostname -I 2>/dev/null | awk '{print $1}' ;;
    *) echo "$BIND" ;;
  esac
}
PUBLIC=$(env_get CADENCE_PUBLIC_URL)
if [ -z "$PUBLIC" ] || { [ -n "$BIND_FLAG" ] && printf '%s' "$PUBLIC" | grep -Eq '^http://[0-9.]+:8765$'; }; then
  env_set CADENCE_PUBLIC_URL "http://$(host_ip || true):8765"
  [ "$(env_get CADENCE_PUBLIC_URL)" != "http://:8765" ] || env_set CADENCE_PUBLIC_URL "http://127.0.0.1:8765"
fi

if [ "$FIRST" = 1 ]; then
  cat >> "$ENV_FILE" <<'TXT'

# Optional: uncomment and fill in. `docker compose up -d` applies a change. Every variable is listed in .env.example
# and docs/PROJECT.md section 10 (paths are fixed by compose.yaml, so leave CADENCE_DB / CADENCE_LIBRARY / ... alone).
#CADENCE_CONTACT=you@example.com           # sent in the MusicBrainz User-Agent
#CADENCE_NTFY_URL=https://ntfy.example.com
#CADENCE_NTFY_TOPIC=cadence
#CADENCE_NTFY_TOKEN=
#CADENCE_MA_URL=                           # Music Assistant, Jellyfin, Navidrome, Home Assistant hooks
#CADENCE_JELLYFIN_URL=
#CADENCE_NAVIDROME_URL=
#CADENCE_HA_WEBHOOK=
#CADENCE_LLM_URL=
TXT
fi

# ---------------------------------------------------------------- folders
LIB=$(env_get CADENCE_LIBRARY_DIR); LIB=${LIB:-$ROOT/music}
STG=$(env_get CADENCE_STAGING_DIR); STG=${STG:-$ROOT/staging}
say "folders under $ROOT"
mkdir -p "$ROOT/data" "$ROOT/secrets" "$ROOT/trash" "$ROOT/podcasts" "$ROOT/music-dsd" \
         "$ROOT/slskd/app" "$ROOT/slskd/downloads" "$ROOT/slskd/incomplete"
for d in "$LIB" "$STG"; do
  [ -d "$d" ] || { [ "$d" = "$ROOT/music" ] || [ "$d" = "$ROOT/staging" ] || die "$d does not exist (create it, or change it in .env)"; mkdir -p "$d"; }
done
chmod 700 "$ROOT/secrets"
if [ "$(id -u)" = 0 ]; then
  chown "$UID_:$GID_" "$ROOT" "$ROOT/data" "$ROOT/secrets" "$ROOT/trash" "$ROOT/podcasts" "$ROOT/music-dsd" "$STG"
  chown -R "$UID_:$GID_" "$ROOT/slskd"
  [ "$LIB" != "$ROOT/music" ] || chown "$UID_:$GID_" "$LIB"
fi
for d in "$LIB" "$STG" "$ROOT/data"; do
  [ "$(id -u)" != 0 ] || continue
  [ -w "$d" ] || [ "$UID_" != "$(id -u)" ] || warn "$d is not writable by you; Cadence (uid $UID_) needs write access there"
done
case "$ROOT/music-dsd/" in "$LIB"/*) die "the DSD folder $ROOT/music-dsd is inside the library $LIB; set CADENCE_DSD_HOST_DIR in .env to a folder outside it" ;; esac

# ---------------------------------------------------------------- secrets and the ledger
if [ -n "$TIDAL_TOKEN" ]; then
  [ -f "$TIDAL_TOKEN" ] || die "--tidal-token: no such file $TIDAL_TOKEN"
  install -m 600 "$TIDAL_TOKEN" "$ROOT/secrets/token.json"
  [ "$(id -u)" != 0 ] || chown "$UID_:$GID_" "$ROOT/secrets/token.json"
  say "Tidal session installed in secrets/token.json"
fi
if [ -n "$LEDGER" ]; then
  [ -f "$LEDGER" ] || die "--ledger: no such file $LEDGER"
  [ ! -e "$ROOT/data/cadence.db" ] || die "--ledger: $ROOT/data/cadence.db already exists; this server's ledger is never overwritten"
  cp "$LEDGER" "$ROOT/data/cadence.db"; chmod 600 "$ROOT/data/cadence.db"
  [ "$(id -u)" != 0 ] || chown "$UID_:$GID_" "$ROOT/data/cadence.db"
  say "ledger copied in (it is migrated to this release's schema, after a backup, the first time Cadence starts)"
fi

if [ "$SOULSEEK" = 1 ]; then
  say "Soulseek (slskd behind gluetun)"
  S=$ROOT/secrets
  [ -f "$S/gluetun.env" ] || (umask 077; cat > "$S/gluetun.env" <<TXT
WIREGUARD_PRIVATE_KEY=${WIREGUARD_PRIVATE_KEY:-}
WIREGUARD_ADDRESSES=${WIREGUARD_ADDRESSES:-}
TXT
)
  [ -f "$S/slskd.env" ] || (umask 077; cat > "$S/slskd.env" <<TXT
SLSKD_SLSK_USERNAME=${SLSKD_SLSK_USERNAME:-}
SLSKD_SLSK_PASSWORD=${SLSKD_SLSK_PASSWORD:-}
SLSKD_USERNAME=cadence
SLSKD_PASSWORD=$(rand 12)
SLSKD_API_KEY=role=ReadWrite;cidr=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32;$(rand 20)
TXT
)
  file_set() {  # file_set FILE KEY VALUE: replace KEY= in FILE (the value comes from the shell; never printed)
    K=$2 V=${3//\$/\$\$} awk 'BEGIN{FS=OFS="="; k=ENVIRON["K"]; v=ENVIRON["V"]} $1==k {print k "=" v; next} {print}' "$1" > "$1.new" && chmod 600 "$1.new" && mv "$1.new" "$1"
  }
  [ -z "${WIREGUARD_PRIVATE_KEY:-}" ] || file_set "$S/gluetun.env" WIREGUARD_PRIVATE_KEY "$WIREGUARD_PRIVATE_KEY"
  [ -z "${WIREGUARD_ADDRESSES:-}" ] || file_set "$S/gluetun.env" WIREGUARD_ADDRESSES "$WIREGUARD_ADDRESSES"
  [ -z "${SLSKD_SLSK_USERNAME:-}" ] || file_set "$S/slskd.env" SLSKD_SLSK_USERNAME "$SLSKD_SLSK_USERNAME"
  [ -z "${SLSKD_SLSK_PASSWORD:-}" ] || file_set "$S/slskd.env" SLSKD_SLSK_PASSWORD "$SLSKD_SLSK_PASSWORD"
  GKEY=$(cat "$S/gluetun-api.key" 2>/dev/null || true)
  [ -n "$GKEY" ] || { GKEY=$(rand 16); (umask 077; echo "$GKEY" > "$S/gluetun-api.key"); }
  (umask 077; cat > "$S/gluetun-auth.toml" <<TXT
[[roles]]
name = "cadence"
routes = ["GET /v1/vpn/status", "GET /v1/publicip/ip"]
auth = "apikey"
apikey = "$GKEY"
TXT
)
  chmod 600 "$S"/*.env "$S/gluetun-api.key" "$S/gluetun-auth.toml"
  [ "$(id -u)" != 0 ] || chown -R "$UID_:$GID_" "$S"
  SKEY=$(sed -n 's/^SLSKD_API_KEY=//p' "$S/slskd.env" | awk -F';' '{print $NF}')
  env_set CADENCE_FALLBACKS soulseek
  env_set CADENCE_SLSKD_URL http://gluetun:5030
  env_set CADENCE_SLSKD_API_KEY "$SKEY"
  env_set CADENCE_GLUETUN_URL http://gluetun:8000
  env_set CADENCE_GLUETUN_API_KEY "$GKEY"
  missing=""
  for v in WIREGUARD_PRIVATE_KEY WIREGUARD_ADDRESSES; do [ -n "$(sed -n "s/^$v=//p" "$S/gluetun.env")" ] || missing="$missing $v"; done
  for v in SLSKD_SLSK_USERNAME SLSKD_SLSK_PASSWORD; do [ -n "$(sed -n "s/^$v=//p" "$S/slskd.env")" ] || missing="$missing $v"; done
  if [ -z "$missing" ]; then env_set COMPOSE_PROFILES soulseek
  else
    sed -i.bak '/^COMPOSE_PROFILES=/d' "$ENV_FILE" && rm -f "$ENV_FILE.bak"
    warn "Soulseek is configured but not started: fill in$missing (in $S/gluetun.env and $S/slskd.env), then run deploy/install.sh --with-soulseek again."
  fi
fi

# ---------------------------------------------------------------- build, migrate, start
dc() { docker compose "$@"; }
if [ "$BUILD" = 1 ]; then say "building the image"; dc build --quiet; fi
say "creating / migrating the ledger"
dc run --rm --no-deps -T serve python -m cadence init
[ "$START" = 1 ] || { say "built and initialised; not started (--no-start). Start with: docker compose up -d"; exit 0; }

say "starting"
dc up -d --remove-orphans
say "waiting for serve and the web UI to answer"
for i in $(seq 1 60); do
  s=$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -q serve)" 2>/dev/null || true)
  w=$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -q web)" 2>/dev/null || true)
  [ "$s" = healthy ] && [ "$w" = healthy ] && break
  [ "$i" = 60 ] && { dc ps; die "not healthy after 2 minutes (serve=$s web=$w). See: docker compose logs --tail 50 serve web"; }
  sleep 2
done

H=$(host_ip || true); [ -n "$H" ] || H=127.0.0.1
echo
echo "Cadence is running."
echo "  web UI      http://$H:8484"
echo "  serve/API   http://$H:8765   (API key: $ENV_FILE, CADENCE_API_KEY)"
echo "  state       $ROOT      library $LIB"
[ -s "$ROOT/secrets/token.json" ] || warn "no Tidal session yet: copy a tidal-dl-ng token.json to $ROOT/secrets/token.json (or run this again with --tidal-token FILE). Browsing works without it; catalogue sync and Tidal downloads do not."
echo
echo "Next: bring in your library with   docker compose exec serve python -m cadence scan --execute"
echo "      any command              docker compose exec serve python -m cadence --help"
echo "      update later             git pull && deploy/install.sh"
