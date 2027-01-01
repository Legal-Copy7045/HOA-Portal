#!/usr/bin/env bash
# The VM's update agent (decision D25). Run every minute by the systemd timer
# hoa-portal-agent.timer (installed by start-portal.sh); safe to run by hand:
#
#   sudo bash /opt/hoa-portal/infra/poc/portal-agent.sh
#
# Every 15 minutes, or when "Check now" is pressed on System status, it asks
# GitHub whether a newer release exists (a v<VERSION> tag on main, D90; on the
# ALLOW_BRANCH branch, newer commits) and records the answer in the
# portal's database. When "Install update" is pressed, it runs
# update-portal.sh and records the outcome. Then it runs the oldest server
# task requested on Admin -> Server tasks (a backup, a restore drill...; D36)
# from the fixed list in host-tasks.sh. The web app itself never gets
# any access to this machine: it can only write the request row, and this
# script decides what to do with it. Nothing typed on the website reaches
# a shell: values written back go through psql variables, never the command.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
# shellcheck source=infra/poc/host-tasks.sh
source "$APP_DIR/infra/poc/host-tasks.sh"
cd "$APP_DIR"
LOG=/var/log/hoa-portal-update.log
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back

exec 9>/run/hoa-portal-agent.lock
flock -n 9 || exit 0  # a previous run (e.g. an update) is still going

# D-JOB-TIMES: a worker stopped for a restart that did not get to start it again (the server's
# own restart, a failure). A script still at it, started by hand, is left alone.
resume_left_worker || true

# D-TUNNEL-GUARD, D-UPDATES: watch the pinned service images (the tunnel
# connector first) before anything that needs the database, so a stuck or
# failed cloudflared is restarted or put back to the last image that worked
# even while the portal itself is down. One line of key=value words per
# service, stored below once the database answers.
GUARD_LINES="$(timeout 600 bash "$APP_DIR/infra/poc/image-guard.sh" check 2>>"$LOG" \
  | grep -E '^service=[a-z]+ ' | head -10)" || GUARD_LINES=""

env_value() { grep -E "^$1=" "$APP_DIR/.env" | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
DB_NAME="$(env_value HOA_DB_NAME)"; DB_NAME="${DB_NAME:-hoa}"
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"

# SQL on stdin; values as psql variables (-v name=value, used as :'name').
psql_run() {
  PGPASSWORD="$OWNER_PW" "${COMPOSE[@]}" exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" -tAq -v ON_ERROR_STOP=1 "$@"
}

# The portal may be mid-restart; try again next minute.
"${COMPOSE[@]}" exec -T postgres pg_isready -q 2>/dev/null || exit 0
psql_run <<'SQL' >/dev/null 2>&1 || exit 0
SELECT 1 FROM core_updatestatus LIMIT 1;
SQL

psql_run <<'SQL' >/dev/null
INSERT INTO core_updatestatus (id, branch, running_commit, latest_commit, behind, changes, state, message, host_security)
VALUES (1, '', '', '', 0, '', 'idle', '', '{}') ON CONFLICT (id) DO NOTHING;
UPDATE core_updatestatus SET agent_seen_at = now() WHERE id = 1;
SQL

# Host security services (infra/poc/harden-host.sh), for System status. Each
# value is one word from systemctl, so the JSON needs no escaping.
host_state() { systemctl is-active "$1" 2>/dev/null | head -1 | tr -cd 'a-z-'; }
HOST_SECURITY="$(printf '{"falco":"%s","auditd":"%s","updates":"%s","integrity":"%s","alerts":"%s","livepatch":"%s"}' \
  "$(host_state falco-modern-bpf.service)" "$(host_state auditd.service)" \
  "$(host_state apt-daily-upgrade.timer)" "$(host_state hoa-integrity-check.timer)" \
  "$(host_state hoa-host-alerts.timer)" "$(host_state snap.canonical-livepatch.canonical-livepatchd.service)")"
# Merged into the last report, never replacing it: a replaced object lost the
# Ubuntu Pro and firewall words until later in the run, and System status
# showed them missing for a moment (owner report 2026-12-01). reports_since
# (epoch seconds) lets the portal tell a value that has never come from one
# still on its way; it starts again when the previous run is more than five
# minutes old (the agent was stopped). Each run stamps run_at, and each section
# below stamps its own <section>_at with the same value when it is written, so
# a value whose step keeps failing shows as stale on System status rather than
# as the server's current state (EXP-003, 0.56.0 review; core/host_report.py).
RUN_AT="$(date +%s)"
psql_run -v hs="$HOST_SECURITY" -v now="$RUN_AT" >/dev/null <<'SQL'
UPDATE core_updatestatus
   SET host_security = host_security
       || jsonb_build_object(
            'reports_since',
            CASE WHEN coalesce(host_security->>'run_at', '') ~ '^[0-9]{1,12}$'
                  AND (host_security->>'run_at')::bigint >= :'now'::bigint - 300
                  AND coalesce(host_security->>'reports_since', '') ~ '^[0-9]{1,12}$'
                 THEN host_security->>'reports_since' ELSE :'now' END,
            'run_at', :'now')
       || :'hs'::jsonb || jsonb_build_object('services_at', :'now')
 WHERE id = 1;
SQL

# The tunnel's networks (D91): cloudflared belongs on the edge network only
# (security review E3/E9). Reported for the "Tunnel network" health check;
# start-portal.sh and update-portal.sh disconnect anything else. Plain network
# names only (lib.sh network_names), through psql variables.
TUNNEL_LINES="$(cloudflared_networks)"
TUNNEL_STATE=absent
TUNNEL_EXTRA=""
if [ -n "$TUNNEL_LINES" ]; then
  TUNNEL_STATE=running
  TUNNEL_EXTRA="$(extra_networks <<<"$TUNNEL_LINES" | head -5 | tr '\n' ' ' | cut -c1-300)"
fi
psql_run -v ts="$TUNNEL_STATE" -v te="${TUNNEL_EXTRA% }" -v now="$RUN_AT" >/dev/null <<'SQL'
UPDATE core_updatestatus
   SET host_security = host_security
       || jsonb_build_object('tunnel', :'ts', 'tunnel_extra', :'te', 'tunnel_at', :'now')
 WHERE id = 1;
SQL
# Extra tunnel connectors (D136): containers from a cloudflared image that are
# not the portal's own, plus a cloudflared service on the host. A count only.
TUNNEL_ORPHANS="$(bash "$APP_DIR/infra/poc/server-secrets.sh" tunnel-orphan-count 2>/dev/null | tr -cd '0-9' | cut -c1-3)" || TUNNEL_ORPHANS=0
if systemctl is-active --quiet cloudflared.service 2>/dev/null; then TUNNEL_ORPHANS=$(( ${TUNNEL_ORPHANS:-0} + 1 )); fi
psql_run -v orphans="${TUNNEL_ORPHANS:-0}" -v now="$RUN_AT" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET host_security = host_security
       || jsonb_build_object('tunnel_orphans', :'orphans', 'orphans_at', :'now')
 WHERE id = 1;
SQL
# The service images (D-TUNNEL-GUARD, D-UPDATES): each one's health, the tag
# running, the one this release pins, a held-back tag, what the guard last
# did and (cloudflared) the newest release, as guard_<service>. Each value
# reduced to safe characters (lib.sh guard_value), through psql variables.
while IFS= read -r line; do
  svc="$(guard_value service 'a-z' <<<"$line")"
  guard_repo "$svc" >/dev/null 2>&1 || continue
  psql_run -v key="guard_$svc" -v st="$(guard_value state 'a-z' <<<"$line")" \
    -v run="$(guard_value running 'A-Za-z0-9.-' <<<"$line")" \
    -v pin="$(guard_value pinned 'A-Za-z0-9.-' <<<"$line")" \
    -v held="$(guard_value held 'A-Za-z0-9.-' <<<"$line")" \
    -v held_at="$(guard_value held_at '0-9' <<<"$line")" \
    -v bad="$(guard_value bad_since '0-9' <<<"$line")" \
    -v ev="$(guard_value event 'a-z-' <<<"$line")" \
    -v ev_at="$(guard_value event_at '0-9' <<<"$line")" \
    -v ev_a="$(guard_value event_a 'A-Za-z0-9.-' <<<"$line")" \
    -v ev_b="$(guard_value event_b 'A-Za-z0-9.-' <<<"$line")" \
    -v lat="$(guard_value latest '0-9.' <<<"$line")" \
    -v lat_at="$(guard_value latest_at '0-9' <<<"$line")" \
    -v now="$RUN_AT" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET host_security = host_security || jsonb_build_object(
         :'key', jsonb_build_object(
           'state', :'st', 'running', :'run', 'pinned', :'pin',
           'held', :'held', 'held_at', :'held_at', 'bad_since', :'bad',
           'event', :'ev', 'event_at', :'ev_at', 'event_a', :'ev_a', 'event_b', :'ev_b',
           'latest', :'lat', 'latest_at', :'lat_at'),
         'guard_at', :'now')
 WHERE id = 1;
SQL
done <<<"$GUARD_LINES"
# The server's own software (D-UPDATES): Docker, Compose, containerd, Buildx,
# Falco (host-updates.sh, guarded weekly) and Ubuntu's automatic security
# updates, as hostpkg_<component>. Values reduced to safe characters.
# The weekly timer puts itself back within a minute if it went missing
# (start-portal.sh installs it; only where Docker comes from Docker's packages),
# unless a person paused the updates with /etc/hoa-portal/host-updates-paused (#419 EXP-001).
if [ -n "$(dpkg-query -W -f='${Version}' docker-ce 2>/dev/null || true)" ] \
   && [ ! -e /etc/hoa-portal/host-updates-paused ] \
   && ! systemctl is-enabled --quiet hoa-host-updates.timer 2>/dev/null; then
  bash "$APP_DIR/infra/poc/host-updates.sh" install-timer >>"$LOG" 2>&1 || true
fi
# Halfway through the restart window (D-JOB-TIMES): restarts begin with it, and one would cut
# the update off. A window over midnight can put that on the next day. Tolerant of a database without the table;
# host-updates.sh checks each value again.
WINDOW="$(psql_run 2>/dev/null <<'SQL' || true
SELECT (ARRAY['Mon','Tue','Wed','Thu','Fri','Sat','Sun'])
         [(software_day + CASE WHEN middle < start_at THEN 1 ELSE 0 END) % 7 + 1]
       || ' ' || to_char(middle, 'HH24:MI') || ' ' || zone
  FROM (SELECT *, start_at + make_interval(mins =>
                 (((extract(epoch FROM end_at - start_at) / 60)::int + 1440) % 1440) / 2) AS middle
          FROM core_restartwindow WHERE id = 1 AND zone <> '') w;
SQL
)"
if [ -n "$WINDOW" ]; then
  read -r WINDOW_DAY WINDOW_AT WINDOW_ZONE <<<"$WINDOW"
  bash "$APP_DIR/infra/poc/host-updates.sh" window "$WINDOW_DAY" "$WINDOW_AT" "$WINDOW_ZONE" >>"$LOG" 2>&1 || true
fi
HOSTPKG_LINES="$(timeout 60 bash "$APP_DIR/infra/poc/host-updates.sh" report 2>/dev/null \
  | grep -E '^component=[a-z]+ ' | head -10)" || HOSTPKG_LINES=""
while IFS= read -r line; do
  comp="$(guard_value component 'a-z' <<<"$line")"
  case "$comp" in engine|compose|containerd|buildx|falco|ubuntu) ;; *) continue ;; esac
  psql_run -v key="hostpkg_$comp" \
    -v ver="$(guard_value version 'A-Za-z0-9.:~+-' <<<"$line")" \
    -v res="$(guard_value result 'a-z-' <<<"$line")" \
    -v at="$(guard_value at '0-9' <<<"$line")" \
    -v from="$(guard_value from 'A-Za-z0-9.:~+-' <<<"$line")" \
    -v to="$(guard_value to 'A-Za-z0-9.:~+-' <<<"$line")" \
    -v run="$(guard_value run 'a-z-' <<<"$line")" \
    -v run_at="$(guard_value run_at '0-9' <<<"$line")" \
    -v pending="$(guard_value pending '0-9' <<<"$line")" \
    -v security="$(guard_value security '0-9' <<<"$line")" \
    -v attention="$(guard_value attention 'a-z-' <<<"$line")" \
    -v timer="$(guard_value timer 'a-z-' <<<"$line")" \
    -v now="$RUN_AT" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET host_security = host_security || jsonb_build_object(
         :'key', jsonb_build_object(
           'version', :'ver', 'result', :'res', 'at', :'at', 'from', :'from', 'to', :'to',
           'run', :'run', 'run_at', :'run_at', 'pending', :'pending', 'security', :'security',
           'attention', :'attention', 'timer', :'timer'),
         'hostpkg_at', :'now')
 WHERE id = 1;
SQL
done <<<"$HOSTPKG_LINES"
# The agent's public key for secrets typed in the browser (D136).
publish_agent_key

# A restart the kernel or security updates wait for (D136): yes/no, since
# when (epoch seconds) and how many packages; Ubuntu Pro and Livepatch as
# words. Values reduced to safe characters, through psql variables.
REBOOT=no; REBOOT_SINCE=""; REBOOT_PKGS=0
if [ -f /var/run/reboot-required ]; then
  REBOOT=yes
  REBOOT_SINCE="$(stat -c %Y /var/run/reboot-required 2>/dev/null | tr -cd '0-9')"
  REBOOT_PKGS="$(sort -u /var/run/reboot-required.pkgs 2>/dev/null | grep -c . || true)"
fi
read -r PRO_STATE LIVE_STATE KERNEL_STATE <<<"$(pro_states)"
psql_run -v rb="$REBOOT" -v rs="$REBOOT_SINCE" -v rp="${REBOOT_PKGS//[^0-9]/}" \
  -v pro="$PRO_STATE" -v lp="$LIVE_STATE" -v kp="$KERNEL_STATE" -v now="$RUN_AT" \
  >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET host_security = host_security || jsonb_build_object(
         'reboot', :'rb', 'reboot_since', :'rs', 'reboot_pkgs', :'rp',
         'pro', :'pro', 'livepatch_state', :'lp', 'kernel_patch', :'kp',
         'patching_at', :'now')
 WHERE id = 1;
SQL

# The outbound firewall for the containers (D101): one word and a count from
# hoa-egress-firewall status (lib.sh egress_firewall_state checks the shape),
# for the "Outbound firewall" health check. The agent never changes the
# rules; the firewall's own timer and harden-host.sh do.
read -r EGRESS_STATE EGRESS_NETS <<<"$(egress_firewall_state)"
psql_run -v es="$EGRESS_STATE" -v en="$EGRESS_NETS" -v now="$RUN_AT" >/dev/null <<'SQL'
UPDATE core_updatestatus
   SET host_security = host_security
       || jsonb_build_object('egress', :'es', 'egress_networks', :'en', 'egress_at', :'now')
 WHERE id = 1;
SQL

# Server memory, swap and load for System status (D39): read from /proc,
# numbers only, a few milliseconds a minute. low_since records when available
# memory first dropped under 10%, so the health check alerts only when it
# stays low. Tolerant of a database not yet migrated.
meminfo() { awk -v k="$1:" '$1 == k { print $2 + 0 }' /proc/meminfo; }
MEM_TOTAL="$(meminfo MemTotal)"; MEM_AVAIL="$(meminfo MemAvailable)"
SWAP_TOTAL="$(meminfo SwapTotal)"; SWAP_FREE="$(meminfo SwapFree)"
read -r LOAD1 LOAD5 LOAD15 _ < /proc/loadavg
CPUS="$(nproc 2>/dev/null || echo 1)"
# The root file system's size and free space in KB (D74: storage growth).
read -r DISK_TOTAL DISK_AVAIL <<<"$(df -Pk / 2>/dev/null | awk 'NR == 2 { print $2, $4 }')" || true
DISK_TOTAL="${DISK_TOTAL//[^0-9]/}"; DISK_AVAIL="${DISK_AVAIL//[^0-9]/}"
LOW=0
[ "${MEM_TOTAL:-0}" -gt 0 ] && [ $(( ${MEM_AVAIL:-0} * 100 / MEM_TOTAL )) -lt 10 ] && LOW=1
HOST_RESOURCES="$(printf '{"mem_total_kb":%d,"mem_available_kb":%d,"swap_total_kb":%d,"swap_free_kb":%d,"load1":%s,"load5":%s,"load15":%s,"cpus":%d,"disk_total_kb":%d,"disk_avail_kb":%d}' \
  "${MEM_TOTAL:-0}" "${MEM_AVAIL:-0}" "${SWAP_TOTAL:-0}" "${SWAP_FREE:-0}" \
  "$(printf '%s' "$LOAD1" | tr -cd '0-9.')" "$(printf '%s' "$LOAD5" | tr -cd '0-9.')" \
  "$(printf '%s' "$LOAD15" | tr -cd '0-9.')" "${CPUS//[^0-9]/}" "${DISK_TOTAL:-0}" "${DISK_AVAIL:-0}")"
psql_run -v hr="$HOST_RESOURCES" -v low="$LOW" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET host_resources = :'hr'::jsonb || jsonb_build_object(
         'at', now(),
         'low_since', CASE WHEN :'low' = '1'
                           THEN coalesce(host_resources->>'low_since', now()::text) END)
 WHERE id = 1;
SQL

# The backup points Backups -> Restore from a backup offers (D98): the
# local folder every minute, the off-site bucket with the 15-minute check.
publish_backup_points

REPO_OWNER="$(stat -c %U "$APP_DIR")"
g() { if [ "$REPO_OWNER" = "root" ]; then git -C "$APP_DIR" "$@"; else sudo -u "$REPO_OWNER" -H git -C "$APP_DIR" "$@"; fi; }
BRANCH="$(g rev-parse --abbrev-ref HEAD)"
# A preview of the next release (D198) runs on the local branch "preview";
# for updates it counts as main: the release check goes on, and Install now
# goes back to the newest release (update-portal.sh switches to main). So does
# any branch other than main and ALLOW_BRANCH (0.91.2): a server left on a
# pre-release branch, deleted on GitHub once it merged, stopped checking and
# could not go back to the releases (lib.sh update_track).
TRACK="$(update_track "$BRANCH" "$(env_value ALLOW_BRANCH)")"

# What an update would install (D90): on main, the newest release tag
# (v<VERSION>, created when a version bump merges); on the one other branch
# ALLOW_BRANCH names, that branch's tip. Empty when main has no release yet.
update_target() {
  if [ "$TRACK" = "main" ]; then
    g tag --merged origin/main --list 'v*' | pick_release_tag || true
  else
    echo "origin/$TRACK"
  fi
}

# The release notes of every release between the running one and the newest
# (D141): each tag's CHANGELOG.md section, read from the local repository only.
# Written apart from check()'s own UPDATE and tolerant of a database that does
# not have the columns yet (an update pulls the agent before it migrates).
record_release_notes() {
  local running_v out
  running_v="$(g show "${RUN_BASE:-HEAD}:VERSION" 2>/dev/null | head -1 | tr -cd '0-9.' | cut -c1-20)"
  [ -n "$running_v" ] && [ -n "$1" ] || return 0
  out="$(python3 "$APP_DIR/infra/poc/release_notes.py" --repo "$APP_DIR" --as-user "$REPO_OWNER" \
    --running "$running_v" --latest "$1" 2>/dev/null)" || return 0
  psql_run -v notes="$out" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET release_notes = (:'notes'::jsonb -> 'releases'),
       releases_url = coalesce(:'notes'::jsonb ->> 'releases_url', '')
 WHERE id = 1;
SQL
}

# The last check's failure for System status (0.91.2), cleared by the next
# check that works: a failed fetch used to leave "Last checked" frozen with no
# reason given. Tolerant of a database without the column (an update pulls
# the agent before it migrates).
record_check_error() {
  psql_run -v err="${1:0:200}" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET check_error = :'err' WHERE id = 1;
SQL
}

# This server's own key for the code (D-CODE-KEY): made and tried with every
# check, and its public half shown on System administration. Tolerant of a
# database without the columns (an update pulls the agent before it migrates).
CODE_KEY_STATE=""
record_code_key() {
  code_source_refresh "$REPO_OWNER" "$APP_DIR" 2>>"$LOG" || CODE_KEY_STATE=no-key
  psql_run -v state="$CODE_KEY_STATE" -v key="$(code_key_public || true)" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET code_key_state = :'state', code_key_public = :'key', code_key_at = now()
 WHERE id = 1;
SQL
}

check() {
  local fetch_out moved
  record_code_key
  if ! fetch_out="$(g fetch --tags origin "$TRACK" 2>&1)"; then
    moved="$(clobbered_tag "$fetch_out")"
    if [ -n "$moved" ]; then
      # 0.118 review EXP-001: never "out of date" for a moved release tag.
      record_check_error "Release $moved on GitHub points at different code than this server's copy: updates are refused until someone checks it."
    elif [ "$CODE_KEY_STATE" = refused ]; then
      record_check_error "GitHub no longer accepts this server's key. A sysadmin adds it on GitHub again: System administration, Updates shows the key."
    elif [ "$CODE_KEY_STATE" = mismatch ]; then
      record_check_error "The server that answered could not prove that it is GitHub, so nothing was fetched from it."
    else
      record_check_error "Could not fetch ${TRACK:0:60} from GitHub, so the newest release shown may be out of date."
    fi
    return 0
  fi
  record_check_error ""
  local running latest behind changes version TARGET
  TARGET="$(update_target)"
  [ -n "$TARGET" ] || TARGET=HEAD  # no release yet: nothing to offer
  # Task #91: measured from what web is running when that is older than the
  # checkout (an update stopped before its rebuild), so System status offers
  # the install again instead of "up to date".
  RUN_BASE=HEAD
  if ! running_is_current HEAD; then
    local rc_full
    rc_full="$(running_commit)"
    if [ "${#rc_full}" -ge 7 ] && rc_full="$(g rev-parse --verify --quiet "$rc_full^{commit}" 2>/dev/null)"; then
      RUN_BASE="$rc_full"
    fi
  fi
  running="$(g rev-parse --short "$RUN_BASE")"
  latest="$(g rev-parse --short "$TARGET^{commit}")"
  # The release number of the newer code (D37): digits and dots only.
  version="$(g show "$TARGET:VERSION" 2>/dev/null | head -1 | tr -cd '0-9.' | cut -c1-20)"
  behind="$(g rev-list --count "$RUN_BASE..$TARGET")"
  # On a preview (D198), or another branch that checks as main (0.91.2), the
  # release is usually an ancestor (0 commits "behind"), yet installing it is
  # how the server goes back: offered as 1.
  if [ "$BRANCH" != "$TRACK" ] && [ "${behind:-0}" -eq 0 ] \
     && [ "$(g rev-parse "$RUN_BASE^{commit}")" != "$(g rev-parse "$TARGET^{commit}")" ]; then
    behind=1
  fi
  changes="$(g log -n 20 --format='%s' "$RUN_BASE..$TARGET" | cut -c1-150)"
  psql_run -v branch="$TRACK" -v running="$running" -v latest="$latest" \
    -v behind="$behind" -v changes="$changes" -v version="$version" >/dev/null <<'SQL'
UPDATE core_updatestatus
   SET branch = :'branch', running_commit = :'running', latest_commit = :'latest',
       latest_version = :'version',
       behind = :'behind'::int, changes = :'changes', checked_at = now()
 WHERE id = 1;
SQL
  clear_failed_when_current
  record_release_notes "$version"
  record_preview
}

# clear_failed_when_current (0.91.2, D206): an update that failed is no longer
# the news once the server runs the newest release anyway, e.g. after
# update-portal.sh was run by hand on the server: the card then said "Needs
# attention" forever. Only when the checkout is exactly the release commit
# (never a commit ahead of it: a "diverged" or "newer than release" stop
# stays, security review 0.91.2 SEC-001) and web really serves it; on any
# branch, since a branch at the release commit runs the release. An update in
# progress is "running", never touched here. A failure whose email has not gone
# out yet keeps its email (the result, now succeeded, is sent); one already
# emailed is not emailed again.
clear_failed_when_current() {
  [ "$RUN_BASE" = HEAD ] && [ "$TARGET" != HEAD ] || return 0
  [ "$(g rev-parse HEAD^{commit})" = "$(g rev-parse "$TARGET^{commit}")" ] || return 0
  running_is_current HEAD || return 0
  # Asked first: the look at the services below takes some seconds.
  [ "$(psql_run -c "SELECT state FROM core_updatestatus WHERE id = 1" 2>/dev/null | tr -cd 'a-z')" = failed ] || return 0
  [ -z "$(portal_services_down)" ] || return 0
  psql_run -v message="Running $(running_label), the newest release." >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET state = 'succeeded', state_changed_at = now(), message = :'message',
       result_notified_at = CASE WHEN result_notified_at >= state_changed_at THEN now()
                                 ELSE result_notified_at END
 WHERE id = 1 AND state = 'failed';
SQL
  # D-AUTOINSTALL: the release now running was not put on by the automatic
  # install that failed. Apart, so a database without the column is no matter.
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET auto_requested = false
 WHERE id = 1 AND state = 'succeeded' AND auto_requested AND message LIKE '%, the newest release.';
SQL
}

# record_preview (D198): on a test system (never DEPLOYMENT_STAGE=production),
# the newest preview/<version>-<n> tag on GitHub that is on an integration
# branch there, with its commit and the draft notes from that commit's
# CHANGELOG "Unreleased" section; and the preview the checkout runs, if any.
# Nothing typed on the website is read here. Tolerant of a database without
# the column yet (an update pulls the agent before it migrates).
record_preview() {
  local offer="{}" running_tag="" refs="" tag sha
  if [ "$BRANCH" = "$PREVIEW_BRANCH" ]; then
    running_tag="$(g describe --tags --exact-match --match 'preview/*' "${RUN_BASE:-HEAD}" 2>/dev/null \
      | head -1)" || running_tag=""
    preview_tag_ok "$running_tag" || running_tag=""
  fi
  # The newest tag that checks out (a newer one on another branch is
  # skipped, never offered); at most five tried per check.
  if preview_allowed "$(env_stage "$APP_DIR/.env")" \
     && refs="$(g ls-remote --tags origin 'refs/tags/preview/*' 2>/dev/null)"; then
    while IFS= read -r tag; do
      [ -n "$tag" ] || continue
      sha="$(preview_sha_from_refs "$tag" <<<"$refs")" || continue
      preview_fetch "$tag" && preview_verified "$tag" "$sha" || continue
      offer="$(python3 "$APP_DIR/infra/poc/release_notes.py" --repo "$APP_DIR" \
        --as-user "$REPO_OWNER" --preview-tag "$tag" --commit "$sha" 2>/dev/null)" || offer="{}"
      break
    done < <(preview_tags_from_refs <<<"$refs" | sort_preview_tags | head -5)
  fi
  psql_run -v offer="$offer" -v rt="$running_tag" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET preview = CASE
         WHEN :'offer'::jsonb ? 'tag' THEN :'offer'::jsonb || jsonb_build_object('seen_at',
           CASE WHEN coalesce(preview->>'tag', '') = :'offer'::jsonb->>'tag'
                 AND coalesce(preview->>'commit', '') = :'offer'::jsonb->>'commit'
                 AND preview ? 'seen_at'
                THEN preview->'seen_at' ELSE to_jsonb(now()) END)
         ELSE '{}'::jsonb END
       || jsonb_build_object('running_tag', :'rt', 'checked_at', now())
 WHERE id = 1;
SQL
}

# auto_install_request (D-AUTOINSTALL): on a test system whose sysadmin
# switched on "Install new releases automatically", a release the check just
# found becomes an install request, installed by the next run like Install now
# (the same update-portal.sh, result, email and timeline). Only where:
#   * the server's own .env says DEPLOYMENT_STAGE=poc (auto_install_allowed;
#     anywhere else the switch is turned off here, every run, below);
#   * the checkout is on main itself, so only a v* release tag on main is
#     ever installed (D90), never an ALLOW_BRANCH tip, and a preview (D198)
#     or another branch someone put on by hand is left as it is;
#   * the release is newer (behind > 0) and no install, by hand or automatic,
#     has gone for this release commit yet (auto_install_commit), so a
#     release that failed stays failed and visible until someone acts or the
#     next release comes;
#     (compared by prefix: the short hash can grow by a character as the
#     repository grows);
#   * nothing is requested or running (a scheduled install is brought forward,
#     and whoever scheduled it still gets the result).
# Tolerant of a database without the columns (an update pulls the agent
# before it migrates).
auto_install_request() {
  auto_install_allowed "$(env_stage "$APP_DIR/.env")" || return 0
  [ "$BRANCH" = main ] && [ "$TRACK" = main ] || return 0
  local asked made commit now
  # Releases tagged less than 15 minutes apart install as one, the newest
  # (owner 2026-12-11; 0.97.0 review BUG-003): a release is asked for only
  # once this machine has seen it for 15 minutes, so a newer one tagged
  # meanwhile is the one installed. Counted from when the agent first saw
  # the release, never the commit's own time, which its author sets (0.98.0
  # review, info). When neither can be read, it isn't asked for yet.
  commit="$(g rev-parse "$(update_target)^{commit}" 2>/dev/null | head -1 | tr -cd '0-9a-f' | cut -c1-40)" || commit=""
  now="$(date +%s)"
  made="$(first_seen "$commit" "$now" "${AUTO_SEEN_FILE:-/var/lib/hoa-portal/auto-install-seen}")"
  release_settled "$made" "$now" || return 0
  asked="$(psql_run 2>/dev/null <<'SQL' || true
UPDATE core_updatestatus
   SET state = 'requested', state_changed_at = now(), scheduled_for = NULL,
       requested_by_id = CASE WHEN state = 'scheduled' THEN requested_by_id END,
       message = '', auto_requested = true
 WHERE id = 1 AND auto_install AND behind > 0 AND latest_commit <> ''
   AND latest_version <> ''
   AND state IN ('idle', 'succeeded', 'failed', 'scheduled')
   AND (coalesce(auto_install_commit, '') = ''
        OR NOT (latest_commit LIKE auto_install_commit || '%'
                OR auto_install_commit LIKE latest_commit || '%'))
RETURNING latest_version;
SQL
)"
  asked="$(printf '%s' "$asked" | head -1 | tr -cd '0-9.' | cut -c1-20)"
  [ -z "$asked" ] || echo "=== $(date -u +%FT%TZ) release $asked found: installing it automatically (test system)" >>"$LOG"
}

# soak_refusal: the reason the release on offer must not install yet
# (D132), or nothing. Only an explicit "Not installed" answer refuses: an
# older portal without the check, or a web container that does not answer,
# never blocks an update.
soak_refusal() {
  local version out
  version="$(g show "$(update_target):VERSION" 2>/dev/null | head -1 | tr -cd '0-9.' | cut -c1-20)"
  [ -n "$version" ] || return 0
  out="$("${COMPOSE[@]}" exec -T web python manage.py release_soak_check --release "$version" 2>&1)" \
    && return 0
  out="$(grep -m1 -o 'Not installed.*' <<<"$(printf '%s' "$out" | LC_ALL=C tr -cd '\40-\176\n')" | cut -c1-300)" || true
  printf '%s' "$out"
}

# D-AUTOINSTALL: never on the production stage, whatever the database says
# (a switch carried over, or set by hand): turned off on every run that gets
# here, and an automatic request still waiting (asked for while the server
# was a test system, e.g. just before Make this the production site) is
# cancelled, never installed.
AUTO_ALLOWED=0
auto_install_allowed "$(env_stage "$APP_DIR/.env")" && AUTO_ALLOWED=1
if [ "$AUTO_ALLOWED" -eq 0 ]; then
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET auto_install = false WHERE id = 1 AND auto_install;
UPDATE core_updatestatus
   SET state = 'idle', state_changed_at = now(), auto_requested = false,
       message = 'An automatic install was cancelled: this server is not a test system.'
 WHERE id = 1 AND auto_requested AND state IN ('requested', 'scheduled');
SQL
else
  # Switched off while an automatic request was still waiting (0.97.0 review
  # BUG-002): it is cancelled, never installed.
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET state = 'idle', state_changed_at = now(), auto_requested = false,
       message = 'An automatic install was canceled: automatic installs were switched off.'
 WHERE id = 1 AND auto_requested AND NOT auto_install AND state = 'requested';
SQL
fi

# claim_update: the request becomes running, unless it was canceled since it was read
# (automatic installs switched off meanwhile): then nothing is installed.
claim_update() {
  [ -n "$(psql_run <<'SQL'
UPDATE core_updatestatus SET state = 'running', state_changed_at = now(), message = ''
 WHERE id = 1 AND state = 'requested' RETURNING id;
SQL
)" ]
}

UPDATED=0
# "Install tonight" (D38): at the scheduled time a scheduled update becomes a
# request, installed below, while the restart window is open (D-JOB-TIMES; the portal
# moves one whose window has closed to the next). Tolerant of a database not yet migrated (the
# column arrives with the release that brings this line).
psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET state = 'requested', state_changed_at = now(), scheduled_for = NULL
 WHERE id = 1 AND state = 'scheduled' AND scheduled_for <= now()
   AND COALESCE((SELECT (floor(extract(epoch FROM (now() AT TIME ZONE zone)::time - start_at) / 60)::int + 1440) % 1440
                      < ((extract(epoch FROM end_at - start_at) / 60)::int + 1440) % 1440
                      FROM core_restartwindow WHERE id = 1 AND zone <> ''), scheduled_for > now() - interval '1 hour');
SQL

read -r STATE DUE <<<"$(psql_run <<'SQL' | tr '|' ' '
SELECT state,
       (checked_at IS NULL
        OR checked_at < now() - interval '15 minutes'
        OR (check_requested_at IS NOT NULL AND check_requested_at > coalesce(checked_at, 'epoch')))
  FROM core_updatestatus WHERE id = 1;
SQL
)"

# D-AUTOINSTALL: the release commit this install goes for, whatever happens to
# it below (installed, refused or failed), so an automatic install never asks
# twice for the same release. Tolerant of a database without the column.
TRIED_BEFORE=""
if [ "$STATE" = "requested" ]; then
  TRIED_BEFORE="$(psql_run 2>/dev/null <<'SQL' | tr -cd '0-9a-f' | cut -c1-40
SELECT auto_install_commit FROM core_updatestatus WHERE id = 1;
SQL
)" || TRIED_BEFORE=""
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET auto_install_commit = latest_commit WHERE id = 1;
SQL
fi

if [ "$STATE" = "running" ]; then
  # This run holds the agent's lock, so no update is in progress: an earlier
  # run stopped before it recorded its result (the 0.60.0 agent did so after
  # every successful update). Say what is running now and let the next
  # install start; the result email goes out as for any update.
  # What web is serving (task #91), not what the checkout is at: the two
  # differ exactly when an update stopped before its rebuild.
  SHORT="$(g rev-parse --short HEAD)"
  if running_is_current HEAD; then
    if NOW_TAG="$(g describe --tags --exact-match --match 'v*' HEAD 2>/dev/null)"; then NOW="$NOW_TAG ($SHORT)"
    else NOW="$(tr -cd '0-9.' <"$APP_DIR/VERSION" 2>/dev/null | cut -c1-20) pre-release ($SHORT)"; fi
  else
    NOW="$(running_label)"
  fi
  echo "=== $(date -u +%FT%TZ) the last update recorded no result; now running $NOW" >>"$LOG"
  psql_run -v message="The last update did not record its result, so whether it finished is not known. Now running $NOW: if that is not the version you meant to install, install it again." >/dev/null <<'SQL'
UPDATE core_updatestatus SET state = 'failed', state_changed_at = now(), message = :'message'
 WHERE id = 1 AND state = 'running';
SQL
  record_host_tasks
elif [ "$STATE" = "requested" ] && ! branch_allowed "$TRACK" "$(env_value ALLOW_BRANCH)"; then
  # Only main receives CI-tested, reviewed merges (D25, review R2-011). Another
  # branch installs from here only when .env names it in ALLOW_BRANCH. Since
  # 0.91.2 (D206) TRACK is always main or ALLOW_BRANCH, so this no longer
  # fires; kept as a guard should update_track ever change.
  echo "=== $(date -u +%FT%TZ) update refused: the checkout is on $BRANCH, not main" >>"$LOG"
  psql_run -v message="Not installed: the VM follows ${BRANCH:0:60}; updates install only from main (or ALLOW_BRANCH in .env)." >/dev/null <<'SQL'
UPDATE core_updatestatus SET state = 'failed', state_changed_at = now(), message = :'message'
 WHERE id = 1;
SQL
  record_host_tasks
elif [ "$STATE" = "requested" ] && [ "$TRACK" = "main" ] \
  && SOAK_MSG="$(soak_refusal)" && [ -n "$SOAK_MSG" ]; then
  # MASKCOPY-HOOK: releases test-first (D132). With releases.require_test_soak_hours
  # set, a release the test box has not reported running for that long is
  # not installed, even one tagged after the button was pressed.
  echo "=== $(date -u +%FT%TZ) update refused: not run on the test box long enough" >>"$LOG"
  psql_run -v message="$SOAK_MSG" >/dev/null <<'SQL'
UPDATE core_updatestatus SET state = 'failed', state_changed_at = now(), message = :'message'
 WHERE id = 1;
SQL
  record_host_tasks
elif [ "$STATE" = "requested" ] && claim_update; then
  UPDATED=1
  # For the result email's duration (D98); tolerant of an older database.
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET run_started_at = now() WHERE id = 1;
SQL
  {
    echo "=== $(date -u +%FT%TZ) update requested from System status (now, scheduled or automatic)"
  } >>"$LOG"
  # main installs the newest release tag; the ALLOW_BRANCH branch its tip (D90).
  UPDATE_ARGS=()
  INSTALL_COMMIT=""
  if [ "${TRACK:-$BRANCH}" = "main" ]; then
    # The release soak_refusal and the quiet time were checked for, and no
    # newer one the update's own fetch may bring.
    INSTALL_COMMIT="$(g rev-parse "$(update_target)^{commit}" 2>/dev/null | head -1)" || INSTALL_COMMIT=""
    if [[ "$INSTALL_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then UPDATE_ARGS=(--release-commit "$INSTALL_COMMIT"); else INSTALL_COMMIT=""; fi
  else
    UPDATE_ARGS=(--ref "${TRACK:-$BRANCH}")
  fi
  # Every path below sets RESULT; failed until the update says otherwise
  # (0.60.1: the 0.60.0 success branch lost its RESULT line, and set -u
  # stopped the agent before it recorded the result).
  RESULT=failed; MESSAGE="$(update_reason_message 1 "" "" "")"
  UPDATE_RC=0
  # Where this run's lines start in the log: its "REASON: <word>" line (0.80.0).
  LOG_START="$(stat -c %s "$LOG" 2>/dev/null || echo 0)"
  bash "$APP_DIR/infra/poc/update-portal.sh" "${UPDATE_ARGS[@]}" >>"$LOG" 2>&1 || UPDATE_RC=$?
  # The release this install went for: the one passed on, or the newest tag as
  # update-portal.sh's own fetch left it, read before the check below fetches
  # again (0.98.0 review BUG-006 / SEC-002: a tag made meanwhile is not marked
  # tried unseen).
  TRIED="$(g rev-parse --short "${INSTALL_COMMIT:-$(update_target)}^{commit}" 2>/dev/null | head -1 | tr -cd '0-9a-f' | cut -c1-40)" || TRIED=""
  UPDATE_REASON="$(tail -c +$(( ${LOG_START//[^0-9]/} + 1 )) "$LOG" 2>/dev/null \
    | grep -aoE '^REASON: [a-z-]{1,40}$' | tail -1 | cut -d' ' -f2 || true)"
  # Owner 2026-12-02: the version people know, with the commit beside it.
  SHORT="$(g rev-parse --short HEAD)"
  if TAG="$(g describe --tags --exact-match --match 'v*' HEAD 2>/dev/null)"; then WANT_LABEL="$TAG ($SHORT)"
  else WANT_LABEL="$(tr -cd '0-9.' <"$APP_DIR/VERSION" 2>/dev/null | cut -c1-20) pre-release ($SHORT)"; fi
  # Task #91: succeeded only when the running web container reports the
  # version the checkout is at (update-portal.sh waits for it and exits 3
  # when it never came; checked again here, so no path records success on
  # the checkout's word alone; a few seconds' grace for a web container
  # that is still answering its first request).
  if [ "$UPDATE_RC" -eq 0 ] && wait_running_current HEAD "${UPDATE_CONFIRM_SECONDS:-30}"; then
    RESULT=succeeded
    MESSAGE="Running $WANT_LABEL"
  else
    # 0.80.0: the reason update-portal.sh gave, in plain words (lib.sh
    # update_reason_message), instead of one message for every outcome.
    RESULT=failed
    MESSAGE="$(update_reason_message "$UPDATE_RC" "${UPDATE_REASON:-}" "$(running_label)" "$WANT_LABEL")"
    echo "=== $(date -u +%FT%TZ) update not installed (exit $UPDATE_RC, ${UPDATE_REASON:-no reason given}): running $(running_label)" >>"$LOG"
  fi
  # The database may still be starting after the update.
  for _ in 1 2 3 4 5 6; do "${COMPOSE[@]}" exec -T postgres pg_isready -q 2>/dev/null && break; sleep 5; done
  check
  # D-AUTOINSTALL (0.97.0 review BUG-001): the release this run really went for
  # is recorded as tried, so one that failed is not asked for again by itself.
  # Not one that waited for another update: nothing was tried, so its request
  # stands and is taken up again in the next run, and the mark made above goes back.
  if [ "$UPDATE_RC" -eq 16 ]; then RESULT=requested; TRIED="${TRIED_BEFORE:-}"; fi
  if [ -n "$TRIED" ] || [ "$RESULT" = requested ]; then
    psql_run -v tried="$TRIED" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET auto_install_commit = :'tried' WHERE id = 1;
SQL
  fi
  psql_run -v result="$RESULT" -v message="$MESSAGE" >/dev/null <<'SQL'
UPDATE core_updatestatus SET state = :'result', state_changed_at = now(), message = :'message'
 WHERE id = 1;
SQL
  # The incident timeline (D74). Tolerant of a database without the table.
  if [ "$RESULT" = succeeded ]; then TL_STATE=info; TL_TEXT="Update installed: $MESSAGE"
  else TL_STATE=problem; TL_TEXT="Update failed. $MESSAGE"; fi
  # Nothing to tell of one that only waits: it is tried again every minute.
  if [ "$RESULT" != requested ]; then
    psql_run -v state="$TL_STATE" -v text="${TL_TEXT:0:300}" >/dev/null 2>&1 <<'SQL' || true
INSERT INTO core_opsevent (at, kind, key, state, message, count)
VALUES (now(), 'updates', 'update', :'state', :'text', 0);
SQL
  fi
  # The requester and the sysadmins are emailed the result (D98).
  record_host_tasks
elif [ "$STATE" = "requested" ]; then
  # Canceled just before it was claimed: nothing was tried, so the mark goes back.
  psql_run -v tried="$TRIED_BEFORE" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET auto_install_commit = :'tried' WHERE id = 1;
SQL
elif [ "$DUE" = "t" ]; then
  check
  auto_install_request
  publish_offsite_points
fi

# An update or start cut off before the portal's containers were started: nothing else would
# start them, and the portal would stay down until someone came to the console (#728).
if [ "$UPDATED" -eq 0 ] && [ -n "$(left_unstarted)" ]; then
  echo "=== $(date -u +%FT%TZ) the portal was left stopped by a start that was cut off: starting it" >>"$LOG"
  # Before the worker starts and emails the update's result.
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET message = 'The last update was cut off, for example by a power failure. The server started the portal again by itself. Check the version shown here, and install the release again if it is not the one you meant.'
 WHERE id = 1 AND state = 'failed' AND message LIKE 'The last update did not record its result%';
SQL
  if bash "$APP_DIR/infra/poc/start-portal.sh" >>"$LOG" 2>&1; then
    TL_STATE=info; TL_TEXT="The portal was down after a start that was cut off. The server started it again by itself."
  else
    TL_STATE=problem; TL_TEXT="The portal was down after a start that was cut off, and starting it again failed. The server tries three times."
  fi
  echo "=== $(date -u +%FT%TZ) $TL_TEXT" >>"$LOG"
  psql_run -v state="$TL_STATE" -v text="$TL_TEXT" >/dev/null 2>&1 <<'SQL' || true
INSERT INTO core_opsevent (at, kind, key, state, message, count)
VALUES (now(), 'updates', 'update', :'state', :'text', 0);
SQL
  UPDATED=1  # server tasks wait for the next minute, as after an update
fi

# Server tasks (D36). Not in the same run as an update (which restarts the
# portal and can use most of the service's time limit): next minute instead.
# Before the migration that adds them, process_host_task does nothing. Never one
# found in a half-restored database: it may be an old request (#606).
if [ "$UPDATED" -eq 0 ] && ! half_restored; then
  process_host_task
fi
