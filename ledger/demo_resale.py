"""Make a fictional community ready to issue a resale certificate (0.89.0, D192).

Issue is refused until every § 5407(a) answer is given, a policy is in force,
the Declaration, Bylaws and Rules and Regulations are listed and the reserve
figure is known (``ledger.resale.issue_problems``). The demo seed, the
simulation and tests that issue a certificate call ``ready`` first: it fills
in only what is missing, with fictional answers cited "(demo)", through the
same services a board member uses. Never on a real community: it is called
only from demo and test code.
"""

from __future__ import annotations

import datetime

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from community.models import CommunityProfile
from core.scoping import system_access

ANSWERS = {
    "resale.cert.voting": "neither",
    "resale.cert.master": "no",
    "resale.cert.timeshare": "none",
    "resale.cert.merger": "not_retained",
    "resale.cert.officer_authority": "Bylaws Article V, Section 3 (demo)",
    "resale.cert.management_agreement_date": "2025-01-15",
}

# The answers given on each certificate (D-NEEDS), for a demo or test request.
CERT_ANSWERS = {
    "other_fees": "None",
    "reserve_designations": "None",
    "judgments": "None",
    "area_gov_answer": "none_known",
    "hazardous_answer": "none_known",
    "termination_answer": "none",
}


def ready(board, obj=None, *, preparer=None) -> None:
    """Fill in what a certificate needs and is still missing. ``board``: a
    board member (rules, documents); ``obj`` and ``preparer``: also answer
    item 11 for that request's home ("None known")."""
    from community.rules import rule
    from community.services import set_rule

    for key, value in ANSWERS.items():
        if rule(key) in (None, ""):
            set_rule(key=key, value=value, citation="Declaration §1.1 (demo)", actor=board)
    profile = CommunityProfile.get()
    from ledger import resale

    # C-8: items 1 and 12 need an answer; "None" is one.
    blank = [f for f, _n, _w in resale.EXPLICIT_ITEMS if not (getattr(profile, f) or "").strip()]
    for field_name in blank:
        setattr(profile, field_name, "None")
    if blank:
        profile.save(update_fields=blank)
    if not profile.remit_to.strip():  # the payoff page's mailing address (D-PAYOFF)
        profile.remit_to = "Oak Creek Farms (demo)\nPO Box 1\nExampletown, PA 00000"
        profile.save(update_fields=["remit_to"])

    if not resale._reserve_known():
        profile.resale_reserves_cents = 2_500_000
        profile.save(update_fields=["resale_reserves_cents"])
    _insurance(board)
    _documents(board)
    if obj is not None and (not obj.unit_conditions_answer or not resale.answered(obj)):
        from ledger import services

        services.save_disclosures(
            obj,
            obj.other_disclosures,
            actor=preparer or board,
            unit_answer=obj.unit_conditions_answer or "none_known",
            unit_text=obj.unit_conditions,
            # D-NEEDS: the certificate's own answers (items 3, 5, 8, 11, 14).
            answers=None if resale.answered(obj) else CERT_ANSWERS,
        )
        obj.refresh_from_db()


def _insurance(board) -> None:
    from documents.renewal_models import InsurancePolicy, PolicyKind
    from ledger import resale

    today = timezone.localdate()
    if resale.current_insurance(today):
        return
    with system_access("demo: resale insurance"):
        InsurancePolicy.objects.create(
            kind=PolicyKind.GENERAL_LIABILITY,
            carrier="Example Mutual Insurance (demo)",
            coverage_cents=100_000_000,
            aggregate_cents=200_000_000,
            starts_on=today - datetime.timedelta(days=90),
            ends_on=today + datetime.timedelta(days=275),
            recorded_by=board,
        )


def _documents(board) -> None:
    from community import docread
    from community.demo import governing
    from core import pdf

    listed = docread.sources().single
    for kind, paras, name in (
        ("declaration", governing.DECLARATION, "declaration-covenants.pdf"),
        ("bylaws", governing.BYLAWS, "bylaws.pdf"),
        ("rules", governing.RULES, "rules-and-regulations.pdf"),
    ):
        if listed.get(kind) is None:
            docread.upload(
                kind,
                SimpleUploadedFile(name, pdf.render(paras), content_type="application/pdf"),
                title=paras[0][1],
                actor=board,
            )
    for kind, doc in docread.sources().single.items():
        if doc is not None and (not doc.amended_through or not doc.recording_reference):
            _governing_details(doc, kind, board)


def _governing_details(doc, kind, board) -> None:
    from documents import services as documents

    documents.set_governing_details(
        doc,
        amended_through=doc.amended_through or datetime.date(2024, 6, 1),
        recording_reference=doc.recording_reference
        or f"Recorder of Deeds, Instrument No. 2005-{100 + len(kind):06d} (demo)",
        actor=board,
    )
