#!/usr/bin/env bash
# Change the web address an installed portal answers at (0.119.0, owner
# 2026-12-16: production moved from prod.oakcreekhoa.com to oakcreekhoa.com).
# Guided: it asks for the new address, and whether the old ones keep working
# beside it while the edge redirects them; then it sets the three settings the
# address lives in and recreates the web server and the worker so they read
# them (`docker compose restart` does not reread .env).
#
#   sudo bash /opt/hoa-portal/infra/poc/set-portal-address.sh
#   sudo bash /opt/hoa-portal/infra/poc/set-portal-address.sh oakcreekhoa.com
#
# Before running: the new address must already reach this server through the
# Cloudflare tunnel (a public hostname on the tunnel, the record a proxied
# CNAME; infra/cloudflare/apply.py --cutover does both). After it: passkeys
# are tied to the address they were made on, so everyone who signed in with a
# passkey on the old address adds one again on the new address (their
# authenticator app and recovery codes still work). Emailed links use the new
# address from now on. Only DJANGO_ALLOWED_HOSTS, DJANGO_CSRF_TRUSTED_ORIGINS
# and PORTAL_BASE_URL change; if the site does not answer afterwards, those
# three are put back as they were and the containers are recreated again.
set -euo pipefail
trap 'echo "ERROR: set-portal-address.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR: install the portal first. Nothing was changed." >&2; exit 1; }
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back

OLD_HOSTS="$(env_get .env DJANGO_ALLOWED_HOSTS || true)"
OLD_HOSTS="${OLD_HOSTS//[\"\' ]/}"
echo "The portal answers at: ${OLD_HOSTS:-(not set)}"

NEW="${1:-}"
if [ -z "$NEW" ]; then
  read -r -p "New address (a host name such as oakcreekhoa.com, no https://): " NEW
fi
NEW="${NEW,,}"
NEW="${NEW#https://}"
NEW="${NEW%/}"
hostname_ok "$NEW" || { echo "\"$NEW\" is not a host name. Nothing was changed." >&2; exit 1; }

HOSTS=("$NEW")
if [ -n "$OLD_HOSTS" ]; then
  read -r -p "Keep the current address(es) working beside it (the edge redirects them)? [Y/n] " KEEP
  if [[ ! "${KEEP:-y}" =~ ^[Nn] ]]; then
    IFS=',' read -r -a OLD_LIST <<<"$OLD_HOSTS"
    for host in "${OLD_LIST[@]}"; do
      [ -n "$host" ] && [ "$host" != "$NEW" ] && hostname_ok "$host" && HOSTS+=("$host")
    done
  fi
fi

# The new address must already reach this server through Cloudflare (0.119.0 review
# BUG-002): the container's own health check cannot see the tunnel or DNS. With the
# old address still allowed, the portal answers 400 there now; anything else (no
# answer, a Cloudflare error) means the tunnel or DNS is not in place yet.
if command -v curl >/dev/null 2>&1; then
  EDGE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://$NEW/healthz" || true)"
  case "$EDGE" in
    200|400) echo "https://$NEW reaches a portal through Cloudflare ($EDGE)." ;;
    *)
      echo "https://$NEW/healthz does not reach the portal yet (${EDGE:-no answer}): add it to the tunnel first (the edge plan's cutover)." >&2
      read -r -p "Change the address anyway? [y/N] " ANYWAY
      [[ "${ANYWAY:-n}" =~ ^[Yy] ]] || { echo "Nothing was changed."; exit 1; }
      ;;
  esac
fi

ALLOWED="$(IFS=','; echo "${HOSTS[*]}")"
ORIGINS="$(printf 'https://%s,' "${HOSTS[@]}")"
ORIGINS="${ORIGINS%,}"
echo "Allowed hosts: $ALLOWED"
echo "Links in email: https://$NEW"
read -r -p "Change the address now? The site is unavailable for about a minute. [y/N] " GO
[[ "${GO:-n}" =~ ^[Yy] ]] || { echo "Nothing was changed."; exit 0; }

# Only these keys change (env_update, infra/poc/lib.sh).
KEYS=(DJANGO_ALLOWED_HOSTS DJANGO_CSRF_TRUSTED_ORIGINS PORTAL_BASE_URL)
BACKUP="$(env_backup .env portal-address)"
# The backup holds every server secret: shredded on every way out (review BUG-001).
trap 'env_discard_backup "$BACKUP"' EXIT
env_update .env DJANGO_ALLOWED_HOSTS "$ALLOWED" DJANGO_CSRF_TRUSTED_ORIGINS "$ORIGINS" \
  PORTAL_BASE_URL "https://$NEW"

recreate() {
  echo "==> Recreating the web server and the worker so they read the new settings"
  keep_running_version
  drain_worker  # the jobs that are running finish first (D-JOB-TIMES)
  "${COMPOSE[@]}" up -d --no-deps --force-recreate web worker || return 1
  resume_worker || true
  cloudflared_edge_only
  egress_firewall_refresh   # web was recreated (D101)
}

# The container health check asks for the first allowed host, the new address:
# "healthy" means the portal answers at it. The worker has no health check of its
# own, so it must still be running, with no restart, 30 seconds after web is
# healthy (0.119 PR review: a crash-looping worker is a failed change too).
healthy() {
  local web worker state="" before="" after="" status=""
  web="$("${COMPOSE[@]}" ps -q web 2>/dev/null | head -1 | tr -cd '0-9a-f')"
  worker="$("${COMPOSE[@]}" ps -q worker 2>/dev/null | head -1 | tr -cd '0-9a-f')"
  [ -n "$web" ] && [ -n "$worker" ] || return 1
  before="$(docker inspect -f '{{.RestartCount}}' "$worker" 2>/dev/null | tr -cd '0-9')" || true
  for _ in $(seq 1 36); do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$web" 2>/dev/null | tr -cd 'a-z')" || true
    if [ "$state" = "healthy" ]; then
      sleep 30
      status="$(docker inspect -f '{{.State.Status}}' "$worker" 2>/dev/null | tr -cd 'a-z')" || true
      after="$(docker inspect -f '{{.RestartCount}}' "$worker" 2>/dev/null | tr -cd '0-9')" || true
      [ "$status" = "running" ] && [ -n "$before" ] && [ "$before" = "$after" ] && return 0
      echo "The worker is not running steadily (state ${status:-unknown})." >&2
      return 1
    fi
    sleep 5
  done
  return 1
}

# A failed recreate rolls back too, not only a site that does not answer (BUG-001).
if ! recreate || { echo "==> Waiting for the web server to answer at $NEW and the worker to stay up"; ! healthy; }; then
  echo "The web server did not answer at the new address, or the worker did not stay up." >&2
  env_undo .env "$BACKUP" "address settings" "${KEYS[@]}" || true
  echo "Recreating the containers." >&2
  recreate || true
  exit 1
fi
echo "Done: the portal answers at https://$NEW."
if [ "${#HOSTS[@]}" -gt 1 ]; then
  echo "Once the edge redirects the old address(es) to https://$NEW, run this again and answer n to keeping them, so only the new address is allowed (review EXP-001)."
fi
echo "Passkeys made on another address no longer work here: people add a new one after signing in with their authenticator app or a recovery code."
