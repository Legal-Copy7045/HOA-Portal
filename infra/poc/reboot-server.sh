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

# What must not be cut off by a restart: its name, or nothing.
busy() {
  local unit
  for unit in hoa-backup.service hoa-portal-update.service; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      echo "$unit"
      return 0
    fi
  done
  if pgrep -f 'infra/poc/(restore-portal|restore-drill|update-portal|backup)\.sh' >/dev/null 2>&1; then
    echo "a backup, restore or update"
  fi
}

if [ "${1:-}" = "--now" ]; then
  # The nightly backup may have started in the last minute: wait for it, up to
  # three hours, then give up: the marker says so, and the agent's next run
  # puts it on the task (host-tasks.sh host_task_after_reboot).
  tries="${HOA_REBOOT_TRIES:-180}"
  while what="$(busy)"; [ -n "$what" ]; do
    if [ "$tries" -le 0 ]; then
      read -r id at _ <"$MARKER" || true
      printf '%s %s given-up\n' "${id:-}" "${at:-}" >"$MARKER"
      echo "Not restarted: $what is still running." >&2
      exit 3
    fi
    tries=$((tries - 1))
    sleep "${HOA_REBOOT_WAIT:-60}"
  done
  sync
  exec systemctl reboot
fi

TASK="${1:-}"
[[ "$TASK" =~ ^[0-9]{1,18}$ ]] || { echo "Refusing: the task id is a number." >&2; exit 2; }
what="$(busy)"
if [ -n "$what" ]; then
  echo "Refusing: $what is running; restart the server once it has finished." >&2
  exit 3
fi
mkdir -p "$(dirname "$MARKER")"
printf '%s %s\n' "$TASK" "$(date +%s)" >"$MARKER"
chmod 600 "$MARKER"
systemd-run --quiet --unit "hoa-reboot-$TASK" --on-active=60 /usr/bin/bash "$SCRIPT_PATH" --now
echo "The server restarts in about a minute; the portal is back a few minutes later."
