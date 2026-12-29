"""The resale certificate (68 Pa.C.S. § 5407; 0.89.0, owner 2026-12-09, D192).

This module gathers the certificate's facts (data, each from where the
portal keeps it), says what Issue still needs, works out who signs and in
what capacity, and builds the PDF with its attachments. Every word printed
is in ``ledger.letters`` (the "Resale certificate wording" section), so
counsel's edits are a one-file change.

* Items 1 to 17 follow § 5407(a) in its order (``docs/reference/pa-68-5407.txt``).
  Community-wide answers are governing rules (group "Resale", each with its
  citation, on the setup wizard's Resale step);
  item 11's answer for the home is on the request. None has a default:
  ``issue_problems`` names each missing answer and Issue is refused.
* The issuer is the signatory (D192): no separate signing step. At Issue
  the signature block names them, their capacity (the D142 wording,
  ``core.capacity``) and their authority (the office record and the Bylaws
  provision, or the management agreement's date); the PDF is sealed with
  the document seal (``documents.esign_seal``) when one is set up, and its
  SHA-256 is kept so Verify a signed document recognises it.
* The Declaration, Bylaws and Rules and Regulations accompany the
  certificate (§ 5407(a)'s introduction): listed after the items, their
  PDFs appended as Attachment E; Issue is refused while one is missing.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import hashlib
import io
from dataclasses import dataclass, field

from django.utils import timezone

from community.models import CommunityProfile
from community.rules import REGISTRY, rule
from core import needs, pdf
from core.needs import Need
from core.policy import SYSTEM
from core.scoping import internal, system_access
from ledger.models import EntryKind

# --- The community-wide answers (governing rules) -----------------------------------------

# (choice rule, the answers that need the details rule, the details rule)
CHOICE_RULES: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("resale.cert.voting", (), None),
    ("resale.cert.master", ("is_master", "part_of", "could"), "resale.cert.master_details"),
    ("resale.cert.timeshare", ("some",), "resale.cert.timeshare_units"),
    ("resale.cert.merger", ("retained",), "resale.cert.merger_details"),
)
NO_INSURANCE = "resale.cert.no_insurance"
OFFICER_AUTHORITY = "resale.cert.officer_authority"
MANAGEMENT_AGREEMENT = "resale.cert.management_agreement_date"

RENEWALS_FIRST = Need(
    "Item 9 needs the insurance: add the policy under Renewals, or, when the Association has "
    "none, say so on Community settings.",
    "renewals",
    action="Add it",
)
ALTERATIONS = ("unapproved", "structure")  # item 10: alterations and improvements
# D-BALANCE-UNKNOWN: a certificate or payoff page would say that nothing is owed.
BALANCE_FIRST = Need(
    "This home's balance from before the portal isn't loaded, so this would say that nothing is "
    "owed: load the opening balances (again, if this home's was reversed), or say on Community "
    "settings that there are none left to load. Until then, whoever keeps the earlier accounts "
    "states the balance.",
    "opening_balances",
    action="Load them",
)
CHANGED_HANDS = "The home has changed hands; a new owner must request their own certificate"
RESERVE_FIRST = Need(
    "Item 5 needs the reserve balance: start the books, or record the reserve's starting "
    "balance in the reserve plan's settings.",
    "reserve_plan",
    anchor="plan-settings",
)
UNIT_ANSWER = (
    "Item 11 for this home: say whether the board knows of any violation of governmental "
    "requirements or hazardous condition on the home or its limited common elements."
)

# --- Answered on each certificate (D-NEEDS, owner 2026-12-12) -------------------------------
# What the board knows on the certificate's date is answered on the certificate itself,
# prefilled from the last one issued (``prefill``), not kept as a standing setting.

# (request field, item, what it states): typed text; "None" is an answer (C-8).
PER_CERT_TEXT = (
    ("other_fees", 3, "other fees payable by unit owners"),
    ("reserve_designations", 5, "reserves designated for specified projects"),
    ("judgments", 8, "judgments against the association and pending suits"),
)
# (answer field, details field, the answer that needs details, item, what it states).
PER_CERT_CHOICES = (
    (
        "area_gov_answer",
        "area_gov",
        "stated",
        11,
        "violations of governmental requirements elsewhere in the community",
    ),
    ("hazardous_answer", "hazardous", "stated", 11, "hazardous conditions in the community"),
    ("termination_answer", "termination", "outstanding", 14, "an agreement to terminate"),
)
PER_CERT_FIELDS = tuple(f for f, _n, _w in PER_CERT_TEXT) + tuple(
    x for a, d, *_ in PER_CERT_CHOICES for x in (a, d)
)
# Where a community had these as standing settings before D-NEEDS: the first
# certificate's prefill (never printed unless the board saves it).
_LEGACY_PROFILE = {
    "other_fees": "resale_other_fees",
    "reserve_designations": "resale_reserve_designations",
    "judgments": "resale_judgments",
}
_LEGACY_RULES = {
    "area_gov_answer": "resale.cert.gov_requirements",
    "area_gov": "resale.cert.gov_requirements_details",
    "hazardous_answer": "resale.cert.hazardous",
    "hazardous": "resale.cert.hazardous_details",
    "termination_answer": "resale.cert.termination",
    "termination": "resale.cert.termination_details",
}


def answered(obj) -> bool:
    """Whether any of this certificate's own answers has been saved."""
    return any((getattr(obj, f) or "").strip() for f in PER_CERT_FIELDS)


FEES_SOURCE = "item 3 from Fees and fines"


@internal("resale certificate: prefill")
def prefill(obj) -> tuple[dict[str, str], str]:
    """The answers the form starts from (``_prefill``), with item 3 always
    today's Fees and fines schedule (D-FEES, owner 2026-12-17): the fees
    owners pay now, not what an earlier certificate said."""
    from ledger import fee_schedule

    values, source = _prefill(obj)
    values = {**values, "other_fees": fee_schedule.certificate_text()}
    return values, f"{source}; {FEES_SOURCE}" if source else FEES_SOURCE


def _prefill(obj) -> tuple[dict[str, str], str]:
    """The answers the form starts from when this certificate has none
    saved: the last issued certificate's, else (the first certificate after
    D-NEEDS) the community's old standing settings. Returns the values and
    where they came from, in words ("" when there is nothing to start from).
    The board still saves them: nothing prefilled is printed unsaved."""
    from community.models import GoverningRule
    from ledger.models import ResaleRequest

    with system_access("resale: prefill from the last certificate"):
        last = (
            ResaleRequest.objects.filter(
                state="issued", issued_at__isnull=False, purpose=ResaleRequest.SALE
            )
            .exclude(pk=obj.pk)
            .order_by("-issued_at", "-pk")
            .first()
        )
    if last is not None and answered(last):
        # The answers as the newest certificate printed them (0.107.0 review
        # BUG-005): answers saved for a correction never issued are not used.
        from ledger.models import ResaleCertificateRevision

        with system_access("resale: prefill from the last certificate"):
            printed = (
                ResaleCertificateRevision.objects.filter(resale_id=last.pk)
                .order_by("-number")
                .values_list("answers", flat=True)
                .first()
            )
        source = printed or {}
        return (
            {f: source.get(f, getattr(last, f)) for f in PER_CERT_FIELDS},
            f"certificate {last.number_label}, issued {_local_day(last.issued_at)}",
        )
    profile = CommunityProfile.get()
    values = {f: getattr(profile, name) or "" for f, name in _LEGACY_PROFILE.items()}
    if profile.resale_code_notices.strip():
        values["area_gov"] = profile.resale_code_notices
    with system_access("resale: prefill from the old settings"):
        rows = dict(
            GoverningRule.objects.filter(key__in=_LEGACY_RULES.values()).values_list("key", "value")
        )
    for f, key in _LEGACY_RULES.items():
        if rows.get(key):
            values[f] = rows[key]
    values = {f: values.get(f, "") for f in PER_CERT_FIELDS}
    if any(v.strip() for v in values.values()):
        return values, "the answers the board kept as settings before each certificate had its own"
    return values, ""


def _cert_need(obj, field_name: str, text: str) -> Need:
    return Need(text, "resale", args=(obj.pk,), anchor=f"cert-{field_name}", action="Answer it")


def per_certificate_problems(obj) -> list[Need]:
    """Each of the certificate's own answers still missing (items 3, 5, 8, 11, 14)."""
    out = []
    for field_name, number, what in PER_CERT_TEXT:
        if _explicit(getattr(obj, field_name)) is None:
            out.append(
                _cert_need(
                    obj,
                    field_name,
                    f"Item {number} ({what}): answer it on this certificate; type \u201cNone\u201d "
                    "when there is nothing to state.",
                )
            )
    for answer, details, needs_details, number, what in PER_CERT_CHOICES:
        value = getattr(obj, answer)
        if not value:
            out.append(
                _cert_need(obj, answer, f"Item {number} ({what}): answer it on this certificate.")
            )
        elif value == needs_details and not (getattr(obj, details) or "").strip():
            out.append(_cert_need(obj, details, f"Item {number} ({what}): describe what is known."))
    return out


def _label(key: str) -> str:
    return REGISTRY[key].label.replace("Resale certificate: ", "")


def _answer(key: str):
    value = rule(key)
    if isinstance(value, str):
        value = " ".join(value.split())
    return value if value not in ("", None) else None


# --- Who signs (D192) ----------------------------------------------------------------------


@dataclass(frozen=True)
class Signatory:
    name: str
    capacity: str  # "Treasurer, <legal name>"
    kind: str  # core.capacity.CapacityKind
    authority: str  # "Treasurer, elected <date>, under Bylaws Article V, Section 3"
    problem: str = ""  # why this person cannot issue yet


def _day(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def signatory(user, on: datetime.date | None = None) -> Signatory:
    """Who the issuer signs as: an office held today (elected on the office
    record's start date) under the Bylaws provision on the Approval rules'
    Resale group, else a director (elected on the seat's start), else the
    community manager under the management agreement. Nobody else issues."""
    from community.models import BoardSeat, Office, OfficeHolding, Person, Role, RoleAssignment
    from core import capacity

    on = on or timezone.localdate()
    with system_access("resale: signatory"):
        person = Person.objects.filter(user=user).first() if user is not SYSTEM else None
        name = person.display_name if person else ""
        if person is not None:
            holdings = list(OfficeHolding.objects.active(on).filter(person=person))
            seat = BoardSeat.objects.active(on).filter(person=person).order_by("term_start").first()
        else:
            holdings, seat = [], None
        manages = (
            person is not None
            and RoleAssignment.objects.active(on).filter(person=person, role=Role.MANAGER).exists()
        )
    bylaws = _answer(OFFICER_AUTHORITY)
    if holdings:
        cap = capacity.office([h.office for h in holdings])
        h = sorted(holdings, key=lambda x: x.start_date)[0]
        office = dict(Office.choices).get(h.office, h.office)
        if not bylaws:
            return Signatory(name, cap.line, cap.kind, "", _missing(OFFICER_AUTHORITY))
        return Signatory(
            name, cap.line, cap.kind, f"{office}, elected {_day(h.start_date)}, under {bylaws}"
        )
    if seat is not None:
        cap = capacity.director()
        if not bylaws:
            return Signatory(name, cap.line, cap.kind, "", _missing(OFFICER_AUTHORITY))
        return Signatory(
            name, cap.line, cap.kind, f"Director, elected {_day(seat.term_start)}, under {bylaws}"
        )
    if manages:
        cap = capacity.manager()
        agreement = _answer(MANAGEMENT_AGREEMENT)
        if not agreement:
            return Signatory(
                name,
                cap.line,
                cap.kind,
                "",
                needs.rule(
                    "The manager cannot issue until the date of the management agreement is "
                    f"recorded ({_label(MANAGEMENT_AGREEMENT)}).",
                    MANAGEMENT_AGREEMENT,
                ),
            )
        return Signatory(
            name,
            cap.line,
            cap.kind,
            f"Community manager under the management agreement dated {_day(agreement)}",
        )
    return Signatory(name, "", "", "", "Only an officer, a director or the manager issues.")


def _missing(key: str) -> Need:
    return needs.rule(f"Answer “{_label(key)}” under Governing rules (Resale) first.", key)


# --- The facts --------------------------------------------------------------------------------


@dataclass
class Facts:
    association: str
    home: str
    as_of: datetime.date
    restraints: str | None  # None: not answered (C-8); "None" typed is an answer
    dues_cents: int | None
    dues_citation: str
    due_day: int
    dues_change: dict | None
    unpaid_cents: int  # common expense and special assessments currently due (gross)
    other_due: list[tuple[str, int]]  # other charges currently due (fees, fines, interest)
    surplus_cents: int  # § 5313 surplus fund credits allocated and not yet applied
    other_credit_cents: int  # any other credit on the account (not a surplus credit)
    other_fees: str | None
    capital_contribution: object
    capital_contribution_later: str
    capital: list[tuple[int, list[tuple[str, int]]]]  # (fiscal year, items) x 3
    capital_typed: str
    reserve_cents: int | None
    reserve_source: str
    designations: list[tuple[str, str]] | None
    statements_label: str | None  # the last closed month's statements, else None
    cash_as_of: datetime.date
    budget: object
    judgments: str | None
    insurance: list = field(default_factory=list)
    no_insurance: bool = False
    alterations: str = ""
    other_notices: str = ""
    unit_conditions_answer: str = ""
    unit_conditions: str = ""
    gov_requirements: str | None = None
    gov_requirements_details: str = ""
    hazardous: str | None = None
    hazardous_details: str = ""
    # Of the reserve fund balance, what the operating account holds for it
    # until the annual transfer (finance review F3, owner 2026-12-16).
    reserve_held_cents: int = 0
    leaseholds: str | None = None
    voting: str | None = None
    termination: str | None = None
    termination_details: str = ""
    master: str | None = None
    master_details: str = ""
    timeshare: str | None = None
    timeshare_units: str = ""
    timeshare_max: int | None = None
    merger: str | None = None
    merger_details: str = ""
    special_assessments: list = field(default_factory=list)
    # (kind label, title, amended through, recording reference, cleared by the scan)
    documents: list = field(default_factory=list)
    for_sale: bool = True  # False: a payoff page for a refinance (D-PAYOFF)
    requester: str = ""
    requested_on: datetime.date | None = None
    signed: dict | None = None  # the issuer's signature block, once issued
    # D-RESALE-CORRECT: a corrected certificate's number, the one it
    # supersedes (number and when issued) and what was corrected.
    correction: dict | None = None


def _text(value) -> str:
    return " ".join((value or "").split())


NONE_WORDS = {"none", "none.", "n/a", "not applicable"}


def _explicit(value) -> str | None:
    """An item the board must answer (C-8): None when blank; "None" (or
    "n/a") typed is an answer, printed "None"."""
    text = _text(value)
    if not text:
        return None
    return "None" if text.lower() in NONE_WORDS else text


# C-8: the items answered on Letters and certificates, each needing an answer (the
# Declaration's standing facts; what changes from day to day is on each certificate,
# PER_CERT_TEXT, D-NEEDS).
EXPLICIT_ITEMS = (
    ("resale_restraints", 1, "restraints on the sale (right of first refusal)"),
    ("resale_leaseholds", 12, "leasehold estates"),
)


def pinned_account(obj) -> int | None:
    """The selling owners' account (C-1): pinned when the request was made;
    a request made before 0.89.0 without one uses the account open today."""
    from ledger.accounts import current_account_id

    return obj.account_id or current_account_id(obj.lot_id)


@internal("resale: the account's number")
def _account_number(obj) -> str:
    from community.models import Account

    return (
        Account.objects.filter(pk=pinned_account(obj)).values_list("number", flat=True).first()
        or ""
    )


def _local_day(moment) -> str:
    """A stored moment as the community's date (B-9)."""
    return _day(timezone.localtime(moment).date())


ASSESSMENT_KINDS = (EntryKind.ASSESSMENT, EntryKind.SPECIAL_ASSESSMENT)


def _due_now(lot, account, today) -> tuple[int, list[tuple[str, int]]]:
    """Item 2 (B-6, C-8): the open common expense and special assessments
    currently due on the pinned account, gross of any credit; and the other
    charges currently due (fees, fines, interest), each with its title."""
    from ledger import allocation

    rows = [
        c
        for c in allocation.charges(lot.pk, open_only=False, account=account)
        if c.open_cents > 0 and not c.reversed and c.due_on <= today
    ]
    assessments = sum(c.open_cents for c in rows if c.entry.kind in ASSESSMENT_KINDS)
    others = [(c.title, c.open_cents) for c in rows if c.entry.kind not in ASSESSMENT_KINDS]
    return assessments, others


@internal("resale certificate violations")
def violations_on_file(lot) -> list[dict]:
    """What the board has on file about the home that the certificate states
    (item 10 for alterations and improvements, the rest as additional
    information; 68 Pa.C.S. § 5407(a)): every violation record that was not
    withdrawn and not marked fixed. That includes one reported whose notice
    has not gone out yet (the board knows of it), and one the board upheld
    whose record was closed afterwards (closing files the record; it does not
    say the condition was put right). The wording states what is on file and
    draws no conclusion. Each row: the violation, its line, and whether it is
    an alteration or improvement."""
    from compliance.models import Violation
    from core.models import WorkflowEvent

    with system_access("resale certificate"):
        rows = list(
            Violation.objects.filter(lot=lot)
            .exclude(state__in=["dismissed", "cured"])
            .order_by("created_at", "id")
        )
        closed = [str(v.pk) for v in rows if v.state == "closed"]
        upheld = {}
        for e in WorkflowEvent.objects.filter(
            workflow="violation",
            action__in=("uphold", "mark_cured", "put_right"),
            object_id__in=closed,
        ).order_by("created_at", "pk"):
            if e.action == "uphold":
                upheld[e.object_id] = e.created_at
            else:  # upheld, then put right (before or after the record was closed)
                upheld.pop(e.object_id, None)
    out = []
    for v in rows:
        name = v.get_category_display()
        if v.state == "closed":
            # Closed after "Mark cured" is settled; only one upheld stays.
            if str(v.pk) not in upheld:
                continue
            line = (
                f"{name} (notice of {_day(v.notice_on)}; upheld by the Executive Board "
                f"on {_local_day(upheld[str(v.pk)])}; record closed on "
                f"{_local_day(v.state_changed_at)})"
            )
        elif v.noticed_at is None:
            line = f"{name} (reported on {_local_day(v.created_at)}; under review, no notice sent)"
        else:
            line = f"{name} (notice of {_day(v.notice_on)})"
        out.append({"violation": v, "line": line, "alteration": v.category in ALTERATIONS})
    return out


@internal("resale certificate facts")
def facts(
    obj,
    today: datetime.date | None = None,
    *,
    correction: dict | None = None,
    preview: bool = False,
) -> Facts:
    """Everything the certificate states for ``obj``'s home on ``today``.
    ``correction``: a corrected certificate (D-RESALE-CORRECT); ``preview``:
    a draft of one before it is signed (no signature block)."""
    from ledger import capital_contribution, money, services
    from ledger import dues as dues_schedule

    profile = CommunityProfile.get()
    today = today or timezone.localdate()
    lot = obj.lot
    on_file = violations_on_file(lot)
    alterations = "; ".join(r["line"] for r in on_file if r["alteration"])
    other_notices = "; ".join(r["line"] for r in on_file if not r["alteration"])
    if obj.other_disclosures.strip():
        alterations = (alterations + "; " if alterations else "") + _text(obj.other_disclosures)
    dues, dues_cite = services.dues_current_with_citation()
    from ledger import allocation

    account = pinned_account(obj)
    unpaid, other_due = _due_now(lot, account, today)
    surplus = surplus_credit_cents(lot, account)
    credit = allocation.unapplied_credit(lot.pk, account=account)
    pos = money.position(today)
    plan_typed = pos.from_books or _typed_reserve_known()
    designations: list | None = None
    if _explicit(obj.reserve_designations) == "None":
        designations = []
    elif _explicit(obj.reserve_designations):
        designations = []
        for line in obj.reserve_designations.splitlines():
            amount, _, project = line.partition("|")
            if amount.strip() or project.strip():
                designations.append((amount.strip(), project.strip()))
    statements = money.latest_closed_statements(today)
    timeshare_max = rule("resale.cert.timeshare_max")
    return Facts(
        association=_text(profile.legal_name),
        home=_text(lot.legal_label),
        as_of=today,
        restraints=_explicit(profile.resale_restraints),
        dues_cents=dues,
        dues_citation=dues_cite or "",
        due_day=min(rule("dues.due_day") or 1, 28),
        dues_change=dues_schedule.next_change(),
        unpaid_cents=unpaid,
        other_due=other_due,
        surplus_cents=surplus,
        other_credit_cents=max(credit - surplus, 0),
        other_fees=_explicit(obj.other_fees),
        capital_contribution=capital_contribution.terms(
            capital_contribution.resale_date(obj.expected_settlement)
        ),
        capital_contribution_later=capital_contribution.later_words(
            capital_contribution.resale_date(obj.expected_settlement)
        ),
        capital=services.resale_capital_by_year(today),
        capital_typed=_text(profile.resale_capital_expenditures),
        reserve_cents=pos.reserve if plan_typed else None,
        reserve_held_cents=pos.reserve_held_in_operating if plan_typed else 0,
        reserve_source=services.resale_source_clause(pos),
        designations=designations,
        statements_label=statements["period"]["label"] if statements else None,
        cash_as_of=pos.as_of,
        budget=money.current_budget(today),
        judgments=_explicit(obj.judgments),
        insurance=current_insurance(today),
        no_insurance=_answer(NO_INSURANCE) == "none",
        alterations=alterations,
        other_notices=other_notices,
        unit_conditions_answer=obj.unit_conditions_answer,
        unit_conditions=_text(obj.unit_conditions),
        gov_requirements=obj.area_gov_answer or None,
        gov_requirements_details=_text(obj.area_gov),
        hazardous=obj.hazardous_answer or None,
        hazardous_details=_text(obj.hazardous),
        leaseholds=_explicit(profile.resale_leaseholds),
        voting=_answer("resale.cert.voting"),
        termination=obj.termination_answer or None,
        termination_details=_text(obj.termination),
        master=_answer("resale.cert.master"),
        master_details=_text(_answer("resale.cert.master_details")),
        timeshare=_answer("resale.cert.timeshare"),
        timeshare_units=_text(_answer("resale.cert.timeshare_units")),
        timeshare_max=timeshare_max if isinstance(timeshare_max, int) else None,
        merger=_answer("resale.cert.merger"),
        merger_details=_text(_answer("resale.cert.merger_details")),
        special_assessments=special_assessment_schedule(lot, account),
        documents=[
            (label, doc.title, through, _text(doc.recording_reference), _cleared(doc))
            for label, doc, through in governing_documents()
        ],
        for_sale=obj.for_sale,
        requester=_text(obj.requester_name),
        requested_on=timezone.localtime(obj.created_at).date(),
        signed=None if preview else _signed_block(obj),
        correction=correction,
    )


def _reserve_known() -> bool:
    from ledger import money

    return money.position(timezone.localdate()).from_books or _typed_reserve_known()


def _typed_reserve_known() -> bool:
    from ledger import reserve_plan

    return reserve_plan.starting_balance().source != "none"


@internal("resale certificate surplus credits")
def surplus_credit_cents(lot, account=None) -> int:
    """§ 5313 surplus fund credits for item 2: the surplus distributions the
    board allocated to this home's current account as statement credits
    (``ledger.disbursements``) that are not yet applied to a charge. Any
    other credit on the account is not a surplus fund credit."""
    from ledger import allocation
    from ledger.accounts import current_account_id
    from ledger.models import DisbursementEntry, DisbursementKind

    account = account or current_account_id(lot.pk)
    with system_access("resale: surplus credits"):
        ids = list(
            DisbursementEntry.objects.filter(
                line__batch__kind=DisbursementKind.SURPLUS,
                entry__lot_id=lot.pk,
                entry__account_id=account,
            ).values_list("entry_id", flat=True)
        )
        if not ids:
            return 0
        book = allocation.load_book(lot.pk)
        return sum(book.remaining(i) for i in ids if i in book.entries)


def _signed_block(obj) -> dict | None:
    if not obj.issuer_name:
        return None
    from django.utils.timezone import localtime

    at = localtime(obj.issued_at)
    return {
        "name": obj.issuer_name,
        "capacity": obj.issuer_capacity,
        "authority": obj.issuer_authority,
        "at": f"{_day(at.date())} at {at:%-I:%M %p} {at:%Z}",
        "seal_sha256": obj.seal_certificate_sha256,
    }


# --- Item 9: insurance -------------------------------------------------------------------------


@internal("resale certificate insurance")
def current_insurance(on: datetime.date) -> list[dict]:
    """Every policy term in force on ``on`` (Renewals): kind, carrier, limits,
    deductible and term. The certificate describes these (item 9) and
    attaches them as Attachment D."""
    from documents import insurance

    seen, out = set(), []
    for p in insurance.in_force(on):
        # Every policy in force is stated; only an older term of the same
        # policy (same kind and number, overlapping at renewal) is left out.
        # A policy without a number is one per kind, as before.
        key = (p.kind, _text(p.policy_number).lower())
        if key in seen:
            continue
        seen.add(key)
        # D205: the declarations page's fields and coverage lines.
        lines = [
            {
                "kind": x.kind,
                "name": _text(x.name),
                "part": _text(x.part.name) if x.part_id else "",
                "limit": _text(insurance.limit_display(x)),
                "deductible_cents": x.deductible_cents,
                "coinsurance_percent": x.coinsurance_percent,
                "valuation": x.get_valuation_display() if x.valuation else "",
                "location": _text(x.location),
            }
            for x in p.coverage_lines.all()
        ]
        out.append(
            {
                "kind": p.get_kind_display(),
                "carrier": _text(p.carrier),
                "insurer_group": _text(p.insurer_group),
                "policy_number": _text(p.policy_number),
                "named_insured": _text(p.named_insured),
                "agency": _text(p.agency_name),
                "agency_phone": _text(p.agency_phone),
                "coverage_cents": p.coverage_cents,
                "aggregate_cents": p.aggregate_cents,
                "deductible_cents": p.deductible_cents,
                "starts_on": p.starts_on,
                "ends_on": p.ends_on,
                "terrorism": p.get_terrorism_display() if p.terrorism != "unknown" else "",
                "additional_insureds": p.additional_insureds,
                "waiver_of_subrogation": p.waiver_of_subrogation,
                "coverage_reduced": p.coverage_reduced,
                "coverage_reduced_note": _text(p.coverage_reduced_note),
                "am_best_rating": _text(p.am_best_rating),
                "lines": lines,
            }
        )
    return out


# --- Additional information: special assessments ------------------------------------------------


@internal("resale certificate special assessments")
def special_assessment_schedule(lot, account=None) -> list[dict]:
    """Each special assessment this home shares in, with every installment
    not canceled: its due date, amount, and whether it has been billed (and
    what is still open of it). Additional information beyond item 2's
    "currently due" (§ 5407(c): the buyer is not liable for more than the
    certificate states)."""
    from ledger import allocation
    from ledger import special_assessments as sa_mod
    from ledger.models_finance_gaps import (
        SpecialAssessmentCharge,
        SpecialAssessmentInstallment,
        SpecialAssessmentShare,
    )

    out = []
    with system_access("resale: special assessments"):
        shares = list(SpecialAssessmentShare.objects.filter(lot=lot).select_related("assessment"))
        book = None
        for share in shares:
            sa = share.assessment
            stop = sa_mod.cancelled_from(sa)
            amounts = sa_mod.installment_amounts(share.amount_cents, sa.installments)
            rows = []
            for inst in SpecialAssessmentInstallment.objects.filter(assessment=sa).order_by(
                "number"
            ):
                if stop is not None and inst.number >= stop:
                    continue
                charges = SpecialAssessmentCharge.objects.filter(installment=inst, lot_id=lot.pk)
                if account is not None:
                    # C-1: only what was billed to the selling owners' account.
                    charges = charges.filter(entry__account_id=account)
                charge = charges.first()
                open_cents = None
                if charge is not None:
                    book = book or allocation.load_book(lot.pk)
                    open_cents = book.remaining(charge.entry_id)
                rows.append(
                    {
                        "number": inst.number,
                        "due_on": inst.due_on,
                        "cents": amounts[inst.number - 1],
                        "billed": charge is not None,
                        "open_cents": open_cents,
                    }
                )
            if rows:
                out.append(
                    {
                        "title": _text(sa.title),
                        "share_cents": sum(r["cents"] for r in rows),
                        "installments": rows,
                    }
                )
    return out


# --- Accompanying documents (§ 5407(a)'s introduction) -----------------------------------------

ACCOMPANYING = (
    ("declaration", "Declaration (other than the plats and plans)"),
    ("bylaws", "Bylaws"),
    ("rules", "Rules and Regulations"),
)


@internal("resale certificate governing documents")
def governing_documents() -> list[tuple[str, object, datetime.date | None]]:
    """(label, library document, amended through) for the Declaration, the
    Bylaws and the Rules and Regulations listed on the setup wizard's
    Governing documents step (``community.docread.sources``); a missing one
    is left out (``issue_problems`` names it). "Amended through" and the
    recording reference are the document's own fields (its library page)."""
    from community import docread

    src = docread.sources()
    out = []
    for kind, label in ACCOMPANYING:
        doc = src.single.get(kind)
        if doc is not None:
            out.append((label, doc, doc.amended_through))

    # B-7: the amendments listed on the same step, in date order after the
    # base documents (an amendment is not tied to one base document in the
    # portal, so they follow all three).
    def when(doc):
        return doc.amended_through or doc.dated_on or timezone.localtime(doc.created_at).date()

    for doc in sorted(src.amendments, key=lambda d: (when(d), d.pk)):
        out.append(("Amendment", doc, when(doc)))
    return out


def _for_owners(doc) -> bool:
    """The document is one every owner may read (never a board-only text)."""
    from documents.models import Visibility

    return doc.visibility == Visibility.OWNERS


def _cleared(doc) -> bool:
    """B-1: the document's current file is a PDF that passed the scan."""
    from documents import services as documents

    version = doc.current_version
    return (
        version is not None
        and version.content_type == "application/pdf"
        and documents.downloadable(version)
    )


def _document_problems() -> list[str | Need]:
    from documents import services as documents

    found = {label: doc for label, doc, _ in governing_documents()}
    problems: list[str | Need] = []
    for _kind, label in ACCOMPANYING:
        doc = found.get(label)
        if doc is None:
            problems.append(
                Need(
                    f"The {label.split(' (')[0]} is not listed under Governing documents "
                    "(Community setup): it accompanies every certificate.",
                    "setup_documents",
                    anchor="governing-documents",
                    action="Add it",
                )
            )
            continue
        short = label.split(" (")[0]
        if not doc.amended_through or not doc.recording_reference.strip():
            problems.append(
                Need(
                    f"The {short} needs its \u201camended through\u201d date and recording "
                    "reference (its page in the document library).",
                    "document",
                    args=(doc.pk,),
                    anchor="governing-details",
                )
            )
        version = doc.current_version
        if version is None or version.content_type != "application/pdf":
            problems.append(
                Need(
                    f"The {short} must be a PDF in the document library.",
                    "document",
                    args=(doc.pk,),
                    anchor="new-version",
                    action="Upload it",
                )
            )
        elif not documents.downloadable(version):
            # Nothing to set: the scan runs by itself (System status shows the scanner).
            problems.append(f"The {short} has not passed its malware scan yet.")
    for label, doc, _through in governing_documents():
        if not _for_owners(doc):
            # Aikido #9 (owner 2026-12-16: block): a certificate goes to the
            # seller and the buyer, so a board-only text never rides along.
            name = (
                f"amendment \u201c{_text(doc.title)}\u201d"
                if label == "Amendment"
                else label.split(" (")[0]
            )
            problems.append(
                Need(
                    f"The {name} is shared with the board only. The certificate goes to the "
                    "buyer, so move it to a folder all owners can see first.",
                    "document",
                    args=(doc.pk,),
                    action="Open it",
                )
            )
        if label == "Amendment" and not _cleared(doc):
            problems.append(
                Need(
                    f"The amendment \u201c{_text(doc.title)}\u201d must be a PDF that passed its "
                    "malware scan.",
                    "document",
                    args=(doc.pk,),
                    anchor="new-version",
                    action="Upload it",
                )
            )
    return problems


# --- What Issue needs ---------------------------------------------------------------------------


@internal("resale certificate: what issue needs")
def issue_problems(obj, actor=None) -> list[str | Need]:
    """Each thing that stops Issue, in plain words (empty: ready). Never a
    silent default: an unanswered item is named, not printed as "None"."""
    from ledger.accounts import current_account_id

    out = []
    if obj.account_id and obj.account_id != current_account_id(obj.lot_id):
        out.append(CHANGED_HANDS)  # C-1: the sellers' account is no longer the open one
    from payments import opening_hold

    if opening_hold.balance_unknown(obj.lot_id):
        out.append(BALANCE_FIRST)
    if obj.payoff_only:
        return out + _payoff_problems(actor)
    for key, needs_details, details in CHOICE_RULES:
        value = _answer(key)
        if value is None:
            out.append(_missing(key))
        elif details and value in needs_details and not _answer(details):
            out.append(_missing(details))
    if _answer("resale.cert.timeshare") == "some" and not isinstance(
        rule("resale.cert.timeshare_max"), int
    ):
        out.append(_missing("resale.cert.timeshare_max"))
    profile = CommunityProfile.get()
    for field_name, number, what in EXPLICIT_ITEMS:
        if _explicit(getattr(profile, field_name)) is None:
            out.append(
                Need(
                    f"Item {number} ({what}): answer it on Letters and certificates; type "
                    "\u201cNone\u201d when there is nothing to state.",
                    "letters",
                    anchor=f"field-{field_name}",
                    action="Answer it",
                )
            )
    out += per_certificate_problems(obj)
    if not obj.unit_conditions_answer:
        out.append(_cert_need(obj, "unit_conditions_answer", UNIT_ANSWER))
    elif obj.unit_conditions_answer == "stated" and not obj.unit_conditions.strip():
        out.append(
            _cert_need(
                obj, "unit_conditions", "Item 11 for this home: describe what the board knows."
            )
        )
    if not current_insurance(timezone.localdate()) and _answer(NO_INSURANCE) != "none":
        out.append(RENEWALS_FIRST)
    if not _reserve_known():
        out.append(RESERVE_FIRST)
    out += _document_problems()
    if actor is not None and actor is not SYSTEM:
        who = signatory(actor)
        if who.problem:
            out.append(who.problem)
    return out


def _payoff_problems(actor) -> list[str | Need]:
    """A payoff page by itself (D-PAYOFF) states no § 5407 item: it needs only
    where to send the money, and who signs."""
    out: list[str | Need] = []
    if not CommunityProfile.get().remit_to.strip():
        out.append(
            Need(
                "The payoff page says where to send the money: enter the mailing address for "
                "payments.",
                "letters",
                anchor="field-remit_to",
                action="Add it",
            )
        )
    if actor is not None and actor is not SYSTEM:
        who = signatory(actor)
        if who.problem:
            out.append(who.problem)
    return out


def issue_guard(obj, actor):
    """The workflow guard for Issue: the first problem (the page lists all)."""
    problems = issue_problems(obj, actor)
    return problems[0] if problems else None


# --- The issuing request (the fresh second factor, recorded as esign does) ---------------------

_REQUEST: contextvars.ContextVar = contextvars.ContextVar("resale_issue_request", default=None)


def current_request():
    return _REQUEST.get()


@contextlib.contextmanager
def issuing(request):
    """The page request Issue is taken from, for the signing method."""
    token = _REQUEST.set(request)
    try:
        yield
    finally:
        _REQUEST.reset(token)


def signing_method(request) -> str:
    """As electronic signatures (D168): the fresh passkey or authenticator
    check when there is one, else the signed-in session; a phone-code
    session never signs (D164)."""
    from documents import esign
    from documents.esign_models import SignMethod

    method = esign.signing_method(request) if request is not None else None
    if method is None and request is not None:
        from accounts.new_methods import phone_session

        if phone_session(request, request.user):
            from core.workflow import WorkflowError

            raise WorkflowError(
                "A phone code cannot be used to sign electronically. Sign in with a passkey or "
                "an authenticator app (add one on My profile) and issue again."
            )
    return method or SignMethod.SESSION


# --- The PDF --------------------------------------------------------------------------------------


def build(
    obj,
    today: datetime.date | None = None,
    *,
    seal_sha256: str = "",
    correction: dict | None = None,
    preview: bool = False,
    payoff=None,
) -> bytes:
    """The certificate and its attachments, one PDF: the certificate (page 1,
    flowing onto page 2 when it must, the signature block kept whole), then
    the payoff page (D-PAYOFF; by itself when that is all that was asked for),
    A the account statement, B the financial statements (or the cash
    position, so titled), C the current operating budget (when adopted), D
    the insurance summary, E the accompanying documents (a list page, then
    each document's own pages)."""
    from ledger import letters, money
    from ledger import payoff as payoffs

    today = today or timezone.localdate()
    f = facts(obj, today, correction=correction, preview=preview)
    if seal_sha256 and f.signed is not None:
        f.signed["seal_sha256"] = seal_sha256
    if payoff is None:
        payoff = payoffs.figures(obj, today, correcting=correction is not None)
    with pdf.house_name(f.association):
        page = letters.payoff_paragraphs(
            payoff,
            f,
            number=obj.number_label,
            account=_account_number(obj),
            alone=obj.payoff_only,
        )
    if obj.payoff_only:
        with pdf.house_name(f.association):
            return pdf.render_parts(
                [("flow", page, pdf.HOUSE_MARGIN)],
                title=f"Payoff page {'' if f.signed else 'draft '}{obj.number_label}",
            )
    with pdf.house_name(f.association):
        parts = [("flow", flow(letters.resale_certificate_blocks(f)), pdf.HOUSE_MARGIN)]
        parts.append(("flow", page, pdf.HOUSE_MARGIN))
        statement = letters.statement_document(
            obj.lot,
            as_of=today,
            account=pinned_account(obj),
            mode=letters.FOR_RESALE_CERTIFICATE,
        )
        a = letters.resale_attachment(statement, "A", f)
        parts.append(("flow", a, letters.STATEMENT_MARGIN))
        statements = money.latest_closed_statements(today)
        if statements:
            b = money.statement_paragraphs(statements, letterhead=True)
        else:
            pos = money.position(today)
            b = [*pdf.letterhead(), ("heading", ""), *letters.cash_position_paragraphs(pos)]
        parts.append(("flow", letters.resale_attachment(b, "B", f), pdf.HOUSE_MARGIN))
        if f.budget is not None:
            c = [*pdf.letterhead(), ("heading", ""), *money.budget_paragraphs(f.budget)]
            parts.append(("flow", letters.resale_attachment(c, "C", f), pdf.HOUSE_MARGIN))
        d = [*pdf.letterhead(), ("heading", ""), *letters.insurance_summary_paragraphs(f)]
        parts.append(("flow", letters.resale_attachment(d, "D", f), pdf.HOUSE_MARGIN))
        e = [*pdf.letterhead(), ("heading", ""), *letters.accompanying_paragraphs(f)]
        parts.append(("flow", letters.resale_attachment(e, "E", f), pdf.HOUSE_MARGIN))
    # B-11: a draft says so in its title, so Verify can tell it from the issued copy.
    title = (
        f"Resale certificate {obj.number_label}"
        if f.signed
        else f"Resale certificate draft {obj.number_label}"
    )
    data = pdf.render_parts(parts, title=title)
    # 0.106.0: an accompanying document's landscape or A4 page is put on a
    # letter portrait sheet, so the certificate prints and mails as one size.
    from core import pdf_pages

    return pdf_pages.letter_portrait(_append_documents(data))


def flow(blocks: list[list]) -> list:
    """The certificate's blocks (its top, each item, the notice, the
    signature block) one after another at the house body size, each kept
    whole on one page where it fits (owner 2026-12-09: no split items, no
    split signature block); "Page x of n" is in the footer."""
    out: list = []
    for block in blocks:
        out += keep_together(out, block) if out else block
    return out


def keep_together(body: list, block: list) -> list:
    """``block`` after ``body``, never split across two pages: when it does
    not fit whole on the page where ``body`` ends, it starts the next."""
    if pdf.page_count(body + block) == pdf.page_count(body):
        return block
    if pdf.page_count([("form", "x"), *block]) > 1:
        return block  # longer than a page: it flows
    return [("pagebreak", ""), *block]


def _append_documents(data: bytes) -> bytes:
    """The accompanying documents' own pages after the certificate (pypdf),
    in the order listed; nothing when none is listed (a draft)."""
    from pypdf import PdfReader, PdfWriter

    docs = [doc for _label, doc, _through in governing_documents()]
    files = []
    for doc in docs:
        # B-1: a file that has not passed the scan is never opened or parsed;
        # Aikido #9: nor one only the board may read.
        if not _cleared(doc) or not _for_owners(doc):
            continue
        version = doc.current_version
        with version.file.open("rb") as fh:
            files.append(fh.read())
    if not files:
        return data
    writer = PdfWriter()
    first = PdfReader(io.BytesIO(data))
    writer.append(first)
    if first.metadata and first.metadata.title:
        writer.add_metadata({"/Title": first.metadata.title})
    for blob in files:
        writer.append(PdfReader(io.BytesIO(blob)))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# --- Issue -------------------------------------------------------------------------------


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
