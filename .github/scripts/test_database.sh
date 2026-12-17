#!/usr/bin/env bash
# The suite's throwaway Postgres, for ci.yml's test job and mutation.yml
# (0.85.0, owner 2026-12-08: the database in memory). A plain container, not a
# job service: its data directory is a tmpfs, and the settings are given at
# start because a restart would empty it. No durability; the server logs FATAL
# and worse only (0.54.0: the suite's expected refusals would bury pytest's
# summary); room for every worker's locks and connections (0.57.0: 14 workers
# gave "out of shared memory"). Loopback only, on the workflow's own port (not
# 5432), so a Postgres of your own on the PC is left alone. The name carries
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
# afresh. GitHub's runners start empty every time, so nothing is set there.
set -euo pipefail
: "${PG_IMAGE:?}" "${PG_NAME:?}" "${PGPORT:?}" "${PGPASSWORD:?}"
docker rm -f "$PG_NAME" >/dev/null 2>&1 || true
# Through Google's Docker Hub mirror first, Docker Hub when it has no copy (same digest).
run_image="$(bash "$(dirname "$0")/pull_image.sh" "$PG_IMAGE")"
docker run -d --name "$PG_NAME" \
  -p "127.0.0.1:${PGPORT}:5432" \
  -e POSTGRES_PASSWORD="$PGPASSWORD" \
  --tmpfs /var/lib/postgresql/data:rw,size=16g \
  --shm-size=2g \
  "$run_image" \
  -c fsync=off -c synchronous_commit=off -c full_page_writes=off \
  -c log_min_messages=fatal -c log_min_error_statement=fatal \
  -c max_locks_per_transaction=512 -c max_connections=300 \
  -c shared_buffers=1GB >/dev/null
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
  store="$(dirname "$RUNNER_WORKSPACE")/_hoa_test_template"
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
    echo "HOA_TEST_PG_CONTAINER=$PG_NAME"
    echo "HOA_TEST_PG_IMAGE=$PG_IMAGE"
  } >>"$GITHUB_ENV"
  echo "Test template store: $store ($(find "$store" -name '*.dump' | wc -l) kept; write=$write)"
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
  failfast="$(dirname "$RUNNER_WORKSPACE")/_hoa_test_failfast/$repo"
  mkdir -p "$failfast" && chmod 700 "$failfast"
  echo "HOA_TEST_FAILFAST_FILE=$failfast/$key.json" >>"$GITHUB_ENV"
  echo "Last run's failures: $failfast/$key.json ($( [ -f "$failfast/$key.json" ] && echo kept || echo none yet))"
fi
