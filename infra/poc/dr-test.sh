#!/usr/bin/env bash
# The disaster recovery test (decision D137). Run by the VM agent as the
# dr_test server task (infra/poc/host-tasks.sh), quarterly from the portal's
# schedule or on demand from Server tasks; never with anything from the
# database on its command line except the task id (a number).
#
#   dr-test.sh <task id>     the test; the result goes to the live portal
#   dr-test.sh --teardown    remove a throwaway copy an earlier test left
#
# What it does, in order (each step a named check in the result):
#   preflight    nothing else running (no backup, restore, drill or test),
#                the bucket's read-only key saved (pull_backup --read-only)
#   disk_space   room for the download, the restored database and files
#   download     the newest off-site backup, with the read-only key only
#   signature    the keyed checksum (backup_mac.py) and its signed manifest
#   database     restored into a throwaway copy: its own compose project
#                (hoa-dr-test), volumes and file store, no ports, never the
#                live portal, no key-encryption key, no off-site keys
#   migrations   migrate, then migrate --check
#   files        every file imported; a sample hash-checked (dr_verify)
#   row_counts   the key tables against the backup's manifest (dr_verify)
#   append_only  triggers and grants on every append-only table (dr_verify)
#   teardown     the copy and the download removed, whatever happened
# The restore time (download start to the copy checked) is measured against
# the 2-hour target. Output is plain progress lines: counts, table names and
# stamps only, never a key or personal data.
set -uo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run by the server agent (root)." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "$0")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
KEY_FILE="${HOA_BACKUP_KEY:-/root/hoa-backup.key}"
DR_PROJECT="hoa-dr-test"
DR_LOCK="${HOA_DR_LOCK:-/run/lock/hoa-dr-test.lock}"
DR_DOWNLOAD_ROOT="${HOA_DR_DOWNLOAD_ROOT:-/root}"
DR_TARGET_SECONDS=7200
# Room needed: the download (S), the decrypted dump in Postgres (up to 4 S),
# the restored files (S), plus 2 GB to spare for the live portal.
DR_SPACE_FACTOR="${HOA_DR_SPACE_FACTOR:-6}"
DR_SPARE_KB="${HOA_DR_SPARE_KB:-2097152}"
LIVE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
SCRATCH=(docker compose --project-name "$DR_PROJECT" --project-directory "$APP_DIR" -f docker-compose.yml)

dr_teardown() {
  "${SCRATCH[@]}" --profile local-store down -v --remove-orphans >/dev/null 2>&1 || true
  egress_firewall_refresh >/dev/null 2>&1 || true
  # Gone means no container and no volume of the project left. A Docker that does
  # not answer has not said so.
  local containers volumes
  containers="$(docker ps -aq --filter "label=com.docker.compose.project=$DR_PROJECT" 2>/dev/null)" || return 1
  volumes="$(docker volume ls -q --filter "label=com.docker.compose.project=$DR_PROJECT" 2>/dev/null)" || return 1
  [ -z "$containers" ] && [ -z "$volumes" ]
}

if [ "${1:-}" = "--teardown" ]; then
  # The agent tidies up after any test that failed, one refused by the lock
  # too: while another test holds it, the copy there is that test's.
  exec 9>"$DR_LOCK" || { echo "ERROR: the test's lock file could not be opened." >&2; exit 1; }
  flock -n 9 || { echo "Left alone: a disaster recovery test is running and removes its own copy."; exit 0; }
  if dr_teardown; then echo "Done: no disaster recovery test copy is left."; exit 0; fi
  echo "ERROR: the disaster recovery test copy could not be removed." >&2; exit 1
fi

TASK_ID="${1:-}"
[[ "$TASK_ID" =~ ^[0-9]{1,18}$ ]] || { echo "Usage: dr-test.sh <task id> | --teardown" >&2; exit 2; }
WORK="${HOA_TASK_WORK:-}"
[ -n "$WORK" ] && [ -d "$WORK" ] || { WORK="$(mktemp -d)"; chmod 700 "$WORK"; }
CHECKS="$WORK/dr-checks"; ( umask 077; : >"$CHECKS" )
OUTCOME="failed" FAILED_STEP="" REASON="" STAMP="" T0="" T1="" TORN="" DL="" LOCKED=0

# check <name> <ok 0|1> <words>: one line of the result (name|ok|words).
check() {
  local words
  words="$(printf '%s' "$3" | LC_ALL=C tr -cd '\40-\176' | tr '|' '/' | cut -c1-160)"
  printf '%s|%s|%s\n' "$1" "$2" "$words" >>"$CHECKS"
  if [ "$2" = 1 ]; then echo "    OK $1: $words"; else echo "    FAILED $1: $words"; fi
}

# stop <outcome> <step> <words>: record why and end (the EXIT trap tidies up).
stop() {
  OUTCOME="$1" FAILED_STEP="$2" REASON="$3"
  check "$2" 0 "$3"
  echo "Refusing: $3" >&2
  exit 3
}

result_json() {
  python3 -I - "$CHECKS" "$OUTCOME" "$FAILED_STEP" "$REASON" "$STAMP" "${T0:-}" "${T1:-}" "$TORN" <<'PY'
import json, sys
checks_file, outcome, step, reason, stamp, t0, t1, torn = sys.argv[1:9]
checks = {}
for line in open(checks_file, encoding="ascii", errors="replace"):
    parts = line.rstrip("\n").split("|", 2)
    if len(parts) == 3:
        name, ok, words = parts
        if name not in checks or ok == "0":
            checks[name] = {"ok": ok == "1", "detail": words}
out = {"outcome": outcome, "failed_step": step, "reason": reason, "stamp": stamp,
       "checks": checks, "torn_down": None if torn == "" else torn == "1"}
if t0.isdigit() and t1.isdigit():
    out["restore_seconds"] = int(t1) - int(t0)
print(json.dumps(out))
PY
}

finish() {
  local rc=$? recorded=1
  trap - EXIT
  set +e
  if [ "$LOCKED" -eq 0 ]; then
    : # refused before the lock was ours: the copy there is another test's
  elif echo "==> Removing the throwaway copy"; dr_teardown; then TORN=1; check teardown 1 "copy and its volumes removed"
  else TORN=0; check teardown 0 "the copy could not be removed: run the test again or dr-test.sh --teardown"
    if [ "$OUTCOME" = passed ]; then OUTCOME=failed FAILED_STEP=teardown REASON="The throwaway copy could not be removed."; fi
  fi
  if [ -n "$DL" ] && [ -d "$DL" ]; then rm -rf "$DL"; fi
  result_json | "${LIVE[@]}" exec -T web python manage.py record_dr_test --task "$TASK_ID" \
    || { recorded=0; echo "Warning: the result could not be recorded on the live portal." >&2; }
  rm -f "$CHECKS"
  # A test the portal has no result of is not a passed test there: the task says so too.
  if [ "$OUTCOME" = passed ] && [ "$recorded" -eq 0 ]; then
    echo "ERROR: backup $STAMP was restored and checked, but the portal did not take the result: run the test again." >&2
    exit 1
  fi
  if [ "$OUTCOME" = passed ]; then
    echo "Disaster recovery test passed: backup $STAMP restored in $(( T1 - T0 )) s (target $DR_TARGET_SECONDS s)."
    exit 0
  fi
  echo "ERROR: disaster recovery test ${OUTCOME}${FAILED_STEP:+ at $FAILED_STEP}: ${REASON:-see the output}" >&2
  [ "$rc" -ne 0 ] && exit "$rc"
  exit 1
}
trap finish EXIT
trap 'stop failed "${STEP:-preflight}" "The test was stopped (time limit or signal)."' TERM INT

STEP=preflight
echo "==> Checking nothing else is running"
exec 9>"$DR_LOCK" || stop refused preflight "The test's lock file could not be opened."
flock -n 9 || stop refused preflight "Another disaster recovery test is running."
LOCKED=1
if systemctl is-active --quiet hoa-backup.service 2>/dev/null; then
  stop refused preflight "A backup is running; the test starts again later."
fi
if pgrep -f 'infra/poc/(backup|restore-portal|restore-drill|reseed-demo)\.sh' >/dev/null 2>&1; then
  stop refused preflight "A backup, a restore or a restore drill is running; the test starts again later."
fi
dr_teardown >/dev/null 2>&1 || true   # a copy an earlier test left behind
NOW="$(date -u +%Y-%m-%dT%H%MZ)"
LISTED="$("${LIVE[@]}" run --rm -T --no-deps worker python manage.py pull_backup --read-only --list 2>/dev/null)" \
  || stop refused preflight "The off-site bucket could not be listed with the read-only key (is it saved on Keys and connections?)."
REMOTE="$(printf '%s\n' "$LISTED" | offsite_pick "$NOW")" \
  || stop failed download "No complete backup was found in the off-site bucket."
check preflight 1 "nothing else running; read-only key lists the bucket"

STEP=disk_space
# An unknown size is never taken for an empty backup: the download shares the
# live portal's disk.
SIZE_KB="$("${LIVE[@]}" run --rm -T --no-deps worker python manage.py pull_backup --read-only --size "$REMOTE" 2>/dev/null)" || SIZE_KB=""
SIZE_KB="$(printf '%s' "$SIZE_KB" | tr -d '[:space:]')"
[[ "$SIZE_KB" =~ ^[1-9][0-9]{0,11}$ ]] \
  || stop refused disk_space "The backup's size could not be read from the off-site bucket, so the disk space it needs is not known. Nothing was downloaded; run the test again."
NEED_KB=$(( SIZE_KB * DR_SPACE_FACTOR + DR_SPARE_KB ))
DOCKER_ROOT="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)"; [ -d "$DOCKER_ROOT" ] || DOCKER_ROOT=/var/lib/docker
FREE_KB="$(df -Pk "$DOCKER_ROOT" "$DR_DOWNLOAD_ROOT" 2>/dev/null | awk 'NR > 1 { print $4 }' | sort -n | head -1)"
[[ "$FREE_KB" =~ ^[0-9]+$ ]] || FREE_KB=0
if [ "$FREE_KB" -lt "$NEED_KB" ]; then
  stop refused disk_space "Not enough free disk for the test: it needs about $(( NEED_KB / 1048576 + 1 )) GB and the server has $(( FREE_KB / 1048576 )) GB free. Free some space or grow the disk, then run it again."
fi
check disk_space 1 "$(( FREE_KB / 1048576 )) GB free, about $(( NEED_KB / 1048576 + 1 )) GB needed"

STEP=download
T0="$(date +%s)"
echo "==> Downloading off-site backup $REMOTE with the read-only key"
DL="$(mktemp -d "$DR_DOWNLOAD_ROOT/hoa-dr-test.XXXXXX")"; chmod 700 "$DL"
for f in db.dump.enc files.tar.enc SHA256SUMS HMAC-SHA256 MANIFEST.json APP_VERSION; do
  if ! "${LIVE[@]}" run --rm -T --no-deps worker python manage.py pull_backup --read-only --name "$REMOTE-$f" >"$DL/$f" 2>/dev/null; then
    rm -f "$DL/$f"
    case "$f" in MANIFEST.json|APP_VERSION) ;; *) stop failed download "$f could not be fetched with the read-only key." ;; esac
  fi
done
check download 1 "backup $REMOTE, $(( SIZE_KB / 1024 )) MB"

STEP=signature
SIGNED="$(python3 -I "$APP_DIR/infra/poc/backup_mac.py" verify "$DL" "$KEY_FILE" 2>/dev/null)" \
  || stop failed signature "The backup fails its keyed checksum (or the backup key on this server is not the one it was made with)."
offsite_stamp_ok "$REMOTE" "$SIGNED" "$(date -u +%Y-%m-%dT%H%MZ)" >/dev/null 2>&1 \
  || stop failed signature "The backup's names and its signed stamp do not match."
STAMP="$SIGNED"
[ -s "$DL/MANIFEST.json" ] || stop failed signature "The backup has no row-count manifest (made before the disaster recovery test existed); the next nightly backup will have one."
check signature 1 "keyed checksum and signed manifest match"

STEP=database
env_value() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
DB_NAME="$(env_value HOA_DB_NAME)"; DB_NAME="${DB_NAME:-hoa}"
OWNER_USER="$(env_value HOA_OWNER_DB_USER)"
OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"
LIVE_ENDPOINT="$(env_value S3_ENDPOINT_URL)"; LIVE_ENDPOINT="${LIVE_ENDPOINT:-$DRILL_STORE_ENDPOINT}"
LIVE_BUCKET="$(env_value S3_BUCKET)"; LIVE_BUCKET="${LIVE_BUCKET:-hoa-private}"
decrypt() { openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$KEY_FILE"; }
# The copy's own file store and no outside keys, whatever .env says (shell
# variables win over .env in docker compose), as in restore-drill.sh.
export COMPOSE_PROFILES=local-store
export S3_ENDPOINT_URL="$DRILL_STORE_ENDPOINT" S3_BUCKET="$DRILL_STORE_BUCKET" S3_REGION=us-east-1
S3_ACCESS_KEY_ID="drtest$(openssl rand -hex 8)"; export S3_ACCESS_KEY_ID
S3_SECRET_ACCESS_KEY="$(openssl rand -hex 24)"; export S3_SECRET_ACCESS_KEY
S3_ADMIN_ACCESS_KEY_ID="drtestadm$(openssl rand -hex 8)"; export S3_ADMIN_ACCESS_KEY_ID
S3_ADMIN_SECRET_ACCESS_KEY="$(openssl rand -hex 24)"; export S3_ADMIN_SECRET_ACCESS_KEY
export BACKUP_S3_BUCKET="" BACKUP_S3_ENDPOINT_URL="" BACKUP_S3_ACCESS_KEY_ID="" BACKUP_S3_SECRET_ACCESS_KEY=""
export BACKUP_S3_READ_BUCKET="" BACKUP_S3_READ_ENDPOINT_URL="" BACKUP_S3_READ_ACCESS_KEY_ID="" BACKUP_S3_READ_SECRET_ACCESS_KEY=""
export FILE_STORE_FORCE_LOCAL=true CREDENTIALS_KEK="" CREDENTIALS_WEB_KEK=""
EFFECTIVE_ENDPOINT=""; EFFECTIVE_BUCKET=""
read -r EFFECTIVE_ENDPOINT EFFECTIVE_BUCKET < <("${SCRATCH[@]}" config --format json | python3 -I -c '
import json, sys
env = json.load(sys.stdin)["services"]["web"]["environment"]
print(env.get("S3_ENDPOINT_URL") or "-", env.get("S3_BUCKET") or "-")
') || true
scratch_store_ok "$EFFECTIVE_ENDPOINT" "$EFFECTIVE_BUCKET" "$LIVE_ENDPOINT" "$LIVE_BUCKET" >/dev/null 2>&1 \
  || stop failed database "The throwaway copy would not have its own file store; nothing was restored."
echo "==> Starting a throwaway database and file store ($DR_PROJECT)"
"${SCRATCH[@]}" up --no-start postgres seaweedfs >/dev/null 2>&1 || stop failed database "The throwaway copy could not be created."
egress_firewall_refresh >/dev/null 2>&1 || true
"${SCRATCH[@]}" up -d postgres seaweedfs >/dev/null 2>&1 || stop failed database "The throwaway copy could not be started."
for _ in $(seq 1 60); do
  "${SCRATCH[@]}" exec -T postgres pg_isready -q -h 127.0.0.1 2>/dev/null && break
  sleep 2
done
echo "==> Restoring the database into the copy"
decrypt <"$DL/db.dump.enc" | PGPASSWORD="$OWNER_PW" "${SCRATCH[@]}" exec -T -e PGPASSWORD postgres \
  pg_restore -h 127.0.0.1 -U "$OWNER_USER" -d "$DB_NAME" --no-owner --role="$OWNER_USER" --exit-on-error >/dev/null 2>&1 \
  || stop failed database "The database dump could not be restored into the copy."
check database 1 "restored into $DR_PROJECT"

STEP=migrations
"${SCRATCH[@]}" run --rm -T migrate >/dev/null 2>&1 || stop failed migrations "Migrations did not apply to the restored database."
"${SCRATCH[@]}" run --rm -T --no-deps web python manage.py migrate --check >/dev/null 2>&1 \
  || stop failed migrations "Migrations are still waiting after migrate."
check migrations 1 "applied, none left"

# Row counts now, before the file import: the import records its own audit
# event in the copy, which would push the audit table past the backup's count
# (owner's DR test, 2026-12-03). Nothing else writes to the copy before this.
COUNTS="$("${SCRATCH[@]}" run --rm -T --no-deps web python manage.py dr_verify --only row_counts <"$DL/MANIFEST.json" 2>/dev/null)" || true

STEP=files
"${SCRATCH[@]}" run --rm -T create-bucket >/dev/null 2>&1 || stop failed files "The copy's file store could not be prepared."
IN_ARCHIVE="$(decrypt <"$DL/files.tar.enc" | tar -tvf - 2>/dev/null | { grep -c '^-' || true; })"
IMPORT_OUT="$(decrypt <"$DL/files.tar.enc" | "${SCRATCH[@]}" run --rm -T --no-deps web python manage.py import_files --in - 2>/dev/null)"
IMPORTED="$(file_count Imported <<<"$IMPORT_OUT" 2>/dev/null)" || IMPORTED=""
[ -n "$IMPORTED" ] && [ "$IMPORTED" = "$IN_ARCHIVE" ] \
  || stop failed files "${IMPORTED:-0} of ${IN_ARCHIVE:-0} files in the backup were restored."
echo "    $IMPORTED of $IN_ARCHIVE files restored"

echo "==> Checking the copy against the backup's manifest"
VERIFY="$("${SCRATCH[@]}" run --rm -T --no-deps web python manage.py dr_verify --skip row_counts <"$DL/MANIFEST.json" 2>/dev/null)"
VRC=$?
T1="$(date +%s)"
# dr_verify prints {"name": {"ok": .., "detail": ..}}; each becomes a check line.
python3 -I - "$VERIFY" "$IMPORTED" "${COUNTS:-}" >>"$CHECKS" <<'PY' || true
import json, sys
data = {}
for raw in (sys.argv[3], sys.argv[1]):
    try:
        part = json.loads(raw.strip().splitlines()[-1])
    except (ValueError, IndexError):
        part = {}
    if isinstance(part, dict):
        data.update(part)
for name in ("files", "row_counts", "append_only", "migrations"):
    item = data.get(name) if isinstance(data, dict) else None
    if isinstance(item, dict):
        words = str(item.get("detail", ""))[:140].replace("|", "/")
        if name == "files":
            words = f"{sys.argv[2]} files restored; {words}"
        print(f"{name}|{1 if item.get('ok') is True else 0}|{words}")
PY
if [ "$VRC" -ne 0 ] || ! grep -q '^row_counts|1|' "$CHECKS" || ! grep -q '^files|1|' "$CHECKS" \
   || ! grep -q '^append_only|1|' "$CHECKS"; then
  STEP="$(grep -E '^(row_counts|files|append_only|migrations)\|0\|' "$CHECKS" | head -1 | cut -d'|' -f1)"
  OUTCOME=failed FAILED_STEP="${STEP:-row_counts}" REASON="The restored copy did not match the backup (see the checks)."
  echo "ERROR: $REASON" >&2
  exit 1
fi
SECONDS_TAKEN=$(( T1 - T0 ))
if [ "$SECONDS_TAKEN" -gt "$DR_TARGET_SECONDS" ]; then
  OUTCOME=failed FAILED_STEP=restore_time REASON="The restore took $(( SECONDS_TAKEN / 60 )) minutes, over the 2-hour target."
  check restore_time 0 "$(( SECONDS_TAKEN / 60 )) min, over the 2-hour target"
  echo "ERROR: $REASON" >&2
  exit 1
fi
check restore_time 1 "$(( SECONDS_TAKEN / 60 )) min $(( SECONDS_TAKEN % 60 )) s of the 2-hour target"
OUTCOME=passed
exit 0
