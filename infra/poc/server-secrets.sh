#!/usr/bin/env bash
# The server's own secrets, changed from the portal (decision D136). Run by
# the VM agent as a server task (infra/poc/host-tasks.sh), never by a person
# and never with a secret on its command line:
#
#   server-secrets.sh rotate-secret-key     new DJANGO_SECRET_KEY; the old one a fallback
#   server-secrets.sh rotate-db-password    new passwords for the portal's database roles
#   server-secrets.sh rotate-kek            new CREDENTIALS_KEK and CREDENTIALS_WEB_KEK; keys sealed again
#   server-secrets.sh replace-tunnel-token  stdin: the new Cloudflare tunnel token
#   server-secrets.sh restore-secret-key    stdin (may be empty): an earlier secret key
#   server-secrets.sh tunnel-orphans        remove tunnel connectors that are not the portal's
#   server-secrets.sh recovery-kit          stdin: the kit's passphrase; $HOA_TASK_WORK/kit.out
#   server-secrets.sh restore-kit           stdin: the passphrase; $HOA_TASK_WORK/payload: the kit
#
# Every value is made here (openssl rand) or read from stdin, written only to
# the root-only .env through lib.sh's env_update (builtins only), and never
# printed. Each action checks the portal afterwards and puts the old values
# back when it does not come up. Output is plain progress lines.
set -euo pipefail
trap 'echo "ERROR: server-secrets.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
ENV_FILE="$APP_DIR/.env"
STATE_DIR="${HOA_STATE_DIR:-/var/lib/hoa-portal}"
HISTORY="$STATE_DIR/secret-key-history"
KEY_FILE="${HOA_BACKUP_KEY:-/root/hoa-backup.key}"
BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
PY=(python3 -I "$APP_DIR/infra/poc/server_secrets.py")
WORK="${HOA_TASK_WORK:-}"
ENV_COPY=""

value() { local v; v="$(env_get "$ENV_FILE" "$1" || true)"; v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; printf '%s' "${v#\'}"; }
finish_env() { env_discard_backup "$ENV_COPY"; ENV_COPY=""; }
trap 'finish_env' EXIT

# recreate_app: web and worker recreated (a restart would keep the old
# environment), then the tunnel's network and the outbound firewall checked.
# "|| return 1" (owner-approved fix, 2026-12-08): every caller runs it as
# `if ! recreate_app`, where set -e is off, so without it a failed start was
# hidden by the next lines' success and the rollback never ran.
recreate_app() {
  keep_running_version
  drain_worker  # the jobs that are running finish first (D-JOB-TIMES)
  "${COMPOSE[@]}" up -d --no-deps --force-recreate --wait --wait-timeout 240 web worker || return 1
  resume_worker || true
  cloudflared_edge_only
  egress_firewall_refresh
}

read_stdin_secret() {
  local line=""
  IFS= read -r line || true
  printf '%s' "$line"
}

# env_put_back <key>...: these keys as the copy of the old .env has them. When they
# cannot be written, that copy is the only place left with the values in use: it stays.
env_put_back() {
  env_restore_keys "$ENV_FILE" "$ENV_COPY" "$@" && return 0
  ENV_COPY="$(env_keep_backup "$ENV_COPY")"
  echo "ERROR: the old settings could NOT be written to .env. They are kept on the server, readable by root only, in $ENV_COPY." >&2
  ENV_COPY=""
  return 1
}

# --- Django secret key --------------------------------------------------------------

history_add() {
  # One earlier key per line, newest last, at most 5; root only.
  mkdir -p "$STATE_DIR"; ( umask 077; touch "$HISTORY" ); chmod 600 "$HISTORY"
  # Read in the shell itself: a key never goes on another program's command line.
  local key
  ( umask 077; { while IFS= read -r key || [ -n "$key" ]; do
      [ "$key" = "$1" ] || printf '%s\n' "$key"
    done <"$HISTORY"; printf '%s\n' "$1"; } | tail -n 5 >"$HISTORY.new" )
  chmod 600 "$HISTORY.new"; mv -f "$HISTORY.new" "$HISTORY"
}

# key_shape_ok <key> <min length>: printable, no space, comma, quote, $,
# backslash or backtick (it goes into a comma-separated .env value).
key_shape_ok() {
  local k="$1" min="$2"
  [ "${#k}" -ge "$min" ] && [ "${#k}" -le 200 ] || return 1
  case "$k" in *[[:space:]]*|*[[:cntrl:]]*|*,*|*\"*|*\'*|*\$*|*\\*|*\`*) return 1 ;; esac
  return 0
}

# join_fallbacks <current key> <max> <key>...: comma-separated, de-duplicated,
# never the current key, never a key with a comma or a quote.
join_fallbacks() {
  local current="$1" max="$2" out="" n=0 k
  shift 2
  for k in "$@"; do
    [ -n "$k" ] && [ "$k" != "$current" ] || continue
    key_shape_ok "$k" 20 || continue
    case ",$out," in *",$k,"*) continue ;; esac
    out="${out:+$out,}$k"; n=$((n + 1))
    [ "$n" -lt "$max" ] || break
  done
  printf '%s' "$out"
}

rotate_secret_key() {
  local old new fallbacks
  old="$(value DJANGO_SECRET_KEY)"
  [ -n "$old" ] || { echo "Refusing: no DJANGO_SECRET_KEY in .env." >&2; exit 1; }
  new="$(openssl rand -hex 40)"
  IFS=',' read -r -a olds <<<"$(value DJANGO_SECRET_KEY_FALLBACKS)"
  fallbacks="$(join_fallbacks "$new" 3 "$old" "${olds[@]}")"
  history_add "$old"
  echo "==> A new secret key is made on the server; the previous one stays as a fallback"
  ENV_COPY="$(env_backup "$ENV_FILE" rotate-secret-key)"
  env_update "$ENV_FILE" DJANGO_SECRET_KEY "$new" DJANGO_SECRET_KEY_FALLBACKS "$fallbacks"
  unset new old
  echo "==> Restarting the web server and the worker with it"
  if ! recreate_app; then
    echo "ERROR: the portal did not come back with the new key; the old key is put back." >&2
    env_put_back DJANGO_SECRET_KEY DJANGO_SECRET_KEY_FALLBACKS || exit 1
    recreate_app || true
    exit 1
  fi
  "${COMPOSE[@]}" exec -T web python manage.py end_all_sessions
  echo "Done: a new Django secret key is in use; everyone signs in again."
}

restore_secret_key() {
  local typed current keys=() line fallbacks
  typed="$(read_stdin_secret)"
  current="$(value DJANGO_SECRET_KEY)"
  if [ -n "$typed" ] && ! key_shape_ok "$typed" 40; then
    echo "Refusing: that is not a secret key this portal can use." >&2; exit 3
  fi
  [ -z "$typed" ] || keys+=("$typed")
  if [ -f "$HISTORY" ]; then
    while IFS= read -r line; do keys+=("$line"); done < <(tac "$HISTORY")
  fi
  IFS=',' read -r -a olds <<<"$(value DJANGO_SECRET_KEY_FALLBACKS)"
  [ "${#keys[@]}" -gt 0 ] || {
    echo "Refusing: the server kept no earlier secret key (it was changed by hand). Paste it from the password manager and ask again." >&2
    exit 3
  }
  fallbacks="$(join_fallbacks "$current" 5 "${keys[@]}" "${olds[@]}")"
  unset typed keys
  echo "==> Adding the earlier secret keys as fallbacks"
  ENV_COPY="$(env_backup "$ENV_FILE" restore-secret-key)"
  env_update "$ENV_FILE" DJANGO_SECRET_KEY_FALLBACKS "$fallbacks"
  if ! recreate_app; then
    env_put_back DJANGO_SECRET_KEY_FALLBACKS || exit 1
    recreate_app || true
    echo "ERROR: the portal did not come back; the fallbacks were put back as they were." >&2
    exit 1
  fi
  echo "Done: earlier secret keys are fallbacks again; close the vote once more."
}

# --- Database passwords -------------------------------------------------------------

# set_role_password <user> <current password> <new password>: the role
# changes its own password; Postgres receives a SCRAM verifier only.
set_role_password() {
  local user="$1" current="$2" new="$3" verifier db
  db="$(value HOA_DB_NAME)"; db="${db:-hoa}"
  verifier="$(printf '%s\n' "$new" | "${PY[@]}" scram)"
  [[ "$verifier" =~ ^SCRAM-SHA-256\$4096: ]] || { echo "Could not make a verifier." >&2; return 1; }
  PGPASSWORD="$current" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$user" -d "$db" -tAq -v ON_ERROR_STOP=1 \
    -v v="$verifier" >/dev/null <<'SQL'
ALTER ROLE CURRENT_USER PASSWORD :'v';
SQL
}

# put_back_db_roles: both roles' old passwords (rotate_db_password's own
# variables). When one will not go back, the new passwords stay in a root-only
# file on the server: without them nothing could sign in to the database.
put_back_db_roles() {
  local ok=1
  set_role_password "$app" "$app_new" "$app_old" || ok=0
  set_role_password "$owner" "$owner_new" "$owner_old" || ok=0
  if [ "$ok" -eq 1 ]; then
    shred -u "$pending" 2>/dev/null || rm -f "$pending"
    return 0
  fi
  echo "ERROR: a database role still has its new password. Both new passwords are kept on the server, readable by root only, in $pending." >&2
  return 1
}

# finish_earlier_db_rotation: an earlier run left $pending, so a role may still
# have the password only that file holds. Both roles get .env's password again
# (rotate_db_password's own variables); the file goes only once both have it.
finish_earlier_db_rotation() {
  local app_kept owner_kept
  app_kept="$(env_get "$pending" HOA_APP_DB_PASSWORD || true)"
  owner_kept="$(env_get "$pending" HOA_OWNER_DB_PASSWORD || true)"
  echo "==> An earlier change of these passwords did not finish: putting both roles right first"
  set_role_password "$app" "$app_old" "$app_old" 2>/dev/null \
    || { [ -n "$app_kept" ] && set_role_password "$app" "$app_kept" "$app_old"; } || return 1
  set_role_password "$owner" "$owner_old" "$owner_old" 2>/dev/null \
    || { [ -n "$owner_kept" ] && set_role_password "$owner" "$owner_kept" "$owner_old"; } || return 1
  shred -u "$pending" 2>/dev/null || rm -f "$pending"
}

rotate_db_password() {
  local app owner app_old owner_old app_new owner_new pending="$STATE_DIR/db-passwords-not-finished"
  app="$(value HOA_APP_DB_USER)"; owner="$(value HOA_OWNER_DB_USER)"
  app_old="$(value HOA_APP_DB_PASSWORD)"; owner_old="$(value HOA_OWNER_DB_PASSWORD)"
  [[ "$app" =~ ^[a-z_][a-z0-9_]{0,40}$ && "$owner" =~ ^[a-z_][a-z0-9_]{0,40}$ ]] \
    || { echo "Refusing: unexpected database role names in .env." >&2; exit 1; }
  [ -n "$app_old" ] && [ -n "$owner_old" ] || { echo "Refusing: a database password is missing in .env." >&2; exit 1; }
  app_new="$(openssl rand -hex 24)"; owner_new="$(openssl rand -hex 24)"
  if [ -f "$pending" ] && ! finish_earlier_db_rotation; then
    echo "Refusing: an earlier change of these passwords did not finish and could not be put right. Its passwords are kept on the server, readable by root only, in $pending; nothing changed." >&2
    exit 1
  fi
  ENV_COPY="$(env_backup "$ENV_FILE" rotate-db-password)"
  # On disk before either role changes, so a stop in between loses nothing.
  mkdir -p "$STATE_DIR"
  ( umask 077; printf 'HOA_APP_DB_PASSWORD=%s\nHOA_OWNER_DB_PASSWORD=%s\n' "$app_new" "$owner_new" >"$pending" ) \
    || { rm -f "$pending"; echo "Refusing: the server's disk could not be written to; nothing changed." >&2; exit 1; }
  # The jobs that are running finish first, while their password still works (D-JOB-TIMES).
  drain_worker
  echo "==> New passwords for the two database roles"
  if ! set_role_password "$app" "$app_old" "$app_new"; then
    rm -f "$pending"
    resume_worker || true
    echo "ERROR: the app role's password could not be changed; nothing changed." >&2; exit 1
  fi
  if ! set_role_password "$owner" "$owner_old" "$owner_new"; then
    resume_worker || true
    if set_role_password "$app" "$app_new" "$app_old"; then rm -f "$pending"
    else echo "ERROR: the app role still has its new password, kept on the server, readable by root only, in $pending." >&2; exit 1; fi
    echo "ERROR: the owner role's password could not be changed; nothing changed." >&2; exit 1
  fi
  if ! env_update "$ENV_FILE" HOA_APP_DB_PASSWORD "$app_new" HOA_OWNER_DB_PASSWORD "$owner_new"; then
    echo "ERROR: the new passwords could not be saved; the old ones are put back." >&2
    put_back_db_roles || true
    resume_worker || true
    exit 1
  fi
  echo "==> Restarting the web server and the worker with them"
  if ! recreate_app || ! "${COMPOSE[@]}" exec -T web python manage.py check_db_role >/dev/null 2>&1; then
    echo "ERROR: the portal did not come back; the old passwords are put back." >&2
    put_back_db_roles || true
    env_put_back HOA_APP_DB_PASSWORD HOA_OWNER_DB_PASSWORD || exit 1
    recreate_app || true
    exit 1
  fi
  shred -u "$pending" 2>/dev/null || rm -f "$pending"
  unset app_new owner_new app_old owner_old
  echo "Done: the database roles have new passwords."
}

# --- CREDENTIALS_KEK ----------------------------------------------------------------

# rotate_kek_to <new kek>: every saved key checked, sealed again under the new
# one in one transaction, .env changed, restart, checked again; the old key
# put back if anything fails. Since D-KEYS the root key is in the worker only,
# so the steps run there, and web's own key is replaced in the same step (a
# copy of each value web needs is sealed under the new one); the new root
# key's public key and id are written for web.
rotation_given_up() {  # the old key stays: saving keys waits no longer (else 15 minutes)
  "${COMPOSE[@]}" exec -T worker python manage.py rotate_credentials_kek --given-up || true
}

rotate_kek_to() {
  local new="$1" new_web out pub kid
  [[ "$new" =~ ^[A-Za-z0-9+/=_-]{32,200}$ ]] || { echo "Refusing: not a usable key." >&2; return 3; }
  if [ "$new" = "$(value CREDENTIALS_KEK)" ]; then echo "The key-encryption key is already this one."; return 0; fi
  new_web="$(openssl rand -hex 32)"
  echo "==> Checking every saved key opens with the current key"
  "${COMPOSE[@]}" exec -T worker python manage.py rotate_credentials_kek --check
  echo "==> Sealing every saved key again under the new keys (one transaction)"
  NEW_CREDENTIALS_KEK="$new" NEW_CREDENTIALS_WEB_KEK="$new_web" "${COMPOSE[@]}" exec -T \
    -e NEW_CREDENTIALS_KEK -e NEW_CREDENTIALS_WEB_KEK worker \
    python manage.py rotate_credentials_kek --reseal
  out="$(NEW_CREDENTIALS_KEK="$new" "${COMPOSE[@]}" exec -T -e NEW_CREDENTIALS_KEK worker \
    python manage.py credentials_public_key --new 2>/dev/null)" || out=""
  pub="$(printf '%s\n' "$out" | sed -n 's/^CREDENTIALS_PUBLIC_KEY=\([A-Za-z0-9_-]\{43\}\)$/\1/p' | head -1)"
  kid="$(printf '%s\n' "$out" | sed -n 's/^CREDENTIALS_KEK_ID=\([0-9a-f]\{16\}\)$/\1/p' | head -1)"
  if [ -z "$pub" ] || [ -z "$kid" ]; then
    echo "Refusing: the new public key could not be made; nothing changed in .env." >&2
    rotation_given_up
    return 1
  fi
  ENV_COPY="$(env_backup "$ENV_FILE" rotate-kek)"
  env_update "$ENV_FILE" CREDENTIALS_KEK "$new" CREDENTIALS_WEB_KEK "$new_web" \
    CREDENTIALS_PUBLIC_KEY "$pub" CREDENTIALS_KEK_ID "$kid"
  unset new_web
  echo "==> Restarting the web server and the worker with the new keys"
  if ! recreate_app || ! "${COMPOSE[@]}" exec -T worker python manage.py rotate_credentials_kek --verify; then
    echo "ERROR: not every key opened with the new key; the old keys are put back." >&2
    env_put_back CREDENTIALS_KEK CREDENTIALS_WEB_KEK CREDENTIALS_PUBLIC_KEY CREDENTIALS_KEK_ID || return 1
    if recreate_app; then rotation_given_up; fi
    return 1
  fi
  finish_env
  echo "Done: new key-encryption keys are in use and the old ones were removed. Download a new recovery kit."
}

rotate_kek() {
  rotate_kek_to "$(openssl rand -hex 32)"
}

# --- Cloudflare tunnel --------------------------------------------------------------

tunnel_connected() {
  local i logs
  for i in $(seq 1 24); do
    # A failed log read never counts as connected (0.126.0 Aikido review).
    logs="$("${COMPOSE[@]}" logs --since 3m cloudflared 2>/dev/null)" \
      && grep -q 'Registered tunnel connection' <<<"$logs" && return 0
    sleep 5
  done
  return 1
}

replace_tunnel_token() {
  local token
  token="$(read_stdin_secret)"
  token="${token//[[:space:]]/}"
  tunnel_token_ok "$token" >/dev/null 2>&1 || { echo "Refusing: that does not look like a tunnel token." >&2; exit 3; }
  ENV_COPY="$(env_backup "$ENV_FILE" tunnel-token)"
  env_update "$ENV_FILE" TUNNEL_TOKEN "$token"
  unset token
  echo "==> Restarting the tunnel with the new token"
  # A recreate that fails may already have stopped the old connector: the same
  # way back as a token that does not connect.
  if ! "${COMPOSE[@]}" up -d --no-deps --force-recreate cloudflared \
     || ! cloudflared_edge_only || ! tunnel_connected; then
    echo "ERROR: the tunnel did not connect with the new token; the old one is put back." >&2
    env_put_back TUNNEL_TOKEN || exit 1
    "${COMPOSE[@]}" up -d --no-deps --force-recreate cloudflared || true
    cloudflared_edge_only
    exit 1
  fi
  egress_firewall_refresh
  echo "Done: the tunnel runs with the new token."
}

# tunnel_orphan_ids: containers from a cloudflared image that are not the
# portal's own tunnel service (container ids, hex only).
tunnel_orphan_ids() {
  local own
  own="$("${COMPOSE[@]}" ps -q cloudflared 2>/dev/null | tr -cd '0-9a-f\n')" || true
  docker ps -a --no-trunc --format '{{.ID}} {{.Image}}' 2>/dev/null \
    | awk '$2 ~ /(^|\/)cloudflared([:@]|$)/ { print $1 }' \
    | tr -cd '0-9a-f\n' | while IFS= read -r id; do
        [ -n "$id" ] || continue
        grep -Fq -- "${id:0:12}" <<<"$own" || printf '%s\n' "$id"
      done
}

tunnel_orphans() {
  local id n=0
  while IFS= read -r id; do
    [[ "$id" =~ ^[0-9a-f]{12,64}$ ]] || continue
    docker rm -f "$id" >/dev/null && n=$((n + 1))
  done < <(tunnel_orphan_ids)
  if systemctl is-active --quiet cloudflared.service 2>/dev/null; then
    systemctl disable --now cloudflared.service >/dev/null 2>&1 && n=$((n + 1))
    echo "Stopped the cloudflared service installed on the server itself."
  fi
  cloudflared_edge_only
  echo "Done: $n extra tunnel connector(s) removed; the portal's tunnel keeps running."
}

# --- Ubuntu Pro / Livepatch ---------------------------------------------------------

livepatch_on() {
  [ -n "$WORK" ] && [ -d "$WORK" ] || { echo "No work folder." >&2; exit 1; }
  ( umask 077; read_stdin_secret >"$WORK/pro-token" )
  pro_attach_with_token_file "$WORK/pro-token"
  shred -u "$WORK/pro-token" 2>/dev/null || rm -f "$WORK/pro-token"
  echo "Done: Ubuntu Pro attached and Livepatch on ($(pro_states))."
}

livepatch_off() {
  command -v pro >/dev/null 2>&1 || { echo "Ubuntu Pro's client (pro) is not installed." >&2; exit 1; }
  timeout 120 pro detach --assume-yes >/dev/null
  echo "Done: Ubuntu Pro detached; Livepatch is off."
}

# --- Recovery kit -------------------------------------------------------------------

recovery_kit() {
  local pass facts newest made read_note
  [ -n "$WORK" ] && [ -d "$WORK" ] || { echo "No work folder." >&2; exit 1; }
  [ -s "$KEY_FILE" ] || { echo "Refusing: there is no backup key yet; take a backup first." >&2; exit 3; }
  pass="$(read_stdin_secret)"
  made="$(date -u +%Y-%m-%dT%H:%MZ)"
  newest="$(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '20*Z' -printf '%f\n' 2>/dev/null \
    | LC_ALL=C sort | tail -1 | tr -cd '0-9TZ-')" || newest=""
  facts="$("${COMPOSE[@]}" exec -T web python manage.py recovery_facts 2>/dev/null | tail -1)" || facts='{}'
  python3 -I - "$facts" "$made" "$BACKUP_ROOT" "${newest:-none yet}" >"$WORK/facts.json" <<'PY'
import json, sys
try:
    facts = json.loads(sys.argv[1])
except ValueError:
    facts = {}
facts.update({"made": sys.argv[2], "backup_dir": sys.argv[3], "newest_backup": sys.argv[4]})
print(json.dumps(facts))
PY
  # D137: the off-site bucket's read-only key (never the write key), read
  # inside the worker (D-KEYS) into a root-only file, put in the kit, then shredded.
  ( umask 077; : >"$WORK/read.json" )
  "${COMPOSE[@]}" exec -T worker python manage.py recovery_read_key >"$WORK/read.json" 2>/dev/null \
    || echo '{}' >"$WORK/read.json"
  if ! printf '%s\n' "$pass" | "${PY[@]}" kit-make "$WORK/facts.json" "$KEY_FILE" "$ENV_FILE" "$WORK/kit.out" "$WORK/read.json"; then
    unset pass; shred -u "$WORK/read.json" 2>/dev/null || rm -f "$WORK/read.json"; exit 3
  fi
  unset pass
  if grep -q '"secret_access_key"' "$WORK/read.json"; then read_note="with the off-site read-only key"; else read_note="without an off-site read-only key (none saved)"; fi
  shred -u "$WORK/read.json" 2>/dev/null || rm -f "$WORK/read.json"
  echo "Done: recovery kit made ($made), $read_note, encrypted with the passphrase; ready for one download."
}

restore_kit() {
  local pass line key="" kek="" stamp name
  local -a read=() records=()
  [ -n "$WORK" ] && [ -s "$WORK/payload" ] || { echo "Refusing: no kit was uploaded." >&2; exit 3; }
  pass="$(read_stdin_secret)"
  ( umask 077; : >"$WORK/opened" )
  if ! printf '%s\n' "$pass" | "${PY[@]}" kit-open "$WORK/payload" >"$WORK/opened"; then
    unset pass; exit 3
  fi
  unset pass
  while IFS= read -r line; do
    case "$line" in
      BACKUP_ENCRYPTION_KEY=*) key="${line#*=}" ;;
      CREDENTIALS_KEK=*) kek="${line#*=}" ;;
      # D137: the off-site read-only access (kit-open checked each value).
      BACKUP_S3_READ_BUCKET=*|BACKUP_S3_READ_ENDPOINT_URL=*|BACKUP_S3_READ_REGION=*|BACKUP_S3_READ_ACCESS_KEY_ID=*|BACKUP_S3_READ_SECRET_ACCESS_KEY=*)
        name="${line%%=*}"; read+=("$name" "${line#*=}") ;;
      # The keys the restored records are read with (newer kits; both or none).
      AUDIT_HASH_KEY=*|BOOKS_PACKAGE_KEY=*)
        name="${line%%=*}"; records+=("$name" "${line#*=}") ;;
    esac
  done <"$WORK/opened"
  shred -u "$WORK/opened" 2>/dev/null || rm -f "$WORK/opened"
  [ -n "$key" ] && [ -n "$kek" ] || { echo "Refusing: the kit does not hold both keys." >&2; exit 3; }
  echo "==> The backup key"
  stamp="$(date -u +%Y%m%dT%H%MZ)"
  if [ -s "$KEY_FILE" ] && [ "$(head -c 400 "$KEY_FILE" | tr -d '\n')" != "$key" ]; then
    mv -f "$KEY_FILE" "$KEY_FILE.before-kit-$stamp"; chmod 600 "$KEY_FILE.before-kit-$stamp"
    echo "    the server's own backup key was kept as $(basename "$KEY_FILE").before-kit-$stamp"
  fi
  ( umask 077; printf '%s\n' "$key" >"$KEY_FILE.new" ); chmod 600 "$KEY_FILE.new"; mv -f "$KEY_FILE.new" "$KEY_FILE"
  unset key
  if [ "${#read[@]}" -eq 10 ]; then
    echo "==> The off-site read-only key"
    ENV_COPY="$(env_backup "$ENV_FILE" restore-kit)"
    env_update "$ENV_FILE" "${read[@]}"
    finish_env
  fi
  if [ "${#records[@]}" -eq 4 ]; then
    # So addresses whose email bounced still match their records and earlier books
    # packages still verify once the backup is restored.
    echo "==> The keys the restored records are read with"
    ENV_COPY="$(env_backup "$ENV_FILE" restore-kit)"
    env_update "$ENV_FILE" "${records[@]}"
    finish_env
  fi
  echo "==> The key-encryption key"
  # Recreates web and worker, which then read the read-only key too.
  rotate_kek_to "$kek"
  unset kek
  if [ "${#records[@]}" -eq 4 ] && [ "${#read[@]}" -ne 10 ]; then
    records=()
    recreate_app
  fi
  records=()
  if [ "${#read[@]}" -eq 10 ]; then
    read=()
    recreate_app
    echo "Done: the kit's keys and the off-site read-only key are in place. Next: Restore from a backup (the newest off-site backup)."
  else
    echo "Done: the kit's keys are in place (this kit has no off-site read-only key). Next: the off-site keys on Keys and connections, then Restore from a backup."
  fi
}

case "${1:-}" in
  rotate-secret-key) rotate_secret_key ;;
  rotate-db-password) rotate_db_password ;;
  rotate-kek) rotate_kek ;;
  replace-tunnel-token) replace_tunnel_token ;;
  restore-secret-key) restore_secret_key ;;
  tunnel-orphans) tunnel_orphans ;;
  tunnel-orphan-count) tunnel_orphan_ids | grep -c . || true ;;
  livepatch-on) livepatch_on ;;
  livepatch-off) livepatch_off ;;
  recovery-kit) recovery_kit ;;
  restore-kit) restore_kit ;;
  *) echo "Unknown action." >&2; exit 2 ;;
esac
