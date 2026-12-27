"""Files stored inside a transaction that is rolled back (catch-up #428, #433 SIR-508).

The rows go with the transaction; a file already in the store doesn't. Use it around the
transaction, and note each file as it is stored:

    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        page.image.save(...)
        written.append(page.image)
"""

from __future__ import annotations

import contextlib
import logging
from contextvars import ContextVar

log = logging.getLogger("core.leftover_files")
_around: ContextVar[list | None] = ContextVar("removed_on_failure", default=None)


@contextlib.contextmanager
def removed_on_failure():
    """Yields a list of stored files; removes them when the block raises. Clear it on commit
    (the first ``on_commit``), so an error in a later commit step never removes a kept file.
    One used inside another hands its files over: they go when the outer one fails (#513)."""
    written: list = []
    outer = _around.get()
    token = _around.set(written)
    try:
        yield written
        if outer is not None:
            outer.extend(written)
    except Exception:
        for file in written:
            try:
                file.storage.delete(file.name)
            except Exception as exc:  # the store is away: a leftover file, no more
                log.warning("leftover file not removed", extra={"exc_type": type(exc).__name__})
        raise
    finally:
        _around.reset(token)


def stored(file) -> None:
    """Note a file just stored, for whichever ``removed_on_failure`` is around it (if any)."""
    around = _around.get()
    if around is not None:
        around.append(file)
