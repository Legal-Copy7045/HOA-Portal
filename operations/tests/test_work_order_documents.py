"""The work order PDF in two modes (0.60, owner 2026-12-02): a request for
quote while no estimate is approved, the authorized work order (the approved
estimate is the spending authorization, D150) once one is; the vendor,
association, contract, insurance and W-9 lines; the quote file sent with the
authorization; the sender's checks; the send's mode and estimate recorded.
Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from operations import services, spending
from operations import work_order_send as wos
from operations.demo_files import SAMPLE_PDF, sample_pdf
from operations.models import Contract, ExpenseCategory, WorkOrderSend

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    b1 = make_member(board=True)
    b2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    profile = CommunityProfile.get()
    profile.letter_contact = "board@oakcreek.example, 555-0199"
    profile.save()
    vendor = services.save_vendor(
        name="Example Fence Co (demo)",
        contact_name="Sam Example",
        email="jobs@fence.example",
        phone="(215) 555-0123",
        address="1 Example Road\nExampletown, PA 00000",
        actor=b1,
    )
    req = services.submit_request(
        lot=lot,
        request_type="maintenance",
        subject="Broken fence rail",
        description="Two rails down along the path.\n\nGate latch sticks.",
        actor=owner,
    )
    wo = services.request_to_work_order(req, actor=b1)
    services.set_work_order_vendor(wo, vendor, actor=b1)
    return {
        "lot": lot, "owner": owner, "b1": b1, "b2": b2, "manager": manager,
        "vendor": vendor, "wo": wo,
    }  # fmt: skip


def _estimate(w, cents=125000, note="Q-2041", approve=True, name="fence-quote.pdf"):
    estimate = spending.record_estimate(
        w["wo"], amount_cents=cents, quote=sample_pdf(name), note=note, actor=w["manager"]
    )
    if approve:
        spending.approve_estimate(estimate, actor=w["b2"])
    return estimate


def _text(w, **kw):
    return pdf_text(wos.work_order_pdf(w["wo"], **kw))


def _audit(action):
    with system_access("test"):
        return list(AuditEvent.objects.filter(action=action))


# --- Request for quote -----------------------------------------------------------------


def test_no_approved_estimate_is_a_request_for_quote(w):
    text = _text(w)
    assert "Request for quote" in text and "Work order \x97 authorized" not in text
    assert f"WO-{w['wo'].pk}" in text and "Broken fence rail" in text
    assert "Please send a written quote to board@oakcreek.example, 555-0199" in text
    assert "Do not start work until you receive an authorized work order." in text
    assert "Authorized amount" not in text and "$" not in text
    # The header, the vendor and the association.
    assert f"Issued {timezone.localdate():%B} " in text and "Priority Normal" in text
    assert "To: Example Fence Co (demo)" in text and "Attn: Sam Example" in text
    assert "1 Example Road" in text and "555-0123" in text and "jobs@fence.example" in text
    assert "Questions and scheduling: board@oakcreek.example" in text
    assert w["lot"].label in text
    assert "Contact the association to arrange access." in text
    # Both description paragraphs, and no invoicing terms before an authorization.
    assert "Two rails down along the path." in text and "Gate latch sticks." in text
    assert "Invoicing" not in text


def test_a_pending_estimate_does_not_authorize(w):
    _estimate(w, approve=False)
    plan = wos.send_plan(w["wo"])
    assert plan.mode == wos.RFQ and plan.pending is not None and plan.quote is None
    text = _text(w)
    assert "Request for quote" in text and "Authorized amount" not in text
    assert "$1,250.00" not in text
    assert "the board is reviewing it" in text
    # The pending quote file is never sent with a request for quote.
    assert "fence-quote.pdf" not in text


# --- The authorized work order (the D150 bug fix: the amount appears) -------------------


def test_approved_estimate_makes_the_authorized_work_order(w):
    estimate = _estimate(w)
    text = _text(w)
    assert "Work order \x97 authorized" in text and "Request for quote" not in text
    assert "Authorized amount: $1,250.00 (not to exceed)" in text
    received = f"{timezone.localdate(estimate.created_at):%B} "
    assert f"per your quote received {received}" in text and "your reference: Q-2041" in text
    assert "Approved by the board on" in text
    assert "Please contact us before doing any work that would cost more than $1,250.00" in text
    assert "may not be paid" in text
    # The download carries no file: it says the quote goes with the email.
    assert "Your quote: fence-quote.pdf (sent with the emailed copy)" in text
    assert "attached to the email" not in text
    assert f"Put WO-{w['wo'].pk} on your invoice" in text and "One invoice per work order" in text
    assert "When the work is done" in text and "photos" in text
    # Approver names are never printed.
    assert w["b2"].person.display_name not in text
    assert w["manager"].person.display_name not in text


def test_the_old_spending_fields_bug_is_gone(w):
    # Before 0.60 the PDF read fields WorkOrder never had, so no amount showed.
    assert not hasattr(w["wo"], "estimate_cents") and not hasattr(w["wo"], "not_to_exceed_cents")
    _estimate(w, cents=99900)
    assert "$999.00" in _text(w)


def test_newer_pending_quote_keeps_the_approved_authorization(w):
    _estimate(w, cents=100000)
    _estimate(w, cents=180000, note="", approve=False, name="revised.pdf")
    plan = wos.send_plan(w["wo"])
    assert plan.authorized and plan.estimate.amount_cents == 100000
    assert plan.pending.amount_cents == 180000
    text = _text(w)
    assert "$1,000.00 (not to exceed)" in text and "$1,800.00" not in text
    keys = {c["key"] for c in wos.send_checks(w["wo"])}
    assert "estimate_pending" in keys


def test_a_revised_quote_after_a_send_says_what_it_replaces(w):
    _estimate(w, cents=100000)
    first = wos.send_to_vendor(w["wo"], actor=w["b1"])
    assert "Revised" not in _text(w)  # the same estimate again: not a revision
    _estimate(w, cents=140000, note="Q-2041 rev B", name="revised.pdf")
    text = _text(w)
    day = timezone.localdate(first.sent_at)
    assert f"Revised \x97 replaces WO-{w['wo'].pk} dated {day:%B} {day.day}, {day.year}." in text
    assert "$1,400.00 (not to exceed)" in text and "Your quote: revised.pdf" in text
    second = wos.send_to_vendor(w["wo"], actor=w["b1"])
    assert "Revised work order" in mail.outbox[-1].subject
    event = max(_audit("work_order.sent_to_vendor"), key=lambda e: e.pk)
    assert event.metadata["replaces_send_id"] == first.pk
    assert second.estimate.amount_cents == 140000


# --- Paperwork: contract, insurance, W-9 ------------------------------------------------


def test_insurance_and_w9_lines_and_no_contract_line(w):
    today = timezone.localdate()
    text = _text(w)
    assert "Please send a current certificate of insurance before starting work." in text
    assert "Please send a W-9 with your first invoice." in text
    assert "Contract on file" not in text
    cat = ExpenseCategory.objects.create(code="5250", name="Fences (demo)")
    Contract.objects.create(
        vendor=w["vendor"], title="Fence upkeep (demo)", category=cat, schedule="annual",
        amount_cap_cents=50000, starts_on=today - datetime.timedelta(days=30),
        ends_on=today + datetime.timedelta(days=300), citation="Resolution (demo)",
        state="active", entered_by=w["b1"],
    )  # fmt: skip
    Contract.objects.create(
        vendor=w["vendor"], title="Draft only (demo)", category=cat, schedule="annual",
        amount_cap_cents=50000, starts_on=today, citation="Draft (demo)", entered_by=w["b1"],
    )  # fmt: skip
    w["vendor"].insurance_expires_on = today + datetime.timedelta(days=90)
    w["vendor"].w9_on_file = True
    w["vendor"].save()
    text = _text(w)
    expires = today + datetime.timedelta(days=90)
    assert f"valid through {expires:%B} {expires.day}, {expires.year}" in text
    assert "W-9 on file." in text and "Please send a W-9" not in text
    # Not printed (owner 2026-12-02): work orders are not linked to contracts.
    assert "Fence upkeep" not in text and "Draft only" not in text
    assert not wos.PRINT_CONTRACT_LINE
    assert [c.title for c in wos._contracts(w["vendor"], today)] == ["Fence upkeep (demo)"]
    # Never a tax id or W-9 detail beyond "on file".
    assert "TIN" not in text and "EIN" not in text


def test_sender_checks_on_the_page(client, w):
    w["vendor"].insurance_expires_on = timezone.localdate() - datetime.timedelta(days=3)
    w["vendor"].save()
    _estimate(w, approve=False)
    client.force_login(w["manager"])
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert 'data-check="insurance_expired"' in page
    assert 'data-check="w9_missing"' in page
    assert 'data-check="estimate_pending"' in page and "sends a request for quote" in page
    assert "Send request for quote" in page
    assert "jobs@fence.example" in page  # the address on record shows to the sender
    # Insurance missing altogether, and an approved estimate: the button changes.
    w["vendor"].insurance_expires_on = None
    w["vendor"].save()
    spending.approve_estimate(spending.latest_estimate(w["wo"]), actor=w["b2"])
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert 'data-check="insurance_missing"' in page and 'data-check="estimate_pending"' not in page
    assert "Send authorized work order" in page and "authorized work order</strong>" in page


def test_inactive_vendor_is_flagged_and_still_blocked(w):
    w["vendor"].active = False
    w["vendor"].save()
    assert "vendor_inactive" in {c["key"] for c in wos.send_checks(w["wo"])}
    with pytest.raises(wos.SendError, match="not an active vendor"):
        wos.send_to_vendor(w["wo"], actor=w["b1"])
    assert not mail.outbox and not WorkOrderSend.objects.exists()


# --- The send: mode, estimate, quote file, audit ----------------------------------------


def test_request_for_quote_send_records_its_mode(w):
    sent = wos.send_to_vendor(w["wo"], actor=w["manager"])
    assert sent.mode == wos.RFQ and sent.estimate is None
    message = mail.outbox[-1]
    assert "Request for quote WO-" in message.subject
    assert "do not start work" in message.body
    assert [a[0] for a in message.attachments] == [f"request-for-quote-WO-{w['wo'].pk}.pdf"]
    meta = max(_audit("work_order.sent_to_vendor"), key=lambda e: e.pk).metadata
    assert meta["mode"] == "rfq" and meta["estimate_id"] is None
    assert meta["quote_attached"] is False and meta["files_attached"] == 0


def test_authorized_send_attaches_the_approved_quote(w):
    estimate = _estimate(w)
    sent = wos.send_to_vendor(w["wo"], actor=w["manager"])
    assert sent.mode == wos.AUTHORIZED and sent.estimate_id == estimate.pk
    message = mail.outbox[-1]
    assert "Work order WO-" in message.subject and "authorized" in message.subject
    assert "$1,250.00" in message.body
    names = [a[0] for a in message.attachments]
    assert names == [f"work-order-WO-{w['wo'].pk}.pdf", "fence-quote.pdf"]
    assert message.attachments[1][1] == SAMPLE_PDF
    sent_pdf = pdf_text(message.attachments[0][1])
    assert "Your quote: fence-quote.pdf (attached to the email)" in sent_pdf
    meta = max(_audit("work_order.sent_to_vendor"), key=lambda e: e.pk).metadata
    assert meta["mode"] == "authorized" and meta["estimate_id"] == estimate.pk
    assert meta["quote_attached"] is True and meta["files_attached"] == 1
    blob = str(meta)
    assert "@" not in blob and "555" not in blob and "fence-quote" not in blob
    # The thread note and the send history name the mode.
    page_rows = wos.history(w["wo"])
    assert page_rows[0].mode == "authorized"


def test_a_quote_that_failed_the_scan_is_not_attached(w, monkeypatch):
    _estimate(w)
    monkeypatch.setattr(wos, "_clean", lambda attachment: False)
    plan = wos.send_plan(w["wo"])
    assert plan.authorized and plan.quote is None
    assert "quote_file_missing" in {c["key"] for c in wos.send_checks(w["wo"], plan)}
    wos.send_to_vendor(w["wo"], actor=w["b1"])
    assert len(mail.outbox[-1].attachments) == 1


def test_owner_contact_still_only_when_ticked(w):
    _estimate(w)
    assert w["owner"].person.display_name not in _text(w)
    text = _text(w, include_owner_contact=True)
    assert "For access, contact the homeowner:" in text
    assert "Contact the association to arrange access." not in text


# --- Who ---------------------------------------------------------------------------------


def test_preview_follows_the_mode_and_owners_get_404(client, w):
    _estimate(w)
    client.force_login(w["manager"])
    response = client.get(reverse("work_order_pdf", args=[w["wo"].pk]))
    assert response.status_code == 200
    assert f'filename="work-order-WO-{w["wo"].pk}.pdf"' in response["Content-Disposition"]
    assert "Authorized amount" in pdf_text(response.content)
    client.force_login(w["owner"])
    assert client.get(reverse("work_order_pdf", args=[w["wo"].pk])).status_code in (403, 404)
    assert client.get(reverse("work_order_detail", args=[w["wo"].pk])).status_code in (403, 404)
    client.post(reverse("work_order_send", args=[w["wo"].pk]))
    assert not WorkOrderSend.objects.exists()


def test_own_matter_still_refused_in_authorized_mode(w):
    _estimate(w)
    board_owner = make_member(board=True, lots=[w["lot"]])
    with pytest.raises(wos.SendError):
        wos.send_to_vendor(w["wo"], actor=board_owner)
    assert not mail.outbox and not WorkOrderSend.objects.exists()


def test_both_documents_fit_on_two_pages(w):
    import io

    from pypdf import PdfReader

    w["wo"].description = "A fictional paragraph about the work. " * 25
    w["wo"].save()
    assert len(PdfReader(io.BytesIO(wos.work_order_pdf(w["wo"]))).pages) <= 2
    _estimate(w)
    assert len(PdfReader(io.BytesIO(wos.work_order_pdf(w["wo"]))).pages) <= 2


def test_a_file_that_could_not_be_read_is_not_called_attached(w, monkeypatch):
    """Owner 2026-12-04 ("Enclosures by letter"): the emailed PDF said every
    file was "attached to the email", even one the send could not read and
    left off. Now only the files the email carries are called attached."""
    _estimate(w)
    monkeypatch.setattr(wos, "_read", lambda attachment: None)
    wos.send_to_vendor(w["wo"], actor=w["manager"])
    message = mail.outbox[-1]
    assert len(message.attachments) == 1  # the work order alone
    text = pdf_text(message.attachments[0][1])
    assert "attached to the email" not in text
    assert "fence-quote.pdf (ask us for a copy)" in text
