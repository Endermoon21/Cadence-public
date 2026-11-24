#!/bin/bash
# Copy Cadence's card copy (built on Unraid by `cadence card build --execute`) onto the player's microSD
# whenever that card is mounted on the Mac. Run by launchd (cadence-card-sync.plist, StartOnMount); also by hand.
#
#   cadence-card-sync.sh --init "/Volumes/NO NAME"   mark this card as the player card (once; writes one small
#                                                    file, .cadence-card, at its root; also forgets the saved
#                                                    state of earlier passes, see below)
#   cadence-card-sync.sh                             copy to every mounted card that carries that mark
#   cadence-card-sync.sh --dry-run                   show what would be copied
#   cadence-card-sync.sh --migrate                   report only: what taking over your existing Music/ would change
#   cadence-card-sync.sh --migrate --execute         do that takeover (see Migrate below)
#
# Everything Cadence copies goes into one folder on the card, Music/ by default (CARD_DEST in the config; CARD_DEST=""
# means the card root). Cadence builds Artist/Album/... without a Music/ prefix, so this keeps it in the folder that
# already holds your own music. CARD_DEST must be a plain relative path (no leading /, no .. part, no backslash); if it
# is not, nothing is done and you are told.
#
# It only ever writes to a volume with the mark, so plugging in another drive does nothing. It is a sync: files Cadence
# put on the card earlier whose albums are no longer chosen are removed (and empty folders it leaves behind). It only
# ever removes a file that Cadence made (listed in its state) and that is still exactly the size it made, and only
# inside the destination folder; anything else on the card, such as your own Podcasts/ folder, is never touched. A file
# you changed is left and logged. A file the state does not list (see below) is updated but never removed just for not
# being listed.
# If one pass would remove more than half and more than 25 files of what Cadence put there (or the new state is
# empty) it removes nothing and says so: run `cadence-card-sync.sh --prune-all` by hand once you have checked the log. PRUNE=0 in the config turns
# removal off (files are then only listed). With --dry-run nothing is copied or removed; the log says what would be.
#
# Your files are never overwritten by a normal pass. A file that Cadence would write (rsync is asked first what it would
# transfer, so a file the state does not list is covered too), that is already at that path on the card, and that
# Cadence did not make earlier (it is not in the state of the last pass) is yours: it is kept as it is, logged ("kept
# N file(s) ..."), and never becomes removable later. Files Cadence made earlier are updated, unless you changed
# them on the card: a file in the state whose size on the card is not the size Cadence recorded is yours now (it is
# logged as "changed on the card, kept: <path>", not overwritten, not removed, and not recorded as Cadence's again;
# only --migrate --execute replaces it). A file of yours where
# Cadence needs a folder is kept too (the folder and what would go in it are skipped, and the log says so); this holds
# for --migrate as well, which never replaces a file by a folder.
# The state of the last pass (state-last.json) is believed only if its sidecar state-last.meta names this card and this
# CARD_DEST, and is readable; otherwise it is ignored, and everything already at a target path counts as yours and
# nothing is removed. That includes a state-last.json without a sidecar (written by an older version of this script,
# the log says so): run --migrate to review, then --migrate --execute to let Cadence manage those files. A state file
# that cannot be read is logged and treated the same way. Only files that really landed are recorded as Cadence's: a
# file that is on the card and was copied by the pass or was recorded before, with the size it has on the card (not
# the size in the server's state, which can be older than the file); a name the state lists but the source lacks never
# becomes "made by Cadence". After a pass that stopped part way, a file that still has its old recorded size and not
# the new one was not replaced, and keeps its old entry. A file rsync copies that the state does not list (a build
# still running saves its state only every so often) is recorded too, so later passes update it. An entry whose size
# is not a number is not trusted: the file counts as yours. A folder of yours where Cadence needs a file is kept like a
# file of yours where it needs a folder ("yours is a folder where Cadence needs a file: <path>").
# --init deletes state-last.json, state-last.meta, no-longer-chosen.txt and legacy-not-chosen.txt. A pass that fails or
# is interrupted records the files it did copy as Cadence's, so they are not taken for yours next time.
# The copy itself is driven by the list of files that the dry run planned (rsync --files-from), not by a fresh scan of
# the source, so a file that appears in the source after the plan (a build still running) cannot land on a file of
# yours. Only files are copied this way: empty source folders are not created. If the dry run exits 23 or 24 (some
# source files could not be read) the files that could be planned are still copied, but the pass is reported as failed
# ("Card copied, but some files could not be read"), not as ok, and the card is not ejected.
# One copy runs at a time: a kernel lock (flock) on lock.flock in the state folder, which the system drops when the
# copy ends in any way, so it is never stale. A second launch logs "another copy is running (pid N)" and does nothing.
# A python3 that cannot run (the Xcode command-line-tools stub) is logged as "python3 is not usable" and does nothing.
# A lock folder left by an older version of this script is removed unless its pid is alive and running this script.
#
# Order of a real pass: files Cadence made earlier and no longer chooses are removed first (so the space they free
# counts), then the free space is checked, then the copy is made. The check wants what the copy would add (new files,
# and growth of files it replaces) plus RESERVE_MB (default 256) to fit. If not, nothing is copied, you are told, and
# the failed pass is reported; what was removed first stays removed. If the free space cannot be read (also when the
# card was pulled), the pass is refused before anything is removed or copied, and reported as failed.
# The sizes come from rsync's planning dry run (what it would really copy), so a file the state does not list counts,
# and an entry for a file the source lacks does not. An rsync that cannot report sizes (it wants rsync 3.x, brew install
# rsync) falls back to the state's sizes, but then refuses the pass if it would copy a file the state does not list.
#
# Migrate: `--migrate` changes nothing on the card and prints what taking over your existing files would do: how many
# of your files at Cadence's paths would be replaced (old and new size), how many files would be added, the change in
# space against the free space, and whether the free-space check would pass. `--migrate --execute` does it: after the
# free-space check it first appends one line per replaced file to migrated.log (in the state folder, never
# truncated: time, "replaced", path, old size, new size), then runs a normal pass without the protection above. It
# never removes anything (files Cadence made earlier are only listed). Afterwards those paths are Cadence's.
#
# Files in the destination folder that Cadence does not manage (not in its state, name not starting with a dot, and
# not a file of Cadence's that was left or listed instead of removed) are your legacy files: they stay, they use card
# space, and they are listed in legacy-not-chosen.txt (path, size) in the state folder after every real pass (not
# after --dry-run or the --migrate report); the log gets one line with their count and size.
#
# After a real pass it also tells Cadence the card was seen, by ssh (`cadence card seen`): the card's id and volume name,
# its size and free space, whether the copy worked, how many files were copied, removed and left alone, and how many
# bytes of legacy files there are. That is what the card page and the status rail show. It writes the ledger only, and a
# failure to report never stops or fails the sync (it is logged). It reports a failed copy too, but not a --dry-run.
# `card seen --legacy` is new: deploy the Cadence server side before this script on the Mac, or the report is refused
# (and logged) until it is.
#
# Plug in first: before a normal pass the helper reads the albums under the destination folder (Artist/Album folders,
# their file count and size, and whether Cadence made any of their files) and sends them to Cadence (`card plugged`,
# over ssh). The card page then shows the card and what is on it, and the helper waits (`card wait`, asked again
# every 20 seconds or so) until "Sync to card" is pressed there and the server has prepared the files. If nobody presses
# it within WAIT_MIN minutes (default 30) it syncs the saved ticks as before. If the card is removed, or another card
# is put in its place, while it waits (or just as the wait ends) it tells Cadence (`card gone`) and does nothing. After
# a good copy it sends the new album list (`card albums`).
# Only the exact answers `go`, `timeout`, `none` and `stop` of `card wait` count: the last non-blank line of what it prints
# on stdout, trimmed, is compared whole (also as `card: go` and so on), so a login banner before it does not hide it and
# a line after it, or `card: go and then some`, is no answer (what ssh prints on stderr goes to the log).
# `stop` means the files for "Sync to card" were never finished on the server: the helper says so and does nothing
# (no copy, no removal, and no `card gone`); plug the card in again to retry. The server answers `stop` every time it is
# asked again for that session (until the card is plugged in again), so a `stop` whose reply was lost on the way (ssh
# dropped) is still a `stop` the next time, never a `none` that would copy the saved ticks.
# A failed `card wait` (Wi-Fi gone, server restarting, an error) is asked again, with a sleep that grows by 5 s per failure
# in a row up to 60 s, but it never starts the copy, not even after the WAIT_MIN minutes: it cannot tell a 'waiting'
# session from a 'requested' one whose build is still running, so only the server's own `timeout` or `go` may start it.
# If the server cannot be asked until the WAIT_MAX_MIN minutes (default 180) are used up, or the page never gets the files
# ready (a stuck build), or `card wait` fails 20 times in a row with an exit code other than 255 (ssh's own connection
# failure keeps being retried), the helper gives up and does nothing at all: no copy, no removal; plug the card in again.
# After those 20 errors (the server is probably reachable) it also sends `card gone`, so the page does not keep saying
# "Copying to the card on your Mac..."; after ssh's own failures and at the WAIT_MAX_MIN cap it sends nothing.
# Text that came from the server (ssh's stderr, an answer that is not one of the four) reaches the log only cleaned:
# control characters (newline, CR, ESC) become ?, a line is cut at 300 characters, and ssh's stderr lines are prefixed
# "ssh: ", so they never look like this script's own lines. Notifications use fixed wording, never the server's text.
# Just before it removes anything, plans or copies, the card's mark is read again; another card (or none) there ends the
# pass (logged, `card gone` sent), so one card's saved state is never applied to another card.
# Known limit: when rsync cannot report sizes (the fallback above), the sizes in Cadence's state can be older than the
# files, so the free-space check can be too optimistic; install rsync 3.x.
# Live progress: during the real copy a background watcher tells Cadence how far it is (`card progress`, over ssh, every 2
# seconds, one call at a time): files and bytes done, and the file in hand. The card page shows it as a swimming koi, a
# speed and an ETA. It needs no rsync output (the Mac's rsync may be openrsync, which lacks --outbuf and the like): it
# counts the files of the copy list that are on the card with the size they will have (and sums the size of the temp file
# rsync is writing), so it works with any rsync. Best effort: a failed call is dropped (only the first complaint reaches
# the log), it never delays or fails the copy, it is stopped when the copy ends, and one last figure is sent then. Only
# when the page is in use (WAIT_MIN not 0, REPORT not 0, CARD_HOST known); not in --dry-run or --migrate. The copy list's
# size in bytes is logged ("copy list: N file(s), B bytes") in a dry run as well. The watcher stops itself after 5 failed
# ssh calls in a row (logged once), so a server that is down is not asked every few seconds for the whole copy.
# LAN first: CARD_HOSTS (space separated, most preferred first, e.g. "192.168.1.10 100.64.0.10" = LAN, then Tailscale) names
# the addresses the server answers on. At the start of a pass the first one that answers `ssh -o BatchMode=yes true` within
# 3 s (as the user that CARD_HOST names, or the entry's own) is used for the ssh calls (CARD_HOST) and as the host of the
# rsync source (the path of CARD_SRC stays). The log says which was chosen and, when it is not the first, that the LAN
# address was not reachable. A host whose key is not in known_hosts yet counts as not reachable (the probe never adds a
# key by itself): the log says "host key for HOST not trusted yet: run ssh HOST once" and the next address is tried. If
# none answers, the host in CARD_SRC / CARD_HOST is used as before (so the usual failure messages appear). CARD_HOSTS
# unset: nothing changes.
# A CARD_SRC without a host (a local path) keeps its source; only the ssh host (CARD_HOST) changes.
# WAIT_MIN=0, REPORT=0, no CARD_HOST, --dry-run and --migrate skip the wait (the copy starts at once, as before), and so
# does a server that cannot be reached when the card is first reported (logged).
#
# Playlists: the server also builds playlists in the card directory, <CARD_SRC>/playlist_data/ (files named
# `Cadence - *.m3u8`, plus its own bookkeeping file .cadence-playlists.json). The main copy never copies playlist_data
# into CARD_DEST (anchored exclude /playlist_data/). After a SUCCESSFUL album copy (never after a dry, failed or aborted
# pass) they are synced to <volume>/playlist_data/ at the card root, where the player imports them: rsync -rt with a
# filter that includes only `Cadence - *.m3u8`, and --delete, so a `Cadence - *.m3u8` the server no longer has is
# removed from the card. Nothing else in that folder is copied or deleted (your own lists, notes, .cadence-playlists.json).
# No playlist_data folder at the source (older server, or a profile without playlists): skipped with one log line. The
# step is skipped (logged) when the card has less than RESERVE_MB free, and a failure of it is logged and noted in the
# notification but never turns a good album copy into a failed pass.
# The playlists point at ../<CARD_DEST>/Artist/Album/NN - Title.flac, so CARD_DEST must match the server setting
# card.<device>.dest (default Music).
#
# Config: ~/.config/cadence-card/config (sourced), e.g.
#   CARD_SRC="root@192.168.1.10:/mnt/cache/appdata/cadence/card/"   rsync source (ssh: needs a key that works without
#                                                                  a prompt, since launchd cannot answer one)
#   CARD_DEST=Music                                              folder on the card for Cadence's files (default Music)
#   RESERVE_MB=256                                               free space to keep spare after a copy (default 256)
#   AUTO_EJECT=1                                                 eject the card when the copy succeeded
#   REPORT=0                                                     do not report the card to Cadence
#   WAIT_MIN=30                                                  minutes to wait for Sync to card on the card page
#                                                                (0: copy at once, without asking the page)
#   WAIT_MAX_MIN=180                                             longest wait in all, whatever the server says (then
#                                                                nothing is copied or removed)
#   CARD_HOST="root@192.168.1.10"                                   where to report (default: the host part of CARD_SRC)
#   CARD_HOSTS="192.168.1.10 100.64.0.10"                         addresses to try, LAN first (see LAN first above)
#   CARD_JOB=/mnt/cache/appdata/cadence/deploy/cadence/cadence-job.sh   Cadence's job wrapper on that host (the default)
#   OPEN_PAGE=1                                                  open the card page in the default browser right after
#                                                                "Card plugged in" (0: do not)
#   CARD_PAGE_URL="http://192.168.1.10:8765/card"                   the page to open (default: http://<first CARD_HOSTS entry whose
#                                                                port 8765 answers (LAN at home, Tailscale away), else the first
#                                                                entry, else the host of CARD_SRC>:8765/card).
#                                                                Set it when the page lives elsewhere. Must be
#                                                                http(s)://host[:port][/path], no query or fragment
#   PAGE_REOPEN_MIN=10                                           do not open it again for the same card within this many minutes
set -uo pipefail

CONF=${CADENCE_CARD_CONFIG:-$HOME/.config/cadence-card/config}
LOG=${CADENCE_CARD_LOG:-$HOME/Library/Logs/cadence-card.log}
STATE_DIR=$HOME/.config/cadence-card
MARK=.cadence-card
VOLUMES=${CADENCE_VOLUMES:-/Volumes}
mkdir -p "$STATE_DIR" "$(dirname "$LOG")"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }
clean() {  # clean TEXT: text that came from the server, safe for the log: control characters (newline, CR, ESC ...) become ?, at most 300 characters
  local t
  t=$(printf '%s' "$1" | LC_ALL=C tr '\000-\037\177' '?')
  printf '%s' "${t:0:300}"
}
say() {  # a macOS notification when there is a GUI session, the log always. Fixed wording only: never text from the server
  log "$*"
  local t
  t=$(printf '%s' "$*" | LC_ALL=C tr -d '\000-\037\177' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')  # no control characters; backslash first, then quote
  command -v osascript >/dev/null && osascript -e "display notification \"$t\" with title \"Cadence card\"" \
    >/dev/null 2>&1 || true
}

if [ "${1:-}" = --init ]; then
  vol=${2:?usage: $0 --init /Volumes/NAME}
  [ -d "$vol" ] && [ "$(dirname "$vol")" = "$VOLUMES" ] || { echo "$vol is not a mounted volume" >&2; exit 2; }
  [ -e "$vol/$MARK" ] && { echo "$vol is already marked" >&2; exit 0; }
  id=$(uuidgen 2>/dev/null || date +%s)
  echo "$id" > "$vol/$MARK"
  echo "$id" > "$STATE_DIR/card-id"
  rm -f "$STATE_DIR/state-last.json" "$STATE_DIR/state-last.meta" "$STATE_DIR/no-longer-chosen.txt" "$STATE_DIR/legacy-not-chosen.txt"
  echo "marked $vol as the Cadence card ($id)"
  exit 0
fi
DRY=()
FORCE=0
MIGRATE=0
EXECUTE=0
for arg in "$@"; do
  case $arg in
    --dry-run) DRY=(--dry-run) ;;
    --prune-all) FORCE=1 ;;
    --migrate) MIGRATE=1 ;;
    --execute) EXECUTE=1 ;;
  esac
done
[ $EXECUTE = 1 ] && [ $MIGRATE = 0 ] && { echo "--execute only goes with --migrate" >&2; exit 2; }
# --migrate alone (or with --dry-run) is a report: nothing is written to the card
if [ $MIGRATE = 1 ] && { [ $EXECUTE = 0 ] || [ ${#DRY[@]} != 0 ]; }; then EXECUTE=0; DRY=(--dry-run); fi

[ -f "$CONF" ] || { log "no config at $CONF; nothing done"; exit 0; }
# shellcheck disable=SC1090
. "$CONF"
: "${CARD_SRC:?CARD_SRC is not set in $CONF}"
[ -f "$STATE_DIR/card-id" ] || { log "no card marked yet (run with --init); nothing done"; exit 0; }
want=$(cat "$STATE_DIR/card-id")
CARD_JOB=${CARD_JOB:-/mnt/cache/appdata/cadence/deploy/cadence/cadence-job.sh}
case "$CARD_SRC" in *:*) CARD_HOST=${CARD_HOST:-${CARD_SRC%%:*}} ;; *) CARD_HOST=${CARD_HOST:-} ;; esac
OUT="$STATE_DIR/rsync.out"

# launchd starts this for every mount, possibly several at once: one copy at a time.
# The lock is a kernel lock (flock) on lock.flock in the state folder, held on file descriptor 9 for as long as this
# script runs. The kernel drops it when the script ends in any way (kill -9, power loss), so a lock is never stale, two
# launches cannot both take it, and a reused pid cannot keep it alive. rsync and ssh are started with fd 9 closed, so a
# lingering ssh (a ControlPersist master) cannot hold it either. lock.pid says who holds it, for the log only.
LOCKF="$STATE_DIR/lock.flock"
LOCK="$STATE_DIR/lock"  # the lock folder of older versions of this script
exec 9>> "$LOCKF" || { log "cannot open $LOCKF; nothing done"; exit 0; }
if ! command -v python3 >/dev/null; then log "python3 is needed (for the lock and the plan); nothing done"; exit 0; fi
if ! python3 -c 'import fcntl' 2>/dev/null; then  # present but broken (the Xcode stub) is not "another copy"
  log "python3 is not usable (it cannot import fcntl); cannot take the lock; nothing done"
  exit 0
fi
if ! python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null; then
  log "another copy is running (pid $(cat "$STATE_DIR/lock.pid" 2>/dev/null || echo unknown))"
  exit 0
fi
echo $$ > "$STATE_DIR/lock.pid"
# A lock folder left by an older version: its copy is still running only if that pid is alive *and* is this script (a
# pid reused after a reboot by something else does not count).
ours() { [ -n "${1:-}" ] && ps -p "$1" -o command= 2>/dev/null | grep -q 'cadence-card-sync'; }
if [ -d "$LOCK" ]; then
  lockpid=$(cat "$LOCK/pid" 2>/dev/null)
  [ -n "$lockpid" ] || { sleep 1; lockpid=$(cat "$LOCK/pid" 2>/dev/null); }  # its owner may not have written it yet
  if ours "$lockpid"; then log "another copy is running (pid $lockpid)"; exit 0; fi
  log "removing a stale lock (pid ${lockpid:-unknown} is not running this script)"
  rm -rf "$LOCK"
fi

RSYNC=rsync
for r in /opt/homebrew/bin/rsync /usr/local/bin/rsync; do [ -x "$r" ] && { RSYNC=$r; break; }; done
RSYNC=${CADENCE_RSYNC:-$RSYNC}  # for tests

legacy_bytes=""
out() { echo "$*"; log "$*"; }  # the migrate report: on screen and in the log
gib() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1073741824 }'; }
mib_up() { echo $(( ($1 + 1048575) / 1048576 )); }

valid_dest() {  # valid_dest PATH: a plain relative folder path (or empty = the card root)
  local d=$1
  case $d in /*|*\\*) return 1 ;; esac
  while [ "${d%/}" != "$d" ]; do d=${d%/}; done
  [ -z "$d" ] && return 0
  case "/$d/" in *//*|*/../*|*/./*) return 1 ;; esac
  return 0
}

json_object() {  # json_object FILE: succeeds when FILE holds a readable JSON object
  python3 -c 'import json, sys; sys.exit(0 if isinstance(json.load(open(sys.argv[1])), dict) else 1)' "$1" 2>/dev/null
}

card_space() {  # "CAPACITY FREE" in bytes for the card; nothing when df gives anything odd
  # df -k: second line, "1024-blocks" and "Available" are the 2nd and 4th columns
  df -k "$vol" 2>/dev/null | awk 'NR == 2 && $2 ~ /^[0-9]+$/ && $4 ~ /^[0-9]+$/ {printf "%.0f %.0f", $2 * 1024, $4 * 1024}'
}

preflight() {  # preflight NEED_BYTES: 0 = fits with RESERVE_MB spare, 1 = does not (sets pf_short pf_free pf_total), 2 = free space unknown
  local need=$1 reserve cap free
  reserve=${RESERVE_MB:-256}
  case $reserve in ''|*[!0-9]*|?????????????*) reserve=256 ;; esac  # (13 digits or more would overflow the arithmetic below)
  reserve=$((10#$reserve))  # 08 is eight, not an octal error
  pf_reserve=$reserve
  read -r cap free <<< "$(card_space)"
  [ -n "${free:-}" ] || return 2
  pf_total=$(( need + reserve * 1048576 ))
  pf_free=$free
  [ "$pf_total" -gt "$free" ] || return 0
  pf_short=$(mib_up $(( pf_total - free )))
  return 1
}

report_card() {  # report_card ok|failed COPIED REMOVED LEFT: tell Cadence this card was seen; never fails the sync
  [ "${REPORT:-1}" = 0 ] || [ ${#DRY[@]} != 0 ] || [ -z "$CARD_HOST" ] && return 0
  local result=$1 copied=$2 removed=$3 left=$4 cap=0 free="" fa=() la=() cmd err
  read -r cap free <<< "$(card_space)"
  [ -n "$cap" ] || cap=0
  [ -n "$free" ] && fa=(--free "$free")
  [ -n "$legacy_bytes" ] && la=(--legacy "$legacy_bytes")
  cmd=$(printf '%q ' "$CARD_JOB" card seen "--uuid=$want" "--label=$(basename "$vol")" --capacity "$cap" \
          ${fa[@]+"${fa[@]}"} ${la[@]+"${la[@]}"} --result "$result" --copied "$copied" --removed "$removed" --left "$left")
  if ! err=$(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "$CARD_HOST" "$cmd" 2>&1 < /dev/null 9>&-); then
    log "could not report the card to Cadence ($(clean "${err:-ssh failed}"))"
  fi
  return 0
}

card_albums() {  # card_albums: the albums under the destination folder as JSON, for Cadence (one line, on stdout)
  python3 - "$destdir" "$old_use" "$trust" "${dest:-}" <<'EOF'
import json, os, sys
root, state, trust, dest = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4]
made = {}
if trust and os.path.isfile(state):
    try:
        made = json.load(open(state))
    except (OSError, ValueError):
        made = {}
albums = {}
for dp, dns, fns in os.walk(root):
    dns[:] = sorted(d for d in dns if not d.startswith("."))
    if not dest and dp == root:  # the card root: playlist_data holds the player's playlists, not an album
        dns[:] = [d for d in dns if d != "playlist_data"]
    rel = os.path.relpath(dp, root)
    if rel == ".":
        continue
    parts = rel.split(os.sep)
    key = "/".join(parts[:2])
    for f in fns:
        if f.startswith("."):
            continue
        try:
            size = os.path.getsize(os.path.join(dp, f))
        except OSError:
            continue
        a = albums.setdefault(key, {"path": key, "files": 0, "bytes": 0, "managed": 0})
        a["files"] += 1
        a["bytes"] += size
        if "/".join(parts + [f]) in made:
            a["managed"] = 1
json.dump(sorted(albums.values(), key=lambda a: a["path"].lower()), sys.stdout)
EOF
}

card_ssh() {  # card_ssh ARGS...: run `cadence-job.sh ARGS` on the server; stdin is passed on; prints its stdout only
  # What ssh prints on stderr goes to the log line by line, each prefixed "ssh: " and cleaned (control characters, length), so
  # text from the server can never look like a line of this script's own.
  local rc line errf="$STATE_DIR/ssh.err"
  ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "$CARD_HOST" \
    "$(printf '%q ' "$CARD_JOB" "$@")" 9>&- 2> "$errf"
  rc=$?
  while IFS= read -r line || [ -n "$line" ]; do
    [ -n "$line" ] && log "ssh: $(clean "$line")"
  done < "$errf"
  return $rc
}

card_is_ours() {  # the volume is still there and carries the mark of this card (not another card's, not none)
  [ -d "$vol" ] && [ -f "$vol/$MARK" ] && [ "$(cat "$vol/$MARK" 2>/dev/null)" = "$want" ]
}

card_gone() {  # tell Cadence the card left (best effort)
  card_lost=1
  card_ssh card gone "--uuid=$want" < /dev/null > /dev/null || true
}

still_ours() {  # still_ours WHAT: the card is still the marked one, else say so (logged, Cadence told on a real pass) and fail
  card_is_ours && return 0
  card_lost=1
  log "the card was removed (or another card put in) $1; nothing more is removed or copied"
  # the session may be 'copying' by now (after go): `card gone` ends it, so the page does not say "Copying" for hours
  if [ "${REPORT:-1}" != 0 ] && [ -n "$CARD_HOST" ] && [ ${#DRY[@]} = 0 ] && [ $MIGRATE = 0 ]; then card_gone; fi
  return 1
}

trim() { local t=$1; t=${t#"${t%%[![:space:]]*}"}; t=${t%"${t##*[![:space:]]}"}; printf '%s' "$t"; }

num_or() {  # num_or VALUE DEFAULT: VALUE (read as decimal: 030 is thirty) when it is a positive whole number, else DEFAULT
  case $1 in ''|*[!0-9]*|???????*) echo "$2"; return ;; esac
  local v=$((10#$1))
  if [ "$v" -gt 0 ]; then echo "$v"; else echo "$2"; fi
}

wait_minutes() {  # the WAIT_MIN setting as a plain number of minutes (08 is eight, not an octal error); 30 when it is not a number
  local w=${WAIT_MIN:-30}
  case $w in ''|*[!0-9]*|???????*) w=30 ;; esac
  echo $((10#$w))
}

retry_delay() {  # retry_delay BASE N: seconds to sleep after the Nth failed call in a row: BASE * N, never more than 60
  awk -v b="$1" -v n="$2" 'BEGIN { d = b * n; if (d > 60) d = 60; print d }'
}

last_line() {  # last_line TEXT: the last line that is not blank, trimmed (a login banner before the answer does not matter)
  # (awk's NF does not count CR, FF or VT as white space: a line of only those is blank here too, and a trailing CR goes)
  trim "$(printf '%s\n' "$1" | awk '{ sub(/\r+$/, "") } $0 !~ /^[ \t\r\f\v]*$/ { l = $0 } END { print l }')"
}

open_page() {  # open_page: bring up the card page in the default browser once per plug; never fails the pass
  [ "${OPEN_PAGE:-1}" = 0 ] && return 0
  command -v osascript >/dev/null || return 0  # (the same test say uses: this is a Mac; it does not prove a GUI session is logged in)
  command -v open >/dev/null || return 0
  local h="" url re='^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$'
  if [ -n "${CARD_PAGE_URL:-}" ]; then url=$CARD_PAGE_URL
  else  # the browser address: the first CARD_HOSTS entry whose page port answers (LAN at home, Tailscale away), else the
    # first entry, else the host of CARD_SRC. The page has its own login per address, so the first visit on a new one asks for the key.
    local first="" c
    for c in ${CARD_HOSTS:-}; do
      c=${c##*@}
      [ -n "$first" ] || first=$c
      if command -v nc >/dev/null && nc -z -G 2 "$c" 8765 >/dev/null 2>&1 9>&-; then h=$c; break; fi
    done
    [ -n "$h" ] || h=$first
    [ -n "$h" ] || case ${CARD_SRC:-} in *:*) h=${CARD_SRC%%:*} ;; esac
    url=http://${h##*@}:8765/card
  fi
  case $url in *$'\n'*) log "card page URL is not valid; not opening it"; return 0 ;; esac
  if [ "$(printf '%s\n' "$url" | LC_ALL=C grep -Ec "$re")" != 1 ]; then
    log "card page URL is not valid ($(clean "$url")); not opening it"
    return 0
  fi
  local f="$STATE_DIR/page-opened" pid="" i last_id="" last_at="" now rm age
  rm=${PAGE_REOPEN_MIN:-10}
  case $rm in ''|*[!0-9]*|???????*) rm=10 ;; esac
  rm=$((10#$rm))
  now=$(date +%s)
  [ -f "$f" ] && read -r last_id last_at < "$f"
  case ${last_at:-} in ''|*[!0-9]*|????????????*) last_at="" ;; esac  # (digits only, under 12 of them; 10# keeps a leading zero from being octal)
  if [ "${last_id:-}" = "$want" ] && [ -n "$last_at" ]; then
    age=$(( now - 10#$last_at ))
    if [ "$age" -ge 0 ] && [ "$age" -lt $(( rm * 60 )) ]; then
      log "card page was opened $(( age / 60 )) min ago for this card; not opening it again"
      return 0
    fi
  fi
  open "$url" > /dev/null 2>&1 9>&- &
  pid=$!
  for i in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  if kill -0 "$pid" 2>/dev/null; then
    log "opening the card page ($url) is taking long; not waiting"
  elif ! wait "$pid"; then
    log "could not open the card page ($url)"
    return 0
  else
    log "opened the card page: $url"
  fi
  { echo "$want $now"; } > "$f" 2>/dev/null || true
  return 0
}

wait_for_page() {  # tell Cadence what is on the card, then wait for Sync to card; 0 = go on and copy, 1 = the card was removed or changed meanwhile, or the server never finished the files (do nothing), 2 = gave up waiting (do nothing)
  local wm cap free inv fa=() rc answer ans start now maxs lost=0 fails=0 hard=0
  wm=$(wait_minutes)
  [ "$wm" = 0 ] && return 0
  maxs=$(num_or "${CADENCE_WAIT_MAX_S:-}" $(( $(num_or "${WAIT_MAX_MIN:-}" 180) * 60 )))  # (the seconds variables are for the tests)
  inv="$STATE_DIR/card-albums.json"
  card_albums > "$inv" || { log "could not read the albums on the card; copying the saved ticks"; return 0; }
  read -r cap free <<< "$(card_space)"
  [ -n "${free:-}" ] && fa=(--free "$free")
  if ! answer=$(card_ssh card plugged "--uuid=$want" "--label=$(basename "$vol")" --capacity "${cap:-0}" \
                  ${fa[@]+"${fa[@]}"} --wait $(( wm * 60 )) < "$inv"); then
    log "could not tell Cadence the card is plugged in ($(clean "${answer:-ssh failed; see above}")); copying the saved ticks"
    return 0
  fi
  log "told Cadence the card is plugged in; waiting up to $wm min for Sync to card on the card page (at most $(( maxs / 60 )) min in all)"
  say "Card plugged in. Open the card page to choose what goes on it, then press Sync to card."
  open_page
  start=$(date +%s)
  while :; do
    if ! card_is_ours; then
      log "the card was removed before it was synced (or another card was put in); nothing done"
      card_gone
      return 1
    fi
    answer=$(card_ssh card wait "--uuid=$want" --timeout "${CADENCE_WAIT_POLL_S:-20}" < /dev/null)
    rc=$?
    ans=$(last_line "$answer")  # the answer is the last non-blank line, exactly: `card wait` prints "card: go", "card: timeout", "card: none", "card: stop" or "card: wait"
    case $rc:$ans in
      0:go|"0:card: go") log "Sync to card was pressed; copying"; return 0 ;;
      0:timeout|"0:card: timeout") log "no answer from the card page in $wm min; copying the saved ticks"; return 0 ;;
      0:none|"0:card: none") log "Cadence has no session for this card; copying the saved ticks"; return 0 ;;
      0:stop|"0:card: stop")
        say "Card sync stopped: preparing the files on the server never finished; nothing was copied or removed. Plug the card in again to retry."  # (say also logs)
        return 1 ;;
    esac
    now=$(date +%s)
    if [ $(( now - start )) -ge "$maxs" ]; then
      say "Card sync waited too long ($(( now - start )) s) for the card page to get the files ready; nothing was copied or removed. Plug the card in again to retry."
      return 2
    fi
    if [ "$rc" != 3 ]; then
      # Not "still waiting": a failed call (Wi-Fi gone, server restarting, an error). It is asked again, and it never starts
      # the copy, not even after the WAIT_MIN window: it does not say whether the session is 'waiting' or 'requested' (a
      # build still running), so only the server's own `timeout` or `go` may. At the cap (above) it ends without a copy.
      fails=$(( fails + 1 ))
      if [ "$rc" = 255 ]; then hard=0; else hard=$(( hard + 1 )); fi  # 255 is ssh's own connection failure: the network comes back
      if [ "$lost" = 0 ]; then log "no usable answer from Cadence while waiting (exit $rc: $(clean "${ans:-nothing}")); asking again, at most $(( maxs / 60 )) min in all"; fi
      lost=1
      if [ "$hard" -ge 20 ]; then  # an error that does not go away (docker 125, a bad option): each one is an alert on the server
        log "the last answer was (exit $rc): $(clean "${ans:-nothing}")"
        say "Card sync stopped: Cadence keeps answering with an error ($hard times in a row); nothing was copied or removed. Plug the card in again to retry."
        card_gone  # the server is probably reachable: end the session, or the page says "Copying to the card on your Mac..." until it goes stale
        return 2
      fi
      sleep "$(retry_delay "${CADENCE_WAIT_RETRY_S:-5}" "$fails")"
    else
      lost=0
      fails=0
      hard=0
    fi
  done
}

copy_failed() {  # copy_failed [COPIED]: say so and report it (with what was removed before the copy, if anything)
  card_lost=1  # a card pulled mid-copy shows up as a write error, not as a missing mark
  say "Copy to the card failed (card full or source unreachable?); see $LOG"
  report_card failed "${1:-0}" "${n:-0}" "${m:-0}"
}

pv() {  # pv KEY: a figure from the plan
  printf '%s\n' "$plan" | awk -F'\t' -v k="$1" '$1 == k {print $2; exit}'
}

settle() {  # settle SAVE WRITE_LEGACY PROTECT ok|fail SEEN [sized]: record the state, list the legacy files; prints "COUNT<TAB>BYTES"
  # SEEN is rsync's itemized output; "sized" when it is the plan run's, whose lines carry the size before the name.
  python3 - "$new_state" "$fj" "$destdir" "$STATE_DIR/legacy-not-chosen.txt" "$old_state" "$STATE_DIR/card-still.json" \
    "$5" "$old_use" "$1" "$2" "$3" "$4" "${6:-}" <<'EOF'
import json, os, re, sys
new_p, foreign_p, dest, leg_out, old_out, still_p, seen_p, old_use, save, wleg, protect, mode, sized = sys.argv[1:14]
new = json.load(open(new_p))
old = json.load(open(old_use)) if os.path.exists(old_use) else {}
# What rsync really copied this pass (the itemized output of the real run).
transferred = set()
for line in open(seen_p, "rb").read().split(b"\n") if os.path.exists(seen_p) else []:
    m = re.match(rb">f\S{7,} \d+ (.*)$" if sized else rb">f\S{7,} (.*)$", line)
    if m:
        raw = re.sub(rb"\\#([0-3][0-7]{2})", lambda x: bytes([int(x.group(1), 8)]), m.group(1))
        transferred.add(raw.decode("utf-8", "surrogateescape"))
# Files of yours that were kept (and what sat under a file of yours where a folder was needed) are not Cadence's.
excluded, claimed = set(), set()
if foreign_p and os.path.exists(foreign_p):
    kept = json.load(open(foreign_p))
    excluded |= set(kept.get("blocked", []))
    if protect == "1":
        excluded |= set(kept.get("foreign", {})) | set(kept.get("changed", {}))
    else:
        claimed = set(kept.get("foreign", {})) | set(kept.get("changed", {}))  # a takeover: these are Cadence's now


def made(p):  # Cadence's, if it is on the card and was copied by this pass or was already recorded (or just taken over)
    return p not in excluded and os.path.lexists(os.path.join(dest, p)) and (p in transferred or p in old or p in claimed)


def card_size(p):  # the size of the file as it is on the card now, or None when it is not a file there
    full = os.path.join(dest, p)
    return os.path.getsize(full) if os.path.isfile(full) else None


def entry(base, size):  # an entry as recorded: whatever the server said, but the size is the card's
    e = dict(base) if isinstance(base, dict) else {}
    e["size"] = size
    return e


def state_size(v):
    return v.get("size") if isinstance(v, dict) else None


# Entries for files the state does not list but that rsync copied: never removed just for not being listed.
extra = {}
for p in transferred:
    if p not in new and p not in excluded and card_size(p) is not None:
        extra[p] = {"size": card_size(p), "unlisted": True}
for p, v in old.items():
    if isinstance(v, dict) and v.get("unlisted") and p not in new and p not in excluded and card_size(p) is not None:
        extra.setdefault(p, entry(v, card_size(p)))
# Every size recorded is the size of the file on the card, never the server's figure (its state can be older than the file).
rec = {p: entry(v, card_size(p)) for p, v in new.items() if made(p) and card_size(p) is not None}
rec.update(extra)
if mode == "fail":
    # A pass that stopped part way: what it did copy is Cadence's, so record it next to what was recorded before. A file
    # that still has the size of its old entry and not the size the new state gives was not replaced: its old entry stays.
    final = dict(old)
    for p, v in rec.items():
        osz = state_size(old.get(p))
        if p in transferred and not (isinstance(osz, int) and v["size"] == osz and v["size"] != state_size(new.get(p))):
            final[p] = v
else:
    final = rec
if save == "1":
    with open(old_out + ".tmp", "w") as f:
        json.dump(final, f)
    os.replace(old_out + ".tmp", old_out)
if mode == "fail":
    sys.exit(0)
# Files Cadence made that are left on the card (listed or changed there) are still Cadence's, not legacy.
managed = set(rec)
if os.path.exists(still_p):
    managed |= set(json.load(open(still_p)))
# On a card whose names fold case (exFAT), Cadence's Artist/Album/01.flac can sit in your artist/album/ folder: the walk
# below then spells it the card's way. A file counts as Cadence's when a managed name is the same up to case and the
# card resolves the other spelling to it. (This list only reports; nothing is ever removed for being in it or not.)
folded = {}
for m in managed:
    folded.setdefault(m.casefold(), m)


def managed_here(rel):
    if rel in managed:
        return True
    m = folded.get(rel.casefold())
    return m is not None and rel.swapcase() != rel and os.path.lexists(os.path.join(dest, rel.swapcase())) \
        and os.path.lexists(os.path.join(dest, m))


rows = []
for d, dirs, files in os.walk(dest):
    dirs[:] = sorted(x for x in dirs if not x.startswith("."))
    for name in sorted(files):
        full = os.path.join(d, name)
        rel = os.path.relpath(full, dest)
        if name.startswith(".") or os.path.islink(full) or not os.path.isfile(full) or managed_here(rel):
            continue
        rows.append((rel.replace("\n", "\\n"), os.path.getsize(full)))
if wleg == "1":
    with open(leg_out, "w") as f:
        f.write("".join(f"{p}\t{s}\n" for p, s in rows))
print(f"{len(rows)}\t{sum(s for _, s in rows)}")
EOF
}

save_state() {  # save_state PROTECT ok|fail: write state-last.json and the sidecar that says which card and folder it is for
  rm -f "$meta"
  settle 1 0 "$1" "$2" "$OUT" > /dev/null || return 1
  printf '%s\n%s\n' "$want" "$dest" > "$meta"
}

pick_host() {  # pick_host: with CARD_HOSTS set, use the first address that answers for ssh (CARD_HOST) and the rsync source
  [ -n "${CARD_HOSTS:-}" ] || return 0
  local h first="" hu hh chosen="" cuser="" suser="" huser="" spath="" err
  case "$CARD_SRC" in *:*) spath=${CARD_SRC#*:}; case ${CARD_SRC%%:*} in *@*) suser=${CARD_SRC%%@*}@ ;; esac ;; esac
  case "$CARD_HOST" in *@*) huser=${CARD_HOST%%@*}@ ;; *) huser=$suser ;; esac
  for h in $CARD_HOSTS; do
    hu=""; hh=$h
    case $h in *@*) hu=${h%%@*}@; hh=${h#*@} ;; esac  # (an entry may carry its own user)
    [ -n "$first" ] || first=$hh
    if err=$(ssh -o BatchMode=yes -o ConnectTimeout=3 "${hu:-$huser}$hh" true < /dev/null 2>&1 9>&-); then  # (the user the ssh calls will use)
      chosen=$hh
      cuser=$hu
      break
    fi
    case $err in *"Host key verification failed"*) log "host key for $hh not trusted yet: run ssh $hh once" ;; esac
  done
  if [ -z "$chosen" ]; then
    log "none of the card server addresses answered ($CARD_HOSTS); using ${CARD_HOST:-${CARD_SRC%%:*}} as configured"
    return 0
  fi
  if [ "$chosen" = "$first" ]; then log "card server: $chosen"
  else log "LAN address not reachable ($first did not answer), using $chosen"; fi
  CARD_HOST=${cuser:-$huser}$chosen
  [ -n "$spath" ] && CARD_SRC=${cuser:-$suser}$chosen:$spath
  return 0
}

PROGRESS_LIST="$STATE_DIR/card-progress.tsv"  # the copy list with sizes and what was on the card before: size, old size, old mtime, path
PROGRESS_PID=""

progress_figures() {  # progress_figures: "DONE TOTAL BYTES BYTES_TOTAL<TAB>CURRENT_FILE" by looking at the card, no rsync output needed
  python3 - "$destdir" "$PROGRESS_LIST" 9>&- <<'EOF'
import os, stat, sys
dest, lst = sys.argv[1:3]
rows = []
for line in open(lst, encoding="utf-8", errors="surrogateescape"):
    parts = line.rstrip("\n").split("\t", 3)
    if len(parts) == 4:
        try:
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3]))
        except ValueError:
            pass
done = got = 0
total_bytes = sum(r[0] for r in rows)
current = None
for want, old_size, old_mtime, rel in rows:
    try:
        st = os.stat(os.path.join(dest, rel))
    except OSError:
        st = None
    # finished: a regular file of the size the copy gives it (any size when that is unknown) that is not just the old one
    if st and stat.S_ISREG(st.st_mode) and (want == 0 or st.st_size == want) and (st.st_size, st.st_mtime_ns) != (old_size, old_mtime):
        done += 1
        got += st.st_size
    elif current is None:
        current = rel
if current is not None:  # the temp file rsync is writing (".name.XXXXXX" beside the target) counts as partly copied
    folder, base = os.path.split(os.path.join(dest, current))
    part = 0
    try:
        for f in os.listdir(folder):
            if f.startswith("." + base + "."):
                part = max(part, os.path.getsize(os.path.join(folder, f)))
    except OSError:
        pass
    want = next(r[0] for r in rows if r[3] == current)
    got += min(part, max(want - 1, 0)) if want else part
print(f"{done}\t{len(rows)}\t{got}\t{max(total_bytes, got)}\t{(current or '').replace(chr(9), ' ')}")
EOF
}

progress_send() {  # progress_send: one `card progress` call; its status is ssh's (0 when there was nothing to send)
  local line d t b bt f
  line=$(progress_figures 2>/dev/null) || return 0
  IFS=$'\t' read -r d t b bt f <<< "$line"
  [ -n "${bt:-}" ] || return 0
  card_ssh card progress "--uuid=$want" "--done=$d" "--total=$t" "--bytes=$b" "--bytes-total=$bt" "--file=${f:-}" < /dev/null > /dev/null 2>&1
}

kill_tree() {  # kill_tree PID: the process and everything it started (the children are listed first: a killed parent hands them to init)
  local kids c
  kids=$(pgrep -P "$1" 2>/dev/null)
  kill "$1" 2>/dev/null
  for c in $kids; do kill_tree "$c"; done
}

progress_start() {  # progress_start: begin the watcher (only on a real pass with a page to show it on)
  PROGRESS_PID=""
  [ "${REPORT:-1}" != 0 ] && [ -n "$CARD_HOST" ] && [ ${#DRY[@]} = 0 ] && [ $MIGRATE = 0 ] && [ "$(wait_minutes)" != 0 ] \
    && [ -s "$PROGRESS_LIST" ] || return 0
  (
    log() { [ "${plogged:-0}" = 1 ] || { plogged=1; echo "$(date '+%Y-%m-%d %H:%M:%S') progress reports: $*" >> "$LOG"; }; }  # (this copy of log: the first complaint only)
    bad=0
    while kill -0 "$MAIN_PID" 2>/dev/null; do  # (also ends when the script is killed outright)
      if progress_send; then bad=0; else bad=$(( bad + 1 )); fi
      if [ "$bad" -ge 5 ]; then  # the server does not answer: stop asking (the copy goes on; the end of the pass reports as usual)
        echo "$(date '+%Y-%m-%d %H:%M:%S') progress reports stopped: 5 failed ssh calls in a row" >> "$LOG"
        exit 0
      fi
      sleep "${CADENCE_PROGRESS_S:-2}"  # (the seconds variable is for the tests)
    done
  ) 9>&- > /dev/null 2>&1 &
  PROGRESS_PID=$!
}

progress_stop() {  # progress_stop: end the watcher, then send one last figure
  [ -n "$PROGRESS_PID" ] || return 0
  local alive=0
  kill -0 "$PROGRESS_PID" 2>/dev/null && alive=1  # a watcher that gave up by itself means no last figure either
  kill_tree "$PROGRESS_PID"
  wait "$PROGRESS_PID" 2>/dev/null
  PROGRESS_PID=""
  [ $alive = 1 ] && { progress_send || true; }
  return 0
}
MAIN_PID=$$
trap '[ -n "$PROGRESS_PID" ] && kill_tree "$PROGRESS_PID"' EXIT

sync_playlists() {  # sync_playlists: Cadence's playlists to <volume>/playlist_data; sets pl_note; fails only when the step itself failed
  pl_note=""
  local listing lists src="${CARD_SRC%/}/playlist_data/" pdir="$vol/playlist_data" rc
  if ! listing=$("$RSYNC" -d --list-only "$CARD_SRC" 2>>"$LOG" 9>&-); then
    log "playlists: could not look in $CARD_SRC; playlists not synced"
    pl_note="; playlists not updated"
    return 1
  fi
  if ! printf '%s\n' "$listing" | awk '$1 ~ /^d/ && $NF == "playlist_data" {f = 1} END {exit !f}'; then
    log "playlists: the source has no playlist_data folder; skipped"
    return 0
  fi
  preflight 0
  if [ $? != 0 ]; then
    log "playlists: the card has less than ${pf_reserve:-${RESERVE_MB:-256}} MiB free (or its free space is unknown); playlists not synced"
    pl_note="; playlists not updated"
    return 1
  fi
  still_ours "before the playlists were copied" || return 2
  # No Cadence - *.m3u8 at the source (e.g. only the bookkeeping file): no empty folder is made on the card, but an
  # existing playlist_data still gets the --delete below, so stale Cadence lists go.
  lists=$("$RSYNC" -d --list-only "$src" 2>>"$LOG" 9>&-) || lists=""
  if ! printf '%s\n' "$lists" | grep -q -E '^-.* Cadence - .*\.m3u8$' && [ ! -d "$pdir" ]; then
    log "playlists: the source has no Cadence playlists and the card has no playlist_data folder; skipped"
    return 0
  fi
  if ! mkdir -p "$pdir"; then
    log "playlists: cannot create $pdir; playlists not synced"
    pl_note="; playlists not updated"
    return 1
  fi
  # Only Cadence - *.m3u8 is copied and (with --delete) removed: every other name is excluded, and rsync never deletes
  # what is excluded, so your own lists and notes in playlist_data survive.
  "$RSYNC" -rt --modify-window=2 --delete --include 'Cadence - *.m3u8' --exclude '*' "$src" "$pdir/" >> "$LOG" 2>&1 9>&-
  rc=$?
  if [ $rc != 0 ]; then
    log "playlists: rsync failed (exit $rc); the album copy is still good"
    pl_note="; playlists not updated"
    return 1
  fi
  log "playlists synced to $pdir"
  return 0
}

found=0
card_lost=0  # set when a pass failed or the card left: then the end looks again for a card put back meanwhile
for vol in "$VOLUMES"/*; do
  [ -f "$vol/$MARK" ] && [ "$(cat "$vol/$MARK")" = "$want" ] || continue
  found=1
  n=""
  m=""
  copied=0
  plan_rc=0
  legacy_bytes=""
  dest=${CARD_DEST-Music}
  if ! valid_dest "$dest"; then
    log "error: CARD_DEST is not a plain relative folder path: $dest"
    say "CARD_DEST in the config is not a plain relative folder name; nothing was done"
    continue
  fi
  while [ "${dest%/}" != "$dest" ]; do dest=${dest%/}; done
  destdir=$vol
  [ -n "$dest" ] && destdir="$vol/$dest"
  where=${dest:-the card root}
  new_state="$STATE_DIR/state-new.json"
  old_state="$STATE_DIR/state-last.json"
  meta="$STATE_DIR/state-last.meta"
  exclude_file="$STATE_DIR/card-exclude.txt"
  files_list="$STATE_DIR/card-files.txt"
  foreign_json="$STATE_DIR/card-foreign.json"
  PLAN_OUT="$STATE_DIR/rsync-plan.out"
  protect=1
  [ $MIGRATE = 1 ] && protect=0
  pick_host
  log "card found at $vol; copying from $CARD_SRC to $where ${DRY[*]:-}"

  # The last pass's state is only believed when it was written for this card and this folder, and is readable.
  old_use="$STATE_DIR/state-last.ignored"
  trust=0
  if [ -f "$old_state" ]; then
    if ! command -v python3 >/dev/null || ! json_object "$old_state"; then
      log "state-last.json is unreadable ($old_state); everything already on the card counts as yours until it is deleted or --migrate --execute is run"
    elif [ ! -f "$meta" ]; then
      log "state from an older version of this script: treating every file already on the card as yours; run --migrate to review, then --migrate --execute to let Cadence manage them"
    elif [ "$(cat "$meta")" = "$(printf '%s\n%s\n' "$want" "$dest")" ]; then
      old_use=$old_state
      trust=1
    else
      log "the saved state of the last pass is not for this card and folder; ignored (what is on the card counts as yours)"
    fi
  fi

  if [ "${REPORT:-1}" != 0 ] && [ -n "$CARD_HOST" ] && [ ${#DRY[@]} = 0 ] && [ $MIGRATE = 0 ]; then
    wait_for_page || continue
    # The card may have been swapped (or pulled) while the answer was on its way: nothing from before the wait is used.
    if ! card_is_ours; then
      log "the card was removed (or another card put in) while waiting; nothing done"
      card_gone
      continue
    fi
  fi
  # A real pass never goes on blind: with the free space unknown (the card was pulled?) nothing is removed or copied.
  if [ ${#DRY[@]} = 0 ] && [ -z "$(card_space)" ]; then
    log "cannot read free space (card $vol); nothing removed or copied"
    say "Cannot read the card's free space. Nothing copied."
    report_card failed 0 0 0
    continue
  fi

  # Cadence's own state file (which files it made) comes first: what to protect and what fits depends on it. It is
  # fetched afresh (the old copy removed first): rsync -t would skip a new state of the same size and the same second.
  rm -f "$new_state"
  if ! command -v python3 >/dev/null || ! "$RSYNC" -t "${CARD_SRC%/}/.cadence-card.json" "$new_state" >> "$LOG" 2>&1 9>&-; then
    copy_failed
    continue
  fi
  if ! json_object "$new_state"; then
    log "state-new.json ($new_state, fetched from $CARD_SRC) is unreadable; nothing done"
    copy_failed
    continue
  fi

  # Files Cadence made earlier whose albums are no longer chosen go first, so that the space they free counts for the
  # copy. Nothing is removed in a dry run or a migrate (the files are only listed).
  prune=${PRUNE:-1}
  [ $MIGRATE = 1 ] && prune=0  # a takeover never deletes
  # The state was fetched over ssh (no time limit) since the last look at the mark: the card may have been swapped, and
  # state-last.json is card A's, so it must not be applied to card B.
  still_ours "while the state was being fetched" || continue
  res=$(python3 - "$old_use" "$new_state" "$destdir" "$STATE_DIR/no-longer-chosen.txt" "$prune" \
          "${#DRY[@]}" "$FORCE" "$STATE_DIR/card-still.json" "$trust" <<'EOF'
import json, os, sys
old = json.load(open(sys.argv[1])) if os.path.exists(sys.argv[1]) else {}
new = json.load(open(sys.argv[2]))
vol, keep, prune, dry, force = sys.argv[3], sys.argv[4], sys.argv[5] != "0", sys.argv[6] != "0", sys.argv[7] == "1"
still_out, trust = sys.argv[8], sys.argv[9] == "1"
root = os.path.realpath(vol)
# Paths Cadence made that are no longer chosen, with the size it made them (carried over until removed or chosen again).
earlier = {}
if trust and os.path.exists(keep):
    for line in open(keep).read().split("\n"):
        p, _, size = line.partition("\t")
        if p:
            earlier[p] = int(size) if size.isdigit() else None
cands = {p: (old[p].get("size") if isinstance(old[p], dict) else None) for p in set(old) - set(new)
         if not (isinstance(old[p], dict) and old[p].get("unlisted"))}  # not listed is not the same as not chosen
for p, size in earlier.items():
    if p not in new:
        cands.setdefault(p, size)


def inside(p):  # a plain file strictly inside the card, never through a link or a '..'
    if not p or os.path.isabs(p) or ".." in p.replace("\\", "/").split("/"):
        return None
    full = os.path.join(vol, p)
    if os.path.islink(full) or not os.path.isfile(full):
        return None
    return full if os.path.realpath(full).startswith(root + os.sep) else None


present = {p: s for p, s in cands.items() if os.path.lexists(os.path.join(vol, p))}
refuse = prune and not force and (not new or (len(present) > 25 and len(present) > len(old) / 2))
if refuse:
    print(f"refused\t{len(present)} of {len(old)} files would go, or nothing is chosen: check the log, then run --prune-all")
still = {}
for p in sorted(present):
    full = inside(p)
    size = present[p]
    if full is None:
        still[p] = size
        print(f"left\t{p}\tnot a plain file inside the card")
    elif size is None or os.path.getsize(full) != size:
        still[p] = size
        print(f"left\t{p}\tnot the size Cadence made it (changed on the card?)")
    elif not prune or refuse:
        still[p] = size
        print(f"listed\t{p}")
    elif dry:
        still[p] = size
        print(f"would-remove\t{p}")
    else:
        os.remove(full)
        print(f"removed\t{p}")
        d = os.path.dirname(full)
        while os.path.realpath(d) != root and os.path.realpath(d).startswith(root + os.sep):
            try:
                os.rmdir(d)  # only ever an empty folder
            except OSError:
                break
            d = os.path.dirname(d)
if not dry:
    open(keep, "w").write("".join(f"{p}\t{s}\n" if s is not None else f"{p}\t\n" for p, s in sorted(still.items())))
json.dump(sorted(still), open(still_out, "w"))
EOF
)
  n=$(printf '%s\n' "$res" | grep -c '^removed' || true)
  m=$(printf '%s\n' "$res" | grep -cE '^(left|listed|would-remove|refused)' || true)
  if [ -n "$res" ]; then
    log "sync of files Cadence made earlier ($n removed, $m listed/left):"
    printf '%s\n' "$res" | sed 's/^/    /' >> "$LOG"
  fi
  n=${n#0}; m=${m#0}

  still_ours "while files Cadence made earlier were being cleaned up" || continue
  # What rsync would really transfer (the state is only saved every so often while a card copy is built, so the source
  # can hold files it does not list): a dry run with the real options.
  # The plan run asks for each file's size too (%l), so the free-space check counts exactly what would be copied: a file
  # the state does not list counts, and an entry the source lacks does not. An rsync that cannot do that (exit 1, a usage
  # error) is asked again the plain way, and the check then uses the sizes in the state, as before.
  ropts=(--modify-window=2 --exclude /playlist_data/ --exclude .cadence-card.json --exclude '._*' --exclude '.*.part*' --exclude "$MARK")
  sized=sized
  "$RSYNC" -rt "${ropts[@]}" --out-format='%i %l %n' --dry-run "$CARD_SRC" "$destdir/" > "$PLAN_OUT" 2>&1 9>&-
  rc=$?
  if [ $rc = 1 ]; then
    cat "$PLAN_OUT" >> "$LOG"
    log "this rsync cannot list sizes in a dry run; the free-space check uses the sizes in Cadence's state"
    sized=""
    "$RSYNC" -rt "${ropts[@]}" --itemize-changes --dry-run "$CARD_SRC" "$destdir/" > "$PLAN_OUT" 2>&1 9>&-
    rc=$?
  fi
  ropts+=(--itemize-changes)
  # 23 and 24 mean some source files could not be read or vanished (macOS's rsync opens files even in a dry run): plan
  # with what it did list. Anything else (ssh down, bad option) stops the pass. rsync 3.x also exits 23 when a folder of
  # yours is where Cadence needs a file ("cannot delete non-empty directory"); the plan below keeps that folder, so an
  # exit whose only complaints are about such folders is not a failure (see plan_ok).
  if [ $rc != 0 ]; then
    cat "$PLAN_OUT" >> "$LOG"
    case $rc in
      23|24) plan_rc=$rc ;;
      *) copy_failed; continue ;;
    esac
  fi
  # The plan: which of those files are already on the card and not made by Cadence (yours), where a file of yours sits
  # where Cadence needs a folder, and how much space the copy needs. Writes the rsync exclude file (one anchored pattern
  # per kept path) and the list of what was kept.
  fj=$foreign_json
  excl_out=$exclude_file
  list_out=$files_list
  prog_out=$PROGRESS_LIST
  rm -f "$PROGRESS_LIST"
  [ $MIGRATE = 1 ] && [ $EXECUTE = 0 ] && { fj=""; excl_out=""; list_out=""; }
  [ -n "$list_out" ] || prog_out=""
  plan=$(python3 - "$old_use" "$new_state" "$destdir" "$excl_out" "$fj" "$protect" "$PLAN_OUT" "$list_out" "$sized" "$plan_rc" "$prog_out" 2>> "$LOG" <<'EOF'
import json, os, re, sys
sys.stdout.reconfigure(errors="backslashreplace")
old_p, new_p, dest, excl_out, foreign_out, protect, seen_p, list_out, sized, plan_rc, prog_out = sys.argv[1:12]
protect = protect == "1"
new = json.load(open(new_p))
old = json.load(open(old_p)) if os.path.exists(old_p) else {}


def safe(p):  # a plain relative path, never through a ".." part
    return bool(p) and not os.path.isabs(p) and ".." not in p.replace("\\", "/").split("/")


def pattern(p):  # anchored; glob characters escaped; a newline cannot be written in the file, so it becomes ?
    return "/" + "".join("\\" + c if c in "\\*?[" else "?" if c in "\n\r" else c for c in p)


def clash(p, own):  # the first part of p that is on the card as something other than a folder
    parts = p.split("/")
    for i in range(1, len(parts) + (1 if own else 0)):
        d = "/".join(parts[:i])
        full = os.path.join(dest, d)
        if os.path.lexists(full) and (os.path.islink(full) or not os.path.isdir(full)):
            return d
    return None


def unescape(raw):  # odd bytes come as \\#ooo
    return re.sub(rb"\\#([0-3][0-7]{2})", lambda x: bytes([int(x.group(1), 8)]), raw).decode("utf-8", "surrogateescape")


# What rsync would transfer: file and new-folder lines of the itemized dry run, with the size of each file when the run
# was asked for it ("sized"). Any other line is a complaint of rsync's (kept to see whether it is only about folders).
files, dirs, rsizes, complaints = set(), set(), {}, []
for line in open(seen_p, "rb").read().split(b"\n"):
    m = re.match(rb"(>f|cd)\S{7,} (\d+) (.*)$" if sized else rb"(>f|cd)\S{7,} ()(.*)$", line)
    if m:
        p = unescape(m.group(3)).rstrip("/")
        if m.group(1) == b">f":
            files.add(p)
            if sized:
                rsizes[p] = int(m.group(2))
        else:
            dirs.add(p)
    elif line.strip() and not re.match(rb"[.<>ch*]\S{7,} ", line):
        complaints.append(line)
sizes, known = {}, set()
for p, v in new.items():
    s = v.get("size") if isinstance(v, dict) else None
    sizes[p] = s if isinstance(s, int) and s > 0 else 0
    if isinstance(s, int) and not isinstance(s, bool) and s >= 0:
        known.add(p)
cands = sorted(p for p in set(sizes) | files if safe(p))
blocked_dirs = set()
for p in cands:
    d = clash(p, False)
    if d:
        blocked_dirs.add(d)
for p in sorted(dirs):
    d = clash(p, True) if safe(p) else None
    if d:
        blocked_dirs.add(d)
blocked = {p for p in cands if any(p.startswith(d + "/") for d in blocked_dirs)}
# A folder of yours where Cadence needs a file is kept like a file of yours where it needs a folder.
dirclash = {p for p in cands if os.path.isdir(os.path.join(dest, p)) and not os.path.islink(os.path.join(dest, p))}
blocked |= dirclash
foreign, changed, patterns, unsized = {}, {}, [], []
need = net = add_n = add_bytes = 0
for p in cands:
    if p in blocked:
        continue
    full = os.path.join(dest, p)
    ns = rsizes.get(p, sizes.get(p, 0))  # rsync's figure for what it would copy, else the state's
    have = os.path.lexists(full) and (os.path.isfile(full) or os.path.islink(full))
    es = os.path.getsize(full) if have and os.path.isfile(full) else 0
    osz = old[p].get("size") if isinstance(old.get(p), dict) else None
    if have and (p not in old or not isinstance(osz, int)):  # not Cadence's, or its entry says nothing reliable
        foreign[p] = [es, ns]
    elif have and os.path.isfile(full) and es != osz:
        changed[p] = [es, ns]  # Cadence made it, but it is not the size it made it: changed on the card
    if protect and (p in foreign or p in changed):
        patterns.append(pattern(p))
        continue
    if sized:  # rsync said what it would copy and how big it is: only that counts
        if p not in files:
            continue
    else:  # rsync could not say how big the files are: only the state's figures exist, so a planned file it lacks is unknown
        if p in files and p not in known:
            unsized.append(p)
        if p not in sizes:
            continue
    need += max(0, ns - es)
    net += ns - es
    if not have:
        add_n += 1
        add_bytes += ns
if excl_out:
    lines = [pattern(d) + "/" for d in sorted(blocked_dirs)] + [pattern(p) for p in sorted(blocked)] + patterns
    with open(excl_out, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write("".join(x + "\n" for x in lines))
if foreign_out:
    with open(foreign_out, "w") as f:
        json.dump({"foreign": foreign, "changed": changed, "blocked": sorted(blocked)}, f)
# The real copy is driven by this list, so it touches only what was planned here: a file that shows up in the source
# after the dry run (the build may still be running) is not in it, and cannot land on a file of yours.
skipped = []
tocopy_bytes = 0
if list_out:
    todo = []
    for p in sorted(files):
        if not safe(p) or p in blocked or (protect and (p in foreign or p in changed)):
            continue
        if "\n" in p or "\r" in p:
            skipped.append(p)
        else:
            todo.append(p)
    with open(list_out, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write("".join(x + "\n" for x in todo))
    # the size each file will have and what is at its place now (to tell a copied file from the old one): the progress watcher's list
    tocopy_bytes = sum(rsizes.get(p, sizes.get(p, 0)) for p in todo)
    if prog_out:
        rows = []
        for p in todo:
            try:
                st = os.stat(os.path.join(dest, p))
                old_size, old_mtime = st.st_size, st.st_mtime_ns
            except OSError:
                old_size, old_mtime = -1, 0
            rows.append(f"{rsizes.get(p, sizes.get(p, 0))}\t{old_size}\t{old_mtime}\t{p}\n")
        with open(prog_out, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write("".join(rows))
# An exit 23 whose only complaints are rsync 3.x's about a folder of yours that it cannot replace by a file (kept above,
# in dirclash) and its closing summary is not an unreadable source: the pass can still be a success.
known = {b"could not make way for new regular file: ", b"cannot delete non-empty directory: "}
explained = plan_rc == "23" and dirclash and all(
    any(c.startswith(k) and unescape(c[len(k):]) in dirclash for k in known)
    or re.match(rb"rsync error: some files/attrs were not transferred .*\(code 23\)", c) for c in complaints)
print(f"plan_ok\t{1 if explained else 0}")
print(f"foreign\t{len(foreign)}")
print(f"foreign_old\t{sum(v[0] for v in foreign.values())}")
print(f"foreign_new\t{sum(v[1] for v in foreign.values())}")
print(f"changed\t{len(changed)}")
print(f"changed_old\t{sum(v[0] for v in changed.values())}")
print(f"changed_new\t{sum(v[1] for v in changed.values())}")
print(f"tocopy\t{len(todo) if list_out else 0}")
print(f"tocopy_bytes\t{tocopy_bytes}")
print(f"add\t{add_n}")
print(f"add_bytes\t{add_bytes}")
print(f"need\t{need}")
print(f"net\t{net}")
print(f"unsized\t{len(unsized)}")
for p in unsized[:5]:
    print("unsizedpath\t" + p.replace("\n", "\\n"))
for p in list(foreign)[:10]:
    print("sample\t" + p.replace("\n", "\\n"))
for d in sorted(blocked_dirs):
    print("conflict\t" + d.replace("\n", "\\n"))
for p in sorted(dirclash):
    print("dirclash\t" + p.replace("\n", "\\n"))
for p in sorted(changed):
    print("changedpath\t" + p.replace("\n", "\\n"))
for p in skipped:
    print("skipped\t" + p.replace("\n", "\\n"))
EOF
  ) || { log "could not work out what to copy (unreadable state file?)"; copy_failed; continue; }
  if [ $plan_rc != 0 ]; then
    if [ "$(pv plan_ok)" = 1 ]; then
      log "rsync complained only about folders of yours where Cadence needs a file (kept); the plan is complete"
      plan_rc=0
    else
      log "plan was incomplete (rsync exit $plan_rc); some source files could not be read"
    fi
  fi
  need=$(pv need); need=${need:-0}
  net=$(pv net); net=${net:-0}
  nforeign=$(pv foreign); nforeign=${nforeign:-0}
  nunsized=$(pv unsized); nunsized=${nunsized:-0}
  if [ $protect = 1 ] && [ "$nforeign" != 0 ]; then
    log "kept $nforeign file(s) that are already on the card and were not made by Cadence (yours)"
    printf '%s\n' "$plan" | awk -F'\t' '$1 == "sample" {print "    " $2}' >> "$LOG"
  fi
  printf '%s\n' "$plan" | awk -F'\t' '$1 == "conflict" {print "yours is a file where Cadence needs a folder: " $2}' | while IFS= read -r line; do log "$line"; done
  printf '%s\n' "$plan" | awk -F'\t' '$1 == "dirclash" {print "yours is a folder where Cadence needs a file: " $2}' | while IFS= read -r line; do log "$line"; done
  nchanged=$(pv changed); nchanged=${nchanged:-0}
  [ $protect = 1 ] && printf '%s\n' "$plan" | awk -F'\t' '$1 == "changedpath" {print "changed on the card, kept: " $2}' | while IFS= read -r line; do log "$line"; done
  printf '%s\n' "$plan" | awk -F'\t' '$1 == "skipped" {print "not copied (a line break in the name): " $2}' | while IFS= read -r line; do log "$line"; done

  if [ $MIGRATE = 1 ] && [ $EXECUTE = 0 ]; then  # report only
    out "migrate report for $vol/$where (nothing is written to the card):"
    out "  $nforeign existing file(s) not made by Cadence would be replaced: old $(gib "$(pv foreign_old)") GiB, new $(gib "$(pv foreign_new)") GiB"
    printf '%s\n' "$plan" | awk -F'\t' '$1 == "sample" {print "    " $2}' | while IFS= read -r line; do out "$line"; done
    printf '%s\n' "$plan" | awk -F'\t' '$1 == "conflict" {print "    kept, yours is a file where Cadence needs a folder: " $2}' | while IFS= read -r line; do out "$line"; done
    [ "$nchanged" = 0 ] || out "  $nchanged file(s) Cadence made but that were changed on the card would be replaced: old $(gib "$(pv changed_old)") GiB, new $(gib "$(pv changed_new)") GiB"
    out "  $(pv add) new file(s) would be added ($(gib "$(pv add_bytes)") GiB)"
    read -r cap free <<< "$(card_space)"
    preflight "$need"
    pfrc=$?
    why="cannot read free space"
    if [ "$nunsized" != 0 ]; then pfrc=2; why="this rsync cannot report the size of $nunsized file(s) the state does not list"; fi
    case $pfrc in
      0) out "  net space change $(awk -v b="$net" 'BEGIN { printf "%+.1f", b / 1048576 }') MiB; free on the card $(( pf_free / 1048576 )) MiB"
         out "  free-space check: would pass (needs $(mib_up "$need") MiB plus $pf_reserve MiB spare)" ;;
      1) out "  net space change $(awk -v b="$net" 'BEGIN { printf "%+.1f", b / 1048576 }') MiB; free on the card $(( pf_free / 1048576 )) MiB"
         out "  free-space check: would refuse, needs $pf_short MiB more than free ($(( pf_free / 1048576 )) MiB)" ;;
      *) out "  net space change $(awk -v b="$net" 'BEGIN { printf "%+.1f", b / 1048576 }') MiB"
         out "  free-space check: could not be done ($why)" ;;
    esac
    leg=$(settle 0 0 0 ok "$PLAN_OUT" "$sized")
    case $leg in
      *$'\t'*)
        legacy_bytes=${leg#*$'\t'}
        out "  ${leg%%$'\t'*} legacy file(s), $(gib "$legacy_bytes") GiB under $where are not managed by Cadence (kept; they use card space)" ;;
    esac
    continue
  fi

  if [ ${#DRY[@]} = 0 ]; then
    if [ "$nunsized" != 0 ]; then  # fail closed: a file whose size nobody knows could fill the card
      log "this rsync cannot report sizes and $nunsized file(s) it would copy are not in Cadence's state, so the free space cannot be checked; nothing copied (install rsync 3.x, brew install rsync, or have the build list them in its state)${n:+; the $n no-longer-chosen file(s) removed before this stay removed (Cadence made them)}"
      printf '%s\n' "$plan" | awk -F'\t' '$1 == "unsizedpath" {print "    " $2}' >> "$LOG"
      say "This rsync cannot check the card's free space for this copy. Nothing copied."
      report_card failed 0 "${n:-0}" "${m:-0}"
      continue
    fi
    preflight "$need"
    case $? in
      1)
        log "needs $pf_short MiB more than free ($(( pf_free / 1048576 )) MiB); the copy needs $(mib_up "$need") MiB plus $pf_reserve MiB spare${n:+; the $n no-longer-chosen file(s) removed before this stay removed (Cadence made them)}"
        say "Card is too full for this copy: needs $(gib "$pf_total") GiB, has $(gib "$pf_free") GiB free. Nothing copied."
        report_card failed 0 "${n:-0}" "${m:-0}"
        continue ;;
      2)
        log "cannot read free space; nothing copied${n:+; the $n no-longer-chosen file(s) removed before this stay removed (Cadence made them)}"
        say "Cannot read the card's free space. Nothing copied."
        report_card failed 0 "${n:-0}" "${m:-0}"
        continue ;;
    esac
    if [ $MIGRATE = 1 ]; then  # the takeover: write down what is about to be replaced, before it is
      python3 - "$foreign_json" "$STATE_DIR/migrated.log" <<'EOF' || { log "could not write migrated.log; nothing was replaced"; copy_failed; continue; }
import json, sys, time
stamp = time.strftime("%Y-%m-%d %H:%M:%S")
with open(sys.argv[2], "a") as f:
    kept = json.load(open(sys.argv[1]))
    for p, (old, new) in sorted({**kept["foreign"], **kept.get("changed", {})}.items()):
        f.write(f"{stamp}\treplaced\t{p.replace(chr(10), '|n')}\t{old}\t{new}\n")
EOF
    fi
    if ! card_is_ours; then  # never create the volume's own folder, nor write to another card
      log "the card is gone or is not the marked card any more; nothing copied"
      copy_failed
      continue
    fi
    mkdir -p "$destdir" || { copy_failed; continue; }
  fi
  # The copy is driven by the planned list of files (--files-from), so it cannot touch anything the plan did not allow,
  # even a file that appeared in the source since the dry run. The exclude list (your files, and every folder that would
  # replace a file of yours) is passed as well, as a second guard.
  if [ "$(pv tocopy)" = 0 ]; then
    : > "$OUT"
    rc=0
  else
    log "copy list: $(pv tocopy) file(s), $(pv tocopy_bytes) bytes ($(gib "$(pv tocopy_bytes)") GiB)"
    progress_start
    "$RSYNC" -t "${ropts[@]}" ${DRY[@]+"${DRY[@]}"} --files-from="$files_list" --exclude-from="$exclude_file" "$CARD_SRC" "$destdir/" > "$OUT" 2>&1 9>&-
    rc=$?
    progress_stop
  fi
  cat "$OUT" >> "$LOG"
  copied=$(grep -c '^>f' "$OUT" || true)
  if [ $rc = 0 ]; then
    # Record the new state (without the files of yours that were kept) and list the files Cadence does not manage.
    save=1
    [ ${#DRY[@]} = 0 ] || save=0
    if [ $save = 1 ]; then
      save_state "$protect" ok || log "could not save the state of this pass"
    fi
    leg=$(settle 0 "$save" "$protect" ok "$OUT")
    case $leg in
      *$'\t'*)
        legacy_bytes=${leg#*$'\t'}
        log "${leg%%$'\t'*} legacy file(s), $(gib "$legacy_bytes") GiB under $where are not managed by Cadence (kept; they use card space)" ;;
    esac
    if [ ${#DRY[@]} = 0 ]; then
      sync
      pl_note=""
      if [ $plan_rc = 0 ]; then
        sync_playlists  # (only after a good copy; its failure never fails the pass)
        # 2: the card was removed (or changed) during the step; still_ours said so and sent `card gone`: end the pass like elsewhere
        [ $? = 2 ] && continue
      fi
      if [ $plan_rc != 0 ]; then  # what could be planned was copied, but the pass is not a success
        say "Card copied, but some files could not be read: see the log"
        report_card failed "$copied" "${n:-0}" "${m:-0}"
      else
        say "Card synced${n:+; $n no-longer-chosen file(s) removed}${m:+ (see $LOG for what was left)}${pl_note}. Run Update media library on the player."
        report_card ok "$copied" "${n:-0}" "${m:-0}"
        if [ "${REPORT:-1}" != 0 ] && [ -n "$CARD_HOST" ] && [ "$(wait_minutes)" != 0 ]; then  # what is on the card now, for the card page
          old_use=$old_state
          trust=1
          card_albums > "$STATE_DIR/card-albums.json" 2>/dev/null \
            && { card_ssh card albums "--uuid=$want" < "$STATE_DIR/card-albums.json" > /dev/null 2>&1 \
                 || log "could not send the new album list to Cadence"; }
        fi
        [ "${AUTO_EJECT:-0}" = 1 ] && diskutil eject "$vol" >> "$LOG" 2>&1
      fi
    else
      say "Dry run done; see $LOG"
    fi
  else
    # A pass that stopped part way: the files it did copy are Cadence's, not yours.
    if [ ${#DRY[@]} = 0 ]; then
      save_state "$protect" fail || log "could not save the files this pass did copy"
    fi
    copy_failed "$copied"
  fi
done
[ $found = 1 ] || log "a volume mounted, but not the marked card"
# Pulled and put back while this pass ran: launchd does not start a job that is still running, so that mount was missed.
# After a pass that failed or lost the card, look once more (after a short settle); if the marked card is there, run
# again from the top, once (CADENCE_CARD_RERUN guards against a loop on a card that keeps failing).
if [ $card_lost = 1 ] && [ ${#DRY[@]} = 0 ] && [ $MIGRATE = 0 ] && [ -z "${CADENCE_CARD_RERUN:-}" ]; then
  sleep "${RERUN_SETTLE_S:-5}"
  for vol in "$VOLUMES"/*; do
    if card_is_ours && [ -w "$vol" ]; then
      log "the card is mounted again (pulled and put back during the pass?); starting again"
      [ -n "$PROGRESS_PID" ] && kill_tree "$PROGRESS_PID"
      CADENCE_CARD_RERUN=1 exec /bin/bash "$0" "$@"
    fi
  done
fi
exit 0
