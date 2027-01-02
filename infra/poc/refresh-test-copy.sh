#!/usr/bin/env bash
# Refresh the test box from the newest masked production copy (decision
# D132). Run by the VM agent as the refresh_test_copy server task
# (infra/poc/host-tasks.sh) on the test box only; it takes no arguments.
# By hand:
#
#   sudo bash /opt/hoa-portal/infra/poc/refresh-test-copy.sh
#
# Steps, each stopping the refresh if it fails:
#   1. refuse unless .env says ENVIRONMENT=test;
#   2. find the newest copy under test-copies/ in the backup bucket, download
#      it, check production's signature over the whole file and decrypt it
#      with this test box's own key (manage.py testcopy_fetch in the worker;
#      the private key never leaves this server) into a root-only folder;
#   3. stop web and worker; empty the database (empty-database.sql); load the
#      copy; migrate and re-apply the runtime grants;
#   4. start web and worker; manage.py testcopy_finish writes placeholder
#      files and emails a one-time sign-in link for a new test operator
#      sysadmin to TEST_EMAIL_INBOX (every login in the copy has no password
#      or second factor);
#      Before step 3 this box's own Keys and connections are set aside (manage.py
#      testcopy_credentials --export: sealed under a key derived from this box's
#      CREDENTIALS_KEK into a root-only file, never printed or sent) with web
#      stopped, so nothing is saved after it, and put back after the load
#      (--restore) before testcopy_finish, so the keys are set once in the
#      browser; the loaded copy holds none of production's;
#   5. the decrypted (masked) dump is deleted, whatever happened; the sealed
#      keys file only once the keys are back, so a refresh that stops halfway
#      loses none of them: the next one puts them back.
# On a failure after the database was emptied the test box stays empty and
# stopped-then-started; run the refresh again (no live data is ever here).
set -euo pipefail
trap 'echo "ERROR: refresh-test-copy.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
[ "$#" -eq 0 ] || { echo "Refusing: refresh-test-copy.sh takes no arguments." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR." >&2; exit 1; }

COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
env_value() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
[ "$(env_value ENVIRONMENT)" = test ] \
  || { echo "Refusing: this is not the test box (.env has no ENVIRONMENT=test)." >&2; exit 1; }
DB_NAME="$(env_value HOA_DB_NAME)"; DB_NAME="${DB_NAME:-hoa}"
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"
APP_USER="$(env_value HOA_APP_DB_USER)"
[ -n "$OWNER_USER" ] && [ -n "$APP_USER" ] || { echo "Refusing: the database roles are not in .env." >&2; exit 1; }
psql_owner() {
  PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" -tAq -v ON_ERROR_STOP=1 "$@"
}

WORK="$(mktemp -d /root/hoa-testcopy.XXXXXX)"
chmod 700 "$WORK"
remove_work() {
  if [[ "$WORK" == /root/hoa-testcopy.* ]] && [ -d "$WORK" ]; then
    if command -v shred >/dev/null; then find "$WORK" -type f -exec shred -u {} + 2>/dev/null || true; fi
    find "$WORK" -mindepth 1 -delete 2>/dev/null || true
    rmdir "$WORK" 2>/dev/null || true
  fi
}
STOPPED=0
EXPORTED=0  # 1 while the kept keys are also still in the database
finish() {
  local rc=$?
  trap - ERR
  if [ "$STOPPED" -eq 1 ]; then
    echo "==> Restarting after a failure (exit $rc); the error is above"
    "${COMPOSE[@]}" start web worker >/dev/null 2>&1 || true
  fi
  if [ "$EXPORTED" -eq 1 ]; then drop_kept_keys; fi
  remove_work
  exit "$rc"
}
trap finish EXIT
trap 'exit 143' TERM INT

# With an earlier refresh's kept keys on this server, the database lost them:
# they go back before anything else, because the copy may be fetched with one
# of them. A load that stopped halfway ($LOADING) leaves no usable tables, so
# those are made again first (nothing here is live data).
KEYS_KEEP="${KEYS_KEEP_FILE:-/root/.hoa-testcopy-keys.sealed}"
LOADING="$KEYS_KEEP.loading"
drop_kept_keys() { shred -u "$KEYS_KEEP" 2>/dev/null || rm -f "$KEYS_KEEP"; }
worker_answers() {
  for _ in $(seq 1 24); do
    "${COMPOSE[@]}" exec -T worker python manage.py check --database default >/dev/null 2>&1 && return 0
    sleep "${WORKER_POLL_SECONDS:-5}"
  done
  return 1
}
# Every step says "|| return 1": the caller's "||" switches set -e off in here.
put_back_kept_keys() {
  local held
  held="$(psql_owner -c "SELECT to_regclass('public.core_credentialchange') IS NOT NULL" | tr -cd 'tf')" || return 1
  [ -n "$held" ] || return 1
  # Keys in the database were saved since (the masked copy has none), so the
  # tables are whole whatever $LOADING says: never emptied here.
  if [ "$held" = t ] && [ "$(psql_owner -c "SELECT count(*) FROM core_credentialchange" | tr -cd '0-9')" != 0 ]; then
    rm -f "$LOADING"
    return 0  # the export below keeps them, and the earlier file too
  fi
  if [ "$held" = f ] || [ -f "$LOADING" ]; then
    echo "==> An earlier refresh stopped while it loaded the copy: making the tables again"
    STOPPED=1
    "${COMPOSE[@]}" stop web worker >/dev/null 2>&1 || return 1
    psql_owner -v app="$APP_USER" >/dev/null <"$APP_DIR/infra/poc/empty-database.sql" || return 1
    "${COMPOSE[@]}" run --rm -T --no-deps migrate >/dev/null || return 1
    "${COMPOSE[@]}" run --rm -T --no-deps migrate manage apply_db_grants >/dev/null || return 1
    rm -f "$LOADING"
    "${COMPOSE[@]}" start web worker >/dev/null || return 1
    STOPPED=0
    worker_answers || return 1
  fi
  echo "==> Putting back the keys an earlier refresh kept on $(date -r "$KEYS_KEEP" '+%Y-%m-%d %H:%M')"
  "${COMPOSE[@]}" exec -T worker python manage.py testcopy_credentials --restore <"$KEYS_KEEP" || return 1
  drop_kept_keys  # in the database again, and exported anew below
}
if [ -f "$KEYS_KEEP" ]; then
  put_back_kept_keys || { echo "Refusing: the keys kept by an earlier refresh could not be put back. They stay, sealed, on this server." >&2; exit 1; }
fi

echo "==> Finding the newest masked copy"
STAMP="$("${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py testcopy_fetch --newest | LC_ALL=C tr -cd '0-9TZ-')"
backup_stamp_ok "$STAMP" || { echo "Refusing: no test copy in the bucket." >&2; exit 1; }

echo "==> Downloading $STAMP, checking production's signature and decrypting it"
# Inside the worker, unlike other off-site steps: a container of its own would put the opened
# copy in Docker's log as well, and that is never shredded.
"${COMPOSE[@]}" exec -T worker python manage.py testcopy_fetch --stamp "$STAMP" >"$WORK/copy.dump"
chmod 600 "$WORK/copy.dump"
"${COMPOSE[@]}" exec -T postgres pg_restore -l <"$WORK/copy.dump" >/dev/null \
  || { echo "Refusing: the copy does not read as a database dump." >&2; exit 1; }

umask 077
# D-AUTOINSTALL (owner 2026-12-11: releases keep installing on the test box,
# a refresh included): this box's own "Install new releases automatically"
# and the release its last install went for, put back after the load (the
# copy brings production's, always off). Tolerant of a database without the
# columns; a value read here is reduced to t/f and hex before it is used.
# Kept in a file until they are back (0.97.0 review BUG-004): a refresh that
# stops after the load, and its re-run, would otherwise read the copy's "off".
AUTO_KEEP="${AUTO_KEEP_FILE:-/root/.hoa-testcopy-auto-install}"
# A saved file more than a week old is from a refresh long past, not the one
# being re-run: it is not used (0.98.0 review, info), and its age is shown.
if [ -f "$AUTO_KEEP" ] && [ -n "$(find "$AUTO_KEEP" -maxdepth 0 -mmin +10080 2>/dev/null)" ]; then
  echo "==> Ignoring automatic-install settings saved by a refresh more than a week ago ($(date -r "$AUTO_KEEP" '+%Y-%m-%d %H:%M'))"
  rm -f "$AUTO_KEEP"
fi
if [ -f "$AUTO_KEEP" ]; then
  echo "==> An earlier refresh stopped before it put automatic installs back: using what it saved on $(date -r "$AUTO_KEEP" '+%Y-%m-%d %H:%M')"
  read -r AUTO_ON AUTO_COMMIT _ <"$AUTO_KEEP" || true
  AUTO_ON="$(printf '%s' "${AUTO_ON:-}" | tr -cd 'tf' | cut -c1)"
  AUTO_COMMIT="$(printf '%s' "${AUTO_COMMIT:-}" | tr -cd '0-9a-f' | cut -c1-40)"
else
  AUTO_ON="$(psql_owner -c "SELECT auto_install FROM core_updatestatus WHERE id = 1" 2>/dev/null \
    | head -1 | tr -cd 'tf' | cut -c1)" || AUTO_ON=""
  AUTO_COMMIT="$(psql_owner -c "SELECT auto_install_commit FROM core_updatestatus WHERE id = 1" 2>/dev/null \
    | head -1 | tr -cd '0-9a-f' | cut -c1-40)" || AUTO_COMMIT=""
  (umask 077; printf '%s %s\n' "${AUTO_ON:-f}" "$AUTO_COMMIT" >"$AUTO_KEEP")
fi

echo "==> Stopping the portal"
STOPPED=1
"${COMPOSE[@]}" stop web >/dev/null 2>&1
echo "==> Keeping this test box's own Keys and connections (sealed for transfer, never leaves this server)"
# With web stopped nobody can save another key after this. The file outlives a
# refresh that stops halfway: a database that then holds no keys (the masked
# copy has none) is never exported over the ones kept before.
KEPT="$("${COMPOSE[@]}" exec -T worker python manage.py testcopy_credentials --export 2>&1 >"$WORK/keys.sealed")" \
  || { printf '%s\n' "$KEPT" | tail -3 >&2; echo "Refusing: this box's own keys could not be set aside; the database was not touched." >&2; exit 1; }
KEPT="$(sed -n 's/^Kept \([0-9]\{1,6\}\) setting(s).*/\1/p' <<<"$KEPT" | tail -1)"
if [ -f "$KEYS_KEEP" ] && [ "${KEPT:-0}" -eq 0 ]; then
  echo "    An earlier refresh stopped before it put the keys back: using what it kept on $(date -r "$KEYS_KEEP" '+%Y-%m-%d %H:%M')"
else
  if [ -f "$KEYS_KEEP" ]; then
    # Keys were saved in the browser since: the earlier file may hold others.
    EARLIER="$KEYS_KEEP.$(date -r "$KEYS_KEEP" +%Y%m%dT%H%M%S)"
    mv -f "$KEYS_KEEP" "$EARLIER"
    echo "    Keys saved since an earlier refresh stopped are used. That refresh's own stay, sealed, in $EARLIER; delete it once every key on Keys and connections is right."
  fi
  cp "$WORK/keys.sealed" "$KEYS_KEEP.new"
  chmod 600 "$KEYS_KEEP.new"
  sync "$KEYS_KEEP.new"
  mv -f "$KEYS_KEEP.new" "$KEYS_KEEP"
  EXPORTED=1
fi
"${COMPOSE[@]}" stop worker >/dev/null 2>&1
touch "$LOADING"
EXPORTED=0
echo "==> Emptying the database (table by table)"
psql_owner -v app="$APP_USER" >/dev/null <"$APP_DIR/infra/poc/empty-database.sql"
echo "==> Loading the masked copy"
PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
  pg_restore -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" --no-owner --role="$OWNER_USER" \
  --exit-on-error <"$WORK/copy.dump"
echo "==> Bringing it up to the installed release and the runtime grants"
"${COMPOSE[@]}" run --rm -T --no-deps migrate >/dev/null
"${COMPOSE[@]}" run --rm -T --no-deps migrate manage apply_db_grants >/dev/null
rm -f "$LOADING"
if [ "$AUTO_ON" = t ]; then
  echo "==> Keeping automatic installs on for this test box"
  if ! psql_owner -v commit="$AUTO_COMMIT" >/dev/null <<'SQL'
UPDATE core_updatestatus SET auto_install = true, auto_install_commit = :'commit' WHERE id = 1;
SQL
  then
    echo "Note: automatic installs could not be kept on; switch them on again on System status." >&2
  else
    rm -f "$AUTO_KEEP"
  fi
else
  rm -f "$AUTO_KEEP"
fi

echo "==> Starting the portal"
"${COMPOSE[@]}" start web worker >/dev/null
STOPPED=0
cloudflared_edge_only
for _ in $(seq 1 24); do
  "${COMPOSE[@]}" exec -T web python manage.py check --database default >/dev/null 2>&1 && break
  sleep 5
done

echo "==> Putting this test box's own Keys and connections back (sealed under its own CREDENTIALS_KEK)"
"${COMPOSE[@]}" exec -T worker python manage.py testcopy_credentials --restore <"$KEYS_KEEP" \
  || { echo "ERROR: the keys could not be put back. They are kept, sealed, on this server; run the refresh again." >&2; exit 1; }
drop_kept_keys

echo "==> Placeholder files and the test operator's one-time sign-in link"
"${COMPOSE[@]}" exec -T worker python manage.py testcopy_finish --stamp "$STAMP"
echo "Loaded the masked copy of $STAMP. The test operator's sign-in link is in the test inbox."
