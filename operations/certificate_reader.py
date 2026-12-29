"""The portal reads a vendor's new insurance certificate (D-VENDOR-CHASE, owner
2026-12-24). Off until the board turns it on (``operations.standing``).

When a vendor sends in only its general liability certificate, Gemini reads it and
``points`` compares it with what the vendor typed, the vendor's record and the board's
minimum. Every point must be clear for the portal to accept it by itself
(``vendor_onboarding.accept_certificate``); one that isn't leaves the form waiting for
the board, as before, with the points shown. A W-9 is never read: it holds a tax ID.

Nothing in the answer or the file is trusted: the values are only compared, the
points are fixed words, and no value from the file is kept.
"""

from __future__ import annotations

import datetime
import logging
import re

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core.scoping import system_access
from operations import standing
from operations import vendor_onboarding as vo
from operations.onboarding_models import (
    CertificateCheck,
    OnboardingDecision,
    OnboardingRound,
    OnboardingSubmission,
    RoundMode,
    RoundStatus,
)
from operations.standing_specs import CERTIFICATES

logger = logging.getLogger(__name__)

ITEM = "coi_gl"
ANSWERS = frozenset({"coi_gl_carrier", "coi_gl_amount_cents", "coi_gl_expires"})
SURE = 90  # a value the model is less sure of than this is unclear
SHORTEST_DAYS = 30  # cover that runs out sooner is a person's to look at
LONGEST_DAYS = 400  # a policy runs for a year, from the end of the one before
MAX_DOLLARS = 100_000_000

UNREAD = "the portal couldn't read it"
W9_WORDS = re.compile(
    r"\bform\s+w[-\u2010-\u2015]?9\b|taxpayer\s+identification|backup\s+withholding", re.IGNORECASE
)
_DASH = r"\s?[-\u2010-\u2015]\s?"  # as printed: a hyphen or a dash, perhaps with spaces
TAX_NUMBER = re.compile(
    rf"(?<![\d-])(?:\d{{3}}(?:{_DASH}|\s)\d{{2}}(?:{_DASH}|\s)\d{{4}}|\d{{2}}{_DASH}\d{{7}})(?![\d-])"
)
# Printed without the usual dashes, after words that say what it is.
NAMED_NUMBER = re.compile(
    r"\b(?:S\.?S\.?N|(?:F\.?)?E\.?I\.?N|T\.?I\.?N|(?:fed(?:eral)?|tax(?:payer)?|employer)[\s.-]*I\.?D\w*"
    r"|tax\s+n(?:o|umber)|SS(?=\s*(?:#|no\b|number))|social\s+security|employer\s+identification)\b"
    r"\D{0,30}\d(?:[\s.\u2010-\u2015-]?\d){8}(?!\d)",
    re.IGNORECASE,
)
PAGE_LETTERS = 200  # a page with fewer is a scan, perhaps with a line stamped on it


def not_ready() -> str:
    from community.rules import rule
    from core import ai

    if not vo._feature_on():
        return "Vendor onboarding is switched off (Features)."
    if not ai.private_ready():
        return (
            "Connect Google Gemini and confirm on Outside service costs that its key is "
            "on a paid plan. It is what reads the certificate."
        )
    if not rule("vendor.min_general_liability_cents"):
        return (
            "Set the least general liability cover the board requires first (Settings, "
            "Rules), so the portal has something to compare with."
        )
    return ""


def reads(rnd) -> standing.State | None:
    """The approval under which the portal reads this round's certificate, or None. A
    round a person returned stays with people: they saw what the comparison can't."""
    if rnd.mode != RoundMode.UPDATE or list(rnd.items) != [ITEM]:
        return None
    if OnboardingDecision.objects.filter(submission__round=rnd).exists():
        return None
    return standing.in_force(CERTIFICATES)


# --- The comparison -----------------------------------------------------------------------


def _value(raw, key: str) -> str:
    """The answer's value when the model is sure of it, else ""."""
    item = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("value"), str):
        return ""
    sure = item.get("confidence")
    if isinstance(sure, bool) or not isinstance(sure, int) or sure < SURE:
        return ""
    return " ".join(item["value"].split())[:200]


def _cents(text: str) -> int | None:
    match = re.fullmatch(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.00)?", text, re.ASCII)
    dollars = int(match.group(1).replace(",", "")) if match else 0
    return dollars * 100 if 0 < dollars <= MAX_DOLLARS else None


def _same(name: str, known) -> bool:
    from operations.bills import same_name

    return bool(name) and any(same_name(name, k) for k in known if k)


def points(raw, *, vendor, answers: dict, today: datetime.date) -> list[str]:
    """What isn't clear about the certificate; [] when every point is."""
    from community.rules import rule
    from operations.bill_reader import parse_date

    profile = vo.profile_of(vendor)
    names = [vendor.name] + ([profile.legal_name, profile.dba] if profile else [])
    out = []
    if _value(raw, "is_certificate").lower() != "yes":
        return ["it doesn't look like a certificate of liability insurance"]
    if not _same(_value(raw, "insured"), names):
        out.append("the business it names isn't clearly this vendor")
    if not _same(_value(raw, "holder"), [vo.association_name()]):
        out.append("it doesn't clearly name the association as its holder")
    if not _same(_value(raw, "insurer"), [answers.get("coi_gl_carrier")]):
        out.append("the insurer isn't clearly the one the vendor entered")
    typed, limit = answers.get("coi_gl_amount_cents"), _cents(_value(raw, "each_occurrence"))
    if limit is None or limit != typed:
        out.append("the limit isn't clearly the one the vendor entered")
    least = rule("vendor.min_general_liability_cents")
    if not least:
        out.append("the board has set no minimum to compare its limit with")
    elif min(x for x in (limit, typed, MAX_DOLLARS * 100) if x is not None) < least:
        out.append("its limit is lower than the board requires")
    ends, starts = parse_date(_value(raw, "ends_on")), parse_date(_value(raw, "starts_on"))
    if ends is None or ends != vo._date(answers.get("coi_gl_expires")):
        out.append("the day it runs out isn't clearly the one the vendor entered")
    before = vo.coi_expires_on(vendor)
    counted_from = max(today, before) if before else today
    if ends is not None and (
        ends < today + datetime.timedelta(days=SHORTEST_DAYS)
        or ends > counted_from + datetime.timedelta(days=LONGEST_DAYS)
        or (before is not None and ends <= before)
    ):
        out.append("the day it runs out isn't what a new certificate would show")
    covered_until = before or today  # a lapse that is over is the board's to hear of too
    if starts is None or starts > covered_until + datetime.timedelta(days=1):
        out.append("it may leave days without cover before it starts")
    return out


# --- The worker ---------------------------------------------------------------------------


def _read(submission) -> tuple[list[str], str]:
    """(the points, the model's name) for a submission's certificate."""
    from core import ai
    from documents.models import ScanResult
    from operations import vendor_crypto
    from operations.pdf_text import pdf_pages

    rnd = submission.round
    vendor = rnd.vendor
    answers = submission.answers or {}
    if {k for k, v in answers.items() if v not in (None, "", False)} - ANSWERS:
        return ["the form says more than the certificate's details"], ""
    if [f.get("kind") for f in submission.files] != [ITEM]:
        return ["the form has other documents with it"], ""
    if not vo.is_active(vendor):
        return ["the vendor isn't in use"], ""
    if vo._redirected_by(rnd):  # the form may have gone to an address of theirs
        return ["somebody changed the vendor's name, address or email lately"], ""
    vf = vo.current_files(rnd).get(ITEM)
    if vf is None or vf.pk != submission.files[0].get("id"):
        return ["the file changed since the vendor sent it"], ""
    if vo.latest_scan(vf) != ScanResult.CLEAN:
        return ["the malware check of the file isn't finished"], ""
    if not vendor_crypto.configured():
        return [UNREAD], ""
    try:
        with vf.file.open("rb") as fh:
            data = vendor_crypto.decrypt(fh.read(), vf.storage_name)
    except Exception as exc:  # the store or the key: the board looks, whatever it was
        logger.warning("operations.certificate_unopened", extra={"exc_type": type(exc).__name__})
        return [UNREAD], ""
    pages, whole = pdf_pages(data)
    if not whole:  # what the rest holds isn't known: never sent to the reading service
        return [UNREAD], ""
    text = "\n".join(pages)
    if any(p.search(text) for p in (W9_WORDS, TAX_NUMBER, NAMED_NUMBER)):
        return ["the file may also hold a W-9 or a tax number"], ""
    # What a scanned page shows isn't known: it may be a W-9 (#735).
    if not pages or any(len("".join(p.split())) < PAGE_LETTERS for p in pages):
        return ["the file is a scan, or has a scanned page, so the portal doesn't read it"], ""
    try:
        raw = ai.read_certificate(data)
    except ai.AIError:
        return [UNREAD], ""
    found = points(raw, vendor=vendor, answers=answers, today=timezone.localdate())
    return found, ai.current_model()


def _conflicted(rnd, approval) -> bool:
    """D65: nobody's own vendor is accepted on their word: not of whoever stands behind
    the automation, nor of whoever asked for the certificate."""
    from operations.models import Invoice
    from operations.services import own_interest

    bills = Invoice(vendor=rnd.vendor)
    return any(own_interest(u, bills) for u in {*approval.people, rnd.created_by})


def process(submission_id: int) -> str:
    """Read one submission and accept it, or hand it to the board; what it did."""
    with system_access("vendor certificate"):
        submission = (
            OnboardingSubmission.objects.select_related("round__vendor")
            .filter(pk=submission_id)
            .first()
        )
        if submission is None or submission.round.status != RoundStatus.SUBMITTED:
            return "gone"
        if unclear(submission):  # read before, but the email may not have gone
            return _tell(submission)
        if CertificateCheck.objects.filter(submission=submission).exists():
            return "done"
        approval = reads(submission.round)
        if approval is None:  # turned off since: the board decides, as always
            vo._tell_board_submitted(submission.round, submission)
            return "off"
        found, model = _read(submission)
        if _conflicted(submission.round, approval):
            found.append("a board member behind this has a conflict of interest with the vendor")
        try:
            with transaction.atomic():
                CertificateCheck.objects.create(
                    submission=submission, points=found, model_name=model[:64]
                )
                record_event(
                    "vendor.certificate_read",
                    actor=None,
                    target=submission.round.vendor,
                    metadata={"submission_id": submission.pk, "unclear": len(found)},
                )
                if not found:
                    vo.accept_certificate(submission, approval.approval)
        except IntegrityError:
            return "done"  # another worker read it
        except vo.OnboardingError:
            found = ["the vendor's form or details changed while the portal read it"]
        if found:
            return _tell(submission)
        return "accepted"


def _tell(submission) -> str:
    """Tell the board the form waits, unless somebody dealt with it meanwhile."""
    rnd = OnboardingRound.objects.select_related("vendor").get(pk=submission.round_id)
    if rnd.status != RoundStatus.SUBMITTED or vo.latest_submission(rnd) != submission:
        return "gone"
    vo._tell_board_submitted(rnd, submission)
    return "unclear"


# --- What people see ----------------------------------------------------------------------


def unclear(submission) -> list[str]:
    """What the portal wasn't sure of, for whoever reviews the form."""
    if submission is None:
        return []
    row = CertificateCheck.objects.filter(submission=submission).first()
    return list(row.points) if row else []


def recent() -> list[tuple]:
    """What it did lately, for the page of automations."""
    rows = list(
        CertificateCheck.objects.select_related("submission__round__vendor").order_by("-pk")[:6]
    )
    accepted = set(
        OnboardingDecision.objects.filter(
            submission__in=[r.submission_id for r in rows], standing__isnull=False
        ).values_list("submission_id", flat=True)
    )
    return [
        (
            r.checked_at,
            f"{r.submission.round.vendor.name}: "
            + (
                "certificate accepted"
                if r.submission_id in accepted
                else "certificate left for the board"
            ),
            reverse("vendor_onboarding_review", args=[r.submission.round_id]),
        )
        for r in rows
    ]
