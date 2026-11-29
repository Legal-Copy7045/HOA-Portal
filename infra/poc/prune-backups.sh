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
set -euo pipefail
trap 'echo "ERROR: prune-backups.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "$0")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
cd "$APP_DIR"
BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
STAMP_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$'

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

removed=0
if [ -n "$listing" ]; then
  plan="$(printf '%s' "$listing" | "${COMPOSE[@]}" exec -T web python manage.py backup_prune_plan --where local)"
  while IFS= read -r stamp; do
    [[ "$stamp" =~ $STAMP_RE ]] || continue
    [ "$stamp" = "$newest" ] && continue
    dir="$BACKUP_ROOT/$stamp"
    [ -d "$dir" ] && [ ! -L "$dir" ] && [ ! -e "$dir/KEEP" ] || continue
    rm -rf -- "$dir"
    removed=$((removed + 1))
  done <<<"$plan"
fi
echo "Server: removed $removed old backup(s)."

if grep -qE '^BACKUP_S3_BUCKET=.+' .env; then
  "${COMPOSE[@]}" exec -T web python manage.py prune_offsite_backups
else
  echo "Off-site: not set up, nothing to remove."
fi
"${COMPOSE[@]}" exec -T web python manage.py backup_inventory --offsite >/dev/null 2>&1 || true
