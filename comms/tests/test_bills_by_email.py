"""Bills that arrive by email and go on by themselves (D-BILL-AUTO): only from a sender
the portal knows, only while the board has it on; the rest stay in the Inbox."""
# ruff: noqa: F811 (the Inbox pages' own fixtures are imported)

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from comms import inbox, inbox_documents
from comms.models import InboxAuth, InboxState
from comms.tests.test_inbox_documents import (  # noqa: F401
    BILL,
    VENDOR_EMAIL,
    Reader,
    ai_on,
    bill_mail,
    bills_topic,
    vendor,
)
from comms.tests.test_inbox_ui import inbox_on, mail, world  # noqa: F401
from community.tests.factories import make_member
from core import ai
from documents.add_document import outcome
from documents.models import AddedDocument
from operations import bills, standing
from operations.models import BillReading, ExpenseCategory, Invoice, InvoiceApproval
from operations.tests.test_bills import ADDRESS, DAY, answer, bill_pdf

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def on(world, bills_topic, vendor, monkeypatch):
    monkeypatch.setattr(ai, "read_bill", lambda data, content_type: answer())
    vendor.address = ADDRESS
    vendor.save()
    row = standing.propose("bills_enter", limits={"over_percent": 25}, actor=world["board"])
    second = make_member(board=True)
    standing.approve(row.pk, actor=second)
    before = Invoice.objects.create(
        vendor=vendor,
        number="PL-150",
        invoice_date=DAY - datetime.timedelta(days=40),
        amount_cents=120_000,
        category=ExpenseCategory.objects.create(code="5200", name="Landscaping"),
        state="approved",
        entered_by=world["manager"],
    )
    InvoiceApproval.objects.create(
        invoice=before, approver=second, decision="approve", amount_cents=120_000
    )
    return bills_topic


def receive(topic, sender, **kw):
    email, _ = bill_mail(topic, file=bill_pdf(), sender=sender, auth=InboxAuth.CHECKED, **kw)
    inbox_documents.read_new(reader=Reader(BILL))
    return email


def test_a_bill_from_the_vendor_becomes_an_invoice_to_approve(on, world, client):
    email = receive(on, VENDOR_EMAIL)
    reading = BillReading.objects.get()
    assert reading.created_by is None and reading.email_id == email.pk
    invoice = reading.invoice
    assert invoice.state == "pending_approval" and invoice.entered_by is None
    copy = AddedDocument.objects.get()
    assert copy.created_by is None and outcome(copy) == "saved" and not copy.file
    assert inbox.current_state(email) == InboxState.FILED
    client.force_login(world["board"])
    assert client.get(f"/finance/invoices/{invoice.pk}/").status_code == 200
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 200
    # A second run finds nothing left to do.
    inbox_documents.read_new(reader=Reader(BILL))
    assert Invoice.objects.count() == 2


def test_one_a_member_sent_on_is_theirs_so_another_approves_it(on, world):
    receive(on, world["board"].email)
    invoice = BillReading.objects.get().invoice
    assert invoice.entered_by == world["board"] and invoice.state == "pending_approval"


def test_one_a_member_sent_on_stays_theirs_when_another_opens_it(world, bills_topic, vendor):
    email, _ = bill_mail(
        bills_topic, file=bill_pdf(), sender=world["board"].email, auth=InboxAuth.CHECKED
    )
    reading = bills.upload(bill_pdf(), actor=world["manager"], email_id=email.pk)
    assert reading.created_by == world["board"] and reading.email_sent_on


def test_one_to_question_waits_on_invoices_with_the_reason(on, monkeypatch):
    monkeypatch.setattr(ai, "read_bill", lambda data, kind: answer(bank_details="yes"))
    email = receive(on, VENDOR_EMAIL)
    reading = BillReading.objects.get()
    assert reading.invoice is None and "bank or payment app" in reading.held
    assert inbox.current_state(email) == InboxState.INBOX  # opened, not saved yet


@pytest.mark.parametrize("why", ["stranger", "unchecked", "warned", "off", "other_topic"])
def test_the_rest_stay_in_the_inbox(on, monkeypatch, why):
    sender, auth = VENDOR_EMAIL, InboxAuth.CHECKED
    if why == "stranger":
        sender = "someone@else.example"
    elif why == "unchecked":
        auth = InboxAuth.NOT_CHECKED
    elif why == "warned":
        monkeypatch.setattr(
            "comms.inbox_phishing.warnings_for", lambda emails: {e.pk: ["Odd."] for e in emails}
        )
    elif why == "off":
        monkeypatch.setattr(standing, "in_force", lambda *a: None)
    else:
        type(on).objects.filter(pk=on.pk).update(kind="")
        on.refresh_from_db()
    email, _ = bill_mail(on, file=bill_pdf(), sender=sender, auth=auth)
    inbox_documents.read_new(reader=Reader(BILL))
    assert not BillReading.objects.exists() and not AddedDocument.objects.exists()
    assert inbox.current_state(email) == InboxState.INBOX


def test_one_a_person_has_open_is_left_to_them(on, world, monkeypatch):
    from operations import bill_auto

    email, file = bill_mail(on, file=bill_pdf(), sender=VENDOR_EMAIL, auth=InboxAuth.CHECKED)
    inbox_documents.use(email, str(file.pk), actor=world["board"], place="")
    assert bill_auto.take_from_email(email, file) is None
    assert AddedDocument.objects.count() == 1


def test_one_cut_off_part_way_goes_back_to_the_inbox(on, monkeypatch):
    from django.utils import timezone

    from documents import add_document
    from operations import bills

    def broken(*args, **kwargs):
        raise RuntimeError("stopped")

    monkeypatch.setattr(bills, "upload", broken)
    email = receive(on, VENDOR_EMAIL)
    assert AddedDocument.objects.get().state == "removed"
    assert inbox.current_state(email) == InboxState.INBOX
    late = timezone.now() - datetime.timedelta(days=1)
    AddedDocument.objects.update(state="handing", handed_at=late, finished_at=None)
    assert [outcome(c) for c in add_document.copies_of(email.pk)] == ["free"]
