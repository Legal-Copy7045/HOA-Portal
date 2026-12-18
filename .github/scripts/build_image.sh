#!/usr/bin/env bash
# Builds the portal image from the Dockerfile with its Docker Hub images (the "# syntax=" frontend and
# every FROM) taken through Google's free Docker Hub mirror when it has them, the same tag or digest,
# else from Docker Hub (owner 2026-12-16; mirror_ref.sh). The Dockerfile itself keeps the Docker Hub
# references Dependabot bumps; a copy with the references swapped is built, never committed.
#   usage: bash .github/scripts/build_image.sh oak-creek-portal:ci
set -euo pipefail
tag="${1:?image tag}"
here="$(cd "$(dirname "$0")" && pwd)"
copy="$(mktemp "${RUNNER_TEMP:-/tmp}/Dockerfile.mirror.XXXXXX")"
trap 'rm -f "$copy"' EXIT
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ ^(#[[:space:]]*syntax=)([^[:space:]]+)(.*)$ ]]; then
    line="${BASH_REMATCH[1]}$(bash "$here/mirror_ref.sh" "${BASH_REMATCH[2]}")${BASH_REMATCH[3]}"
  elif [[ "$line" =~ ^([Ff][Rr][Oo][Mm][[:space:]]+)((--[^[:space:]]+[[:space:]]+)*)([^[:space:]\$]+)(.*)$ ]]; then
    image="${BASH_REMATCH[4]}"
    # A later stage built FROM an earlier one ("FROM base AS x") names no registry image.
    if ! grep -qiE "^FROM[[:space:]].*[[:space:]]AS[[:space:]]+${image}([[:space:]]|$)" Dockerfile; then
      image="$(bash "$here/mirror_ref.sh" "$image")"
    fi
    line="${BASH_REMATCH[1]}${BASH_REMATCH[2]}${image}${BASH_REMATCH[5]}"
  fi
  printf '%s\n' "$line"
done < Dockerfile > "$copy"
echo "build_image: base images:" >&2
grep -iE '^(# *syntax=|FROM )' "$copy" >&2
docker build -f "$copy" -t "$tag" .
