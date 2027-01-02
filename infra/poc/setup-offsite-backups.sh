#!/usr/bin/env bash
# Send the nightly encrypted backups to an off-site bucket that cannot delete
# them (Cloudflare R2 with a bucket lock). One run, about two minutes.
#
#   sudo bash /opt/hoa-portal/infra/poc/setup-offsite-backups.sh
#
# Before running, in the Cloudflare dashboard (R2):
#   1. Create a bucket (e.g. oak-creek-backups), Standard storage class,
#      public access OFF. Not the bucket that holds the portal's files.
#   2. Bucket -> Settings -> Bucket lock rules: prefix "backups/", retention
#      90 days. Nothing under backups/ can then be deleted or overwritten for
#      90 days, even with valid keys.
#   3. Bucket -> Settings -> Object lifecycle rules: delete "backups/" objects
#      after 365 days.
#   4. Manage R2 API tokens -> Create API token: "Object Read & Write", applied
#      to that bucket only. Note the Access Key ID, the Secret Access Key
#      (shown once) and your Account ID.
# The script asks for those values (the secret is not shown, logged or put on
# any command line), restarts the portal with them, proves the lock refuses a
# delete, and takes a backup that goes off-site.
set -euo pipefail
trap 'echo "ERROR: stopped at line $LINENO. Only the BACKUP_S3_ settings in .env may have changed." >&2' ERR

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
export COMPOSE_PROGRESS=quiet  # what a check says, without "Container ... Created" lines

# What is saved on Keys and connections wins over .env: keys typed here would be
# saved, "checked" and never used.
if SAVED="$("${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py offsite_configured --saved-in-portal 2>/dev/null)" && [ -n "$SAVED" ]; then
  echo "Nothing was changed: the portal already has an off-site bucket on Keys and connections ($(LC_ALL=C tr -cd 'a-z0-9.-' <<<"$SAVED")), and uses that one." >&2
  echo "Change it there, or remove it there first and run this again." >&2
  exit 1
fi

read -r -p "Cloudflare Account ID: " ACCOUNT_ID
read -r -p "Backup bucket name: " BUCKET
read -r -p "R2 Access Key ID: " KEY_ID
read -r -s -p "R2 Secret Access Key (hidden): " SECRET; echo
[[ "$ACCOUNT_ID" =~ ^[0-9a-f]{32}$ ]] || { echo "The Account ID is 32 letters/digits (0-9, a-f)." >&2; exit 1; }
[[ "$BUCKET" =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ ]] || { echo "That isn't a valid bucket name." >&2; exit 1; }
[ -n "$KEY_ID" ] && [ -n "$SECRET" ] || { echo "Both keys are needed." >&2; exit 1; }
FILES_BUCKET="$(grep -E '^S3_BUCKET=' .env | tail -1 | cut -d= -f2-)"
[ "$BUCKET" != "$FILES_BUCKET" ] || { echo "Use a separate bucket from the portal's files ($FILES_BUCKET)." >&2; exit 1; }

echo "==> Saving the off-site settings"
# env_update (infra/poc/lib.sh) changes only these keys and uses bash builtins
# only: the secret never reaches another program's command line. The copy of
# the old .env is removed when the script ends (it holds every old secret).
BACKUP="$(env_backup .env offsite)"
KEEP_COPY=0
trap 'rm -f "${LOG:-}"; [ "$KEEP_COPY" -eq 1 ] || env_discard_backup "$BACKUP"' EXIT
KEYS=(BACKUP_S3_ENDPOINT_URL BACKUP_S3_BUCKET BACKUP_S3_ACCESS_KEY_ID BACKUP_S3_SECRET_ACCESS_KEY BACKUP_S3_REGION)
HAD="$(env_get "$BACKUP" BACKUP_S3_SECRET_ACCESS_KEY || true)"; HAD="${HAD//[\"\']/}"
HAD="${HAD:+1}"  # only whether off-site backups were set up before
# Settings that cannot write to their bucket (a mistyped earlier try) are never
# put back over corrected ones. Any other answer keeps them as the way back.
if [ -n "$HAD" ]; then
  echo "==> Checking the settings used until now"
  OLD_SAYS="$("${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py check_offsite_lock 2>&1 || true)"
  if grep -q "Could not write to the bucket" <<<"$OLD_SAYS"; then
    HAD=""
    echo "    They could not write to the bucket: the new ones are kept whatever their check says."
  fi
fi

# undo <why>: the off-site settings as they were before, and a restart.
undo() {
  echo "$1" >&2
  if ! env_restore_keys .env "$BACKUP" "${KEYS[@]}"; then
    KEEP_COPY=1
    BACKUP="$(env_keep_backup "$BACKUP")"
    echo "The previous off-site settings could NOT be put back: they are in $BACKUP (root only)." >&2
    exit 1
  fi
  echo "The previous off-site settings are back in .env (nothing else in it was changed); restarting." >&2
  bash "$APP_DIR/infra/poc/start-portal.sh" >/dev/null 2>&1 || echo "The restart did not finish; run start-portal.sh." >&2
  # The failed check of the new bucket took away the health check's record of the lock:
  # look at the earlier bucket again.
  [ -z "$HAD" ] || "${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py check_offsite_lock >/dev/null 2>&1 \
    || echo "The previous bucket's lock could not be checked again: run \"Check the off-site lock\" from Server tasks." >&2
  exit 1
}

env_update .env \
  BACKUP_S3_ENDPOINT_URL "https://${ACCOUNT_ID}.r2.cloudflarestorage.com" \
  BACKUP_S3_BUCKET "$BUCKET" \
  BACKUP_S3_ACCESS_KEY_ID "$KEY_ID" \
  BACKUP_S3_SECRET_ACCESS_KEY "$SECRET" \
  BACKUP_S3_REGION auto
unset SECRET

# A half-restored database: nothing starts until it is put back, which may need the very keys
# just typed (restore-portal.sh --offsite). They stay, unchecked (#606).
if half_restored; then
  echo "The keys are saved in .env. They were not checked and nothing was restarted, as $(half_restored_words)" >&2
  if [ -n "$HAD" ]; then  # the bucket may show an earlier secret only once
    KEEP_COPY=1
    BACKUP="$(env_keep_backup "$BACKUP")"
    echo "The earlier settings file, with every key of this server, is kept in $BACKUP in case these keys don't open the bucket. Delete it once the portal is back." >&2
  fi
  echo "A backup from the bucket: sudo bash $APP_DIR/infra/poc/restore-portal.sh --offsite <YYYY-MM-DDTHHMMZ>. Run this script again once the portal is back." >&2
  exit 0
fi

echo "==> Restarting the portal with them"
LOG="$(mktemp)"
bash "$APP_DIR/infra/poc/start-portal.sh" >"$LOG" 2>&1 || { tail -20 "$LOG" >&2; undo "The portal did not start with the new settings (above)."; }

echo "==> Checking the bucket refuses to delete backups"
if ! NEW_SAYS="$("${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py check_offsite_lock 2>&1)"; then
  printf '%s\n\n' "$NEW_SAYS" >&2
  [ -z "$HAD" ] || undo "The check failed (above), so the new settings were not kept."
  echo "Backups are NOT protected yet. Fix the bucket lock rule (step 2 above) and run" >&2
  echo "  sudo docker compose -f docker-compose.yml -f docker-compose.tunnel.yml run --rm --no-deps worker python manage.py check_offsite_lock" >&2
  if grep -q "Could not write to the bucket" <<<"$NEW_SAYS"; then
    echo "The settings are saved, but nothing can be written with them: check the keys and run this again." >&2
  else
    echo "The settings are saved; nightly backups already go off-site." >&2
  fi
  exit 1
fi
printf '%s\n' "$NEW_SAYS"

echo "==> Taking a backup now (it goes off-site too)"
bash "$APP_DIR/infra/poc/backup.sh" --install

echo
echo "Done. Nightly backups now go to R2 bucket '$BUCKET', where they cannot be"
echo "deleted for the lock period. System status -> Health checks -> Backups shows"
echo "the last off-site copy. Prove it restores with:"
echo "  sudo bash $APP_DIR/infra/poc/restore-drill.sh --from-offsite"

