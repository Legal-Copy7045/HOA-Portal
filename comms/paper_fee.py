"""The paper statement fee (D-PAPERFEE, owner 2026-12-17).

The owner asked (2026-12-17) for a fee on paper the association does not have
to send, never on official notices or necessary mail, made obvious to owners,
with the "get these by email" box on every letter that carries it; then
narrowed it: "the fee should probably be a paper statement fee where it's
charged if the HO opts to receive a statement by mail each month, as opposed
to electronically".

* **Off by default.** Nothing is charged until the board records, each with
  its board resolution as the citation, the fee (``notices.paper_fee_cents``)
  and the first mailing day it applies to (``notices.paper_fee_from``).
* **Statements only** (``DOCUMENTS``): every other kind of paper the portal
  mails is official and never carries it (meeting, budget and other notices,
  letters, invitations, copies after a bounce).
* **Who pays.** Only an owner on paper who asked for a statement every month
  (My profile, ``ContactProfile.statement_every_month``): a statement mailed
  because a home owes, to an owner who did not ask, is free.
* **When.** The charge is posted when the letter is recorded mailed (by hand,
  through the print-and-mail service, or with the combined mailing that
  carried it), on or after the start day; a test-mode send or a mailing
  marked not sent charges nothing. One charge per letter (append-only
  ``PaperMailFee``, unique per mailing and letter), an other charge on the
  home's account described "Paper statement fee (<citation>)", priced by the
  rule (``ledger.services.RULE_PRICED_FEES``), posted by the system: the rule
  decides, not the person who clicked. A charge that cannot post (a closed
  month) is skipped with an audit line, never blocking the mailing.
* **Telling owners.** ``owner_words`` and the price on the "every month"
  choice; ``dashboard_notice`` before the start day; ``letter_words`` for the
  box printed on each charged statement.

Audit: ids and amounts only.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import system_access

log = logging.getLogger(__name__)

FEE_RULE = "notices.paper_fee_cents"
FROM_RULE = "notices.paper_fee_from"
MAX_FEE_CENTS = 2_500  # $25 a letter: a typo guard, far above any printing cost

STATEMENTS = "statements"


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
        "association sends them as a service (owner 2026-12-08), by email for free; the fee "
        "only for owners who ask for one by mail every month (owner 2026-12-17).",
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

    @property
    def amount(self) -> str:
        return format_cents(self.cents)

    def in_force(self, on: datetime.date) -> bool:
        return on >= self.starts

    def applies_to(self, doc: str) -> bool:
        return doc == STATEMENTS


def current() -> Fee | None:
    """The board's fee, or None while any part is missing (amount, start day,
    the resolution cited for both)."""
    from community.rules import rule_with_citation

    cents, citation = rule_with_citation(FEE_RULE)
    starts, from_citation = rule_with_citation(FROM_RULE)
    citation = (citation or "").strip()
    if not cents or int(cents) <= 0 or not citation:
        return None
    if not isinstance(starts, datetime.date) or not (from_citation or "").strip():
        return None
    return Fee(cents=int(cents), starts=starts, citation=citation)


SNAPSHOT = "paper_fee"


def snapshot() -> dict:
    """The fee as it stands, saved on a statement batch when it is prepared
    (Aikido PR 208): what its letters print and what recording it mailed
    charges, whatever the board changes later. {} with no fee."""
    fee = current()
    if fee is None:
        return {}
    return {
        SNAPSHOT: {"cents": fee.cents, "starts": fee.starts.isoformat(), "citation": fee.citation}
    }


def fee_of(mailing) -> Fee | None:
    """The fee saved on a batch when it was prepared, or None: a batch
    prepared with no fee (or before 0.128.0) never carries or charges one."""
    saved = (getattr(mailing, "shared_values", None) or {}).get(SNAPSHOT)
    if not saved:
        return None
    try:
        return Fee(
            cents=int(saved["cents"]),
            starts=datetime.date.fromisoformat(saved["starts"]),
            citation=str(saved["citation"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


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


def choice_counts() -> bool:
    """Does an owner's "every month" choice mean anything now? Not while the
    board mails every paper home a statement anyway (rule
    ``statements.paper_every_home``): then My profile hides the choice, and
    nobody pays for it (0.128.0 review BUG-002)."""
    from comms import paper_statements

    return not paper_statements.every_paper_home()


def _asked(person_ids, lot_id: int | None = None) -> bool:
    """Has any of these people, on paper, asked for a statement every month?
    With a home: only someone on its deed now (0.128.0 review BUG-001)."""
    from community.models import ContactProfile, Ownership
    from community.services import EMAIL, delivery_choice

    if not choice_counts():
        return False
    with system_access("paper fee delivery choice"):
        ids = list(person_ids)
        if lot_id is not None:
            ids = list(
                Ownership.objects.active()
                .filter(lot_id=lot_id, person_id__in=ids)
                .values_list("person_id", flat=True)
            )
        profiles = ContactProfile.objects.filter(person_id__in=ids, statement_every_month=True)
        return any(delivery_choice(p) != EMAIL for p in profiles)


def _lot_id(group: dict) -> int | None:
    lot = group.get("lot")
    if lot is None:
        return None
    return int(getattr(lot, "pk", lot))


def letter_pays(group: dict, *, lot_id: int | None = None) -> bool:
    """A statement carries the fee when an owner on it asked for a paper
    statement every month (owner 2026-12-17: "charged if the HO opts to
    receive a statement by mail each month, as opposed to electronically")."""
    people = [int(p) for p in group.get("people", [])]
    return bool(people) and _asked(people, lot_id)


# --- Words -------------------------------------------------------------------------------


def _long(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def letter_words(mailing, group: dict | None = None, *, on=None) -> tuple[str, ...]:
    """The fee lines for the "get these by email" box on one letter, or ()
    when the letter carries no fee (official, the fee off, someone on it
    chose email)."""
    fee = fee_of(mailing)
    if fee is None or not optional_for(mailing, fee):
        return ()
    if group is not None and "people" not in group and "index" in group:
        # A letter as Paper mail lays it out: its saved group by index.
        groups = mailing.groups or []
        index = int(group["index"])
        group = groups[index] if 0 <= index < len(groups) else None
    if group is not None and not letter_pays(group, lot_id=_lot_id(group)):
        return ()
    return box_lines(fee, on=on or getattr(mailing, "letter_date", None))


def box_lines(fee: Fee | None = None, *, on=None) -> tuple[str, ...]:
    """Two short lines for the printed box (each fits the box's text column):
    the fee this statement added, or, before the start day, when it starts."""
    fee = current() if fee is None else fee
    if fee is None:
        return ()
    on = on or timezone.localdate()
    if fee.in_force(on):
        return (
            f"Paper statement fee: this copy added {fee.amount} to your account.",
            "Choose email, or stop monthly paper, and it is free.",
        )
    return (
        f"From {_long(fee.starts)}, each monthly paper statement adds",
        f"a {fee.amount} fee. Choose email and it is free.",
    )


def owner_words(fee: Fee | None = None) -> str:
    """The fee, stated where an owner asks for a paper statement every month,
    or "" with no fee."""
    fee = current() if fee is None else fee
    if fee is None:
        return ""
    start = "Each" if fee.in_force(timezone.localdate()) else f"From {_long(fee.starts)}, each"
    return (
        f"{start} statement mailed to you because you asked for one every month adds a "
        f"{fee.amount} paper statement fee to your account. Email is free, and so are "
        "official notices and letters."
    )


# --- Charging ----------------------------------------------------------------------------


def _sent_groups(mailing) -> set[int] | None:
    """Letter indexes the print-and-mail service took (None: by hand, all)."""
    from comms.models import CombinedPart, ProviderMailing

    with system_access("paper fee pieces"):
        row = ProviderMailing.objects.filter(mailing=mailing).first()
        if row is not None:
            return _went_out(row)
        # A part closed with its combined mailing: the envelopes it took.
        part = CombinedPart.objects.filter(part=mailing).select_related("combined").last()
        if part is None:
            return None
        combined = part.combined
        crow = ProviderMailing.objects.filter(mailing=combined).first()
        if crow is None:
            return None
        envelopes = _went_out(crow)
    out: set[int] = set()
    for i, envelope in enumerate(combined.groups or []):
        if i not in envelopes:
            continue
        for mailing_id, index in envelope.get("parts", []):
            if int(mailing_id) == mailing.pk:
                out.add(int(index))
    return out


# A piece the service never mailed (0.128.0 review BUG-003): failed or
# cancelled, or a Sandbox Mode test letter.
NOT_MAILED = ("failed", "canceled", "cancelled")


def _went_out(provider_mailing) -> set[int]:
    """Letter indexes of a service mailing's pieces that went out: never a
    piece the service reported failed or cancelled, or a sandbox letter."""
    from comms.models import ProviderPiece, ProviderPieceEvent

    pieces = dict(
        ProviderPiece.objects.filter(provider_mailing=provider_mailing).values_list("pk", "group")
    )
    dropped = set(
        ProviderPieceEvent.objects.filter(piece_id__in=list(pieces))
        .filter(
            Q(field=ProviderPieceEvent.STATUS, value__in=NOT_MAILED)
            | Q(field=ProviderPieceEvent.SANDBOX, value="true")
        )
        .values_list("piece_id", flat=True)
    )
    return {group for pk, group in pieces.items() if pk not in dropped}


def description(doc: str, citation: str) -> str:
    return f"Paper statement fee ({citation})"[:200]


def on_held_mailed(mailing, index: int, *, request=None, refused: list | None = None) -> int:
    """The fee on one letter a print-and-mail send held back, now mailed by
    hand (D-ONE-SHEET); in a combined envelope, on each document in it.
    ``refused`` gets the letters whose fee could not be charged."""
    from comms import combine

    today = timezone.localdate()
    parts = {m.pk: m for m in combine.parts(mailing)}
    if not parts:
        return on_mailed(mailing, today, request=request, letters={index}, refused=refused)
    inside = (mailing.groups or [])[index].get("parts", [])
    return sum(
        on_mailed(parts[int(mid)], today, request=request, letters={int(i)}, refused=refused)
        for mid, i in inside
        if int(mid) in parts
    )


def on_mailed(
    mailing, mailed_on: datetime.date, *, request=None, letters=None, refused: list | None = None
) -> int:
    """Charge the fee on each paying letter of a mailing just recorded mailed.
    Called by ``papermail.record_mailed`` inside its transaction; each charge
    in its own savepoint, so a refusal never undoes the mailing. ``letters``:
    only these letter indexes (``on_held_mailed``). ``refused`` gets the indexes
    whose fee could not be charged. Returns the number of letters charged."""
    fee = fee_of(mailing)
    if fee is None or not fee.in_force(mailed_on):
        return 0
    # Only letters printed with the fee in force: each says what it added
    # (0.128.0 review CLM-001); a letter printed before the first day said
    # when the fee starts, so it is never charged.
    if not fee.in_force(getattr(mailing, "letter_date", None) or mailed_on):
        return 0
    doc = document_of(mailing)
    if not fee.applies_to(doc):
        return 0
    from comms.models import PaperMailFee
    from community.models import Lot
    from ledger import services
    from ledger.models import EntryKind

    sent = _sent_groups(mailing) if letters is None else letters
    charged = 0
    today = timezone.localdate()
    for index, group in enumerate(mailing.groups or []):
        if sent is not None and index not in sent:
            continue
        lot_id = _lot_id(group)
        if lot_id is None or not letter_pays(group, lot_id=lot_id):
            continue
        with system_access("paper fee charge"):
            lot = Lot.objects.filter(pk=lot_id).first()
            account_id = _letter_account(mailing, group, lot_id) if lot is not None else None
        if lot is None or account_id is None or not _open_today(lot_id, account_id, today):
            continue  # the home was sold: a buyer never pays for a seller's choice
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
            log.info(
                "paper fee skipped for mailing %s letter %s: %s",
                mailing.pk,
                index,
                type(exc).__name__,
            )
            record_event(
                "mailing.paper_fee_skipped",
                actor=None,
                request=request,
                target=mailing,
                metadata={"letter": index, "lot_id": lot_id},
            )
            if refused is not None:
                refused.append(index)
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


def _letter_account(mailing, group: dict, lot_id: int) -> int | None:
    """The account the letter was printed for (0.128.0 review BUG-001): the
    one saved when the batch was prepared, or (an older batch) the one open
    on the letter's date; never simply today's, so a buyer never pays for a
    seller's choice."""
    from ledger import accounts

    if group.get("account"):
        return int(group["account"])
    on = getattr(mailing, "letter_date", None) or timezone.localdate()
    return accounts.account_on(lot_id, on)


def _open_today(lot_id: int, account_id: int, today: datetime.date) -> bool:
    """Is the letter's account still the home's open account? A sale closed
    between printing and mailing ends the seller's account: no fee."""
    from ledger import accounts

    return accounts.account_on(lot_id, today) == account_id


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
    fee = fee_of(mailing)  # the fee kept on the batch, as its letters print it
    if fee is None or not optional_for(mailing, fee):
        return None
    if not fee.in_force(getattr(mailing, "letter_date", None) or timezone.localdate()):
        return None  # printed before the first day: never charged
    paying = sum(1 for g in (mailing.groups or []) if letter_pays(g, lot_id=_lot_id(g)))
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
    dismissed)"): for an owner on the deed, on paper, who asked for a
    statement every month, until the first day or until they dismiss it."""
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
    if profile is None or not profile.statement_every_month or delivery_choice(profile) == EMAIL:
        return None
    if not choice_counts():
        return None
    if reminders.dismissed(user, reminders.PAPER_FEE):
        return None
    return {
        "starts": _long(fee.starts),
        "amount": fee.amount,
        "can_dismiss": reminders.may_dismiss(user),
        "key": reminders.PAPER_FEE,
    }
