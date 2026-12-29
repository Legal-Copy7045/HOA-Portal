"""Bulk actions of the ledger (D203, core/bulk.py): low-risk items only."""

from __future__ import annotations

from core import bulk


def _homes(actor):
    from community.models import Lot

    return Lot.objects.for_user(actor)


def _remind(lot, actor, request):
    """The single "Send reminder" step (``collection_policy.take_step``): its
    permission, own-matter refusal, once-a-month record and the due checks."""
    from ledger import collection_policy as cp

    cp.take_step(lot, cp.REMINDER, actor=actor, request=request)


def _refusals():
    from ledger.collection_policy import CollectionPolicyError

    return (CollectionPolicyError,)


bulk.register(
    bulk.Action(
        key="collections.reminder",
        permission="collections.manage",
        service="ledger.collection_policy.take_step",
        verb="Send",
        noun=("reminder", "reminders"),
        what=(
            "Each home gets the courtesy reminder email, sent to its owners who get email, "
            "at most once a month. No letter, fee or case is made."
        ),
        page="collections",
        targets=_homes,
        handler=_remind,
        label=lambda lot: lot.label,
        refusals=_refusals(),
        sends_email=True,
    )
)
