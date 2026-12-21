"""Vendor review moderation in "Decisions waiting for you" (D140,
core/batch_decisions.py): each choice goes through ``vendor_reviews.decide``
with its own rules (never one's own household's review, a reason to decline)."""

from __future__ import annotations

from core import batch_decisions
from core.scoping import system_access


def _review(target_id, choice, note, actor, request) -> None:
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
    )


batch_decisions.register("vendor_review", _review, label="Vendor reviews", object_word="Decline")
