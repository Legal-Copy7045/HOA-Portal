#!/usr/bin/env bash
# Nightly encrypted backup of the portal: the database and every uploaded file.
#
#   sudo bash /opt/hoa-portal/infra/poc/backup.sh             # back up now
#   sudo bash /opt/hoa-portal/infra/poc/backup.sh --install   # also install the nightly timer
#   sudo bash /opt/hoa-portal/infra/poc/backup.sh --keep      # a kept safety backup (D98)
#   sudo bash /opt/hoa-portal/infra/poc/backup.sh --before-update   # whole here is enough
#
# Writes to /var/backups/hoa-portal/<date>/, encrypted with the key in
# /root/hoa-backup.key (created on first run - COPY IT SOMEWHERE SAFE AND
# OFFLINE: without it the backups cannot be restored). Old backups are removed by the portal's retention counts (D118).
# If BACKUP_S3_BUCKET is set in .env, the encrypted files are also copied
# off-site. Nothing is ever decrypted on the way out. --keep (the safety
# backup restore-portal.sh takes first) marks the folder with a KEEP file, so
# retention leaves it; remove it by hand once it is not needed.
set -euo pipefail
trap 'echo "ERROR: backup.sh stopped at line $LINENO (exit $?)." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "$0")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is needed (apt-get install python3)." >&2; exit 1; }

BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
KEY_FILE="${HOA_BACKUP_KEY:-/root/hoa-backup.key}"
# Only a safety net now: the portal removes old backups by the daily / weekly /
# monthly counts on Backup schedule (D118, prune-backups.sh).
KEEP_DAYS="${HOA_BACKUP_KEEP_DAYS:-400}"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)

env_value() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }

# With web or the worker stopped (an update cut off by a power failure), what needs them
# runs in a container of its own, so a backup never waits for a portal that is down.
service_command() {
  if [ -n "$("${COMPOSE[@]}" ps -q --status running "$1" </dev/null 2>/dev/null)" ]; then
    echo "exec -T $1"
  else
    echo "run --rm -T --no-deps $1"
  fi
}

INSTALL=0
KEEP_MARK=0
HERE_IS_ENOUGH=0  # a failed off-site copy is only a warning
for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=1 ;;
    --keep) KEEP_MARK=1; HERE_IS_ENOUGH=1 ;;
    --before-update) HERE_IS_ENOUGH=1 ;;
    *) echo "Unknown option $arg." >&2; exit 1 ;;
  esac
done

if [ "$INSTALL" -eq 1 ]; then
  cat > /etc/systemd/system/hoa-backup.service <<UNIT
[Unit]
Description=Nightly encrypted backup of the HOA portal
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/bash $APP_DIR/infra/poc/backup.sh
UNIT
  cat > /etc/systemd/system/hoa-backup.timer <<'UNIT'
[Unit]
Description=Nightly HOA portal backup

[Timer]
OnCalendar=*-*-* 02:30:00
RandomizedDelaySec=20m
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now hoa-backup.timer >/dev/null
  echo "Nightly backup installed (next run: $(systemctl show hoa-backup.timer -p NextElapseUSecRealtime --value))."
fi

if [ ! -f "$KEY_FILE" ]; then
  umask 077
  openssl rand -base64 48 > "$KEY_FILE"
  chmod 600 "$KEY_FILE"
  echo "Created the backup key $KEY_FILE."
  echo ">>> Copy it somewhere safe and offline now (password manager or printed)."
  echo ">>> Without it, these backups cannot be restored."
fi
# Watch the key as harden-host.sh does: that skips a key not made yet, and one put
# back from a recovery kit comes after it.
AUDIT_RULES="${HOA_AUDIT_RULES:-/etc/audit/rules.d/hoa-portal.rules}"
if [ -f "$AUDIT_RULES" ] && ! grep -q 'hoa_backup_key$' "$AUDIT_RULES"; then
  echo "-w $KEY_FILE -p rwa -k hoa_backup_key" >>"$AUDIT_RULES"
  if ! augenrules --load >/dev/null 2>&1; then
    if auditctl -s 2>/dev/null | grep -qE '^enabled[ =]+2'; then
      # Locked until the server restarts, which then loads this line too (#592).
      echo "The audit rules are locked: the audit log watches the backup key after the server's next restart." >&2
    else
      sed -i '/hoa_backup_key$/d' "$AUDIT_RULES"  # the next backup tries again
      echo "The audit log does not watch the backup key yet." >&2
    fi
  fi
fi

mkdir -p "$BACKUP_ROOT"
# A folder of its own: two backups in one minute would share a name, and the
# second would write over the first (even one marked to be kept).
for _ in $(seq 1 30); do
  STAMP="$(date -u +%Y-%m-%dT%H%MZ)"
  DEST="$BACKUP_ROOT/$STAMP"
  mkdir "$DEST" 2>/dev/null && break
  [ -e "$DEST" ] || { echo "Could not make the backup folder $DEST." >&2; exit 1; }
  echo "==> A backup of this minute is already there; waiting for the next minute"
  DEST=""
  sleep "${BACKUP_RETRY_SECONDS:-5}"
done
[ -n "$DEST" ] || { echo "Another backup keeps this minute's folder; nothing was written." >&2; exit 1; }
chmod 700 "$BACKUP_ROOT" "$DEST"
# HMAC-SHA256 is written last: without it this backup was cut off and is of no use.
MADE="$DEST"
# shellcheck disable=SC2329 # run by the trap
remove_unfinished() { [ -f "$MADE/HMAC-SHA256" ] || rm -rf -- "$MADE"; }
trap remove_unfinished EXIT
read -ra WEB <<<"$(service_command web)"
# What opens the off-site bucket never runs inside the worker: that needs about 160 MB, and
# with both over the worker's limit the server kills the larger one, the worker, and the
# upload with it (D-OFFSITE-OWN-MEMORY). Its own container has the worker's keys and limits.
WORKER=(run --rm -T --no-deps worker)
export COMPOSE_PROGRESS=quiet  # no "Container ... Created" lines in the task's output
encrypt() { openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$KEY_FILE"; }

DB_NAME="$(env_value HOA_DB_NAME)"; DB_NAME="${DB_NAME:-hoa}"
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"

echo "==> Database"
# D137: the key tables' row counts just before and just after the dump (the
# dump's own counts lie between), for the disaster recovery test's manifest.
# Counts and table names only.
BEFORE="$("${COMPOSE[@]}" "${WEB[@]}" python manage.py backup_manifest 2>/dev/null)" || BEFORE=""
# The secret-choice mixing pool (governance_pendingsecretchoice, D56) stays
# in the dump on purpose. Excluding it (--exclude-table-data) would make a
# restore taken during an open vote lose the choices still waiting there
# while keeping the "this home voted" rows, and those homes could not vote
# again: a binding vote would silently miss ballots. Pooled choices are
# sealed (D68) under a key derived from DJANGO_SECRET_KEY, which lives only in
# .env and is never in this backup: a dump taken while a secret vote,
# election or anonymous survey is open pairs each pooled row with a casting
# order, but the row is ciphertext. Keep .env apart from these backups, and
# restore with the same DJANGO_SECRET_KEY (or it in
# DJANGO_SECRET_KEY_FALLBACKS) or pooled ballots cannot be counted.
# Who is using the portal at this moment (core_portalpresence, D-BUSY) is of no
# use after a restore: the table goes in the dump empty.
# The password goes through the environment, not the command line, so it
# never shows in the host's process list (SEC-008).
PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
  pg_dump -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" -Fc --no-owner \
  --exclude-table-data=core_portalpresence \
  | encrypt > "$DEST/db.dump.enc"

if [ -n "$BEFORE" ]; then
  printf '%s' "$BEFORE" | "${COMPOSE[@]}" "${WEB[@]}" python manage.py backup_manifest --merge \
    > "$DEST/MANIFEST.json" 2>/dev/null || rm -f "$DEST/MANIFEST.json"
  [ -s "$DEST/MANIFEST.json" ] || rm -f "$DEST/MANIFEST.json"
fi
[ -f "$DEST/MANIFEST.json" ] || echo "    (no row-count manifest: the disaster recovery test will say so)"

echo "==> Uploaded files"
"${COMPOSE[@]}" "${WEB[@]}" python manage.py export_files --out - 2>/dev/null \
  | encrypt > "$DEST/files.tar.enc"

( cd "$DEST" && sha256sum db.dump.enc files.tar.enc > SHA256SUMS )
if [ "$KEEP_MARK" -eq 1 ]; then
  echo "Safety backup taken before a restore; kept until removed by hand." > "$DEST/KEEP"
fi
# A keyed checksum over the stamp, the name and the bytes of each file, with a
# key derived from the backup key: someone who can write to the off-site
# bucket cannot swap in, rename or replay an older file without the key
# (SEC-008, R2-003). The key is read from its file inside python, never put
# on a command line (R2-004). Checked before every restore.
python3 -I "$APP_DIR/infra/poc/backup_mac.py" sign "$DEST" "$KEY_FILE" "$STAMP"
# Release number and commit, e.g. 0.6.0-be6a62d (D37).
echo "$(tr -cd '0-9.' < "$APP_DIR/VERSION" 2>/dev/null | cut -c1-20)-$(git -c safe.directory="$APP_DIR" -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)" > "$DEST/APP_VERSION"
du -sh "$DEST" | awk '{print "    size: "$1}'
# System status and the health alerts read these (core/health.py "Backups").
"${COMPOSE[@]}" "${WEB[@]}" python manage.py backup_heartbeat --kind local

# KEEP goes first: a safety backup is never there without its mark.
# APP_VERSION is a label only (which code made the backup), not covered
# by the keyed checksum; the restore drill shows it sanitised.
# HMAC-SHA256 goes last: a copy counts as whole once it is there (core/offsite.py).
NOT_SENT=""  # which file did not go, and why where the upload could not say so itself
copy_offsite() {
  local f rc try again
  for f in KEEP APP_VERSION MANIFEST.json db.dump.enc files.tar.enc SHA256SUMS HMAC-SHA256; do
    [ -f "$DEST/$f" ] || continue
    again=()
    for try in 1 2; do
      rc=0
      "${COMPOSE[@]}" "${WORKER[@]}" python manage.py push_backup --name "$STAMP-$f" "${again[@]}" \
        < "$DEST/$f" || rc=$?
      [ "$rc" -ne 0 ] || continue 2
      [ "$try" -eq 1 ] || break
      echo "    $f did not go (exit $rc). Trying once more."
      again=(--again "$(stat -c %s "$DEST/$f")")  # there after all? The lock lets nothing replace it
      sleep "${OFFSITE_RETRY_SECONDS:-20}"
    done
    NOT_SENT="Not sent: $f"
    # Killed from outside: the upload had no chance to print a reason.
    [ "$rc" -ne 137 ] || NOT_SENT="$NOT_SENT (the server stopped the upload, most likely because memory ran out)"
    return 1
  done
}
offsite_is() { "${COMPOSE[@]}" "${WORKER[@]}" python manage.py offsite_configured "$@" >/dev/null 2>&1; }

# Off-site backups are set up on Keys and connections (D136; the keys are
# read inside the worker, D-KEYS) or, as before, with BACKUP_S3_ in .env.
WRITE_KEY=0
BUCKET=3
offsite_is --for-upload || WRITE_KEY=$?
# 3 is "no". Anything else is no answer (the container could not start, the database is away):
# try the copy, which then fails and says so. A backup never passes as "no bucket set up"
# because the question could not be asked. (0.243.0 and older say "no" with 1: after an update
# that stopped halfway, a server without a bucket reports a failed copy until the next one.)
if [ "$WRITE_KEY" -eq 3 ]; then
  BUCKET=0
  offsite_is || BUCKET=$?
fi
if [ "$WRITE_KEY" -ne 3 ] || { [ "$BUCKET" -ne 0 ] && [ "$BUCKET" -ne 3 ]; }; then
  echo "==> Copying off-site"
  if copy_offsite; then
    if ! "${COMPOSE[@]}" "${WEB[@]}" python manage.py backup_heartbeat --kind offsite; then
      echo "WARNING: the backup is off-site, but the portal could not record it." >&2
      [ "$HERE_IS_ENOUGH" -eq 1 ] || exit 1
    fi
  else
    # A backup before a restore or an update is for going back on this server: whole here is
    # enough, or neither could be done while the bucket does not answer.
    [ "$HERE_IS_ENOUGH" -eq 1 ] || { echo "ERROR: the off-site copy failed; the copy on this server is complete. $NOT_SENT." >&2; exit 1; }
    echo "WARNING: the off-site copy failed; this backup is on this server only. $NOT_SENT."
  fi
elif [ "$BUCKET" -eq 0 ]; then
  # A new server with the recovery kit's read-only key.
  if [ "$HERE_IS_ENOUGH" -eq 1 ]; then
    echo "    (the off-site bucket's write key is not on this server; local copy only)"
  else
    echo "WARNING: this backup has no off-site copy: the off-site bucket's write key is not on this server. Enter it on Keys and connections." >&2
  fi
else
  echo "    (no off-site bucket set up on Keys and connections; local copy only)"
fi

echo "==> Removing local backups older than $KEEP_DAYS days (a safety net; retention is the portal's, D118)"
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime "+$KEEP_DAYS" ! -exec test -e '{}/KEEP' ';' \
  -print -exec rm -rf {} +

echo "Backup done: $DEST"
