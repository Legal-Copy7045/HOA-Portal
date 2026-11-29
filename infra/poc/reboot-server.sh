#!/usr/bin/env bash
# Restart the whole server (decision D136: Server tasks -> Restart the server,
# now or tonight). Run by the VM agent as the reboot_server server task:
#
#   reboot-server.sh <task id>   check, leave a marker, restart in a minute
#   reboot-server.sh --now       (run by systemd a minute later) restart now
#
# Never while the nightly backup, a restore or an update runs. The restart
# is a plain systemctl reboot a minute after the agent has written the task's
# result: Docker stops every container cleanly (their stop timeouts) and,
# since nothing was stopped by hand, starts them again after the boot (the
# outbound firewall's rules are loaded before Docker, D101). After the boot
# the agent adds to the task's result when the server was back
# (host-tasks.sh host_task_after_reboot).
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
MARKER="${HOA_REBOOT_MARKER:-/var/lib/hoa-portal/reboot-pending}"

if [ "${1:-}" = "--now" ]; then
  sync
  exec systemctl reboot
fi

TASK="${1:-}"
[[ "$TASK" =~ ^[0-9]{1,18}$ ]] || { echo "Refusing: the task id is a number." >&2; exit 2; }
for unit in hoa-backup.service hoa-portal-update.service; do
  if systemctl is-active --quiet "$unit" 2>/dev/null; then
    echo "Refusing: $unit is running; restart the server once it has finished." >&2
    exit 3
  fi
done
if pgrep -f 'infra/poc/(restore-portal|restore-drill|update-portal|backup)\.sh' >/dev/null 2>&1; then
  echo "Refusing: a backup, restore or update is running; restart the server once it has finished." >&2
  exit 3
fi
mkdir -p "$(dirname "$MARKER")"
printf '%s %s\n' "$TASK" "$(date +%s)" >"$MARKER"
chmod 600 "$MARKER"
systemd-run --quiet --unit "hoa-reboot-$TASK" --on-active=60 /usr/bin/bash "$SCRIPT_PATH" --now
echo "The server restarts in about a minute; the portal is back a few minutes later."
