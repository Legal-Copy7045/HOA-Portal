#!/usr/bin/env bash
# Pulls a Docker Hub image through Google's free Docker Hub mirror (mirror.gcr.io), falling back to
# Docker Hub when the mirror has not cached it (owner 2026-12-16: GitHub's runners were stopped by
# Docker Hub's pull limits; no account or secret). Prints the reference to run: the mirror's copy,
# pinned by the same digest, or the original. Images from other registries are pulled as they are.
#   usage: ref="$(bash .github/scripts/pull_image.sh 'postgres:16.16-alpine@sha256:...')"
set -euo pipefail
image="${1:?image reference}"
name="${image%%@*}"
digest=""
[ "$name" != "$image" ] && digest="${image#*@}"
repo="${name%%:*}"
first="${repo%%/*}"
# Docker Hub images: no registry host in the first part ("postgres", "library/x", "user/x").
if [[ "$repo" != */* || ( "$first" != *.* && "$first" != *:* && "$first" != localhost ) ]]; then
  [[ "$repo" == */* ]] || repo="library/$repo"
  if [ -n "$digest" ]; then
    mirror="mirror.gcr.io/$repo@$digest"
  else
    tag="latest"
    [[ "$name" == *:* ]] && tag="${name##*:}"
    mirror="mirror.gcr.io/$repo:$tag"
  fi
  if docker pull -q "$mirror" >/dev/null 2>&1; then
    echo "$mirror"
    exit 0
  fi
  echo "pull_image: not on the mirror, pulling from Docker Hub" >&2
fi
docker pull -q "$image" >/dev/null
echo "$image"
