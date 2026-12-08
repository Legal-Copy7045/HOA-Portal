"""The emailed invitation is the welcome letter (owner 2026-12-08, B084; D157
amended).

For an owner of record the invitation email is the board's welcome letter
(``community.welcome_letter``) with the sign-up part where ``{signup}`` is:
the plain link in the text part, a "Create your Account" button in the HTML
part, and one small line under it (the link works once, its expiry, what
happens next). A wording with no ``{signup}`` gets the sign-up paragraph
before its last paragraph. Someone with no home of record (a resident, a
board member with no home) gets the short neutral invitation instead.

The owner chose this knowing the trade-off: an invitation that reaches a
mailbox the owner no longer reads shows their name, home and the dues.

The text part is plain text; the HTML part is the portal's one branded email
layout (``core.email_html``, added on the way out by ``core.email``), with the
button named on the message (``portal_buttons``). The link holds the raw
token, so this text is never logged.
"""

from __future__ import annotations

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import formats

from core.scoping import system_access

BUTTON = "Create your Account"
# Marks where the sign-up part goes while the letter is filled (no braces, so
# no placeholder can match it).
_MARK = "\x00signup\x00"


def owner_home(person):
    """The person's home of record: their first active ownership by start
    date, else None (residents and board members with no home)."""
    from community.models import Ownership

    if person is None:
        return None
    with system_access("invitation email: the invitee's own home"):
        own = (
            Ownership.objects.active()
            .filter(person=person)
            .select_related("lot")
            .order_by("start_date", "pk")
            .first()
        )
    return own.lot if own else None


def note(expires_at) -> str:
    """The small line under the button."""
    day = formats.date_format(expires_at, "F j, Y")
    return (
        f"This link works once and expires on {day}. You'll choose a password, "
        "then a second way to prove it's you."
    )


def compose(*, person, link: str, expires_at, sample: bool = False) -> dict:
    """{"subject", "text", "note", "letter"}: the invitation for ``person``.
    ``sample`` (the roll-out page's preview) uses the letter's made-up owner
    details."""
    small = note(expires_at)
    lot = None if sample else owner_home(person)
    if sample or lot is not None:
        from community import welcome_letter

        subject, paras = welcome_letter.rendered(None if sample else person, lot, signup=_MARK)
        if paras and not paras[0].lower().startswith("dear "):
            name = "Pat Example" if sample else person.display_name
            paras.insert(0, f"Dear {name},")
        text = "\n\n".join(paras).replace(_MARK, f"{link}\n\n{small}")
        return {
            "subject": subject or f"Welcome to {settings.SITE_NAME}",
            "text": f"{text}\n\n-- \n{settings.SITE_NAME}",
            "note": small,
            "letter": True,
        }
    text = render_to_string(
        "accounts/email/invitation.txt",
        {"site_name": settings.SITE_NAME, "link": link, "note": small},
    )
    return {
        "subject": f"Your invitation to the {settings.SITE_NAME} portal",
        "text": text,
        "note": small,
        "letter": False,
    }


def message(*, person, to: str, link: str, expires_at):
    """The invitation as an email message, ready to send."""
    from django.core.mail import EmailMultiAlternatives

    from core.email import ACCOUNT, KIND_HEADER

    parts = compose(person=person, link=link, expires_at=expires_at)
    mail = EmailMultiAlternatives(
        subject=parts["subject"],
        body=parts["text"],
        from_email=None,
        to=[to],
        headers={KIND_HEADER: ACCOUNT},
    )
    # core.email_html builds the branded HTML from the text on the way out.
    mail.portal_buttons = {link: BUTTON}
    mail.portal_small = (parts["note"],)
    return mail
