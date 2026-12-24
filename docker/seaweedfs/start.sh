#!/bin/sh
# Local S3-compatible object store (decision: SeaweedFS replaces MinIO, whose
# images are no longer published). Production uses Cloudflare R2 instead.
#
# Writes an identities file from the environment (D-STORE, 0.65.0):
# * "hoa-app", the key web and worker use, may read, write, delete and list
#   objects in its own bucket only: no Admin, so it cannot create or delete
#   buckets, turn versioning off or change the bucket's settings;
# * "hoa-admin", the one-time setup key (create-bucket only: create the
#   bucket, turn versioning on, keep old versions 30 days), has Admin on that
#   bucket. Web and worker never get it.
# Anonymous access is denied because identities exist. A server whose .env
# has no admin key yet (installed before 0.65.0) gets one from
# start-portal.sh; until then only the app identity exists, without Admin.
set -eu
: "${S3_BUCKET:?}" "${S3_ACCESS_KEY_ID:?}" "${S3_SECRET_ACCESS_KEY:?}"
umask 077
# A value inside a JSON string: a quote or a backslash in a key stays itself.
json() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
APP_KEY=$(json "$S3_ACCESS_KEY_ID")
APP_SECRET=$(json "$S3_SECRET_ACCESS_KEY")
ADMIN=""
if [ -n "${S3_ADMIN_ACCESS_KEY_ID:-}" ] && [ -n "${S3_ADMIN_SECRET_ACCESS_KEY:-}" ]; then
  ADMIN_KEY=$(json "$S3_ADMIN_ACCESS_KEY_ID")
  ADMIN_SECRET=$(json "$S3_ADMIN_SECRET_ACCESS_KEY")
  ADMIN=$(cat <<JSON
,
    {
      "name": "hoa-admin",
      "credentials": [
        {"accessKey": "${ADMIN_KEY}", "secretKey": "${ADMIN_SECRET}"}
      ],
      "actions": ["Admin:${S3_BUCKET}"]
    }
JSON
)
fi
CONFIG="${S3_CONFIG_FILE:-/tmp/s3.json}"
cat > "$CONFIG" <<JSON
{
  "identities": [
    {
      "name": "hoa-app",
      "credentials": [
        {"accessKey": "${APP_KEY}", "secretKey": "${APP_SECRET}"}
      ],
      "actions": ["Read:${S3_BUCKET}", "Write:${S3_BUCKET}", "List:${S3_BUCKET}"]
    }${ADMIN}
  ]
}
JSON
# Volumes of 1 GB (SeaweedFS defaults to 30 GB). With -volume.max=0 the
# number of volumes is worked out from free disk space, so on a small disk
# the 30 GB default gave zero volumes and every upload failed with
# InternalError (POC, 2026-11).
exec weed server -dir=/data -ip.bind=0.0.0.0 -s3 -s3.port=8333 -s3.config="$CONFIG" \
  -master.volumeSizeLimitMB="${SEAWEEDFS_VOLUME_SIZE_MB:-1024}" -volume.max=0
