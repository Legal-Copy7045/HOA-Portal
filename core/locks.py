"""Serialise work on a row without a row lock (0.51.0 production bug).

The runtime role has UPDATE revoked on every append-only table
(``core.db_roles``), and PostgreSQL needs UPDATE privilege for
``SELECT ... FOR UPDATE`` and every other row-lock mode, so a row lock on an
append-only table is refused on the live server. Never lock an append-only
row; take ``lock(Model, pk)`` instead and then read the row again:

    with transaction.atomic():
        lock(ReimbursementClaim, claim.pk)
        claim = ReimbursementClaim.objects.get(pk=claim.pk)  # fresh, after the lock

It is a transaction-level advisory lock, ``pg_advisory_xact_lock(classid,
objid)``: ``classid`` is a fixed CRC32 of the table name, ``objid`` the key
(an integer key in range is used as is, any other is hashed). The same row
always gives the same lock, a second transaction waits for it, and Postgres
releases it at commit or rollback, as it would a row lock. Two different keys
may share a lock only through a hash collision, which costs a wait, never
correctness. Several keys are taken in a fixed order, so two callers locking
the same set cannot deadlock each other.
"""

from __future__ import annotations

import contextlib
import zlib

from django.db import connections, transaction

_INT4_MIN, _INT4_MAX = -(2**31), 2**31 - 1


def _int4(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 2**32 if value > _INT4_MAX else value


def table_key(model_or_table) -> int:
    """The stable 32-bit class key of a model, instance or table name."""
    table = model_or_table if isinstance(model_or_table, str) else model_or_table._meta.db_table
    return _int4(zlib.crc32(table.encode()))


def row_key(key) -> int:
    if isinstance(key, bool):
        raise TypeError("lock key must be a primary key, not a bool")
    if isinstance(key, int) and _INT4_MIN <= key <= _INT4_MAX:
        return key
    return _int4(zlib.crc32(str(key).encode()))


def lock(model_or_table, *keys, using: str = "default") -> None:
    """Hold an advisory lock for each key until the transaction ends.

    ``model_or_table`` is a model class, an instance (its pk is the key when
    none is given) or a table name. Must run inside ``transaction.atomic()``:
    outside one the lock would be released at once."""
    connection = connections[using]
    if not connection.in_atomic_block:
        raise RuntimeError("core.locks.lock needs transaction.atomic(): it lasts until commit")
    if not keys and not isinstance(model_or_table, (str, type)):
        keys = (model_or_table.pk,)
    if not keys:
        raise ValueError("lock() needs at least one key")
    classid = table_key(model_or_table)
    with connection.cursor() as cursor:
        for objid in sorted({row_key(k) for k in keys}):
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [classid, objid])


@contextlib.contextmanager
def held_alone(model_or_table, key, using: str = "default"):
    """Whether this process alone holds ``key`` now (yields True or False, never waits), for
    work outside a transaction such as sending an email. The lock belongs to the database
    connection: when the process dies, the claim ends with it."""
    connection = connections[using]
    ids = [table_key(model_or_table), row_key(key)]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", ids)
        mine = cursor.fetchone()[0]
    try:
        yield mine
    finally:
        if mine:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", ids)


@contextlib.contextmanager
def one_snapshot(using: str = "default"):
    """A REPEATABLE READ transaction, so several reads see one moment.
    Inside a caller's transaction it changes nothing (that one decides)."""
    connection = connections[using]
    if connection.in_atomic_block:
        yield
        return
    with transaction.atomic(using=using):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield
