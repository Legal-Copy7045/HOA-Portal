#!/usr/bin/env bash
# Move the portal's uploaded files between the server's own file store and
# Cloudflare R2 (decision D136). Run by the VM agent as a server task
# (infra/poc/host-tasks.sh), never by a person:
#
#   file-store-move.sh to-r2 <task id>         copy, check, switch to R2 (local copies kept)
#   file-store-move.sh to-local <task id>      copy R2's files back, check, switch back
#   file-store-move.sh remove-local <task id>  check again, delete the local copies
#
# The R2 bucket and its keys are the ones saved on Keys and connections (the
# portal reads them; nothing here sees them). The copy and the SHA-256 check
# of every file run inside web (manage.py file_store_move), which records the
# switch only when every file checked out; then web and worker restart so
# they open the new store. Nothing is deleted until remove-local.
set -euo pipefail
trap 'echo "ERROR: file-store-move.sh stopped at line $LINENO (exit $?). The portal still uses the store it used before." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back

ACTION="${1:-}"; TASK="${2:-}"
[[ "$TASK" =~ ^[0-9]{1,18}$ ]] || { echo "Refusing: the task id is a number." >&2; exit 2; }
case "$ACTION" in
  to-r2) TO=r2 ;;
  to-local) TO=local ;;
  remove-local) TO=remove_local ;;
  *) echo "Unknown action." >&2; exit 2 ;;
esac

echo "==> Copying and checking every file (progress on Server tasks)"
MOVED="$(mktemp)"
trap 'rm -f "$MOVED"' EXIT
"${COMPOSE[@]}" exec -T web python manage.py file_store_move --to "$TO" --task "$TASK" | tee "$MOVED"
# Files the new store holds and the portal doesn't: in the last line too, which people see.
# Short: the agent cuts a line at 200 characters.
UNKNOWN="$(sed -nE "s/.* ([0-9]+ files?) there that the portal doesn't have.*/\1/p" "$MOVED" | tail -n 1)"
UNKNOWN_NOTE="${UNKNOWN:+ Unknown there: $UNKNOWN.}"

if [ "$TO" = remove_local ]; then
  echo "==> Stopping the server's own file store (its copies are gone)"
  # An empty line, so start-portal.sh does not add the local store back.
  env_update .env COMPOSE_PROFILES ""
  "${COMPOSE[@]}" stop seaweedfs >/dev/null 2>&1 || true
  echo "Done: files live in R2 only."
  exit 0
fi

echo "==> Restarting the web server and the worker so they open the new store"
RESTARTED="$(mktemp)"
trap 'rm -f "$MOVED" "$RESTARTED"' EXIT
bash "$APP_DIR/infra/poc/restart-portal.sh" | tee "$RESTARTED"
# The last line is the one System administration shows: it says so too when the tunnel
# connector could not be started (catch-up #503).
TUNNEL_NOTE=""
LAST="$(tail -n 1 "$RESTARTED")"
case "$LAST" in
  *"The tunnel connector could not be started"*)
    TUNNEL_NOTE=" The tunnel connector could not be started: people may not reach the site." ;;
  *"The tunnel connector is not connected yet"*)
    TUNNEL_NOTE=" The tunnel connector is not connected yet: until it is, people may not reach the site." ;;
esac
"${COMPOSE[@]}" exec -T web python manage.py check_storage 2>&1 | grep -v '"level"' || true
if [ "$TO" = r2 ]; then
  echo "Done: files now live in Cloudflare R2; the server keeps its copies until removed.$TUNNEL_NOTE$UNKNOWN_NOTE"
else
  echo "Done: files live in the server's own file store again.$TUNNEL_NOTE$UNKNOWN_NOTE"
fi
