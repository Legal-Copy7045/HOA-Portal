#!/usr/bin/env bash
# Move the portal on the POC VM to the latest release and restart it, in one go.
#
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh                # the newest release tag (v<VERSION>)
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --force        # rebuild and restart anyway
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --ref <branch> # deploy a branch's tip on purpose
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --preview-tag preview/0.90.0-1
#        # a preview of the next release (D198): a test system only, never the
#        # production stage; only a preview/<version>-<n> tag that exists on
#        # GitHub and is on a claude/integ-* branch there. It runs on the local
#        # branch "preview"; the plain command afterwards goes back to the release.
#        # --preview-commit <40 hex> also refuses a tag that moved since it was chosen.
#   sudo bash /opt/hoa-portal/infra/poc/update-portal.sh --release-commit <40 hex>
#        # that release and no newer one: the agent passes the release it checked
#        # (test-first hours, quiet time), so one tagged meanwhile waits its turn.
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
#   4 newer-than-release, unfinished-newer   5 github-unreachable   6 local-edits
#   7 diverged             8 no-release           9 checkout-broken, folder-name
#   10 preview-refused (the production stage)   11 preview-missing
#   12 preview-not-integration  13 tag-moved (a release tag now at other code)
#   14 service-down (new version up, a required service is not)
#   15 release-gone (--release-commit names no release on main)
#   17 half-restored (a restore did not finish; restore-portal.sh first)
#   18 backup-failed (the backup taken before a release that changes the database)
#   19 key-refused (GitHub doesn't accept this server's key), github-identity
#   2 a bad option; anything else: a step failed (see the messages above it).
set -euo pipefail
trap 'echo "ERROR: update-portal.sh stopped at line $LINENO (exit $?)." >&2' ERR

FORCE=0
REF=""
PREVIEW=""
PREVIEW_COMMIT=""
RELEASE_COMMIT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1 ;;
    --ref)
      [ $# -ge 2 ] || { echo "--ref needs a branch name." >&2; exit 2; }
      REF="$2"; shift ;;
    --preview-tag)
      [ $# -ge 2 ] || { echo "--preview-tag needs a tag name." >&2; exit 2; }
      PREVIEW="$2"; shift ;;
    --preview-commit)
      [ $# -ge 2 ] || { echo "--preview-commit needs a commit." >&2; exit 2; }
      PREVIEW_COMMIT="$2"; shift ;;
    --release-commit)
      [ $# -ge 2 ] || { echo "--release-commit needs a commit." >&2; exit 2; }
      RELEASE_COMMIT="$2"; shift ;;
    -h|--help) sed -n '2,38p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done
# A branch name only: letters, digits and . _ / - (never an option or a revision expression).
if [ -n "$REF" ] && { ! [[ "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$ ]] || [[ "$REF" == *..* ]]; }; then
  echo "Not a branch name: $REF" >&2; exit 2
fi
# A preview tag only (D198): preview/<version>-<n>, never a branch, never with --ref.
if [ -n "$PREVIEW" ] && ! [[ "$PREVIEW" =~ ^preview/[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-[0-9]{1,4}$ ]]; then
  echo "Not a preview tag: $PREVIEW" >&2; exit 2
fi
if [ -n "$PREVIEW_COMMIT" ] && { [ -z "$PREVIEW" ] || ! [[ "$PREVIEW_COMMIT" =~ ^[0-9a-f]{40}$ ]]; }; then
  echo "--preview-commit takes a full commit, with --preview-tag." >&2; exit 2
fi
if [ -n "$PREVIEW" ] && [ -n "$REF" ]; then
  echo "--ref and --preview-tag do not go together." >&2; exit 2
fi

if [ -n "$RELEASE_COMMIT" ] && { [ -n "$REF$PREVIEW" ] || ! [[ "$RELEASE_COMMIT" =~ ^[0-9a-f]{40}$ ]]; }; then
  echo "--release-commit takes a full commit, without --ref or --preview-tag." >&2; exit 2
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
# D198: never a preview on the production stage (an empty stage is production).
if [ -n "$PREVIEW" ]; then
  STAGE="$(env_stage .env)"
  preview_allowed "$STAGE" \
    || stop 10 preview-refused "Refusing: previews are never installed on the production site."
fi


# One update at a time, the agent's or one started by hand: a second would move the
# checkout under the first, which then takes the other's release for its own.
update_lock="$(root_lock_file update "$APP_DIR/.git")" || exit 1
exec 7<"$update_lock"
flock -n 7 || stop 16 update-running "Another update of the portal is still running; nothing was changed."
! half_restored || stop 17 half-restored "Refusing: $(half_restored_words)"

# First, even when there is nothing to install (D91): plain `docker compose`
# here uses both compose files, and cloudflared is on the edge network only
# (security review E3/E9).
COMPOSE=(docker compose --project-directory "$APP_DIR" -f docker-compose.yml -f docker-compose.tunnel.yml)
image_holds_apply  # D-TUNNEL-GUARD: a held-back image stays held back
if [ -f .env ]; then
  ensure_compose_file .env
  rc=0
  ensure_app_dir .env "$APP_DIR" || rc=$?
  [ "$rc" -ne 9 ] || stop 9 folder-name "The portal's folder needs another name (above)."
  [ "$rc" -eq 0 ] || exit 1  # .env could not be written
fi
cloudflared_edge_only

# key_stop <git's output>: an answer that trying again can't change (D-CODE-KEY).
key_stop() {
  case "$(code_key_answer "$1")" in
    refused) stop 19 key-refused "GitHub doesn't accept this server's key for the code." ;;
    mismatch) stop 19 github-identity "The server that answered is not the GitHub this server knows; nothing was fetched." ;;
  esac
}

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

OLD="$(g rev-parse --short HEAD)"
if [ -n "$PREVIEW" ]; then
  # D198: the tag must exist on GitHub now and be on an integration branch
  # there; the checkout moves to it on the local branch "preview" (main is
  # left at the release, so the plain update goes back to it).
  echo "==> Fetching the preview $PREVIEW (now at $OLD on $BRANCH)"
  REFS=""
  GIT_SAID="$(mktemp)"
  trap 'rm -f "$GIT_SAID"' EXIT
  for attempt in 1 2 3 4; do
    if REFS="$(g ls-remote --tags origin 'refs/tags/preview/*' 2>"$GIT_SAID")"; then break; fi
    cat "$GIT_SAID" >&2
    key_stop "$(cat "$GIT_SAID")"
    [ "$attempt" -lt 4 ] || stop 5 github-unreachable "Could not reach GitHub after 4 tries."
    sleep $((attempt * 2))
  done
  PREVIEW_SHA="$(preview_sha_from_refs "$PREVIEW" <<<"$REFS")" \
    || stop 11 preview-missing "Refusing: $PREVIEW is not a preview on GitHub (it may have been replaced)."
  # The commit the person saw (the portal copies it from the agent's check):
  # a tag moved since then is not installed.
  if [ -n "$PREVIEW_COMMIT" ] && [ "$PREVIEW_COMMIT" != "$PREVIEW_SHA" ]; then
    stop 11 preview-missing "Refusing: $PREVIEW has changed on GitHub since it was chosen; check again."
  fi
  preview_fetch "$PREVIEW" || stop 5 github-unreachable "Could not fetch $PREVIEW from GitHub."
  preview_verified "$PREVIEW" "$PREVIEW_SHA" \
    || stop 12 preview-not-integration "Refusing: $PREVIEW is not on an integration branch on GitHub."
  LABEL="preview $PREVIEW"
  if [ "$BRANCH" != "$PREVIEW_BRANCH" ]; then
    echo "==> Switching the checkout from $BRANCH to the preview (main stays at its release)"
  fi
  g checkout --quiet -B "$PREVIEW_BRANCH" "$PREVIEW_SHA"
  BRANCH="$PREVIEW_BRANCH"
else
# Releases are tags on main; --ref follows the named branch instead.
WANT="${REF:-main}"
echo "==> Fetching $WANT and the release tags (now at $OLD on $BRANCH)"
for attempt in 1 2 3 4; do
  if FETCH_OUT="$(g fetch --tags origin "$WANT" 2>&1)"; then break; fi
  printf '%s\n' "$FETCH_OUT" >&2
  # 0.118 review EXP-001: a release tag moved on GitHub fails the fetch.
  MOVED="$(clobbered_tag "$FETCH_OUT")"
  [ -z "$MOVED" ] || stop 13 tag-moved "Refusing: $MOVED on GitHub points at different code than when this server first saw it."
  key_stop "$FETCH_OUT"
  [ "$attempt" -lt 4 ] || stop 5 github-unreachable "Could not reach GitHub after 4 tries."
  sleep $((attempt * 2))
done

if [ -z "$REF" ]; then
  TAG="$(g tag --merged "origin/main" --list 'v*' | pick_release_tag)" || {
    echo "No release tag (v<MAJOR>.<MINOR>.<PATCH>) on main yet; nothing to install." >&2
    stop 8 no-release "Deploy main's tip on purpose with --ref main."
  }
  if [ -n "$RELEASE_COMMIT" ] && [ "$(g rev-parse "$TAG^{commit}")" != "$RELEASE_COMMIT" ]; then
    TAG="$(g tag --merged "origin/main" --points-at "$RELEASE_COMMIT" --list 'v*' 2>/dev/null | pick_release_tag)" \
      || stop 15 release-gone "Refusing: the release that was checked (${RELEASE_COMMIT:0:12}) is not a release on GitHub's main."
    echo "A newer release came out meanwhile; installing $TAG, the one that was checked."
  fi
  while :; do
    # A fetch keeps a tag GitHub no longer has: a release taken back is not installed (#524),
    # nor by an update run by hand, which goes on to the newest one still there (#580).
    REMOTE="$(g ls-remote --tags origin "refs/tags/$TAG")" || stop 5 github-unreachable "Could not ask GitHub about $TAG."
    [ -z "$REMOTE" ] || break
    tag_commit_known "$TAG" "$(g rev-parse "$TAG^{commit}")" "${TAG_SEEN_FILE:-/var/lib/hoa-portal/release-tags}" \
      || stop 13 tag-moved "Refusing: $TAG points at different code than when this server first saw it."
    # Here too, or the next check would offer it again. A tag that comes back is compared
    # with the commit it had (the seen tags above), like any other.
    g tag -d "$TAG" >/dev/null 2>&1 || true
    [ -z "$RELEASE_COMMIT" ] || stop 15 release-gone "Refusing: the release that was checked ($TAG) is no longer on GitHub."
    echo "$TAG was taken back on GitHub: not installed."
    GONE="$TAG"
    TAG="$(g tag --merged "origin/main" --list 'v*' | pick_release_tag)" \
      || stop 8 no-release "No other release on GitHub's main; nothing to install."
    [ "$TAG" != "$GONE" ] || stop 9 checkout-broken "Could not remove the tag $GONE from this checkout."
  done
  TARGET="$TAG"
  LABEL="release $TAG"
  # Aikido #31: a release tag this machine saw at another commit has moved.
  tag_commit_known "$TAG" "$(g rev-parse "$TAG^{commit}")" "${TAG_SEEN_FILE:-/var/lib/hoa-portal/release-tags}" \
    || stop 13 tag-moved "Refusing: $TAG points at different code than when this server first saw it."
else
  TARGET="origin/$REF"
  LABEL="branch $REF (not a release)"
fi

if [ "$BRANCH" != "$WANT" ]; then
  echo "==> Switching the checkout from $BRANCH to $WANT"
  if g show-ref --verify --quiet "refs/heads/$WANT"; then
    g checkout --quiet "$WANT"
    # 0.91.2 (D206, owner): coming back from another branch, Install puts on
    # exactly the release it showed. A local main left ahead of it by an
    # earlier deploy of main's tip (commits GitHub's main has) moves back to
    # the release; the next release then comes as any update does. A commit
    # GitHub's main lacks is never moved: the diverged check below stops.
    if [ -z "$REF" ] && [ "$(g rev-parse HEAD)" != "$(g rev-parse "$TARGET^{commit}")" ] \
       && g merge-base --is-ancestor "$TARGET" HEAD \
       && g merge-base --is-ancestor HEAD "origin/$WANT"; then
      echo "==> Local $WANT was ahead of $LABEL (an earlier deploy of its tip); moving it to the release"
      g reset --quiet --keep "$TARGET"
    fi
  else
    g checkout --quiet -b "$WANT" "$TARGET"
  fi
  BRANCH="$WANT"
fi
fi

AHEAD=0
DOWN=""
HERE="$(g rev-parse --short HEAD)"  # after a switch (from a preview, D198) not $OLD
# Only for a commit GitHub's main has (0.80.0 R-1): a commit made on the
# server itself is never built by a release install; it stops as diverged.
# Not for a preview (D198): it is checked out above, never merged.
if [ -z "${PREVIEW:-}" ] && [ -z "$REF" ] && [ "$(g rev-parse HEAD)" != "$(g rev-parse "$TARGET^{commit}")" ] \
   && g merge-base --is-ancestor "$TARGET" HEAD \
   && g merge-base --is-ancestor HEAD "origin/$WANT"; then
  # main's tip was deployed on purpose (--ref main) after the newest release.
  # A pinned install puts on that release or nothing: never a rebuild of the newer code,
  # and never a step back over a database it may already have changed (#524).
  if [ -n "$RELEASE_COMMIT" ]; then
    if ! running_is_current HEAD || ! DOWN="$(portal_services_down)" || [ -n "$DOWN" ]; then
      stop 4 unfinished-newer "The checkout ($HERE) is newer than $LABEL, the release that was checked, but the portal runs $(running_label)${DOWN:+ and not every service is running ($DOWN)}; nothing was installed. Finish that deploy with update-portal.sh --ref main on the server."
    fi
    stop 4 newer-than-release "The checkout ($HERE) is newer than $LABEL, the release that was checked; nothing was installed. It moves on with the next release, or run update-portal.sh --ref main on the server."
  fi
  # Left as it is only when the portal really runs it: an earlier --ref
  # deploy that stopped before its rebuild left web on an older version, and
  # this used to exit 0 without rebuilding (0.80.0); that deploy is finished now.
  if [ "$FORCE" -eq 0 ] && running_is_current HEAD && DOWN="$(portal_services_down)" && [ -z "$DOWN" ]; then
    if BACK="$(release_taken_back "$(g rev-parse HEAD)" "${TAG_SEEN_FILE:-/var/lib/hoa-portal/release-tags}")"; then
      stop 15 release-gone "The portal runs $BACK, a release that was taken back on GitHub. Nothing was installed: going back to $LABEL could leave a database it can't read. The next release goes on over it."
    fi
    echo "The checkout ($HERE) is newer than $LABEL (deployed on purpose with --ref); leaving it." >&2
    stop 4 newer-than-release "It moves on with the next release, or run again with --ref main."
  fi
  # An update to a release GitHub has since taken back, stopped halfway: never finished (#580).
  if ! running_is_current HEAD && BACK="$(release_taken_back "$(g rev-parse HEAD)" "${TAG_SEEN_FILE:-/var/lib/hoa-portal/release-tags}")"; then
    stop 15 release-gone "The checkout is at $BACK, a release that was taken back on GitHub; the portal runs $(running_label) and nothing was installed. The next release goes on over it, or run update-portal.sh --ref main on the server."
  fi
  echo "The checkout ($HERE) is newer than $LABEL (deployed on purpose with --ref), but the portal is running $(running_label)${DOWN:+, and not every service is running ($DOWN)}: finishing that deploy. Rebuilding and restarting at $HERE."
  AHEAD=1
fi

if [ -z "${PREVIEW:-}" ] && [ "$AHEAD" -eq 0 ] && ! g merge-base --is-ancestor HEAD "$TARGET"; then
  echo "The server's copy has commits that $LABEL doesn't; not overwriting them." >&2
  stop 7 diverged "Ask for help before going further (git log $TARGET..HEAD shows them)."
fi

# A release that changes the database (it brings or changes a migration) gets a backup of the
# portal as it is first, before the code moves (review 2026-12-25): the way back from a
# migration that fails or converts something wrongly is then minutes old, not last night's.
# Nothing for a person to do; a backup that fails stops the update with nothing changed,
# unless the web site was down already (the update may be its repair); a stopped database skips it
# (when only its off-site copy fails, the update warns and goes on).
# (A preview is checked out further up and is only ever a test system's.)
if [ -z "${PREVIEW:-}" ] && [ "$AHEAD" -eq 0 ] && [ "${HOA_UPDATE_BACKUP:-1}" != "0" ]; then
  MIGRATIONS="$(g diff --name-only HEAD "$TARGET" -- '*/migrations/*.py')"
  if [ -n "$MIGRATIONS" ] && ! backup_can_run; then
    echo "This release changes the database, but the database is not running, so no backup can be taken first; going on (the nightly backup is the way back)."
  elif [ -n "$MIGRATIONS" ]; then
    echo "==> This release changes the database: taking a backup of the portal as it is first"
    # Asked before the backup: a web site that stops answering during it is no reason to go on.
    WEB_WAS_DOWN=0
    if web_is_down; then WEB_WAS_DOWN=1; fi
    PRE_OUT="$(bash "$APP_DIR/infra/poc/backup.sh" --before-update 2>&1)" || {
      printf '%s\n' "$PRE_OUT" | tail -5 >&2
      # With the web site down, the update may be its repair: it goes on.
      [ "$WEB_WAS_DOWN" -eq 1 ] ||
        stop 18 backup-failed "The backup before the update failed, so nothing was installed."
      PRE_FAILED=1
    }
    if [ -n "${PRE_FAILED:-}" ]; then
      echo "    The backup before the update failed while the web site is not running; going on (the nightly backup is the way back)."
    else
      PRE_STAMP="$(sed -n 's|^Backup done: .*/||p' <<<"$PRE_OUT" | tail -1)"
      echo "    Backup before the update: ${PRE_STAMP:-taken} (Restore from a backup lists it)."
    fi
  fi
fi

[ -n "${PREVIEW:-}" ] || [ "$AHEAD" -eq 1 ] || g merge --ff-only --quiet "$TARGET"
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
    DOWN="$(portal_services_down)"
    if running_is_current HEAD && [ -z "$DOWN" ]; then
      echo "Nothing to do. Use --force to rebuild and restart anyway."
      echo "REASON: already-current"
      exit 0
    fi
    if [ -n "$DOWN" ] && running_is_current HEAD; then
      echo "But not every service is running ($DOWN): an earlier update did not finish. Rebuilding and restarting."
    else
      echo "But the portal is running $(running_label), not $NEW: an earlier update did not finish. Rebuilding and restarting."
    fi
  fi
else
  echo "==> Updated $OLD -> $NEW ($LABEL):"
  g log --oneline --no-decorate "$OLD..$NEW" | sed 's/^/    /'
  # Only documentation or the regression suite changed since what is running
  # (lib.sh DOCS_ONLY_RE, read whole: docs_only_between): nothing to restart.
  if [ "$FORCE" -eq 0 ] && docs_only_between "$OLD" "$NEW" && running_is_current "$NEW" \
     && [ -z "$(portal_services_down)" ]; then
    echo "Only documentation changed; the running portal is unaffected."
    echo "Done: the portal code is at $NEW ($LABEL)."
    echo "REASON: docs-only"
    exit 0
  fi
fi

echo
START=$(date +%s)
START_RC=0
bash "$APP_DIR/infra/poc/start-portal.sh" || START_RC=$?
# 14: started, but a required service is not running; told apart below.
if [ "$START_RC" -ne 0 ] && [ "$START_RC" -ne 14 ]; then
  echo "ERROR: starting the portal failed (exit $START_RC); see the messages above." >&2
  exit "$START_RC"
fi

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
# Looked at again: a service may only have been slow to start.
DOWN=""
[ "$START_RC" -eq 0 ] || DOWN="$(portal_services_down)"
[ -z "$DOWN" ] || stop 14 service-down "The new version is up, but not every service is running: $DOWN."

echo
echo "Record counts (no personal data):"
"${COMPOSE[@]}" exec -T web python manage.py data_status 2>&1 | grep -v '"level"' || true
echo
echo "Done: the portal is running $NEW, $LABEL (update took $(( $(date +%s) - START ))s)."
echo "REASON: installed"
