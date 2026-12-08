#!/usr/bin/env bash
# The test Postgres set-up of ci.yml's test job, for the workflows that run the
# suite outside it (mutation.yml): the two roles, then a throwaway server
# (no durability, a quiet log, room for many workers' locks and connections;
# both need a server start, so the service container is restarted and waited
# for). Needs PGHOST, PGPORT, PGPASSWORD, the HOA_* role variables and
# PG_CONTAINER (job.services.postgres.id). A test keeps the ALTER
# SYSTEM lines the same as ci.yml's "Throwaway database" step
# (regression/tests/test_mutation_workflow.py).
set -euo pipefail
bash docker/postgres/init-roles.sh
psql -U postgres -c "ALTER SYSTEM SET fsync = off" \
  -c "ALTER SYSTEM SET synchronous_commit = off" \
  -c "ALTER SYSTEM SET full_page_writes = off" \
  -c "ALTER SYSTEM SET log_min_messages = fatal" \
  -c "ALTER SYSTEM SET log_min_error_statement = fatal" \
  -c "ALTER SYSTEM SET max_locks_per_transaction = 512" \
  -c "ALTER SYSTEM SET max_connections = 300"
docker restart "$PG_CONTAINER"
for _ in $(seq 1 60); do
  pg_isready -h "$PGHOST" -p "$PGPORT" -U postgres && break
  sleep 2
done
pg_isready -h "$PGHOST" -p "$PGPORT" -U postgres
psql -U postgres -tAc "SHOW max_locks_per_transaction" | grep -qx 512
