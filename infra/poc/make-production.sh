#!/usr/bin/env bash
# Makes a server installed as the POC the production site (decision D178,
# owner 2026-12-08). Run by the VM agent as the make_production server task
# (infra/poc/host-tasks.sh), started by a sysadmin in the portal (Server
# tasks -> Make this the production site, a fresh passkey or authenticator
# check, PRODUCTION typed); never needed by hand.
#
# The portal switched the pre-launch message hold on before asking (D173), so
# nothing reaches the community until a board member opens mail.
#
# Only these settings in the root-only .env change (lib.sh env_update, a
# copy kept first with env_backup):
#
#   DEPLOYMENT_STAGE=production          was poc
#   SEED_DEMO_ALLOWED=false              no demo data, no testers-only mail
#   EMAIL_REDIRECT_ALL_TO=               empty: mail goes as addressed
#   BOARD_SEAT_SECOND_APPROVAL=true      a board seat needs a second board member
#   ADMIN_ENABLED=false                  production refuses the Django admin
#   DJANGO_DEBUG=false                   and debug pages
#   SECURE_HSTS_SECONDS                  removed when under a year (the default is a year)
#
# Everything else in .env stays byte for byte. Web and the worker are
# recreated (a restart would keep the old environment) and must come back
# healthy; otherwise exactly these keys are put back as they were, web and
# the worker are recreated again, and the task fails. One way: the portal
# offers no way back (a server that must be a test system again is set up
# from its install).
set -euo pipefail
trap 'echo "ERROR: make-production.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
ENV_FILE="$APP_DIR/.env"
HSTS_YEAR=31536000
KEYS=(DEPLOYMENT_STAGE SEED_DEMO_ALLOWED EMAIL_REDIRECT_ALL_TO BOARD_SEAT_SECOND_APPROVAL
  ADMIN_ENABLED DJANGO_DEBUG SECURE_HSTS_SECONDS)
ENV_COPY=""
EMPTY=""

value() { local v; v="$(env_get "$ENV_FILE" "$1" || true)"; v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; printf '%s' "${v#\'}"; }
finish() {
  env_discard_backup "$ENV_COPY"; ENV_COPY=""
  [ -z "$EMPTY" ] || rm -f "$EMPTY"
}
trap 'finish' EXIT

# recreate_app: web and worker recreated from both compose files, waiting
# until they are healthy, then the tunnel's network and the outbound
# firewall checked (as server-secrets.sh and start-portal.sh do).
recreate_app() {
  # "|| return 1": inside `if ! recreate_app` set -e is off, so without it a
  # failed start would be hidden by the next lines' success.
  keep_running_version
  drain_worker  # the jobs that are running finish first (D-JOB-TIMES)
  "${COMPOSE[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 240 web worker || return 1
  resume_worker || true
  cloudflared_edge_only
  egress_firewall_refresh
}

[ -f "$ENV_FILE" ] || { echo "Refusing: the server has no .env." >&2; exit 3; }
stage="$(value DEPLOYMENT_STAGE)"
case "$stage" in
  poc) ;;
  production) echo "Refusing: this server is already the production site." >&2; exit 3 ;;
  *) echo "Refusing: this server is not a POC install (DEPLOYMENT_STAGE is not poc)." >&2; exit 3 ;;
esac
# Security review E-2: never from a preview of the next release (the local
# branch "preview", lib.sh PREVIEW_BRANCH); the production site starts only
# from a release.
branch="$(git -c safe.directory="$APP_DIR" -C "$APP_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
if [ "$branch" = "$PREVIEW_BRANCH" ]; then
  echo "Refusing: this server runs a preview of the next release. Go back to the release first." >&2
  exit 3
fi
if [ "$(value ENVIRONMENT)" = "test" ]; then
  echo "Refusing: this is the test box, which never becomes the production site." >&2
  exit 3
fi

echo "==> Keeping a copy of the server's settings"
ENV_COPY="$(env_backup "$ENV_FILE" make-production)"

echo "==> Setting the production stage"
env_update "$ENV_FILE" \
  DEPLOYMENT_STAGE production \
  SEED_DEMO_ALLOWED false \
  EMAIL_REDIRECT_ALL_TO "" \
  BOARD_SEAT_SECOND_APPROVAL true \
  ADMIN_ENABLED false \
  DJANGO_DEBUG false

hsts="$(value SECURE_HSTS_SECONDS)"
if env_get "$ENV_FILE" SECURE_HSTS_SECONDS >/dev/null 2>&1; then
  if ! [[ "$hsts" =~ ^[0-9]{1,12}$ ]] || [ "$hsts" -lt "$HSTS_YEAR" ]; then
    echo "==> Removing the shorter HSTS setting (production keeps a year)"
    # env_restore_keys against an empty copy removes just this key.
    EMPTY="$(mktemp "${ENV_FILE}.empty.XXXXXX")"
    env_restore_keys "$ENV_FILE" "$EMPTY" SECURE_HSTS_SECONDS
  fi
fi

echo "==> Recreating the web server and the worker with the production settings"
if ! recreate_app; then
  echo "ERROR: the portal did not come back as the production site; the earlier settings are put back." >&2
  env_restore_keys "$ENV_FILE" "$ENV_COPY" "${KEYS[@]}"
  recreate_app || true
  exit 1
fi
echo "Done: this is the production site. The pre-launch message hold stays on until a board member opens mail to the community."
