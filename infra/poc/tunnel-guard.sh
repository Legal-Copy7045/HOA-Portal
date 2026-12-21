#!/usr/bin/env bash
# The tunnel connector guard (D-TUNNEL-GUARD; owner 2026-12-20: "There needs
# to be a way to keep the Cloudflare tunnel up to date, and auto recover if it
# fails to update").
#
#   sudo bash /opt/hoa-portal/infra/poc/tunnel-guard.sh check     # the agent, every minute
#   sudo bash /opt/hoa-portal/infra/poc/tunnel-guard.sh verify    # start-portal.sh, after compose up
#
# How cloudflared stays up to date (D57, unchanged): the compose file pins a
# release and digest, Dependabot proposes each newer release as a pull request
# that CI tests, and the merged pin reaches this server with the portal's own
# update. This script adds what was missing:
#
#  - the container's health check asks cloudflared itself whether the tunnel
#    is connected (`cloudflared tunnel ready`, docker-compose.tunnel.yml);
#  - the last cloudflared that connected here is remembered (last-good);
#  - when the connector has not been healthy for TUNNEL_GUARD_GRACE seconds
#    (3 minutes; verify waits up to TUNNEL_GUARD_VERIFY seconds right after an
#    update) and it is a pinned version that never connected here, the server
#    goes back to last-good: hold.yml, a small compose file every portal script
#    adds (lib.sh tunnel_hold_apply), so nothing brings the failing one back;
#  - otherwise (the same version, or nothing older to go back to) cloudflared
#    is recreated, at most once every TUNNEL_GUARD_RESTART_GAP seconds;
#  - the hold is lifted when a newer cloudflared arrives with an update, or
#    after TUNNEL_GUARD_RETRY_DAYS (7) days, in case the failure was an outage
#    rather than the version; if it fails again it is held back again;
#  - once a day (hourly after a failed look) it asks GitHub for cloudflared's
#    newest release number, so System administration can say when the server
#    falls behind (Cloudflare supports a release for one year).
#
# `check` and `verify` print one line for the agent: key=value words only.
# Nothing here reads the tunnel token or prints a container's logs.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || [ -n "${TUNNEL_GUARD_TEST:-}" ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="${TUNNEL_GUARD_APP_DIR:-$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)}"
# shellcheck source=infra/poc/lib.sh
source "$(dirname "$SCRIPT_PATH")/lib.sh"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
tunnel_hold_apply

DIR="$TUNNEL_GUARD_DIR"
GRACE="${TUNNEL_GUARD_GRACE:-180}"
RESTART_GAP="${TUNNEL_GUARD_RESTART_GAP:-600}"
RETRY_DAYS="${TUNNEL_GUARD_RETRY_DAYS:-7}"
VERIFY_SECONDS="${TUNNEL_GUARD_VERIFY:-150}"
STARTING_LIMIT=300  # "starting" for longer than this is not healthy
RELEASES_URL="https://github.com/cloudflare/cloudflared.git"
install -d -m 755 "$DIR"

now() { if [ -n "${TUNNEL_GUARD_NOW:-}" ]; then echo "$TUNNEL_GUARD_NOW"; else date +%s; fi; }
# read_file <name> <allowed characters>: the first line, reduced to them.
read_file() { head -c 300 "$DIR/$1" 2>/dev/null | head -1 | tr -cd "$2" || true; }
write_file() { printf '%s\n' "$2" >"$DIR/$1.tmp" && mv -f "$DIR/$1.tmp" "$DIR/$1"; }
epoch_of() { local v; v="$(read_file "$1" '0-9' | cut -c1-12)"; echo "${v:-0}"; }
REF_CHARS='a-z0-9/:.@'
VERSION_CHARS='0-9.'

# event <word> [a] [b]: what the guard last did, for System administration.
#   updated a=old b=new   rolled-back a=failed b=back-to   restarted a=version
#   retrying a=version
event() { write_file event "$1 $(now) ${2:-} ${3:-}"; }

# inspect: "<status> <health> <started epoch> <image>" for the portal's
# cloudflared container, or "absent". Every word is checked.
inspect() {
  local id out status health started ref started_at
  id="$("${COMPOSE[@]}" ps -aq cloudflared 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
  if [ -z "$id" ]; then echo "absent - 0 -"; return 0; fi
  out="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.State.StartedAt}} {{.Config.Image}}' \
    "$id" 2>/dev/null | head -1)" || true
  read -r status health started ref <<<"$out" || true
  case "$status" in running|restarting|exited|created|paused|dead|removing) ;; *) status=unknown ;; esac
  case "$health" in healthy|unhealthy|starting|none) ;; *) health=none ;; esac
  started_at=0
  if [[ "${started:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z?$ ]]; then
    started_at="$(date -u -d "$started" +%s 2>/dev/null || echo 0)"
  fi
  cloudflared_ref_ok "${ref:-}" || ref=-
  echo "$status $health $started_at $ref"
}

# judge <status> <health> <started>: healthy, starting, unchecked or bad.
judge() {
  local status="$1" health="$2" started="$3"
  if [ "$status" != running ]; then echo bad; return; fi
  case "$health" in
    healthy) echo healthy ;;
    none) echo unchecked ;;  # a container from before the health check
    starting)
      if [ $(( $(now) - started )) -gt "$STARTING_LIMIT" ]; then echo bad; else echo starting; fi ;;
    *) echo bad ;;
  esac
}

recreate() {
  "${COMPOSE[@]}" up -d --no-deps --force-recreate cloudflared >/dev/null 2>&1 \
    || echo "WARNING: cloudflared could not be recreated; the next check tries again." >&2
  cloudflared_edge_only >/dev/null 2>&1 || true
}

# roll_back <failed ref> <last good ref>: hold the failed version back.
roll_back() {
  local failed="$1" good="$2"
  write_file failed "$failed"
  write_file held-at "$(now)"
  tunnel_hold_write "$good"
  COMPOSE+=(-f "$DIR/hold.yml")
  echo "cloudflared $(cloudflared_version "$failed") did not connect; going back to $(cloudflared_version "$good"), the last version that did."
  event rolled-back "$(cloudflared_version "$failed")" "$(cloudflared_version "$good")"
  rm -f "$DIR/bad-since"
  recreate
}

# remember_good <ref>: this version connected; note an update to it.
remember_good() {
  local ref="$1" before
  [ "$ref" != - ] || return 0
  before="$(read_file last-good "$REF_CHARS")"
  if [ -n "$before" ] && [ "$before" != "$ref" ] && cloudflared_ref_ok "$before"; then
    event updated "$(cloudflared_version "$before")" "$(cloudflared_version "$ref")"
  fi
  [ "$before" = "$ref" ] || write_file last-good "$ref"
  rm -f "$DIR/bad-since"
}

# act_on_bad <ref>: past the grace time, go back or recreate.
act_on_bad() {
  local ref="$1" pinned="$2" good held restarted
  good="$(read_file last-good "$REF_CHARS")"
  held="$(tunnel_hold_ref 2>/dev/null || true)"
  if [ -z "$held" ] && [ "$ref" = "$pinned" ] && cloudflared_ref_ok "$good" && [ "$good" != "$pinned" ]; then
    roll_back "$pinned" "$good"
    return 0
  fi
  restarted="$(epoch_of restarted-at)"
  if [ $(( $(now) - restarted )) -ge "$RESTART_GAP" ]; then
    echo "cloudflared is not connected; recreating it."
    write_file restarted-at "$(now)"
    event restarted "$(cloudflared_version "$ref" 2>/dev/null || true)"
    write_file bad-since "$(now)"
    recreate
  fi
}

# latest_refresh: cloudflared's newest release number from GitHub's tags,
# once a day; after a failed look, again in an hour.
latest_refresh() {
  local tried tags v
  [ -z "${TUNNEL_GUARD_NO_LATEST:-}" ] || return 0
  tried="$(epoch_of latest-tried)"
  if [ -s "$DIR/latest" ]; then
    [ $(( $(now) - tried )) -ge 86400 ] || return 0
  else
    [ $(( $(now) - tried )) -ge 3600 ] || return 0
  fi
  write_file latest-tried "$(now)"
  tags="$(timeout 30 git ls-remote --tags --refs "$RELEASES_URL" 2>/dev/null)" || return 0
  v="$(sed -nE 's#^[0-9a-f]+[[:space:]]+refs/tags/([0-9]{4}\.[0-9]{1,2}\.[0-9]{1,3})$#\1#p' <<<"$tags" \
    | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)" || true
  [ -n "$v" ] || { rm -f "$DIR/latest"; return 0; }
  write_file latest "$v $(now)"
}

# report <state>: the one line the agent stores (key=value, safe words only).
report() {
  local state="$1" running="$2" pinned held ev_word="" ev_at="" ev_a="" ev_b="" latest="" latest_at=""
  pinned="$(cloudflared_version "$(pinned_cloudflared_ref || true)" 2>/dev/null || true)"
  held="$(cloudflared_version "$(tunnel_hold_ref 2>/dev/null || true)" 2>/dev/null || true)"
  read -r ev_word ev_at ev_a ev_b <<<"$(read_file event 'a-z0-9. -')" || true
  read -r latest latest_at <<<"$(read_file latest '0-9. ')" || true
  printf 'state=%s running=%s pinned=%s held=%s held_at=%s bad_since=%s event=%s event_at=%s event_a=%s event_b=%s latest=%s latest_at=%s\n' \
    "$state" "$(tr -cd "$VERSION_CHARS" <<<"$running")" "$pinned" "$held" \
    "$( [ -n "$held" ] && epoch_of held-at || true)" \
    "$( [ -f "$DIR/bad-since" ] && epoch_of bad-since || true)" \
    "$(tr -cd 'a-z-' <<<"${ev_word:-}")" "$(tr -cd '0-9' <<<"${ev_at:-}")" \
    "$(tr -cd "$VERSION_CHARS" <<<"${ev_a:-}")" "$(tr -cd "$VERSION_CHARS" <<<"${ev_b:-}")" \
    "$(tr -cd "$VERSION_CHARS" <<<"${latest:-}")" "$(tr -cd '0-9' <<<"${latest_at:-}")"
}

running_version() { [ "$1" = - ] && echo "" || cloudflared_version "$1" || true; }

check() {
  local pinned status health started ref verdict since held
  pinned="$(pinned_cloudflared_ref)" || { report unknown ""; return 0; }
  # An update or restart is running by hand: leave cloudflared to it.
  if pgrep -f 'infra/poc/(start|update|restart)-portal\.sh' >/dev/null 2>&1; then
    report busy ""; return 0
  fi
  latest_refresh
  # The retry time: try the held-back version again (an outage, not the version?).
  held="$(tunnel_hold_ref 2>/dev/null || true)"
  if [ -n "$held" ] && [ $(( $(now) - $(epoch_of held-at) )) -ge $(( RETRY_DAYS * 86400 )) ]; then
    echo "Trying cloudflared $(cloudflared_version "$pinned") again after $RETRY_DAYS days." >&2
    tunnel_hold_clear
    COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
    event retrying "$(cloudflared_version "$pinned")"
    rm -f "$DIR/bad-since"
    recreate >&2
    report retrying ""; return 0
  fi
  read -r status health started ref <<<"$(inspect)"
  verdict="$(judge "$status" "$health" "$started")"
  case "$verdict" in
    healthy) remember_good "$ref" ;;
    starting|unchecked) ;;
    bad)
      since="$(epoch_of bad-since)"
      if [ ! -f "$DIR/bad-since" ]; then write_file bad-since "$(now)"; since="$(now)"; fi
      if [ $(( $(now) - since )) -ge "$GRACE" ]; then act_on_bad "$ref" "$pinned" >&2; fi ;;
  esac
  [ "$status" != absent ] || verdict=absent
  report "$verdict" "$(running_version "$ref")"
}

# verify: right after compose up. Waits for the connector; a new version
# that does not connect in time is held back at once.
verify() {
  local pinned status health started ref verdict deadline good held
  pinned="$(pinned_cloudflared_ref)" || { echo "No pinned cloudflared in the compose file." >&2; return 0; }
  deadline=$(( $(date +%s) + VERIFY_SECONDS ))
  while :; do
    read -r status health started ref <<<"$(inspect)"
    verdict="$(judge "$status" "$health" "$started")"
    case "$verdict" in
      healthy)
        remember_good "$ref"
        echo "The tunnel is connected (cloudflared $(running_version "$ref"))."
        return 0 ;;
      unchecked) echo "cloudflared has no health check yet; it gets one when it is next recreated."; return 0 ;;
    esac
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${TUNNEL_GUARD_POLL:-5}"
  done
  good="$(read_file last-good "$REF_CHARS")"
  held="$(tunnel_hold_ref 2>/dev/null || true)"
  if [ -z "$held" ] && [ "$ref" = "$pinned" ] && cloudflared_ref_ok "$good" && [ "$good" != "$pinned" ]; then
    roll_back "$pinned" "$good"
    return 0
  fi
  [ -f "$DIR/bad-since" ] || write_file bad-since "$(now)"
  echo "WARNING: the tunnel is not connected yet (cloudflared $verdict); the server agent keeps checking and restarts it." >&2
  return 0
}

case "${1:-}" in
  check) check ;;
  verify) verify ;;
  -h|--help) sed -n '2,34p' "$0" ;;
  *) echo "Usage: tunnel-guard.sh check|verify" >&2; exit 2 ;;
esac
