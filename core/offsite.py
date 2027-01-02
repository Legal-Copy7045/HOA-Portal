"""Off-site backup bucket (e.g. Cloudflare R2 with a bucket lock).

Backups reach the bucket already encrypted on the VM (infra/poc/backup.sh),
under ``backups/<stamp>-<file>``. The bucket is meant to carry a lock rule on
``backups/`` so nothing there can be deleted or overwritten for a set number
of days, even with valid keys; ``lock_probe`` proves that. Errors report the
store's error code only, never messages, keys or URLs.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import hashlib
import re
import uuid

from django.db import transaction
from django.utils import timezone

PREFIX = "backups/"
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,120}")
# backup.sh names files "<YYYY-MM-DDTHHMMZ>-<file>".
STAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{4}Z)-")
BACKUP_FILES = ("db.dump.enc", "files.tar.enc", "SHA256SUMS", "HMAC-SHA256")
EXTRA_FILES = ("APP_VERSION", "MANIFEST.json")
# On a safety backup taken before a restore: never removed by the retention counts.
KEEP_FILE = "KEEP"


class OffsiteError(Exception):
    pass


# The worker's answer to "Turn on object lock" (D-KEYS: it holds the write key).
LOCK_RESULT_KEY = "offsite:lock-result"


# The settings a clean-up started with: storage changed while it runs is never given
# the rest of the other one's list (#590).
_HELD: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "offsite_held", default=None
)
_SETTINGS = tuple(
    f"BACKUP_S3_{name}"
    for name in (
        "BUCKET",
        "ENDPOINT_URL",
        "REGION",
        "ACCESS_KEY_ID",
        "SECRET_ACCESS_KEY",
        "READ_BUCKET",
        "READ_ENDPOINT_URL",
        "READ_REGION",
        "READ_ACCESS_KEY_ID",
        "READ_SECRET_ACCESS_KEY",
    )
)


@contextlib.contextmanager
def same_storage():
    """Read the settings once, for all that runs inside (the worker only: it opens keys)."""
    token = _HELD.set({name: _setting(name) for name in _SETTINGS})
    try:
        yield
    finally:
        _HELD.reset(token)


def _setting(name: str) -> str:
    held = _HELD.get()
    if held is not None:
        return held[name]
    # Keys and connections (D136), else the server's .env (setup-offsite-backups.sh).
    from django.conf import settings

    from core import credentials

    if name in credentials.NAMES:
        return credentials.get(name) or ""
    # The recovery kit's copy in a new server's .env (D137): server-only.
    return getattr(settings, name, "") or ""


def bucket() -> str:
    # On a new server, before the database is back, only the recovery kit's
    # copy in .env names the bucket (D137, BACKUP_S3_READ_*).
    return _setting("BACKUP_S3_BUCKET") or _setting("BACKUP_S3_READ_BUCKET")


LOCK_BEAT = "offsite_lock"
LOCK_FOR = "offsite_lock_for_"  # + which bucket the proof is of
LOCK_UNPROVEN = "offsite_lock_unproven"  # the last check could not tell


def lock_place() -> str:
    """The storage in use, as a proof names it. Taken before a check starts:
    the settings may change while it runs."""
    where = f"{endpoint()}|{bucket()}"
    return LOCK_FOR + hashlib.sha256(where.encode()).hexdigest()[:12]


def record_lock_check(locked: bool | None, place: str) -> None:
    """Keep the result of a lock check of ``place`` (``lock_place``): proven, not
    locked, or (None) one that could not tell, which leaves the last proof and
    says so. The day and the place are written together, one check at a time."""
    from core.locks import lock
    from core.models import Heartbeat

    now = timezone.now()
    if locked is None:
        Heartbeat.objects.update_or_create(name=LOCK_UNPROVEN, defaults={"at": now})
        return
    with transaction.atomic():
        lock(Heartbeat, LOCK_BEAT)
        Heartbeat.objects.filter(name__startswith=LOCK_BEAT).delete()
        if locked:
            for name in (LOCK_BEAT, place):
                Heartbeat.objects.create(name=name, at=now)


def lock_proof() -> tuple[datetime.datetime | None, bool]:
    """(when this bucket's lock was last proven, whether a later check could
    not tell). A proof of another bucket, used before, counts for nothing; one
    from before the bucket was kept with it (0.171.3) counts."""
    from core.models import Heartbeat

    beats = dict(Heartbeat.objects.filter(name__startswith=LOCK_BEAT).values_list("name", "at"))
    of = [name for name in beats if name.startswith(LOCK_FOR)]
    at = beats.get(LOCK_BEAT) if not of or lock_place() in of else None
    return at, LOCK_UNPROVEN in beats


def endpoint() -> str:
    return _setting("BACKUP_S3_ENDPOINT_URL") or _setting("BACKUP_S3_READ_ENDPOINT_URL")


def region() -> str:
    return _setting("BACKUP_S3_REGION") or _setting("BACKUP_S3_READ_REGION") or "auto"


def configured() -> bool:
    from core import environment

    # The test box (D132) reaches the bucket only for test-copies/ (the masked
    # copy and its heartbeat): its own backups, drills and DR tests never go
    # off-site, so nothing of the test box lands next to production's backups.
    if environment.is_test():
        return False
    return bool(bucket())


def read_only_configured() -> bool:
    """The bucket's read-only key is saved (D137)."""
    return bool(
        configured()
        and _setting("BACKUP_S3_READ_ACCESS_KEY_ID")
        and _is_set("BACKUP_S3_READ_SECRET_ACCESS_KEY")
    )


def can_upload() -> bool:
    """The bucket and its write key are here. A new server has only the recovery kit's
    read-only key until its data is back."""
    return bool(
        configured()
        and _setting("BACKUP_S3_ACCESS_KEY_ID")
        and _is_set("BACKUP_S3_SECRET_ACCESS_KEY")
    )


def _is_set(name: str) -> bool:
    """Whether a secret is there, without opening it: web cannot open the
    bucket's keys (worker only, D-KEYS)."""
    from django.conf import settings

    from core import credentials

    if name in credentials.NAMES and credentials.is_set(name):
        return True
    if name == "BACKUP_S3_READ_SECRET_ACCESS_KEY":
        # Set in .env (the recovery kit's copy, D137): web is told only that.
        return bool(getattr(settings, "BACKUP_S3_READ_SECRET_SET", False))
    return bool(getattr(settings, name, ""))


def _client(read_only: bool = False):
    """The write key's client; ``read_only``: the read-only key's (D137),
    which listing and downloading use whenever it is saved."""
    if not configured():
        raise OffsiteError("No off-site bucket configured (Keys and connections).")
    return _make_client(read_only)


def test_copy_client():
    """The bucket's client for the masked copy's ``test-copies/`` folder
    (D132): on production and on the test box alike (where ``configured()``
    is False, so its backups never go off-site)."""
    if not bucket():
        raise OffsiteError("No bucket configured for the masked copy.")
    return _make_client(False)


def _make_client(read_only: bool):
    import boto3
    from botocore.config import Config

    if read_only:
        key_id = _setting("BACKUP_S3_READ_ACCESS_KEY_ID")
        secret = _setting("BACKUP_S3_READ_SECRET_ACCESS_KEY")
    else:
        key_id = _setting("BACKUP_S3_ACCESS_KEY_ID")
        secret = _setting("BACKUP_S3_SECRET_ACCESS_KEY")
    return boto3.client(
        "s3",
        endpoint_url=endpoint() or None,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        region_name=region(),
        config=Config(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def one_part_at_a_time():
    """How every file goes to and from the bucket: one 8 MB part at a time, so one or two
    are in memory. boto3's own way holds ten or more parts of a stream, enough to take the
    worker past its memory limit, and an upload killed there prints nothing."""
    from boto3.s3.transfer import TransferConfig

    return TransferConfig(use_threads=False)


def _reader(read_only: bool = False):
    """Reads (listing, downloads) use the least access there is: the
    read-only key when it is saved; ``read_only`` insists on it."""
    if read_only and not read_only_configured():
        raise OffsiteError("No read-only key for the off-site bucket (Keys and connections).")
    return _client(read_only=read_only or read_only_configured())


def _code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return (response.get("Error") or {}).get("Code") or type(exc).__name__


def _check_name(name: str) -> str:
    if not NAME_RE.fullmatch(name):
        raise OffsiteError("Bad backup name.")
    return PREFIX + name


def push(name: str, stream) -> int:
    """Upload one file; returns its size as the bucket reports it."""
    key = _check_name(name)
    client = _client()
    try:
        client.upload_fileobj(stream, bucket(), key, Config=one_part_at_a_time())
        return client.head_object(Bucket=bucket(), Key=key)["ContentLength"]
    except Exception as exc:
        raise OffsiteError(f"Off-site upload failed: {_code(exc)}") from exc


def stored_size(name: str) -> int | None:
    """The size of one file in the bucket; None when it isn't there or can't be read."""
    key = _check_name(name)
    client = _client()
    try:
        return client.head_object(Bucket=bucket(), Key=key)["ContentLength"]
    except Exception:
        return None


def stamps(read_only: bool = False) -> list[str]:
    """Stamps of complete backups (all four files present), oldest first."""
    return stamps_and_kept(read_only)[0]


def stamps_and_kept(read_only: bool = False) -> tuple[list[str], frozenset[str]]:
    """The complete backups' stamps, oldest first, and those of them that are
    safety backups (``KEEP_FILE``)."""
    whole, kept, _parts = listed(read_only)
    return whole, kept


def listed(read_only: bool = False) -> tuple[list[str], frozenset[str], list[str]]:
    """``stamps_and_kept``, and the stamps of which only a part is there: a removal or an
    upload that stopped half way. One marked as a safety backup is never among those."""
    client = _reader(read_only)
    found: dict[str, set[str]] = {}
    try:
        for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=bucket(), Prefix=PREFIX
        ):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(PREFIX) :]
                match = STAMP_RE.match(name)
                if match:
                    found.setdefault(match.group(1), set()).add(name[match.end() :])
    except Exception as exc:
        raise OffsiteError(f"Off-site listing failed: {_code(exc)}") from exc
    whole = sorted(s for s, files in found.items() if set(BACKUP_FILES) <= files)
    parts = sorted(
        s
        for s, files in found.items()
        if not set(BACKUP_FILES) <= files
        and KEEP_FILE not in files
        and files & {*BACKUP_FILES, *EXTRA_FILES}
    )
    return whole, frozenset(s for s in whole if KEEP_FILE in found[s]), parts


def reachable() -> None:
    """List one name under backups/ (D107 provider test): proves the bucket
    answers and the keys may read it. Writes nothing (the bucket is locked).
    Raises OffsiteError with the store's code only."""
    client = _client()
    try:
        client.list_objects_v2(Bucket=bucket(), Prefix=PREFIX, MaxKeys=1)
    except Exception as exc:
        raise OffsiteError(f"listing failed ({_code(exc)})") from exc


def inventory(
    known_versions: dict[str, str] | None = None,
    limit: int = 60,
    read_only: bool = False,
    older: list[str] | None = None,
) -> list[dict]:
    """Complete backups in the bucket, newest first (at most ``limit``, and
    every safety backup), for
    Backups -> Restore from a backup (D98): stamp, total size in KB and the
    release label from its APP_VERSION object (fetched once per backup; the
    ones already known are passed in). The label is not covered by the keyed
    checksum: it is shown cleaned and checked again before a restore.
    ``older`` collects the stamps past the limit, which Backup schedule counts (#590)."""
    import io

    client = _reader(read_only)
    found: dict[str, dict[str, int]] = {}
    try:
        for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=bucket(), Prefix=PREFIX
        ):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(PREFIX) :]
                match = STAMP_RE.match(name)
                if match:
                    files = found.setdefault(match.group(1), {})
                    files[name[match.end() :]] = int(obj.get("Size") or 0)
    except Exception as exc:
        raise OffsiteError(f"Off-site listing failed: {_code(exc)}") from exc
    known = known_versions or {}
    rows = []
    complete = sorted((s for s, f in found.items() if set(BACKUP_FILES) <= set(f)), reverse=True)
    # A safety backup is listed however old, as on the server (review SIR-704).
    if older is not None:
        older += [s for s in complete[limit:] if KEEP_FILE not in found[s]]
    for stamp in complete[:limit] + [s for s in complete[limit:] if KEEP_FILE in found[s]]:
        files = found[stamp]
        version = known.get(stamp, "")
        if not version and "APP_VERSION" in files:
            buf = io.BytesIO()
            with contextlib.suppress(OffsiteError):
                fetch(f"{stamp}-APP_VERSION", buf, read_only=read_only)
            version = re.sub(r"[^a-z0-9.-]", "", buf.getvalue()[:64].decode("ascii", "ignore"))
        size_kb = sum(size for name, size in files.items() if name in BACKUP_FILES) // 1024
        rows.append(
            {
                "stamp": stamp,
                "size_kb": size_kb,
                "version": version[:48],
                "kept": KEEP_FILE in files,
            }
        )
    return rows


def fetch(name: str, out, read_only: bool = False) -> None:
    key = _check_name(name)
    client = _reader(read_only)
    try:
        client.download_fileobj(bucket(), key, out, Config=one_part_at_a_time())
    except Exception as exc:
        raise OffsiteError(f"Off-site download failed: {_code(exc)}") from exc


def lock_probe() -> bool:
    """Upload a tiny file under backups/, try to delete it, and report whether
    it survived (True: the bucket lock protects backups). The probe file
    stays until the lock lets it go; it holds no data."""
    client = _client()
    bucket_name = bucket()
    key = f"{PREFIX}lock-probe-{uuid.uuid4().hex}.txt"
    try:
        client.put_object(Bucket=bucket_name, Key=key, Body=b"lock probe: no data\n")
    except Exception as exc:
        raise OffsiteError(f"Could not write to the bucket: {_code(exc)}") from exc
    refused = ""
    # A refusal naming a lock is what a lock should do; any other failure
    # (the network, a wrong key) proves nothing (CodeRabbit sweep). Either
    # way, check what survived.
    try:
        client.delete_object(Bucket=bucket_name, Key=key)
    except Exception as exc:
        refused = _code(exc)
        if not _refused_by_lock(refused):
            raise OffsiteError(
                f"Could not test the lock: the delete failed for another reason ({refused})."
            ) from exc
    try:
        client.head_object(Bucket=bucket_name, Key=key)
    except Exception as exc:
        if _code(exc) in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise OffsiteError(f"Could not check the probe file: {_code(exc)}") from exc
    if refused in _NO_REASON:
        # The same answer comes from the key's own rights, which can also differ from folder
        # to folder (#520): only a number of days the bucket reports shows a lock.
        from core import credential_checks

        if not credential_checks.lock_state(client, bucket_name).startswith("on: "):
            raise OffsiteError(
                "Could not test the lock: the delete was refused without a reason, and that can "
                "be a lock or only this key's rights. The bucket reports no number of days it "
                "keeps files. Look at the bucket's lock rules on the provider's dashboard."
            )
    return True


# Refusals that do not say why: a lock, or a key without the right to delete.
_NO_REASON = frozenset({"AccessDenied", "403"})


# The answers a bucket gives when its lock (or a policy) keeps an object: AWS
# and most S3 stores say AccessDenied / ObjectLocked; Cloudflare R2's bucket
# lock rules say ObjectLockedByBucketPolicy. Any code naming a lock counts.
_LOCK_REFUSALS = frozenset({"AccessDenied", "403", "ObjectLocked", "InvalidRequest"})


def _refused_by_lock(code: str) -> bool:
    return code in _LOCK_REFUSALS or "Lock" in (code or "")


# A store without versions. Cloudflare R2 is one: it still names a version for each object it
# is asked about, and then refuses every request that names one (D-OFFSITE-NO-VERSIONS).
_NO_VERSIONS = frozenset({"NotImplemented", "501"})
# That, or a key that may not list them.
_NO_VERSION_LIST = _NO_VERSIONS | {"MethodNotAllowed", "AccessDenied", "403"}


def _versions(client, key: str) -> list[str | None]:
    """The stored versions of one object; empty when nothing is stored under the
    name. A bucket with S3 Object Lock keeps versions: deleting the name alone only
    hides them (and the backup would then never be listed for removal again), so
    where they can't be listed the object itself says which version it is. ``None``:
    a store without versions. Any other error is raised, for the next run to retry."""
    out: list[str | None] = []
    try:
        pages = client.get_paginator("list_object_versions").paginate(Bucket=bucket(), Prefix=key)
        for page in pages:
            for row in (*page.get("Versions", []), *page.get("DeleteMarkers", [])):
                if row["Key"] == key:  # "null": stored before the bucket kept versions
                    out.append(row.get("VersionId") or None)
    except Exception as exc:
        if _code(exc) not in _NO_VERSION_LIST:
            raise
        return _stored_version(client, key)
    return out


def _stored_version(client, key: str) -> list[str | None]:
    try:
        head = client.head_object(Bucket=bucket(), Key=key)
    except Exception as exc:
        if _code(exc) in ("404", "NoSuchKey", "NotFound"):
            return []
        raise
    return [head.get("VersionId") or None]


def _delete(client, key: str) -> bool | None:
    """Whether the object is really gone (False: only hidden, still stored; None:
    there was none)."""
    gone = None
    done: set[str | None] = set()
    # Again until nothing new is found: where the versions can't be listed, only the
    # newest one shows itself, and deleting it brings the one before into view.
    while versions := [v for v in _versions(client, key) if v not in done]:
        for version in versions:
            if not version or not _delete_version(client, key, version):
                # A store without versions: one name, one object.
                answer = client.delete_object(Bucket=bucket(), Key=key)
                hidden = isinstance(answer, dict) and answer.get("DeleteMarker")
                return not hidden
            gone = True
            done.add(version)
    return gone


def _delete_version(client, key: str, version: str) -> bool:
    """False when the store has no versions, and so deleted nothing."""
    try:
        client.delete_object(Bucket=bucket(), Key=key, VersionId=version)
    except Exception as exc:
        if _code(exc) in _NO_VERSIONS:
            return False
        raise
    return True


def remove_backup(stamp: str) -> tuple[int, int]:
    """Delete one backup's objects (retention, D118). Returns (removed, refused
    by the bucket's lock) as 0 or 1 each: a backup still stored behind a
    delete marker counts as refused. A well-formed stamp only; a refusal is
    left alone, and so is the rest of that backup. The files sent last go first
    (infra/poc/backup.sh): a lock that counts days holds those longest, so it
    refuses before anything is gone (#590)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{4}Z", stamp or ""):
        raise OffsiteError("Bad backup stamp.")
    client = _client()
    removed = refused = 0
    for name in (*reversed(BACKUP_FILES), *reversed(EXTRA_FILES)):
        key = f"{PREFIX}{stamp}-{name}"
        try:
            gone = _delete(client, key)
            if gone:
                removed += 1
            elif gone is False:
                refused += 1
                break
        except Exception as exc:
            if _refused_by_lock(_code(exc)):
                refused += 1
                break
            else:
                raise OffsiteError(f"Off-site removal failed: {_code(exc)}") from exc
    return (1 if removed and not refused else 0), (1 if refused else 0)


def turn_on_lock(days: int = 90) -> str:
    """Set a default COMPLIANCE retention of ``days`` on the bucket where the
    provider's S3 API allows it (D136, Keys and connections -> Off-site
    backups). Returns the lock state afterwards; raises ``OffsiteError`` with
    the provider's code when it refuses (Cloudflare R2 uses bucket lock rules
    in its dashboard instead)."""
    from core import credential_checks

    client = _client()
    try:
        client.put_object_lock_configuration(
            Bucket=bucket(),
            ObjectLockConfiguration={
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": int(days)}},
            },
        )
    except Exception as exc:
        raise OffsiteError(f"The provider refused to turn on object lock: {_code(exc)}") from exc
    return credential_checks.lock_state(client, bucket())
