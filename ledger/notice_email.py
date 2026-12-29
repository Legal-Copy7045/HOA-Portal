"""An emailed copy of each collection notice (D153, owner 2026-11-30).

When a delinquency notice (first, second or final) is generated for a
collection case, a copy is emailed, the notice PDF attached, to the owners on
the home's deed today who accepted official notices by email (their sign-in or
contact email and any extra address they asked notices to go to) and, since
2026-12-17 ("hit from all angles"), to the email on file of every other owner
on the deed, login or not (``collection_recipients``; an owner with no email
gets paper only). Tenants, contacts (authorized or view-only)
and former owners never get it. The posted paper letter stays the official
notice; the email says so.

The number of addresses is stored on the append-only ``CollectionLetter``
(``emailed_to``) when the letter is logged; the messages go out after the
transaction commits. Audit and logs carry ids and counts only.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from django.urls import reverse

from core.email import KIND_HEADER, NOTICE
from core.money import format_cents
from core.scoping import system_access
from core.site_name import short_name

logger = logging.getLogger(__name__)

TITLES = {
    "first": "First notice about your past-due account",
    "second": "Second notice about your past-due account",
    "final": "Final notice about your past-due account",
}


def collection_recipients(lot_id: int) -> list[str]:
    """Where a collection letter's email copy goes (owner 2026-12-17: "they
    can be the exception, but can go by email as well (hit from all
    angles)"; "owners need to exist in the portal, whether they choose to
    create a login is their choice"): the consented notice addresses, plus
    the email on file of every other owner on the deed (their sign-in email,
    or the email recorded for them without a login). The mailed letter stays
    the official notice; an owner with no email gets paper only."""
    from community.models import Ownership, Person
    from community.services import email_on_file

    out = set(recipients(lot_id))
    with system_access("collection notice email recipients"):
        people = Person.objects.filter(
            pk__in=Ownership.objects.active().filter(lot_id=lot_id).values("person_id")
        ).select_related("user")
        for person in people:
            address = email_on_file(person)
            if (address or "").strip():
                out.add(address.strip().lower())
    return sorted(out)


def recipients(lot_id: int, *, working: bool = False) -> list[str]:
    """Consented notice addresses of the current owners on the deed.
    ``working``: without any known not to accept mail (``comms.bounces``)."""
    from comms.bounces import Blocked
    from community.models import ContactProfile, Ownership, Person
    from community.services import email_on_file, notice_emails

    with system_access("collection notice email recipients"):
        people = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().filter(lot_id=lot_id).values("person_id")
            ).select_related("user")
        )
        consent = set(
            ContactProfile.objects.filter(
                person__in=people, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
    out: set[str] = set()
    blocked = Blocked() if working else None
    for person in people:
        if person.pk not in consent:
            continue
        address = email_on_file(person)
        if not address:
            continue  # BUG-004: a switched-off login (or no email) gets paper only
        found = {address.strip().lower()} | {e.strip().lower() for e in notice_emails(person) if e}
        out |= {e for e in found if not (blocked and blocked(person.pk, e))}
    return sorted(out)


def account_recipients(account_id: int) -> list[str]:
    """Consented notice addresses of everyone on the deed of one ownership
    account, current or past (a seller's dormant account after a sale)."""
    from community.models import ContactProfile, Ownership, Person
    from community.services import notice_emails

    with system_access("account notice email recipients"):
        people = list(
            Person.objects.filter(
                pk__in=Ownership.objects.filter(account_id=account_id).values("person_id")
            ).select_related("user")
        )
        consent = set(
            ContactProfile.objects.filter(
                person__in=people, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
    out: set[str] = set()
    for person in people:
        if person.pk not in consent:
            continue
        address = person.user.email if person.user_id else person.email
        if address:
            out.add(address.strip().lower())
        out |= {e.strip().lower() for e in notice_emails(person) if e}
    return sorted(out)


def current_owner_recipients(lot_id: int, account_id: int) -> list[str]:
    """``recipients`` of the home who are also on the deed of ``account_id``:
    a sale recorded while the email is being made never sends the seller's
    receipt to the buyer (catch-up #331)."""
    return sorted(set(recipients(lot_id)) & set(account_recipients(account_id)))


def recipients_by_lot() -> dict[int, list[str]]:
    """``recipients`` (``working``) for every home at once (lot id ->
    addresses), in a fixed number of queries (the opening statement run,
    D169): an owner with no working one gets a letter (``paper_mail_groups``)."""
    from comms.bounces import Blocked
    from community.models import ContactMethod, ContactMethodKind, ContactProfile, Ownership
    from community.services import email_on_file

    with system_access("collection notice email recipients"):
        owns = list(Ownership.objects.active().select_related("person__user"))
        people = {o.person_id for o in owns}
        consent = set(
            ContactProfile.objects.filter(
                person_id__in=people, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
        extras: dict[int, set[str]] = {}
        for person_id, value in ContactMethod.objects.filter(
            person_id__in=consent, kind=ContactMethodKind.EMAIL, notices=True
        ).values_list("person_id", "value"):
            if value:
                extras.setdefault(person_id, set()).add(value.strip().lower())
    out: dict[int, set[str]] = {}
    blocked = Blocked()
    for o in owns:
        if o.person_id not in consent:
            continue
        person = o.person
        address = email_on_file(person)
        if not address:
            continue  # BUG-004: a switched-off login (or no email) gets paper only
        found = {address.strip().lower()} | extras.get(o.person_id, set())
        found = {e for e in found if not blocked(o.person_id, e)}
        if found:
            out.setdefault(o.lot_id, set()).update(found)
    return {lot_id: sorted(v) for lot_id, v in out.items()}


def body(kind: str, owed_cents: int) -> str:
    from payments.services import email_pay_lines

    base = settings.PORTAL_BASE_URL
    return "\n".join(
        [
            f"{TITLES.get(kind, 'Notice about your account')}.",
            "",
            "A copy of the notice is attached (PDF). The same notice is being mailed to you "
            "by first-class mail; the mailed letter is the official notice.",
            "",
            f"Amount past due: {format_cents(owed_cents)}.",
            "",
            # Online first (owner 2026-12-04); a check only while accepted.
            *email_pay_lines(
                pay_link=base + reverse("my_account"),
                check_where="The notice says who to make it out to and where to send it.",
            ),
            "",
            "See your account online:",
            base + reverse("my_account"),
            "",
            "If you have already paid, thank you. If you have a question or want to arrange "
            "a payment plan, reply through the Contact the board page on our website or write "
            "to the association at the address on the notice.",
            "",
            "You are getting this copy because your email address is on file for this home. "
            "The letter mailed to the home is the official notice.",
            "",
            f"-- \n{settings.SITE_NAME}",
        ]
    )


def send_after_commit(*, kind: str, owed_cents: int, pdf: bytes, to: list[str]) -> None:
    """Email the copy once the letter is saved. No account or lot number in
    the subject or the file name."""
    if not to:
        return
    subject = f"[{short_name()}] {TITLES.get(kind, 'Notice about your account')}"
    text = body(kind, owed_cents)

    def go():
        connection = get_connection(fail_silently=False)
        failed = 0
        for address in to:
            message = EmailMessage(
                subject,
                text,
                None,
                [address],
                connection=connection,
                headers={KIND_HEADER: NOTICE},  # a bounce is a notice bounce (D74)
            )
            message.attach(f"{kind}-notice.pdf", pdf, "application/pdf")
            try:
                message.send()
            except Exception:
                failed += 1
        if failed:
            logger.warning("ledger.notice_email_failed", extra={"failed": failed})

    transaction.on_commit(go)
