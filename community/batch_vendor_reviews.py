"""Vendor review moderation in "Decisions waiting for you" (D140,
core/batch_decisions.py): each choice goes through ``vendor_reviews.decide``
with its own rules (never one's own household's review, a reason to decline)."""

from __future__ import annotations

from core import batch_decisions
from core.scoping import system_access


def _version(target_id: int) -> str:
    """The newest version of the review: what the page lists."""
    from community.models import VendorReview

    with system_access("batch decision: vendor review"):
        latest = (
            VendorReview.objects.filter(pk=target_id)
            .values_list("latest_revision_id", flat=True)
            .first()
        )
    return str(latest or "")


def _review(target_id, choice, note, actor, request, seen="") -> None:
    from community import vendor_reviews
    from community.models import VendorReview

    with system_access("batch decision: vendor review"):
        review = VendorReview.objects.filter(pk=target_id).first()
    if review is None:
        raise vendor_reviews.ReviewError("This review no longer exists.")
    vendor_reviews.decide(
        actor=actor,
        review=review,
        approve=choice == batch_decisions.APPROVE,
        reason=note,
        request=request,
        seen=seen,
    )


batch_decisions.register(
    "vendor_review",
    _review,
    label="Vendor reviews",
    object_word="Decline",
    version=_version,
)
