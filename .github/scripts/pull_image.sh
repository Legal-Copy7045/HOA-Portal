#!/usr/bin/env bash
# Pulls a Docker Hub image through Google's free Docker Hub mirror (mirror.gcr.io), falling back to
# Docker Hub when the mirror has not cached it or the pull fails (owner 2026-12-16: GitHub's runners
# were stopped by Docker Hub's pull limits; no account or secret). Prints the reference to run: the
# mirror's copy, pinned by the same digest, or the original. Which reference: mirror_ref.sh. Images
# from other registries are pulled as they are.
#   usage: ref="$(bash .github/scripts/pull_image.sh 'postgres:16.16-alpine@sha256:...')"
set -euo pipefail
image="${1:?image reference}"
mirror="$(bash "$(dirname "$0")/mirror_ref.sh" "$image")"
if [ "$mirror" != "$image" ]; then
  if docker pull -q "$mirror" >/dev/null 2>&1; then
    echo "$mirror"
    exit 0
  fi
  echo "pull_image: the mirror's copy did not pull, pulling from Docker Hub" >&2
fi
docker pull -q "$image" >/dev/null
echo "$image"
