"""Where uploaded files live, and moving them to Cloudflare R2 (D136).

The server's own settings (``.env``: the local SeaweedFS store at install)
apply until a "Move files to Cloudflare R2" server task has copied and
checked every file; then a ``FileStoreSwitch`` row says R2, and web and
worker (restarted by the task) read and write the R2 bucket whose keys were
saved on Keys and connections (``file_store_r2``, encrypted under
CREDENTIALS_KEK). The local copies stay until "Remove the local copies", so
"Move files back to the server" works until then.

``PortalStorage`` is the default storage backend in production settings:
it picks its options once, when the process first opens a file.
"""

from __future__ import annotations

import hashlib
import logging

from django.conf import settings
from django.db import DatabaseError
from storages.backends.s3 import S3Storage

logger = logging.getLogger(__name__)

LOCAL, R2, R2_ONLY = "local", "r2", "r2_only"
PROGRESS_EVERY = 25


def current_target() -> str:
    """ "local" (also: nothing recorded), "r2", or "r2_only" (moved and the
    local copies removed)."""
    from core.models import FileStoreSwitch

    row = FileStoreSwitch.objects.order_by("-at", "-id").first()
    return row.target if row else LOCAL


def on_r2() -> bool:
    try:
        return current_target() in (R2, R2_ONLY)
    except DatabaseError:
        return False


def _base_options() -> dict:
    return dict(getattr(settings, "FILE_STORE_LOCAL_OPTIONS", None) or {})


def r2_options() -> dict:
    from core import credentials

    account = credentials.get("R2_ACCOUNT_ID") or ""
    opts = _base_options()
    opts.update(
        {
            "endpoint_url": f"https://{account}.r2.cloudflarestorage.com",
            "bucket_name": credentials.get("R2_FILES_BUCKET") or "",
            "access_key": credentials.get("R2_ACCESS_KEY_ID") or "",
            "secret_key": credentials.get("R2_SECRET_ACCESS_KEY") or "",
            "region_name": "auto",
        }
    )
    return opts


def r2_configured() -> bool:
    from core import credentials

    return all(
        credentials.get(n)
        for n in ("R2_ACCOUNT_ID", "R2_FILES_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    )


class PortalStorage(S3Storage):
    """The server's file store, or R2 once the portal moved there."""

    def __init__(self, **options):
        if on_r2() and not getattr(settings, "FILE_STORE_FORCE_LOCAL", False):
            options = {**options, **r2_options()}
        super().__init__(**options)


def local_storage() -> S3Storage:
    return S3Storage(**_base_options())


def r2_storage() -> S3Storage:
    return S3Storage(**r2_options())


def move_problem(what: str) -> str:
    """Why a move cannot be asked for now ("" when it can)."""
    try:
        target = current_target()
    except DatabaseError:
        return "The portal's database could not be read."
    if what == "r2":
        if target != LOCAL:
            return "Files are already in R2."
        if not r2_configured():
            return (
                "Save the R2 bucket and its keys on Keys and connections first "
                "(File store, Cloudflare R2)."
            )
    elif what == "local":
        if target == LOCAL:
            return "Files are already on the server."
        if target == R2_ONLY:
            return "The local copies were removed, so files cannot move back."
    elif what == "remove_local" and target != R2:
        return "Only after a move to R2 that kept the local copies."
    return ""


def _digest(storage, key: str) -> str:
    h = hashlib.sha256()
    with storage.open(key, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def keys(storage) -> list[str]:
    from core.backups import _walk

    return sorted(_walk(storage))


def _progress(task_id, text: str) -> None:
    if not task_id:
        return
    from core.models import HostTask

    HostTask.objects.filter(pk=task_id).update(progress=text[:200])


def copy_all(src, dst, *, task_id=None) -> dict:
    """Copy every object of ``src`` to ``dst`` under the same key (an equal
    one already there is kept, a different one replaced), then check that
    each is in ``dst`` with the same SHA-256. Returns counts; raises
    ``MoveError`` when any check fails (nothing is switched then)."""
    from django.core.files.base import ContentFile

    names = keys(src)
    total = len(names)
    copied = kept = 0
    for i, key in enumerate(names, 1):
        source_hash = _digest(src, key)
        if dst.exists(key):
            if _digest(dst, key) == source_hash:
                kept += 1
                continue
            dst.delete(key)
        with src.open(key, "rb") as fh:
            saved = dst.save(key, ContentFile(fh.read()))
        if saved != key:
            dst.delete(saved)
            raise MoveError("The target store renamed a file.")
        copied += 1
        if i % PROGRESS_EVERY == 0:
            _progress(task_id, f"{i} of {total} files copied")
    _progress(task_id, f"Checking {total} files")
    verify(src, dst, names)
    _progress(task_id, f"{total} of {total} files copied and checked")
    return {"total": total, "copied": copied, "kept": kept}


def verify(src, dst, names=None) -> int:
    names = keys(src) if names is None else names
    missing = [k for k in names if not dst.exists(k)]
    if missing:
        raise MoveError(f"{len(missing)} file(s) are missing in the target store.")
    different = [k for k in names if _digest(src, k) != _digest(dst, k)]
    if different:
        raise MoveError(f"{len(different)} file(s) differ in the target store.")
    return len(names)


class MoveError(Exception):
    pass


def record(target: str, files: int, task_id=None):
    from core.models import FileStoreSwitch

    return FileStoreSwitch.objects.create(target=target, files=files, task_id=task_id)


def move(to: str, *, task_id=None, src=None, dst=None) -> dict:
    """One "Move files" server task, run by the agent through
    ``manage.py file_store_move``. ``to``: "r2", "local" or "remove_local"."""
    problem = move_problem(to)
    if problem:
        raise MoveError(problem)
    if to == "r2":
        counts = copy_all(src or local_storage(), dst or r2_storage(), task_id=task_id)
        record(R2, counts["total"], task_id)
        return counts
    if to == "local":
        counts = copy_all(src or r2_storage(), dst or local_storage(), task_id=task_id)
        record(LOCAL, counts["total"], task_id)
        return counts
    local, remote = src or local_storage(), dst or r2_storage()
    names = keys(local)
    verify(local, remote, names)
    for i, key in enumerate(names, 1):
        local.delete(key)
        if i % PROGRESS_EVERY == 0:
            _progress(task_id, f"{i} of {len(names)} local copies removed")
    record(R2_ONLY, len(names), task_id)
    return {"total": len(names), "removed": len(names)}


def status() -> dict:
    try:
        target = current_target()
    except DatabaseError:
        target = LOCAL
    return {
        "target": target,
        "on_r2": target in (R2, R2_ONLY),
        "local_kept": target == R2,
        "r2_configured": r2_configured(),
    }
