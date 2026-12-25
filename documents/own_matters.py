"""Which documents the library withholds from a board member as their own matter, as a set of
ids (#590, #606): for a disposal, which is another member's to decide, and for a packet, which
leaves them out of that member's copy. The library itself uses the same sources
(``documents.models.DocumentQuerySet.for_user``)."""

from __future__ import annotations

from documents.models import own_item_document_ids, signed_copies, withheld_minutes_document_ids


def withheld_as_own_matter(user) -> set[int]:
    """Minutes, vote records and papers of a private item, with their signed copies."""
    return with_signed_copies(
        {
            *withheld_minutes_document_ids(user).values_list("document_id", flat=True),
            *own_item_document_ids(user),
        }
    )


def with_signed_copies(ids: set[int]) -> set[int]:
    return ids | set(signed_copies(ids).values_list("document_id", flat=True)) if ids else ids
