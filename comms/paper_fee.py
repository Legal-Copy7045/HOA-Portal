"""The paper mail fee (D-PAPERFEE, owner 2026-12-17).

The owner asked (2026-12-17): "Allow the board to decide if paper documents
get a paper fee ... the fee is for documents that don't have to be sent, but
isn't there for official notices"; "don't charge a convenience fee for
[what is legally required], or for necessary paper mailing such as invite
emails, but if they request paper statements for example, there's a fee";
owners who chose paper *and* owners who never turned on email pay it; it
must be obvious before they choose, and every letter that carries the fee
prints the "get these by email" box.

* **Off by default.** Nothing is charged until the board records, each with
  its board resolution as the citation, the fee (``notices.paper_fee_cents``)
  and the first mailing day it applies to (``notices.paper_fee_from``).
  ``notices.paper_fee_documents`` says which optional documents carry it.
* **Only optional documents** (``DOCUMENTS``): a document the Act, the
  Declaration or the association's own processes require it to send is
  official and never carries the fee, whatever the board sets. A document
  type that is unclear is official until the owner decides
  (``UNCLEAR``). Today the optional ones are the periodic paper statements
  and announcements the board marks optional when it writes them (a
  newsletter).
* **Who pays.** A letter of an optional document carries the fee when no
  owner named on it has chosen email (they chose paper, never answered, or
  have no sign-in). A paper copy sent because an email bounced never does.
* **When.** The charge is posted when the letter is recorded mailed (by hand,
  through the print-and-mail service, or with the combined mailing that
  carried it), on or after the start day; a test-mode send or a mailing
  marked not sent charges nothing. One charge per letter (append-only
  ``PaperMailFee``, unique per mailing and letter), an other charge on the
  home's account described "Paper mail fee: <document> (<citation>)", priced
  by the rule (``ledger.services.RULE_PRICED_FEES``), posted by the system:
  the rule decides, not the person who clicked. A charge that cannot post (a
  closed month) is skipped with an audit line, never blocking the mailing.
* **Telling owners.** ``owner_words`` for the delivery choice, My profile and
  My items; ``letter_words`` for the box printed on each optional letter:
  before the start day it says when the fee starts, from then that this
  copy added the fee and that email is free.

Audit: ids and amounts only.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import system_access

log = logging.getLogger(__name__)

FEE_RULE = "notices.paper_fee_cents"
FROM_RULE = "notices.paper_fee_from"
DOCS_RULE = "notices.paper_fee_documents"
MAX_FEE_CENTS = 2_500  # $25 a letter: a typo guard, far above any printing cost

STATEMENTS, NEWSLETTERS = "statements", "newsletters"


@dataclass(frozen=True)
class DocumentType:
    key: str
    label: str
    official: bool
    basis: str  # why, with the source


# Every kind of paper the portal mails, classified (owner 2026-12-17: check
# what is legally required; necessary mail such as invitations is free too).
# Sources: 68 Pa.C.S. Chapter 53 (docs/reference/pa-68-*.txt) and the
# recorded Declaration (12/16/2022). A test keeps every mailing kind and
# every prefer-email letter kind classified here.
DOCUMENTS: tuple[DocumentType, ...] = (
    DocumentType(
        "meeting",
        "Meeting notices",
        True,
        "68 Pa.C.S. § 5308(a)-(b): notice of every owners' meeting is mailed to each home "
        "unless the owner agreed to email; Declaration § 13.1.",
    ),
    DocumentType(
        "budget",
        "Proposed and adopted budget notices",
        True,
        "68 Pa.C.S. § 5303(b): the board delivers a copy of each budget it approves to all owners.",
    ),
    DocumentType(
        "special_assessment",
        "Special assessment notices",
        True,
        "Declaration § 8.9: notice of a further assessment in writing to all owners; § 5303(b) "
        "for capital expenditures.",
    ),
    DocumentType(
        "voting",
        "Voting notices",
        True,
        "Official (owner 2026-12-17: no fee): a vote's notice is part of the vote's record "
        "(§ 5308, the Bylaws).",
    ),
    DocumentType(
        "annual_accounting",
        "Annual accounting and financial statements",
        True,
        "Declaration § 8.8 (itemized accounting to all owners); § 5316(b) (a copy on request "
        "within 30 days).",
    ),
    DocumentType(
        "collection",
        "Delinquency and collection letters",
        True,
        "Declaration § 8.12 and the collection policy; their mailing cost follows "
        "collections.mailing_costs_chargeable, never this fee.",
    ),
    DocumentType(
        "violation",
        "Violation and hearing notices",
        True,
        "68 Pa.C.S. § 5302(a)(11): fines only after notice and an opportunity to be heard.",
    ),
    DocumentType(
        "arc_decision",
        "Architectural review decisions",
        True,
        "Declaration Article VII (approval before building); the decision is the owner's record.",
    ),
    DocumentType(
        "resale",
        "Resale certificates",
        True,
        "68 Pa.C.S. § 5407: its own fee (resale.fee_cents), never this one.",
    ),
    DocumentType(
        "invitation",
        "Invitations and welcome letters",
        True,
        "Necessary mail (owner 2026-12-17): how an owner signs up and turns on email.",
    ),
    DocumentType(
        "bounce_copy",
        "Paper copies after an email bounced",
        True,
        "The owner chose email; the copy follows the notice it replaces.",
    ),
    DocumentType(
        "letters",
        "Letters and certificates, one home's letters and other letters",
        True,
        "Official (owner 2026-12-17: no fee): most are notices or answers to an owner's request.",
    ),
    DocumentType(
        "board_letter",
        "The annual board letter",
        True,
        "Official (owner 2026-12-17: no fee).",
    ),
    DocumentType(
        STATEMENTS,
        "Account statements mailed on paper",
        False,
        "No section of the Act or the Declaration requires periodic statements: the "
        "association sends them as a service (owner 2026-12-08), by email for free.",
    ),
    DocumentType(
        NEWSLETTERS,
        "Announcements the board marks optional (newsletters)",
        False,
        "Optional reading the board chose to mail; marked when it is written.",
    ),
)
BY_KEY = {d.key: d for d in DOCUMENTS}
# Types awaiting the owner's decision (official until then); none since 2026-12-17.
UNCLEAR: tuple[str, ...] = ()


class PaperFeeError(ValueError):
    """A refusal safe to show."""


@dataclass(frozen=True)
class Fee:
    cents: int
    starts: datetime.date
    citation: str
    documents: frozenset[str]

    @property
    def amount(self) -> str:
        return format_cents(self.cents)

    def in_force(self, on: datetime.date) -> bool:
        return on >= self.starts

    def applies_to(self, doc: str) -> bool:
        d = BY_KEY.get(doc)
        return d is not None and not d.official and doc in self.documents


def current() -> Fee | None:
    """The board's fee, or None while any part is missing (amount, start day,
    the resolution cited for both) or it applies to no document."""
    from community.rules import rule_with_citation

    cents, citation = rule_with_citation(FEE_RULE)
    starts, from_citation = rule_with_citation(FROM_RULE)
    docs, _c = rule_with_citation(DOCS_RULE)
    citation = (citation or "").strip()
    if not cents or int(cents) <= 0 or not citation:
        return None
    if not isinstance(starts, datetime.date) or not (from_citation or "").strip():
        return None
    chosen = frozenset(
        k for k in str(docs or "").split(",") if k.strip() in BY_KEY and not BY_KEY[k].official
    )
    if not chosen:
        return None
    return Fee(cents=int(cents), starts=starts, citation=citation, documents=chosen)


def chosen_labels(fee: Fee) -> list[str]:
    return [d.label for d in DOCUMENTS if d.key in fee.documents]


# --- Which document a mailing is -------------------------------------------------------


def document_of(mailing) -> str:
    """The DOCUMENTS key of a mailing's letters (a combined mailing is
    none of them: its parts are charged one by one when it closes them)."""
    from comms.models import MailingKind

    kind = mailing.kind
    if kind == MailingKind.STATEMENT:
        return STATEMENTS
    if kind == MailingKind.MEETING:
        return "meeting"
    if kind == MailingKind.BUDGET:
        return "budget"
    if kind == MailingKind.VOTING:
        return "voting"
    if kind == MailingKind.TEMPLATE:
        return "letters"
    if kind == MailingKind.COMBINED:
        return ""
    comm = communication_of(mailing)
    if comm is not None:
        from comms.services import ANNOUNCEMENT_KIND

        if comm.kind == ANNOUNCEMENT_KIND and (comm.options or {}).get("optional"):
            return NEWSLETTERS
        if comm.kind == "special_assessment":
            return "special_assessment"
        if comm.kind in ("budget_proposed", "budget_adopted"):
            return "budget"
        if comm.kind == "meeting":
            return "meeting"
        if comm.kind == "statement":
            return STATEMENTS
    return "letters"


def communication_of(mailing):
    """The owner communication whose release queued this mailing, if any."""
    from comms.models import CommunicationRelease, OwnerCommunication

    if mailing.pk is None:
        return None
    with system_access("paper fee communication"):
        release = CommunicationRelease.objects.filter(mailing=mailing).first()
        if release is None:
            return None
        return OwnerCommunication.objects.filter(pk=release.communication_id).first()


def optional_for(mailing, fee: Fee | None = None) -> bool:
    fee = current() if fee is None else fee
    return fee is not None and fee.applies_to(document_of(mailing))


# --- Who pays --------------------------------------------------------------------------


def _chose_email(person_ids) -> bool:
    """Has any of these people chosen email (the one delivery choice)?"""
    from community.models import ContactProfile
    from community.services import EMAIL, delivery_choice

    with system_access("paper fee delivery choice"):
        profiles = ContactProfile.objects.filter(person_id__in=list(person_ids))
        return any(delivery_choice(p) == EMAIL for p in profiles)


def letter_pays(group: dict) -> bool:
    """A letter of an optional document carries the fee when nobody on it
    chose email (owner 2026-12-17: chose paper, or never turned on email)."""
    people = [int(p) for p in group.get("people", [])]
    return bool(people) and not _chose_email(people)


# --- Words -------------------------------------------------------------------------------


def _long(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def letter_words(mailing, group: dict | None = None, *, on=None) -> tuple[str, ...]:
    """The fee lines for the "get these by email" box on one letter, or ()
    when the letter carries no fee (official, the fee off, someone on it
    chose email)."""
    fee = current()
    if fee is None or not optional_for(mailing, fee):
        return ()
    if group is not None and "people" not in group and "index" in group:
        # A letter as Paper mail lays it out: its saved group by index.
        groups = mailing.groups or []
        index = int(group["index"])
        group = groups[index] if 0 <= index < len(groups) else None
    if group is not None and not letter_pays(group):
        return ()
    return box_lines(fee, on=on or getattr(mailing, "letter_date", None))


def box_lines(fee: Fee | None = None, *, on=None) -> tuple[str, ...]:
    """Two short lines for the printed box (each fits the box's text column):
    the fee this copy added, or, before the start day, when it starts."""
    fee = current() if fee is None else fee
    if fee is None:
        return ()
    on = on or timezone.localdate()
    if fee.in_force(on):
        return (
            f"Paper fee: mailing this copy added {fee.amount} to your account.",
            "Choose email and future copies are free.",
        )
    return (
        f"From {_long(fee.starts)}, each paper copy adds a {fee.amount} fee",
        "to your account. Choose email and they are free.",
    )


def per_noun(fee: Fee) -> str:
    """ "statement", "newsletter" or "statement or newsletter"."""
    nouns = {STATEMENTS: "statement", NEWSLETTERS: "newsletter"}
    return " or ".join(nouns[k] for k in (STATEMENTS, NEWSLETTERS) if k in fee.documents)


def owner_words(fee: Fee | None = None) -> str:
    """The warning an owner reads before choosing paper (the delivery
    choice, My profile, My items), or "" with no fee."""
    fee = current() if fee is None else fee
    if fee is None:
        return ""
    when = "" if fee.in_force(timezone.localdate()) else f" from {_long(fee.starts)}"
    return (
        f"Paper costs extra{when}: each {per_noun(fee)} mailed to you on paper adds a "
        f"{fee.amount} paper fee to your account. You pay it if you choose paper, and also if "
        "you have not chosen email. Email is free. Official notices, such as meeting and "
        "budget notices, are always free on paper."
    )


def button_suffix(fee: Fee | None = None) -> str:
    """ " ($2.00 per statement or newsletter)" for the paper button, or ""."""
    fee = current() if fee is None else fee
    if fee is None:
        return ""
    return f" ({fee.amount} per {per_noun(fee)})"


# --- Charging ----------------------------------------------------------------------------


def _sent_groups(mailing) -> set[int] | None:
    """Letter indexes the print-and-mail service took (None: by hand, all)."""
    from comms.models import CombinedPart, ProviderMailing, ProviderPiece

    with system_access("paper fee pieces"):
        row = ProviderMailing.objects.filter(mailing=mailing).first()
        if row is not None:
            return set(
                ProviderPiece.objects.filter(provider_mailing=row).values_list("group", flat=True)
            )
        # A part closed with its combined mailing: the envelopes it took.
        part = CombinedPart.objects.filter(part=mailing).select_related("combined").last()
        if part is None:
            return None
        combined = part.combined
        crow = ProviderMailing.objects.filter(mailing=combined).first()
        if crow is None:
            return None
        envelopes = set(
            ProviderPiece.objects.filter(provider_mailing=crow).values_list("group", flat=True)
        )
    out: set[int] = set()
    for i, envelope in enumerate(combined.groups or []):
        if i not in envelopes:
            continue
        for mailing_id, index in envelope.get("parts", []):
            if int(mailing_id) == mailing.pk:
                out.add(int(index))
    return out


def description(doc: str, citation: str) -> str:
    noun = {STATEMENTS: "statement mailed on paper", NEWSLETTERS: "newsletter mailed on paper"}
    return f"Paper mail fee: {noun.get(doc, 'paper copy')} ({citation})"[:200]


def on_mailed(mailing, mailed_on: datetime.date, *, request=None) -> int:
    """Charge the fee on each paying letter of a mailing just recorded mailed.
    Called by ``papermail.record_mailed`` inside its transaction; each charge
    in its own savepoint, so a refusal never undoes the mailing. Returns the
    number of letters charged."""
    fee = current()
    if fee is None or not fee.in_force(mailed_on):
        return 0
    doc = document_of(mailing)
    if not fee.applies_to(doc):
        return 0
    from comms.models import PaperMailFee
    from community.models import Lot
    from ledger import accounts, services
    from ledger.models import EntryKind

    sent = _sent_groups(mailing)
    charged = 0
    today = timezone.localdate()
    for index, group in enumerate(mailing.groups or []):
        if sent is not None and index not in sent:
            continue
        if not letter_pays(group):
            continue
        lot_id = int(group["lot"])
        with system_access("paper fee charge"):
            lot = Lot.objects.filter(pk=lot_id).first()
            account_id = accounts.account_on(lot_id, today) if lot is not None else None
        if lot is None or account_id is None:
            continue
        try:
            with transaction.atomic(), system_access("paper fee charge"):
                entry = services.post_charge(
                    lot=lot,
                    kind=EntryKind.OTHER_CHARGE,
                    amount_cents=fee.cents,
                    description=description(doc, fee.citation),
                    account_id=account_id,
                    by_rule=FEE_RULE,
                    actor=SYSTEM,
                )
                row = PaperMailFee.objects.create(
                    mailing=mailing,
                    letter=index,
                    lot_id=lot_id,
                    entry=entry,
                    amount_cents=fee.cents,
                    document=doc,
                    citation=fee.citation[:200],
                )
        except (services.LedgerError, IntegrityError) as exc:
            log.info("paper fee skipped for mailing %s letter %s: %s", mailing.pk, index, exc)
            record_event(
                "mailing.paper_fee_skipped",
                actor=None,
                request=request,
                target=mailing,
                metadata={"letter": index, "lot_id": lot_id},
            )
            continue
        charged += 1
        record_event(
            "mailing.paper_fee_charged",
            actor=None,
            request=request,
            target=row,
            metadata={
                "mailing_id": mailing.pk,
                "letter": index,
                "lot_id": lot_id,
                "entry_id": entry.pk,
                "amount_cents": fee.cents,
            },
        )
    return charged


def charged_for(mailing) -> dict:
    """{"letters": n, "cents": total} charged for a mailing (its page)."""
    from comms.models import PaperMailFee

    with system_access("paper fee summary"):
        rows = list(
            PaperMailFee.objects.filter(mailing=mailing).values_list("amount_cents", flat=True)
        )
    return {"letters": len(rows), "cents": sum(rows), "amount": format_cents(sum(rows))}


def expected_for(mailing) -> dict | None:
    """Before mailing: how many letters would carry the fee if mailed today
    (the mailing's page and the paper statements card), or None."""
    fee = current()
    if fee is None or not optional_for(mailing, fee):
        return None
    paying = sum(1 for g in (mailing.groups or []) if letter_pays(g))
    return {
        "letters": paying,
        "amount": fee.amount,
        "total": format_cents(paying * fee.cents),
        "in_force": fee.in_force(timezone.localdate()),
        "starts": _long(fee.starts),
    }


# --- The notice period on the dashboard ----------------------------------------------------


def dashboard_notice(user) -> dict | None:
    """The dismissable dashboard warning while a fee the board set is not in
    force yet (owner 2026-12-17: "I could decide to turn it on in 60 days
    time and a warning would show for that time period (that can be
    dismissed)"): for an owner on the deed who has not chosen email, until
    the first day or until they dismiss it. None otherwise."""
    from accounts import reminders
    from community.models import ContactProfile
    from community.services import EMAIL, delivery_choice
    from core import policy

    fee = current()
    if fee is None or fee.in_force(timezone.localdate()):
        return None
    roles = policy.roles_for(user)
    if not roles.owned_lot_ids or not roles.person_id:
        return None
    profile = ContactProfile.objects.for_user(user).filter(person_id=roles.person_id).first()
    if delivery_choice(profile) == EMAIL:
        return None
    if reminders.dismissed(user, reminders.PAPER_FEE):
        return None
    return {
        "starts": _long(fee.starts),
        "amount": fee.amount,
        "noun": per_noun(fee),
        "answered": bool(profile and profile.consent_changed_at),
        "can_dismiss": reminders.may_dismiss(user),
        "key": reminders.PAPER_FEE,
    }
