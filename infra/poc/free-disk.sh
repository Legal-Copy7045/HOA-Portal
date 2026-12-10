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
# Never: volumes (database, files, backups), containers, networks, the base
# images pinned in the compose files (postgres, clamav, cloudflared, the file
# store: they carry no compose project label), or another project's images.
#
# Prints one plain "Freed ..." line at the end (bytes, measured as the change
# in free space where Docker keeps its data). Exit 0 even when an image could
# not be removed (it is listed as kept); exit 2 for a bad option.
set -euo pipefail

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,38p' "$0"; exit 0 ;;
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

# The build cache: a cap of CACHE_KEEP on what stays (unused entries go, oldest
# first). Chosen from this Docker's own help text, matching the flag as a whole
# word: where "docker buildx prune --help" lists --max-used-space (a maximum),
# "docker buildx prune ... --max-used-space"; otherwise "docker builder prune
# ... --keep-storage" (the same cap on older Docker). Never --reserved-space:
# it means "always keep at least this much", which is not a cap.
CACHE_LINE="$(docker system df --format '{{.Type}}: {{.Size}} ({{.Reclaimable}} reclaimable)' 2>/dev/null \
  | grep '^Build Cache' || true)"
if docker buildx prune --help 2>/dev/null | grep -Eq -- '--max-used-space([^A-Za-z0-9-]|$)'; then
  PRUNE=(buildx prune --force --all --max-used-space "$CACHE_KEEP")
else
  PRUNE=(builder prune --force --all --keep-storage "$CACHE_KEEP")
fi
if [ "$DRY_RUN" -eq 1 ]; then
  echo "Would trim Docker's build cache to $CACHE_KEEP${CACHE_LINE:+ (now ${CACHE_LINE#Build Cache: })}"
  echo "Dry run: nothing removed. $removed old portal image(s) would go; $kept kept."
  exit 0
fi
# Docker's own message is kept (not thrown away) so a refusal can be read: the last
# non-empty line, printable characters only, at most 160 of them. The script still
# exits 0 so the update that ran it succeeds; the Freed line below carries the reason.
CACHE_NOTE="build cache at most $CACHE_KEEP"
if PRUNE_OUT="$(docker "${PRUNE[@]}" 2>&1)"; then
  echo "Trimmed Docker's build cache to at most $CACHE_KEEP"
else
  REASON="$(printf '%s\n' "$PRUNE_OUT" | LC_ALL=C tr -cd '[:print:]\n' | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-160 || true)"
  REASON="${REASON:-Docker gave no reason}"
  echo "Docker's build cache was not trimmed: $REASON"
  CACHE_NOTE="build cache NOT trimmed ($REASON)"
fi

AFTER="$(free_bytes)"
FREED=0
if [ -n "$BEFORE" ] && [ -n "$AFTER" ] && [ "$AFTER" -gt "$BEFORE" ]; then
  FREED=$((AFTER - BEFORE))
fi
echo "Freed $(human "$FREED") ($FREED bytes): $removed old portal image(s) removed, $kept kept, $CACHE_NOTE.${AFTER:+ Free now: $(human "$AFTER").}"
[ "$failed" -eq 0 ] || echo "($failed image(s) Docker would not remove were left as they are.)"
exit 0
