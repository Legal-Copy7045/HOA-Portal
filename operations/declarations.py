"""Read an insurance declarations page to fill in a policy (D199).

The owner's request: "Record a policy should allow for upload of a
declarations page and use AI to populate the insurance details."

1. ``upload``: the person who may record a policy (``renewals.record``,
   board or manager) uploads the page (PDF, PNG or JPEG). It goes through the
   normal upload checks and the malware scan and is kept privately as an
   ``Attachment`` of a ``DeclarationsReading``.
2. Only when that scan is clean and the AI connection (the Gemini key on
   Keys and connections) is on is the file sent, with a fixed instruction
   and nothing else (``core.ai.read_declarations``). Otherwise, or when the
   reading fails, the file stays attached and the form stays manual, with
   one line saying why. There is no retry loop.
3. ``clean``: the answer is data only. Known keys, strict dates, integer
   cents from strictly formatted amounts, short single-line names; anything
   else, and any value the model was not sure of, is dropped (shown blank
   with a note).
4. ``prefill``: the form's initial values and which fields came from the
   page. Nothing is saved until the person saves the form; the first policy
   saved files the page in the document library (``mark_filed``).

Logs and audit carry ids, the names of the fields found and the model name,
never a value from the page.
"""

from __future__ import annotations

import datetime
import logging
import re
from decimal import Decimal, InvalidOperation

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import can, require
from core.text import single_line
from operations.declarations_models import DeclarationsReading, DeclarationsState

log = logging.getLogger(__name__)

LABEL = "Declarations page"
ALLOWED = {"pdf", "png", "jpg", "jpeg"}
CONFIDENT = 70  # a value the model is less sure of than this is left blank
MAX_CENTS = 100_000_000_000  # $1,000,000,000: no association policy is larger
MAX_COVERAGES = 8
MAX_INTERESTS = 5
TEXT_LIMITS = {
    "carrier": 200,
    "policy_number": 60,
    "named_insured": 200,
    "agent": 200,
    # D205
    "insurer_group": 200,
    "named_insured_care_of": 200,
    "additional_insureds_text": 300,
    "waiver_of_subrogation_text": 300,
    "coverage_reduced_note": 500,
}
KINDS = ("general_liability", "d_and_o", "fidelity", "property", "umbrella", "other")
# D205: policy-level codes, each from its list only.
POLICY_TYPES = ("package", *KINDS)
CODES = {
    "policy_type": POLICY_TYPES,
    "new_or_renewal": ("new", "renewal"),
    "billing": ("insurer", "agency"),
    "terrorism": ("included", "excluded"),
    "audit_type": ("none", "annual", "semi_annual", "quarterly", "monthly", "other"),
}
YES_NO = (
    "additional_insureds",
    "waiver_of_subrogation",
    "coverage_reduced",
    # 68 Pa.C.S. § 5312(d)(1)-(4): filled only where the page shows them.
    "owners_insured",
    "waiver_against_owners",
    "owner_acts_no_void",
    "association_primary",
)
# Checked with the same patterns as a person's typing (documents.insurance).
PATTERNS = ("agency_phone", "agency_code", "am_best_rating")
LINE_KINDS = (
    "gl_occurrence",
    "gl_aggregate",
    "gl_products",
    "gl_personal",
    "gl_premises",
    "gl_medical",
    "do_claim",
    "do_aggregate",
    "fidelity",
    "property_blanket",
    "wind_hail",
    "other",
)
BASES = ("occurrence", "aggregate", "item", "premises", "person", "claim")
VALUATIONS = ("rc", "acv", "agreed")
MAX_PARTS = 12
MAX_LINES = 40
MAX_MORTGAGEES = 5
MAX_FORMS = 40
_PERCENT = re.compile(r"(\d{1,3})\s?%?")
# The form fields a reading can fill, in the form's order.
FORM_FIELDS = (
    "kind",
    "carrier",
    "policy_number",
    "coverage_cents",
    "aggregate_cents",
    "deductible_cents",
    "premium_cents",
    "starts_on",
    "ends_on",
)
# D205: the details a reading can fill. Marked when not on the page, but
# never blanked (on a next term they carry over from the earlier one).
DETAIL_FORM_FIELDS = (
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

MESSAGES = {
    DeclarationsState.AI_OFF: (
        "The declarations page is attached. AI reading is off (no AI key, or not confirmed as "
        "a paid one): enter the details by hand."
    ),
    DeclarationsState.NOT_SCANNED: (
        "The declarations page is attached but has not passed its malware scan, so it was not "
        "read: enter the details by hand."
    ),
}
READ_FAILED = "The declarations page is attached but could not be read: enter the details by hand."


def ai_ready() -> bool:
    from core import ai

    return ai.papers_ready()


# --- Validating the model's answer --------------------------------------------------------

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# "$1,000,000", "1000000", "1,000,000.00", "$ 2,500.5" is refused (two decimals or none).
_MONEY = re.compile(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d{1,12})(\.\d{2})?")


def parse_date(value) -> datetime.date | None:
    if not isinstance(value, str) or not _DATE.fullmatch(value.strip()):
        return None
    try:
        day = datetime.date.fromisoformat(value.strip())
    except ValueError:
        return None
    return day if 1990 <= day.year <= 2100 else None


def parse_cents(value, *, zero: bool = False) -> int | None:
    """Exact cents from a strictly formatted amount; None for anything else
    (words, ranges, negatives, floats, more than two decimals). ``zero``: a
    printed $0 counts too (a deductible or a premium, never a limit)."""
    if not isinstance(value, str) or len(value) > 24:
        return None
    match = _MONEY.fullmatch(value.strip())
    if match is None:
        return None
    try:
        amount = Decimal(match.group(1).replace(",", "") + (match.group(2) or ""))
    except InvalidOperation:
        return None
    cents = int(amount * 100)
    return cents if (0 if zero else 1) <= cents <= MAX_CENTS else None


LOCATED_KINDS = frozenset({"property_blanket", "wind_hail"})


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = single_line(value)
    return text if 0 < len(text) <= limit else ""


def _confidence(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(value, 100))


def _scalar(raw: dict, key: str):
    """(value, sure) of one ``{value, confidence}`` item; anything else is empty."""
    item = raw.get(key)
    if not isinstance(item, dict):
        return "", False
    return item.get("value"), _confidence(item.get("confidence")) >= CONFIDENT


def clean(raw) -> dict:
    """The proposal kept from the model's answer: only what passes every
    check. ``unclear`` names the values the page seemed to have but that
    were unsure or did not pass."""
    out: dict = {"coverages": [], "additional_interests": [], "unclear": []}
    if not isinstance(raw, dict):
        return out
    unclear = out["unclear"]
    for key, limit in TEXT_LIMITS.items():
        value, sure = _scalar(raw, key)
        text = _text(value, limit)
        if text and sure:
            out[key] = text
        elif value:
            unclear.append(key)
    for key in ("starts_on", "ends_on"):
        value, sure = _scalar(raw, key)
        day = parse_date(value)
        if day and sure:
            out[key] = day.isoformat()
        elif value:
            unclear.append(key)
    if "starts_on" in out and "ends_on" in out and out["ends_on"] <= out["starts_on"]:
        del out["starts_on"], out["ends_on"]
        unclear += ["starts_on", "ends_on"]
    value, sure = _scalar(raw, "premium")
    cents = parse_cents(value, zero=True)
    if cents is not None and sure:
        out["premium_cents"] = cents
    elif value:
        unclear.append("premium_cents")
    _clean_policy_level(raw, out, unclear)
    _clean_parts(raw, out, unclear)
    _clean_lines(raw, out, unclear)
    coverages = raw.get("coverages")
    for item in coverages[: MAX_COVERAGES * 2] if isinstance(coverages, list) else []:
        if len(out["coverages"]) >= MAX_COVERAGES:
            break
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            continue
        if _confidence(item.get("confidence")) < CONFIDENT:
            unclear.append("coverage_cents")
            continue
        limit = parse_cents(item.get("limit"))
        if limit is None:
            unclear.append("coverage_cents")
            continue
        coverage = {"kind": item["kind"], "coverage_cents": limit}
        for key, name in (
            ("aggregate", "aggregate_cents"),
            ("deductible", "deductible_cents"),
            ("premium", "premium_cents"),
        ):
            cents = parse_cents(item.get(key), zero=key != "aggregate")
            if cents is not None:
                coverage[name] = cents
            elif item.get(key):
                unclear.append(name)
        out["coverages"].append(coverage)
    interests = raw.get("additional_interests")
    for value in interests[: MAX_INTERESTS * 2] if isinstance(interests, list) else []:
        text = _text(value, 200)
        if text and len(out["additional_interests"]) < MAX_INTERESTS:
            out["additional_interests"].append(text)
    for key, most, limit in (
        ("mortgagees", MAX_MORTGAGEES, 200),
        ("forms_endorsements", MAX_FORMS, 120),
    ):
        items = raw.get(key)
        kept = []
        for value in items[: most * 2] if isinstance(items, list) else []:
            text = _text(value, limit)
            if text and len(kept) < most:
                kept.append(text)
        if kept:
            out[key] = kept
    out["unclear"] = sorted(set(unclear))
    return out


def _clean_policy_level(raw: dict, out: dict, unclear: list) -> None:
    """D205: the policy-level codes, yes/no answers, patterned values and
    the issued date; anything else is dropped (and named as unclear)."""
    from documents.insurance import AGENCY_CODE, AM_BEST, PHONE

    for key, allowed in CODES.items():
        value, sure = _scalar(raw, key)
        code = value.strip().lower() if isinstance(value, str) else ""
        if code in allowed and sure:
            out[key] = code
        elif value:
            unclear.append(key)
    for key in YES_NO:
        value, sure = _scalar(raw, key)
        answer = value.strip().lower() if isinstance(value, str) else ""
        if answer in ("yes", "no") and sure:
            out[key] = answer == "yes"
        elif value:
            unclear.append(key)
    for key, pattern, limit in (
        ("agency_phone", PHONE, 30),
        ("agency_code", AGENCY_CODE, 40),
        ("am_best_rating", AM_BEST, 12),
    ):
        value, sure = _scalar(raw, key)
        text = _text(value, limit)
        if text and sure and pattern.fullmatch(text):
            out[key] = text
        elif value:
            unclear.append(key)
    value, sure = _scalar(raw, "issued_on")
    day = parse_date(value)
    if day and sure:
        out["issued_on"] = day.isoformat()
    elif value:
        unclear.append("issued_on")


def _clean_parts(raw: dict, out: dict, unclear: list) -> None:
    items = raw.get("parts")
    kept = []
    for item in items[: MAX_PARTS * 2] if isinstance(items, list) else []:
        if len(kept) >= MAX_PARTS or not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 120)
        if not name or _confidence(item.get("confidence")) < CONFIDENT:
            unclear.append("parts")
            continue
        part = {"name": name}
        cents = parse_cents(item.get("premium"), zero=True)
        if cents is not None:
            part["premium_cents"] = cents
        elif item.get("premium"):
            unclear.append("parts")
        kept.append(part)
    if kept:
        out["parts"] = kept


def _percent(value) -> int | None:
    if not isinstance(value, str):
        return None
    match = _PERCENT.fullmatch(value.strip())
    if match is None:
        return None
    number = int(match.group(1))
    return number if number <= 100 else None


def _clean_lines(raw: dict, out: dict, unclear: list) -> None:
    """Each coverage line: a known kind (else Other), a single-line name, a
    limit in strict cents or short printed words (never both), codes from
    their lists, strict dates and a percent from 0 to 100. A named kind is
    kept once."""
    items = raw.get("lines")
    kept, seen = [], set()
    for item in items[: MAX_LINES * 2] if isinstance(items, list) else []:
        if len(kept) >= MAX_LINES or not isinstance(item, dict):
            continue
        if _confidence(item.get("confidence")) < CONFIDENT:
            unclear.append("lines")
            continue
        kind = item.get("kind") if item.get("kind") in LINE_KINDS else "other"
        if kind != "other" and kind in seen:
            unclear.append("lines")
            continue
        name = _text(item.get("name"), 120)
        if not name and kind == "other":
            unclear.append("lines")
            continue
        line: dict = {"kind": kind, "name": name}
        limit = parse_cents(item.get("limit"))
        words = _text(item.get("limit_text"), 40)
        if limit is not None:
            line["limit_cents"] = limit
        elif words:
            line["limit_text"] = words
        elif item.get("limit") or item.get("limit_text"):
            unclear.append("lines")
        for key, name_out in (("deductible", "deductible_cents"), ("premium", "premium_cents")):
            cents = parse_cents(item.get(key), zero=True)
            if cents is not None:
                line[name_out] = cents
            elif item.get(key):
                unclear.append("lines")
        if item.get("basis") in BASES:
            line["limit_basis"] = item["basis"]
        if item.get("valuation") in VALUATIONS:
            line["valuation"] = item["valuation"]
            if item["valuation"] == "agreed":
                day = parse_date(item.get("agreed_expires_on"))
                if day:
                    line["agreed_value_expires_on"] = day.isoformat()
        co = _percent(item.get("coinsurance"))
        if co is not None:
            line["coinsurance_percent"] = co
        elif item.get("coinsurance"):
            unclear.append("lines")
        part = _text(item.get("part"), 120)
        if part:
            line["part"] = part
        # A property's location only (E-5 of the 0.91.0 review): never on a
        # liability, D&O, fidelity or other line, where an address could be a
        # person's.
        location = _text(item.get("location"), 300)
        if location and kind in LOCATED_KINDS:
            line["location"] = location
        if len(line) <= 2:  # a name and nothing else: nothing to check against the page
            continue
        if kind != "other":
            seen.add(kind)
        kept.append(line)
    if kept:
        out["lines"] = kept


def _names(names: list[str], limit: int) -> str:
    """The names, comma-separated, within ``limit`` characters: cut at a
    name, with "+N" for those left out (D205: many more fields)."""
    out = ""
    for i, name in enumerate(names):
        candidate = f"{out},{name}" if out else name
        rest = len(names) - i - 1
        if len(candidate) + (len(f",+{rest}") if rest else 0) > limit:
            left = len(names) - i
            return (f"{out},+{left}" if out else f"+{left}")[:limit]
        out = candidate
    return out


def found_fields(proposal: dict) -> list[str]:
    """The names (never the values) of what the proposal holds."""
    names = [
        k
        for k in (
            *TEXT_LIMITS,
            *CODES,
            *YES_NO,
            *PATTERNS,
            "starts_on",
            "ends_on",
            "issued_on",
            "premium_cents",
        )
        if k in proposal
    ]
    for key in ("coverages", "additional_interests", "parts", "lines", "mortgagees"):
        if proposal.get(key):
            names.append(key)
    if proposal.get("forms_endorsements"):
        names.append("forms_endorsements")
    return names


# --- Upload and reading -------------------------------------------------------------------


def attachment(reading: DeclarationsReading):
    from documents.attachments import attachments_for

    return attachments_for(reading).filter(label=LABEL).order_by("id").first()


def _scan_clean(att) -> bool:
    """Strictly clean: an unscanned file (no scanner configured) or a scanner
    error is never sent to the AI."""
    from documents.attachments import current_scan
    from documents.models import ScanResult

    return att is not None and current_scan(att) == ScanResult.CLEAN


def upload(uploaded, *, actor, request=None, reader=None, made=None) -> DeclarationsReading:
    """Keep the page and, when its scan is clean and AI is on, read it.
    Raises ``documents.services.DocumentError`` when the file is refused
    (nothing is kept then). ``reader``: tests pass a fake in place of
    ``core.ai.read_declarations``. ``made``: told of the reading in the
    transaction that keeps it."""
    require(actor, "renewals.record")
    from core import ai
    from documents.attachments import attach

    with transaction.atomic():
        reading = DeclarationsReading.objects.create(
            state=DeclarationsState.NOT_SCANNED, created_by=actor
        )
        att = attach(reading, uploaded, actor=actor, label=LABEL, allowed=ALLOWED, request=request)
        if made is not None:
            made(reading)
    proposal: dict = {}
    model = ""
    if not _scan_clean(att):
        state, message = DeclarationsState.NOT_SCANNED, MESSAGES[DeclarationsState.NOT_SCANNED]
    elif not ai_ready():
        state, message = DeclarationsState.AI_OFF, MESSAGES[DeclarationsState.AI_OFF]
    else:
        model = ai.current_model()
        try:
            with att.file.open("rb") as handle:
                data = handle.read(ai.MAX_BYTES + 1)
            raw = (reader or ai.read_declarations)(data, att.content_type)
        except ai.AIError as exc:
            state = DeclarationsState.FAILED
            message = f"{READ_FAILED} ({single_line(str(exc))[:80]})"[:200]
        except OSError:
            state, message = DeclarationsState.FAILED, READ_FAILED
        else:
            proposal = clean(raw)
            state, message = DeclarationsState.READ, ""
    names = found_fields(proposal)
    fields = _names(names, 300)
    audit_fields = _names(names, 200)
    DeclarationsReading.objects.filter(pk=reading.pk).update(
        state=state, proposal=proposal, fields_found=fields, model_name=model, message=message
    )
    reading.refresh_from_db()
    record_event(
        "renewals.declarations_read",
        actor=actor,
        request=request,
        target=reading,
        metadata={"state": state, "fields": audit_fields, "model": model},
    )
    log.info(
        "declarations page uploaded",
        extra={"reading": reading.pk, "state": state, "fields": fields, "model": model},
    )
    return reading


def for_user(pk, user) -> DeclarationsReading | None:
    """The reading, only for the person who uploaded it while they may still
    record policies; None (a 404) for anyone else."""
    if not can(user, "renewals.record"):
        return None
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return None
    return DeclarationsReading.objects.filter(pk=pk, created_by=user).first()


def form_url(reading: DeclarationsReading) -> str:
    """Record a policy, filled in from this page."""
    from django.urls import reverse

    url = f"{reverse('renewal_policy_new')}?reading={reading.pk}"
    return f"{url}&renews={reading.renews_id}" if reading.renews_id else url


def file_for_policy(reading: DeclarationsReading):
    """The page as an upload for the library (checked and scanned again
    there), or None when it is not available."""
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    att = attachment(reading)
    if att is None or not scan_allows_download(current_scan(att)):
        return None
    try:
        with att.file.open("rb") as handle:
            data = handle.read()
    except OSError:
        return None
    return SimpleUploadedFile(att.original_filename, data, content_type=att.content_type)


def mark_filed(reading: DeclarationsReading, document) -> None:
    if document is not None and reading.document_id is None:
        DeclarationsReading.objects.filter(pk=reading.pk, document__isnull=True).update(
            document=document
        )
        reading.document = document


def mark_saved(reading: DeclarationsReading | None, *, actor, request=None) -> None:
    """A policy was saved from the reading, with its page or another file: the
    email it came in, if any, is told once."""
    if reading is None:
        return
    first = DeclarationsReading.objects.filter(pk=reading.pk, saved_at__isnull=True)
    if first.update(saved_at=timezone.now()):
        from documents.add_document import record_saved

        reading.refresh_from_db()
        record_saved(reading, actor=actor, request=request)


def prefill(reading: DeclarationsReading, *, kind: str | None = None, coverage=None) -> dict:
    """What the form shows from a reading: ``initial`` (typed values),
    ``filled`` (fields from the page), ``missing`` (fields the page did not
    give clearly: blank with a note), ``others`` (the page's other coverages,
    each recorded as its own policy), ``notes_lines`` and, D205,
    ``coverage_rows`` (the page's coverage parts and lines for the coverage
    form, or None) and ``detail_missing`` (details the page did not give:
    marked, never blanked). ``kind``: the policy type when it is fixed (a
    renewal or a correction)."""
    p = reading.proposal if reading.state == DeclarationsState.READ else {}
    coverages = p.get("coverages") or []
    # A form whose type is fixed to one coverage keeps that coverage's figures.
    package = p.get("policy_type") == "package" and kind in (None, "", "package")
    chosen = None
    if kind:
        chosen = next((i for i, c in enumerate(coverages) if c["kind"] == kind), None)
    elif coverages:
        try:
            chosen = int(coverage) if coverage not in (None, "") else 0
        except (TypeError, ValueError):
            chosen = 0
        if not 0 <= chosen < len(coverages):
            chosen = 0
    initial: dict = {}
    for key in ("carrier", "policy_number"):
        if key in p:
            initial[key] = p[key]
    for key in ("starts_on", "ends_on"):
        if key in p:
            initial[key] = datetime.date.fromisoformat(p[key])
    if chosen is not None:
        cov = coverages[chosen]
        if not kind:
            initial["kind"] = cov["kind"]
        for key in ("coverage_cents", "aggregate_cents", "deductible_cents", "premium_cents"):
            if key in cov:
                initial[key] = cov[key]
    if not kind and p.get("policy_type") in POLICY_TYPES and (package or chosen is None):
        initial["kind"] = p["policy_type"]
    if package:
        # One policy with every coverage part: the main limit is general
        # liability's each occurrence when the page has it; the premium is
        # the total.
        occurrence = next(
            (
                x
                for x in p.get("lines") or []
                if x["kind"] == "gl_occurrence" and "limit_cents" in x
            ),
            None,
        )
        if occurrence is not None:
            initial["coverage_cents"] = occurrence["limit_cents"]
        initial.pop("premium_cents", None)
    if (
        "premium_cents" not in initial
        and "premium_cents" in p
        and (package or (len(coverages) <= 1 and p.get("policy_type") != "package"))
    ):
        initial["premium_cents"] = p["premium_cents"]
    # D205: the policy-level details.
    for key, field in (
        ("insurer_group", "insurer_group"),
        ("named_insured", "named_insured"),
        ("named_insured_care_of", "named_insured_care_of"),
        ("agent", "agency_name"),
        ("agency_phone", "agency_phone"),
        ("agency_code", "agency_code"),
        ("billing", "billing"),
        ("terrorism", "terrorism"),
        ("additional_insureds", "additional_insureds"),
        ("additional_insureds_text", "additional_insureds_text"),
        ("waiver_of_subrogation", "waiver_of_subrogation"),
        ("waiver_of_subrogation_text", "waiver_of_subrogation_text"),
        ("coverage_reduced", "coverage_reduced"),
        ("coverage_reduced_note", "coverage_reduced_note"),
        ("owners_insured", "owners_insured"),
        ("waiver_against_owners", "waiver_against_owners"),
        ("owner_acts_no_void", "owner_acts_no_void"),
        ("association_primary", "association_primary"),
        ("audit_type", "audit_type"),
        ("am_best_rating", "am_best_rating"),
        ("new_or_renewal", "term_kind"),
    ):
        if key in p:
            initial[field] = p[key]
    if "issued_on" in p:
        initial["issued_on"] = datetime.date.fromisoformat(p["issued_on"])
    for key in ("mortgagees", "forms_endorsements"):
        if p.get(key):
            initial[key] = "\n".join(p[key])
    notes_lines = []
    if p.get("additional_interests"):
        # A reading from before D205 (0.90.0): the names were not sorted into
        # additional insureds and mortgagees.
        notes_lines.append(
            "Additional insureds or mortgagees: " + "; ".join(p["additional_interests"])
        )
    filled = set(initial)
    fixed = {"kind"} if kind else set()
    read = reading.state == DeclarationsState.READ
    missing = {f for f in FORM_FIELDS if f not in filled and f not in fixed} if read else set()
    detail_missing = {f for f in DETAIL_FORM_FIELDS if f not in filled} if read else set()
    coverage_rows = None
    # The package's own parts and lines never fill a form for one coverage.
    if (package or p.get("policy_type") != "package") and (p.get("parts") or p.get("lines")):
        coverage_rows = (
            [
                {"name": x["name"], "premium_cents": x.get("premium_cents")}
                for x in p.get("parts") or []
            ],
            [
                {
                    "kind": x["kind"],
                    "name": x.get("name", ""),
                    "part": x.get("part", ""),
                    "limit_cents": x.get("limit_cents"),
                    "limit_text": x.get("limit_text", ""),
                    "limit_basis": x.get("limit_basis", ""),
                    "deductible_cents": x.get("deductible_cents"),
                    "coinsurance_percent": x.get("coinsurance_percent"),
                    "premium_cents": x.get("premium_cents"),
                    "valuation": x.get("valuation", ""),
                    "agreed_value_expires_on": (
                        datetime.date.fromisoformat(x["agreed_value_expires_on"])
                        if x.get("agreed_value_expires_on")
                        else None
                    ),
                    "location": x.get("location", ""),
                }
                for x in p.get("lines") or []
            ],
        )
    from documents.models import PolicyKind

    others = (
        []
        if package
        else [
            {
                "index": i,
                "label": PolicyKind(c["kind"]).label,
                "coverage_cents": c["coverage_cents"],
            }
            for i, c in enumerate(coverages)
            if i != chosen
        ]
    )
    return {
        "initial": initial,
        "filled": filled,
        "missing": missing,
        "detail_missing": detail_missing,
        "others": others,
        "notes_lines": notes_lines,
        "coverage_rows": coverage_rows,
        "kind_not_found": bool(kind and coverages and chosen is None and not package),
    }
