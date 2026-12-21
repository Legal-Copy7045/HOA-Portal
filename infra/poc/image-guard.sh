#!/usr/bin/env bash
# The image guard (D-TUNNEL-GUARD, D-UPDATES; owner 2026-12-20: "There needs to
# be a way to keep the Cloudflare tunnel up to date, and auto recover if it
# fails to update"; 2026-12-21: "is there anything else we should be checking
# for to keep updated?").
#
#   sudo bash /opt/hoa-portal/infra/poc/image-guard.sh check     # the agent, every minute
#   sudo bash /opt/hoa-portal/infra/poc/image-guard.sh verify    # start-portal.sh, after compose up
#
# How the service images stay up to date (D57, unchanged): the compose files
# pin each by tag and digest, Dependabot proposes each newer release as a pull
# request that CI tests, and the merged pin reaches this server with the
# portal's own update. This script adds what was missing:
#
#  - each service's health check says whether it works (cloudflared's asks
#    cloudflared itself whether the tunnel is connected, `cloudflared tunnel
#    ready`; ClamAV answers PING; Postgres pg_isready; the file store, which
#    has none, counts as working while it runs);
#  - the last image that was healthy here is remembered (last-good) and an
#    update to a new one is noted;
#  - cloudflared and ClamAV (GUARD_ROLLBACK_SERVICES, no data of their own):
#    a pinned image that has not been healthy for its grace time (cloudflared
#    3 minutes, ClamAV 30: it loads signatures first) and never was here goes
#    back to last-good: hold.yml, a small compose file every portal script
#    adds (lib.sh image_holds_apply), so nothing brings the failing one back.
#    The hold is lifted when a newer image arrives with an update, or after 7
#    days in case the failure was an outage; if it fails again it is held
#    back again;
#  - cloudflared only: a stuck connector on an image that worked is
#    recreated, at most once every 10 minutes, and once a day (hourly after a
#    failed look) GitHub is asked for cloudflared's newest release number
#    (Cloudflare supports a release for one year);
#  - Postgres and the file store (GUARD_WATCH_SERVICES) hold data: never put
#    back by themselves; the report says they are not healthy and the
#    Database and File store health checks alert.
#
# `check` and `verify` print one line per service for the agent: key=value
# words only. Nothing here reads a secret or prints a container's logs.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || [ -n "${IMAGE_GUARD_TEST:-}" ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="${IMAGE_GUARD_APP_DIR:-$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)}"
# shellcheck source=infra/poc/lib.sh
source "$(dirname "$SCRIPT_PATH")/lib.sh"
BASE_COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
COMPOSE=("${BASE_COMPOSE[@]}")
image_holds_apply

RESTART_GAP="${IMAGE_GUARD_RESTART_GAP:-600}"
RETRY_DAYS="${IMAGE_GUARD_RETRY_DAYS:-7}"
VERIFY_SECONDS="${IMAGE_GUARD_VERIFY:-150}"
RELEASES_URL="https://github.com/cloudflare/cloudflared.git"
TAG_CHARS='A-Za-z0-9.-'

# Per service: seconds not healthy before acting, and how long "starting" may last.
grace_of() { case "$1" in cloudflared) echo "${IMAGE_GUARD_GRACE:-180}" ;; clamav) echo "${IMAGE_GUARD_CLAMAV_GRACE:-1800}" ;; *) echo 600 ;; esac; }
starting_limit_of() { case "$1" in cloudflared) echo 300 ;; clamav) echo 1500 ;; *) echo 600 ;; esac; }
rolls_back() { [[ " ${GUARD_ROLLBACK_SERVICES[*]} " == *" $1 "* ]]; }

now() { if [ -n "${IMAGE_GUARD_NOW:-}" ]; then echo "$IMAGE_GUARD_NOW"; else date +%s; fi; }
# Each service's state files are in $IMAGE_GUARD_DIR/<service>/ ($D).
D=""
read_file() { head -c 300 "$D/$1" 2>/dev/null | head -1 | tr -cd "$2" || true; }
write_file() { printf '%s\n' "$2" >"$D/$1.tmp" && mv -f "$D/$1.tmp" "$D/$1"; }
epoch_of() { local v; v="$(read_file "$1" '0-9' | cut -c1-12)"; echo "${v:-0}"; }
REF_CHARS='a-z0-9/:._@A-Z-'
ver() { guard_version "$1" "$2" 2>/dev/null || true; }

# event <service> <word> [a] [b]: what the guard last did, for System administration.
#   updated a=old b=new   rolled-back a=failed b=back-to   restarted a=version
#   retrying a=version
event() { write_file event "$2 $(now) ${3:-} ${4:-}"; }

# inspect <service>: "<status> <health> <started epoch> <image>" for the
# portal's container of that service, or "absent". Every word is checked.
inspect() {
  local svc="$1" id out status health started ref started_at
  id="$("${COMPOSE[@]}" ps -aq "$svc" 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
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
  guard_ref_ok "$svc" "${ref:-}" || ref=-
  echo "$status $health $started_at $ref"
}

# judge <service> <status> <health> <started>: healthy, starting, unchecked,
# waiting (created, never started) or bad.
judge() {
  local svc="$1" status="$2" health="$3" started="$4"
  # Created but never started (compose waits for what it depends on): the
  # image is not to blame; recreated if it stays so, never rolled back.
  if [ "$status" = created ]; then echo waiting; return; fi
  if [ "$status" != running ]; then echo bad; return; fi
  case "$health" in
    healthy) echo healthy ;;
    # No health check: the file store always; cloudflared from before D-TUNNEL-GUARD.
    none) if [ "$svc" = seaweedfs ]; then echo healthy; else echo unchecked; fi ;;
    starting)
      if [ $(( $(now) - started )) -gt "$(starting_limit_of "$svc")" ]; then echo bad; else echo starting; fi ;;
    *) echo bad ;;
  esac
}

recreate() {
  "${COMPOSE[@]}" up -d --no-deps --force-recreate "$1" >/dev/null 2>&1 \
    || echo "WARNING: $1 could not be recreated; the next check tries again." >&2
  [ "$1" != cloudflared ] || cloudflared_edge_only >/dev/null 2>&1 || true
}

# roll_back <service> <failed ref> <last good ref>: hold the failed image back.
roll_back() {
  local svc="$1" failed="$2" good="$3"
  write_file failed "$failed"
  write_file held-at "$(now)"
  guard_hold_write "$svc" "$good"
  COMPOSE+=(-f "$D/hold.yml")
  echo "$svc $(ver "$svc" "$failed") was not healthy; going back to $(ver "$svc" "$good"), the last version that was."
  event "$svc" rolled-back "$(ver "$svc" "$failed")" "$(ver "$svc" "$good")"
  rm -f "$D/bad-since"
  recreate "$svc"
}

# remember_good <service> <ref>: this image works; note an update to it.
remember_good() {
  local svc="$1" ref="$2" before
  [ "$ref" != - ] || return 0
  before="$(read_file last-good "$REF_CHARS")"
  if [ -n "$before" ] && [ "$before" != "$ref" ] && guard_ref_ok "$svc" "$before"; then
    event "$svc" updated "$(ver "$svc" "$before")" "$(ver "$svc" "$ref")"
  fi
  [ "$before" = "$ref" ] || write_file last-good "$ref"
  rm -f "$D/bad-since"
}

# act_on_bad <service> <ref> <pinned>: past the grace time, go back or recreate.
act_on_bad() {
  local svc="$1" ref="$2" pinned="$3" verdict="${4:-bad}" good held restarted
  rolls_back "$svc" || return 0
  good="$(read_file last-good "$REF_CHARS")"
  held="$(guard_hold_ref "$svc" 2>/dev/null || true)"
  if [ "$verdict" = bad ] && [ -z "$held" ] && [ "$ref" = "$pinned" ] && guard_ref_ok "$svc" "$good" \
     && [ "$good" != "$pinned" ]; then
    roll_back "$svc" "$pinned" "$good"
    return 0
  fi
  [ "$svc" = cloudflared ] || return 0
  restarted="$(epoch_of restarted-at)"
  if [ $(( $(now) - restarted )) -ge "$RESTART_GAP" ]; then
    echo "cloudflared is not connected; recreating it."
    write_file restarted-at "$(now)"
    event "$svc" restarted "$(ver "$svc" "$ref")"
    recreate "$svc"
  fi
}

# latest_refresh: cloudflared's newest release number from GitHub's tags,
# once a day; after a failed look, again in an hour.
latest_refresh() {
  local tried tags v
  [ -z "${IMAGE_GUARD_NO_LATEST:-}" ] || return 0
  tried="$(epoch_of latest-tried)"
  if [ -s "$D/latest" ]; then
    [ $(( $(now) - tried )) -ge 86400 ] || return 0
  else
    [ $(( $(now) - tried )) -ge 3600 ] || return 0
  fi
  write_file latest-tried "$(now)"
  tags="$(timeout 30 git ls-remote --tags --refs "$RELEASES_URL" 2>/dev/null)" || return 0
  v="$(sed -nE 's#^[0-9a-f]+[[:space:]]+refs/tags/([0-9]{4}\.[0-9]{1,2}\.[0-9]{1,3})$#\1#p' <<<"$tags" \
    | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)" || true
  [ -n "$v" ] || { rm -f "$D/latest"; return 0; }
  write_file latest "$v $(now)"
}

# report <service> <state> <running tag>: the line the agent stores.
report() {
  local svc="$1" state="$2" running="$3" pinned held ev_word="" ev_at="" ev_a="" ev_b="" latest="" latest_at=""
  pinned="$(ver "$svc" "$(guard_pinned "$svc" || true)")"
  held="$(ver "$svc" "$(guard_hold_ref "$svc" 2>/dev/null || true)")"
  read -r ev_word ev_at ev_a ev_b <<<"$(read_file event 'A-Za-z0-9. -')" || true
  read -r latest latest_at <<<"$(read_file latest '0-9. ')" || true
  printf 'service=%s state=%s running=%s pinned=%s held=%s held_at=%s bad_since=%s event=%s event_at=%s event_a=%s event_b=%s latest=%s latest_at=%s\n' \
    "$svc" "$state" "$(tr -cd "$TAG_CHARS" <<<"$running")" "$pinned" "$held" \
    "$(if [ -n "$held" ]; then epoch_of held-at; fi)" \
    "$(if [ -f "$D/bad-since" ]; then epoch_of bad-since; fi)" \
    "$(tr -cd 'a-z-' <<<"${ev_word:-}")" "$(tr -cd '0-9' <<<"${ev_at:-}")" \
    "$(tr -cd "$TAG_CHARS" <<<"${ev_a:-}")" "$(tr -cd "$TAG_CHARS" <<<"${ev_b:-}")" \
    "$(tr -cd '0-9.' <<<"${latest:-}")" "$(tr -cd '0-9' <<<"${latest_at:-}")"
}

running_tag() { if [ "$2" = - ]; then echo ""; else ver "$1" "$2"; fi; }

check_one() {
  local svc="$1" pinned status health started ref verdict since held
  D="$IMAGE_GUARD_DIR/$svc"
  install -d -m 755 "$D"
  pinned="$(guard_pinned "$svc")" || { report "$svc" unknown ""; return 0; }
  [ "$svc" != cloudflared ] || latest_refresh
  # The retry time: try the held-back image again (an outage, not the image?).
  held="$(guard_hold_ref "$svc" 2>/dev/null || true)"
  if [ -n "$held" ] && [ $(( $(now) - $(epoch_of held-at) )) -ge $(( RETRY_DAYS * 86400 )) ]; then
    echo "Trying $svc $(ver "$svc" "$pinned") again after $RETRY_DAYS days." >&2
    guard_hold_clear "$svc"
    COMPOSE=("${BASE_COMPOSE[@]}")
    image_holds_apply >/dev/null 2>&1
    event "$svc" retrying "$(ver "$svc" "$pinned")"
    rm -f "$D/bad-since"
    recreate "$svc" >&2
    report "$svc" retrying ""; return 0
  fi
  read -r status health started ref <<<"$(inspect "$svc")"
  verdict="$(judge "$svc" "$status" "$health" "$started")"
  case "$verdict" in
    healthy) remember_good "$svc" "$ref" ;;
    unchecked) ;;
    starting|waiting|bad)
      # Not healthy since bad-since; it stays through restarts and "starting"
      # until the service is healthy again, so a long outage shows as long.
      if [ "$verdict" != starting ] || [ -f "$D/bad-since" ]; then
        [ -f "$D/bad-since" ] || write_file bad-since "$(now)"
        since="$(epoch_of bad-since)"
        if [ "$verdict" != starting ] && [ $(( $(now) - since )) -ge "$(grace_of "$svc")" ]; then
          act_on_bad "$svc" "$ref" "$pinned" "$verdict" >&2
        fi
      fi ;;
  esac
  [ "$status" != absent ] || verdict=absent
  [ "$verdict" != waiting ] || verdict=starting
  report "$svc" "$verdict" "$(running_tag "$svc" "$ref")"
}

check() {
  local svc
  # An update or restart is running by hand: leave the containers to it.
  if pgrep -f 'infra/poc/(start|update|restart)-portal\.sh' >/dev/null 2>&1; then
    for svc in "${GUARD_ROLLBACK_SERVICES[@]}" "${GUARD_WATCH_SERVICES[@]}"; do
      D="$IMAGE_GUARD_DIR/$svc"; install -d -m 755 "$D"
      report "$svc" busy ""
    done
    return 0
  fi
  for svc in "${GUARD_ROLLBACK_SERVICES[@]}" "${GUARD_WATCH_SERVICES[@]}"; do
    check_one "$svc"
  done
}

# verify: right after compose up. Waits for the tunnel; a new cloudflared that
# does not connect in time is held back at once. The other services are left
# to `check` (compose's own --wait already waited for them; ClamAV needs longer).
verify() {
  local svc=cloudflared pinned status health started ref verdict deadline good held
  D="$IMAGE_GUARD_DIR/$svc"
  install -d -m 755 "$D"
  pinned="$(guard_pinned "$svc")" || { echo "No pinned cloudflared in the compose file." >&2; return 0; }
  deadline=$(( $(date +%s) + VERIFY_SECONDS ))
  while :; do
    read -r status health started ref <<<"$(inspect "$svc")"
    verdict="$(judge "$svc" "$status" "$health" "$started")"
    case "$verdict" in
      healthy)
        remember_good "$svc" "$ref"
        echo "The tunnel is connected (cloudflared $(running_tag "$svc" "$ref"))."
        return 0 ;;
      unchecked) echo "cloudflared has no health check yet; it gets one when it is next recreated."; return 0 ;;
    esac
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${IMAGE_GUARD_POLL:-5}"
  done
  good="$(read_file last-good "$REF_CHARS")"
  held="$(guard_hold_ref "$svc" 2>/dev/null || true)"
  if [ "$verdict" = bad ] && [ -z "$held" ] && [ "$ref" = "$pinned" ] && guard_ref_ok "$svc" "$good" \
     && [ "$good" != "$pinned" ]; then
    roll_back "$svc" "$pinned" "$good"
    return 0
  fi
  [ -f "$D/bad-since" ] || write_file bad-since "$(now)"
  echo "WARNING: the tunnel is not connected yet (cloudflared $verdict); the server agent keeps checking and restarts it." >&2
  return 0
}

case "${1:-}" in
  check) check ;;
  verify) verify ;;
  -h|--help) sed -n '2,38p' "$0" ;;
  *) echo "Usage: image-guard.sh check|verify" >&2; exit 2 ;;
esac
