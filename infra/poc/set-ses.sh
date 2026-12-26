#!/usr/bin/env bash
# Optional (D93): the same values can be entered in the browser on System
# status -> Keys and connections, which wins over .env; this script is the
# fallback, as set-smtp2go.sh is for SMTP2Go.
# Send the portal's email through Amazon SES (owner's decision, 0.87.0) and
# read delivery and bounce reports back from an SQS queue (pull only: no
# webhook, no bounce mailbox). Asks for the secret access key at a hidden
# prompt (not shown, logged or put on any command line; never in the
# repository, a chat or the portal's web pages), changes only its own keys in
# .env, restarts web and worker, checks with harmless calls (GetAccount and
# the queue's attributes: nothing is sent or read) and sends a test email. A
# failure puts back only its own keys.
#
#   sudo bash /opt/hoa-portal/infra/poc/set-ses.sh
#
# Before running (AWS console, see docs/manual/sysadmin-setup.md "Amazon SES"):
# the verified domain, the configuration set, the SNS topic, the SQS queue
# subscribed to it, and an IAM user with the least-privilege policy.
#
# Changes only EMAIL_PROVIDER, SES_REGION, SES_ACCESS_KEY_ID,
# SES_SECRET_ACCESS_KEY, SES_CONFIGURATION_SET, SES_QUEUE_URL and
# DEFAULT_FROM_EMAIL (env_update, infra/poc/lib.sh). Back to plain SMTP:
#   sudo bash infra/poc/set-ses.sh --off
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR." >&2; exit 1; }
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
KEYS=(EMAIL_PROVIDER SES_REGION SES_ACCESS_KEY_ID SES_SECRET_ACCESS_KEY SES_CONFIGURATION_SET SES_QUEUE_URL DEFAULT_FROM_EMAIL)

restart() {
  keep_running_version
  drain_worker  # the jobs that are running finish first (D-JOB-TIMES)
  "${COMPOSE[@]}" up -d --wait --wait-timeout 180 web worker >/dev/null || return 1
  resume_worker || true
}

if [ "${1:-}" = "--off" ]; then
  BACKUP="$(env_backup .env ses)"
  trap 'env_discard_backup "$BACKUP"' EXIT
  env_update .env EMAIL_PROVIDER smtp SES_SECRET_ACCESS_KEY ""
  echo "==> Restarting web and worker"
  restart
  echo "Email goes through the SMTP server in the EMAIL_ settings again (the SES secret key was removed)."
  exit 0
fi
[ -z "${1:-}" ] || { echo "Usage: set-ses.sh [--off]" >&2; exit 2; }

read -r -p "SES region (e.g. us-east-1): " REGION
REGION="${REGION,,}"
[[ "$REGION" =~ ^[a-z]{2}(-gov)?-[a-z]+-[0-9]$ ]] || { echo "That is not an AWS region. Nothing was changed." >&2; exit 1; }
read -r -p "Access key ID (AKIA...): " KEY_ID
[[ "$KEY_ID" =~ ^(AKIA|ASIA)[A-Z0-9]{16}$ ]] || { echo "That is not an AWS access key ID. Nothing was changed." >&2; exit 1; }
read -r -p "Configuration set name: " CONFIG_SET
[[ "$CONFIG_SET" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || { echo "Use letters, digits, - and _ in the configuration set name. Nothing was changed." >&2; exit 1; }
read -r -p "Report queue URL (https://sqs.${REGION}.amazonaws.com/<account>/<queue>): " QUEUE_URL
[[ "$QUEUE_URL" =~ ^https://sqs\.${REGION}\.amazonaws\.com/[0-9]{12}/[A-Za-z0-9_-]{1,80}$ ]] \
  || { echo "That is not an SQS queue URL in ${REGION}. Nothing was changed." >&2; exit 1; }

CURRENT_FROM="$(env_get .env DEFAULT_FROM_EMAIL || true)"
CURRENT_ADDR="$(printf '%s' "$CURRENT_FROM" | sed -n 's/.*<\([^>]*\)>.*/\1/p')"
read -r -p "Sender address, on the domain verified in SES [${CURRENT_ADDR:-portal@example.org}]: " SENDER
SENDER="${SENDER:-$CURRENT_ADDR}"
[[ "$SENDER" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]] \
  || { echo "That does not look like an email address. Nothing was changed." >&2; exit 1; }
read -r -p "Sender name [Oak Creek Farms HOA]: " SENDER_NAME
SENDER_NAME="${SENDER_NAME:-Oak Creek Farms HOA}"
[[ "$SENDER_NAME" =~ ^[A-Za-z0-9\ .,\&()-]{1,80}$ ]] \
  || { echo "Use letters, digits, spaces and . , & ( ) - in the name. Nothing was changed." >&2; exit 1; }
FROM="${SENDER_NAME} <${SENDER}>"

read -r -p "Send the test email to (an address you can read; Enter for EMAIL_REDIRECT_ALL_TO): " TEST_TO
if [ -n "$TEST_TO" ]; then
  [[ "$TEST_TO" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{3,190}$ ]] \
    || { echo "That does not look like an email address. Nothing was changed." >&2; exit 1; }
fi

read -r -s -p "Secret access key (hidden, 40 characters): " SECRET; echo
[[ "$SECRET" =~ ^[A-Za-z0-9/+=]{40}$ ]] \
  || { unset SECRET; echo "That is not an AWS secret access key. Nothing was changed." >&2; exit 1; }

BACKUP="$(env_backup .env ses)"
trap 'env_discard_backup "$BACKUP"' EXIT
env_update .env EMAIL_PROVIDER ses SES_REGION "$REGION" SES_ACCESS_KEY_ID "$KEY_ID" \
  SES_SECRET_ACCESS_KEY "$SECRET" SES_CONFIGURATION_SET "$CONFIG_SET" SES_QUEUE_URL "$QUEUE_URL" \
  DEFAULT_FROM_EMAIL "$FROM"
unset SECRET

undo() {
  echo "$1" >&2
  env_undo .env "$BACKUP" "email settings" "${KEYS[@]}" || true
  echo "Restarting." >&2
  restart || true
  exit 1
}

echo "==> Restarting web and worker"
restart || undo "The portal did not come back up."
echo "==> Checking the keys from the portal (GetAccount and the queue; nothing is sent)"
"${COMPOSE[@]}" exec -T worker python manage.py check_ses --server || undo "The portal's check failed (above)."
echo "==> Sending a test email"
bash "$APP_DIR/infra/poc/test-email.sh" ${TEST_TO:+"$TEST_TO"} || undo "The test email was not accepted."
env_discard_backup "$BACKUP"
echo "Removed .env.before-ses (the copy of the previous settings)."
echo
echo "Done. Email now goes through Amazon SES; System status -> Email shows the last send, the"
echo "sandbox state and SES's quota, and the last read of the report queue (every 5 minutes)."
echo "Switch on Bounced email in Settings → Features (board). No bounce mailbox is needed."
echo "While SES is in its sandbox it sends only to verified addresses: request production access."
