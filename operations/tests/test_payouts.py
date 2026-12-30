"""Expense reimbursements and vendor checks (D77)."""

import dataclasses
import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.db_roles import append_only_tables
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult
from documents.tests.helpers import pdf
from governance import services as governance
from ledger import accounting, check_numbers
from operations import reimbursements as rb
from operations import services as ops
from operations import vendor_checks as vc
from operations.demo_files import attach_sample_invoice
from operations.models import (
    ExpenseCategory,
    Invoice,
    InvoicePayment,
    ReimbursementClaim,
    Vendor,
    VendorCheck,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
D = datetime.timedelta


@pytest.fixture
def w():
    category = ExpenseCategory.objects.create(code="5400", name="Supplies")
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    board3 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    # Claims are board and committee work (0.44.0): the non-board claimant is
    # an owner who serves on a committee.
    member = make_member(lots=[LotFactory(street_address="2 Alpha Way")])
    committee = governance.create_committee(name="Grounds", actor=board)
    with system_access("t"):
        person = Person.objects.get(user=member)
    governance.appoint_committee_member(committee, person=person, actor=board)
    return {
        "category": category,
        "board": board,
        "board2": board2,
        "board3": board3,
        "manager": manager,
        "member": member,
    }


def _claim(w, who="member", amount=4250, files=None):
    return rb.submit(
        amount_cents=amount,
        spent_on=TODAY - D(days=3),
        payee="Hardware store",
        category=w["category"],
        description="Paint for the pavilion",
        files=files if files is not None else [pdf("receipt.pdf")],
        actor=w[who],
    )


# --- Reimbursements ---------------------------------------------------------------------------


def test_submit_needs_a_receipt_and_scans_it(w, monkeypatch):
    with pytest.raises(rb.ReimbursementError, match="receipt"):
        _claim(w, files=[])
    monkeypatch.setattr("documents.attachments.scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(rb.ReimbursementError, match="not accepted"):
        _claim(w)
    assert not ReimbursementClaim.objects.unscoped("t").exists()


def test_approval_by_others_and_invoice_in_category(w):
    claim = _claim(w)
    assert claim.required_approvals == 1
    with pytest.raises(PermissionDenied):
        rb.approve(claim, actor=w["manager"])
    rb.approve(claim, actor=w["board2"])
    st = rb.state(claim)
    assert st["status"] == "approved"
    invoice = st["invoice"]
    assert invoice.state == "approved" and invoice.category == w["category"]
    assert invoice.approvals.count() == 1
    # The journal books it to the category once paid; the 1099 worksheet skips it.
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-77", actor=w["manager"])
    assert rb.state(claim)["status"] == "paid"
    rows = accounting.journal_rows(TODAY, TODAY)
    assert any(r[3] == "5400 Supplies" and r[4] == "42.50" for r in rows)
    assert all(v["vendor"].name != rb.PAYEE_NAME for v in accounting.vendor_1099_totals(TODAY.year))


def test_two_approvals_above_threshold_and_own_claim_refused(w):
    community.set_rule(
        key="reimbursement.second_approval_cents", value="1000", citation="t", actor=SYSTEM
    )
    claim = _claim(w, who="board")
    assert claim.required_approvals == 2
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        rb.approve(claim, actor=w["board"])
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    rb.approve(claim, actor=w["board2"])
    with pytest.raises(rb.ReimbursementError, match="already approved"):
        rb.approve(claim, actor=w["board2"])
    assert rb.state(claim)["status"] == "awaiting"
    rb.approve(claim, actor=w["board3"])
    assert rb.state(claim)["status"] == "approved"
    # D66: a board member's claim is paid by another board member, never the manager.
    with pytest.raises(rb.ReimbursementError, match="board member"):
        rb.pay_by_transfer(claim, paid_on=TODAY, reference="X1", actor=w["manager"])
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        rb.pay_by_transfer(claim, paid_on=TODAY, reference="X1", actor=w["board"])
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="X1", actor=w["board2"])


def test_receipt_scan_gate_blocks_approval(w, settings):
    settings.DOCUMENT_REQUIRE_CLEAN_SCAN = True
    claim = _claim(w)  # the test scanner leaves it unscanned
    with pytest.raises(rb.ReimbursementError, match="malware scan"):
        rb.approve(claim, actor=w["board2"])


def test_decline_and_withdraw(w):
    claim = _claim(w)
    with pytest.raises(rb.ReimbursementError):
        rb.withdraw(claim, actor=w["board2"])
    rb.decline(claim, note="Not an association expense", actor=w["board2"])
    assert rb.state(claim)["status"] == "declined"
    other = _claim(w)
    rb.withdraw(other, actor=w["member"])
    assert rb.state(other)["status"] == "withdrawn"
    with pytest.raises(AppendOnlyError):
        other.save()
    for table in (
        "operations_reimbursementclaim",
        "operations_reimbursementdecision",
        "operations_vendorcheck",
        "operations_vendorcheckevent",
    ):
        assert table in append_only_tables()


def test_claims_are_scoped_to_the_claimant(client, w):
    from documents.attachments import attachments_for

    claim = _claim(w)
    file_id = attachments_for(claim).first().pk
    # Another committee member sees the list, but not this claim.
    other_member = make_member(lots=[LotFactory(street_address="3 Alpha Way")])
    with system_access("t"):
        person = Person.objects.get(user=other_member)
    committee = governance.create_committee(name="Social", actor=w["board"])
    governance.appoint_committee_member(committee, person=person, actor=w["board"])
    client.force_login(other_member)
    assert client.get(reverse("reimbursement_detail", args=[claim.pk])).status_code == 404
    assert client.get(reverse("reimbursement_file", args=[claim.pk, file_id])).status_code == 404
    listing = client.get(reverse("reimbursements"))
    assert listing.status_code == 200 and b"Hardware store" not in listing.content
    client.force_login(w["member"])
    assert b"Hardware store" in client.get(reverse("reimbursements")).content
    assert client.get(reverse("reimbursement_file", args=[claim.pk, file_id])).status_code == 200
    client.force_login(w["board2"])
    page = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert reverse("reimbursement_action", args=[claim.pk, "approve"]) in page


def test_owners_on_no_committee_do_not_claim(client, w):
    """Owner decision 0.44.0 (D95): claims are board and committee work."""
    owner = make_member(lots=[LotFactory(street_address="4 Alpha Way")])
    with pytest.raises(PermissionDenied):
        _claim({**w, "owner": owner}, who="owner")
    claim = _claim(w)
    client.force_login(owner)
    for url in (reverse("reimbursements"), reverse("reimbursements") + "?mine=1"):
        assert client.get(url).status_code == 403, url
    assert client.get(reverse("reimbursement_new")).status_code == 403
    assert client.get(reverse("reimbursement_detail", args=[claim.pk])).status_code == 404
    assert not rb.claimant_items(owner)


def test_submit_page(client, w):
    client.force_login(w["member"])
    assert client.get(reverse("reimbursement_new")).status_code == 200
    response = client.post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "12.00",
            "spent_on": (TODAY - D(days=1)).isoformat(),
            "payee": "Garden center",
            "category": w["category"].pk,
            "description": "Mulch",
            "receipts": pdf("r.pdf"),
        },
    )
    assert response.status_code == 302
    event = AuditEvent.objects.filter(action="reimbursement.submitted").get()
    assert set(event.metadata) <= {"claim_id", "amount_cents", "need", "startup"}


# --- Vendor checks ------------------------------------------------------------------------


def _approved_invoice(w, number="INV-9", amount=30000):
    vendor = Vendor.objects.create(name="Pond Co", address="5 Water Lane\nTown, PA 17000")
    inv = ops.create_invoice(
        vendor=vendor,
        number=number,
        invoice_date=TODAY - D(days=5),
        amount_cents=amount,
        category=w["category"],
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    ops.INVOICE.apply(inv, "submit", actor=w["manager"])
    ops.approve(inv, actor=w["board2"])
    inv.refresh_from_db()
    return inv


def test_issue_checks_records_payment_and_numbers_are_unique(w):
    inv = _approved_invoice(w)
    data = vc.checks_pdf([inv.pk], on=TODAY, actor=w["manager"])
    assert data.startswith(b"%PDF")
    (check,) = vc.issue([inv.pk], first_number="1042", issued_on=TODAY, actor=w["manager"])
    inv.refresh_from_db()
    assert inv.state == "paid"
    payment = InvoicePayment.objects.get(invoice=inv)
    assert payment.method == "check" and payment.reference == "1042"
    assert check.memo == "Invoice INV-9"
    inv2 = _approved_invoice(w, number="INV-10")
    with pytest.raises(vc.VendorCheckError, match="already recorded"):
        vc.issue([inv2.pk], first_number="1042", issued_on=TODAY, actor=w["manager"])
    assert check_numbers.suggest_next() == "1043"


def test_check_numbers_shared_with_disbursement_checks(w):
    from ledger import disbursements as disb

    inv = _approved_invoice(w)
    vc.issue([inv.pk], first_number="0500", issued_on=TODAY, actor=w["manager"])
    assert check_numbers.taken(["0500", "0501"]) == {"0500"}
    for key, value in (
        ("disbursement.surplus_by_share_paid", "false"),
        ("disbursement.surplus_cash_allowed", "true"),
    ):
        community.set_rule(key=key, value=value, citation="t", actor=SYSTEM)
    lot_ids = [a.lot_id for a in disb.surplus_accounts()]
    batch = disb.propose_surplus(
        total_cents=1000,
        year=TODAY.year,
        resolution_ref="R-1",
        by_check=lot_ids,
        actor=w["manager"],
    )
    disb.approve(batch, actor=w["board2"])
    # A refund or surplus check cannot take a number a vendor check used.
    with pytest.raises(disb.DisbursementError, match="0500"):
        disb.issue_checks(batch, first_number="0500", issued_on=TODAY, actor=w["board3"])
    disb.issue_checks(batch, first_number="0600", issued_on=TODAY, actor=w["board3"])
    inv2 = _approved_invoice(w, number="INV-11")
    with pytest.raises(vc.VendorCheckError, match="0600"):
        vc.issue([inv2.pk], first_number="0600", issued_on=TODAY, actor=w["manager"])
    assert check_numbers.suggest_next() == "0602"


def test_void_reopens_invoice_and_clear(w):
    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="2001", issued_on=TODAY, actor=w["manager"])
    with pytest.raises(PermissionDenied):
        vc.void_check(check, reason="lost", actor=w["manager"])
    vc.void_check(check, reason="Lost in the mail", actor=w["board2"])
    inv.refresh_from_db()
    assert inv.state == "approved" and ops.paid_cents(inv) == 0
    with pytest.raises(vc.VendorCheckError):
        vc.mark_cleared(check, actor=w["manager"])
    (again,) = vc.issue([inv.pk], first_number="2002", issued_on=TODAY, actor=w["manager"])
    vc.mark_cleared(again, on=TODAY, actor=w["manager"])
    assert vc.status(again) == "cleared"
    assert [c.number for c in vc.outstanding_checks(TODAY)] == ["2002"]


def test_outstanding_checks_for_reconciliation(w):
    inv = _approved_invoice(w)
    (_check,) = vc.issue([inv.pk], first_number="3001", issued_on=TODAY, actor=w["manager"])
    rows = vc.outstanding_checks(TODAY)
    assert rows[0].number == "3001" and rows[0].cleared_on is None
    assert vc.outstanding_checks(TODAY - D(days=1)) == []


def test_reimbursement_check_follows_d66(w):
    claim = _claim(w, who="board")
    rb.approve(claim, actor=w["board2"])
    invoice = rb.state(claim)["invoice"]
    rows = {p.invoice.pk: p for p in vc.payables(w["manager"])}
    assert rows[invoice.pk].refusal
    with pytest.raises(vc.VendorCheckError, match="board member"):
        vc.issue([invoice.pk], first_number="4001", issued_on=TODAY, actor=w["manager"])
    with pytest.raises(vc.VendorCheckError, match="own claim"):
        vc.checks_pdf([invoice.pk], on=TODAY, actor=w["board"])
    (check,) = vc.issue([invoice.pk], first_number="4001", issued_on=TODAY, actor=w["board2"])
    assert check.memo == f"Reimbursement claim #{claim.pk}"
    with pytest.raises(vc.VendorCheckError):
        vc.mark_cleared(check, actor=w["manager"])


def test_vendor_checks_page(client, w):
    inv = _approved_invoice(w)
    client.force_login(w["manager"])
    page = client.get(reverse("vendor_checks")).content.decode()
    assert "Pond Co" in page
    response = client.get(reverse("vendor_checks_pdf"), {"invoice": inv.pk, "issued_on": TODAY})
    assert response.status_code == 200
    response = client.post(
        reverse("vendor_checks"),
        {"invoice": inv.pk, "first_number": "777", "issued_on": TODAY.isoformat()},
    )
    assert response.status_code == 302
    check = VendorCheck.objects.get(number="777")
    client.force_login(w["board2"])
    client.post(reverse("vendor_check_action", args=[check.pk, "void"]), {"reason": "Typo"})
    assert vc.status(check) == "voided"
    owner = w["member"]
    client.force_login(owner)
    assert client.get(reverse("vendor_checks")).status_code == 403
    assert Invoice.objects.get(pk=inv.pk).state == "approved"


def test_reimbursement_invoice_is_never_paid_through_the_generic_pay_action(client, w):
    """BUG-001 (D66, D77): the generic invoice Pay action refuses an expense
    reimbursement for every role, and the claim's own rule still applies to
    anyone calling the service directly."""
    claim = _claim(w, who="board")
    rb.approve(claim, actor=w["board2"])
    invoice = rb.state(claim)["invoice"]
    pay = {
        "paid_on": TODAY.isoformat(),
        "method": "ach",
        "amount_cents": "42.50",
        "reference": "T1",
    }
    for who in ("board", "manager", "board2"):
        client.force_login(w[who])
        page = client.get(reverse("invoice_detail", args=[invoice.pk])).content.decode()
        assert reverse("invoice_action", args=[invoice.pk, "pay"]) not in page
        assert reverse("reimbursement_detail", args=[claim.pk]) in page
        client.post(reverse("invoice_action", args=[invoice.pk, "pay"]), pay)
        assert not InvoicePayment.objects.filter(invoice=invoice).exists(), who
    assert rb.state(claim)["status"] == "approved"
    # The service applies the claim's rule before the "pay it from the claim" refusal.
    with pytest.raises(ops.OperationsError, match="own claim"):
        ops.record_payment(
            invoice, paid_on=TODAY, method="ach", amount_cents=4250, actor=w["board"]
        )
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    with pytest.raises(ops.OperationsError, match="board member"):
        ops.record_payment(
            invoice, paid_on=TODAY, method="ach", amount_cents=4250, actor=w["manager"]
        )
    with pytest.raises(ops.OperationsError, match="claim's page"):
        ops.record_payment(
            invoice, paid_on=TODAY, method="ach", amount_cents=4250, actor=w["board2"]
        )
    # The claim's own path still works for another board member.
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="X1", actor=w["board2"])
    assert rb.state(claim)["status"] == "paid"


# --- Receipts: streamed only after the authorization check (WT-001) -------------------------


@pytest.mark.parametrize("who", ["board2", "manager"])
def test_staff_open_a_claims_receipt_and_the_download_is_audited(client, w, who):
    from documents.attachments import attachments_for

    claim = _claim(w)
    file_id = attachments_for(claim).first().pk
    client.force_login(w[who])
    response = client.get(reverse("reimbursement_file", args=[claim.pk, file_id]))
    assert response.status_code == 200
    assert b"".join(response.streaming_content).startswith(b"%PDF")
    assert response["Cache-Control"] == "private, no-store"
    assert AuditEvent.objects.filter(action="attachment.downloaded").count() == 1


def test_a_receipt_missing_from_the_store_is_a_404_not_a_server_error(client, w):
    """The walkthrough's 500: the file record exists but the store no longer
    holds the file. The page is a 404 with its links; no download is audited."""
    from django.core.files.storage import default_storage

    from documents.attachments import attachments_for

    claim = _claim(w)
    attachment = attachments_for(claim).first()
    default_storage.delete(attachment.file.name)
    client.raise_request_exception = True
    for who in ("board2", "manager", "member"):
        client.force_login(w[who])
        url = reverse("reimbursement_file", args=[claim.pk, attachment.pk])
        assert client.get(url).status_code == 404
    assert not AuditEvent.objects.filter(action="attachment.downloaded").exists()


def test_a_receipt_of_another_claim_or_out_of_scope_is_a_404(client, w):
    from documents.attachments import attachments_for

    claim = _claim(w)
    other = _claim(w, who="board")
    other_file = attachments_for(other).first().pk
    client.force_login(w["member"])
    # Someone else's claim, and another claim's file under one's own claim.
    assert client.get(reverse("reimbursement_file", args=[other.pk, other_file])).status_code == 404
    assert client.get(reverse("reimbursement_file", args=[claim.pk, other_file])).status_code == 404
    assert not AuditEvent.objects.filter(action="attachment.downloaded").exists()


def test_a_paid_claim_shows_its_real_approval_and_names_never_addresses(client, w):
    """0.91.0 walk fix: a paid claim's Approved stage is done (from its
    approval record), not "Skipped: not needed", and the page names the
    approver, never their email address."""
    from core.workflow import SKIPPED, strip

    claim = _claim(w)
    rb.approve(claim, actor=w["board2"])
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-78", actor=w["manager"])
    stages = {s.label: s for s in strip(claim, w["board"]).items}
    assert stages["Approved"].status == "done" and stages["Approved"].detail != SKIPPED
    assert stages["Paid"].status == "current"
    client.force_login(w["board"])
    page = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert w["board2"].email not in page and SKIPPED not in page
    with system_access("t"):
        name = Person.objects.get(user=w["board2"]).display_name
    assert f"by {name}" in page


def test_a_board_member_the_vendor_names_never_prints_clears_or_voids_its_checks(w):
    """CodeRabbit sweep (no-login-pages): the vendor's conflict disclosure
    covers every check step, not only issuing it (D65)."""
    from operations import vendor_onboarding as vo

    inv = _approved_invoice(w)
    with system_access("t"):
        person = Person.objects.get(user=w["board3"])
    vo.link_conflict(inv.vendor, person, note="Disclosed", actor=w["manager"])
    with pytest.raises(vc.VendorCheckError, match="conflict disclosure"):
        vc.checks_pdf([inv.pk], on=TODAY, actor=w["board3"])
    (check,) = vc.issue([inv.pk], first_number="3001", issued_on=TODAY, actor=w["manager"])
    with pytest.raises(vc.VendorCheckError, match="conflict disclosure"):
        vc.void_check(check, reason="Lost in the mail", actor=w["board3"])
    with pytest.raises(vc.VendorCheckError, match="conflict disclosure"):
        vc.mark_cleared(check, on=TODAY, actor=w["board3"])
    assert vc.status(check) == "issued"
    vc.mark_cleared(check, on=TODAY, actor=w["board2"])
    assert vc.status(check) == "cleared"


def test_an_invoice_approval_needs_the_rules_fresh_check_when_it_is_on(w, monkeypatch):
    """CodeRabbit sweep (operations): with the fresh check on for invoice
    approvals, every approver needs a recent second-factor check."""
    import time
    from types import SimpleNamespace

    from core import approval_rules, fresh_mfa

    def request(user, age):
        return SimpleNamespace(
            user=user,
            session={
                fresh_mfa.SESSION_KEY: [
                    {
                        "method": "mfa",
                        "type": "totp",
                        "at": time.time() - age,
                        "reauthenticated": True,
                    }
                ]
            },
            META={},
            path="/",
        )

    vendor = Vendor.objects.create(name="Pond Co", address="5 Water Lane\nTown, PA 17000")
    inv = ops.create_invoice(
        vendor=vendor,
        number="INV-77",
        invoice_date=TODAY - D(days=5),
        amount_cents=30000,
        category=w["category"],
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    ops.INVOICE.apply(inv, "submit", actor=w["manager"])
    monkeypatch.setattr(approval_rules, "fresh_on", lambda key: key == ops.INVOICE_RULE)
    with pytest.raises(ops.OperationsError):
        ops.approve(inv, actor=w["board2"], request=request(w["board2"], 86_400))
    inv.refresh_from_db()
    assert inv.state == "pending_approval"
    ops.approve(inv, actor=w["board2"], request=request(w["board2"], 0))
    inv.refresh_from_db()
    assert inv.state == "approved"


def test_a_step_on_the_own_vendors_closed_check_is_on_record(w, monkeypatch):
    """#514: the check's state was read first, so the attempt was not in the audit log."""
    from core import conflicts

    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="5001", issued_on=TODAY, actor=w["manager"])
    vc.void_check(check, reason="Lost in the mail", actor=w["board2"])
    refused = AuditEvent.objects.filter(action="policy.own_matter_refused")
    with pytest.raises(vc.VendorCheckError, match="cleared can be voided"):
        vc.void_check(check, reason="Again", actor=w["board2"])
    assert not refused.exists()
    monkeypatch.setattr(conflicts, "is_own", lambda *_a, **_kw: True)
    with pytest.raises(vc.VendorCheckError) as exc:
        vc.void_check(check, reason="Again", actor=w["board2"])
    assert str(exc.value) == vc.OWN_VENDOR and refused.count() == 1
    with pytest.raises(vc.VendorCheckError):
        vc.mark_cleared(check, on=TODAY, actor=w["manager"])
    assert refused.count() == 2


def test_a_refused_check_step_records_no_solo_approval(w, monkeypatch):
    """#456: with a sole board member the own-matter step is recorded, so it
    comes after every other check of the step."""
    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="5001", issued_on=TODAY, actor=w["manager"])
    asked = []
    monkeypatch.setattr(vc, "_claim_refusal", lambda *args, **kwargs: asked.append(args[2]))
    with pytest.raises(vc.VendorCheckError, match="reason"):
        vc.void_check(check, reason=" ", actor=w["board2"])
    with pytest.raises(vc.VendorCheckError, match="future"):
        vc.mark_cleared(check, on=TODAY + D(days=1), actor=w["manager"])
    assert asked == []
    vc.void_check(check, reason="Lost in the mail", actor=w["board2"])
    with pytest.raises(vc.VendorCheckError, match="cleared can be voided"):
        vc.void_check(check, reason="Again", actor=w["board2"])
    with pytest.raises(vc.VendorCheckError, match="marked cleared"):
        vc.mark_cleared(check, on=TODAY, actor=w["manager"])
    assert asked == ["void"]


# --- CodeRabbit whole-repo sweep, no-login-pages F007 to F010 ----------------------------------


def _pay(inv, w, cents):
    return ops.record_payment(
        inv, paid_on=TODAY, method="ach", amount_cents=cents, reference="T-1", actor=w["board"]
    )


def _bank_line(w, amount, number, on=TODAY):
    from ledger.tests.test_disbursements import _bank_line as line

    return line(w, amount, f"CHECK {number}", on=on)


def test_a_check_is_never_recorded_for_another_amount_than_it_was_printed(w):
    inv = _approved_invoice(w)
    vc.checks_pdf([inv.pk], on=TODAY, actor=w["manager"])
    _pay(inv, w, 10000)
    with pytest.raises(vc.VendorCheckError, match=r"says \$300\.00, but \$200\.00"):
        vc.issue([inv.pk], first_number="4001", issued_on=TODAY, actor=w["manager"])
    assert not VendorCheck.objects.exists()
    vc.checks_pdf([inv.pk], on=TODAY, actor=w["manager"])
    (check,) = vc.issue([inv.pk], first_number="4001", issued_on=TODAY, actor=w["manager"])
    assert check.amount_cents == 20000
    # A print from before the last recorded check says nothing about the next one.
    vc.void_check(check, reason="Lost in the mail", actor=w["board2"])
    _pay(inv, w, 5000)
    (by_hand,) = vc.issue([inv.pk], first_number="4002", issued_on=TODAY, actor=w["manager"])
    assert by_hand.amount_cents == 15000


def test_a_check_on_a_reconciled_statement_is_cleared_and_never_voided(client, w):
    from ledger.models import BankReconciliation, ReconciledItem

    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="4101", issued_on=TODAY, actor=w["manager"])
    rec = BankReconciliation.objects.create(
        statement_date=TODAY,
        statement_balance_cents=-30000,
        book_balance_cents=-30000,
        outstanding_deposits_cents=0,
        outstanding_payments_cents=0,
        difference_cents=0,
        reconciled_by=w["board"],
    )
    ReconciledItem.objects.create(
        reconciliation=rec, kind="payment", object_id=check.payment_id, amount_cents=-30000
    )
    assert vc.status(check) == "cleared"
    assert [r["status"] for r in vc.register()] == ["cleared"]
    with pytest.raises(vc.VendorCheckError, match="has not cleared"):
        vc.void_check(check, reason="Lost", actor=w["board2"])
    client.force_login(w["board2"])
    void = reverse("vendor_check_action", args=[check.pk, "void"])
    assert void not in client.get(reverse("vendor_checks")).content.decode()


def test_only_a_live_bank_line_from_after_the_check_clears_it(w, monkeypatch):
    from ledger.bankfeeds import services as bank_services

    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="4201", issued_on=TODAY, actor=w["manager"])
    before = _bank_line(w, -30000, "4201", on=TODAY - D(days=1))
    with pytest.raises(vc.VendorCheckError, match="before the check was issued"):
        vc.mark_cleared(check, bank_transaction=before, actor=w["manager"])
    line = _bank_line(w, -30000, "04201")
    with monkeypatch.context() as m:
        m.setattr(bank_services, "is_voided", lambda pk: pk == line.pk)  # its import was reversed
        with pytest.raises(vc.VendorCheckError):
            vc.mark_cleared(check, bank_transaction=line, actor=w["manager"])
    vc.mark_cleared(check, bank_transaction=line, actor=w["manager"])
    assert vc.status(check) == "cleared"


def test_one_bank_line_clears_one_check_of_either_kind(w):
    first, second = (
        vc.issue(
            [_approved_invoice(w, number=f"INV-{n}").pk],
            first_number=str(n),
            issued_on=TODAY,
            actor=w["manager"],
        )[0]
        for n in (4301, 4302)
    )
    line = _bank_line(w, -30000, "4301")
    assert not check_numbers.bank_line_used(line)
    vc.mark_cleared(first, bank_transaction=line, actor=w["manager"])
    assert check_numbers.bank_line_used(line)  # an owner's refund check asks the same
    with pytest.raises(vc.VendorCheckError, match="already cleared another check"):
        vc.mark_cleared(second, bank_transaction=line, actor=w["manager"])
    vc.mark_cleared(second, bank_transaction=_bank_line(w, -30000, "4302"), actor=w["manager"])


def test_a_check_is_printed_and_issued_one_person_at_a_time(w, monkeypatch):
    """#522: the amount printed, its record and the issuing could cross."""
    inv = _approved_invoice(w)
    held = []
    real = vc.lock
    monkeypatch.setattr(vc, "lock", lambda model, *keys: (held.append(keys), real(model, *keys)))
    vc.checks_pdf([inv.pk], on=TODAY, actor=w["manager"])
    assert held == [(inv.pk,)]
    real_selected, calls = vc._selected, []

    def moved(ids, actor):
        rows = real_selected(ids, actor)
        calls.append(rows)
        if len(calls) == 2:  # paid in part while this waited for its turn
            return [dataclasses.replace(p, remaining_cents=p.remaining_cents - 1) for p in rows]
        return rows

    with monkeypatch.context() as m:
        m.setattr(vc, "_selected", moved)
        with pytest.raises(vc.VendorCheckError, match="changed just now"):
            vc.issue([inv.pk], first_number="1042", issued_on=TODAY, actor=w["manager"])
    assert not VendorCheck.objects.exists()
    vc.issue([inv.pk], first_number="1042", issued_on=TODAY, actor=w["manager"])


def test_a_line_that_cleared_a_check_is_only_ever_that_checks_line(w):
    """#751: it could still get a category, or be matched to another payment."""
    from ledger.bankfeeds import matching
    from ledger.bankfeeds.base import BankFeedError

    first, second = (
        vc.issue(
            [_approved_invoice(w, number=f"INV-C{n}").pk],
            first_number=str(n),
            issued_on=TODAY,
            actor=w["manager"],
        )[0]
        for n in (4401, 4402)
    )
    line = _bank_line(w, -30000, "no number")
    vc.mark_cleared(first, bank_transaction=line, actor=w["manager"])
    assert check_numbers.cleared_items([line.pk]) == {line.pk: ("payment", first.payment_id)}
    (row,) = matching.suggestions([line])
    assert [c.object_id for c in row["candidates"]] == [first.payment_id]
    with pytest.raises(BankFeedError, match="already cleared a check"):
        matching.confirm(line, kind="payment", object_id=second.payment_id, actor=w["board"])
    matching.confirm(line, kind="payment", object_id=first.payment_id, actor=w["board"])


def test_the_line_of_a_check_ticked_on_a_statement_gets_no_category(w):
    """0.204.0 review: ticked by hand, the check left the lists and its line looked open."""
    from ledger.books import coding, journal
    from ledger.models import AccountingSetup, BankReconciliation, ReconciledItem

    AccountingSetup.objects.update_or_create(
        pk=1, defaults={"opening_cash_on": TODAY - datetime.timedelta(days=30)}
    )
    (check,) = vc.issue(
        [_approved_invoice(w, number="INV-C9").pk],
        first_number="4409",
        issued_on=TODAY,
        actor=w["manager"],
    )
    line = _bank_line(w, -30000, "no number")
    vc.mark_cleared(check, bank_transaction=line, actor=w["manager"])
    assert line.pk not in coding.handled_line_ids()  # it can still be matched to its check

    def bank_day():
        items = journal.cash_items(TODAY)
        return next(
            i.bank_on for i in items if (i.kind, i.object_id) == ("payment", check.payment_id)
        )

    assert bank_day() is None
    rec = BankReconciliation.objects.create(
        statement_date=TODAY,
        statement_balance_cents=0,
        book_balance_cents=0,
        outstanding_deposits_cents=0,
        outstanding_payments_cents=0,
        difference_cents=0,
        reconciled_by=w["board"],
    )
    ReconciledItem.objects.create(
        reconciliation=rec, kind="payment", object_id=check.payment_id, amount_cents=30000
    )
    assert line.pk in coding.handled_line_ids()
    assert bank_day() == line.posted_on  # the books count it as cleared, not in transit


def test_a_check_cleared_by_a_bank_line_has_the_banks_date(w):
    """#397: it was dated the day somebody confirmed it, after the month's close."""
    from operations.models import VendorCheckEvent

    inv = _approved_invoice(w)
    issued = TODAY - datetime.timedelta(days=5)
    (check,) = vc.issue([inv.pk], first_number="4501", issued_on=issued, actor=w["manager"])
    day = TODAY - datetime.timedelta(days=2)
    line = _bank_line(w, -30000, "4501", on=day)
    vc.mark_cleared(check, bank_transaction=line, actor=w["manager"])
    assert VendorCheckEvent.objects.get(check_record=check, kind="cleared").on == day


def _marked_cleared(w, number="2101"):
    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number=number, issued_on=TODAY, actor=w["manager"])
    vc.mark_cleared(check, on=TODAY, actor=w["manager"])
    return inv, check


def test_a_check_marked_cleared_by_mistake_can_be_voided(client, w):
    """0.229.0 (#830, FL1): the press proves nothing. The invoice waits for payment again and
    the cleared record stays, with the void after it."""
    inv, check = _marked_cleared(w)
    with pytest.raises(PermissionDenied):
        vc.void_check(check, reason="Wrong row", actor=w["manager"])
    client.force_login(w["board2"])
    (row,) = [r for r in vc.register() if r["check"].pk == check.pk]
    assert row["status"] == "cleared" and row["can_void"]
    url = reverse("vendor_check_action", args=[check.pk, "void"])
    assert url in client.get(reverse("vendor_checks")).content.decode()
    client.post(url, {"reason": "Pressed Cleared on the wrong row"})
    assert vc.status(check) == "voided"
    inv.refresh_from_db()
    assert inv.state == "approved" and ops.paid_cents(inv) == 0
    assert [e.kind for e in check.events.order_by("id")] == ["cleared", "voided"]
    assert vc.outstanding_checks(TODAY) == [] and check.payment_id not in vc.cleared_by_hand(TODAY)
    assert AuditEvent.objects.filter(action="vendor_check.voided").exists()
    with pytest.raises(vc.VendorCheckError):
        vc.void_check(check, reason="Again", actor=w["board2"])
    with pytest.raises(vc.VendorCheckError):
        vc.mark_cleared(check, on=TODAY, actor=w["manager"])
    (row,) = [r for r in vc.register() if r["check"].pk == check.pk]
    assert row["status"] == "voided" and not row["can_void"]


def test_a_cleared_check_the_bank_paid_is_never_voided(w, monkeypatch):
    _inv, check = _marked_cleared(w)
    monkeypatch.setattr(vc, "_paid_by_bank", lambda checks: {c.payment_id for c in checks})
    assert not vc.cleared_by_mistake([check])
    with pytest.raises(vc.VendorCheckError, match="cleared by mistake"):
        vc.void_check(check, reason="Wrong row", actor=w["board2"])


def test_a_check_cleared_with_its_bank_line_is_never_voided(w):
    from ledger.models import BankConnection, BankTransaction

    inv = _approved_invoice(w)
    (check,) = vc.issue([inv.pk], first_number="2102", issued_on=TODAY, actor=w["manager"])
    bank = BankConnection.objects.create(
        provider="file", display_name="Operating", created_by=w["board"]
    )
    line = BankTransaction.objects.create(
        connection=bank,
        bank_id="c2102",
        source="csv",
        posted_on=TODAY,
        amount_cents=-check.amount_cents,
        description="CHECK 2102",
    )
    vc.mark_cleared(check, on=TODAY, bank_transaction=line, actor=w["manager"])
    assert not vc.cleared_by_mistake([check])
    with pytest.raises(vc.VendorCheckError):
        vc.void_check(check, reason="Wrong row", actor=w["board2"])
