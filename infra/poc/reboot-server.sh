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

# The server agent's lock (portal-agent.sh): once held here, no server task runs
# and none starts before the restart. The agent runs every minute, so this waits
# a moment for it to finish.
hold_agent() {
  exec 9>"${HOA_AGENT_LOCK:-/run/hoa-portal-agent.lock}"
  flock -w "${HOA_REBOOT_LOCK_WAIT:-50}" 9
}

# What the restart waits for now, or nothing (then the agent's lock is held).
waiting_for() {
  what="$(busy)"
  [ -z "$what" ] || return 0
  if ! hold_agent; then what="a server task"; return 0; fi
  what="$(busy)"  # a backup may have begun while this waited
  [ -z "$what" ] || flock -u 9
}

# with_worker <drain_worker|resume_worker>: nothing here may keep the restart from being made.
with_worker() {
  (
    set +e
    APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
    # shellcheck source=infra/poc/lib.sh
    source "$APP_DIR/infra/poc/lib.sh" || exit 0
    cd "$APP_DIR" || exit 0
    COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
    image_holds_apply
    "$1"
  ) || true
}

if [ "${1:-}" = "--now" ]; then
  # The nightly backup may have started in the last minute, and while it runs the
  # agent may have begun another server task: wait for both, up to
  # three hours, then give up: the marker says so, and the agent's next run
  # puts it on the task (host-tasks.sh host_task_after_reboot).
  tries="${HOA_REBOOT_TRIES:-180}"
  while :; do
    while waiting_for; [ -n "$what" ]; do
      if [ "$tries" -le 0 ]; then
        read -r id at _ <"$MARKER" || true
        printf '%s %s given-up\n' "${id:-}" "${at:-}" >"$MARKER"
        echo "Not restarted: $what is still running." >&2
        exit 3
      fi
      tries=$((tries - 1))
      # For a server task its lock was waited for already; a short pause all the
      # same, or a lock that can't be opened would use up every try at once.
      if [ "$what" = "a server task" ]; then sleep "${HOA_REBOOT_TASK_WAIT:-10}"; else sleep "${HOA_REBOOT_WAIT:-60}"; fi
    done
    # The jobs that are running finish first (D-JOB-TIMES). After the restart the agent
    # starts the worker again.
    with_worker drain_worker
    [ -n "$(busy)" ] || break
    # A backup, restore or update started meanwhile (they don't take the lock): the worker
    # goes on working while the restart waits for it, in the loop above.
    with_worker resume_worker
    flock -u 9 2>/dev/null || true
    tries=$((tries - 1))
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
# One restart at a time: they share the marker, so one that gave up would be told on the
# other's task (#595).
if read -r earlier _ <"$MARKER" 2>/dev/null && [[ "$earlier" =~ ^[0-9]{1,18}$ ]]; then
  for unit in "hoa-reboot-$earlier.timer" "hoa-reboot-$earlier.service"; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      echo "Refusing: a restart asked for earlier is still waiting, and comes by itself." >&2
      exit 3
    fi
  done
fi
mkdir -p "$(dirname "$MARKER")"
printf '%s %s\n' "$TASK" "$(date +%s)" >"$MARKER"
chmod 600 "$MARKER"
systemd-run --quiet --unit "hoa-reboot-$TASK" --on-active=60 /usr/bin/bash "$SCRIPT_PATH" --now
echo "The server restarts in about a minute, or once the jobs that are running are done; the portal is back a few minutes later."
