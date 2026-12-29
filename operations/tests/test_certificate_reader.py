"""The portal accepts a vendor's clear insurance certificate by itself (D-VENDOR-CHASE):
every point must match, an unclear one waits for the board, a W-9 is never read. The
reading service is faked. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, GoverningRule
from community.tests.factories import make_member
from core import ai
from core.append_only import AppendOnlyError
from documents.models import ScanResult
from operations import certificate_reader as reader
from operations import standing
from operations import vendor_onboarding as vo
from operations.models import RoundStatus, Vendor, VendorProfile
from operations.onboarding_models import CertificateCheck, OnboardingDecision, VendorConflict
from operations.standing_specs import CERTIFICATES
from operations.tests.standing_helpers import turn_on
from operations.tests.vendor_helpers import enable, fill_and_submit

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
ENDS = TODAY + datetime.timedelta(days=370)
OLD = TODAY + datetime.timedelta(days=10)
TYPED = {
    "coi_gl_carrier": "Demo Mutual",
    "coi_gl_amount_cents": 100_000_000,
    "coi_gl_expires": ENDS.isoformat(),
}


CERTIFICATE = "Certificate of liability insurance, issued as a matter of information only. " * 5


def pdf_of(*pages: str) -> bytes:
    """A real PDF with these pages; "" is a page without text, as a scan's is."""
    import io
    import textwrap

    from pypdf import PdfReader, PdfWriter

    from core import pdf as house

    writer, out = PdfWriter(), io.BytesIO()
    for text in pages:
        if text:
            lines = [
                f"BT /F1 10 Tf 72 {700 - 14 * n} Td ({house.escape(line)}) Tj ET"
                for n, line in enumerate(textwrap.wrap(text, 80))
            ]
            writer.append(PdfReader(io.BytesIO(house.render_pages([lines]))))
        else:
            writer.add_blank_page(width=612, height=792)
    writer.write(out)
    return out.getvalue()


def answer(**changes) -> dict:
    values = {
        "is_certificate": "yes",
        "insured": "Pond Pros (demo)",
        "holder": "Example Farms HOA",
        "insurer": "Demo Mutual",
        "each_occurrence": "1,000,000",
        "starts_on": OLD.isoformat(),
        "ends_on": ENDS.isoformat(),
    } | changes
    return {k: {"value": v, "confidence": 98} for k, v in values.items()}


@pytest.fixture
def w(settings, monkeypatch):
    enable(settings)
    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.save()
    out = {"b1": make_member(board=True), "b2": make_member(board=True), "read": []}
    community.set_rule(
        key="vendor.min_general_liability_cents", value="100000000", citation="R-1", actor=out["b1"]
    )
    out["raw"] = answer()

    def read(data):
        out["read"].append(data)
        if isinstance(out["raw"], Exception):
            raise out["raw"]
        return out["raw"]

    monkeypatch.setattr(ai, "read_certificate", read)
    monkeypatch.setattr(ai, "private_ready", lambda: True)
    monkeypatch.setattr(vo, "latest_scan", lambda f: ScanResult.CLEAN)
    out["vendor"] = Vendor.objects.create(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        insurance_expires_on=OLD,
        w9_on_file=True,
    )
    return out


def on(w):
    return turn_on(CERTIFICATES, by=w["b1"], second=w["b2"])


def submitted(w, items=("coi_gl",), answers=None, pages=(CERTIFICATE,)):
    """The vendor sent the form in; only this update's answers, as its page saves them."""
    rnd = vo.request_update(w["vendor"], items=list(items), actor=w["b1"])
    if set(items) == {"coi_gl"}:
        vo.save_answers(rnd, dict(TYPED, **(answers or {})))
        from operations.tests.vendor_helpers import pdf

        rnd.refresh_from_db()
        vo.upload_file(rnd, "coi_gl", pdf("coi.pdf", pdf_of(*pages)))
        rnd.refresh_from_db()
        return rnd, vo.submit(rnd)
    return rnd, fill_and_submit(rnd, answers)


def process(sub):
    """The worker's step, with the emails that follow it."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        return reader.process(sub.pk)


def expires(w):
    return VendorProfile.objects.get(vendor=w["vendor"]).coi_expires_on


# --- Clear ------------------------------------------------------------------------------


def test_a_clear_certificate_updates_the_date_by_itself(w):
    approval = on(w)
    rnd, sub = submitted(w)
    mail.outbox.clear()
    assert process(sub) == "accepted"
    rnd.refresh_from_db()
    w["vendor"].refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    assert expires(w) == ENDS == w["vendor"].insurance_expires_on
    decision = OnboardingDecision.objects.get(submission=sub)
    assert decision.decided_by is None and decision.standing == approval
    assert not [m for m in mail.outbox if "for your review" in m.subject]
    event = AuditEvent.objects.get(action="vendor.onboarding_decided")
    assert event.metadata["standing_id"] == approval.pk and event.actor_id is None
    assert reader.recent()[0][1] == "Pond Pros (demo): certificate accepted"
    assert process(sub) == "gone"  # once


def test_the_review_page_says_the_portal_accepted_it(w, client):
    on(w)
    rnd, sub = submitted(w)
    process(sub)
    client.force_login(w["b1"])
    page = client.get(reverse("vendor_onboarding_review", args=[rnd.pk])).content.decode()
    assert "the portal, as the board allowed" in page


# --- Unclear: the board -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "typed", "point"),
    [
        ({"is_certificate": "no"}, {}, "doesn't look like"),
        ({"insured": "Somebody Else LLC"}, {}, "isn't clearly this vendor"),
        ({"holder": "Lakeview HOA"}, {}, "its holder"),
        ({"holder": ""}, {}, "its holder"),
        ({"insurer": "Other Mutual"}, {}, "insurer"),
        ({"each_occurrence": "2,000,000"}, {}, "limit isn't clearly"),
        (
            {"each_occurrence": "500,000"},
            {"coi_gl_amount_cents": 50_000_000},
            "lower than the board requires",
        ),
        ({"ends_on": ""}, {}, "runs out isn't clearly"),
        ({"ends_on": (ENDS - datetime.timedelta(days=1)).isoformat()}, {}, "runs out isn't clear"),
        ({"starts_on": (OLD + datetime.timedelta(days=5)).isoformat()}, {}, "without cover"),
        ({"starts_on": ""}, {}, "without cover"),
    ],
)
def test_an_unclear_one_waits_for_the_board_with_the_reason(w, client, changes, typed, point):
    on(w)
    w["raw"] = answer(**changes)
    rnd, sub = submitted(w, answers=typed)
    mail.outbox.clear()
    assert process(sub) == "unclear"
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED and expires(w) == OLD
    assert not sub.decisions.exists()
    assert any(point in p for p in reader.unclear(sub))
    assert [m for m in mail.outbox if "for your review" in m.subject]  # told now
    client.force_login(w["b1"])
    page = client.get(reverse("vendor_onboarding_review", args=[rnd.pk])).content.decode()
    assert point.replace("'", "&#x27;") in page


@pytest.mark.parametrize("days", [20, 500])
def test_an_odd_end_date_waits_even_when_both_agree(w, days):
    on(w)
    odd = (TODAY + datetime.timedelta(days=days)).isoformat()
    w["raw"] = answer(ends_on=odd)
    _rnd, sub = submitted(w, answers={"coi_gl_expires": odd})
    assert process(sub) == "unclear"


def test_a_value_the_reader_is_unsure_of_is_unclear(w):
    on(w)
    w["raw"]["ends_on"]["confidence"] = 60
    _rnd, sub = submitted(w)
    assert process(sub) == "unclear"


@pytest.mark.parametrize("raw", [{}, [], {"is_certificate": "yes"}, None, ai.AIError("busy")])
def test_a_broken_answer_is_unclear_never_accepted(w, raw):
    on(w)
    w["raw"] = raw
    _rnd, sub = submitted(w)
    assert process(sub) == "unclear"
    assert expires(w) == OLD


def test_an_unchecked_file_waits(w, monkeypatch):
    on(w)
    _rnd, sub = submitted(w)
    monkeypatch.setattr(vo, "latest_scan", lambda f: ScanResult.UNSCANNED)
    assert process(sub) == "unclear" and not w["read"]


def test_no_minimum_set_means_nothing_is_accepted(w):
    GoverningRule.objects.filter(key="vendor.min_general_liability_cents").update(value="0")
    on(w)
    _rnd, sub = submitted(w)
    assert "least general liability cover" in reader.not_ready()
    assert process(sub) == "unclear"


# --- What it never does -----------------------------------------------------------------


def test_off_the_board_decides_as_before(w):
    with TestCase.captureOnCommitCallbacks(execute=True):
        rnd, sub = submitted(w)
    assert reader.reads(rnd) is None and mail.outbox
    assert process(sub) == "off" and not w["read"]


def test_turned_off_while_it_waited(w):
    approval = on(w)
    rnd, sub = submitted(w)
    standing.stop(approval.pk, actor=w["b2"])
    mail.outbox.clear()
    assert process(sub) == "off"
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED and mail.outbox and not w["read"]


def test_turned_off_while_it_read(w, monkeypatch):
    approval = on(w)
    rnd, sub = submitted(w)

    def read(_data):
        standing.stop(approval.pk, actor=w["b2"])
        return answer()

    monkeypatch.setattr(ai, "read_certificate", read)
    assert process(sub) == "unclear"
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED and expires(w) == OLD


def test_a_w9_is_never_read(w):
    on(w)
    Vendor.objects.filter(pk=w["vendor"].pk).update(w9_on_file=False)
    rnd, _sub = submitted(w, items=("w9", "coi_gl"))
    assert reader.reads(rnd) is None and not w["read"]


def test_a_decision_needs_a_person_or_the_boards_approval(w):
    from django.db import IntegrityError, transaction

    _rnd, sub = submitted(w)
    with pytest.raises(IntegrityError), transaction.atomic():
        OnboardingDecision.objects.create(submission=sub, decision="approve")


def test_the_record_is_append_only_and_keeps_nothing_from_the_file(w):
    on(w)
    w["raw"] = answer(insured="Secret Name LLC")
    _rnd, sub = submitted(w)
    process(sub)
    row = CertificateCheck.objects.get()
    assert "Secret" not in str(row.points)
    assert not AuditEvent.objects.filter(metadata__icontains="Secret").exists()
    with pytest.raises(AppendOnlyError):
        row.delete()


def test_the_service_gets_only_a_pdf_and_only_on_a_paid_key(monkeypatch):
    monkeypatch.undo()
    with pytest.raises(ai.AIError):
        ai.read_certificate(b"%PDF-1.4 demo")  # no key is set in the tests
    monkeypatch.setattr(ai, "only_on_a_paid_key", lambda: None)
    with pytest.raises(ai.AIError, match="PDF"):
        ai.read_certificate(b"GIF89a")


# --- After the first review ---------------------------------------------------------------


def test_one_the_board_sent_back_stays_with_the_board(w):
    on(w)
    w["raw"] = answer(insurer="Someone Else")
    rnd, sub = submitted(w)
    process(sub)
    vo.return_to_vendor(rnd, reason="It does not cover ponds.", actor=w["b1"])
    w["raw"] = answer()
    rnd.refresh_from_db()
    again = vo.submit(rnd)
    assert process(again) == "off"
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED and expires(w) == OLD


def test_a_file_that_cant_be_opened_goes_to_the_board(w, monkeypatch):
    from operations import vendor_crypto

    on(w)
    _rnd, sub = submitted(w)

    def broken(*args):
        raise RuntimeError("no key")

    monkeypatch.setattr(vendor_crypto, "decrypt", broken)
    mail.outbox.clear()
    assert process(sub) == "unclear"
    assert reader.unclear(sub) == [reader.UNREAD] and mail.outbox
    mail.outbox.clear()
    assert process(sub) == "unclear" and mail.outbox  # tried again: the email may not have gone


def test_nobody_is_told_of_a_form_decided_while_it_was_read(w, monkeypatch):
    on(w)
    rnd, sub = submitted(w)

    def meanwhile(data):
        vo.cancel_round(rnd, actor=w["b1"])
        return answer(insurer="Someone Else")

    monkeypatch.setattr(ai, "read_certificate", meanwhile)
    mail.outbox.clear()
    assert process(sub) == "gone" and not mail.outbox


def test_a_lapse_that_is_over_waits_for_the_board(w):
    """The vendor went without cover, also when the new certificate starts today."""
    ended = TODAY - datetime.timedelta(days=40)
    Vendor.objects.filter(pk=w["vendor"].pk).update(insurance_expires_on=ended)
    w["vendor"].refresh_from_db()
    found = reader.points(
        answer(starts_on=TODAY.isoformat()), vendor=w["vendor"], answers=TYPED, today=TODAY
    )
    assert found == ["it may leave days without cover before it starts"]


def test_a_renewal_sent_months_early_is_a_normal_term(w):
    """The board may have vendors asked long before the old certificate ends."""
    old, new = TODAY + datetime.timedelta(days=90), TODAY + datetime.timedelta(days=455)
    Vendor.objects.filter(pk=w["vendor"].pk).update(insurance_expires_on=old)
    w["vendor"].refresh_from_db()
    raw = answer(starts_on=old.isoformat(), ends_on=new.isoformat())
    typed = dict(TYPED, coi_gl_expires=new.isoformat())
    assert reader.points(raw, vendor=w["vendor"], answers=typed, today=TODAY) == []


def test_the_reader_sends_with_the_key_it_checked(monkeypatch):
    sent = {}
    monkeypatch.setattr(ai, "only_on_a_paid_key", lambda: "checked-key")
    monkeypatch.setattr(ai, "_generate_json", lambda *a, **k: sent.update(k) or {})
    ai.read_certificate(b"%PDF-1.7 demo")
    assert sent["key"] == "checked-key"


def test_a_vendor_of_whoever_turned_it_on_waits_for_the_board(w):
    """D65: nobody's own vendor is accepted under their approval."""
    on(w)
    _rnd, sub = submitted(w)
    VendorConflict.objects.create(
        vendor=w["vendor"], person=w["b2"].person, recorded_by=make_member(board=True)
    )
    assert process(sub) == "unclear"
    assert "conflict of interest" in reader.unclear(sub)[0] and expires(w) == OLD


@pytest.mark.parametrize(
    "words",
    [
        "Form W-9 (Rev. March 2024)",
        "Request for Taxpayer Identification",
        "EIN 00-1234567",
        "SSN 000 00 0000",
        "Employer identification number 000000000",
        "TIN: 00 0000000",
    ],
)
def test_a_file_that_shows_a_w9_is_never_sent_to_be_read(w, words):
    on(w)
    _rnd, sub = submitted(w, pages=(CERTIFICATE, words + ". " + CERTIFICATE))
    process(sub)
    assert w["read"] == []
    assert "may also hold a W-9" in str(CertificateCheck.objects.get(submission=sub).points)


def test_a_w9_is_known_by_any_hyphen():
    """The font of the test files above has no other hyphen."""
    assert all(reader.W9_WORDS.search(f"Form W{h}9") for h in ("", "-", "\u2011", "\u2013"))


@pytest.mark.parametrize(
    "words",
    [
        "Federal Tax I.D. No.",
        "E.I.N.",
        "Federal ID",
        "tax-ID",
        "FEIN",
        "Employer ID",
        "TaxID",
        "SS#",
    ],
)
def test_a_tax_number_is_known_however_its_name_is_written(words):
    assert reader.NAMED_NUMBER.search(f"{words} 000000000")


@pytest.mark.parametrize(
    "pages",
    [("",), (CERTIFICATE, ""), ("Faxed 12/01/2026 page 1 of 1",)],
    ids=["a scan", "a scan behind it", "a scan with a stamp"],
)
def test_a_scanned_page_is_never_sent_to_be_read(w, pages):
    """What it shows isn't known: it may be a W-9 with its tax number (#735)."""
    on(w)
    _rnd, sub = submitted(w, pages=pages)
    assert process(sub) == "unclear"
    assert w["read"] == [] and expires(w) == OLD
    assert "scanned page" in reader.unclear(sub)[0]


def test_a_file_not_read_to_its_end_waits_unread(w, monkeypatch):
    from operations import pdf_text

    on(w)
    _rnd, sub = submitted(w)
    monkeypatch.setattr(pdf_text, "pdf_pages", lambda data: ([CERTIFICATE], False))
    process(sub)
    assert w["read"] == []


@pytest.mark.parametrize("by_the_portal", [True, False])
def test_an_answer_to_a_redirected_request_waits_for_the_board(w, by_the_portal):
    from operations import services
    from operations.onboarding_models import OnboardingRound

    on(w)
    rnd, sub = submitted(w)
    if by_the_portal:
        OnboardingRound.objects.filter(pk=rnd.pk).update(created_by=None)
    services.save_vendor(
        vendor=w["vendor"], name=w["vendor"].name, email="other@example.test", actor=w["b1"]
    )
    process(sub)
    assert w["read"] == []
    assert "changed the vendor's name" in str(CertificateCheck.objects.get(submission=sub).points)


def test_an_address_changed_while_it_is_read_waits_for_the_board(w, monkeypatch):
    """Before the reading nothing was changed yet; the acceptance looks again (#735)."""
    from operations import services

    on(w)
    _rnd, sub = submitted(w)
    clear = ai.read_certificate

    def changed_meanwhile(data):
        services.save_vendor(
            vendor=w["vendor"], name=w["vendor"].name, email="other@example.test", actor=w["b1"]
        )
        return clear(data)

    monkeypatch.setattr(ai, "read_certificate", changed_meanwhile)
    assert process(sub) == "unclear" and expires(w) == OLD


def test_the_board_is_told_when_the_reading_cannot_be_queued(w, monkeypatch):
    from operations.tasks import read_vendor_certificate

    def refused(**kwargs):
        raise RuntimeError("the queue is down")

    on(w)
    monkeypatch.setattr(read_vendor_certificate, "defer", refused)
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        rnd, _sub = submitted(w)
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED
    assert [m for m in mail.outbox if "for your review" in m.subject]
