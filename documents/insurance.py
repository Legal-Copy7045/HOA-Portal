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

The requirements check reads the Declaration's and Bylaws' insurance
requirements recorded as governing rules with their citations (group
"Insurance requirements", no starting values) against the policies in force
and says, for each, met, not met or unknown. The fidelity formula uses the
current reserve balance and the monthly assessments of every home
(``ledger.services``). Gaps reach the board's My items (``renewals.my_items``)
and the board packet's insurance renewal section.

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
    "audit_type",
    "am_best_rating",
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
        elif name in ("additional_insureds", "waiver_of_subrogation", "coverage_reduced"):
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


def best(
    policies, line_kinds: tuple[str, ...], policy_kind: str, attr: str = "coverage_cents"
) -> Found:
    """The highest limit among the in-force policies' lines of these kinds;
    a policy of ``policy_kind`` with no such line counts by its own
    ``attr`` (the main limit recorded before D205)."""
    found = Found()
    for p in policies:
        lines = [x for x in p.coverage_lines.all() if x.kind in line_kinds]
        for x in lines:
            if x.limit_cents is not None:
                if found.cents is None or x.limit_cents > found.cents:
                    found.cents = x.limit_cents
                found.where.append(p.carrier)
            elif x.limit_text:
                found.text_only = True
                found.where.append(p.carrier)
        if not lines and p.kind == policy_kind:
            value = getattr(p, attr)
            if value is not None and (found.cents is None or value > found.cents):
                found.cents = value
                found.where.append(p.carrier)
    return found


# --- Requirements (governing rules, group "Insurance requirements") -------------------------

MET, NOT_MET, UNKNOWN = "met", "not_met", "unknown"
STATUS_LABELS = {MET: "Met", NOT_MET: "Not met", UNKNOWN: "Unknown"}
TONES = {MET: "success", NOT_MET: "danger", UNKNOWN: "warning"}
REQUIRED = "required"
RULE_KEYS = (
    "insurance.req.gl_occurrence_cents",
    "insurance.req.gl_aggregate_cents",
    "insurance.req.d_and_o",
    "insurance.req.d_and_o_cents",
    "insurance.req.fidelity",
    "insurance.req.fidelity_cents",
    "insurance.req.fidelity_months",
    "insurance.req.property",
)


@dataclass
class Requirement:
    key: str
    label: str
    citation: str
    status: str
    needed: str
    found: str

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def tone(self) -> str:
        return TONES[self.status]

    @property
    def gap(self) -> bool:
        return self.status == NOT_MET


def _rule(key: str):
    from community.rules import rule_with_citation

    value, citation = rule_with_citation(key)
    return value, citation or ""


def _compare(key, label, citation, needed_cents: int, found: Found) -> Requirement:
    needed = f"at least {format_cents(needed_cents)}"
    if found.cents is not None and found.cents >= needed_cents:
        return Requirement(key, label, citation, MET, needed, format_cents(found.cents))
    if found.text_only:
        return Requirement(
            key,
            label,
            citation,
            UNKNOWN,
            needed,
            "a limit printed as text only (check the form)",
        )
    shown = format_cents(found.cents) if found.cents is not None else "none recorded in force"
    return Requirement(key, label, citation, NOT_MET, needed, shown)


def fidelity_needed(on: datetime.date) -> tuple[int | None, str, bool]:
    """(the fidelity amount the requirement rules ask for, how it was worked
    out, whether a part of it could not be worked out). The larger of the
    fixed amount and the reserve balance plus N months of the assessments
    of every home, each only when recorded."""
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


def requirements(on: datetime.date | None = None) -> list[Requirement]:
    """Each insurance requirement the board has recorded (blank rules are
    left out), met, not met or unknown against the policies in force."""
    on = on or timezone.localdate()
    out: list[Requirement] = []
    if not any_requirement_recorded():
        return out  # no query for the policies (My items asks on every page)
    policies = in_force(on)

    gl, cite = _rule("insurance.req.gl_occurrence_cents")
    if gl:
        found = best(policies, (LineKind.GL_OCCURRENCE,), PolicyKind.GENERAL_LIABILITY)
        out.append(
            _compare(
                "insurance.req.gl_occurrence_cents",
                "General liability per occurrence",
                cite,
                int(gl),
                found,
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
        if do_min:
            out.append(
                _compare(
                    "insurance.req.d_and_o_cents",
                    "Directors and officers (D&O) insurance",
                    cite_min or cite,
                    int(do_min),
                    found,
                )
            )
        else:
            out.append(
                _presence("insurance.req.d_and_o", "Directors and officers (D&O)", cite, found)
            )

    fid_required, cite = _rule("insurance.req.fidelity")
    needed, how, missing = fidelity_needed(on)
    if fid_required == REQUIRED or needed is not None or missing:
        found = best(policies, (LineKind.FIDELITY,), PolicyKind.FIDELITY)
        cite_all = "; ".join(
            c
            for c in dict.fromkeys(
                [
                    cite,
                    _rule("insurance.req.fidelity_cents")[1],
                    _rule("insurance.req.fidelity_months")[1],
                ]
            )
            if c
        )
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
                )
            )
        else:
            out.append(_presence("insurance.req.fidelity", label, cite_all, found))

    prop, cite = _rule("insurance.req.property")
    if prop == REQUIRED:
        found = best(policies, (LineKind.PROPERTY_BLANKET,), PolicyKind.PROPERTY)
        if not found.any:
            # A property schedule may list each location as its own line.
            for p in policies:
                for x in p.coverage_lines.all():
                    if x.location and x.limit_cents:
                        found.cents = max(found.cents or 0, x.limit_cents)
                    elif x.location and x.limit_text:
                        found.text_only = True
        out.append(
            _presence("insurance.req.property", "Property insurance (common areas)", cite, found)
        )
    return out


def _presence(key, label, citation, found: Found) -> Requirement:
    if found.cents is not None:
        return Requirement(key, label, citation, MET, "required", format_cents(found.cents))
    if found.text_only:
        return Requirement(key, label, citation, MET, "required", "in force (limit as printed)")
    return Requirement(key, label, citation, NOT_MET, "required", "none recorded in force")


def gaps(on: datetime.date | None = None) -> list[Requirement]:
    return [r for r in requirements(on) if r.gap]


def any_requirement_recorded() -> bool:
    """Whether any insurance requirement has a value (a "not required"
    answer counts: the check then shows nothing for it)."""
    return any(_rule(k)[0] not in (None, "") for k in RULE_KEYS)
