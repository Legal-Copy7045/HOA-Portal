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
TEXT_LIMITS = {"carrier": 200, "policy_number": 60, "named_insured": 200, "agent": 200}
KINDS = ("general_liability", "d_and_o", "fidelity", "property", "umbrella", "other")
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

MESSAGES = {
    DeclarationsState.AI_OFF: (
        "The declarations page is attached. AI reading is off (no AI key on Keys and "
        "connections): enter the details by hand."
    ),
    DeclarationsState.NOT_SCANNED: (
        "The declarations page is attached but has not passed its malware scan, so it was not "
        "read: enter the details by hand."
    ),
}
READ_FAILED = "The declarations page is attached but could not be read: enter the details by hand."


def ai_ready() -> bool:
    from core import ai

    return bool(ai.api_key())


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


def parse_cents(value) -> int | None:
    """Exact cents from a strictly formatted amount; None for anything else
    (words, ranges, negatives, floats, more than two decimals)."""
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
    return cents if 0 < cents <= MAX_CENTS else None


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
    cents = parse_cents(value)
    if cents and sure:
        out["premium_cents"] = cents
    elif value:
        unclear.append("premium_cents")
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
            cents = parse_cents(item.get(key))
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
    out["unclear"] = sorted(set(unclear))
    return out


def found_fields(proposal: dict) -> list[str]:
    """The names (never the values) of what the proposal holds."""
    names = [k for k in (*TEXT_LIMITS, "starts_on", "ends_on", "premium_cents") if k in proposal]
    if proposal.get("coverages"):
        names.append("coverages")
    if proposal.get("additional_interests"):
        names.append("additional_interests")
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


def upload(uploaded, *, actor, request=None, reader=None) -> DeclarationsReading:
    """Keep the page and, when its scan is clean and AI is on, read it.
    Raises ``documents.services.DocumentError`` when the file is refused
    (nothing is kept then). ``reader``: tests pass a fake in place of
    ``core.ai.read_declarations``."""
    require(actor, "renewals.record")
    from core import ai
    from documents.attachments import attach

    with transaction.atomic():
        reading = DeclarationsReading.objects.create(
            state=DeclarationsState.NOT_SCANNED, created_by=actor
        )
        att = attach(reading, uploaded, actor=actor, label=LABEL, allowed=ALLOWED, request=request)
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
    fields = ",".join(found_fields(proposal))[:300]
    DeclarationsReading.objects.filter(pk=reading.pk).update(
        state=state, proposal=proposal, fields_found=fields, model_name=model, message=message
    )
    reading.refresh_from_db()
    record_event(
        "renewals.declarations_read",
        actor=actor,
        request=request,
        target=reading,
        metadata={"state": state, "fields": fields, "model": model},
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


def prefill(reading: DeclarationsReading, *, kind: str | None = None, coverage=None) -> dict:
    """What the form shows from a reading: ``initial`` (typed values),
    ``filled`` (fields from the page), ``missing`` (fields the page did not
    give clearly: blank with a note), ``others`` (the page's other coverages,
    each recorded as its own policy) and ``notes_lines``. ``kind``: the
    policy type when it is fixed (a renewal or a correction)."""
    p = reading.proposal if reading.state == DeclarationsState.READ else {}
    coverages = p.get("coverages") or []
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
    if "premium_cents" not in initial and "premium_cents" in p and len(coverages) <= 1:
        initial["premium_cents"] = p["premium_cents"]
    notes_lines = []
    if p.get("named_insured"):
        notes_lines.append(f"Named insured: {p['named_insured']}")
    if p.get("agent"):
        notes_lines.append(f"Agent or broker: {p['agent']}")
    if p.get("additional_interests"):
        notes_lines.append(
            "Additional insureds or mortgagees: " + "; ".join(p["additional_interests"])
        )
    filled = set(initial)
    fixed = {"kind"} if kind else set()
    missing = (
        {f for f in FORM_FIELDS if f not in filled and f not in fixed}
        if reading.state == DeclarationsState.READ
        else set()
    )
    from documents.models import PolicyKind

    others = [
        {"index": i, "label": PolicyKind(c["kind"]).label, "coverage_cents": c["coverage_cents"]}
        for i, c in enumerate(coverages)
        if i != chosen
    ]
    return {
        "initial": initial,
        "filled": filled,
        "missing": missing,
        "others": others,
        "notes_lines": notes_lines,
        "kind_not_found": bool(kind and coverages and chosen is None),
    }
