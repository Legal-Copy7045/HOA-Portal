# Server tasks (Admin -> Server tasks in the portal, decision D36). Sourced
# by portal-agent.sh, never run on its own. Needs APP_DIR, the COMPOSE array
# and psql_run (SQL on stdin, values as psql variables).
#
# The portal only inserts a core_hosttask row naming a kind. Here the kind is
# only ever compared in host_task_command's case statement, which is the one
# mapping from a request to a fixed script with fixed arguments; nothing else
# read from the database reaches a command line. Results go back through psql
# variables. core/tests/test_host_tasks_agent.py runs these functions with a
# fake docker, psql and scripts.
#
# One kind takes a value: reseed_demo (D53) needs the dataset name. It is read
# back through a psql variable, must be lower-case letters and _ only, and
# must be one the portal's own seed_demo lists; then it is passed as one
# quoted argument to the fixed script, never inside a shell string.
#
# restore_backup (D98) needs the backup point: read back the same way, it
# must be local:<stamp> or offsite:<stamp> (backup.sh's YYYY-MM-DDTHHMMZ)
# naming a backup that really exists here (a folder under the backup root,
# not a link, or a complete set in the off-site bucket); then the fixed
# script gets "--local <stamp>" or "--offsite <stamp>", never a path. The
# restored database holds the backup's task history, so this task's own row
# is written back into it afterwards (host_task_finish_restore).
#
# install_preview (D198) needs the preview tag the portal copied from the
# agent's own check: read back the same way, it must be preview/<version>-<n>
# (lib.sh preview_tag_ok), and this server must not be on the production
# stage (.env DEPLOYMENT_STAGE; refused here as well as in the portal and in
# update-portal.sh, which also checks the tag is on GitHub and on an
# integration branch there). The fixed script gets "--preview-tag <tag>".

HOST_TASK_LOG="${HOST_TASK_LOG:-/var/log/hoa-portal-tasks.log}"
HOST_BACKUP_ROOT="${HOA_BACKUP_DIR:-/var/backups/hoa-portal}"
# D136: the agent's own key for secrets sealed to it in the browser (root
# only; server_secrets.py keygen), and the root-only folder a task's opened
# input and output live in while it runs (shredded afterwards).
HOST_AGENT_KEY="${HOA_AGENT_KEY:-/var/lib/hoa-portal/agent-key.pem}"
# Its public half, also written to a folder of its own that only the worker
# sees (read-only, docker-compose.tunnel.yml): the worker seals the Ubuntu Pro
# token only when that file agrees with the key in the database (EXP-001).
# One fixed folder, the same in docker-compose.tunnel.yml's mount,
# harden-host.sh and start-portal.sh (EXP-003, 0.63.0 review; never derived
# from HOA_AGENT_KEY; HOA_AGENT_PUB_DIR is for the tests' harness only).
HOST_AGENT_PUB_DIR="${HOA_AGENT_PUB_DIR:-/var/lib/hoa-portal/agent-pub}"
HOST_TASK_WORK_ROOT="${HOA_TASK_WORK_ROOT:-/var/lib/hoa-portal/task-work}"
HOST_PYTHON="${HOA_HOST_PYTHON:-python3}"
HOST_BACKUP_KEY="${HOA_BACKUP_KEY:-/root/hoa-backup.key}"
# The update agent's own log (portal-agent.sh's LOG), read by update_log only.
HOST_UPDATE_LOG="${HOA_UPDATE_LOG:-/var/log/hoa-portal-update.log}"

# host_task_command <kind>: set TASK_CMD (array) and TASK_MINUTES (time
# limit) for a known kind; fail for anything else.
host_task_command() {
  TASK_CMD=()
  TASK_MINUTES=0
  TASK_GRACE_MINUTES=0  # after the limit, for a task that then puts things back
  TASK_NEEDS_DATASET=0
  TASK_NEEDS_BACKUP=0
  # D136: 1 = a board member's approval must be on record; sealed input
  # 1 = required, 2 = optional (given on stdin, opened here); 1 = the row's
  # payload (ciphertext) goes to the task's work folder; 1 = the task id is
  # the last argument (a number); 1 = the task leaves an encrypted kit.
  TASK_NEEDS_APPROVAL=0
  TASK_SEALED=0
  TASK_PAYLOAD=0
  TASK_PASS_ID=0
  TASK_KIT=0
  # D137: 1 = after a failure, remove a throwaway copy the task may have left.
  TASK_TEARDOWN=0
  # 0.51.1: 1 = refused while a backup, restore, drill or test already runs
  # on the server (the nightly timer or one started by hand): host_task_server_busy.
  TASK_IDLE=0
  # 0.52.1 (EXP-002): 1 = only on a new server, still in initial setup mode
  # (host_task_server_is_new); the portal refuses it too.
  TASK_NEW_SERVER=0
  TASK_NEW_DATABASE=0  # 1: the task loads another database over the one its own row is in
  # 0.80.0: 1 = the output is the result itself (update_log: up to 200 lines
  # of 300 characters, already cleaned by the task), not the last 40 lines.
  TASK_FULL_OUTPUT=0
  # D198: 1 = the row's preview tag is checked and passed (install_preview).
  TASK_NEEDS_PREVIEW=0
  local secrets="$APP_DIR/infra/poc/server-secrets.sh" files="$APP_DIR/infra/poc/file-store-move.sh"
  case "$1" in
    backup)
      # The nightly path itself (off-site copy and manifest included), from the
      # schedule or Back up now; never alongside another backup or a restore.
      TASK_MINUTES=20; TASK_IDLE=1; TASK_CMD=(bash "$APP_DIR/infra/poc/backup.sh") ;;
    prune_backups)
      TASK_MINUTES=10; TASK_CMD=(bash "$APP_DIR/infra/poc/prune-backups.sh") ;;
    restore_drill)
      TASK_MINUTES=25; TASK_CMD=(bash "$APP_DIR/infra/poc/restore-drill.sh") ;;
    restore_drill_offsite)
      TASK_MINUTES=25; TASK_CMD=(bash "$APP_DIR/infra/poc/restore-drill.sh" --from-offsite) ;;
    # 0.88.0: a new record chain run after a known schema change (Server
    # tasks -> Start a new records integrity run; a board member approves
    # per the Approval rules page). A fixed command; the reason stays in the portal.
    restart_record_chain)
      TASK_MINUTES=15; TASK_NEEDS_APPROVAL=1
      TASK_CMD=("${COMPOSE[@]}" exec -T worker python manage.py start_record_chain --reason restart) ;;
    offsite_lock_check)
      TASK_MINUTES=5; TASK_CMD=(env COMPOSE_PROGRESS=quiet "${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py check_offsite_lock) ;;
    harden_host)
      # The Ubuntu Pro token saved in the portal, when there is one, comes
      # sealed (D136) and reaches harden-host.sh through a root-only file.
      TASK_MINUTES=25; TASK_SEALED=2; TASK_CMD=(bash "$APP_DIR/infra/poc/harden-host.sh") ;;
    health_check)
      TASK_MINUTES=5; TASK_CMD=("${COMPOSE[@]}" exec -T web python manage.py health_check --alert) ;;
    reseed_demo)
      TASK_MINUTES=25; TASK_NEEDS_DATASET=1; TASK_CMD=(bash "$APP_DIR/infra/poc/reseed-demo.sh") ;;
    restart_app)
      # Up to 20 minutes for the jobs that are running (lib.sh drain_worker).
      TASK_MINUTES=28; TASK_CMD=(bash "$APP_DIR/infra/poc/restart-portal.sh") ;;
    restore_backup)
      TASK_MINUTES=30; TASK_GRACE_MINUTES=25; TASK_NEEDS_BACKUP=1; TASK_CMD=(bash "$APP_DIR/infra/poc/restore-portal.sh") ;;
    # Server set-up from the browser (D136): fixed scripts, fixed actions. A
    # move stopped by its 50-minute limit (the agent's service allows 75) is
    # simply asked for again: files already copied and checked are kept. The limits of what
    # restarts the portal hold the 20 minutes running jobs may take (D-JOB-TIMES).
    rotate_secret_key)
      TASK_MINUTES=32; TASK_NEEDS_APPROVAL=1; TASK_CMD=(bash "$secrets" rotate-secret-key) ;;
    rotate_db_password)
      TASK_MINUTES=32; TASK_NEEDS_APPROVAL=1; TASK_CMD=(bash "$secrets" rotate-db-password) ;;
    rotate_kek)
      TASK_MINUTES=32; TASK_NEEDS_APPROVAL=1; TASK_CMD=(bash "$secrets" rotate-kek) ;;
    replace_tunnel_token)
      TASK_MINUTES=6; TASK_NEEDS_APPROVAL=1; TASK_SEALED=1
      TASK_CMD=(bash "$secrets" replace-tunnel-token) ;;
    restore_secret_key)
      TASK_MINUTES=32; TASK_NEEDS_APPROVAL=1; TASK_SEALED=2
      TASK_CMD=(bash "$secrets" restore-secret-key) ;;
    tunnel_orphans)
      TASK_MINUTES=5; TASK_CMD=(bash "$secrets" tunnel-orphans) ;;
    files_to_r2)
      TASK_MINUTES=50; TASK_PASS_ID=1; TASK_CMD=(bash "$files" to-r2) ;;
    files_to_local)
      TASK_MINUTES=50; TASK_PASS_ID=1; TASK_CMD=(bash "$files" to-local) ;;
    files_remove_local)
      TASK_MINUTES=28; TASK_NEEDS_APPROVAL=1; TASK_PASS_ID=1; TASK_CMD=(bash "$files" remove-local) ;;
    repair_agent)
      TASK_MINUTES=5; TASK_CMD=(bash "$APP_DIR/infra/poc/agent-watchdog.sh" --repair) ;;
    # 0.88.0: Free disk space. Removes only rebuildable Docker leftovers of
    # earlier updates (free-disk.sh says exactly what); never volumes.
    free_disk)
      TASK_MINUTES=15; TASK_CMD=(bash "$APP_DIR/infra/poc/free-disk.sh") ;;
    repair_health_timer)
      TASK_MINUTES=5; TASK_CMD=(bash "$APP_DIR/infra/poc/health-timer.sh") ;;
    test_alert)
      TASK_MINUTES=3; TASK_CMD=(bash "$APP_DIR/infra/poc/test-alert.sh") ;;
    # 0.80.0: Show the last update log. Read-only: the latest update run from
    # the agent's own log, cleaned on the server (update_log.py) before it is
    # stored; a fixed path, nothing from the database.
    update_log)
      TASK_MINUTES=2; TASK_FULL_OUTPUT=1
      TASK_CMD=("$HOST_PYTHON" -I "$APP_DIR/infra/poc/update_log.py" "$HOST_UPDATE_LOG") ;;
    livepatch_on)
      TASK_MINUTES=10; TASK_SEALED=1; TASK_CMD=(bash "$secrets" livepatch-on) ;;
    livepatch_off)
      TASK_MINUTES=5; TASK_NEEDS_APPROVAL=1; TASK_CMD=(bash "$secrets" livepatch-off) ;;
    reboot_server)
      TASK_MINUTES=5; TASK_PASS_ID=1; TASK_CMD=(bash "$APP_DIR/infra/poc/reboot-server.sh") ;;
    recovery_kit)
      TASK_MINUTES=5; TASK_NEEDS_APPROVAL=1; TASK_SEALED=1; TASK_KIT=1
      TASK_CMD=(bash "$secrets" recovery-kit) ;;
    restore_kit)
      TASK_MINUTES=15; TASK_NEEDS_APPROVAL=1; TASK_SEALED=1; TASK_PAYLOAD=1; TASK_NEW_SERVER=1
      TASK_CMD=(bash "$secrets" restore-kit) ;;
    # D137: the disaster recovery test (quarterly, or on demand). Within the
    # agent's 30-minute limit; the throwaway copy is removed whatever happens.
    dr_test)
      TASK_MINUTES=28; TASK_PASS_ID=1; TASK_TEARDOWN=1; TASK_CMD=(bash "$APP_DIR/infra/poc/dr-test.sh") ;;
    # The test box (D132): fixed scripts, no arguments. send_test_copy runs
    # only once a board member who did not ask approved it (D136 approvals).
    send_test_copy)
      TASK_MINUTES=28; TASK_NEEDS_APPROVAL=1; TASK_CMD=(bash "$APP_DIR/infra/poc/send-test-copy.sh") ;;
    refresh_test_copy)
      TASK_MINUTES=28; TASK_NEW_DATABASE=1; TASK_CMD=(bash "$APP_DIR/infra/poc/refresh-test-copy.sh") ;;
    # D178: the one-way switch of a POC install to the production stage. A
    # fixed script, no arguments; it changes only its own .env keys and puts
    # them back when the portal does not come up healthy.
    make_production)
      TASK_MINUTES=32; TASK_IDLE=1; TASK_CMD=(bash "$APP_DIR/infra/poc/make-production.sh") ;;
    # D198: a preview of the next release on a test system (never the
    # production stage). The update script with a checked tag; within the
    # agent's 75-minute limit, never alongside a backup or a restore.
    install_preview)
      # Aikido #22: the agent checks the approval decision too (the portal
      # always writes one, alone=True when no second person is needed).
      TASK_MINUTES=50; TASK_IDLE=1; TASK_NEEDS_PREVIEW=1; TASK_NEEDS_APPROVAL=1
      TASK_CMD=(bash "$APP_DIR/infra/poc/update-portal.sh") ;;
    *)
      return 1 ;;
  esac
}

# host_task_server_busy: print why the server is busy and succeed when a
# backup (the nightly timer's service), a restore, a restore drill, a demo
# reseed or a disaster recovery test is running (the same check dr-test.sh
# makes before it starts); fail when nothing is. The words are shown in the
# portal, so they name no script.
host_task_server_busy() {
  if systemctl is-active --quiet hoa-backup.service 2>/dev/null; then
    echo "a backup is already running on the server"
    return 0
  fi
  if pgrep -f 'infra/poc/(backup|restore-portal|restore-drill|reseed-demo|dr-test)\.sh' >/dev/null 2>&1; then
    echo "a backup, a restore, a restore drill or a disaster recovery test is already running on the server"
    return 0
  fi
  return 1
}

# host_task_server_is_new: succeed only while the portal is in initial setup
# mode (D112: the newest setup-mode record started it, on a fresh install, or
# entered it again on the test server). A server whose setup is complete, was
# ended early, or has no record (set up before setup mode existed) is not
# new, and a recovery kit must never replace its backup key, CREDENTIALS_KEK
# or off-site endpoint (EXP-002). The same rule as core.recovery_kit.
host_task_server_is_new() {
  local mode
  mode="$(psql_run <<'SQL'
SELECT kind FROM core_setupmodeevent ORDER BY at DESC, id DESC LIMIT 1;
SQL
)" || return 1
  [ "$mode" = started ] || [ "$mode" = reentered ]
}

# host_task_dataset <id>: set TASK_DATASET to the task's dataset if it is a
# plain name ([a-z_], 1-40 characters) that the portal's seed_demo lists;
# fail otherwise. TASK_ATTACH is 1 only when the column is exactly true.
# The id is a number (checked by the caller).
host_task_dataset() {
  local row value attach names
  TASK_DATASET=""
  TASK_ATTACH=0
  row="$(psql_run -v id="$1" <<'SQL'
SELECT dataset, attach_requester FROM core_hosttask WHERE id = :'id'::bigint;
SQL
)" || return 1
  IFS='|' read -r value attach <<<"$row"
  [[ "$value" =~ ^[a-z_]{1,40}$ ]] || return 1
  names="$("${COMPOSE[@]}" exec -T web python manage.py seed_demo --list-datasets 2>/dev/null)" \
    || return 1
  grep -Fxq -- "$value" <<<"$names" || return 1
  TASK_DATASET="$value"
  [ "$attach" = "t" ] && TASK_ATTACH=1
  return 0
}

# host_task_preview <id>: set TASK_PREVIEW_TAG to the task's preview tag when
# this server may take a preview (its one DEPLOYMENT_STAGE line says exactly
# "poc", lib.sh env_stage, security review E-5) and the tag has the
# preview/<version>-<n> shape (and TASK_PREVIEW_COMMIT to its 40-hex
# commit); fail otherwise.
host_task_preview() {
  local row value commit stage
  TASK_PREVIEW_TAG=""; TASK_PREVIEW_COMMIT=""
  stage="$(env_stage "$APP_DIR/.env")"
  preview_allowed "$stage" || return 1
  row="$(psql_run -v id="$1" <<'SQL'
SELECT preview_tag, preview_commit FROM core_hosttask WHERE id = :'id'::bigint;
SQL
)" || return 1
  IFS='|' read -r value commit <<<"$row"
  preview_tag_ok "$value" || return 1
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || return 1
  TASK_PREVIEW_TAG="$value"; TASK_PREVIEW_COMMIT="$commit"
}

# host_task_approved <id>: a board member's approval of this task is on
# record (D136): by someone other than the requester, or recorded as taken
# alone (setup mode, or nobody else could approve). The portal checks this
# too; this is the second guard.
host_task_approved() {
  local n
  n="$(psql_run -v id="$1" <<'SQL'
SELECT count(*) FROM core_hosttaskdecision d JOIN core_hosttask t ON t.id = d.task_id
 WHERE d.task_id = :'id'::bigint AND d.decision = 'approve'
   AND (d.alone OR d.by_id IS DISTINCT FROM t.requested_by_id);
SQL
)" || return 1
  [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ]
}

# host_task_take <id> <column> <file>: read the row's sealed_input or
# payload into <file> (mode 600) and clear the column in the same statement,
# so the database never holds it once the agent has it.
host_task_take() {
  local id="$1" column="$2" file="$3"
  case "$column" in sealed_input|payload) ;; *) return 2 ;; esac
  ( umask 077; : >"$file" )
  if [ "$column" = sealed_input ]; then
    psql_run -v id="$id" >"$file" <<'SQL' || return 1
WITH old AS (SELECT id, sealed_input FROM core_hosttask WHERE id = :'id'::bigint FOR UPDATE)
UPDATE core_hosttask t SET sealed_input = '' FROM old WHERE t.id = old.id
RETURNING old.sealed_input;
SQL
  else
    psql_run -v id="$id" >"$file" <<'SQL' || return 1
WITH old AS (SELECT id, payload FROM core_hosttask WHERE id = :'id'::bigint FOR UPDATE)
UPDATE core_hosttask t SET payload = '' FROM old WHERE t.id = old.id
RETURNING old.payload;
SQL
  fi
}

# host_task_open_sealed <sealed file> <plain file>: open what web sealed to
# this agent's key (server_secrets.py open); the plaintext only in the file.
host_task_open_sealed() {
  local sealed="$1" plain="$2"
  ( umask 077; : >"$plain" )
  [ -s "$sealed" ] || return 0
  local line
  IFS= read -r line <"$sealed" || true
  [ -n "$line" ] || return 0   # nothing was typed (an optional input)
  # "v1:" and base64 only, 100 to 8000 characters (a plain check: a bounded
  # repetition this long is slow in grep).
  [[ "$line" == v1:* ]] && [ "${#line}" -ge 103 ] && [ "${#line}" -le 8003 ] || return 1
  [[ "${line:3}" =~ ^[A-Za-z0-9+/=]+$ ]] || return 1
  "$HOST_PYTHON" -I "$APP_DIR/infra/poc/server_secrets.py" open "$HOST_AGENT_KEY" \
    <"$sealed" >"$plain" 2>/dev/null
}

# host_task_store_kit <id> <kit file>: the encrypted recovery kit back into
# the row (ciphertext only, armored ASCII; checked here), for one download.
# The kit goes to psql on stdin (COPY ... FROM STDIN), never as a -v value:
# a value there is on the command line of docker compose and psql (EXP-003).
# Its characters (checked) hold no backslash or tab, so COPY's text format
# takes each line as it is.
host_task_store_kit() {
  local id="$1" file="$2" kit
  [ -s "$file" ] || return 1
  kit="$(head -c 30000 "$file")"
  [[ "$kit" =~ ^OAK-CREEK-RECOVERY-KIT\ v1$'\n' ]] || return 1
  [[ "$kit" =~ ^[A-Za-z0-9+/=:.\ $'\n'-]+$ ]] || return 1
  {
    printf '%s\n' "CREATE TEMP TABLE kit_in (n serial, t text);" "COPY kit_in (t) FROM STDIN;"
    printf '%s\n' "$kit"
    printf '%s\n' '\.' \
      "UPDATE core_hosttask SET payload = (SELECT string_agg(t, E'\\n' ORDER BY n) FROM kit_in) WHERE id = :'id'::bigint;"
  } | psql_run -v id="$id" >/dev/null
}

# rotate_agent_key: a new key for sealed input (EXP-004), once a sealed task
# has run (the marker) and no other request still holds input sealed to the
# old key (a request waiting for its approval or its token keeps it until it
# is decided; only open requests count, never a finished or refused row). Made beside the old key and moved over it; publish_agent_key
# publishes the new public half. A task the worker is still sealing (state
# 'sealing', its input not yet written) also holds it up (BUG-003, 0.63.0
# review): the worker may be reading the key file. Input sealed in the moment between the
# check and the move cannot be opened and is refused ("ask again"): it fails
# closed. The key file is never in a host backup (backup.sh copies only the
# database and the uploaded files).
rotate_agent_key() {
  local waiting
  [ -f "$HOST_AGENT_KEY.rotate" ] || return 0
  waiting="$(psql_run 2>/dev/null <<'SQL'
SELECT count(*) FROM core_hosttask WHERE sealed_input <> ''
   AND state IN ('approval', 'scheduled', 'input', 'requested', 'running')
    OR state = 'sealing';
SQL
)" || return 0
  [ "$waiting" = 0 ] || return 0
  ( umask 077; rm -f "$HOST_AGENT_KEY.new" )
  "$HOST_PYTHON" -I "$APP_DIR/infra/poc/server_secrets.py" keygen "$HOST_AGENT_KEY.new" >/dev/null 2>&1 \
    || { rm -f "$HOST_AGENT_KEY.new"; return 0; }
  chmod 600 "$HOST_AGENT_KEY.new"
  mv -f "$HOST_AGENT_KEY.new" "$HOST_AGENT_KEY"
  rm -f "$HOST_AGENT_KEY.rotate"
}

# write_agent_public_file <pem>: the public key into the worker's read-only
# folder (root's, 0755; the file 0644), written beside it and renamed over it
# so the worker never reads half a key; unchanged, it is left alone.
write_agent_public_file() {
  local file="$HOST_AGENT_PUB_DIR/agent-key.pub" tmp
  mkdir -p "$HOST_AGENT_PUB_DIR" || return 0
  chmod 755 "$HOST_AGENT_PUB_DIR" || return 0
  if [ -f "$file" ] && [ ! -L "$file" ] && [ "$(cat "$file")" = "$1" ]; then
    return 0
  fi
  tmp="$(mktemp "$HOST_AGENT_PUB_DIR/.agent-key.XXXXXX")" || return 0
  if printf '%s\n' "$1" >"$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$file"; then
    return 0
  fi
  rm -f "$tmp"
}

# publish_agent_key: make the agent's key (needs python3-cryptography, from
# harden-host.sh), replace it after a sealed task (rotate_agent_key), and
# publish its public half each minute (D136), with the id of the backup key
# in use (never the key) for the approver of a recovery kit restore (EXP-002).
publish_agent_key() {
  local pem
  "$HOST_PYTHON" -I -c 'import cryptography' >/dev/null 2>&1 || return 0
  mkdir -p "$(dirname "$HOST_AGENT_KEY")"
  if [ ! -s "$HOST_AGENT_KEY" ]; then
    "$HOST_PYTHON" -I "$APP_DIR/infra/poc/server_secrets.py" keygen "$HOST_AGENT_KEY" >/dev/null 2>&1 \
      || return 0
    rm -f "$HOST_AGENT_KEY.rotate"
  fi
  rotate_agent_key
  chmod 600 "$HOST_AGENT_KEY"
  pem="$("$HOST_PYTHON" -I "$APP_DIR/infra/poc/server_secrets.py" pubkey "$HOST_AGENT_KEY" 2>/dev/null)" \
    || return 0
  [[ "$pem" =~ ^-----BEGIN\ PUBLIC\ KEY----- ]] || return 0
  # The file first, then the database: the worker refuses while they differ.
  write_agent_public_file "$pem"
  psql_run -v pem="$pem" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET agent_public_key = :'pem' WHERE id = 1;
SQL
  local bid=""
  if [ -s "$HOST_BACKUP_KEY" ]; then
    bid="$("$HOST_PYTHON" -I "$APP_DIR/infra/poc/server_secrets.py" key-id "$HOST_BACKUP_KEY" 2>/dev/null \
      | tr -cd '0-9a-f' | cut -c1-16)" || bid=""
  fi
  psql_run -v bid="$bid" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET host_security = host_security || jsonb_build_object('backup_key_id', :'bid')
 WHERE id = 1;
SQL
}

# host_backup_stamp_ok <stamp>: backup.sh's folder name, nothing else.
host_backup_stamp_ok() {
  [[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$ ]]
}

# host_local_backup_ok <stamp>: a complete backup folder under the backup
# root (a real folder, not a link).
host_local_backup_ok() {
  local dir="$HOST_BACKUP_ROOT/$1"
  host_backup_stamp_ok "$1" || return 1
  [ -d "$dir" ] && [ ! -L "$dir" ] && [ -f "$dir/db.dump.enc" ] && [ -f "$dir/files.tar.enc" ] \
    && [ -f "$dir/HMAC-SHA256" ]
}

# host_task_backup <id>: set TASK_BACKUP_WHERE (local|offsite),
# TASK_BACKUP_STAMP and the row's requester, requested and started times
# (for writing the row back after a restore) if the task's backup point is
# well formed and names a backup that exists; fail otherwise.
host_task_backup() {
  local row value by at started where stamp
  TASK_BACKUP=""; TASK_BACKUP_WHERE=""; TASK_BACKUP_STAMP=""; TASK_BY=""; TASK_AT=""; TASK_STARTED=""
  row="$(psql_run -v id="$1" <<'SQL'
SELECT backup, coalesce(requested_by_id::text, requested_by_user_id::text, ''), requested_at, coalesce(started_at::text, '')
  FROM core_hosttask WHERE id = :'id'::bigint;
SQL
)" || return 1
  IFS='|' read -r value by at started <<<"$row"
  [[ "$value" =~ ^(local|offsite):([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z)$ ]] || return 1
  where="${BASH_REMATCH[1]}"; stamp="${BASH_REMATCH[2]}"
  [[ "$by" =~ ^[0-9]{0,18}$ ]] || return 1
  [[ "$at" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[\ T][0-9:.+-]{5,30}$ ]] || return 1
  [[ "$started" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2}[\ T][0-9:.+-]{5,30})?$ ]] || return 1
  if [ "$where" = local ]; then
    host_local_backup_ok "$stamp" || return 1
  else
    "${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py pull_backup --list 2>/dev/null \
      | LC_ALL=C tr -cd '0-9TZ\n-' | grep -Fxq -- "$stamp" || return 1
  fi
  TASK_BACKUP="$value"; TASK_BACKUP_WHERE="$where"; TASK_BACKUP_STAMP="$stamp"
  TASK_BY="$by"; TASK_AT="$at"; TASK_STARTED="$started"
  return 0
}

# host_task_asked <id>: TASK_AT and TASK_STARTED of a task whose own row is about to be
# replaced with the database it is in (refresh_test_copy).
host_task_asked() {
  local row at started
  TASK_BACKUP=""; TASK_BY=""; TASK_AT=""; TASK_STARTED=""
  row="$(psql_run -v id="$1" <<'SQL'
SELECT requested_at, coalesce(started_at::text, '') FROM core_hosttask WHERE id = :'id'::bigint;
SQL
)" || return 1
  IFS='|' read -r at started <<<"$row"
  [[ "$at" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[\ T][0-9:.+-]{5,30}$ ]] || return 1
  [[ "$started" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2}[\ T][0-9:.+-]{5,30})?$ ]] || return 1
  TASK_AT="$at"; TASK_STARTED="$started"
}

# host_backup_points_json: the local backup points as JSON for the restore
# page (D98): stamp, size in KB, the release label, whether it is a kept
# safety backup. Every value is checked or reduced to safe characters here,
# so the JSON needs no escaping.
host_backup_points_json() {
  local dir stamp kb version kept out="" sep=""
  if [ -d "$HOST_BACKUP_ROOT" ]; then
    for dir in "$HOST_BACKUP_ROOT"/*/; do
      dir="${dir%/}"
      stamp="${dir##*/}"
      host_local_backup_ok "$stamp" || continue
      kb="$(du -sk "$dir" 2>/dev/null | awk '{ print $1 }')" || kb=0
      kb="${kb//[^0-9]/}"
      version="$(head -c 64 "$dir/APP_VERSION" 2>/dev/null | LC_ALL=C tr -cd 'a-z0-9.-' | cut -c1-48)" || version=""
      kept=false
      [ -f "$dir/KEEP" ] && kept=true
      out+="$sep{\"stamp\":\"$stamp\",\"size_kb\":${kb:-0},\"version\":\"$version\",\"kept\":$kept}"
      sep=","
    done
  fi
  printf '[%s]\n' "$out"
}

# publish_backup_points: the local list every minute (cheap: a folder
# listing); tolerant of a database without the column yet.
publish_backup_points() {
  psql_run -v points="$(host_backup_points_json)" >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus
   SET backup_points = coalesce(backup_points, '{}'::jsonb)
                       || jsonb_build_object('local', :'points'::jsonb, 'at', now())
 WHERE id = 1;
SQL
}

# publish_offsite_points: the off-site list (a bucket listing, so every 15
# minutes and after each task, not every minute). In a container of its own: inside the
# worker it took a third of that one's memory each time (D-OFFSITE-OWN-MEMORY).
publish_offsite_points() {
  "${COMPOSE[@]}" run --rm -T --no-deps worker python manage.py backup_inventory --offsite >/dev/null 2>&1 || true
}

# host_task_clean [width]: printable ASCII only (no control or escape
# characters), lines cut to 200 characters (or <width>), anything shaped like
# NAME_PASSWORD=value hidden. The scripts keep keys off their output already;
# this is a second guard.
host_task_clean() {
  LC_ALL=C tr -cd '\11\12\40-\176' \
    | LC_ALL=C sed -E 's/((PASSWORD|SECRET|TOKEN|_KEY)[A-Za-z0-9_]*[ ]*[=:][ ]*)[^ ]+/\1[hidden]/Ig' \
    | cut -c1-"${1:-200}"
}

# host_task_summary <kind> <exit code> <output file>: one short line.
host_task_summary() {
  local kind="$1" rc="$2" out="$3" stamp size where
  if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    local back=""
    if [ "${TASK_GRACE_MINUTES:-0}" -gt 0 ]; then  # a restore: did the safety backup go back (D98)?
      back="$(grep -E '^(NOT )?[Pp]ut back:' "$out" | tail -1 | host_task_clean || true)"
      if [ -z "$back" ] && grep -q '^==> Stopping the portal' "$out"; then
        back="The safety backup may not be back: restore it by hand (see the runbook)."
      fi
    fi
    echo "Stopped: it took longer than $TASK_MINUTES minutes.${back:+ $back}" | cut -c1-480
    return 0
  fi
  {
    case "$kind:$rc" in
      backup:0)
        stamp="$(sed -n 's|^Backup done: .*/||p' "$out" | tail -1)"
        size="$(sed -n 's|^ *size: ||p' "$out" | tail -1)"
        if grep -q '^==> Copying off-site' "$out"; then where="copied off-site"; else where="local copy only"; fi
        echo "Backup ${stamp:-made}, ${size:-size unknown}, $where" ;;
      prune_backups:0)
        echo "$(grep '^Server:' "$out" | tail -1) $(grep '^Off-site:' "$out" | tail -1)" ;;
      health_check:*)
        echo "$(grep -c '^OK ' "$out") checks OK, $(grep -c '^FAIL' "$out") failing" ;;
      free_disk:0)
        grep '^Freed ' "$out" | tail -1 ;;
      install_preview:0)
        grep -E '^(Done|Nothing to do|Only documentation)' "$out" | tail -1 ;;
      update_log:0)
        echo "The last update's log: $(grep -c '' "$out") lines (shown on Show the last update log)." ;;
      restore_backup:[1-9]*)
        # The real error, then whether the safety backup went back (D98).
        echo "Failed (exit $rc): $(host_task_error_line "$out" | cut -c1-250) $(grep -E '^(NOT )?[Pp]ut back:' "$out" | tail -1 || true)" ;;
      *:0)
        grep -v '^[[:space:]]*$' "$out" | tail -1 ;;
      *)
        echo "Failed (exit $rc): $(host_task_error_line "$out")" ;;
    esac
  } | host_task_clean | head -1 | cut -c1-480 || true
}

# host_task_error_line <output file>: the line that says what went wrong.
# Only what came before a script's "==> Restarting after a failure" marker
# counts (after it, the EXIT trap's restart lines such as "Container ...
# Started"). The first line with ERROR, psql:, or Refusing wins; else after a
# Python traceback its exception line; else the last line (D98).
host_task_error_line() {
  local before line
  before="$(sed '/^==> Restarting after a failure/,$d' "$1")"
  line="$(grep -E -m1 'ERROR|psql:|Refusing' <<<"$before" || true)"
  if [ -z "$line" ] && grep -q '^Traceback' <<<"$before"; then
    line="$(sed -n '/^Traceback/,$p' <<<"$before" | grep -E '^[A-Za-z_.]+(Error|Exception|Exit)[A-Za-z]*:' | tail -1 || true)"
  fi
  [ -n "$line" ] || line="$(grep -v '^[[:space:]]*$' <<<"$before" | tail -1 || true)"
  printf '%s\n' "$line"
}

# host_task_finish <id> <state> <summary> <tail>: record the outcome. A
# reseed that failed half-way may have left no table to write to; the full
# output is in $HOST_TASK_LOG either way. A finished task holds no sealed
# input, and only a kit that was made (succeeded) keeps its payload until it
# is downloaded: a refused or failed task's typed passphrase and uploaded kit
# never stay in the database or its backups (0.53.0 full check), and a
# refused row never holds up replacing the sealing key (rotate_agent_key).
host_task_finish() {
  psql_run -v id="$1" -v state="$2" -v summary="$3" -v tail="$4" >/dev/null <<'SQL' \
    || echo "Could not record the result of server task #$1 (see $HOST_TASK_LOG)." >&2
UPDATE core_hosttask
   SET state = :'state', finished_at = now(), summary = :'summary', output_tail = :'tail',
       sealed_input = '',
       payload = CASE WHEN :'state' = 'succeeded' THEN payload ELSE '' END
 WHERE id = :'id'::bigint AND state = 'running';
SQL
}

# host_task_finish_restore <id> <state> <summary> <tail> [kind]: after a restore
# the database is the backup's (or, after a rollback, the safety backup's),
# which may not have this task's row or has an older copy of it: write it
# (insert or update by id; the requester's login only if it exists there,
# its id always, as requested_by_user_id, so the trail says who asked:
# review BUG-003, 0.45.0), and move the id counter past it. Values only as
# psql variables. A row of that number that is another task's (a new server numbers its
# tasks from 1 again) is left as it is: this one takes the next free number.
host_task_finish_restore() {
  psql_run -v kind="${5:-restore_backup}" -v id="$1" -v state="$2" -v summary="$3" -v tail="$4" -v backup="$TASK_BACKUP" \
    -v by="$TASK_BY" -v at="$TASK_AT" -v started="$TASK_STARTED" >/dev/null <<'SQL' \
    || echo "Could not record the result of server task #$1 (see $HOST_TASK_LOG)." >&2
SELECT setval(pg_get_serial_sequence('core_hosttask', 'id'),
              greatest(:'id'::bigint, (SELECT coalesce(max(id), 0) FROM core_hosttask)));
INSERT INTO core_hosttask (id, kind, dataset, attach_requester, backup, requested_by_id,
                           requested_by_user_id, requested_at, state, started_at, finished_at,
                           summary, output_tail)
VALUES (CASE WHEN EXISTS (SELECT 1 FROM core_hosttask
                           WHERE id = :'id'::bigint
                             AND (kind <> :'kind' OR requested_at <> :'at'::timestamptz))
             THEN nextval(pg_get_serial_sequence('core_hosttask', 'id'))
             ELSE :'id'::bigint END,
        :'kind', '', false, :'backup',
        (SELECT id FROM accounts_user WHERE id = NULLIF(:'by', '')::bigint),
        NULLIF(:'by', '')::bigint,
        :'at'::timestamptz, :'state', NULLIF(:'started', '')::timestamptz, now(),
        :'summary', :'tail')
ON CONFLICT (id) DO UPDATE
   SET kind = EXCLUDED.kind, dataset = '', attach_requester = false, backup = EXCLUDED.backup,
       -- The row still here (nothing was replaced) keeps who asked.
       requested_by_id = coalesce(EXCLUDED.requested_by_id, core_hosttask.requested_by_id),
       requested_by_user_id = coalesce(EXCLUDED.requested_by_user_id,
                                       core_hosttask.requested_by_user_id),
       requested_at = EXCLUDED.requested_at,
       state = EXCLUDED.state, started_at = EXCLUDED.started_at, finished_at = now(),
       summary = EXCLUDED.summary, output_tail = EXCLUDED.output_tail,
       audited_at = NULL, notified_at = NULL;
SQL
}

# process_host_task: claim the oldest requested task, run it, record it.
process_host_task() {
  # Before the migration that adds the table, there is nothing to do.
  psql_run <<'SQL' >/dev/null 2>&1 || return 0
SELECT 1 FROM core_hosttask LIMIT 1;
SQL
  # A server restart asked for here (D136): record when it was back, then
  # turn a restart scheduled for tonight into a request when it is due. One whose
  # window has closed is left: the portal moves it to the next one (D-JOB-TIMES).
  host_task_after_reboot
  psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_hosttask SET state = 'requested'
 WHERE id = (SELECT id FROM core_hosttask WHERE state = 'scheduled' AND run_after <= now()
                AND COALESCE((SELECT (floor(extract(epoch FROM (now() AT TIME ZONE zone)::time - start_at) / 60)::int + 1440) % 1440
                      < ((extract(epoch FROM end_at - start_at) / 60)::int + 1440) % 1440
                      FROM core_restartwindow WHERE id = 1 AND zone <> ''), run_after > now() - interval '1 hour')
              ORDER BY run_after, id LIMIT 1)
   AND state = 'scheduled'
   AND NOT EXISTS (SELECT 1 FROM core_hosttask WHERE state IN ('requested', 'running'));
SQL
  # The agent holds its lock, so a task still marked running was cut off
  # (the agent was stopped or the VM restarted).
  psql_run >/dev/null <<'SQL'
UPDATE core_hosttask
   SET state = 'failed', finished_at = now(), sealed_input = '', payload = '',
       summary = 'Interrupted: the server agent stopped before the task finished.'
 WHERE state = 'running';
SQL
  local claimed id kind out rc=0 state summary tail
  claimed="$(psql_run <<'SQL'
UPDATE core_hosttask SET state = 'running', started_at = now()
 WHERE id = (SELECT id FROM core_hosttask WHERE state = 'requested'
              ORDER BY requested_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
RETURNING id, kind;
SQL
)"
  [ -n "$claimed" ] || return 0
  IFS='|' read -r id kind <<<"$claimed"
  [[ "$id" =~ ^[0-9]+$ ]] || { echo "Unexpected task id from the database." >&2; return 1; }
  if ! host_task_command "$kind"; then
    echo "=== $(date -u +%FT%TZ) server task #$id refused: not on the list" >>"$HOST_TASK_LOG"
    host_task_finish "$id" refused "Refused: not a task this server runs." ""
    record_host_tasks
    return 0
  fi
  if [ "$TASK_NEEDS_DATASET" -eq 1 ]; then
    if ! host_task_dataset "$id"; then
      echo "=== $(date -u +%FT%TZ) server task #$id refused: dataset not on the list" >>"$HOST_TASK_LOG"
      host_task_finish "$id" refused "Refused: not a demo dataset this portal has." ""
      record_host_tasks
      return 0
    fi
    TASK_CMD+=("$TASK_DATASET")
    # A fixed flag and the (numeric) task id: never text from the database.
    if [ "$TASK_ATTACH" -eq 1 ]; then TASK_CMD+=(--attach-requester "$id"); fi
  fi
  if [ "$TASK_NEEDS_BACKUP" -eq 1 ]; then
    if ! host_task_backup "$id"; then
      echo "=== $(date -u +%FT%TZ) server task #$id refused: backup point not on the list" >>"$HOST_TASK_LOG"
      host_task_finish "$id" refused "Refused: not a backup point this server has." ""
      record_host_tasks
      return 0
    fi
    # A fixed flag and a checked stamp: never a path, never other text.
    TASK_CMD+=("--$TASK_BACKUP_WHERE" "$TASK_BACKUP_STAMP")
  fi
  if [ "$TASK_NEW_DATABASE" -eq 1 ]; then host_task_asked "$id" || TASK_AT=""; fi
  if [ "$TASK_NEEDS_PREVIEW" -eq 1 ]; then
    if ! host_task_preview "$id"; then
      echo "=== $(date -u +%FT%TZ) server task #$id refused: not a preview this server takes" >>"$HOST_TASK_LOG"
      host_task_finish "$id" refused "Refused: previews are only for a test system, and only a preview tag the server found itself." ""
      record_host_tasks
      return 0
    fi
    # A fixed flag and a checked tag: never a branch, never other text.
    TASK_CMD+=(--preview-tag "$TASK_PREVIEW_TAG" --preview-commit "$TASK_PREVIEW_COMMIT")
  fi
  if [ "$TASK_NEW_SERVER" -eq 1 ] && ! host_task_server_is_new; then
    echo "=== $(date -u +%FT%TZ) server task #$id refused: the server is already set up" >>"$HOST_TASK_LOG"
    host_task_finish "$id" refused "Refused: this server is already set up, so a recovery kit cannot replace its keys. Restore from a recovery kit is only for a new server." ""
    record_host_tasks
    return 0
  fi
  if [ "$TASK_NEEDS_APPROVAL" -eq 1 ] && ! host_task_approved "$id"; then
    echo "=== $(date -u +%FT%TZ) server task #$id refused: no approval on record" >>"$HOST_TASK_LOG"
    host_task_finish "$id" refused "Refused: no board member's approval is on record." ""
    record_host_tasks
    return 0
  fi
  local busy
  if [ "$TASK_IDLE" -eq 1 ] && busy="$(host_task_server_busy)"; then
    echo "=== $(date -u +%FT%TZ) server task #$id refused: $busy" >>"$HOST_TASK_LOG"
    host_task_finish "$id" refused "Refused: $busy. Ask again once it has finished." ""
    record_host_tasks
    return 0
  fi
  # A root-only work folder for this task's opened input and output (D136).
  local work input=/dev/null
  mkdir -p "$HOST_TASK_WORK_ROOT"; chmod 700 "$HOST_TASK_WORK_ROOT"
  work="$(mktemp -d "$HOST_TASK_WORK_ROOT/task.XXXXXX")"; chmod 700 "$work"
  if [ "$TASK_SEALED" -ne 0 ]; then
    if ! host_task_take "$id" sealed_input "$work/sealed" \
       || ! host_task_open_sealed "$work/sealed" "$work/input" \
       || { [ "$TASK_SEALED" -eq 1 ] && [ ! -s "$work/input" ]; }; then
      host_task_wipe "$work"
      echo "=== $(date -u +%FT%TZ) server task #$id refused: sealed input missing or unreadable" >>"$HOST_TASK_LOG"
      host_task_finish "$id" refused "Refused: what was typed could not be opened on the server; ask again." ""
      record_host_tasks
      return 0
    fi
    input="$work/input"
  fi
  if [ "$TASK_PAYLOAD" -eq 1 ] && ! host_task_take "$id" payload "$work/payload"; then
    host_task_wipe "$work"
    host_task_finish "$id" refused "Refused: the uploaded file could not be read." ""
    record_host_tasks
    return 0
  fi
  # A number only, checked above: never text from the database.
  if [ "$TASK_PASS_ID" -eq 1 ]; then TASK_CMD+=("$id"); fi
  out="$(mktemp)"
  chmod 600 "$out"
  echo "=== $(date -u +%FT%TZ) server task #$id $kind" >>"$HOST_TASK_LOG"
  HOA_TASK_WORK="$work" HOA_TASK_INPUT="$input" timeout --kill-after="$((TASK_GRACE_MINUTES * 60 + 30))s" "${HOST_TASK_LIMIT:-${TASK_MINUTES}m}" "${TASK_CMD[@]}" \
    <"$input" >"$out" 2>&1 || rc=$?
  cat "$out" >>"$HOST_TASK_LOG"
  # D137: a test cut off (time limit) may have left its throwaway copy.
  if [ "$TASK_TEARDOWN" -eq 1 ] && [ "$rc" -ne 0 ]; then
    bash "$APP_DIR/infra/poc/dr-test.sh" --teardown >>"$HOST_TASK_LOG" 2>&1 || true
  fi
  if [ "$rc" -eq 0 ]; then state=succeeded; else state=failed; fi
  summary="$(host_task_summary "$kind" "$rc" "$out")"
  if [ "$TASK_FULL_OUTPUT" -eq 1 ]; then
    # Blank lines kept (they separate the log's steps); at most 200 lines.
    tail="$(host_task_clean 300 <"$out" | head -n 200 || true)"
  else
    tail="$(host_task_clean <"$out" | grep -v '^[[:space:]]*$' | tail -n 40 || true)"
  fi
  rm -f "$out"
  # A task may have restarted the database; wait for it before writing back.
  for _ in 1 2 3 4 5 6; do "${COMPOSE[@]}" exec -T postgres pg_isready -q 2>/dev/null && break; sleep 5; done
  # The database passwords may just have changed (D136): read them again.
  if declare -F env_value >/dev/null; then OWNER_PW="$(env_value HOA_OWNER_DB_PASSWORD)"; fi
  if [ "$TASK_KIT" -eq 1 ] && [ "$rc" -eq 0 ] && ! host_task_store_kit "$id" "$work/kit.out"; then
    rc=1; state=failed; summary="Failed: the kit was made but could not be handed to the portal."
  fi
  host_task_wipe "$work"
  # EXP-004: the key that opened this task's input is replaced once nothing
  # else waits on it (here, or on a later minute's publish_agent_key).
  if [ "$TASK_SEALED" -ne 0 ]; then
    : >"$HOST_AGENT_KEY.rotate"
    publish_agent_key
  fi
  if [ "$TASK_NEEDS_BACKUP" -eq 1 ]; then
    host_task_finish_restore "$id" "$state" "$summary" "$tail"
  elif [ "$TASK_NEW_DATABASE" -eq 1 ] && [ -n "$TASK_AT" ]; then
    # The masked copy's people are not the test box's: nobody is named as the asker.
    host_task_finish_restore "$id" "$state" "$summary" "$tail" "$kind"
  else
    host_task_finish "$id" "$state" "$summary" "$tail"
  fi
  # D198: after a preview install (or a refusal of one) the release check
  # runs again on the next minute, so System status shows what now runs.
  if [ "$TASK_NEEDS_PREVIEW" -eq 1 ]; then
    psql_run >/dev/null 2>&1 <<'SQL' || true
UPDATE core_updatestatus SET check_requested_at = now() WHERE id = 1;
SQL
  fi
  record_host_tasks
  publish_backup_points
  publish_offsite_points
}

# host_task_after_reboot: reboot-server.sh left "<task id> <epoch>" in its
# marker; once the server booted after that time, the task's result says when
# it was back, and the marker goes. A third word, "given-up", is a restart that
# waited up to three hours for a backup or another task and was not made.
HOST_REBOOT_MARKER="${HOA_REBOOT_MARKER:-/var/lib/hoa-portal/reboot-pending}"
host_task_after_reboot() {
  local id at gave_up boot
  [ -f "$HOST_REBOOT_MARKER" ] || return 0
  read -r id at gave_up <"$HOST_REBOOT_MARKER" || true
  [[ "$id" =~ ^[0-9]{1,18}$ && "$at" =~ ^[0-9]{9,11}$ ]] || { rm -f "$HOST_REBOOT_MARKER"; return 0; }
  if [ "$gave_up" = "given-up" ]; then
    psql_run -v id="$id" >/dev/null <<'SQL' || return 0
UPDATE core_hosttask
   SET state = 'failed', notified_at = NULL, audited_at = NULL,
       summary = 'The server was not restarted: a backup, restore, update or other server task did not finish in time. Ask again once it has finished.'
 WHERE id = :'id'::bigint AND kind = 'reboot_server';
SQL
    rm -f "$HOST_REBOOT_MARKER"
    record_host_tasks
    return 0
  fi
  boot="$(awk '/^btime/ { print $2 }' "${HOA_PROC_STAT:-/proc/stat}" 2>/dev/null | tr -cd '0-9')"
  [ -n "$boot" ] && [ "$boot" -gt "$at" ] || return 0
  psql_run -v id="$id" -v back="$(date -u -d "@$boot" +%FT%TZ 2>/dev/null || echo "$boot")" >/dev/null <<'SQL' || return 0
UPDATE core_hosttask
   SET summary = 'The server restarted and was back at ' || :'back' || '.', notified_at = NULL
 WHERE id = :'id'::bigint AND kind = 'reboot_server';
SQL
  rm -f "$HOST_REBOOT_MARKER"
  record_host_tasks
}

# host_task_wipe <folder>: shred a task's work folder (opened input, kit).
host_task_wipe() {
  local dir="$1" f
  case "$dir" in "$HOST_TASK_WORK_ROOT"/task.*) ;; *) return 0 ;; esac
  for f in "$dir"/*; do [ -f "$f" ] && { shred -u "$f" 2>/dev/null || rm -f "$f"; }; done
  rmdir "$dir" 2>/dev/null || rm -rf "$dir"
}

# The audit log gets each finished task (kind and state) from the app itself,
# and the requester and sysadmins an email with the result (D98).
record_host_tasks() {
  "${COMPOSE[@]}" exec -T web python manage.py record_host_tasks >/dev/null 2>&1 || true
}
