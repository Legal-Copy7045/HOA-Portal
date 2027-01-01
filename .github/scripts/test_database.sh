#!/usr/bin/env bash
# The suite's throwaway Postgres, for ci.yml's test job and mutation.yml
# (0.85.0, owner 2026-12-08: the database in memory). A plain container, not a
# job service: its data directory is a tmpfs, and the settings are given at
# start because a restart would empty it. No durability; the server logs FATAL
# and worse only (0.54.0: the suite's expected refusals would bury pytest's
# summary); room for every worker's locks and connections (0.57.0: 14 workers
# gave "out of shared memory"). Loopback only, never 5432, so a Postgres of
# your own on the PC is left alone. In a workflow run (GITHUB_ENV set) Docker
# picks a free loopback port and the script hands it, with DATABASE_URL, to the
# later steps (two hoa-local runners on the PC, owner 2026-12-21: two runs at
# once never meet on one port); run by hand it uses PGPORT as given. The container
# gets a Docker network of its own (same name) with a subnet of its own, never the
# default bridge (D-CI-HALF, 2026-12-22): the PC's runners live in WSL distributions
# that each run a Docker engine but share one network, and both engines gave their
# database 172.17.0.2, so one run's connections reached the other run's server
# (database "test_hoa_gw0" does not exist). The name carries
# the run's id (0.85.0 review), so another runner's job is never removed; a
# container of the same name is removed first; the workflow removes it at the
# end (also when the run is canceled). Then the two roles. Needs PG_IMAGE (the docker-compose.yml pin),
# PG_NAME, PGHOST, PGPORT, PGPASSWORD and the HOA_* role variables.
#
# The migrated test template kept between runs (0.86.0, core/tests/template_db.py):
# on a self-hosted runner (the owner's PC) the later steps get HOA_TEST_TEMPLATE_STORE,
# a folder beside the runner's checkouts that outlives the job, where the
# template is kept as a pg_dump named by a fingerprint of the migrations, the
# packages, the server's version and this image; HOA_TEST_PG_CONTAINER, so the
# dump and restore run with the container's own tools; and HOA_TEST_PG_IMAGE.
# A different fingerprint, a missing or broken dump: the template is migrated
# afresh. GitHub's runners start empty every time, so no store is set there; the copy shared
# through GitHub's cache (HOA_TEST_TEMPLATE_SHARED, ci.yml) serves them too.
set -euo pipefail
: "${PG_IMAGE:?}" "${PG_NAME:?}" "${PGPORT:?}" "${PGPASSWORD:?}"
docker rm -fv "$PG_NAME" >/dev/null 2>&1 || true
docker network rm "$PG_NAME" >/dev/null 2>&1 || true
# What a killed job left on a PC that keeps its containers (catch-up #448): only this
# script's own, found by their label, and only a day old (no run lasts that long).
day_ago="$(date -u -d '24 hours ago' +%Y-%m-%dT%H:%M:%S)"
for old in $(docker ps -aq --filter label=hoa-test-database 2>/dev/null); do
  made_at="$(docker inspect -f '{{.Created}}' "$old" 2>/dev/null || true)"
  if [ -n "$made_at" ] && [[ "$made_at" < "$day_ago" ]]; then
    docker rm -fv "$old" >/dev/null 2>&1 || true
  fi
done
docker network prune -f --filter label=hoa-test-database --filter until=24h >/dev/null 2>&1 || true
# Through Google's Docker Hub mirror first, Docker Hub when it has no copy (same digest).
run_image="$(bash "$(dirname "$0")/pull_image.sh" "$PG_IMAGE")"
# A workflow run: Docker picks the free port itself (no race between two
# runners choosing one); by hand: the PGPORT given.
if [ -n "${GITHUB_ENV:-}" ]; then
  publish="127.0.0.1::5432"
else
  publish="127.0.0.1:${PGPORT}:5432"
fi
# One of 4,096 small subnets of 10.231.0.0/16, picked from the name; the next one
# when it is in use here (another engine's networks show in the routes only).
routes="$(ip -4 route 2>/dev/null || true)"
slot=$(($(printf '%s' "$PG_NAME" | cksum | cut -d' ' -f1) % 4096))
made=""
for _ in 1 2 3 4 5 6 7 8; do
  subnet="10.231.$((slot / 16)).$((slot % 16 * 16))/28"
  if ! grep -qF "$subnet" <<<"$routes" \
    && docker network create --label hoa-test-database --subnet "$subnet" "$PG_NAME" >/dev/null 2>&1; then
    made="$subnet"
    break
  fi
  slot=$(((slot + 1) % 4096))
done
[ -n "$made" ] || { echo "No free network for $PG_NAME" >&2; exit 1; }
echo "Test database network: $made"
docker run -d --name "$PG_NAME" --network "$PG_NAME" --label hoa-test-database \
  -p "$publish" \
  -e POSTGRES_PASSWORD="$PGPASSWORD" \
  --tmpfs /var/lib/postgresql/data:rw,size=16g \
  --shm-size=2g \
  "$run_image" \
  -c fsync=off -c synchronous_commit=off -c full_page_writes=off \
  -c log_min_messages=fatal -c log_min_error_statement=fatal \
  -c max_locks_per_transaction=512 -c max_connections=300 \
  -c shared_buffers=1GB >/dev/null
if [ -n "${GITHUB_ENV:-}" ]; then
  PGPORT="$(docker port "$PG_NAME" 5432/tcp | sed -n 's/^127\.0\.0\.1:\([0-9][0-9]*\)$/\1/p' | head -n 1)"
  [ -n "$PGPORT" ] || { echo "No loopback port for $PG_NAME" >&2; exit 1; }
  export PGPORT
  : "${HOA_OWNER_DB_USER:?}" "${HOA_OWNER_DB_PASSWORD:?}" "${HOA_DB_NAME:?}"
  {
    echo "PGPORT=$PGPORT"
    echo "DATABASE_URL=postgres://${HOA_OWNER_DB_USER}:${HOA_OWNER_DB_PASSWORD}@${PGHOST}:${PGPORT}/${HOA_DB_NAME}"
    # The kept template is dumped and restored with the container's own tools, and is made
    # from this image (core/tests/template_db.py), on either kind of runner.
    echo "HOA_TEST_PG_CONTAINER=$PG_NAME"
    echo "HOA_TEST_PG_IMAGE=$PG_IMAGE"
  } >>"$GITHUB_ENV"
  echo "Test database on 127.0.0.1:$PGPORT"
fi
for _ in $(seq 1 60); do
  pg_isready -h "$PGHOST" -p "$PGPORT" -U postgres && break
  sleep 2
done
pg_isready -h "$PGHOST" -p "$PGPORT" -U postgres
locks="$(psql -U postgres -tAc "SHOW max_locks_per_transaction")"
grep -qx 512 <<<"$locks"
fsync="$(psql -U postgres -tAc "SHOW fsync")"
grep -qx off <<<"$fsync"
bash docker/postgres/init-roles.sh
if [ "${RUNNER_ENVIRONMENT:-}" = "self-hosted" ] && [ -n "${GITHUB_ENV:-}" ] && [ -n "${RUNNER_WORKSPACE:-}" ]; then
  # HOA_CI_STATE_DIR (optional, set in each runner's .env on the PC): one folder
  # the PC's hoa-local runners share for the kept template and the last
  # failures; otherwise beside this runner's checkouts.
  state="${HOA_CI_STATE_DIR:-$(dirname "$RUNNER_WORKSPACE")}"
  store="$state/_hoa_test_template"
  mkdir -p "$store" && chmod 700 "$store"
  # Only runs on main started by the schedule, by hand or by a push write the
  # store (0.86.0 review, E1); a pull request's run may read a dump but never
  # writes one, so a branch's code cannot plant a template for later runs. A
  # restored template is still checked (fully migrated, every append-only
  # trigger, the grants applied again) and built afresh otherwise.
  write=0
  if [ "${GITHUB_REF:-}" = "refs/heads/main" ]; then
    case "${GITHUB_EVENT_NAME:-}" in
      schedule | workflow_dispatch | push) write=1 ;;
    esac
  fi
  {
    echo "HOA_TEST_TEMPLATE_STORE=$store"
    echo "HOA_TEST_TEMPLATE_STORE_WRITE=$write"
  } >>"$GITHUB_ENV"
  echo "Test template store: $store ($(find "$store" -name '*.dump' | wc -l) kept; write=$write)"
fi
# Python's compiled files kept between a pull request's test runs on the PC (D-CI-BRUCE):
# every checkout starts without any, and each of the sixteen workers then compiled the whole
# suite for itself, over three minutes before the first test. Python uses a compiled file only when
# its source's time and size still match, and git leaves the time of a file it does not change.
# Never for main's own runs (as the template store above: nothing a branch's run wrote is read there).
if [ "${RUNNER_ENVIRONMENT:-}" = "self-hosted" ] && [ -n "${GITHUB_ENV:-}" ] \
  && [ -n "${RUNNER_WORKSPACE:-}" ] && [ "${GITHUB_JOB:-}" = "test-shard" ] \
  && [ "${GITHUB_EVENT_NAME:-}" = pull_request ]; then
  compiled="$(dirname "$RUNNER_WORKSPACE")/_hoa_compiled"
  mkdir -p "$compiled" && chmod 700 "$compiled"
  echo "PYTHONPYCACHEPREFIX=$compiled" >>"$GITHUB_ENV"
  echo "Compiled Python files: $compiled"
fi
# The last run's failures first (0.87.0, core/tests/failfast.py): on the owner's PC,
# for CI's test job only (not the mutation check, whose mutants fail on purpose),
# one small file per repository and per pull request or branch, beside the
# runner's checkouts, read before and replaced after each run.
if [ "${RUNNER_ENVIRONMENT:-}" = "self-hosted" ] && [ -n "${GITHUB_ENV:-}" ] \
  && [ -n "${RUNNER_WORKSPACE:-}" ] && [ "${GITHUB_JOB:-}" = "test-shard" ]; then
  case "${GITHUB_REF:-}" in
    refs/pull/*) key="pr-$(echo "$GITHUB_REF" | cut -d/ -f3)" ;;
    *) key="branch-${GITHUB_REF_NAME:-unknown}" ;;
  esac
  key="$(printf '%s' "$key" | tr -c 'A-Za-z0-9._-' '_')"
  repo="$(printf '%s' "${GITHUB_REPOSITORY:-unknown}" | tr -c 'A-Za-z0-9._-' '_')"
  failfast="${HOA_CI_STATE_DIR:-$(dirname "$RUNNER_WORKSPACE")}/_hoa_test_failfast/$repo"
  mkdir -p "$failfast" && chmod 700 "$failfast"
  echo "HOA_TEST_FAILFAST_FILE=$failfast/$key.json" >>"$GITHUB_ENV"
  echo "Last run's failures: $failfast/$key.json ($( [ -f "$failfast/$key.json" ] && echo kept || echo none yet))"
fi
