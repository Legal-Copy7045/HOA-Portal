#!/usr/bin/env bash
# The reference to pull a Docker Hub image by, without pulling it: Google's free Docker Hub mirror
# (mirror.gcr.io, the same tag or digest) when the mirror has that manifest, else the original
# (owner 2026-12-16: GitHub's runners were stopped by Docker Hub's pull limits; no account or secret).
# For what cannot fall back by itself: a job service's image (asked in job "changes"), a Dockerfile's
# base and syntax images (build_image.sh) and the report-only Trivy scans. Images from other registries
# are printed as they are. One HEAD request to the mirror, 10 s at most, nothing else.
#   usage: ref="$(bash .github/scripts/mirror_ref.sh 'postgres:16.16-alpine@sha256:...')"
set -euo pipefail
image="${1:?image reference}"
name="${image%%@*}"
digest=""
[ "$name" != "$image" ] && digest="${image#*@}"
# The tag is after the last colon of the last path part (a registry's port is not a tag).
repo="$name" tag="latest"
last="${name##*/}"
if [[ "$last" == *:* ]]; then
  tag="${last##*:}" repo="${name%:*}"
fi
first="${repo%%/*}"
# Docker Hub images: no registry host in the first part ("postgres", "library/x", "user/x").
if [[ "$repo" == */* && ( "$first" == *.* || "$first" == *:* || "$first" == localhost ) ]]; then
  echo "$image"
  exit 0
fi
[[ "$repo" == */* ]] || repo="library/$repo"
if [ -n "$digest" ]; then
  ref="$digest" mirror="mirror.gcr.io/$repo@$digest"
else
  ref="$tag" mirror="mirror.gcr.io/$repo:$tag"
fi
# Only letters, digits and . _ - / : in what goes into the URL (the reference is a pin from this
# repository, but never build a request from anything else).
if [[ ! "$repo/$ref" =~ ^[A-Za-z0-9._/:-]+$ ]]; then
  echo "$image"
  exit 0
fi
accept="application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json"
accept="$accept,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json"
code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 --proto '=https' -I -H "Accept: $accept" \
  "https://mirror.gcr.io/v2/$repo/manifests/$ref" 2>/dev/null || true)"
if [ "$code" = 200 ]; then
  echo "$mirror"
else
  echo "mirror_ref: $image not on the mirror (HTTP ${code:-none}), using Docker Hub" >&2
  echo "$image"
fi
