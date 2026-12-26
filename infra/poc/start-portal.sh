#!/usr/bin/env bash
# Builds and starts the portal behind the Cloudflare tunnel on the POC VM, and
# installs the update agent. Infrastructure images (cloudflared, ClamAV,
# Postgres, the file store) are pinned in the compose files and updated by
# Dependabot pull requests, never pulled as "latest" here (D57).
#
#   cd /opt/hoa-portal && sudo bash infra/poc/start-portal.sh                 # normal
#   cd /opt/hoa-portal && sudo bash infra/poc/start-portal.sh --full-restart  # stop everything first
#   cd /opt/hoa-portal && sudo bash infra/poc/start-portal.sh --pull          # also refresh base images
#
# Safe to re-run (e.g. after `git pull`): it rebuilds and restarts only what
# changed. Postgres, the file store, the scanner and the tunnel keep running
# unless their own settings changed, so an update means seconds of downtime.
set -euo pipefail
trap 'echo "ERROR: start-portal.sh stopped at line $LINENO (exit $?)." >&2' ERR

FULL_RESTART=0
PULL=()
for arg in "$@"; do
  case "$arg" in
    --full-restart) FULL_RESTART=1 ;;
    --pull) PULL=(--pull) ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env yet: run infra/poc/make-env.sh first." >&2; exit 1; }
if [ "$(stat -c %a .env)" != "600" ]; then
  echo "Fixing .env permissions to 600"
  chmod 600 .env
fi

COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back

# Settings added since this .env was made (decision D21). Only missing keys
# are added; anything already set is left as it is. Through env_add_missing
# (infra/poc/lib.sh), not ">> .env": appending to a file whose last line has
# no newline would glue the new setting onto that line (e.g. a password).
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
ensure_app_dir .env "$APP_DIR"
add_setting() {
  local key="$1" value="$2"
  if ! grep -q "^${key}=" .env; then
    echo "Adding ${key}=${value} to .env"
    env_add_missing .env "$key" "$value"
  fi
}
# HSTS a year on the test site too (owner 2026-12-02): an .env still on the
# old one-hour default made by make-env.sh is raised; any other value is kept.
if grep -qx "SECURE_HSTS_SECONDS=3600" .env; then
  echo "Setting SECURE_HSTS_SECONDS=31536000 in .env (was the old one-hour default)"
  set_env .env SECURE_HSTS_SECONDS 31536000
fi
# Plain `docker compose ...` here uses both compose files (D91), so a hand-run
# recreate keeps web on the tunnel's edge network.
ensure_compose_file .env
# Keys and connections (D93): the key-encryption key for the service keys a
# sysadmin enters in the browser. Made here on the first start after the
# update, never typed; an existing value is kept.
env_ensure_secret .env CREDENTIALS_KEK 32
# D-KEYS: web's own narrower key; the root key above goes to the worker only.
env_ensure_secret .env CREDENTIALS_WEB_KEK 32
# The masked production copy (D132): each box's own key seed, server-only.
# The test box's decrypts copies and signs its heartbeat; production's signs
# copies. Harmless where unused.
env_ensure_secret .env TEST_COPY_SEED 32
env_ensure_secret .env MASKCOPY_SIGNING_SEED 32
# D-STORE: the local file store's setup key (create-bucket only; web and
# worker keep the object-only key). A server from before 0.65.0 gets one here.
env_ensure_secret .env S3_ADMIN_ACCESS_KEY_ID 16
env_ensure_secret .env S3_ADMIN_SECRET_ACCESS_KEY 24
if grep -q '^DEPLOYMENT_STAGE=poc' .env; then
  add_setting BOARD_SEAT_SECOND_APPROVAL false
fi
if grep -q '^DOCUMENT_SCANNER=none' .env; then
  echo "Switching malware scanning on (ClamAV container)"
  env_update .env DOCUMENT_SCANNER clamd
  NEEDS_RESCAN=1
fi
# The local file store is used unless .env points at Cloudflare R2 (an empty
# COMPOSE_PROFILES line, written after "Remove the local copies" in the
# portal, D136, is kept: add_setting adds only a missing line).
if ! grep -qE '^S3_ENDPOINT_URL=https://[^ ]*r2\.cloudflarestorage\.com' .env; then
  add_setting COMPOSE_PROFILES local-store
fi
add_setting DOCUMENT_SCANNER clamd
add_setting DOCUMENT_CLAMD_ADDRESS clamav:3310
if grep -q '^DOCUMENT_CLAMD_ADDRESS=$' .env; then env_update .env DOCUMENT_CLAMD_ADDRESS clamav:3310; fi
if grep -q '^DOCUMENT_REQUIRE_CLEAN_SCAN=false' .env; then env_update .env DOCUMENT_REQUIRE_CLEAN_SCAN true; fi
add_setting DOCUMENT_REQUIRE_CLEAN_SCAN true
if grep -q '^LEDGER_LATE_FEES_ENABLED=false' .env; then env_update .env LEDGER_LATE_FEES_ENABLED true; fi

# Show the deployed commit on the sysadmin status page. The checkout belongs to
# the app user; safe.directory lets root read it even without its own git
# config (the update agent runs from systemd with no HOME).
export APP_VERSION="$(git -c safe.directory="$APP_DIR" -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"

# Base images are refreshed weekly (or with --pull), not on every update:
# a moved base image would otherwise force a full rebuild each time.
STAMP=/var/lib/hoa-portal/last-base-pull
mkdir -p "$(dirname "$STAMP")"
if [ ${#PULL[@]} -eq 0 ] && { [ ! -f "$STAMP" ] || [ -n "$(find "$STAMP" -mtime +6)" ]; }; then
  PULL=(--pull)
fi
echo "==> Building the portal image${PULL:+ (refreshing base images)}"
export DOCKER_BUILDKIT=1
# 0.88.0: the image that ran until now is kept as oak-creek-portal:previous
# (one image back, for going back). Held by a second tag during the build:
# Docker 29's image store drops an image the moment its last tag moves.
hold_previous_image
phase_run "building the portal image" \
  "Building the portal image (a first build takes 5-10 minutes; later ones are much quicker)..." "" \
  "${COMPOSE[@]}" build "${PULL[@]}" web
[ ${#PULL[@]} -eq 0 ] || touch "$STAMP"
keep_previous_image
# D-KEYS: web seals what it saves for the worker with the root key's public
# key, and shows the root key's id; both are made from CREDENTIALS_KEK here on
# every start (a rotation changes them). Neither is a secret; the root key is
# never printed. Without them web starts but saves no key (the page says so).
write_credentials_public_key .env \
  || echo "WARNING: CREDENTIALS_PUBLIC_KEY could not be written; Keys and connections cannot save until it is." >&2
# EXP-001 (0.63.0): the folder the server agent writes its public key into,
# mounted read-only into the worker alone (docker-compose.tunnel.yml); the
# agent fills it within a minute. Made here so the mount never meets a gap.
install -d -m 755 /var/lib/hoa-portal/agent-pub
if [ "$FULL_RESTART" -eq 1 ]; then
  echo "==> Stopping the old containers (data volumes are kept)"
  drain_worker
  "${COMPOSE[@]}" down --remove-orphans
fi
# New networks (a first start, or after --full-restart's down) get the outbound
# firewall before any container starts (D101, review EXP-001).
egress_firewall_before_start oak-creek-portal "${COMPOSE[@]}"
drain_worker
echo "==> Starting (migrations run first, as the owner role; unchanged services keep running)"
phase_run "starting the portal" \
  "Starting the portal. On a first install this sets up the database (usually 5-15 minutes) and ClamAV downloads its virus signatures (up to 10 minutes); later starts take about a minute..." \
  pending_services_words \
  "${COMPOSE[@]}" up -d --remove-orphans --wait --wait-timeout 300 \
  && UP_OK=1 || UP_OK=0
# A new server's empty database takes longer than that wait: web and the worker start
# once it is set up, so wait for it and start them.
if [ "$UP_OK" -eq 0 ] && database_setup_running; then
  phase_run "setting up the database" \
    "The database is still being set up. That is normal on a new server and can take 15 minutes or more; leave it running..." \
    "" wait_database_setup "${DATABASE_SETUP_SECONDS:-2400}" || true
  phase_run "starting the portal" "Starting the web site and the background worker..." \
    pending_services_words \
    "${COMPOSE[@]}" up -d --remove-orphans --wait --wait-timeout 300 \
    && UP_OK=1 || UP_OK=0
fi
[ "$UP_OK" -eq 1 ] || echo "Some services are not healthy yet; status below." >&2
resume_worker || true  # started above already, unless the start failed
# cloudflared stays on the edge network only (security review E3/E9): undo a
# hand-made `docker network connect <project>_default` (D91). Idempotent.
cloudflared_edge_only
# The outbound firewall (D101) follows the networks compose just made; only
# where harden-host.sh installed it.
egress_firewall_refresh
# D-TUNNEL-GUARD: the tunnel must connect. A new cloudflared that does not is
# held back at once and the last version that connected is put back; the
# agent keeps watching every minute after this.
echo "==> Checking the tunnel connects"
bash "$APP_DIR/infra/poc/image-guard.sh" verify \
  || echo "WARNING: the tunnel check did not finish; the server agent checks it again within a minute." >&2

# cloudflared is pinned in docker-compose.tunnel.yml and updated by a
# Dependabot pull request plus the normal portal update (D57). Remove the old
# daily pull of the newest cloudflared from VMs that still have it.
if [ -e /etc/systemd/system/hoa-cloudflared-update.timer ]; then
  echo "==> Removing the old daily cloudflared update (now pinned and updated with the portal)"
  systemctl disable --now hoa-cloudflared-update.timer >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/hoa-cloudflared-update.timer /etc/systemd/system/hoa-cloudflared-update.service
  systemctl daemon-reload
fi

echo "==> Installing the update agent (System status: update available / install)"
install_agent_units "$APP_DIR"
# D-UPDATES: the weekly guarded update of Docker and Falco (host-updates.sh).
bash "$APP_DIR/infra/poc/host-updates.sh" install-timer \
  || echo "WARNING: the weekly Docker and Falco update timer was not installed; the next start tries again." >&2
# The health check timer also watches the agent (D136, agent-watchdog.sh):
# installed or refreshed on every start, so an update brings it.
bash "$APP_DIR/infra/poc/health-timer.sh" >/dev/null

# 0.88.0: what earlier updates left in Docker (older portal images beyond the
# one kept for going back, build cache beyond 2 GB) is removed once the new
# version is up; never volumes, containers or another project's images. Not
# after a start that did not come up healthy, and never failing the start.
if [ "$UP_OK" -eq 1 ]; then
  echo "==> Removing what earlier updates left behind in Docker"
  bash "$APP_DIR/infra/poc/free-disk.sh" \
    || echo "WARNING: the Docker clean-up did not finish; Server tasks -> Free disk space runs it again." >&2
fi

"${COMPOSE[@]}" ps --format 'table {{.Service}}\t{{.Status}}'
if [ "${NEEDS_RESCAN:-0}" = "1" ]; then
  echo
  echo "Malware scanning is now on. Files uploaded before today can't be downloaded"
  echo "until they are scanned once. The background worker scans them by itself within"
  echo "10 minutes of ClamAV being ready (System status -> Waiting for a scan)."
fi
echo
echo "File store check:"
"${COMPOSE[@]}" exec -T web python manage.py check_storage 2>&1 | grep -v '"level"' || true
echo
echo "Tunnel log (last lines; look for 'Registered tunnel connection'):"
"${COMPOSE[@]}" logs --tail 5 --no-log-prefix cloudflared | grep -v -i token || true
echo
# The web site, its worker and the database have to run; the virus scanner may
# still be fetching its signatures and the tunnel has its own check above.
# Exit 14 tells update-portal.sh the start did not finish.
# The worker has no health check, so it is looked at twice (portal_services_down).
wait_services_ready "${START_READY_SECONDS:-180}" postgres web worker || true
DOWN="$(portal_services_down)"
if [ -n "$DOWN" ]; then
  echo "ERROR: not running: $DOWN. See the status above and docker compose logs." >&2
  exit 14
fi
