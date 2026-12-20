#!/usr/bin/env bash
# System status -> Send a test alert (decision D136). Run by the VM agent as
# the test_alert server task: a fixed, harmless text through the same path the
# host-security timers use (harden-host.sh's alert: manage.py host_alert in
# web, which emails every sysadmin and records the incident timeline and the
# audit log, counts only). Its last line (masked addresses, sent or failed per
# address) becomes the task's result.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)

printf '%s\n' "This is a test alert asked for on System status at $(date -u +%FT%TZ)." \
  "It went from the server's agent through the portal to your email: alerts work." \
  "Nothing needs to be done." \
  | "${COMPOSE[@]}" exec -T web python manage.py host_alert --kind test
