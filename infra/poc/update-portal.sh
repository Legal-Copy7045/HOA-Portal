#!/usr/bin/env bash
# Move the portal on the POC VM to the latest release and restart it, in one go.
#
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh                # the newest release tag (v<VERSION>)
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --force        # rebuild and restart anyway
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --ref <branch> # deploy a branch's tip on purpose
#
# Optional shortcut, once:  sudo ln -sf /opt/hoa-portal/infra/poc/update-portal.sh /usr/local/bin/hoa-update
# then just:                sudo hoa-update
#
# What it does: checks for local edits (refuses if any), fetches from GitHub,
# moves the checkout to the newest release tag on main (a merged version bump
# is the release, D37/D90: nothing deploys from an unreleased commit; the
# local main branch is fast-forwarded to the tag, never past it), or with
# --ref to the tip of that branch, shows what changed, then runs
# start-portal.sh (the VM builds its own image, then restarts, migrates and
# checks storage and the tunnel) and prints the record counts. Data volumes
# are never touched.
#
# Each outcome ends with one "REASON: <word>" line and its own exit code, which
# the update agent turns into plain words on System status (0.80.0):
#   0 installed / already-current / docs-only   3 not-running-new
#   4 newer-than-release   5 github-unreachable   6 local-edits
#   7 diverged             8 no-release           9 checkout-broken
#   2 a bad option; anything else: a step failed (see the messages above it).
set -euo pipefail
trap 'echo "ERROR: update-portal.sh stopped at line $LINENO (exit $?)." >&2' ERR

FORCE=0
REF=""
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1 ;;
    --ref)
      [ $# -ge 2 ] || { echo "--ref needs a branch name." >&2; exit 2; }
      REF="$2"; shift ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done
# A branch name only: letters, digits and . _ / - (never an option or a revision expression).
if [ -n "$REF" ] && { ! [[ "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$ ]] || [[ "$REF" == *..* ]]; }; then
  echo "Not a branch name: $REF" >&2; exit 2
fi

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
SCRIPT_PATH="$(readlink -f "$0")"
APP_DIR="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"
# shellcheck source=infra/poc/lib.sh
source "$APP_DIR/infra/poc/lib.sh"
cd "$APP_DIR"
# stop <exit code> <reason> <message>: the message, the agent's reason line, the code.
stop() { echo "$3" >&2; echo "REASON: $2"; exit "$1"; }
[ -d .git ] || stop 9 checkout-broken "$APP_DIR is not a git checkout."


# First, even when there is nothing to install (D91): plain `docker compose`
# here uses both compose files, and cloudflared is on the edge network only
# (security review E3/E9).
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
if [ -f .env ]; then ensure_compose_file .env; fi
cloudflared_edge_only

# Run git as the user who owns the checkout (avoids git's "dubious ownership"
# refusal and keeps file ownership unchanged).
REPO_OWNER="$(stat -c %U "$APP_DIR")"
as_owner() { if [ "$REPO_OWNER" = "root" ]; then "$@"; else sudo -u "$REPO_OWNER" -H "$@"; fi; }
g() { as_owner git -C "$APP_DIR" "$@"; }

BRANCH="$(g rev-parse --abbrev-ref HEAD)"
[ "$BRANCH" != "HEAD" ] || stop 9 checkout-broken "The checkout is not on a branch (detached HEAD)."

if [ -n "$(g status --porcelain --untracked-files=no)" ]; then
  echo "There are local edits in $APP_DIR; refusing to pull over them:" >&2
  g status --short --untracked-files=no >&2
  stop 6 local-edits "Commit or discard them (git stash / git checkout -- <file>), then run again."
fi

# Releases are tags on main; --ref follows the named branch instead.
WANT="${REF:-main}"
OLD="$(g rev-parse --short HEAD)"
echo "==> Fetching $WANT and the release tags (now at $OLD on $BRANCH)"
for attempt in 1 2 3 4; do
  if g fetch --quiet --tags origin "$WANT"; then break; fi
  [ "$attempt" -lt 4 ] || stop 5 github-unreachable "Could not reach GitHub after 4 tries."
  sleep $((attempt * 2))
done

if [ -z "$REF" ]; then
  TAG="$(g tag --merged "origin/main" --list 'v*' | pick_release_tag)" || {
    echo "No release tag (v<MAJOR>.<MINOR>.<PATCH>) on main yet; nothing to install." >&2
    stop 8 no-release "Deploy main's tip on purpose with --ref main."
  }
  TARGET="$TAG"
  LABEL="release $TAG"
else
  TARGET="origin/$REF"
  LABEL="branch $REF (not a release)"
fi

if [ "$BRANCH" != "$WANT" ]; then
  echo "==> Switching the checkout from $BRANCH to $WANT"
  if g show-ref --verify --quiet "refs/heads/$WANT"; then
    g checkout --quiet "$WANT"
  else
    g checkout --quiet -b "$WANT" "$TARGET"
  fi
  BRANCH="$WANT"
fi

AHEAD=0
# Only for a commit GitHub's main has (0.80.0 R-1): a commit made on the
# server itself is never built by a release install; it stops as diverged.
if [ -z "$REF" ] && [ "$(g rev-parse HEAD)" != "$(g rev-parse "$TARGET^{commit}")" ] \
   && g merge-base --is-ancestor "$TARGET" HEAD \
   && g merge-base --is-ancestor HEAD "origin/$WANT"; then
  # main's tip was deployed on purpose (--ref main) after the newest release.
  # Left as it is only when the portal really runs it: an earlier --ref
  # deploy that stopped before its rebuild left web on an older version, and
  # this used to exit 0 without rebuilding (0.80.0); that deploy is finished now.
  if [ "$FORCE" -eq 0 ] && running_is_current HEAD; then
    echo "The checkout ($OLD) is newer than $LABEL (deployed on purpose with --ref); leaving it." >&2
    stop 4 newer-than-release "It moves on with the next release, or run again with --ref main."
  fi
  echo "The checkout ($OLD) is newer than $LABEL (deployed on purpose with --ref), but the portal is running $(running_label): finishing that deploy. Rebuilding and restarting at $OLD."
  AHEAD=1
fi

if [ "$AHEAD" -eq 0 ] && ! g merge-base --is-ancestor HEAD "$TARGET"; then
  echo "The server's copy has commits that $LABEL doesn't; not overwriting them." >&2
  stop 7 diverged "Ask for help before going further (git log $TARGET..HEAD shows them)."
fi

[ "$AHEAD" -eq 1 ] || g merge --ff-only --quiet "$TARGET"
NEW="$(g rev-parse --short HEAD)"
[ "$AHEAD" -eq 0 ] || LABEL="commit $NEW (newer than $LABEL)"

if [ "$AHEAD" -eq 1 ]; then
  :  # rebuilt below
elif [ "$OLD" = "$NEW" ]; then
  echo "Already at $LABEL ($NEW)."
  if [ "$FORCE" -eq 0 ]; then
    # Task #91: the checkout alone is not enough. An update that stopped after
    # moving the code but before the rebuild leaves web on the old version;
    # "nothing to do" only when the running portal is this version too.
    if running_is_current HEAD; then
      echo "Nothing to do. Use --force to rebuild and restart anyway."
      echo "REASON: already-current"
      exit 0
    fi
    echo "But the portal is running $(running_label), not $NEW: an earlier update did not finish. Rebuilding and restarting."
  fi
else
  echo "==> Updated $OLD -> $NEW ($LABEL):"
  g log --oneline --no-decorate "$OLD..$NEW" | sed 's/^/    /'
  # Only documentation or the regression suite changed since what is running
  # (lib.sh DOCS_ONLY_RE, read whole: docs_only_between): nothing to restart.
  if [ "$FORCE" -eq 0 ] && docs_only_between "$OLD" "$NEW" && running_is_current "$NEW"; then
    echo "Only documentation changed; the running portal is unaffected."
    echo "Done: the portal code is at $NEW ($LABEL)."
    echo "REASON: docs-only"
    exit 0
  fi
fi

echo
START=$(date +%s)
bash "$APP_DIR/infra/poc/start-portal.sh"

# Task #91: done only when the web container reports the new version (it may
# still be starting: polled for UPDATE_VERIFY_SECONDS, default 180). Exit 3
# tells the agent the update ran but the old version is still serving.
echo "==> Checking that the portal now runs $NEW"
if ! wait_running_current HEAD "${UPDATE_VERIFY_SECONDS:-180}"; then
  echo "ERROR: the portal is still running $(running_label), not $NEW ($LABEL)." >&2
  echo "The update did not take effect; run this again, or see the messages above." >&2
  echo "REASON: not-running-new"
  exit 3
fi

echo
echo "Record counts (no personal data):"
"${COMPOSE[@]}" exec -T web python manage.py data_status 2>&1 | grep -v '"level"' || true
echo
echo "Done: the portal is running $NEW, $LABEL (update took $(( $(date +%s) - START ))s)."
echo "REASON: installed"
