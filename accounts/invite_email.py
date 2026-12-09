"""The emailed invitation (owner 2026-12-08, B084; D157 amended).

Three versions, chosen by the invitee's relationship to a home
(``community.welcome_letter.home_for``):

1. an owner of record: the board's welcome letter (dues, paying, documents);
2. a household member or tenant at a home: the board's welcome letter for
   household members (no dues, no paying);
3. nobody at a home (a board member with no home, a staff login): a short
   invitation written so it can't be mistaken for phishing: a personal
   greeting, who it is from, what the portal is for, the portal's address in
   plain text, the button and a line on why it was sent.

In 1 and 2 the sign-up part goes where ``{signup}`` is (before the last
paragraph when the wording has none). Every version, and the reminder, ends
its sign-up part with the plain link (the button in the HTML part), a small
line with the expiry and the "why you got this" line (``why_line``: you
were added as a member of the association; never "ignore it", owner 2026-12-08).

The owner chose letters 1 and 2 knowing the trade-off: an invitation that
reaches a mailbox the person no longer reads shows their name, home and (for
an owner) the dues.

The text part is plain text; the HTML part is the portal's one branded email
layout (``core.email_html``, added on the way out by ``core.email``), with the
button named on the message (``portal_buttons``). The link holds the raw
token, so this text is never logged.
"""

from __future__ import annotations

from django.conf import settings
from django.utils import formats

from core.scoping import system_access

BUTTON = "Create your Account"  # the owner's wording for the welcome letters
BUTTON_PLAIN = "Create your account"  # the no-home invitation and the reminder
# Marks where the sign-up part goes while the letter is filled (no braces, so
# no placeholder can match it).
_MARK = "\x00signup\x00"

OWNER, HOUSEHOLD, NO_HOME, REMINDER = "owner", "household", "no_home", "reminder"

# Words that make an email read like phishing (B084): none of the versions,
# nor the reminder, may use them (accounts/tests/test_invite_welcome_email.py).
PHISHING_WORDS = (
    "urgent",
    "immediately",
    "act now",
    "verify your account",
    "confirm your account",
    "confirm your password",
    "suspended",
    "suspend",
    "locked",
    "unusual activity",
    "final notice",
    "click here",
    "within 24 hours",
    "will be closed",
    "will be deleted",
    "last chance",
)


def owner_home(person):
    """The person's home of record (first active ownership by start date),
    else None."""
    from community import welcome_letter

    kind, lot = welcome_letter.home_for(person)
    return lot if kind == welcome_letter.OWNER else None


def note(expires_at, *, new_link: bool = False) -> str:
    """The small line under the button."""
    day = formats.date_format(expires_at, "F j, Y")
    first = (
        f"This new link works once and expires on {day}; any earlier link no longer works."
        if new_link
        else f"This link works once and expires on {day}."
    )
    return f"{first} You'll choose a password, then a second way to prove it's you."


def _details() -> dict:
    from community import welcome_letter

    vals = welcome_letter.values()
    return {
        "association": vals["association"],
        "portal_address": vals["portal_address"],
        "contact": vals["contact"],
    }


def why_line(details: dict | None = None, lot=None) -> str:
    """Why this email arrived (owner 2026-12-08: no "ignore it" advice) and
    who to ask: the person was added as a member of the association, with the
    home's address when there is one. Plain facts: the link works once, and
    the portal never asks for a password by email."""
    d = details or _details()
    contact = d["contact"]
    reach = f"email {contact}" if "@" in contact else f"contact {contact}"
    where = f" for {lot.street_address}" if lot is not None and lot.street_address else ""
    return (
        f"You were sent this email because you have been added as a member of "
        f"{d['association']}{where}. Our portal is at {d['portal_address']}. If you have any "
        f"questions, {reach}. We never ask for your password by email."
    )


def _sign_up(link: str, small: str, verify: str) -> str:
    return f"{link}\n\n{small}\n\n{verify}"


def _letter(person, lot, kind: str, link: str, small: str, verify: str, sample: bool) -> dict:
    from community import welcome_letter

    subject, paras = welcome_letter.rendered(
        None if sample else person, None if sample else lot, signup=_MARK, kind=kind
    )
    if paras and not paras[0].lower().startswith("dear "):
        name = "Pat Example" if sample else person.display_name
        paras.insert(0, f"Dear {name},")
    text = "\n\n".join(paras).replace(_MARK, _sign_up(link, small, verify))
    return {
        "subject": subject or f"Welcome to {settings.SITE_NAME}",
        "text": f"{text}\n\n-- \n{settings.SITE_NAME}",
        "button": BUTTON,
    }


def _has_coming_home(person) -> bool:
    """A new owner whose ownership has been recorded but has not started."""
    from community.models import Ownership

    with system_access("invitation email: a home on the way"):
        return Ownership.objects.filter(person=person).exists()


def _no_home(person, link: str, small: str, verify: str, d: dict, sample: bool) -> dict:
    name = "Pat Example" if sample else person.display_name
    new_owner = sample or _has_coming_home(person)
    welcome = (
        f"Welcome to {d['association']}, and welcome to your new home! We're so glad you're "
        "joining our community."
        if new_owner
        else f"Welcome to {d['association']}! We're glad to have you with us."
    )
    text = (
        f"Dear {name},\n\n"
        f"{welcome}\n\n"
        "The community's portal is where neighbors find news, events and meetings, our "
        "governing documents and, for owners, their account and payments, all in one "
        "place. Setting up your account takes only a few minutes:\n\n"
        f"{_sign_up(link, small, verify)}\n\n"
        "We're happy to help with anything at all, so just reach out to the board.\n\n"
        f"Warm regards,\n{d['association']}'s board\n\n"
        f"-- \n{settings.SITE_NAME}"
    )
    return {
        "subject": f"Welcome to {settings.SITE_NAME}: set up your portal account",
        "text": text,
        "button": BUTTON_PLAIN,
    }


def _reminder(person, link: str, expires_at, d: dict, sample: bool) -> dict:
    name = "Pat Example" if sample else person.display_name
    small = note(expires_at, new_link=True)
    text = (
        f"Dear {name},\n\n"
        f"A friendly reminder from {d['association']}'s board: your account on the "
        f"community's owner portal ({d['portal_address']}) is ready for you to set up "
        "whenever you have a few minutes.\n\n"
        f"{_sign_up(link, small, why_line(d))}\n\n"
        "If you need any help, just let the board know.\n\n"
        f"-- \n{settings.SITE_NAME}"
    )
    return {
        "subject": f"A reminder: your invitation to the {settings.SITE_NAME} portal",
        "text": text,
        "button": BUTTON_PLAIN,
        "note": small,
        "version": REMINDER,
    }


def compose(*, person, link: str, expires_at, sample: str = "", reminder: bool = False) -> dict:
    """{"subject", "text", "button", "note", "version"}: the invitation for
    ``person``. ``sample`` ("owner", "household" or "no_home": the roll-out
    page's preview) uses made-up details instead of a person."""
    from community import welcome_letter

    d = _details()
    if reminder:
        return _reminder(person, link, expires_at, d, bool(sample))
    small = note(expires_at)
    if sample:
        version, lot = sample, None
    else:
        kind, lot = welcome_letter.home_for(person)
        version = {welcome_letter.OWNER: OWNER, welcome_letter.HOUSEHOLD: HOUSEHOLD}.get(
            kind, NO_HOME
        )
    verify = why_line(d, lot)
    if version in (OWNER, HOUSEHOLD):
        parts = _letter(person, lot, version, link, small, verify, bool(sample))
    else:
        parts = _no_home(person, link, small, verify, d, bool(sample))
    return {**parts, "note": small, "version": version}


def message(*, person, to: str, link: str, expires_at, reminder: bool = False):
    """The invitation (or its reminder) as an email message, ready to send."""
    from django.core.mail import EmailMultiAlternatives

    from core.email import ACCOUNT, KIND_HEADER

    parts = compose(person=person, link=link, expires_at=expires_at, reminder=reminder)
    mail = EmailMultiAlternatives(
        subject=parts["subject"],
        body=parts["text"],
        from_email=None,
        to=[to],
        headers={KIND_HEADER: ACCOUNT},
    )
    # core.email_html builds the branded HTML from the text on the way out.
    mail.portal_buttons = {link: parts["button"]}
    mail.portal_small = (parts["note"],)
    return mail
