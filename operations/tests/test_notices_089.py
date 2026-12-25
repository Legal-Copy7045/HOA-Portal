"""0.89.0 gaps from the 0.88.0 hand-offs: an expense claim paid by check
emails its claimant (as a transfer does), and a vendor hears its onboarding
was approved, at the address its link went to. Dates are frozen."""

import datetime
import logging

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents.tests.helpers import pdf as receipt_pdf
from governance import services as governance
from operations import reimbursements as rb
from operations import vendor_checks as vc
from operations import vendor_onboarding as vo
from operations.models import ExpenseCategory
from operations.tests.vendor_helpers import enable, fill_and_submit, pdf

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


# --- 1. An expense claim paid by check ----------------------------------------------------------


@pytest.fixture
def claims():
    category = ExpenseCategory.objects.create(code="5410", name="Supplies (089)")
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    member = make_member(email="claimant089@example.com", lots=[LotFactory()])
    other = make_member(lots=[LotFactory()])
    committee = governance.create_committee(name="Grounds 089", actor=board)
    with system_access("t"):
        person = Person.objects.get(user=member)
    governance.appoint_committee_member(committee, person=person, actor=board)
    claim = rb.submit(
        amount_cents=4250,
        spent_on=timezone.localdate() - datetime.timedelta(days=3),
        payee="Hardware store",
        category=category,
        description="Paint for the pavilion",
        files=[receipt_pdf("receipt.pdf")],
        actor=member,
    )
    rb.approve(claim, actor=board2)
    return {
        "claim": claim,
        "invoice": rb.state(claim)["invoice"],
        "board": board,
        "manager": manager,
        "member": member,
        "other": other,
    }


def _paid_mail():
    return [m for m in mail.outbox if "Reimbursement paid" in m.subject]


def test_a_claim_paid_by_check_emails_the_claimant_with_the_number(
    claims, django_capture_on_commit_callbacks, caplog
):
    mail.outbox = []
    with caplog.at_level(logging.INFO), django_capture_on_commit_callbacks(execute=True):
        (check,) = vc.issue(
            [claims["invoice"].pk],
            first_number="5101",
            issued_on=timezone.localdate(),
            actor=claims["manager"],
        )
    (message,) = _paid_mail()
    assert message.to == ["claimant089@example.com"]
    assert "was paid by check #5101" in message.body and "$42.50" in message.body
    assert f"/reimbursements/{claims['claim'].pk}/" in message.body
    for words in ("routing", "account number", "bank"):
        assert words not in message.body.lower()
    # Audit and logs carry no personal data.
    event = AuditEvent.objects.filter(action="vendor_check.issued").latest("id")
    assert "claimant089" not in str(event.metadata)
    assert "claimant089" not in caplog.text
    assert check.number == "5101"


def test_after_a_partial_payment_the_email_states_the_checks_amount(
    claims, django_capture_on_commit_callbacks
):
    """Security review B-12: the check pays what was left; the email says that
    amount, never the claim's total as paid by this check."""
    from operations import services as ops

    ops.record_payment(
        claims["invoice"],
        paid_on=timezone.localdate(),
        method="ach",
        amount_cents=1000,
        reference="PART-1",
        note="Part of the claim (test)",
        actor=claims["manager"],
        from_claim=True,
    )
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        (check,) = vc.issue(
            [claims["invoice"].pk],
            first_number="5150",
            issued_on=timezone.localdate(),
            actor=claims["manager"],
        )
    assert check.amount_cents == 3250
    (message,) = _paid_mail()
    assert "check #5150 for $32.50" in message.body
    assert "of $42.50" in message.body  # the claim, named as the claim


def test_a_refused_check_emails_nobody(claims, django_capture_on_commit_callbacks):
    mail.outbox = []
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises((PermissionDenied, vc.VendorCheckError)),
    ):
        vc.issue(
            [claims["invoice"].pk],
            first_number="5102",
            issued_on=timezone.localdate(),
            actor=claims["other"],
        )
    assert _paid_mail() == []


def test_a_claim_paid_by_transfer_still_says_paid_without_a_number(
    django_capture_on_commit_callbacks,
):
    from types import SimpleNamespace

    claimant = make_member(email="transfer089@example.com")
    claim = SimpleNamespace(
        pk=77, amount_cents=500, claimant_id=claimant.person.pk, request_id=None
    )
    with django_capture_on_commit_callbacks(execute=True):
        rb.tell_claimant(claim, "paid")
    (message,) = mail.outbox
    assert "was paid." in message.body and "check #" not in message.body


def test_the_emailed_link_opens_only_for_the_claimant(claims, client):
    url = reverse("reimbursement_detail", args=[claims["claim"].pk])
    client.force_login(claims["member"])
    assert client.get(url).status_code == 200
    client.force_login(claims["other"])
    assert client.get(url).status_code == 404


# --- 2. The vendor hears it is active ------------------------------------------------------------


@pytest.fixture
def vendors(settings):
    enable(settings)
    return {
        "manager": make_member(roles=[Role.MANAGER]),
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
    }


def _invite(w):
    vendor = vo.invite_vendor(
        name="Creek Pond Care (demo)",
        email="ponds089@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=w["manager"],
    )
    return vendor, vendor.onboarding_rounds.get()


def _vendor_mail():
    return [m for m in mail.outbox if m.subject.startswith("Vendor form approved")]


def _approve_all(w, rnd, captured):
    """Board members approve until the round is approved (the rule's count);
    the vendor is emailed only by the approval that activates it."""
    from operations.models import RoundStatus

    for key in ("b1", "b2"):
        rnd.refresh_from_db()
        if rnd.status != RoundStatus.SUBMITTED:
            break
        before = len(_vendor_mail())
        with captured(execute=True):
            vo.approve(rnd, actor=w[key])
        rnd.refresh_from_db()
        if rnd.status == RoundStatus.SUBMITTED:
            assert len(_vendor_mail()) == before  # not active yet: no email
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED


def test_the_vendor_is_emailed_once_it_is_active(
    vendors, django_capture_on_commit_callbacks, caplog
):
    _vendor, rnd = _invite(vendors)
    fill_and_submit(rnd)
    mail.outbox = []
    with caplog.at_level(logging.INFO):
        _approve_all(vendors, rnd, django_capture_on_commit_callbacks)
    (message,) = _vendor_mail()
    assert message.to == ["ponds089@example.test"]
    assert "Creek Pond Care (demo)" in message.body and "active vendor" in message.body
    # Nothing about tax or bank details, no portal link (vendors have no login).
    for words in ("TIN", "0001", "/finance/", "http"):
        assert words not in message.body
    # The contact email typed on the form is not where it goes.
    assert all("pat@example.test" not in m.to for m in mail.outbox)
    event = AuditEvent.objects.filter(action="vendor.onboarding_activated").latest("id")
    assert "ponds089" not in str(event.metadata)
    assert "ponds089" not in caplog.text


def test_an_approved_update_says_the_documents_were_approved(
    vendors, django_capture_on_commit_callbacks
):
    vendor, rnd = _invite(vendors)
    fill_and_submit(rnd)
    _approve_all(vendors, rnd, django_capture_on_commit_callbacks)
    upd = vo.request_update(vendor, items=["coi_gl"], actor=vendors["manager"])
    vo.save_answers(
        upd,
        {
            "coi_gl_carrier": "New Mutual",
            "coi_gl_amount_cents": 200000000,
            "coi_gl_expires": "2031-05-01",
        },
    )
    vo.upload_file(upd, "coi_gl", pdf("coi.pdf"))
    vo.submit(upd)
    mail.outbox = []
    _approve_all(vendors, upd, django_capture_on_commit_callbacks)
    (message,) = _vendor_mail()
    assert "approved the updated documents" in message.body


def test_a_refused_approval_emails_no_vendor(vendors, django_capture_on_commit_callbacks):
    _vendor, rnd = _invite(vendors)
    fill_and_submit(rnd)
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        for who in ("manager", "owner"):
            with pytest.raises(PermissionDenied):
                vo.approve(rnd, actor=vendors[who])
    assert _vendor_mail() == []


def test_the_review_page_is_closed_to_owners(vendors, client):
    _vendor, rnd = _invite(vendors)
    client.force_login(vendors["owner"])
    assert client.get(reverse("vendor_onboarding_review", args=[rnd.pk])).status_code in (
        403,
        404,
    )
