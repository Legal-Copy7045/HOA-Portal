"""Where uploaded files live, and moving them to Cloudflare R2 (D136).

The server's own settings (``.env``: the local SeaweedFS store at install)
apply until a "Move files to Cloudflare R2" server task has copied and
checked every file; then a ``FileStoreSwitch`` row says R2, and web and
worker (restarted by the task) read and write the R2 bucket whose keys were
saved on Keys and connections (``file_store_r2``, encrypted under
CREDENTIALS_KEK). The local copies stay until "Remove the local copies", so
"Move files back to the server" works until then.

``PortalStorage`` is the default storage backend in production settings:
it picks its options once, when the process first opens a file. Files keep
arriving while a move copies: ``move`` finishes with a short pass that holds
every upload (``CUTOVER``), so nothing saved meanwhile is left behind, and a
process that has not restarted yet follows the switch on its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging

from django.conf import settings
from django.db import DatabaseError, ProgrammingError, connection, transaction
from storages.backends.s3 import S3Storage

logger = logging.getLogger(__name__)

LOCAL, R2, R2_ONLY = "local", "r2", "r2_only"
PROGRESS_EVERY = 25
CUTOVER = "core_file_store_cutover"  # advisory lock: uploads share it, the last pass of a move


def current_target() -> str:
    """ "local" (also: nothing recorded), "r2", or "r2_only" (moved and the
    local copies removed)."""
    from core.models import FileStoreSwitch

    row = FileStoreSwitch.objects.order_by("-at", "-id").first()
    return row.target if row else LOCAL


def on_r2() -> bool:
    """A database that can't be asked raises: taking the server's own store
    then would send uploads to the wrong place until the next restart. Only
    before the first migration (no such table yet) is the answer no."""
    try:
        return current_target() in (R2, R2_ONLY)
    except ProgrammingError:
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
        self._forced = bool(getattr(settings, "FILE_STORE_FORCE_LOCAL", False))
        self._in_r2 = not self._forced and on_r2()
        self._after_move = None
        if self._in_r2:
            options = {**options, **r2_options()}
        super().__init__(**options)

    def _switched(self) -> S3Storage | None:
        """The store to use instead when a move finished since this process
        opened its own (it is about to be restarted), else None."""
        if self._forced or on_r2() == self._in_r2:
            return None
        if self._after_move is None:
            self._after_move = local_storage() if self._in_r2 else r2_storage()
        return self._after_move

    def _for_reading(self) -> S3Storage | None:
        try:
            return self._switched()
        except DatabaseError:
            return None  # reading needs no answer: this process's own store is nearly always it

    def _save(self, name, content):
        with uploading():
            other = self._switched()
            return other._save(name, content) if other else super()._save(name, content)

    def _open(self, name, mode="rb"):
        other = self._for_reading()
        return other._open(name, mode) if other else super()._open(name, mode)

    def exists(self, name):
        other = self._for_reading()
        return other.exists(name) if other else super().exists(name)

    def size(self, name):
        other = self._for_reading()
        return other.size(name) if other else super().size(name)

    def delete(self, name):
        """Deleted means gone from the copies a move left behind too; a
        copy that stayed would also stop "Remove the local copies"."""
        with uploading():
            other = self._switched()
            other.delete(name) if other else super().delete(name)
            if not self._forced:
                delete_kept_copy(name)


def delete_kept_copy(name: str) -> None:
    """The copy of a deleted file that a move left in the other store."""
    target = current_target()
    if target == R2:
        kept = local_storage()
    elif target == LOCAL and _copied_to_r2():
        if not r2_configured():
            return  # the keys were removed since the files came back
        kept = r2_storage()
    else:
        return
    try:
        kept.delete(name)
    except Exception as exc:  # the file itself is gone; the copy is only a spare
        logger.warning("core.file_store_copy_not_deleted", extra={"exc_type": type(exc).__name__})


def _copied_to_r2() -> bool:
    """Whether R2 may hold copies while the files live here: after a move
    back, and after a move that stopped before it switched (no switch is
    recorded then, but what it had copied stays; #558 item 5). A move that was
    only asked for copied nothing (#618)."""
    from core.models import FileStoreSwitch, HostTask

    ran = (HostTask.State.RUNNING, HostTask.State.SUCCEEDED, HostTask.State.FAILED)
    return (
        FileStoreSwitch.objects.filter(target=R2).exists()
        or HostTask.objects.filter(kind=HostTask.Kind.FILES_TO_R2, state__in=ran).exists()
    )


@contextlib.contextmanager
def uploading():
    """Shares the cutover lock while a file is written or deleted, so the
    last pass of a move waits for it and it waits for that pass."""
    from core.locks import row_key, table_key

    key = [table_key(CUTOVER), row_key(0)]
    if connection.in_atomic_block:  # kept until the transaction ends
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", key)
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock_shared(%s, %s)", key)
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock_shared(%s, %s)", key)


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


def copy_all(src, dst, *, task_id=None, names=None) -> dict:
    """Copy every object of ``src`` (or only ``names``) to ``dst`` under the
    same key (an equal one already there is kept, a different one replaced),
    then check that each is in ``dst`` with the same SHA-256. Returns counts;
    raises ``MoveError`` when any check fails (nothing is switched then)."""
    from django.core.files.base import ContentFile

    names = keys(src) if names is None else names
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


def _copy_and_switch(to: str, src, dst, task_id) -> dict:
    """Copy everything while the portal goes on working, then, with uploads
    held for a moment, what was saved or deleted meanwhile, and switch."""
    from core.locks import lock

    names = keys(src)
    counts = _copy_steady(src, dst, names, task_id)
    with transaction.atomic():
        lock(CUTOVER, 0)
        now = keys(src)
        late = sorted(set(now) - set(names))
        if late:
            more = copy_all(src, dst, names=late)
            counts = {k: counts[k] + more[k] for k in counts}
        for key in set(names) - set(now):  # deleted while the copy ran
            dst.delete(key)
        counts["total"] = len(now)
        # What an earlier, stopped move copied and the portal has deleted since: told, never
        # deleted unasked (the bucket's owner may keep something there).
        counts["unknown"] = len(set(keys(dst)) - set(now))
        record(to, len(now), task_id)
    try:
        done = f"{len(now)} of {len(now)} files copied and checked"
        _progress(task_id, done + unknown_words(counts))
    except DatabaseError as exc:  # the files have moved: only the note about it is missing
        logger.warning("core.file_store_progress_not_kept", extra={"exc_type": type(exc).__name__})
    return counts


def unknown_words(counts: dict) -> str:
    many = counts.get("unknown") or 0
    if not many:
        return ""
    files = "1 file" if many == 1 else f"{many} files"
    return f"; {files} there that the portal doesn't have, left alone"


def _copy_steady(src, dst, names, task_id) -> dict:
    """``copy_all`` of ``names``, again from the start when one of them was
    deleted under it (a few times: then the portal is too busy to move)."""
    for left in (2, 1, 0):
        here = set(keys(src))
        try:
            return copy_all(src, dst, task_id=task_id, names=[n for n in names if n in here])
        except (FileNotFoundError, MoveError):
            gone = here - set(keys(src))
            if not left or gone.isdisjoint(names):
                raise


def move(to: str, *, task_id=None, src=None, dst=None) -> dict:
    """One "Move files" server task, run by the agent through
    ``manage.py file_store_move``. ``to``: "r2", "local" or "remove_local"."""
    problem = move_problem(to)
    if problem:
        raise MoveError(problem)
    if to == "r2":
        return _copy_and_switch(R2, src or local_storage(), dst or r2_storage(), task_id)
    if to == "local":
        return _copy_and_switch(LOCAL, src or r2_storage(), dst or local_storage(), task_id)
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
