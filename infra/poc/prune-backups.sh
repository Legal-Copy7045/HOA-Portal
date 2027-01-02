#!/usr/bin/env bash
# Remove old backups (Server tasks -> "Remove old backups", D118).
#
# Started by the portal's agent after each backup. The portal decides what to
# keep (daily / weekly / monthly counts set on Backup schedule; never the
# newest backup, a kept safety backup or one under a legal hold); this script
# only removes what `manage.py backup_prune_plan` names, and only a folder
# whose name is exactly backup.sh's stamp, that is a real folder (not a link),
# is not marked KEEP and is not the newest complete one. The off-site bucket
# is pruned by `manage.py prune_offsite_backups`, which the bucket's lock may
# refuse for backups still inside the lock.
#
# Host-side floors (0.48.0 review EXP-001, SEC-004): whatever the web
# container prints, this script by itself never removes one of the newest 7
# complete backups, the newest backup of each of the last 7 days, 4 ISO weeks
# and 3 months (the portal's floors, core/backup_schedule.py: keep both), nor
# more than 31 folders in one run, and removes nothing while a HOLD file
# exists in the backup folder (a host-side hold: `sudo touch <dir>/HOLD`).
set -euo pipefail
trap 'echo "ERROR: prune-backups.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "$0")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
cd "$APP_DIR"
BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
STAMP_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$'
FLOOR_NEWEST=7
FLOOR_DAILY=7
FLOOR_WEEKLY=4
FLOOR_MONTHLY=3
MAX_REMOVE_PER_RUN=31

listing=""
newest=""
if [ -d "$BACKUP_ROOT" ]; then
  for dir in "$BACKUP_ROOT"/*/; do
    dir="${dir%/}"
    stamp="${dir##*/}"
    [[ "$stamp" =~ $STAMP_RE ]] || continue
    [ -L "$dir" ] && continue
    [ -f "$dir/db.dump.enc" ] && [ -f "$dir/files.tar.enc" ] && [ -f "$dir/HMAC-SHA256" ] || continue
    mark=""
    [ -f "$dir/KEEP" ] && mark=" kept"
    listing+="$stamp$mark"$'\n'
    if [ -z "$newest" ] || [[ "$stamp" > "$newest" ]]; then newest="$stamp"; fi
  done
fi

# The floors, worked out here from the folders themselves (newest first: the
# first backup of each day, week and month is its newest).
declare -A protected=()
declare -A seen_day=() seen_week=() seen_month=()
n_day=0 n_week=0 n_month=0 position=0
while IFS= read -r stamp; do
  [ -n "$stamp" ] || continue
  day="${stamp:0:10}"
  week="$(date -u -d "$day" +%G-%V)"
  month="${stamp:0:7}"
  [ "$position" -lt "$FLOOR_NEWEST" ] && protected[$stamp]=1
  position=$((position + 1))
  if [ -z "${seen_day[$day]:-}" ] && [ "$n_day" -lt "$FLOOR_DAILY" ]; then
    seen_day[$day]=1; n_day=$((n_day + 1)); protected[$stamp]=1
  fi
  if [ -z "${seen_week[$week]:-}" ] && [ "$n_week" -lt "$FLOOR_WEEKLY" ]; then
    seen_week[$week]=1; n_week=$((n_week + 1)); protected[$stamp]=1
  fi
  if [ -z "${seen_month[$month]:-}" ] && [ "$n_month" -lt "$FLOOR_MONTHLY" ]; then
    seen_month[$month]=1; n_month=$((n_month + 1)); protected[$stamp]=1
  fi
done < <(printf '%s' "$listing" | awk 'NF {print $1}' | sort -r)

removed=0
refused=0
if [ -e "$BACKUP_ROOT/HOLD" ]; then
  echo "Server: a HOLD file is in $BACKUP_ROOT, so no backup is removed."
elif [ -n "$listing" ]; then
  plan="$(printf '%s' "$listing" | "${COMPOSE[@]}" exec -T web python manage.py backup_prune_plan --where local)"
  while IFS= read -r stamp; do
    [[ "$stamp" =~ $STAMP_RE ]] || continue
    [ "$stamp" = "$newest" ] && continue
    if [ -n "${protected[$stamp]:-}" ] || [ "$removed" -ge "$MAX_REMOVE_PER_RUN" ]; then
      refused=$((refused + 1))
      continue
    fi
    dir="$BACKUP_ROOT/$stamp"
    [ -d "$dir" ] && [ ! -L "$dir" ] && [ ! -e "$dir/KEEP" ] || continue
    rm -rf -- "$dir"
    removed=$((removed + 1))
  done <<<"$plan"
fi
echo "Server: removed $removed old backup(s)."
if [ "$refused" -gt 0 ]; then
  echo "Server: kept $refused backup(s) the portal listed: inside the server's own floors or over $MAX_REMOVE_PER_RUN in one run."
fi

# Set up on Keys and connections or, as before, in .env: the portal knows, and the command
# says so when it isn't. A portal that can't answer fails the task instead of passing as that.
# A failure is told in the command's own "ERROR:" line. Its "Off-site:" line comes last, when
# everything is done, so an exit code after that changes nothing. With neither it was cut off
# (the server restarted or memory ran out) and is tried once more: what is gone by then is
# simply not listed again. A HOLD file made in the meantime counts.
# In a container of its own, never inside the worker (D-OFFSITE-OWN-MEMORY, backup.sh).
export COMPOSE_PROGRESS=quiet
prune_offsite() {
  local try rc out why
  for try in 1 2; do
    if [ -e "$BACKUP_ROOT/HOLD" ]; then
      echo "Off-site: a HOLD file exists in $BACKUP_ROOT, nothing more removed."
      return 0
    fi
    rc=0
    out="$("${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py prune_offsite_backups 2>&1)" || rc=$?
    printf '%s\n' "$out"
    [ "$rc" -ne 0 ] || return 0
    ! grep -q '^ERROR: ' <<<"$out" || return 1
    if grep -q '^Off-site: ' <<<"$out"; then
      echo "(The off-site clean-up had finished; the command then ended with exit $rc.)"
      return 0
    fi
    [ "$try" -eq 1 ] || break
    echo "The off-site clean-up was cut off (exit $rc). Trying once more."
    sleep "${PRUNE_RETRY_SECONDS:-30}"
  done
  why="it ended without a word"
  [ "$rc" -ne 137 ] || why="memory ran out or the server stopped it"
  echo "ERROR: the off-site clean-up was cut off twice (exit $rc): $why. No backup is lost; it runs again after the next one." >&2
  return 1
}
prune_offsite || exit 1
"${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py backup_inventory --offsite >/dev/null 2>&1 || true
