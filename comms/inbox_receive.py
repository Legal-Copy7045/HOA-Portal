"""Receiving for the association inbox (part 1, 0.70.0): the bodies of the
actions ``comms.inbox`` exposes. Filled in by part 1's second commit; see
docs/claude/inbox.md for the contract."""

from __future__ import annotations


def add_to_thread(
    email, actor, *, kind=None, subject_id=None, person=None, confirmed=False, request=None
):
    raise NotImplementedError("Part 1 builds add_to_thread (next commit).")


def file_email(email, actor, *, request=None):
    raise NotImplementedError("Part 1 builds file_email (next commit).")


def block_sender(value, actor, *, request=None):
    raise NotImplementedError("Part 1 builds block_sender (next commit).")


def unblock_sender(block, actor, *, request=None):
    raise NotImplementedError("Part 1 builds unblock_sender (next commit).")


def delete_junk(email, actor, *, request=None):
    raise NotImplementedError("Part 1 builds delete_junk (next commit).")


def purge_originals(months, actor, *, request=None):
    raise NotImplementedError("Part 1 builds purge_originals (next commit).")
