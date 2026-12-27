"""The board digest (D133, owner: "make the board digest an option for each
board member").

Board and staff notification emails (``comms.notify`` with ``board=True``,
``mail_board``) are collected as ``BoardDigestItem`` rows for a member who
chose "Daily digest" or "Weekly digest" in My profile, and delivered here as
one branded email grouped by area, with counts and links, each morning
(community time) or on Monday morning. Urgent mail (due within two days or
overdue, security alerts, anything a service marks urgent) is never held, and
owner-facing personal mail never comes through this path.

It is operational mail: no unsubscribe link, only the My profile choice.
Nothing is lost when the job fails: a person's items are deleted only after
their email was accepted, and the job raises at the end so it retries.
"""

from __future__ import annotations

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction

from comms import mailhold
from core.scoping import system_access

MODES = ("daily", "weekly")


def build_body(user_items, *, mode: str, switched_back: bool = False) -> str:
    """Plain text (the branded HTML is made from it): blocks by area, each
    item a bullet with its link. ``switched_back``: the last one, for somebody who went
    back to an email for each update."""
    by_area: dict[str, list] = {}
    for item in user_items:
        by_area.setdefault(item.area, []).append(item)
    total = len(user_items)
    areas = len(by_area)
    lead = (
        f"Here are {total} board update{'s' if total != 1 else ''} in {areas} "
        f"area{'s' if areas != 1 else ''} since your last {mode} digest. "
        "Anything urgent was emailed to you when it happened."
    )
    if switched_back:
        lead = (
            f"Here {'are' if total != 1 else 'is'} {total} board update"
            f"{'s' if total != 1 else ''} that still waited for your digest when you went back "
            "to an email for each one. This is the last digest."
        )
    parts = [lead]
    for area in sorted(by_area):
        rows = by_area[area]
        lines = "\n".join(f"- {r.subject}\n  {r.link}" for r in rows)
        parts.append(f"{area} ({len(rows)})\n\n{lines}")
    if not switched_back:
        parts.append(
            "You chose this digest in My profile, under Board emails. You can switch back to "
            "getting each email as it happens there."
        )
    return "\n\n".join(parts) + f"\n\n-- \n{settings.SITE_NAME}"


def send_digests(mode: str) -> int:
    """One email per board member on ``mode`` with held items they can still
    open. Returns how many went. Raises after the loop if any person's email
    failed (their items stay for the retry)."""
    from comms.models import BoardDigestItem
    from comms.notify import still_visible
    from core import reminders
    from core.email import BOARD, mail_kind

    if mode not in MODES:
        raise ValueError(mode)
    sent, failures = 0, 0
    with system_access("board digest"):
        from community.models import ContactProfile
        from community.services import has_board_work

        people = ContactProfile.objects.filter(board_email_mode=mode)
        if mode == "daily":
            # And what still waits for someone who went back to each email as it happens.
            people = people | ContactProfile.objects.exclude(board_email_mode__in=MODES)
        on_this = set(
            ContactProfile.objects.filter(board_email_mode=mode).values_list(
                "person__user_id", flat=True
            )
        )
        user_ids = set(
            BoardDigestItem.objects.filter(
                user_id__in=list(people.values_list("person__user_id", flat=True))
            ).values_list("user_id", flat=True)
        )
        for user_id in sorted(user_ids):
            items = list(BoardDigestItem.objects.filter(user_id=user_id).select_related("user"))
            if not items:
                continue
            user = items[0].user
            ids = [i.pk for i in items]
            # Board work only: somebody who left the board may still be an owner here.
            works = user.is_active and has_board_work(user)
            # And no reminder of something done since (core.reminders).
            visible = [
                i
                for i in items
                if works and still_visible(user, i.link) and reminders.still(i.reminder, user)
            ]
            from core import elevation

            if user.is_active and elevation.mail_held(user):
                # D164: the guard holds their role back; the backend swaps
                # this digest for the content-free notice (core/elevation.py).
                visible = items
            if visible and mailhold.active() and not mailhold.address_allowed(user.email):
                continue  # the pre-launch hold: the items wait for mail to open
            if visible:
                try:
                    with mail_kind(BOARD):
                        taken = send_mail(
                            f"[Board] Your {mode} board digest"
                            if user_id in on_this
                            else "[Board] Updates that were waiting",
                            build_body(visible, mode=mode, switched_back=user_id not in on_this),
                            None,
                            [user.email],
                        )
                except Exception:
                    failures += 1  # items stay; the retry sends them
                    continue
                if not taken and not mailhold.held_on_purpose(user.email):
                    failures += 1  # nothing took it: the same
                    continue
                sent += 1
            with transaction.atomic():
                BoardDigestItem.objects.filter(pk__in=ids).delete()
    if failures:
        raise RuntimeError(f"{failures} board digest email(s) failed; they will be retried")
    return sent


def held_count(user) -> int:
    from comms.models import BoardDigestItem

    return BoardDigestItem.objects.filter(user=user).count()
