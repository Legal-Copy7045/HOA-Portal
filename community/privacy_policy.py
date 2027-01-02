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
from core.locks import lock

TOPIC = "privacy_policy"
PERMISSION = "help.edit"
MAX_TEXT = 20000
# The day the standard wording last changed.
STANDARD_DATE = datetime.date(2026, 12, 24)

STANDARD = (Path(__file__).parent / "privacy_policy_standard.txt").read_text(encoding="utf-8")


class PolicyError(ValueError):
    """A message for the person editing the policy."""


class NewerVersion(PolicyError):
    """Someone published while this one was being written."""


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
    saved = timezone.localdate(row.saved_at)
    # Back to the standard wording: the later of that day and its own.
    return saved if row.body else max(saved, STANDARD_DATE)


def html() -> str:
    from community import help as helpdocs

    return helpdocs.render_text(body())


def history(limit: int = 20) -> list:
    from community import help as helpdocs

    return helpdocs.text_history(TOPIC, limit)


def version() -> str:
    """The version shown today, for the edit form ("0" before the first)."""
    row = _saved()
    return str(row.pk if row is not None else 0)


def save(text: str, *, actor, request=None, based_on: str | None = None):
    """Publish a new version of the wording at once (append-only); empty goes
    back to the standard wording. ``based_on``: the version the editor saw; a
    newer one is never replaced unseen."""
    from audit.services import record_event
    from community.models import HelpText

    policy.require(actor, PERMISSION)
    text = (text or "").replace("\r\n", "\n").strip()
    if len(text) > MAX_TEXT:
        raise PolicyError(f"Please keep it under {MAX_TEXT:,} characters.")
    if text == STANDARD.strip():
        text = ""
    with transaction.atomic():
        lock(HelpText, TOPIC)
        row = _saved()
        if based_on is not None and based_on != version():
            raise NewerVersion(
                "Someone else published a newer version while you were writing. It is the first "
                "one under Earlier versions. Add what you need from it, then publish again."
            )
        if text == (row.body if row is not None else ""):
            raise PolicyError("Nothing changed.")
        row = HelpText.objects.create(
            topic=TOPIC, body=text, saved_by=None if actor is policy.SYSTEM else actor
        )
        record_event(
            "privacy.policy_saved",
            actor=None if actor is policy.SYSTEM else actor,
            request=request,
            target=row,
            metadata={"standard": not text},
        )
    return row


# --- What is in use today: read from the settings, never edited ------------------------


def _bank_feed_on() -> bool:
    from core import features
    from ledger.bankfeeds import connections

    return features.enabled("bank_feeds") and any(
        connections.configured(conn) for conn in connections.live()
    )


def services() -> list[tuple[str, str]]:
    """(name, what it receives) for each outside service that receives personal
    details and is switched on today. Microsoft Clarity has a part of its own, Page
    recordings, in the template."""
    from accounts import phone_signin
    from comms import inbox_reader, print_mail, push, sms, sms_helper
    from community import assistant
    from core import credentials, features, file_store, offsite
    from payments.services import online_payments_enabled

    phone_codes = phone_signin.feature_on() and phone_signin.provider().available
    helper = (
        " It also helps answer questions typed to the help assistant, after names, addresses and "
        "numbers we recognize are taken out."
        if features.enabled(assistant.FEATURE)
        else ""
    )
    rows = (
        (
            True,
            "Hosting, network security and email",
            "The companies that carry this website's traffic and deliver the portal's email.",
        ),
        (
            online_payments_enabled(),
            "Online payments",
            "Your home, the amount and what you enter on its page, such as your name, email and "
            "card or bank details.",
        ),
        (
            sms.available() and sms.can_send(),
            "Text messages",
            "Your cell number and the text: the texts you turned on, and a safety text if your "
            "phone, email, sign-in or automatic payment details are changed."
            + (
                " If you text the portal's helper, also your question and its answer, which can "
                "show what you asked about your account or home, such as your balance."
                if sms_helper.available()
                else ""
            ),
        ),
        (phone_codes, "Sign-in codes by phone", "Your cell number, if you chose this."),
        (
            print_mail.active(),
            "Printing and mailing",
            "The name, address and letter being mailed.",
        ),
        (
            push.available(),
            "Phone and browser notifications",
            "A short encrypted message through your phone or browser maker, if you turned them on.",
        ),
        (
            inbox_reader.active(),
            "The association's mailbox",
            "Emails you send to the association.",
        ),
        (
            _bank_feed_on(),
            "Bank records",
            "Sends us the association's own bank transactions, which can name who paid.",
        ),
        (
            credentials.is_set("GEMINI_API_KEY"),
            "Google Gemini (AI)",
            "Reads some papers the board or manager files, such as letters to the association, "
            "contracts, vendors' bills and insurance certificates, scanned documents, signed forms "
            "(with their names, homes and signatures) and bank statements, "
            "and helps the board word motions and letters. "
            "People check what matters most." + _emails_read() + helper,
        ),
        (
            features.enabled("claude_connector"),
            "Claude (AI, by Anthropic)",
            "When a board member connects it: what that member's own portal pages show about "
            "homes, requests and the books. It gets lot numbers instead of owners' names and home "
            "addresses, as far as the portal recognizes them in what people wrote. It can't "
            "change anything.",
        ),
        (file_store.on_r2(), "File storage", "Documents and photos kept in the portal."),
        (
            offsite.configured(),
            "Backups",
            "Encrypted copies of the portal's records and files.",
        ),
    )
    return [(name, receives) for on, name, receives in rows if on]


def _emails_read() -> str:
    """Email to the association that the AI reads (D-EMAIL-DOC)."""
    from comms import inbox_reader
    from comms.models import InboundEmail, InboxTopicAddress, InboxTopicKind

    if not inbox_reader.active():  # no new mail comes in; a person can still ask for older mail
        kept = InboundEmail.objects.unscoped("privacy policy: older email").exists()
        older = " It reads an email you sent to the association, and its files, when the board"
        return f"{older} asks it to." if kept else ""
    topics = InboxTopicAddress.objects.filter(active=True, read_since__isnull=False)
    names = [f"{t.local_part}@" for t in topics if t.kind != InboxTopicKind.BILLS]
    if any(t.kind == InboxTopicKind.BILLS for t in topics):  # owners aren't given that one
        names.append("the address vendors send bills to")
    out = " It reads an email you send to the association, and its files, when the board asks it to"
    return f"{out}, and every email sent to {' or '.join(names)}." if names else f"{out}."


def edit_context(text: str | None = None, error: str = "") -> dict:
    row = _saved()  # the wording and its version from one read, so neither is another's
    shown = row.body if row is not None and row.body else STANDARD
    return {
        "form_body": shown if text is None else text,
        "edit_error": error,
        "max_text": MAX_TEXT,
        "history": history(),
        "version": str(row.pk if row is not None else 0),
    }


def periods() -> list[tuple[str, str]]:
    """(what, how long) for the periods the settings hold today."""
    from analytics.services import KEEP_MONTHS, WORD_KEEP_DAYS
    from comms import sent_detail
    from community import assistant, retention
    from community.models import CommunityProfile
    from community.rules import rule
    from core import features

    after = retention.retention_days()
    rows = [
        (
            "Contact details after you leave",
            f"Phone, mailing address, photo and directory choices are cleared after {after:,} "
            "days. Your name, sign-in email and sign-in phone stay with your login."
            if after
            else "Kept with the association's records.",
        ),
        (
            "The cell number of a manager or board member who never had a home here, nor was a "
            "contact for one",
            f"Cleared {retention.STAFF_CELL_DAYS} days after their last role ends.",
        ),
        (
            "The email address of a former owner",
            "Kept with the association's records of who owned each home.",
        ),
        (
            "The list of email the portal sent",
            f"Subjects and shortened addresses for {sent_detail.KEEP_DAYS // 365} years. That an "
            "email was sent to you, and when, stays in the association's records.",
        ),
        (
            "Email you send to the association",
            f"The original for {CommunityProfile.get().inbox_keep_originals_months} months. "
            "What it says stays with the association's records, unless it is junk.",
        ),
        (
            "Network addresses in the security log",
            f"{settings.AUDIT_IP_RETENTION_DAYS:,} days.",
        ),
        (
            "Page and search totals",
            f"{KEEP_MONTHS} months for pages, {WORD_KEEP_DAYS} days for search words.",
        ),
        (
            "When you last used the portal",
            "About half an hour, or until you sign out.",
        ),
    ]
    if features.enabled(assistant.FEATURE):
        days = int(rule("assistant.keep_days") or 0)
        rows.append(
            (
                "Questions to the help assistant",
                (
                    f"{days:,} days, without your name."
                    + (
                        " When you ask by text, our reply too. The board can read them."
                        if features.enabled("sms_helper")
                        else ""
                    )
                )
                if days
                else "Not kept.",
            )
        )
    return rows
