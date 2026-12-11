"""Bulk actions of the Inbox (D203, core/bulk.py): low-risk items only."""

from __future__ import annotations

from comms.inbox_speed import SpeedError
from core import bulk


def _emails(actor):
    from comms import inbox_ui

    return inbox_ui.visible_emails(actor)


def _claim(email, actor, request):
    """The single "I'll handle it" (``inbox_speed.claim``) without a note: an
    email someone else is handling needs a take-over note, so it is skipped."""
    from comms import inbox_speed

    inbox_speed.claim(email, actor, request=request)


bulk.register(
    bulk.Action(
        key="inbox.claim",
        permission="inbox.claim",
        service="comms.inbox_speed.claim",
        verb="Assign",
        noun=("conversation to me", "conversations to me"),
        what=(
            "You become the one handling each conversation; the board and the manager see "
            "your name on it. One someone else is handling is skipped: take it over on its "
            "own page, with a note."
        ),
        page="inbox",
        targets=_emails,
        handler=_claim,
        label=lambda email: email.subject or "(no subject)",
        field="emails",
        refusals=(SpeedError,),
    )
)
