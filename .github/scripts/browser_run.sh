#!/usr/bin/env bash
# Run a command in the walk's browser image beside a job's own database (D-CI-BRUCE): ci.yml's page crawl and
# full-check.yml. Usage: browser_run.sh <command> [arguments]; browser_run.sh --remove (the clean-up step).
#
# A plain container rather than a job container, because the PC's hoa-local runners share their folders with
# the test job: it runs as the calling user, so no file is left that the next job cannot remove. The checkout and
# setup-python's Python (with the installed packages) are mounted at their own paths. It joins the database's
# Docker network (.github/scripts/test_database.sh names it PG_NAME), so the site and the browser
# open no port on the PC, and two runs side by side never meet.
#
# The image is the pinned Playwright one plus git, the Postgres client and shellcheck from its Ubuntu, built
# once on each machine and kept under a name made from the pin and the list.
# Needs PLAYWRIGHT_IMAGE (pinned by digest) and PG_NAME; pythonLocation comes from setup-python.
set -euo pipefail
: "${PG_NAME:?}"
name="$PG_NAME-browser"
docker rm -fv "$name" >/dev/null 2>&1 || true
[ "${1:-}" = --remove ] && exit 0
[ $# -gt 0 ] || { echo "browser_run.sh: a command is needed" >&2; exit 2; }
: "${PLAYWRIGHT_IMAGE:?}" "${pythonLocation:?}"
case "$PLAYWRIGHT_IMAGE" in *@sha256:*) ;; *) echo "PLAYWRIGHT_IMAGE must be pinned by digest" >&2; exit 1 ;; esac
tools="git postgresql-client shellcheck"
tag="hoa-ci-browser:$(printf '%s %s' "$PLAYWRIGHT_IMAGE" "$tools" | sha256sum | cut -c1-16)"
if ! docker image inspect "$tag" >/dev/null 2>&1; then
  docker build -q -t "$tag" - <<DOCKERFILE
FROM $PLAYWRIGHT_IMAGE
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends $tools
DOCKERFILE
fi
# The job's own settings by name, never a secret or a token: only these reach the container.
pass=()
while IFS= read -r variable; do
  pass+=(-e "$variable")
done < <(compgen -e | grep -E '^(HOA_|POSTGRES_|REGRESSION_|WALK_|DJANGO_|DB_APP_|FONTCONFIG_FILE$|PGPASSWORD$|CI$|GITHUB_(ACTIONS|SHA|REF|REF_NAME|EVENT_NAME|REPOSITORY|RUN_ID|WORKSPACE)$|PATH$|LD_LIBRARY_PATH$|pythonLocation$)')
work="${GITHUB_WORKSPACE:-$PWD}"
docker run --rm --init --name "$name" --label hoa-test-database --network "$PG_NAME" --shm-size=4g \
  --user "$(id -u):$(id -g)" --workdir "$work" \
  -v "$work:$work" -v "$pythonLocation:$pythonLocation:ro" \
  --tmpfs /home/job:rw,exec,mode=1777 -e HOME=/home/job -e USER=job \
  "${pass[@]}" \
  -e PGHOST="$PG_NAME" -e PGPORT=5432 -e REGRESSION_PG_HOST="$PG_NAME" -e PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
  "$tag" "$@"
