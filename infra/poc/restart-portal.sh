#!/usr/bin/env bash
# Restarts the portal's web server and background worker, and starts the tunnel
# connector when it is stopped or a newer one is installed (System status ->
# Restart the portal, decision D91). Run by the VM agent as the restart_app
# server task (infra/poc/host-tasks.sh); safe to run by hand:
#
#   sudo bash /opt/hoa-portal/infra/poc/restart-portal.sh
#
# Always with both compose files. The same containers and image are restarted
# (`docker compose restart`): nothing is rebuilt, migrated or pulled. Only a
# web container that lost the tunnel's edge network (recreated by hand with
# one compose file) is recreated from both files. Afterwards cloudflared is
# put back on the edge network only (security review E3/E9). A tunnel connector
# whose installed version is newer than the running one is started again from it
# (stand-in SIR-6051); otherwise the tunnel keeps running, as do Postgres, the
# file store and the scanner.
set -euo pipefail
trap 'echo "ERROR: restart-portal.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
if [ -f .env ]; then ensure_compose_file .env; fi

web_id() { "${COMPOSE[@]}" ps -q web 2>/dev/null | head -1 | tr -cd '0-9a-f'; }
web_networks() {
  docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' \
    "$1" 2>/dev/null | network_names || true
}

# tunnel_connected: cloudflared's own health check (it asks whether the tunnel is connected),
# for up to a minute (#515). One without a health check counts as connected.
tunnel_connected() {
  local id state
  for _ in $(seq 1 12); do
    id="$("${COMPOSE[@]}" ps -q cloudflared 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
    state=""
    [ -z "$id" ] || state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null | tr -cd 'a-z')" || true
    case "$state" in healthy|none) return 0 ;; esac
    sleep 5
  done
  return 1
}

drain_worker
echo "==> Restarting the web server and the background worker"
"${COMPOSE[@]}" restart web worker
resume_worker || echo "WARNING: the background worker did not start; the server agent tries again within a minute." >&2

WEB="$(web_id)"
[ -n "$WEB" ] || { echo "The web container is not running." >&2; exit 1; }
if ! { nets="$(web_networks "$WEB")" && grep -q '_edge$' <<<"$nets"; }; then
  echo "==> The web server is not on the tunnel's edge network: recreating it from both compose files"
  keep_running_version
  "${COMPOSE[@]}" up -d --no-deps --force-recreate web
  WEB="$(web_id)"
fi

echo "==> Waiting for the web server to answer"
STATE=""
for _ in $(seq 1 36); do
  STATE="$(docker inspect -f '{{.State.Health.Status}}' "$WEB" 2>/dev/null | tr -cd 'a-z')" || true
  [ "$STATE" = "healthy" ] && break
  sleep 5
done

TUNNEL_NOTE=""   # in the last line: System administration shows that one
"${COMPOSE[@]}" up -d --no-deps --pull never cloudflared >/dev/null \
  || TUNNEL_NOTE=" The tunnel connector could not be started: people may not reach the site."
cloudflared_edge_only
if [ -z "$TUNNEL_NOTE" ] && ! tunnel_connected; then
  TUNNEL_NOTE=" The tunnel connector is not connected yet: until it is, people may not reach the site."
fi
egress_firewall_refresh   # web may have been recreated (D101)

if [ "$STATE" != "healthy" ]; then
  echo "Restarted, but the web server is not answering yet (${STATE:-unknown}); see docker compose logs web.$TUNNEL_NOTE" >&2
  exit 1
fi
echo "Restarted the web server and the background worker; the site answers.$TUNNEL_NOTE"
