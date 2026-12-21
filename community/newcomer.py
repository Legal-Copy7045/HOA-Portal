"""Acorn's welcome for people new to the portal (D-ACORN-NEWCOMER, owner 2026-12-18).

"For new residents, can he have a welcome banner?"; on the mockup: "it's actually awesome ...
keep this", and "make it a little more agnostic to moving in - it might just be a new member
added to the household, or at go-live, everyone will be new, but not moving in". So "new" means
new to the portal: the first ``NEW_DAYS`` days after the login was made (accepting the
invitation), whoever they are. A card from Acorn at the top of the Dashboard says hello and
points to a few good places to start; it goes when they hide it or the days pass. Only this
login's own mark is written (community.models.HelpMark, append-only)."""

from __future__ import annotations

import datetime

from django.utils import timezone

NEW_DAYS = 30
HIDDEN = "acorn_welcome"  # HelpMark key


def joined_days_ago(user, today: datetime.date | None = None) -> int | None:
    joined = getattr(user, "date_joined", None)
    if not joined or not getattr(user, "is_authenticated", False):
        return None
    today = today or timezone.localdate()
    return (today - timezone.localdate(joined)).days


def is_new(user, days: int = NEW_DAYS, today: datetime.date | None = None) -> bool:
    """Signed in, and the login was made within the last ``days`` days."""
    ago = joined_days_ago(user, today)
    return ago is not None and 0 <= ago < days


def shows_welcome(user, request=None) -> bool:
    """The Dashboard card: new to the portal, Acorn on, not hidden."""
    from community import assistant
    from community.models import HelpMark
    from core import features

    if not is_new(user) or not features.enabled(assistant.FEATURE, request):
        return False
    # This login's marks, read once per page with the getting-started checklist's.
    from community import checklist

    return (HelpMark.Kind.DISMISSED, HIDDEN) not in checklist._marks(user)


def hide(user) -> None:
    from community import checklist
    from community.models import HelpMark

    checklist.mark(user, HelpMark.Kind.DISMISSED, HIDDEN)


def places(user) -> list[tuple[str, str]]:
    """(words, link) for the card: only pages this person may open."""
    from django.urls import reverse

    from core import policy

    guide = reverse("guide", args=["owners"])
    out = []
    if policy.can(user, "guide.owners"):
        out.append(("Getting around", guide + "#finding-your-way-around"))
        if policy.can(user, "arc.submit"):
            out.append(("Approvals", guide + "#ask-for-architectural-approval-arc"))
    if policy.can(user, "board_committees.view"):
        out.append(("Meet the board", reverse("board_and_committees")))
    if policy.can(user, "document.view_owner"):
        out.append(("Read the rules", reverse("documents")))
    return out


def finish_link(user, request=None) -> str:
    """The Finish setting up list while the dashboard shows that item, else ""."""
    from django.urls import reverse

    from community import checklist

    try:
        found = checklist.for_dashboard(user, request)
    except Exception:  # the card shows its usual places
        return ""
    return reverse("getting_started") if found is not None else ""


def payment_link(user, request=None) -> str:
    """The Set up payments link when this person could pay their home automatically and
    hasn't (owner 2026-12-20: "prompt payment setup if the payment setup hasn't been
    done"), else "". The same test as the getting-started list's optional autopay step:
    on for one of their homes, or that step skipped, counts as done."""
    from community import checklist
    from core import policy

    try:
        step = checklist._autopay_step(
            user, policy.roles_for(user), checklist._marks(user), request
        )
    except Exception:  # payments unavailable: the card shows its usual places
        return ""
    return step.url if step is not None and not step.done else ""
