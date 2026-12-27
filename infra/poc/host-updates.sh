#!/usr/bin/env bash
# Guarded weekly updates of the server's own software that Ubuntu's automatic
# security updates leave alone (D-UPDATES; owner 2026-12-21: "is there
# anything else we should be checking for to keep updated?").
#
#   sudo bash /opt/hoa-portal/infra/poc/host-updates.sh run       # the weekly timer (the restart window)
#   sudo bash /opt/hoa-portal/infra/poc/host-updates.sh report    # the agent, every minute
#   sudo bash /opt/hoa-portal/infra/poc/host-updates.sh install-timer   # start-portal.sh
#
# Ubuntu's own packages: unattended-upgrades installs security updates every
# day (harden-host.sh) and never reboots; that stays. Docker Engine, Compose,
# containerd and Buildx come from Docker's package source, and Falco from its
# own, which those automatic updates do not cover, so they were never updated.
# Once a week, at night, this script:
#
#  1. waits for the server agent's lock (never during a portal update or a
#     server task) and does nothing while the portal is not healthy;
#  2. notes each package's version, then installs the newer ones from the
#     sources already on the server (signed, as set up by provision-vm.sh and
#     harden-host.sh);
#  3. checks the result: Docker answers, every portal container comes back
#     healthy and the tunnel connects (image-guard.sh verify), unless the server
#     itself can't reach Cloudflare then (an outage, not the update); Falco runs;
#  4. if not, puts the noted versions back (apt-get --allow-downgrades) and
#     checks again, and says so on System administration (Updates);
#  5. an update kept during an outage at Cloudflare is checked again every six
#     hours until the tunnel could be checked (`recheck`), also by the weekly run and after a
#     server restart; one undone although the tunnel stayed away without it too is tried again
#     once, six hours later (`retry`; a try that could not start is not the one).
#
# A Docker update restarts every container: about a minute without the site,
# at night. `report` prints one line per component for the agent (key=value
# words only); it never changes anything.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || [ -n "${HOST_UPDATES_TEST:-}" ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="${HOST_UPDATES_APP_DIR:-$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)}"
# shellcheck source=infra/poc/lib.sh
source "$(dirname "$SCRIPT_PATH")/lib.sh"
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back

# This file pauses the weekly run on purpose (sudo touch it; remove it to go on): the agent
# leaves the timer off and System administration says so (#419 EXP-001).
PAUSED="${HOST_UPDATES_PAUSED:-/etc/hoa-portal/host-updates-paused}"
DIR="${HOST_UPDATES_DIR:-/var/lib/hoa-portal/host-updates}"
LOCK="${HOST_UPDATES_LOCK:-/run/hoa-portal-agent.lock}"
WAIT_SECONDS="${HOST_UPDATES_WAIT:-300}"
UNCHECKED="$DIR/unchecked"  # "package old new" for an update whose tunnel was never checked
export DEBIAN_FRONTEND=noninteractive
# Falco's package asks how to run; the answers harden-host.sh gave (D-UPDATES review SIR-510).
export FALCO_FRONTEND=noninteractive FALCO_DRIVER_CHOICE=modern_ebpf FALCOCTL_ENABLED=no
APT_OPTS=(-y -q -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef)
# Component name -> its packages (installed ones only are touched).
COMPONENTS=(engine compose containerd buildx falco)
packages_of() {
  case "$1" in
    engine) echo "docker-ce docker-ce-cli" ;;
    compose) echo "docker-compose-plugin" ;;
    containerd) echo "containerd.io" ;;
    buildx) echo "docker-buildx-plugin" ;;
    falco) echo "falco" ;;
  esac
}
install -d -m 755 "$DIR"
now() { if [ -n "${HOST_UPDATES_NOW:-}" ]; then echo "$HOST_UPDATES_NOW"; else date +%s; fi; }
VERSION_CHARS='A-Za-z0-9.:~+-'
installed_version() { { dpkg-query -W -f='${Status} ${Version}\n' "$1" 2>/dev/null || true; } \
  | awk '$1 == "install" && $3 == "installed" {print $4}' | head -1 | tr -cd "$VERSION_CHARS"; }
candidate_version() { { LC_ALL=C apt-cache policy "$1" 2>/dev/null || true; } \
  | awk '$1 == "Candidate:" {print $2}' | head -1 | tr -cd "()$VERSION_CHARS"; }
# The component's state file: "result epoch old new".
record() { printf '%s %s %s %s\n' "$2" "$(now)" "${3:-}" "${4:-}" >"$DIR/$1.tmp" && mv -f "$DIR/$1.tmp" "$DIR/$1"; }
record_run() {
  printf '%s %s\n' "$1" "$(now)" >"$DIR/run.tmp" && mv -f "$DIR/run.tmp" "$DIR/run"
  # What needs a person stays until a later run really checked the server:
  # one that updated or found everything current (never busy or skipped).
  case "$1" in
    # An update kept in an outage was not checked to the end: it clears nothing.
    rolled-back|failed) printf '%s %s\n' "$1" "$(now)" >"$DIR/attention" ;;
    # "keep": a check of the tunnel alone says nothing about Falco (#597).
    updated|current) [ -n "${2:-}" ] || rm -f "$DIR/attention" "$DIR/retried" "$DIR/retry" ;;
  esac
}

# compose_now: COMPOSE with the holds as they are at this moment (one may have been set or
# lifted since this script started, also by its own way back: #419 SIR-504).
compose_now() {
  COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
  image_holds_apply
}

# portal_healthy: web, the worker and Postgres healthy (or running where they
# have no health check), cloudflared connected. Prints what is not. "running": cloudflared
# only has to run or be between its own restarts (used after an update during an outage at
# Cloudflare).
portal_healthy() {
  local svc id state ok=0 tunnel="${1:-connected}"
  for svc in postgres web worker cloudflared; do
    if [ "$svc" = cloudflared ] && [ "$tunnel" = any ]; then continue; fi
    id="$("${COMPOSE[@]}" ps -q "$svc" 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
    state=""
    [ -z "$id" ] || state="$(docker inspect -f '{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null | tr -cd 'a-z/')" || true
    case "$state" in
      running/healthy|running/none) continue ;;
      running/*|restarting/*) if [ "$svc" = cloudflared ] && [ "$tunnel" = running ]; then continue; fi ;;
    esac
    echo "$svc ${state:-missing}"; ok=1
  done
  return "$ok"
}

# cloudflare_reachable: the server itself (not a container) opens a connection to Cloudflare's
# tunnel service.
# Then a tunnel that does not come back is the update's doing, not an outage.
cloudflare_reachable() {
  local at
  for at in region1.v2.argotunnel.com/7844 region2.v2.argotunnel.com/7844; do
    if timeout 10 bash -c "exec 3<>/dev/tcp/$at" 2>/dev/null; then return 0; fi
  done
  return 1
}

# wait_healthy: Docker answers and the portal is healthy within WAIT_SECONDS. OUTAGE=1 when it is
# healthy but for the tunnel, which an outage at Cloudflare keeps away.
OUTAGE=0
wait_healthy() {
  OUTAGE=0
  local deadline=$(( $(date +%s) + WAIT_SECONDS ))
  until docker info >/dev/null 2>&1; do
    [ "$(date +%s)" -lt "$deadline" ] || { echo "Docker does not answer." >&2; return 1; }
    sleep "${HOST_UPDATES_POLL:-5}"
  done
  compose_now >/dev/null 2>&1 || true
  # Never web or the worker on a half-restored database (restore-portal.sh first).
  keep_running_version  # made again without it, web and worker would call themselves "dev"
  half_restored || "${COMPOSE[@]}" up -d --wait --wait-timeout "$WAIT_SECONDS" >/dev/null 2>&1 || true
  cloudflared_edge_only >/dev/null 2>&1 || true
  egress_firewall_refresh >/dev/null 2>&1 || true
  bash "$APP_DIR/infra/poc/image-guard.sh" verify >/dev/null 2>&1 || true
  until portal_healthy >/dev/null; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      # Only the tunnel, while the server can't reach Cloudflare either: an outage must not
      # undo a security update (#419 EXP-002). image-guard.sh goes on watching the tunnel.
      if portal_healthy running >/dev/null && ! cloudflare_reachable; then
        echo "The tunnel is not connected and the server can't reach Cloudflare: an outage, not the update."
        OUTAGE=1
        return 0
      fi
      echo "Not healthy after the update: $(portal_healthy | tr '\n' ' ')" >&2
      return 1
    fi
    sleep "${HOST_UPDATES_POLL:-5}"
  done
}

# again_later retry|recheck: this script once more in six hours. A server restart drops it: the
# boot timer below then checks, and the weekly run goes on as usual. One check waits at a time.
again_later() {
  if [ -n "$(systemctl list-units --no-legend --plain --state=waiting "hoa-host-updates-$1-*.timer" 2>/dev/null)" ]; then return 0; fi
  systemd-run --quiet --collect --unit="hoa-host-updates-$1-$(now)" --on-active=6h \
    /bin/bash "$APP_DIR/infra/poc/host-updates.sh" "$1" >/dev/null 2>&1 \
    || echo "WARNING: the next check could not be scheduled; the weekly run looks again." >&2
}

falco_ok() {
  systemctl is-active --quiet falco-modern-bpf.service 2>/dev/null && return 0
  systemctl restart falco-modern-bpf.service >/dev/null 2>&1 || true
  sleep "${HOST_UPDATES_POLL:-5}"
  systemctl is-active --quiet falco-modern-bpf.service 2>/dev/null
}

# run: the weekly run. RETRY=1 (`retry`): the second try of an update that was put back; one that
# can't start now is tried again in six hours, so it isn't used up (#597).
RETRY=0
not_now() { [ "$RETRY" -eq 0 ] || again_later retry; }
run() {
  local comp pkg cur cand docker_changed=0 falco_changed=0 problem=""
  local -a upgrade=() rollback=()
  declare -A OLD=() NEW=()
  OUTAGE=0  # not what the check of an earlier update, just before, found
  if [ -e "$PAUSED" ]; then echo "Paused ($PAUSED); not updating."; record_run paused; not_now; return 0; fi
  exec 8>"$LOCK"
  if ! flock -w 1800 8; then echo "The server agent stayed busy; trying again later." >&2; record_run busy; not_now; return 0; fi
  # Again: it may have been paused during the wait.
  if [ -e "$PAUSED" ]; then echo "Paused ($PAUSED); not updating."; record_run paused; not_now; return 0; fi
  if [ -z "$(installed_version docker-ce)" ]; then
    echo "Docker is not installed from Docker's packages here; nothing to update."; record_run not-managed; return 0
  fi
  if ! portal_healthy >/dev/null; then
    echo "The portal is not healthy now; not updating ($(portal_healthy | tr '\n' ' '))." >&2
    record_run skipped-unhealthy; not_now; return 0
  fi
  rm -f "$UNCHECKED"  # healthy with its tunnel: checked
  apt-get update -q -o DPkg::Lock::Timeout=600 >/dev/null 2>&1 || { record_run failed-download; not_now; echo "Package lists could not be downloaded." >&2; return 0; }
  for comp in "${COMPONENTS[@]}"; do
    for pkg in $(packages_of "$comp"); do
      cur="$(installed_version "$pkg")"
      [ -n "$cur" ] || continue
      cand="$(candidate_version "$pkg")"
      if [ -n "$cand" ] && [ "$cand" != "(none)" ] && [ "$cand" != "$cur" ] \
         && dpkg --compare-versions "$cand" gt "$cur"; then
        OLD[$pkg]="$cur"; NEW[$pkg]="$cand"
        upgrade+=("$pkg"); rollback+=("$pkg=$cur")
        case "$comp" in falco) falco_changed=1 ;; *) docker_changed=1 ;; esac
      fi
    done
  done
  if [ ${#upgrade[@]} -eq 0 ]; then echo "Everything is current."; record_run current; return 0; fi
  echo "Updating: ${upgrade[*]}"
  # The second try begins here, whichever run makes it; of other versions it is a first try.
  if [ "$(cat "$DIR/retry" 2>/dev/null)" = "$(versions)" ]; then mv -f "$DIR/retry" "$DIR/retried"; else rm -f "$DIR/retry"; fi
  # A Docker update restarts every container: running jobs finish first (D-JOB-TIMES).
  [ "$docker_changed" -eq 0 ] || drain_worker
  if ! apt-get install "${APT_OPTS[@]}" --only-upgrade "${upgrade[@]}" >/dev/null 2>&1; then
    problem="the packages did not install"
  elif [ "$docker_changed" -eq 1 ] && ! wait_healthy; then
    problem="the portal did not come back healthy"
  elif [ "$falco_changed" -eq 1 ] && ! falco_ok; then
    problem="intrusion monitoring did not start"
  fi
  if [ -z "$problem" ]; then
    resume_worker || true  # up again with the check above
    for pkg in "${upgrade[@]}"; do record_pkg "$pkg" updated "${OLD[$pkg]}" "${NEW[$pkg]}"; done
    if [ "$OUTAGE" -eq 1 ]; then
      record_run updated-unchecked
      # Only Docker's packages: the tunnel says nothing about intrusion monitoring, checked above.
      for pkg in "${upgrade[@]}"; do
        [ "$pkg" = falco ] || echo "$pkg ${OLD[$pkg]} ${NEW[$pkg]}"
      done >"$UNCHECKED"
      again_later recheck
      echo "Updated; the tunnel could not be checked during the outage: ${upgrade[*]}"
    else
      record_run updated
      echo "Updated and checked: ${upgrade[*]}"
    fi
    return 0
  fi
  undo
  resume_worker || true
}

# versions: the packages of this update and their new versions, on one line.
versions() { local pkg; for pkg in "${upgrade[@]}"; do printf '%s=%s ' "$pkg" "${NEW[$pkg]}"; done; echo; }

UNDONE=0
# undo: put the versions of rollback back and check. Uses the caller's (run, recheck) problem,
# upgrade, rollback, OLD, NEW, docker_changed and falco_changed.
undo() {
  local pkg tunnel_only=0
  UNDONE=1
  echo "WARNING: $problem; putting back ${rollback[*]}" >&2
  if apt-get install "${APT_OPTS[@]}" --allow-downgrades "${rollback[@]}" >/dev/null 2>&1 \
     && { [ "$docker_changed" -eq 0 ] || { systemctl restart docker >/dev/null 2>&1 || true; wait_healthy; } \
          || { portal_healthy running >/dev/null && tunnel_only=1; }; } \
     && { [ "$falco_changed" -eq 0 ] || falco_ok; }; then
    for pkg in "${upgrade[@]}"; do record_pkg "$pkg" rolled-back "${NEW[$pkg]}" "${OLD[$pkg]}"; done
    record_run rolled-back
    if [ "$tunnel_only" -eq 1 ]; then
      # As before the way back: the update was not what keeps the tunnel away (#503 EXP-002).
      if [ "$(cat "$DIR/retried" 2>/dev/null)" = "$(versions)" ]; then
        echo "Put back the earlier versions; the portal is healthy, but its tunnel is still not connected. The update was tried again already; the weekly run looks again." >&2
      else
        versions >"$DIR/retry"
        echo "Put back the earlier versions; the portal is healthy, but its tunnel is still not connected. The update is tried again in six hours." >&2
        again_later retry
      fi
    elif [ "$OUTAGE" -eq 1 ]; then
      echo "Put back the earlier versions; the portal is healthy. Its tunnel could not be checked during the outage." >&2
    else
      echo "Put back the earlier versions; the portal is healthy." >&2
    fi
  else
    for pkg in "${upgrade[@]}"; do record_pkg "$pkg" failed "${OLD[$pkg]}" "${NEW[$pkg]}"; done
    record_run failed
    echo "ERROR: putting back the earlier versions did not work either; the server needs a person." >&2
  fi
  return 0
}

# recheck: an update kept during an outage at Cloudflare is checked to the end now, and undone
# when the tunnel stays away while Cloudflare can be reached (#515).
recheck() {
  local pkg old new docker_changed=0 falco_changed=0 problem="the tunnel did not come back after the update"
  local -a upgrade=() rollback=()
  declare -A OLD=() NEW=()
  [ -s "$UNCHECKED" ] || return 0
  if [ -e "$PAUSED" ]; then echo "Paused ($PAUSED); not checking."; again_later recheck; return 0; fi
  exec 8>"$LOCK"
  if ! flock -w 1800 8; then again_later recheck; return 0; fi
  # Again: it may have been paused, or checked by the weekly run, during the wait.
  if [ -e "$PAUSED" ]; then echo "Paused ($PAUSED); not checking."; again_later recheck; return 0; fi
  [ -s "$UNCHECKED" ] || return 0
  while read -r pkg old new; do
    [[ "$pkg" =~ ^[a-z0-9.-]+$ && -n "$old" && -n "$new" ]] || continue
    if [ "$(installed_version "$pkg")" != "$new" ]; then
      echo "Another version is installed since; nothing to check."; rm -f "$UNCHECKED"; return 0
    fi
    OLD[$pkg]="$old"; NEW[$pkg]="$new"; upgrade+=("$pkg"); rollback+=("$pkg=$old")
    case "$pkg" in falco) falco_changed=1 ;; *) docker_changed=1 ;; esac
  done <"$UNCHECKED"
  [ ${#upgrade[@]} -gt 0 ] || { rm -f "$UNCHECKED"; return 0; }
  if wait_healthy; then
    if [ "$OUTAGE" -eq 1 ]; then again_later recheck; return 0; fi
    rm -f "$UNCHECKED"
    record_run updated keep
    echo "Checked now: the tunnel is connected."
    return 0
  fi
  if ! portal_healthy any >/dev/null; then
    # Something else is away now: not what this check is about, so nothing is undone for it.
    echo "Not checked: $(portal_healthy any | tr '\n' ' '); looking again in six hours." >&2
    again_later recheck
    return 0
  fi
  # Its container does not even run, which also hides an outage at Cloudflare.
  if ! cloudflare_reachable; then again_later recheck; return 0; fi
  rm -f "$UNCHECKED"
  undo
}

# record_pkg <package> <result> <a> <b>: under the component's name.
record_pkg() {
  local comp
  for comp in "${COMPONENTS[@]}"; do
    if [[ " $(packages_of "$comp") " == *" $1 "* ]]; then record "$comp" "$2" "$3" "$4"; fi
  done
}

# security_counts: "<updates> <security>" waiting, from Ubuntu's apt-check
# (cached an hour: it reads every package list).
security_counts() {
  local cache="$DIR/ubuntu-pending" at out
  at="$(stat -c %Y "$cache" 2>/dev/null || echo 0)"
  if [ $(( $(date +%s) - at )) -ge 3600 ]; then
    out="$(/usr/lib/update-notifier/apt-check 2>&1 >/dev/null | tr -cd '0-9;' | tr ';' ' ')" || out=""
    [[ "$out" =~ ^[0-9]{1,5}\ [0-9]{1,5}$ ]] || out=""
    printf '%s\n' "$out" >"$cache"
  fi
  head -1 "$cache" 2>/dev/null | tr -cd '0-9 ' || true
}

# report: one line per component for the agent.
report() {
  local comp pkg version result at a b run_result run_at log_at pending security attention timer
  read -r run_result run_at <<<"$(head -1 "$DIR/run" 2>/dev/null | tr -cd 'a-z0-9 -')" || true
  attention="$(head -1 "$DIR/attention" 2>/dev/null | awk '{print $1}' | tr -cd 'a-z-')" || true
  timer="$(systemctl is-enabled hoa-host-updates.timer 2>/dev/null | head -1 | tr -cd 'a-z-')" || true
  [ ! -e "$PAUSED" ] || timer=paused
  for comp in "${COMPONENTS[@]}"; do
    pkg="$(packages_of "$comp" | awk '{print $1}')"
    version="$(installed_version "$pkg" || true)"
    [ -n "$version" ] || continue
    result=""; at=""; a=""; b=""
    read -r result at a b <<<"$(head -1 "$DIR/$comp" 2>/dev/null | tr -cd "a-z0-9 $VERSION_CHARS")" || true
    printf 'component=%s version=%s result=%s at=%s from=%s to=%s run=%s run_at=%s attention=%s timer=%s\n' \
      "$comp" "$version" "$(tr -cd 'a-z-' <<<"${result:-}")" "$(tr -cd '0-9' <<<"${at:-}")" \
      "$(tr -cd "$VERSION_CHARS" <<<"${a:-}")" "$(tr -cd "$VERSION_CHARS" <<<"${b:-}")" \
      "$(tr -cd 'a-z-' <<<"${run_result:-}")" "$(tr -cd '0-9' <<<"${run_at:-}")" \
      "${attention:-}" "${timer:-}"
  done
  # Ubuntu's own automatic security updates: when they last ran, what waits.
  # The rotated log too: the new one is made by the next run (#419 SIR-001).
  log_at="$(stat -c %Y /var/log/unattended-upgrades/unattended-upgrades.log* 2>/dev/null | sort -n | tail -n 1 || true)"
  read -r pending security <<<"$(security_counts)" || true
  printf 'component=ubuntu version=%s result= at=%s from= to= run= run_at= pending=%s security=%s\n' \
    "$( (. /etc/os-release 2>/dev/null && echo "${VERSION_ID:-}") | tr -cd '0-9.')" \
    "$(tr -cd '0-9' <<<"${log_at:-}")" "$(tr -cd '0-9' <<<"${pending:-}")" "$(tr -cd '0-9' <<<"${security:-}")"
}

install_timer() {
  if [ -e "$PAUSED" ]; then echo "The weekly updates are paused ($PAUSED); leaving the timer as it is."; return 0; fi
  # Counted from here until the first run, so a timer that never fires shows as late (#419 SIR-002).
  [ -s "$DIR/run" ] || record_run waiting
  cat >/etc/systemd/system/hoa-host-updates.service <<UNIT
[Unit]
Description=HOA portal: guarded weekly update of Docker and Falco (D-UPDATES)
After=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash $APP_DIR/infra/poc/host-updates.sh run
# The lock wait (30 min), an update, a check and a way back each with their own waits.
TimeoutStartSec=7200
UNIT
  cat >/etc/systemd/system/hoa-host-updates.timer <<'UNIT'
[Unit]
Description=HOA portal: weekly guarded update of Docker and Falco, Sunday night

[Timer]
OnCalendar=Sun *-*-* 04:30:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  # A restart drops the six-hour check of an update kept in an outage: it is made then (#597).
  cat >/etc/systemd/system/hoa-host-updates-boot.service <<UNIT
[Unit]
Description=HOA portal: check an update kept during an outage at Cloudflare
After=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash $APP_DIR/infra/poc/host-updates.sh recheck
TimeoutStartSec=7200
UNIT
  cat >/etc/systemd/system/hoa-host-updates-boot.timer <<'UNIT'
[Unit]
Description=HOA portal: check a kept update after a server restart

[Timer]
OnBootSec=15min

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now hoa-host-updates.timer >/dev/null 2>&1 \
    || echo "WARNING: the weekly Docker and Falco update timer could not be started." >&2
  systemctl enable --now hoa-host-updates-boot.timer >/dev/null 2>&1 \
    || echo "WARNING: the check after a server restart could not be set up." >&2
}

# window <Mon..Sun> <HH:MM> <zone>: the weekly run in the restart window set on
# Scheduled jobs and restarts (D-JOB-TIMES); the agent calls it every minute. Never
# Persistent here: a new time already past this week would start a run at once, in daytime.
TIMER="${HOST_UPDATES_TIMER:-/etc/systemd/system/hoa-host-updates.timer}"
window() {
  local day="$1" at="$2" zone="$3" new
  [[ "$day" =~ ^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)$ && "$at" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || return 0
  [[ "$zone" =~ ^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}$ ]] || return 0
  if [ -e "$PAUSED" ] || [ ! -e "$TIMER" ]; then return 0; fi
  new="$(printf '[Timer]\nOnCalendar=\nOnCalendar=%s *-*-* %s:00 %s\nRandomizedDelaySec=0\nPersistent=false' "$day" "$at" "$zone")"
  [ "$(cat "$TIMER.d/window.conf" 2>/dev/null)" != "$new" ] || return 0
  systemd-analyze calendar "$day *-*-* $at:00 $zone" >/dev/null 2>&1 || return 0
  mkdir -p "$TIMER.d"
  printf '%s\n' "$new" >"$TIMER.d/window.new" && mv -f "$TIMER.d/window.new" "$TIMER.d/window.conf"
  # Taken away again when it could not be put into use, so the next minute tries once more.
  if ! systemctl daemon-reload || ! systemctl restart hoa-host-updates.timer; then
    rm -f "$TIMER.d/window.conf"
    echo "WARNING: the weekly update's new time could not be set; trying again in a minute." >&2
    return 1
  fi
  echo "The weekly update of the server's own software now runs $day at $at ($zone)."
}

case "${1:-}" in
  # A kept update is checked first; one undone just now isn't installed again at once (#597).
  run) recheck; [ "$UNDONE" -eq 1 ] || run ;;
  retry) [ -s "$DIR/retry" ] || exit 0; RETRY=1; run ;;
  recheck) recheck ;;
  report) report ;;
  install-timer) install_timer ;;
  window) window "${2:-}" "${3:-}" "${4:-}" ;;
  -h|--help) sed -n '2,33p' "$0" ;;
  *) echo "Usage: host-updates.sh run|recheck|retry|report|install-timer|window" >&2; exit 2 ;;
esac
