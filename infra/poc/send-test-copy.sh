#!/usr/bin/env bash
# Send a masked copy of production to the test box (decision D132). Run by the
# VM agent as the send_test_copy server task (infra/poc/host-tasks.sh) once a
# sysadmin asked and another board member approved it; it takes no arguments.
# By hand (the same checks, no approval: only for the server's own operator):
#
#   sudo bash /opt/hoa-portal/infra/poc/send-test-copy.sh
#
# Nothing unmasked leaves this server:
#   1. the newest local backup is checked (keyed checksum, as the restore
#      drill does) and restored into a temporary database on this server's
#      Postgres, hoa_maskcopy_<stamp> (never the live database; the live
#      portal keeps running and is not touched);
#   2. manage.py mask_copy (the owner role) migrates and masks it in place
#      and refuses to go on if any real name, email, phone or street is left
#      (core/maskcopy.py);
#   3. the masked database is dumped straight into manage.py testcopy_seal
#      (the worker), which encrypts it to the test box's public key, signs it
#      with production's key and uploads it under test-copies/ in the backup
#      bucket; the plaintext dump is never written to disk;
#   4. the temporary database is deleted, whatever happened.
set -euo pipefail
trap 'echo "ERROR: send-test-copy.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
[ "$#" -eq 0 ] || { echo "Refusing: send-test-copy.sh takes no arguments." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is needed (apt-get install python3)." >&2; exit 1; }

# One send at a time: a second would delete the first one's temporary database (#619).
send_lock="$(root_lock_file test-copy "$APP_DIR")" || exit 1
exec 7<"$send_lock"
flock -n 7 || { echo "Refusing: a masked copy is being sent already; try again when it is done." >&2; exit 1; }

BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
KEY_FILE="${HOA_BACKUP_KEY:-/root/hoa-backup.key}"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
env_value() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
ENVIRONMENT_NAME="$(env_value ENVIRONMENT)"
[ "${ENVIRONMENT_NAME:-production}" = production ] \
  || { echo "Refusing: this is not production (ENVIRONMENT=$ENVIRONMENT_NAME); the test box does not send copies." >&2; exit 1; }
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"
LIVE_DB="$(env_value HOA_DB_NAME)"; LIVE_DB="${LIVE_DB:-hoa}"
[ -n "$OWNER_USER" ] || { echo "Refusing: the database roles are not in .env." >&2; exit 1; }
[ -f "$KEY_FILE" ] || { echo "Refusing: the backup key $KEY_FILE is not on this server." >&2; exit 1; }
decrypt() { openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$KEY_FILE"; }
# SQL on stdin as the owner role against one database; values as psql variables.
psql_db() {
  local db="$1"; shift
  PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$OWNER_USER" -d "$db" -tAq -v ON_ERROR_STOP=1 "$@"
}

SRC="$(ls -1d "$BACKUP_ROOT"/*/ 2>/dev/null | sort | tail -1)"; SRC="${SRC%/}"
STAMP="${SRC##*/}"
backup_stamp_ok "$STAMP" && [ -f "$SRC/db.dump.enc" ] && [ ! -L "$SRC" ] \
  || { echo "Refusing: no complete backup in $BACKUP_ROOT to copy." >&2; exit 1; }

echo "==> Checking the backup $STAMP was made with this server's key and not altered"
SIGNED="$(python3 -I "$APP_DIR/infra/poc/backup_mac.py" verify "$SRC" "$KEY_FILE")" \
  || { echo "Refusing: the backup $STAMP failed its keyed checksum." >&2; exit 1; }
[ "$SIGNED" = "$STAMP" ] || { echo "Refusing: the backup's keyed checksum names another time." >&2; exit 1; }

# The temporary database: a fixed prefix and the checked stamp in lower case.
COPY_DB="hoa_maskcopy_$(LC_ALL=C tr -cd '0-9TZ' <<<"$STAMP" | tr 'TZ' 'tz')"
[[ "$COPY_DB" =~ ^hoa_maskcopy_[0-9]{8}t[0-9]{4}z$ ]] && [ "$COPY_DB" != "$LIVE_DB" ] \
  || { echo "Refusing: bad temporary database name." >&2; exit 1; }

drop_copy() {
  psql_db postgres -v db="$COPY_DB" >/dev/null 2>&1 <<'SQL'
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :'db';
DROP DATABASE IF EXISTS :"db";
SQL
}
# The temporary database can hold real records until it is masked: said to be gone
# only when Postgres says so, asked a few times while it restarts: within the 30 s the
# server tasks give a stopped task before they kill it.
finish() {
  local rc=$? try
  trap - EXIT
  echo "==> Deleting the temporary database $COPY_DB"
  for try in 1 2 3 4 5 6; do
    drop_copy && exit "$rc"
    [ "$try" -eq 6 ] || sleep "${DROP_RETRY_SECONDS:-4}"
  done
  echo "ERROR: the temporary database $COPY_DB could not be deleted and may hold real records: send the copy again, which deletes it first." >&2
  [ "$rc" -ne 0 ] || rc=1
  exit "$rc"
}
trap finish EXIT

# One left by an earlier run that could not delete it, whatever its backup was.
LEFT="$(psql_db postgres <<'SQL'
SELECT datname FROM pg_database WHERE datname ~ '^hoa_maskcopy_[0-9]{8}t[0-9]{4}z$';
SQL
)" || { echo "Refusing: the database server does not answer." >&2; exit 1; }
while IFS= read -r db; do
  [[ "$db" =~ ^hoa_maskcopy_[0-9]{8}t[0-9]{4}z$ ]] && [ "$db" != "$LIVE_DB" ] || continue
  COPY_DB="$db" drop_copy || { echo "Refusing: an earlier temporary database could not be deleted." >&2; exit 1; }
done <<<"$LEFT"
echo "==> Restoring the backup into the temporary database $COPY_DB"
psql_db postgres -v db="$COPY_DB" -v owner="$OWNER_USER" >/dev/null <<'SQL'
CREATE DATABASE :"db" OWNER :"owner";
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
SQL
decrypt <"$SRC/db.dump.enc" | PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
  pg_restore -h 127.0.0.1 -U "$OWNER_USER" -d "$COPY_DB" --no-owner --no-acl \
  --role="$OWNER_USER" --exit-on-error

echo "==> Masking the copy (every person fictional; refuses if anything real is left)"
"${COMPOSE[@]}" run --rm -T --no-deps migrate manage mask_copy --copy-db "$COPY_DB"

echo "==> Encrypting the masked copy to the test box and uploading it"
# Straight from pg_dump into the sealer: the masked dump is never on disk. The end
# mark follows only a pg_dump that finished: without it the sealer uploads nothing.
dump_masked() {
  PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    pg_dump -h 127.0.0.1 -U "$OWNER_USER" -d "$COPY_DB" -Fc --no-owner --no-acl </dev/null \
    && printf 'HOA-MASKED-DUMP-WHOLE'
}
dump_masked | "${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py testcopy_seal --stamp "$STAMP"

echo "Sent a masked copy of the backup of $STAMP to the test box (test-copies/ in the backup bucket)."
