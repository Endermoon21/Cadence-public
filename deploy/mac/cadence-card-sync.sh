#!/bin/bash
# Copy Cadence's card copy (built on Unraid by `cadence card build --execute`) onto the FiiO Echo Mini's microSD
# whenever that card is mounted on the Mac. Run by launchd (cadence-card-sync.plist, StartOnMount); also by hand.
#
#   cadence-card-sync.sh --init "/Volumes/NO NAME"   mark this card as the Echo Mini card (once; writes one small
#                                                    file, .cadence-card, at its root)
#   cadence-card-sync.sh                             copy to every mounted card that carries that mark
#   cadence-card-sync.sh --dry-run                   show what would be copied
#
# It only ever writes to a volume with the mark, so plugging in another drive does nothing. It never deletes from the
# card: files of albums no longer chosen are listed in the log (and the notification) to remove by hand.
#
# Config: ~/.config/cadence-card/config (sourced), e.g.
#   CARD_SRC="root@192.168.1.10:/mnt/cache/appdata/cadence/card/"   rsync source (ssh: needs a key that works without
#                                                                  a prompt, since launchd cannot answer one)
#   AUTO_EJECT=1                                                 eject the card when the copy succeeded
set -uo pipefail

CONF=${CADENCE_CARD_CONFIG:-$HOME/.config/cadence-card/config}
LOG=${CADENCE_CARD_LOG:-$HOME/Library/Logs/cadence-card.log}
STATE_DIR=$HOME/.config/cadence-card
MARK=.cadence-card
VOLUMES=${CADENCE_VOLUMES:-/Volumes}
mkdir -p "$STATE_DIR" "$(dirname "$LOG")"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }
say() {  # a macOS notification when there is a GUI session, the log always
  log "$*"
  command -v osascript >/dev/null && osascript -e "display notification \"${*//\"/\\\"}\" with title \"Cadence card\"" \
    >/dev/null 2>&1 || true
}

if [ "${1:-}" = --init ]; then
  vol=${2:?usage: $0 --init /Volumes/NAME}
  [ -d "$vol" ] && [ "$(dirname "$vol")" = "$VOLUMES" ] || { echo "$vol is not a mounted volume" >&2; exit 2; }
  [ -e "$vol/$MARK" ] && { echo "$vol is already marked" >&2; exit 0; }
  id=$(uuidgen 2>/dev/null || date +%s)
  echo "$id" > "$vol/$MARK"
  echo "$id" > "$STATE_DIR/card-id"
  echo "marked $vol as the Cadence card ($id)"
  exit 0
fi
DRY=()
[ "${1:-}" = --dry-run ] && DRY=(--dry-run)

[ -f "$CONF" ] || { log "no config at $CONF; nothing done"; exit 0; }
# shellcheck disable=SC1090
. "$CONF"
: "${CARD_SRC:?CARD_SRC is not set in $CONF}"
[ -f "$STATE_DIR/card-id" ] || { log "no card marked yet (run with --init); nothing done"; exit 0; }
want=$(cat "$STATE_DIR/card-id")

# launchd starts this for every mount, possibly several at once: one copy at a time.
LOCK="$STATE_DIR/lock"
mkdir "$LOCK" 2>/dev/null || { log "another copy is running"; exit 0; }
trap 'rmdir "$LOCK"' EXIT

RSYNC=rsync
for r in /opt/homebrew/bin/rsync /usr/local/bin/rsync; do [ -x "$r" ] && { RSYNC=$r; break; }; done

found=0
for vol in "$VOLUMES"/*; do
  [ -f "$vol/$MARK" ] && [ "$(cat "$vol/$MARK")" = "$want" ] || continue
  found=1
  n=""
  log "card found at $vol; copying from $CARD_SRC ${DRY[*]}"
  # Cadence's own state file (which files it made) comes along under another name, for the pruned-files list.
  if "$RSYNC" -rt --modify-window=2 "${DRY[@]}" --exclude .cadence-card.json --exclude '._*' --exclude '.*.part*' \
       --exclude "$MARK" --itemize-changes "$CARD_SRC" "$vol/" >> "$LOG" 2>&1; then
    new_state="$STATE_DIR/state-new.json"
    if "$RSYNC" -t "${CARD_SRC%/}/.cadence-card.json" "$new_state" >> "$LOG" 2>&1 && command -v python3 >/dev/null; then
      old_state="$STATE_DIR/state-last.json"
      [ -f "$old_state" ] || cp "$new_state" "$old_state"
      gone=$(python3 - "$old_state" "$new_state" "$vol" "$STATE_DIR/no-longer-chosen.txt" <<'EOF'
import json, os, sys
old, new, vol, keep = json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), sys.argv[3], sys.argv[4]
earlier = set(open(keep).read().split("\n")) if os.path.exists(keep) else set()
left = sorted(p for p in (set(old) - set(new)) | earlier if p and p not in new and os.path.exists(os.path.join(vol, p)))
open(keep, "w").write("\n".join(left) + ("\n" if left else ""))  # kept until removed from the card or chosen again
print("\n".join(left))
EOF
)
      if [ -n "$gone" ]; then
        n=$(printf '%s\n' "$gone" | wc -l | tr -d ' ')
        log "on the card but no longer chosen ($n file(s); remove by hand if you want the space back):"
        printf '%s\n' "$gone" | sed 's/^/    /' >> "$LOG"
      fi
      [ ${#DRY[@]} = 0 ] && mv "$new_state" "$old_state"
    fi
    if [ ${#DRY[@]} = 0 ]; then
      sync
      say "Card updated${n:+; $n old file(s) to remove by hand, see $LOG}. Run Update media library on the player."
      [ "${AUTO_EJECT:-0}" = 1 ] && diskutil eject "$vol" >> "$LOG" 2>&1
    else
      say "Dry run done; see $LOG"
    fi
  else
    say "Copy to the card failed (card full or source unreachable?); see $LOG"
  fi
done
[ $found = 1 ] || log "a volume mounted, but not the marked card"
exit 0
