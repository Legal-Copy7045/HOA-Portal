#!/usr/bin/env bash
# Optional (D93): the same key can be entered in the browser on System status
# -> Keys and connections, which wins over .env; this script is the fallback,
# as set-smtp2go.sh is for SMTP2Go.
# Send the portal's email through Brevo's HTTP API (owner's decision, 0.87.0)
# and read delivery and bounce reports back from Brevo (pull only: no
# webhook, no bounce mailbox). Asks for the API key at a hidden prompt (not
# shown, logged or put on any command line; never in the repository, a chat
# or the portal's web pages), checks it with a harmless API call that sends
# nothing, sets the sender, changes only its own keys in .env, restarts web
# and worker and sends a test email.
#
#   sudo bash /opt/hoa-portal/infra/poc/set-brevo.sh
#
# Before running (Brevo, see infra/poc/README.md "Brevo"):
#   1. Senders, Domains and Dedicated IPs -> Domains -> add the sender domain
#      and publish the DNS records Brevo shows (Brevo code TXT, DKIM, DMARC).
#   2. SMTP & API -> API Keys -> Generate a new API key (xkeysib-...).
#
# Changes only EMAIL_PROVIDER, BREVO_API_KEY and DEFAULT_FROM_EMAIL
# (env_update, infra/poc/lib.sh). The EMAIL_HOST settings and any SMTP2Go key
# are kept, so going back to plain SMTP is:
#   sudo bash infra/poc/set-brevo.sh --off
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
[ -f .env ] || { echo "No .env in $APP_DIR." >&2; exit 1; }
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
KEYS=(EMAIL_PROVIDER BREVO_API_KEY DEFAULT_FROM_EMAIL)
API_HOST=api.brevo.com

restart() {
  "${COMPOSE[@]}" up -d --wait --wait-timeout 180 web worker >/dev/null
}

if [ "${1:-}" = "--off" ]; then
  BACKUP="$(env_backup .env brevo)"
  trap 'env_discard_backup "$BACKUP"' EXIT
  env_update .env EMAIL_PROVIDER smtp BREVO_API_KEY ""
  echo "==> Restarting web and worker"
  restart
  echo "Email goes through the SMTP server in the EMAIL_ settings again (the Brevo key was removed)."
  exit 0
fi
[ -z "${1:-}" ] || { echo "Usage: set-brevo.sh [--off]" >&2; exit 2; }

CURRENT_FROM="$(env_get .env DEFAULT_FROM_EMAIL || true)"
CURRENT_ADDR="$(printf '%s' "$CURRENT_FROM" | sed -n 's/.*<\([^>]*\)>.*/\1/p')"
read -r -p "Sender address, on the domain authenticated in Brevo [${CURRENT_ADDR:-portal@example.org}]: " SENDER
SENDER="${SENDER:-$CURRENT_ADDR}"
[[ "$SENDER" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]] \
  || { echo "That does not look like an email address. Nothing was changed." >&2; exit 1; }
read -r -p "Sender name [Oak Creek Farms HOA]: " SENDER_NAME
SENDER_NAME="${SENDER_NAME:-Oak Creek Farms HOA}"
[[ "$SENDER_NAME" =~ ^[A-Za-z0-9\ .,\&()-]{1,80}$ ]] \
  || { echo "Use letters, digits, spaces and . , & ( ) - in the name. Nothing was changed." >&2; exit 1; }
FROM="${SENDER_NAME} <${SENDER}>"
echo "Outgoing mail will come from: $FROM (domain ${SENDER#*@})"

read -r -p "Send the test email to (an address you can read; Enter for EMAIL_REDIRECT_ALL_TO): " TEST_TO
if [ -n "$TEST_TO" ]; then
  [[ "$TEST_TO" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{3,190}$ ]] \
    || { echo "That does not look like an email address. Nothing was changed." >&2; exit 1; }
fi

read -r -s -p "Brevo API key (hidden, starts with xkeysib-): " KEY; echo
if [[ "$KEY" == xsmtpsib-* ]]; then
  unset KEY; echo "That is a Brevo SMTP key, not an API key (SMTP & API -> API Keys). Nothing was changed." >&2; exit 1
fi
[[ "$KEY" =~ ^xkeysib-[A-Za-z0-9-]{20,120}$ ]] \
  || { unset KEY; echo "That is not a Brevo API key (xkeysib-...). Nothing was changed." >&2; exit 1; }

echo "==> Checking the key with Brevo (the account's plan; no email is sent)"
# The key reaches curl on its standard input (a config file read from "-"),
# never on a command line; printf is a bash builtin.
ANSWER_FILE="$(mktemp)"; chmod 600 "$ANSWER_FILE"
CODE="$(printf 'header = "api-key: %s"\n' "$KEY" | curl -sS --proto '=https' --max-redirs 0 \
  --max-time 20 --config - -o "$ANSWER_FILE" -w '%{http_code}' \
  -H 'Accept: application/json' "https://${API_HOST}/v3/account" || echo 000)"
rm -f "$ANSWER_FILE"
case "$CODE" in
  200) echo "    The key works." ;;
  401|403) unset KEY; echo "Brevo refused the key (HTTP $CODE): check it, and that the server's address is allowed if the account limits API access to authorized IPs. Nothing was changed." >&2; exit 1 ;;
  000) unset KEY; echo "Brevo could not be reached ($API_HOST). Nothing was changed." >&2; exit 1 ;;
  *) unset KEY; echo "Brevo answered HTTP $CODE. Nothing was changed." >&2; exit 1 ;;
esac

BACKUP="$(env_backup .env brevo)"
trap 'env_discard_backup "$BACKUP"' EXIT
env_update .env EMAIL_PROVIDER brevo BREVO_API_KEY "$KEY" DEFAULT_FROM_EMAIL "$FROM"
unset KEY

undo() {
  env_restore_keys .env "$BACKUP" "${KEYS[@]}"
  echo "$1 The previous email settings are back in .env (nothing else in it was changed); restarting." >&2
  restart || true
  exit 1
}

echo "==> Restarting web and worker"
restart || undo "The portal did not come back up."
echo "==> Checking the key from the portal"
"${COMPOSE[@]}" exec -T worker python manage.py check_brevo --server || undo "The portal's check failed (above)."
echo "==> Sending a test email"
bash "$APP_DIR/infra/poc/test-email.sh" ${TEST_TO:+"$TEST_TO"} || undo "The test email was not accepted."
env_discard_backup "$BACKUP"
echo "Removed .env.before-brevo (the copy of the previous settings)."
echo
echo "Done. Email now goes through Brevo; System status -> Email shows the last send and the"
echo "last read of Brevo's delivery reports (every 5 minutes). Switch on Bounced email in"
echo "Settings → Features (board) so bouncing addresses are flagged. No bounce mailbox is needed."
echo "DNS: the Brevo code, DKIM and DMARC records for ${SENDER#*@} must be verified in Brevo"
echo "(Senders, Domains), or mail lands in spam. To change the key, run this again."
