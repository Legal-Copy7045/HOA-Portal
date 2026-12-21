#!/usr/bin/env bash
# The second channel to the server (decision D136). Run as root after every
# health check (hoa-health.service, every 10 minutes; infra/poc/health-timer.sh)
# and by the agent itself for the "Repair the update agent" server task:
#
#   agent-watchdog.sh            heartbeat; restart the update agent if it stopped
#   agent-watchdog.sh --repair   (re)install and start the agent's units now
#
# It records that it ran (UpdateStatus.watchdog_seen_at), so System status
# knows this channel answers. When the agent's timer is not active, or the
# agent has not reported for 15 minutes and is not busy (its lock is free),
# it re-installs the agent's units and starts the timer. A "Repair the update
# agent" request waiting in the portal is then picked up by the agent itself.
# Reads only fixed values from the database, through psql variables.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
tunnel_hold_apply  # D-TUNNEL-GUARD: a held-back cloudflared stays held back
LOCK="${HOA_AGENT_LOCK:-/run/hoa-portal-agent.lock}"

env_value() { local v; v="$(env_get "$APP_DIR/.env" "$1" || true)"; v="${v//\"/}"; printf '%s' "${v//\'/}"; }
DB_NAME="$(env_value HOA_DB_NAME)"; DB_NAME="${DB_NAME:-hoa}"
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"
psql_run() {
  PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" -tAq -v ON_ERROR_STOP=1 "$@"
}

repair() {
  echo "==> Re-installing and starting the update agent"
  install_agent_units "$APP_DIR"
  systemctl reset-failed hoa-portal-agent.service >/dev/null 2>&1 || true
  systemctl is-active --quiet hoa-portal-agent.timer
  echo "The update agent's timer is active."
}

if [ "${1:-}" = "--repair" ]; then
  repair
  exit 0
fi

# The heartbeat; tolerant of a database not yet migrated.
psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET watchdog_seen_at = now() WHERE id = 1;
SQL

stale="$(psql_run 2>/dev/null <<'SQL' || echo f
SELECT coalesce(agent_seen_at < now() - interval '15 minutes', false) FROM core_updatestatus WHERE id = 1;
SQL
)"
busy=0
if [ -e "$LOCK" ]; then
  exec 8>"$LOCK"
  flock -n 8 || busy=1   # the agent is running (an update or a long task)
  flock -u 8 2>/dev/null || true
fi
if ! systemctl is-active --quiet hoa-portal-agent.timer \
   || { [ "$stale" = "t" ] && [ "$busy" -eq 0 ]; }; then
  echo "$(date -u +%FT%TZ) the update agent had stopped; repairing it" >>/var/log/hoa-portal-update.log
  repair >>/var/log/hoa-portal-update.log 2>&1 || true
fi
