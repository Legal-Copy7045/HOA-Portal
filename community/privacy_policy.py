"""The public privacy policy (D-PRIVACY-POLICY, owner 2026-12-22: "build it and
publish it for now, we can edit it in the future").

One page anyone can read without signing in (``/privacy/``), in two parts:

* **The wording**: ``STANDARD`` (``privacy_policy_standard.txt``) until the board
  saves its own on Edit the privacy policy; then the board's newest version,
  whole. Saving it empty goes back to the standard wording. Each version is a
  new append-only ``HelpText`` row (topic ``TOPIC``), shown through
  ``help.render_text``, which escapes everything.
* **What is in use today** (``services``, ``periods``): read from the portal's
  own settings on every view and never edited, so the page can't go on saying
  a service is off after someone switches it on.

A change to what the portal collects, shares or keeps changes this file too.
"""

from __future__ import annotations

import datetime
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import policy

TOPIC = "privacy_policy"
PERMISSION = "help.edit"
MAX_TEXT = 20000
# The day the standard wording last changed.
STANDARD_DATE = datetime.date(2026, 12, 22)

STANDARD = (Path(__file__).parent / "privacy_policy_standard.txt").read_text(encoding="utf-8")


class PolicyError(ValueError):
    """A message for the person editing the policy."""


def _saved():
    from community import help as helpdocs

    return helpdocs.current_text(TOPIC)


def body() -> str:
    """The wording shown today: the board's own, else the standard one."""
    row = _saved()
    return row.body if row is not None and row.body else STANDARD


def updated_on() -> datetime.date:
    """The day today's wording was published."""
    row = _saved()
    if row is None:
        return STANDARD_DATE
    return max(timezone.localdate(row.saved_at), STANDARD_DATE)


def html() -> str:
    from community import help as helpdocs

    return helpdocs.render_text(body())


def history(limit: int = 20) -> list:
    from community import help as helpdocs

    return helpdocs.text_history(TOPIC, limit)


def save(text: str, *, actor, request=None):
    """Publish a new version of the wording at once (append-only); empty goes
    back to the standard wording."""
    from audit.services import record_event
    from community.models import HelpText

    policy.require(actor, PERMISSION)
    text = (text or "").replace("\r\n", "\n").strip()
    if len(text) > MAX_TEXT:
        raise PolicyError(f"Please keep it under {MAX_TEXT:,} characters.")
    if text == STANDARD.strip():
        text = ""
    row = _saved()
    if text == (row.body if row is not None else ""):
        raise PolicyError("Nothing changed.")
    with transaction.atomic():
        row = HelpText.objects.create(topic=TOPIC, body=text, saved_by=actor)
        record_event(
            "privacy.policy_saved",
            actor=actor,
            request=request,
            target=row,
            metadata={"standard": not text},
        )
    return row


# --- What is in use today: read from the settings, never edited ------------------------


def services() -> list[tuple[str, str]]:
    """(name, what it receives) for each outside service switched on today. Microsoft Clarity's
    entry, which carries links, is in the template."""
    from comms import inbox_reader, print_mail, push, sms
    from community import assistant
    from core import credentials, features
    from payments.services import online_payments_enabled

    rows = [
        (
            "Hosting, network security and email",
            "The companies that carry this website's traffic and deliver the portal's email.",
        )
    ]
    if online_payments_enabled():
        rows.append(
            (
                "Online payments",
                "Your home, the amount and what you enter to pay; your name and email too if you "
                "save a way to pay.",
            )
        )
    if sms.available() and sms.can_send():
        rows.append(("Text messages", "Your cell number and the text, if you turned texts on."))
    if features.enabled("phone_signin"):
        rows.append(("Sign-in codes by phone", "Your cell number, only if you chose this."))
    if print_mail.active():
        rows.append(("Printing and mailing", "The name, address and letter being mailed."))
    if push.configured():
        rows.append(
            (
                "Phone and browser notifications",
                "A short encrypted message through your phone or browser maker, only if you "
                "turned them on.",
            )
        )
    if inbox_reader.active():
        rows.append(("The association's mailbox", "Emails you send to the association."))
    if credentials.is_set("SIMPLEFIN_ACCESS_URL"):
        rows.append(("Bank records", "Reads the association's own bank transactions."))
    if credentials.is_set("GEMINI_API_KEY"):
        rows.append(
            (
                "Google Gemini (AI)",
                "Reads some scanned documents, forms and bank statements for the board; a person "
                "checks what it reads."
                + (
                    " It also helps answer questions typed to the help assistant, after names, "
                    "addresses and numbers we recognize are taken out."
                    if features.enabled(assistant.FEATURE)
                    else ""
                ),
            )
        )
    return rows


def edit_context(text: str | None = None, error: str = "") -> dict:
    return {
        "form_body": body() if text is None else text,
        "edit_error": error,
        "max_text": MAX_TEXT,
        "history": history(),
    }


def periods() -> list[tuple[str, str]]:
    """(what, how long) for the periods the settings hold today."""
    from analytics.services import KEEP_MONTHS, WORD_KEEP_DAYS
    from community import assistant, retention
    from community.rules import rule
    from core import features

    after = retention.retention_days()
    rows = [
        (
            "Contact details after you leave",
            f"Phone, mailing address and directory choices are cleared after {after:,} days."
            if after
            else "Kept with the association's records.",
        ),
        (
            "Network addresses in the security log",
            f"{settings.AUDIT_IP_RETENTION_DAYS:,} days.",
        ),
        (
            "Page and search totals",
            f"{KEEP_MONTHS} months for pages, {WORD_KEEP_DAYS} days for search words.",
        ),
    ]
    if features.enabled(assistant.FEATURE):
        rows.append(
            (
                "Questions to the help assistant",
                f"{int(rule('assistant.keep_days') or 0):,} days, without your name.",
            )
        )
    return rows
