"""The resale certificate (68 Pa.C.S. § 5407; 0.89.0, owner 2026-12-09, D192).

This module gathers the certificate's facts (data, each from where the
portal keeps it), says what Issue still needs, works out who signs and in
what capacity, and builds the PDF with its attachments. Every word printed
is in ``ledger.letters`` (the "Resale certificate wording" section), so
counsel's edits are a one-file change.

* Items 1 to 17 follow § 5407(a) in its order (``docs/reference/pa-68-5407.txt``).
  Community-wide answers are governing rules (group "Resale", each with its
  citation, on the setup wizard's Records, resale and board offices step);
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
from core import pdf
from core.policy import SYSTEM
from core.scoping import internal, system_access

# --- The community-wide answers (governing rules) -----------------------------------------

# (choice rule, the answers that need the details rule, the details rule)
CHOICE_RULES: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("resale.cert.voting", (), None),
    ("resale.cert.termination", ("outstanding",), "resale.cert.termination_details"),
    ("resale.cert.master", ("is_master", "part_of", "could"), "resale.cert.master_details"),
    ("resale.cert.timeshare", ("some",), "resale.cert.timeshare_units"),
    ("resale.cert.merger", ("retained",), "resale.cert.merger_details"),
    ("resale.cert.gov_requirements", ("stated",), "resale.cert.gov_requirements_details"),
    ("resale.cert.hazardous", ("stated",), "resale.cert.hazardous_details"),
)
NO_INSURANCE = "resale.cert.no_insurance"
OFFICER_AUTHORITY = "resale.cert.officer_authority"
MANAGEMENT_AGREEMENT = "resale.cert.management_agreement_date"

RENEWALS_FIRST = (
    "Add the insurance under Renewals, or record that the Association has none (Governing "
    "rules, Resale)."
)
ALTERATIONS = ("unapproved", "structure")  # item 10: alterations and improvements
RESERVE_FIRST = (
    "Item 5 needs the reserve balance: start the books, or record the reserve's starting "
    "balance on the reserve plan."
)
UNIT_ANSWER = (
    "Item 11 for this home: say whether the board knows of any violation of governmental "
    "requirements or hazardous condition on the home or its limited common elements."
)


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
                "The manager cannot issue until the date of the management agreement is "
                f"recorded ({_label(MANAGEMENT_AGREEMENT)}).",
            )
        return Signatory(
            name,
            cap.line,
            cap.kind,
            f"Community manager under the management agreement dated {_day(agreement)}",
        )
    return Signatory(name, "", "", "", "Only an officer, a director or the manager issues.")


def _missing(key: str) -> str:
    return f"Answer “{_label(key)}” under Governing rules (Resale) first."


# --- The facts --------------------------------------------------------------------------------


@dataclass
class Facts:
    association: str
    home: str
    as_of: datetime.date
    restraints: str
    dues_cents: int | None
    dues_citation: str
    due_day: int
    dues_change: dict | None
    unpaid_cents: int
    surplus_cents: int  # § 5313 surplus fund credits allocated and not yet applied
    other_credit_cents: int  # any other credit on the account (not a surplus credit)
    other_fees: str
    capital_contribution: object
    capital: list[tuple[int, list[tuple[str, int]]]]  # (fiscal year, items) x 3
    capital_typed: str
    reserve_cents: int | None
    reserve_source: str
    designations: list[tuple[str, str]]
    statements_label: str | None  # the last closed month's statements, else None
    cash_as_of: datetime.date
    budget: object
    judgments: str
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
    leaseholds: str = ""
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
    # (kind label, title, amended through, recording reference)
    documents: list = field(default_factory=list)
    requester: str = ""
    requested_on: datetime.date | None = None
    signed: dict | None = None  # the issuer's signature block, once issued


def _text(value) -> str:
    return " ".join((value or "").split())


@internal("resale certificate facts")
def facts(obj, today: datetime.date | None = None) -> Facts:
    """Everything the certificate states for ``obj``'s home on ``today``."""
    from compliance.models import Violation
    from ledger import capital_contribution, money, services
    from ledger import dues as dues_schedule

    profile = CommunityProfile.get()
    today = today or timezone.localdate()
    lot = obj.lot
    with system_access("resale certificate"):
        open_violations = list(
            Violation.objects.filter(lot=lot)
            .exclude(state__in=["closed", "dismissed", "cured"])
            .exclude(noticed_at__isnull=True)
        )
    alterations = "; ".join(
        f"{v.get_category_display()} (notice of {_day(v.noticed_at)})"
        for v in open_violations
        if v.category in ALTERATIONS
    )
    other_notices = "; ".join(
        f"{v.get_category_display()} (notice of {_day(v.noticed_at)})"
        for v in open_violations
        if v.category not in ALTERATIONS
    )
    if obj.other_disclosures.strip():
        alterations = (alterations + "; " if alterations else "") + _text(obj.other_disclosures)
    dues, dues_cite = services.dues_current_with_citation()
    bal = services.balance(lot.pk, as_of=today, account=services.CURRENT)
    surplus = surplus_credit_cents(lot)
    pos = money.position(today)
    plan_typed = pos.from_books or _typed_reserve_known()
    designations = []
    for line in (profile.resale_reserve_designations or "").splitlines():
        amount, _, project = line.partition("|")
        if amount.strip() or project.strip():
            designations.append((amount.strip(), project.strip()))
    statements = money.latest_closed_statements(today)
    timeshare_max = rule("resale.cert.timeshare_max")
    return Facts(
        association=_text(profile.legal_name),
        home=_text(lot.legal_label),
        as_of=today,
        restraints=_text(profile.resale_restraints),
        dues_cents=dues,
        dues_citation=dues_cite or "",
        due_day=min(rule("dues.due_day") or 1, 28),
        dues_change=dues_schedule.next_change(),
        unpaid_cents=max(bal, 0),
        surplus_cents=surplus,
        other_credit_cents=max(max(-bal, 0) - surplus, 0),
        other_fees=_text(profile.resale_other_fees),
        capital_contribution=capital_contribution.terms(),
        capital=services.resale_capital_by_year(today),
        capital_typed=_text(profile.resale_capital_expenditures),
        reserve_cents=pos.reserve if plan_typed else None,
        reserve_source=services.resale_source_clause(pos),
        designations=designations,
        statements_label=statements["period"]["label"] if statements else None,
        cash_as_of=pos.as_of,
        budget=money.current_budget(today),
        judgments=_text(profile.resale_judgments),
        insurance=current_insurance(today),
        no_insurance=_answer(NO_INSURANCE) == "none",
        alterations=alterations,
        other_notices=other_notices,
        unit_conditions_answer=obj.unit_conditions_answer,
        unit_conditions=_text(obj.unit_conditions),
        gov_requirements=_answer("resale.cert.gov_requirements"),
        gov_requirements_details=_text(
            _answer("resale.cert.gov_requirements_details") or profile.resale_code_notices
        ),
        hazardous=_answer("resale.cert.hazardous"),
        hazardous_details=_text(_answer("resale.cert.hazardous_details")),
        leaseholds=_text(profile.resale_leaseholds),
        voting=_answer("resale.cert.voting"),
        termination=_answer("resale.cert.termination"),
        termination_details=_text(_answer("resale.cert.termination_details")),
        master=_answer("resale.cert.master"),
        master_details=_text(_answer("resale.cert.master_details")),
        timeshare=_answer("resale.cert.timeshare"),
        timeshare_units=_text(_answer("resale.cert.timeshare_units")),
        timeshare_max=timeshare_max if isinstance(timeshare_max, int) else None,
        merger=_answer("resale.cert.merger"),
        merger_details=_text(_answer("resale.cert.merger_details")),
        special_assessments=special_assessment_schedule(lot),
        documents=[
            (label, doc.title, through, _text(doc.recording_reference))
            for label, doc, through in governing_documents()
        ],
        requester=_text(obj.requester_name),
        requested_on=timezone.localtime(obj.created_at).date(),
        signed=_signed_block(obj),
    )


def _reserve_known() -> bool:
    from ledger import money

    return money.position(timezone.localdate()).from_books or _typed_reserve_known()


def _typed_reserve_known() -> bool:
    from ledger import reserve_plan

    return reserve_plan.starting_balance().source != "none"


@internal("resale certificate surplus credits")
def surplus_credit_cents(lot) -> int:
    """§ 5313 surplus fund credits for item 2: the surplus distributions the
    board allocated to this home's current account as statement credits
    (``ledger.disbursements``) that are not yet applied to a charge. Any
    other credit on the account is not a surplus fund credit."""
    from ledger import allocation
    from ledger.accounts import current_account_id
    from ledger.models import DisbursementEntry, DisbursementKind

    account = current_account_id(lot.pk)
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
    from documents.renewal_models import InsurancePolicy

    rows = InsurancePolicy.objects.filter(starts_on__lte=on, ends_on__gte=on).order_by(
        "kind", "-starts_on", "-id"
    )
    seen, out = set(), []
    for p in rows:
        if p.kind in seen:
            continue
        seen.add(p.kind)
        out.append(
            {
                "kind": p.get_kind_display(),
                "carrier": _text(p.carrier),
                "coverage_cents": p.coverage_cents,
                "aggregate_cents": p.aggregate_cents,
                "deductible_cents": p.deductible_cents,
                "starts_on": p.starts_on,
                "ends_on": p.ends_on,
            }
        )
    return out


# --- Additional information: special assessments ------------------------------------------------


@internal("resale certificate special assessments")
def special_assessment_schedule(lot) -> list[dict]:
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
                charge = SpecialAssessmentCharge.objects.filter(
                    installment=inst, lot_id=lot.pk
                ).first()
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
    return out


def _document_problems() -> list[str]:
    from documents import services as documents

    found = {label: doc for label, doc, _ in governing_documents()}
    problems = []
    for _kind, label in ACCOMPANYING:
        doc = found.get(label)
        if doc is None:
            problems.append(
                f"The {label.split(' (')[0]} is not listed under Governing documents (Community "
                "setup): it accompanies every certificate."
            )
            continue
        short = label.split(" (")[0]
        if not doc.amended_through or not doc.recording_reference.strip():
            problems.append(
                f"The {short} needs its \u201camended through\u201d date and recording reference "
                "(its page in the document library)."
            )
        version = doc.current_version
        if version is None or version.content_type != "application/pdf":
            problems.append(f"The {label.split(' (')[0]} must be a PDF in the document library.")
        elif not documents.downloadable(version):
            problems.append(f"The {label.split(' (')[0]} has not passed its malware scan yet.")
    return problems


# --- What Issue needs ---------------------------------------------------------------------------


@internal("resale certificate: what issue needs")
def issue_problems(obj, actor=None) -> list[str]:
    """Each thing that stops Issue, in plain words (empty: ready). Never a
    silent default: an unanswered item is named, not printed as "None"."""
    out = []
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
    if not obj.unit_conditions_answer:
        out.append(UNIT_ANSWER)
    elif obj.unit_conditions_answer == "stated" and not obj.unit_conditions.strip():
        out.append("Item 11 for this home: describe what the board knows.")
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


def build(obj, today: datetime.date | None = None, *, seal_sha256: str = "") -> bytes:
    """The certificate and its attachments, one PDF: the certificate (page 1,
    flowing onto page 2 when it must, the signature block kept whole), then
    A the account statement, B the financial statements (or the cash
    position, so titled), C the current operating budget (when adopted), D
    the insurance summary, E the accompanying documents (a list page, then
    each document's own pages)."""
    from ledger import letters, money

    today = today or timezone.localdate()
    f = facts(obj, today)
    if seal_sha256 and f.signed is not None:
        f.signed["seal_sha256"] = seal_sha256
    with pdf.house_name(f.association):
        parts = [("flow", flow(letters.resale_certificate_blocks(f)), pdf.HOUSE_MARGIN)]
        statement = letters.statement_document(obj.lot, as_of=today)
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
    data = pdf.render_parts(parts, title=f"Resale certificate {obj.pk}")
    return _append_documents(data)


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
        version = doc.current_version
        if version is None or version.content_type != "application/pdf":
            continue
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
