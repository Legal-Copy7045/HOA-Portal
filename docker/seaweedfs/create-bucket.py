"""One-shot: set up the app's private bucket (the local SeaweedFS store).

Runs inside the app image (boto3 is already a dependency) as the one-time
setup step, with the store's admin key (D-STORE, 0.65.0): creates the bucket
if it does not exist, turns object versioning on (an overwritten or deleted
file keeps its earlier version) and keeps earlier versions 30 days. Web and
worker never get the admin key: theirs reads, writes, deletes and lists
objects in this one bucket only.

Without an admin key (a server installed before 0.65.0, until
start-portal.sh adds one) it only checks that the bucket exists with the
app's key, as before, and says that versioning was not set.
"""

import os
import sys
import time

import boto3
from botocore.exceptions import ClientError, EndpointConnectionError

# Earlier versions of a file are kept this many days after it is replaced or
# deleted, then the store removes them.
KEEP_OLD_VERSIONS_DAYS = 30

bucket = os.environ["S3_BUCKET"]
admin_id = os.environ.get("S3_ADMIN_ACCESS_KEY_ID", "")
admin_secret = os.environ.get("S3_ADMIN_SECRET_ACCESS_KEY", "")
admin = bool(admin_id and admin_secret)
client = boto3.client(
    "s3",
    endpoint_url=os.environ["S3_ENDPOINT_URL"],
    aws_access_key_id=admin_id if admin else os.environ["S3_ACCESS_KEY_ID"],
    aws_secret_access_key=admin_secret if admin else os.environ["S3_SECRET_ACCESS_KEY"],
    region_name=os.environ.get("S3_REGION", "us-east-1"),
)


def ensure_bucket() -> bool:
    for _attempt in range(30):
        try:
            client.head_bucket(Bucket=bucket)
            print(f"bucket {bucket} exists")
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("404", "NoSuchBucket"):
                client.create_bucket(Bucket=bucket)
                print(f"bucket {bucket} created")
                return True
            time.sleep(2)
        except EndpointConnectionError:
            time.sleep(2)
    return False


def ensure_versioning() -> None:
    state = client.get_bucket_versioning(Bucket=bucket).get("Status", "")
    if state != "Enabled":
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        print(f"bucket {bucket}: versioning turned on")
    else:
        print(f"bucket {bucket}: versioning is on")
    try:
        client.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "keep-old-versions-30-days",
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "NoncurrentVersionExpiration": {"NoncurrentDays": KEEP_OLD_VERSIONS_DAYS},
                    }
                ]
            },
        )
        print(f"bucket {bucket}: earlier versions kept {KEEP_OLD_VERSIONS_DAYS} days")
    except ClientError as exc:
        # Versioning stays on; old versions are then kept until removed by hand.
        print(
            f"bucket {bucket}: the store refused the old-versions rule "
            f"({exc.response['Error']['Code']}); earlier versions are kept",
            file=sys.stderr,
        )


if not ensure_bucket():
    print("object store not reachable", file=sys.stderr)
    sys.exit(1)
if admin:
    try:
        ensure_versioning()
    except ClientError as exc:
        # The portal still starts; System status's file store check is unaffected.
        print(
            f"bucket {bucket}: versioning could not be turned on ({exc.response['Error']['Code']})",
            file=sys.stderr,
        )
else:
    print(
        f"bucket {bucket}: versioning not set (no admin key in .env yet; start-portal.sh adds one)"
    )
sys.exit(0)
