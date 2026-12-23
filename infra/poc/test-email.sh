#!/usr/bin/env bash
# Send a test email through the portal's own mail settings (.env), to check
# EMAIL_* credentials.
#
#   sudo bash /opt/hoa-portal/infra/poc/test-email.sh                 # to EMAIL_REDIRECT_ALL_TO
#   sudo bash /opt/hoa-portal/infra/poc/test-email.sh you@example.com # to a given address
#
# After editing .env, restart first (update-portal.sh --force): the portal
# reads .env only when it starts.
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)

# setting <key>: its last value in .env without quotes or spaces; nothing when
# .env has no line for it.
[ -r "$APP_DIR/.env" ] || { echo "Cannot read $APP_DIR/.env (run with sudo)." >&2; exit 1; }
setting() { { grep -E "^$1=" "$APP_DIR/.env" || true; } | tail -1 | cut -d= -f2- | tr -d '"'"'"' '; }

TO="${1:-}"
if [ -z "$TO" ]; then
  TO="$(setting EMAIL_REDIRECT_ALL_TO)"
fi
if [ -z "$TO" ]; then
  echo "Give an address: sudo bash $SCRIPT_PATH you@example.com" >&2
  exit 2
fi

PROVIDER="$(setting EMAIL_PROVIDER | tr 'A-Z' 'a-z')"
PROVIDER="${PROVIDER:-smtp}"  # docker-compose.yml's own default
if [ "$PROVIDER" = "smtp2go" ]; then
  echo "Relay: SMTP2Go HTTP API (region $(setting SMTP2GO_REGION))"
else
  echo "Mail server: $(setting EMAIL_HOST)" \
       "port $(setting EMAIL_PORT)"
fi
echo "Sending a test email to $TO ..."
if "${COMPOSE[@]}" exec -T web python manage.py sendtestemail "$TO"; then
  echo "Sent. Check the inbox (and spam). With EMAIL_REDIRECT_ALL_TO set, the subject starts with [to: ...]."
elif [ "$PROVIDER" = "smtp2go" ]; then
  cat >&2 <<'MSG'
Not sent. System status -> Email says why in plain words. Usually:
  the API key was refused     -> run set-smtp2go.sh again with a new key
  the sender was refused      -> verify the sender domain in SMTP2Go (Sending -> Verified Senders)
  SMTP2Go could not be reached -> check the server's network; the worker retries by itself
MSG
  exit 1
else
  cat >&2 <<'MSG'
Not sent. Read the last error line above:
  SMTPAuthenticationError  -> EMAIL_HOST_USER / EMAIL_HOST_PASSWORD are wrong
  timed out / refused      -> EMAIL_HOST or EMAIL_PORT wrong; try 465 + EMAIL_USE_SSL=true,
                              or 587 + EMAIL_USE_TLS=true (never both true)
  Name or service unknown  -> EMAIL_HOST is misspelled (it must not be "mailpit" here)
Then restart (update-portal.sh --force) and run this again.
MSG
  exit 1
fi
