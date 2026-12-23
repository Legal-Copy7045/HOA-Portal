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

log = logging.getLogger("core.leftover_files")


@contextlib.contextmanager
def removed_on_failure():
    """Yields a list of stored files; removes them when the block raises. Clear it on commit
    (the first ``on_commit``), so an error in a later commit step never removes a kept file."""
    written: list = []
    try:
        yield written
    except Exception:
        for stored in written:
            try:
                stored.storage.delete(stored.name)
            except Exception as exc:  # the store is away: a leftover file, no more
                log.warning("leftover file not removed", extra={"exc_type": type(exc).__name__})
        raise
