"""Insurance policy details, coverage lines and the requirements check (D205).

The owner's request: replace D199's Notes stopgap with real policy fields,
modeled on standard declarations pages (ACORD/ISO style):

* policy level (on ``InsurancePolicy``): insurer and its group, policy
  number and type, term, issued date, new or renewal, named insured (with an
  optional "c/o"), the agency (name, phone, code), total premium and who
  bills, terrorism, blanket additional insureds and waiver of subrogation
  (yes/no and the wording), mortgagees, forms and endorsements, "coverage
  reduced at renewal", audit type and the AM Best rating;
* coverage parts (name and premium) and coverage lines (``LineKind``: the
  named slots the requirements check and the resale certificate read, or
  Other), each with its limit in cents or as printed, what the limit is per,
  deductible, coinsurance, premium, valuation and location.

The requirements check compares any minimums the board noted (governing
rules, group "Insurance requirements", all optional, no starting values)
with the policies in force and says, for each, meets it, below the minimum
you noted, or ask your agent: advisory only (owner 2026-12-13). The fidelity
formula uses the current reserve balance and the monthly assessments of
every home (``ledger.services``). A policy below a noted minimum is an info
line in the board's My items (``renewals.my_items``) and the board packet's
insurance renewal section.

Recording stays data entry (``renewals.record``: board and manager); every
change is kept in the change history and audited by field name only.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.text import single_line
from documents.models import (
    AuditType,
    Billing,
    InsuranceCoverageLine,
    InsuranceCoveragePart,
    InsurancePolicy,
    LimitBasis,
    LineKind,
    PolicyKind,
    TermKind,
    Terrorism,
    Valuation,
)


class InsuranceError(ValueError):
    pass


# --- Policy-level details --------------------------------------------------------------------

DETAIL_FIELDS = (
    "insurer_group",
    "issued_on",
    "term_kind",
    "named_insured",
    "named_insured_care_of",
    "agency_name",
    "agency_phone",
    "agency_code",
    "billing",
    "terrorism",
    "additional_insureds",
    "additional_insureds_text",
    "waiver_of_subrogation",
    "waiver_of_subrogation_text",
    "mortgagees",
    "forms_endorsements",
    "coverage_reduced",
    "coverage_reduced_note",
    "owners_insured",
    "waiver_against_owners",
    "owner_acts_no_void",
    "association_primary",
    "audit_type",
    "am_best_rating",
)
YES_NO = (
    "additional_insureds",
    "waiver_of_subrogation",
    "coverage_reduced",
    "owners_insured",
    "waiver_against_owners",
    "owner_acts_no_void",
    "association_primary",
)
TEXT_LIMITS = {
    "insurer_group": 200,
    "named_insured": 200,
    "named_insured_care_of": 200,
    "agency_name": 200,
    "agency_phone": 30,
    "agency_code": 40,
    "am_best_rating": 12,
}
LONG_TEXT = (
    "additional_insureds_text",
    "waiver_of_subrogation_text",
    "mortgagees",
    "forms_endorsements",
    "coverage_reduced_note",
)
LONG_LIMIT = 4000
CHOICES = {
    "term_kind": TermKind.values,
    "billing": Billing.values,
    "terrorism": Terrorism.values,
    "audit_type": AuditType.values,
}
PHONE = re.compile(r"[0-9()+.\- ]{7,30}")
AGENCY_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ./\-]{0,39}")
# AM Best's Financial Strength Rating, optionally with its size category.
AM_BEST = re.compile(r"(A\+\+|A\+|A-|A|B\+\+|B\+|B-|B|C\+\+|C\+|C-|C|D|E|F|S)(\s+(?:[IVX]{1,4}))?")


def clean_details(fields: dict) -> dict:
    """The policy-level details, checked: single-line names within their
    lengths, codes from their lists, a phone number of digits and the usual
    marks, an AM Best rating in its own form. Raises InsuranceError."""
    out: dict = {}
    for name in DETAIL_FIELDS:
        if name not in fields:
            continue
        value = fields[name]
        if name in TEXT_LIMITS:
            text = single_line(value or "")
            if len(text) > TEXT_LIMITS[name]:
                raise InsuranceError(f"{_label(name)} is too long.")
            value = text
        elif name in LONG_TEXT:
            value = (value or "").strip()
            if len(value) > LONG_LIMIT:
                raise InsuranceError(f"{_label(name)} is too long.")
        elif name in CHOICES:
            value = value or ("unknown" if name == "terrorism" else "")
            if value and value not in CHOICES[name]:
                raise InsuranceError(f"Choose the {_label(name).lower()} from the list.")
        elif name in YES_NO:
            if value not in (None, True, False):
                raise InsuranceError(f"Answer yes or no for {_label(name).lower()}.")
        elif name == "issued_on" and value is not None and not isinstance(value, datetime.date):
            raise InsuranceError("Enter the date the policy was issued.")
        out[name] = value
    if out.get("agency_phone") and not PHONE.fullmatch(out["agency_phone"]):
        raise InsuranceError("Enter the agency's phone number in digits.")
    if out.get("agency_code") and not AGENCY_CODE.fullmatch(out["agency_code"]):
        raise InsuranceError("Enter the agency code as printed (letters and digits).")
    if out.get("am_best_rating") and not AM_BEST.fullmatch(out["am_best_rating"]):
        raise InsuranceError('Enter the AM Best rating as printed, e.g. "A+ XV".')
    return out


_LABELS = {
    "insurer_group": "Insurance group or brand",
    "issued_on": "Issued",
    "term_kind": "New or renewal",
    "named_insured": "Named insured",
    "named_insured_care_of": "Named insured, c/o",
    "agency_name": "Agency or broker",
    "agency_phone": "Agency phone",
    "agency_code": "Agency code",
    "billing": "Billing",
    "terrorism": "Terrorism coverage",
    "additional_insureds": "Blanket additional insureds",
    "additional_insureds_text": "Additional insureds wording",
    "waiver_of_subrogation": "Waiver of subrogation",
    "waiver_of_subrogation_text": "Waiver of subrogation wording",
    "mortgagees": "Mortgagees or secured parties",
    "forms_endorsements": "Forms and endorsements",
    "coverage_reduced": "Coverage reduced at renewal",
    "coverage_reduced_note": "What was reduced",
    "owners_insured": "Owners insured (§ 5312(d)(1))",
    "waiver_against_owners": "Waiver against owners (§ 5312(d)(2))",
    "owner_acts_no_void": "Owner's act or omission does not void (§ 5312(d)(3))",
    "association_primary": "Association's policy primary (§ 5312(d)(4))",
    "audit_type": "Audit type",
    "am_best_rating": "AM Best rating",
}


def _label(name: str) -> str:
    return _LABELS.get(name, name.replace("_", " ").capitalize())


# --- Coverage parts and lines ----------------------------------------------------------------

# The named slots offered for each policy type (a package or other policy
# offers them all).
SLOTS = {
    PolicyKind.GENERAL_LIABILITY: (
        LineKind.GL_OCCURRENCE,
        LineKind.GL_AGGREGATE,
        LineKind.GL_PRODUCTS,
        LineKind.GL_PERSONAL,
        LineKind.GL_PREMISES,
        LineKind.GL_MEDICAL,
    ),
    PolicyKind.DIRECTORS_OFFICERS: (LineKind.DO_CLAIM, LineKind.DO_AGGREGATE),
    PolicyKind.FIDELITY: (LineKind.FIDELITY,),
    PolicyKind.PROPERTY: (LineKind.PROPERTY_BLANKET, LineKind.WIND_HAIL),
    PolicyKind.UMBRELLA: (),
}
NAMED = tuple(k for k in LineKind.values if k != LineKind.OTHER)
# The usual basis of each named line (prefilled; the person may change it).
DEFAULT_BASIS = {
    LineKind.GL_OCCURRENCE: LimitBasis.OCCURRENCE,
    LineKind.GL_AGGREGATE: LimitBasis.AGGREGATE,
    LineKind.GL_PRODUCTS: LimitBasis.AGGREGATE,
    LineKind.GL_PERSONAL: LimitBasis.PERSON,
    LineKind.GL_PREMISES: LimitBasis.PREMISES,
    LineKind.GL_MEDICAL: LimitBasis.PERSON,
    LineKind.DO_CLAIM: LimitBasis.CLAIM,
    LineKind.DO_AGGREGATE: LimitBasis.AGGREGATE,
    LineKind.FIDELITY: LimitBasis.OCCURRENCE,
    LineKind.PROPERTY_BLANKET: LimitBasis.OCCURRENCE,
}
MAX_PARTS = 12
MAX_LINES = 40
LIMIT_TEXT = 40
LINE_FIELDS = (
    "kind",
    "name",
    "part",
    "limit_cents",
    "limit_text",
    "limit_basis",
    "deductible_cents",
    "coinsurance_percent",
    "premium_cents",
    "valuation",
    "agreed_value_expires_on",
    "location",
)


def slots_for(kind: str | None) -> tuple[str, ...]:
    if kind in SLOTS:
        return tuple(SLOTS[kind])
    return NAMED


def _clean_part(raw: dict) -> dict | None:
    name = single_line(raw.get("name") or "")
    premium = raw.get("premium_cents")
    if not name and premium in (None, ""):
        return None
    if not name:
        raise InsuranceError("Name each coverage part that has a premium.")
    if len(name) > 120:
        raise InsuranceError("A coverage part's name is at most 120 characters.")
    if premium is not None and (not isinstance(premium, int) or premium < 0):
        raise InsuranceError("Enter each coverage part's premium in dollars.")
    return {"name": name, "premium_cents": premium}


def _blank_line(raw: dict) -> bool:
    return all(
        raw.get(k) in (None, "")
        for k in LINE_FIELDS
        if k not in ("kind", "name", "limit_basis", "part")
    )


def _clean_line(raw: dict) -> dict | None:
    kind = raw.get("kind") or LineKind.OTHER
    if kind not in LineKind.values:
        raise InsuranceError("Choose the coverage from the list.")
    if _blank_line(raw):
        return None
    name = single_line(raw.get("name") or "") or (
        LineKind(kind).label if kind != LineKind.OTHER else ""
    )
    if not name:
        raise InsuranceError("Name each other coverage line.")
    if len(name) > 120:
        raise InsuranceError("A coverage's name is at most 120 characters.")
    limit_cents = raw.get("limit_cents")
    limit_text = single_line(raw.get("limit_text") or "")
    if limit_cents is not None and limit_text:
        raise InsuranceError(
            f"{name}: enter the limit as an amount or as printed text (Included, See form), "
            "not both."
        )
    if len(limit_text) > LIMIT_TEXT:
        raise InsuranceError(f"{name}: the limit as printed is at most {LIMIT_TEXT} characters.")
    out = {"kind": kind, "name": name, "limit_cents": limit_cents, "limit_text": limit_text}
    basis = raw.get("limit_basis") or ""
    if basis and basis not in LimitBasis.values:
        raise InsuranceError(f"{name}: choose what the limit is per from the list.")
    out["limit_basis"] = basis
    for key in ("limit_cents", "deductible_cents", "premium_cents"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, int) or value < 0):
            raise InsuranceError(f"{name}: enter amounts in dollars.")
        out[key] = value
    co = raw.get("coinsurance_percent")
    if co is not None and (not isinstance(co, int) or not 0 <= co <= 100):
        raise InsuranceError(f"{name}: coinsurance is a percent from 0 to 100.")
    out["coinsurance_percent"] = co
    valuation = raw.get("valuation") or ""
    if valuation and valuation not in Valuation.values:
        raise InsuranceError(f"{name}: choose the valuation from the list.")
    out["valuation"] = valuation
    expires = raw.get("agreed_value_expires_on")
    if expires is not None and valuation != Valuation.AGREED:
        raise InsuranceError(f"{name}: an expiry date applies only to an agreed value.")
    out["agreed_value_expires_on"] = expires
    location = single_line(raw.get("location") or "")
    if len(location) > 300:
        raise InsuranceError(f"{name}: the location is at most 300 characters.")
    out["location"] = location
    out["part"] = single_line(raw.get("part") or "")[:120]
    return out


def clean_coverage(parts: list[dict], lines: list[dict]) -> tuple[list[dict], list[dict]]:
    """Blank rows dropped, each row checked; a named line at most once; a
    line's part named by a part's name (a new part when none matches)."""
    cleaned_parts = [p for p in (_clean_part(r) for r in parts or []) if p]
    cleaned_lines = [x for x in (_clean_line(r) for r in lines or []) if x]
    if len(cleaned_parts) > MAX_PARTS:
        raise InsuranceError(f"At most {MAX_PARTS} coverage parts.")
    if len(cleaned_lines) > MAX_LINES:
        raise InsuranceError(f"At most {MAX_LINES} coverage lines.")
    seen = set()
    for line in cleaned_lines:
        if line["kind"] != LineKind.OTHER:
            if line["kind"] in seen:
                raise InsuranceError(f"{LineKind(line['kind']).label} is entered twice.")
            seen.add(line["kind"])
    names = {p["name"].casefold() for p in cleaned_parts}
    for line in cleaned_lines:
        if line["part"] and line["part"].casefold() not in names:
            cleaned_parts.append({"name": line["part"], "premium_cents": None})
            names.add(line["part"].casefold())
    if len(cleaned_parts) > MAX_PARTS:
        raise InsuranceError(f"At most {MAX_PARTS} coverage parts, those named on a line included.")
    return cleaned_parts, cleaned_lines


def coverage_rows(policy: InsurancePolicy) -> tuple[list[dict], list[dict]]:
    """The recorded parts and lines as the plain rows ``clean_coverage``
    takes (and compares)."""
    parts = [
        {"name": p.name, "premium_cents": p.premium_cents}
        for p in policy.coverage_parts.order_by("position", "id")
    ]
    lines = []
    for x in policy.coverage_lines.select_related("part").order_by("position", "id"):
        row = {k: getattr(x, k) for k in LINE_FIELDS if k != "part"}
        row["part"] = x.part.name if x.part_id else ""
        lines.append(row)
    return parts, lines


def save_coverage(
    policy: InsurancePolicy, *, parts: list[dict], lines: list[dict], actor, request=None
) -> bool:
    """Replace the policy's parts and lines with these (already cleaned by
    ``clean_coverage``) when they differ. The change history keeps the old
    rows. Returns whether anything changed. Call inside the policy's
    transaction (``renewals.record_policy`` / ``update_policy``)."""
    if coverage_rows(policy) == (parts, lines):
        return False
    with transaction.atomic():
        for line in policy.coverage_lines.all():
            line.delete()
        for part in policy.coverage_parts.all():
            part.delete()
        by_name = {}
        for i, p in enumerate(parts):
            row = InsuranceCoveragePart.objects.create(
                policy=policy, position=i, name=p["name"], premium_cents=p["premium_cents"]
            )
            by_name[p["name"].casefold()] = row
        for i, x in enumerate(lines):
            data = {k: x[k] for k in LINE_FIELDS if k != "part"}
            InsuranceCoverageLine.objects.create(
                policy=policy,
                position=i,
                part=by_name.get(x["part"].casefold()) if x["part"] else None,
                **data,
            )
    record_event(
        "renewals.coverage_saved",
        actor=actor,
        request=request,
        target=policy,
        metadata={"parts": len(parts), "lines": len(lines)},
    )
    return True


def limit_display(line) -> str:
    """A line's limit as people read it: the amount and its basis, or the
    printed text."""
    get = line.get if isinstance(line, dict) else lambda k: getattr(line, k)
    if get("limit_cents") is not None:
        text = format_cents(get("limit_cents"))
    else:
        text = get("limit_text") or ""
    basis = get("limit_basis")
    if text and basis:
        text += f" {LimitBasis(basis).label.lower()}"
    return text


# --- Policies in force ------------------------------------------------------------------------


def in_force(on: datetime.date | None = None) -> list[InsurancePolicy]:
    """Every policy term in force on ``on``, with its coverage lines."""
    on = on or timezone.localdate()
    return list(
        InsurancePolicy.objects.filter(starts_on__lte=on, ends_on__gte=on)
        .prefetch_related("coverage_lines__part")
        .order_by("kind", "-starts_on", "-id")
    )


@dataclass
class Found:
    """The best limit found for a coverage: cents, or only printed text
    ("Included"), or nothing."""

    cents: int | None = None
    text_only: bool = False
    where: list[str] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return self.cents is not None or self.text_only


GL_LINES = (
    LineKind.GL_OCCURRENCE,
    LineKind.GL_AGGREGATE,
    LineKind.GL_PRODUCTS,
    LineKind.GL_PERSONAL,
    LineKind.GL_PREMISES,
    LineKind.GL_MEDICAL,
)


def package_without_gl(p) -> bool:
    """A package policy with no general liability line recorded: it covers
    liability through its main limit (B-2 of the 0.91.0 review)."""
    return p.kind == PolicyKind.PACKAGE and not any(
        x.kind in GL_LINES for x in p.coverage_lines.all()
    )


def package_without_lines(p) -> bool:
    """A package policy with no coverage line at all: its property coverage
    is unknown, never "none" (B-2)."""
    return p.kind == PolicyKind.PACKAGE and not list(p.coverage_lines.all())


def best(
    policies, line_kinds: tuple[str, ...], policy_kind: str, attr: str = "coverage_cents"
) -> Found:
    """The highest limit among the in-force policies' lines of these kinds;
    a policy of ``policy_kind`` with no such line counts by its own
    ``attr`` (the main limit recorded before D205), and so, for general
    liability, does a package policy with no general liability line."""
    found = Found()
    for p in policies:
        lines = [x for x in p.coverage_lines.all() if x.kind in line_kinds]
        if policy_kind == PolicyKind.GENERAL_LIABILITY and package_without_gl(p):
            value = getattr(p, attr)
            if value is not None and (found.cents is None or value > found.cents):
                found.cents = value
                found.where.append(p.carrier)
            continue
        for x in lines:
            if x.limit_cents is not None:
                if found.cents is None or x.limit_cents > found.cents:
                    found.cents = x.limit_cents
                found.where.append(p.carrier)
            elif _printed_limit(x.limit_text):
                found.text_only = True
                found.where.append(p.carrier)
        if not lines and p.kind == policy_kind:
            value = getattr(p, attr)
            if value is not None and (found.cents is None or value > found.cents):
                found.cents = value
                found.where.append(p.carrier)
    return found


# --- Requirements ---------------------------------------------------------------------------
# Owner corrections (2026-12-10): the Act's own requirements (68 Pa.C.S. §
# 5312) are built in and always shown; the Declaration, the Bylaws, a board
# resolution or a lender may add minimums, each optional and cited with its
# source (governing rules, group "Insurance requirements"). Nothing is
# assumed: with no recorded minimum the page says the Declaration sets none.
# The wording follows the official text in docs/reference/pa-68-5312.txt
# (checked 2026-12-11); counsel confirms the checks against it.

# Owner 2026-12-13 ("way too confusing"; the intent was to see what is
# covered, never to restrict anything): every comparison is advisory. A
# minimum the board noted that a policy falls short of reads "Below the
# minimum you noted" in an info tone; nothing is ever "Not met" in red, and
# nothing blocks a step. Only § 5312(c)'s notice duty (a lapse) asks for
# action, because the statute does.
MET, NOT_MET, UNKNOWN, TO_DO = "met", "not_met", "unknown", "to_do"
STATUS_LABELS = {
    MET: "Meets the minimum",
    NOT_MET: "Below the minimum you noted",
    UNKNOWN: "Ask your agent",
    TO_DO: "Optional",
}
# The Act's lines (inside "What the law says"): plain, never alarming.
ACT_LABELS = {
    MET: "Looks covered",
    NOT_MET: "Worth checking",
    UNKNOWN: "Ask your agent",
    TO_DO: "Optional",
}
TONES = {MET: "success", NOT_MET: "info", UNKNOWN: "neutral", TO_DO: "neutral"}
BELOW = STATUS_LABELS[NOT_MET]
CONFIRM = "Confirm with your agent."
REQUIRED = "required"
ACT = "68 Pa.C.S. § 5312"
# The optional requirements a source may add (each blank until recorded).
RULE_KEYS = (
    "insurance.req.gl_occurrence_cents",
    "insurance.req.gl_aggregate_cents",
    "insurance.req.d_and_o",
    "insurance.req.d_and_o_cents",
    "insurance.req.fidelity",
    "insurance.req.fidelity_cents",
    "insurance.req.fidelity_months",
)
DOCUMENTS_ANSWER = "insurance.req.documents"
FACILITIES_VALUE = "insurance.common_facilities_value_cents"
SILENT = (
    "No insurance minimums are noted. That's fine: nothing is required here. If the "
    "Declaration, the Bylaws, the board or a lender set minimums, you can note them and the "
    "portal will point out any policy below them."
)
# A required coverage the Act asks for with none in force: § 5312(c) asks for
# notice to every owner whenever it is not maintained, lapsed or never bought.
NOT_MAINTAINED = (
    "none recorded in force. If the association does not carry it, every owner is to be "
    "told promptly by hand delivery or prepaid U.S. mail (§ 5312(c))."
)
# Information lines on the policy page and Renewals (no automation), each
# following the official text (docs/reference/pa-68-5312.txt).
INFO_LINES = (
    "§ 5312(a): the association carries this insurance to the extent reasonably available, "
    "from the first sale of a lot by the declarant to someone else.",
    "§ 5312(f): each owner insures their own home, except as the association's insurance or "
    "the Declaration provides.",
    "§ 5312(g): the insurer issues certificates or memoranda of insurance to the association "
    "and, on request, to any owner or mortgagee.",
    "§ 5312(g): the insurer may not cancel the policy until 30 days after it mails notice of "
    "the proposed cancellation to the association, each owner and each mortgagee it issued "
    "a certificate to.",
    "§ 5312(j): any part of a loss not covered because of a deductible, and any loss the "
    "association self-insures, is levied by the board under § 5314(c).",
)
# § 5312(d)(1)-(4): the policy terms recorded on each policy.
TERMS = (
    (
        "owners_insured",
        "Each owner is an insured for liability arising from membership in the association",
        "(d)(1)",
    ),
    (
        "waiver_against_owners",
        "The insurer waives subrogation against owners and their households",
        "(d)(2)",
    ),
    (
        "owner_acts_no_void",
        "No owner's act or omission (unless acting for the association within their "
        "authority) voids the policy or is a condition to recovery",
        "(d)(3)",
    ),
    (
        "association_primary",
        "The association's policy is primary, not contributing with an owner's own "
        "insurance on the same risk",
        "(d)(4)",
    ),
)


@dataclass
class Requirement:
    key: str
    label: str
    citation: str
    status: str
    needed: str
    found: str
    source: str = ""
    act: bool = False

    @property
    def minimum(self) -> bool:
        """A minimum the board noted (a governing rule), not one of the Act's lines."""
        return self.key.startswith("insurance.req.")

    @property
    def status_label(self) -> str:
        return (STATUS_LABELS if self.minimum else ACT_LABELS)[self.status]

    @property
    def tone(self) -> str:
        return TONES[self.status]

    @property
    def gap(self) -> bool:
        return self.status == NOT_MET

    @property
    def below(self) -> bool:
        """Below a minimum the board noted: advisory, never blocking."""
        return self.minimum and self.status == NOT_MET

    @property
    def to_do(self) -> bool:
        return self.status == TO_DO


def _rule(key: str):
    from community.rules import rule_with_citation

    value, citation = rule_with_citation(key)
    return value, citation or ""


def source_of(citation: str) -> str:
    """The source a requirement's citation names by its first words
    (community.rules.INSURANCE_SOURCES), or "" when it names none."""
    from community.rules import INSURANCE_SOURCES

    text = (citation or "").strip()
    return next((label for prefix, label in INSURANCE_SOURCES if text.startswith(prefix)), "")


def _compare(key, label, citation, needed_cents: int, found: Found) -> Requirement:
    needed = f"at least {format_cents(needed_cents)}"
    source = source_of(citation)
    if found.cents is not None and found.cents >= needed_cents:
        return Requirement(key, label, citation, MET, needed, format_cents(found.cents), source)
    if found.text_only:
        return Requirement(
            key,
            label,
            citation,
            UNKNOWN,
            needed,
            "a limit printed as text only. " + CONFIRM,
            source,
        )
    shown = format_cents(found.cents) if found.cents is not None else "none recorded in force"
    return Requirement(key, label, citation, NOT_MET, needed, shown, source)


def fidelity_needed(on: datetime.date) -> tuple[int | None, str, bool]:
    """(the fidelity amount the recorded requirements ask for, how it was
    worked out, whether a part of it could not be worked out). The larger of
    the fixed amount and the reserve balance plus N months of the
    assessments of every home, each only when recorded."""
    from ledger import services as ledger

    fixed, _c = _rule("insurance.req.fidelity_cents")
    months, _c2 = _rule("insurance.req.fidelity_months")
    parts, amounts, missing = [], [], False
    if fixed:
        amounts.append(int(fixed))
        parts.append(f"the fixed amount {format_cents(int(fixed))}")
    if months:
        reserve, monthly = ledger.insurance_fidelity_basis(on)
        if reserve is None:
            missing = True
            parts.append(f"the reserve balance (not known) plus {months} months of assessments")
        else:
            formula = reserve + int(months) * monthly
            amounts.append(formula)
            parts.append(
                f"the reserve balance {format_cents(reserve)} plus {months} months of "
                f"assessments ({format_cents(monthly)} a month for every home) = "
                f"{format_cents(formula)}"
            )
    return (max(amounts) if amounts else None), "; ".join(parts), missing


def _policies(on: datetime.date) -> tuple[list[InsurancePolicy], list[InsurancePolicy]]:
    """(every recorded policy term, those in force on ``on``), each with its
    coverage lines: two queries, whatever the number of policies."""
    from django.db.models import Prefetch

    every = list(
        InsurancePolicy.objects.prefetch_related(
            Prefetch(
                "coverage_lines",
                queryset=InsuranceCoverageLine.objects.select_related("part"),
            )
        ).order_by("kind", "-starts_on", "-id")
    )
    return every, [p for p in every if p.starts_on <= on <= p.ends_on]


EXCLUSION_WORDS = frozenset({"excluded", "not covered", "none", "no coverage", "n/a"})


def _printed_limit(text: str | None) -> bool:
    """A limit printed as text that is not an exclusion (C-4 of the 0.91.0
    review: "Excluded" on a declarations page is no coverage)."""
    words = " ".join((text or "").split()).strip(" .").casefold()
    return bool(words) and words not in EXCLUSION_WORDS


def _excluded(x) -> bool:
    """A line whose printed limit says it is not covered."""
    return x.limit_cents is None and bool(x.limit_text) and not _printed_limit(x.limit_text)


def _property_deductible(policies) -> int:
    """The largest deductible recorded on the property coverage (a property
    line, or a property or package policy's own deductible), 0 for none.
    § 5312(a)(1) measures the insurance after deductibles."""
    found = [
        x.deductible_cents
        for p in policies
        for x in p.coverage_lines.all()
        if x.deductible_cents
        and (x.kind in (LineKind.PROPERTY_BLANKET, LineKind.WIND_HAIL) or x.location)
    ]
    found += [
        p.deductible_cents
        for p in policies
        if p.deductible_cents
        and (
            p.kind == PolicyKind.PROPERTY
            or (p.kind == PolicyKind.PACKAGE and _covers(p, "property"))
        )
    ]
    return max(found, default=0)


def _property_found(policies) -> Found:
    found = best(policies, (LineKind.PROPERTY_BLANKET,), PolicyKind.PROPERTY)
    # A property schedule may list each location as its own line.
    for p in policies:
        for x in p.coverage_lines.all():
            if x.kind in (LineKind.OTHER, LineKind.PROPERTY_BLANKET) and x.location:
                if x.limit_cents:
                    found.cents = max(found.cents or 0, x.limit_cents)
                elif _printed_limit(x.limit_text):
                    found.text_only = True
    return found


def _own_kind(p: InsurancePolicy, policy_kind: str, line_kind: str) -> bool:
    lines = [x for x in p.coverage_lines.all() if x.kind == line_kind]
    return p.kind == policy_kind and not (lines and all(_excluded(x) for x in lines))


def _covers(p: InsurancePolicy, coverage: str) -> bool:
    """Whether a policy carries the coverage (for the lapse check and the
    policy terms). A package with no lines may carry property (unknown, never
    a lapse); a package with no general liability line carries liability
    through its main limit (B-2). A policy of the coverage's own kind carries
    it unless its line for it says excluded, as in ``best``."""
    if coverage == "property":
        return (
            _own_kind(p, PolicyKind.PROPERTY, LineKind.PROPERTY_BLANKET)
            or package_without_lines(p)
            or any(
                (x.kind == LineKind.PROPERTY_BLANKET and not _excluded(x))
                or (x.location and (x.limit_cents or _printed_limit(x.limit_text)))
                for x in p.coverage_lines.all()
            )
        )
    return (
        _own_kind(p, PolicyKind.GENERAL_LIABILITY, LineKind.GL_OCCURRENCE)
        or package_without_gl(p)
        or any(
            x.kind == LineKind.GL_OCCURRENCE and not _excluded(x) for x in p.coverage_lines.all()
        )
    )


def _act(on, policies) -> list[Requirement]:
    out: list[Requirement] = []
    # (a)(1) property on the common and controlled facilities: after
    # deductibles, at least 80% of their actual cash value, without land,
    # excavations, foundations and other items normally excluded.
    cite = f"{ACT}(a)(1)"
    label = "Property insurance on the common and controlled facilities"
    found = _property_found(policies)
    value, value_cite = _rule(FACILITIES_VALUE)
    if not found.any and any(package_without_lines(p) for p in policies):
        out.append(
            Requirement(
                "act.a1",
                label,
                cite,
                UNKNOWN,
                "in force",
                "a package policy is in force with no coverage lines recorded. " + CONFIRM,
                "The Act",
                True,
            )
        )
    elif not found.any:
        out.append(
            Requirement(
                "act.a1",
                label,
                cite,
                NOT_MET,
                "in force",
                NOT_MAINTAINED,
                "The Act",
                True,
            )
        )
    elif value:
        # Ceiling division (B-7 of the 0.91.0 review): never a cent under 80%.
        needed = -(-int(value) * 80 // 100)
        req = _compare("act.a1", label, cite, needed, found)
        req.needed = (
            f"at least {format_cents(needed)} after deductibles (80% of the facilities' "
            f"actual cash value {format_cents(int(value))}, without land, excavations and "
            f"foundations{', ' + value_cite if value_cite else ''})"
        )
        req.source, req.act = "The Act", True
        deductible = _property_deductible(policies)
        if deductible and found.cents is not None:
            # The Act measures the insurance after deductibles. The largest
            # recorded deductible is taken off the limit: met when what is
            # left is still enough; when only the limit is enough, which
            # deductible applies is the agent's answer (C-4).
            net = max(found.cents - deductible, 0)
            after = (
                f"{format_cents(net)} after the largest recorded deductible "
                f"({format_cents(deductible)})"
            )
            if net >= needed:
                req.status, req.found = MET, f"{format_cents(found.cents)}; {after}"
            elif found.cents >= needed:
                req.status = UNKNOWN
                req.found = f"{format_cents(found.cents)}, but {after}. {CONFIRM}"
            elif req.status == UNKNOWN:
                # Keep why it is unknown (a limit printed as text only, and
                # its "confirm with your agent") and add the deductible
                # (0.93.0 review).
                req.found = f"{req.found} ({after})"
            else:
                req.found = f"{format_cents(found.cents)}; {after}"
            # A percentage deductible (wind or hail) cannot be recorded in
            # dollars, so it is never taken off (0.93.0 review).
            req.needed += "; a percentage deductible, such as wind or hail, is not counted"
        out.append(req)
    else:
        out.append(
            Requirement(
                "act.a1",
                label,
                cite,
                UNKNOWN,
                "at least 80% of the facilities' actual cash value after deductibles "
                "(value not entered)",
                (format_cents(found.cents) if found.cents is not None else "in force")
                + ". "
                + CONFIRM,
                "The Act",
                True,
            )
        )
    # (a)(2) comprehensive general liability (today's policies call it
    # commercial general liability), including medical payments, in the
    # amount the board sets, not less than any amount in the Declaration.
    cite = f"{ACT}(a)(2)"
    gl = best(policies, (LineKind.GL_OCCURRENCE,), PolicyKind.GENERAL_LIABILITY)
    # C-4: medical payments counts only with an amount, or a printed limit that
    # is not an exclusion ("Excluded", "Not covered", "None").
    medical = any(
        x.kind == LineKind.GL_MEDICAL
        and (x.limit_cents is not None or _printed_limit(x.limit_text))
        for p in policies
        for x in p.coverage_lines.all()
    )
    label = "Comprehensive (commercial) general liability, including medical payments"
    if not gl.any:
        out.append(
            Requirement(
                "act.a2",
                label,
                cite,
                NOT_MET,
                "in force",
                NOT_MAINTAINED,
                "The Act",
                True,
            )
        )
    elif not medical:
        out.append(
            Requirement(
                "act.a2",
                label,
                cite,
                UNKNOWN,
                "in force, with medical payments",
                "medical payments not recorded. " + CONFIRM,
                "The Act",
                True,
            )
        )
    else:
        out.append(
            Requirement(
                "act.a2",
                label,
                cite,
                MET,
                "in force, with medical payments",
                "in force",
                "The Act",
                True,
            )
        )
    # The amount the board sets (§ 5312(a)(2)) is optional (owner
    # 2026-12-13): compared only once noted, among the noted minimums.
    # (d)(1)-(4): the policy terms, on the policies that carry the coverage.
    carrying = [p for p in policies if _covers(p, "property") or _covers(p, "liability")]
    if carrying:
        for field_name, text, sub in TERMS:
            answers = [getattr(p, field_name) for p in carrying]
            if any(a is False for a in answers):
                status, shown = NOT_MET, "a policy says no. Ask your agent."
            elif all(a is True for a in answers):
                status, shown = MET, "yes on every policy"
            else:
                status, shown = UNKNOWN, CONFIRM
            out.append(
                Requirement(
                    f"act.{sub.strip('()').replace(')(', '')}",
                    text,
                    f"{ACT}{sub}",
                    status,
                    "yes",
                    shown,
                    "The Act",
                    True,
                )
            )
    return out


def _recorded(on, policies) -> list[Requirement]:
    """The minimums the Declaration, the Bylaws, the board or a lender add
    (blank ones are left out)."""
    out: list[Requirement] = []
    amount, amount_cite = _rule("insurance.req.gl_occurrence_cents")
    if amount:
        gl = best(policies, (LineKind.GL_OCCURRENCE,), PolicyKind.GENERAL_LIABILITY)
        out.append(
            _compare(
                "insurance.req.gl_occurrence_cents",
                "General liability, per occurrence",
                amount_cite,
                int(amount),
                gl,
            )
        )
    agg, cite = _rule("insurance.req.gl_aggregate_cents")
    if agg:
        found = best(
            policies, (LineKind.GL_AGGREGATE,), PolicyKind.GENERAL_LIABILITY, "aggregate_cents"
        )
        out.append(
            _compare(
                "insurance.req.gl_aggregate_cents",
                "General liability aggregate",
                cite,
                int(agg),
                found,
            )
        )
    do_required, cite = _rule("insurance.req.d_and_o")
    do_min, cite_min = _rule("insurance.req.d_and_o_cents")
    if do_required == REQUIRED or do_min:
        found = best(policies, (LineKind.DO_CLAIM,), PolicyKind.DIRECTORS_OFFICERS)
        label = "Directors and officers (D&O) insurance"
        if do_min:
            out.append(
                _compare("insurance.req.d_and_o_cents", label, cite_min or cite, int(do_min), found)
            )
        else:
            out.append(_presence("insurance.req.d_and_o", label, cite, found))
    fid_required, cite = _rule("insurance.req.fidelity")
    needed, how, missing = fidelity_needed(on)
    if fid_required == REQUIRED or needed is not None or missing:
        found = best(policies, (LineKind.FIDELITY,), PolicyKind.FIDELITY)
        cites = [
            c
            for c in dict.fromkeys(
                [
                    cite,
                    _rule("insurance.req.fidelity_cents")[1],
                    _rule("insurance.req.fidelity_months")[1],
                ]
            )
            if c
        ]
        cite_all = "; ".join(cites)
        label = "Fidelity (crime) coverage"
        if needed is not None:
            req = _compare("insurance.req.fidelity", label, cite_all, needed, found)
            req.needed = f"at least {format_cents(needed)} ({how})"
            if missing and req.status == MET:
                req.status = UNKNOWN
                req.found += "; the reserve balance is not known, so the formula is not checked"
            out.append(req)
        elif missing:
            out.append(
                Requirement(
                    "insurance.req.fidelity",
                    label,
                    cite_all,
                    UNKNOWN,
                    how,
                    format_cents(found.cents) if found.cents is not None else "none in force",
                    source_of(cite_all),
                )
            )
        else:
            out.append(_presence("insurance.req.fidelity", label, cite_all, found))
    return out


def _presence(key, label, citation, found: Found) -> Requirement:
    source = source_of(citation)
    if found.cents is not None:
        return Requirement(key, label, citation, MET, "required", format_cents(found.cents), source)
    if found.text_only:
        return Requirement(
            key, label, citation, MET, "required", "in force (limit as printed)", source
        )
    return Requirement(key, label, citation, NOT_MET, "required", "none recorded in force", source)


@dataclass
class Check:
    """The whole check for a page, My items or the packet."""

    act: list[Requirement]
    recorded: list[Requirement]
    silent: bool
    lapsed: list[tuple[str, datetime.date]]
    any_policy: bool

    @property
    def all(self) -> list[Requirement]:
        return [*self.act, *self.recorded]

    @property
    def below(self) -> list[Requirement]:
        """The noted minimums a policy in force falls below (advisory)."""
        return [r for r in self.recorded if r.below]

    @property
    def info(self) -> tuple[str, ...]:
        """The information lines from the Act shown under the checks."""
        return INFO_LINES


LAPSE_WORDS = {
    "property": "property insurance on the common and controlled facilities",
    "liability": "general liability insurance",
}


def check(on: datetime.date | None = None) -> Check:
    """The Act's requirements and the recorded ones against the policies in
    force, whether the documents are silent, and each required coverage
    that lapsed (in force before, none now: § 5312(c))."""
    on = on or timezone.localdate()
    every, current = _policies(on)
    recorded = _recorded(on, current)
    lapsed = []
    for coverage in ("property", "liability"):
        if any(_covers(p, coverage) for p in current):
            continue
        ended = [p.ends_on for p in every if p.ends_on < on and _covers(p, coverage)]
        if ended:
            lapsed.append((coverage, max(ended)))
    return Check(_act(on, current), recorded, not any_requirement_recorded(), lapsed, bool(every))


def requirements(on: datetime.date | None = None) -> list[Requirement]:
    return check(on).all


def gaps(on: datetime.date | None = None) -> list[Requirement]:
    """The noted minimums a policy in force falls below (advisory)."""
    return [r for r in requirements(on) if r.below]


def any_requirement_recorded() -> bool:
    """Whether the documents, the board or a lender set any minimum."""
    return any(_rule(k)[0] not in (None, "") for k in RULE_KEYS)


def lapse_letter(lapsed: list[tuple[str, datetime.date]]) -> tuple[str, str]:
    """The draft letter to every owner when required insurance is not
    maintained (§ 5312(c)): the subject and body for Paper mail, for the
    board to check and change before anything is printed. The duty is
    worded as in docs/reference/pa-68-5312.txt; the section is named."""
    what = " and ".join(LAPSE_WORDS[c] for c, _d in lapsed) or "insurance"
    since = max((d for _c, d in lapsed), default=None)
    one = len(lapsed) <= 1
    state = "is not in force" if one else "are not in force"
    if since is not None:
        day = since + datetime.timedelta(days=1)
        state = f"{'has' if one else 'have'} not been in force since {day:%B} {day.day}, {day.year}"
    subject = "Notice: the association's insurance is not in force"
    body = (
        f"The association's {what} {state}. Section 5312(c) of the "
        "Pennsylvania Uniform Planned Community Act (68 Pa.C.S. § 5312(c)) calls for the "
        "association to notify every owner promptly, by hand delivery or prepaid U.S. mail, "
        "when the insurance described in § 5312(a) is not maintained.\n\n"
        "The board is working to put coverage in place and will write again when it is. You "
        "may wish to ask your own insurance agent whether this affects your policy.\n\n"
        "If you have questions, please contact the board."
    )
    return subject, body


STILL_MISSING_DAYS = 30


@dataclass
class LapseStep:
    """Where the § 5312(c) notice stands for the lapses now: ``notify``
    (no letter mailed yet for some coverage; ``waiting_mailing`` names a
    prepared one not yet marked mailed), else ``still_missing`` (mailed
    ``STILL_MISSING_DAYS`` or more days ago and still no coverage)."""

    notify: bool
    waiting_mailing: int | None
    mailed_mailing: int | None
    mailed_on: datetime.date | None
    still_missing: bool


def lapse_step(chk: Check, today: datetime.date) -> LapseStep | None:
    """None while nothing has lapsed. A mailing counts as the notice once it
    is marked mailed or sent through a live print-and-mail service; one
    marked not sent (or a service's test mode) does not."""
    if not chk.lapsed:
        return None
    from comms.services import mailing_outcome
    from documents.models import InsuranceLapseNotice

    rows = list(
        InsuranceLapseNotice.objects.filter(
            coverage__in=[c for c, _d in chk.lapsed],
            lapsed_on__in=[d for _c, d in chk.lapsed],
        ).order_by("recorded_at", "id")
    )
    outcomes = {r.mailing_id: mailing_outcome(r.mailing_id) for r in rows}
    notify, waiting, mailed, mailed_on = False, None, None, None
    for coverage, lapsed_on in chk.lapsed:
        mine = [r for r in rows if r.coverage == coverage and r.lapsed_on == lapsed_on]
        done = [r for r in mine if outcomes[r.mailing_id]["state"] in ("mailed", "service")]
        if done:
            first = min(done, key=lambda r: outcomes[r.mailing_id]["on"])
            on = outcomes[first.mailing_id]["on"]
            if mailed_on is None or on > mailed_on:
                mailed, mailed_on = first.mailing_id, on
            continue
        notify = True
        open_ = [r for r in mine if outcomes[r.mailing_id]["state"] == "waiting"]
        if open_:
            waiting = open_[-1].mailing_id
    still = not notify and mailed_on is not None and (today - mailed_on).days >= STILL_MISSING_DAYS
    return LapseStep(notify, waiting, mailed, mailed_on, still)


# --- What's covered: the plain summary (owner 2026-12-13) --------------------------------------
# "Upload the declarations page -> a summary of coverage, limits, deductibles
# and dates": short readable lines, from a recorded policy or a reading.


@dataclass
class CoverageSummary:
    insurer: str = ""
    policy_number: str = ""
    kind_label: str = ""
    starts_on: datetime.date | None = None
    ends_on: datetime.date | None = None
    premium_cents: int | None = None
    lines: list[str] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.insurer or self.lines or self.starts_on or self.premium_cents)


def _summary_line(name: str, limit: str, deductible_cents) -> str:
    text = f"{name}: {limit or 'limit not shown'}"
    if deductible_cents:
        text += f" · deductible {format_cents(deductible_cents)}"
    return text


def summary_for_policy(policy: InsurancePolicy) -> CoverageSummary:
    """A recorded policy in short lines: each coverage line with its limit
    and deductible; a policy without lines shows its main limit, aggregate
    and deductible."""
    out = CoverageSummary(
        insurer=policy.carrier,
        policy_number=policy.policy_number or "",
        kind_label=policy.get_kind_display(),
        starts_on=policy.starts_on,
        ends_on=policy.ends_on,
        premium_cents=policy.premium_cents,
    )
    lines = list(policy.coverage_lines.order_by("position", "id"))
    for x in lines:
        out.lines.append(_summary_line(x.name, limit_display(x), x.deductible_cents))
    if not lines:
        limit = format_cents(policy.coverage_cents)
        if policy.aggregate_cents is not None:
            limit += f" (aggregate {format_cents(policy.aggregate_cents)})"
        out.lines.append(_summary_line(policy.get_kind_display(), limit, policy.deductible_cents))
    return out


def summary_for_reading(got: dict | None) -> CoverageSummary:
    """What an AI reading found (``operations.declarations.prefill``), in the
    same short lines; empty when nothing was read."""
    out = CoverageSummary()
    if not got:
        return out
    initial = got.get("initial") or {}
    out.insurer = initial.get("carrier", "")
    out.policy_number = initial.get("policy_number", "")
    if initial.get("kind") in PolicyKind.values:
        out.kind_label = PolicyKind(initial["kind"]).label
    out.starts_on, out.ends_on = initial.get("starts_on"), initial.get("ends_on")
    out.premium_cents = initial.get("premium_cents")
    rows = (got.get("coverage_rows") or ([], []))[1]
    for x in rows:
        name = x.get("name") or (
            LineKind(x["kind"]).label if x.get("kind") in LineKind.values else ""
        )
        out.lines.append(
            _summary_line(name or "Coverage", limit_display(x), x.get("deductible_cents"))
        )
    if not rows and initial.get("coverage_cents") is not None:
        limit = format_cents(initial["coverage_cents"])
        if initial.get("aggregate_cents") is not None:
            limit += f" (aggregate {format_cents(initial['aggregate_cents'])})"
        out.lines.append(
            _summary_line(out.kind_label or "Coverage", limit, initial.get("deductible_cents"))
        )
    return out
