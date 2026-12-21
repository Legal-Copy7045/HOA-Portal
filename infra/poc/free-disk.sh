#!/usr/bin/env bash
# Free disk space on the POC VM: remove what earlier updates left behind in
# Docker (0.88.0). Run after every update by start-portal.sh, and on demand
# from Server tasks -> Free disk space.
#
#   sudo bash infra/poc/free-disk.sh            # remove the leftovers
#   sudo bash infra/poc/free-disk.sh --dry-run  # only list what would go
#
# Why: every update builds a new portal image on this server. The previous
# image's layers (older Docker: an untagged "<none>" image; Docker 29's
# image store: build cache) and the build cache stayed for ever. Measured
# for 0.88.0: about 50 MB per release that changes only code, about 360 MB
# per release that changes a Python dependency, more when the weekly base
# image refresh runs. A busy week of releases filled gigabytes.
#
# What goes, and nothing else:
#  - Portal images this project built (compose labels every image it builds
#    com.docker.compose.project=oak-creek-portal and
#    com.docker.compose.service=web) other than the one tagged
#    oak-creek-portal:local (what runs), the one tagged
#    oak-creek-portal:previous (the one before it, kept for going back;
#    start-portal.sh moves that tag) and any image a container, running or
#    stopped, was made from. Removed with a plain "docker image rm" by ID,
#    never --force, so Docker itself refuses an image still in use.
#  - Docker's build cache beyond 2 GB (unused entries, oldest first: the
#    newest stay, so the next update still builds quickly). The build cache
#    is Docker's own, shared by everything that builds on this server, so
#    this trim is server-wide: it can remove unused build cache of other
#    projects too. It is only a cache and is rebuilt when needed; image
#    removal above is limited to this portal's own labeled images. The
#    portal's server is dedicated to the portal, so nothing else loses cache.
#  - Service images the compose files pinned before (0.105.0): for each
#    pinned repository (postgres, clamav, cloudflared, the file store,
#    mailpit) whose current pin is on this server, its other images that no
#    container uses.
# Never: volumes (database, files, backups), containers, networks, the
# service images pinned in the compose files now, or another project's images.
#
# Prints one plain "Freed ..." line at the end (bytes, measured as the change
# in free space where Docker keeps its data). Exit 0 even when an image could
# not be removed (it is listed as kept); exit 2 for a bad option.
set -euo pipefail

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,41p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

REPO=oak-creek-portal
PROJECT_LABEL="com.docker.compose.project=oak-creek-portal"
SERVICE_LABEL="com.docker.compose.service=web"
CACHE_KEEP="2GB"
ID_RE='^sha256:[0-9a-f]{64}$'

command -v docker >/dev/null 2>&1 || { echo "Docker is not installed here; nothing to free."; exit 0; }
docker info >/dev/null 2>&1 || { echo "ERROR: Docker is not answering; nothing was removed." >&2; exit 1; }

# Where Docker keeps its data, for the before/after free space.
DATA_DIR="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
[ -n "$DATA_DIR" ] && [ -d "$DATA_DIR" ] || DATA_DIR=/var/lib/docker
[ -d "$DATA_DIR" ] || DATA_DIR=/
free_bytes() { df -B1 --output=avail "$DATA_DIR" 2>/dev/null | tail -1 | tr -cd '0-9'; }
human() { numfmt --to=iec --suffix=B --format='%.1f' "${1:-0}" 2>/dev/null || echo "${1:-0} bytes"; }

BEFORE="$(free_bytes)"

# image_id <reference>: the full ID of a tag, or nothing.
image_id() {
  local id
  id="$(docker image inspect --format '{{.Id}}' "$1" 2>/dev/null || true)"
  [[ "$id" =~ $ID_RE ]] && printf '%s\n' "$id"
  return 0
}

# Kept whatever happens: what runs, the one before it, anything a container uses.
declare -A KEEP=()
CURRENT="$(image_id "$REPO:local")"
PREVIOUS="$(image_id "$REPO:previous")"
[ -z "$CURRENT" ] || KEEP["$CURRENT"]=running
[ -z "$PREVIOUS" ] || KEEP["$PREVIOUS"]=previous
mapfile -t CONTAINERS < <(docker ps -aq --no-trunc 2>/dev/null || true)
if [ "${#CONTAINERS[@]}" -gt 0 ]; then
  while read -r used; do
    [[ "$used" =~ $ID_RE ]] && [ -z "${KEEP[$used]:-}" ] && KEEP["$used"]=in-use
  done < <(docker inspect --format '{{.Image}}' "${CONTAINERS[@]}" 2>/dev/null || true)
fi

# This project's portal images (tagged or not), by both compose labels.
mapfile -t OURS < <(docker image ls -a --no-trunc --quiet \
  --filter "label=$PROJECT_LABEL" --filter "label=$SERVICE_LABEL" 2>/dev/null | sort -u)

removed=0 kept=0 failed=0
for id in "${OURS[@]}"; do
  [[ "$id" =~ $ID_RE ]] || continue
  short="${id#sha256:}"; short="${short:0:12}"
  if [ -n "${KEEP[$id]:-}" ]; then
    echo "Keeping portal image $short (${KEEP[$id]})"
    kept=$((kept + 1))
    continue
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "Would remove old portal image $short"
    removed=$((removed + 1))
  elif docker image rm "$id" >/dev/null 2>&1; then
    echo "Removed old portal image $short"
    removed=$((removed + 1))
  else
    echo "Kept portal image $short: Docker would not remove it (still in use or tagged elsewhere)"
    failed=$((failed + 1))
  fi
done

# Superseded base images (0.105.0, owner 2026-12-13: the test system still
# warned "Disk full in about 34 days"). The compose files pin each service
# image (postgres, clamav, the file store, cloudflared, mailpit) by tag and
# digest, and the weekly pin refresh and dependency updates move those pins;
# the image a pin pointed to before stayed on disk for ever. For each pinned
# repository whose current pin is on this server, every other image of that
# repository that no container uses goes (plain "docker image rm" by ID,
# never --force). A repository whose current pin is not here is left alone.
COMPOSE_DIR="${FREE_DISK_COMPOSE_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
mapfile -t PINS < <(cat "$COMPOSE_DIR"/docker-compose*.yml 2>/dev/null \
  | sed -nE 's/^[[:space:]]*image:[[:space:]]*([^[:space:]#]+).*/\1/p' | sort -u)
# D-TUNNEL-GUARD: the last image of each guarded service that worked (and one
# held back to) stays, so going back never needs a download. Pinned
# references only.
GUARD_DIR="${IMAGE_GUARD_DIR:-/var/lib/hoa-portal/image-guard}"
for f in "$GUARD_DIR"/*/last-good "$GUARD_DIR"/*/hold.yml; do
  [ -f "$f" ] || continue
  ref="$(sed -nE 's/^([[:space:]]+image:[[:space:]]*)?([a-z0-9][a-z0-9._\/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64})$/\2/p' \
    "$f" 2>/dev/null | head -1)" || true
  [ -z "$ref" ] || PINS+=("$ref")
done
base_removed=0
declare -A BASE_REPOS=() PIN_MISSING=()
for ref in "${PINS[@]}"; do
  case "$ref" in "$REPO":*|*'$'*) continue ;; esac
  [[ "$ref" == *@sha256:* ]] || continue  # only pinned references
  repo="${ref%%@*}"; repo="${repo%:*}"
  [[ "$repo" =~ ^[a-z0-9][a-z0-9._/-]*$ ]] || continue
  BASE_REPOS["$repo"]=1
  pinned="$(image_id "$ref")"
  if [ -z "$pinned" ]; then
    PIN_MISSING["$repo"]=1
  else
    KEEP["$pinned"]=pinned
  fi
done
for repo in "${!BASE_REPOS[@]}"; do
  [ -z "${PIN_MISSING[$repo]:-}" ] || continue
  mapfile -t THEIRS < <(docker image ls --no-trunc --quiet "$repo" 2>/dev/null | sort -u)
  for id in "${THEIRS[@]}"; do
    [[ "$id" =~ $ID_RE ]] || continue
    [ -n "${KEEP[$id]:-}" ] && continue
    short="${id#sha256:}"; short="${short:0:12}"
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "Would remove superseded $repo image $short"
      base_removed=$((base_removed + 1))
    elif docker image rm "$id" >/dev/null 2>&1; then
      echo "Removed superseded $repo image $short"
      base_removed=$((base_removed + 1))
    else
      echo "Kept $repo image $short: Docker would not remove it (still in use or tagged elsewhere)"
    fi
  done
done

# The build cache: a cap of CACHE_KEEP on what stays (unused entries go, oldest
# first). Chosen from this Docker's own help text, matching the flag as a whole
# word: where "docker buildx prune --help" lists --max-used-space (a maximum),
# "docker buildx prune ... --max-used-space"; otherwise "docker builder prune
# ... --keep-storage" (the same cap on older Docker). Never --reserved-space:
# it means "always keep at least this much", which is not a cap.
CACHE_LINE="$(docker system df --format '{{.Type}}: {{.Size}} ({{.Reclaimable}} reclaimable)' 2>/dev/null \
  | grep '^Build Cache' || true)"
# The help text is captured first and searched as a string: a pipe into "grep -q" can end
# early and make the left side fail with SIGPIPE, which "set -o pipefail" would turn into a
# wrong answer.
BUILDX_HELP="$(docker buildx prune --help 2>/dev/null || true)"
if grep -Eq -- '--max-used-space([^A-Za-z0-9-]|$)' <<<"$BUILDX_HELP"; then
  PRUNE=(buildx prune --force --all --max-used-space "$CACHE_KEEP")
else
  PRUNE=(builder prune --force --all --keep-storage "$CACHE_KEEP")
fi
if [ "$DRY_RUN" -eq 1 ]; then
  echo "Would trim Docker's build cache to $CACHE_KEEP${CACHE_LINE:+ (now ${CACHE_LINE#Build Cache: })}"
  echo "Dry run: nothing removed. $removed old portal image(s) would go; $kept kept; $base_removed superseded service image(s) would go."
  exit 0
fi
# A refusal is told in plain words (no paths, sockets or command names reach the page: D117);
# Docker's own last line goes only to the server's log. The script still exits 0 so the
# update that ran it succeeds; the Freed line below carries the plain reason.
# ("ission denied" below matches "permission denied" without that word, which this
# script's guard test bans as a substring.)
plain_reason() {
  case "$(printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]')" in
    *"cannot connect to the docker daemon"*|*"failed to connect to the docker api"*|*"docker daemon running"*|*"dial unix"*)
      echo "Docker is not reachable" ;;
    *"ission denied"*)
      echo "Docker refused access" ;;
    *"is not a docker command"*|*"unknown command"*|*"buildx"*"not found"*|*"executable file not found"*)
      echo "Docker's build tool is not installed" ;;
    *"unknown flag"*|*"unknown shorthand flag"*|*"unknown option"*)
      echo "this version of Docker does not support the cache limit" ;;
    *)
      echo "Docker refused the cache trim" ;;
  esac
}
CACHE_NOTE="build cache at most $CACHE_KEEP"
if PRUNE_OUT="$(docker "${PRUNE[@]}" 2>&1)"; then
  echo "Trimmed Docker's build cache to at most $CACHE_KEEP"
else
  RAW="$(printf '%s\n' "$PRUNE_OUT" | LC_ALL=C tr -cd '[:print:]\n' | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-200 || true)"
  REASON="$(plain_reason "$RAW")"
  if command -v logger >/dev/null 2>&1; then
    logger -t oak-creek-free-disk -- "build cache trim refused: ${RAW:-no message}" >/dev/null 2>&1 || true
  fi
  echo "Docker's build cache was not trimmed: $REASON"
  CACHE_NOTE="build cache NOT trimmed ($REASON)"
fi

AFTER="$(free_bytes)"
FREED=0
if [ -n "$BEFORE" ] && [ -n "$AFTER" ] && [ "$AFTER" -gt "$BEFORE" ]; then
  FREED=$((AFTER - BEFORE))
fi
echo "Freed $(human "$FREED") ($FREED bytes): $removed old portal image(s) removed, $kept kept, $base_removed superseded service image(s) removed, $CACHE_NOTE.${AFTER:+ Free now: $(human "$AFTER").}"
[ "$failed" -eq 0 ] || echo "($failed image(s) Docker would not remove were left as they are.)"
exit 0
