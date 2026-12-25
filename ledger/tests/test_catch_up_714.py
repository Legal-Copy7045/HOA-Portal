"""Checks the bank has paid, checks cashed late and bank lines booked twice (#714).
Made-up data."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import disbursements as disb
from ledger import services as owner_ledger
from ledger.bankfeeds import matching, owner_hints, services
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import close, coding, funds, package
from ledger.books.models import Fund, GLCategory
from ledger.models import AccountingSetup, BankTransaction
from ledger.tests.test_disbursements import _approved_refund
from ledger.tests.test_disbursements import w as _w  # noqa: F401
from operations import services as ops
from operations import vendor_checks as vc
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, Vendor

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


@pytest.fixture
def w(_w):  # noqa: F811
    """Books started two months ago, with an operating account fed by a file."""
    FeatureSetting.objects.update_or_create(key="bank_feeds", defaults={"enabled": True})
    FeatureSetting.objects.update_or_create(key="vendor_checks", defaults={"enabled": True})
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = timezone.localdate() - 60 * DAY
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=_w["board"])
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100_000, actor=SYSTEM
    )
    return {**_w, "conn": conn}


def _line(w, day, cents, text, *, check=""):
    row = TransactionInfo(f"t:{text}", day, cents, text, check_number=check)
    services.store_lines(w["conn"], [row], source="csv", actor=w["board"])
    return BankTransaction.objects.get(bank_id=f"t:{text}")


def _refund_check(w):
    today = timezone.localdate()
    old, batch = _approved_refund(w)
    (check,) = disb.issue_checks(batch, first_number="1042", issued_on=today, actor=w["manager"])
    return old, batch, check


def _vendor_check(w, issued):
    cat = ExpenseCategory.objects.create(code="5190", name="Landscaping")
    inv = ops.create_invoice(
        vendor=Vendor.objects.create(name="Green Co (fictional)"),
        number="G-1",
        invoice_date=issued,
        amount_cents=50_000,
        category=cat,
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    ops.INVOICE.apply(inv, "submit", actor=w["manager"])
    ops.approve(inv, actor=w["board"])
    inv.refresh_from_db()
    (check,) = vc.issue([inv.pk], first_number="2001", issued_on=issued, actor=w["manager"])
    return inv, check


def test_a_refund_check_matched_to_the_bank_has_cleared(w):
    today = timezone.localdate()
    old, _batch, check = _refund_check(w)
    assert disb.check_status(check) == "issued"
    _line(w, today, -12_345, "CHECK 1042", check="1042")
    assert coding.auto_match() == 1
    assert disb.check_status(check) == "cleared"
    assert disb.stale_checks(today + 120 * DAY) == []
    with pytest.raises(disb.DisbursementError, match="has not cleared"):
        disb.void_check(check, reason="Not cashed", actor=w["board"])
    assert disb.account_credit(old) == 0


def test_undoing_the_match_makes_the_check_uncashed_again(w):
    today = timezone.localdate()
    old, _batch, check = _refund_check(w)
    _line(w, today, -12_345, "CHECK 1042", check="1042")
    coding.auto_match()
    matching.undo(matching.active_matches().get(), actor=w["board"])
    assert disb.check_status(check) == "issued"
    disb.void_check(check, reason="Lost in the mail", actor=w["board"])
    assert disb.account_credit(old) == 12_345


def test_the_refund_page_follows_the_match(client, w):
    _old, batch, _check = _refund_check(w)
    void = reverse("disbursement_action", args=[batch.pk, "void"])
    page = reverse("disbursement_detail", args=[batch.pk])
    client.force_login(w["board"])
    assert void in client.get(page).content.decode()
    _line(w, timezone.localdate(), -12_345, "CHECK 1042", check="1042")
    coding.auto_match()
    assert void not in client.get(page).content.decode()


def test_a_vendor_check_matched_to_the_bank_has_cleared(w):
    today = timezone.localdate()
    inv, check = _vendor_check(w, today - 2 * DAY)
    assert (vc.status(check), vc.register()[0]["status"]) == ("issued", "issued")
    _line(w, today, -50_000, "CHECK 2001", check="2001")
    assert coding.auto_match() == 1
    assert (vc.status(check), vc.register()[0]["status"]) == ("cleared", "cleared")
    assert vc.outstanding_checks(today) == []
    with pytest.raises(vc.VendorCheckError):
        vc.void_check(check, reason="Lost in the mail", actor=w["board"])
    inv.refresh_from_db()
    assert inv.state == "paid"


@pytest.mark.parametrize(("text", "check", "found"), [("CHECK 2001", "2001", 1), ("CHECK", "", 0)])
def test_a_check_cashed_after_two_months_is_found_by_its_number(w, text, check, found):
    today = timezone.localdate()
    _inv, written = _vendor_check(w, today - 55 * DAY)
    line = _line(w, today - 2 * DAY, -50_000, text, check=check)
    assert coding.auto_match() == found
    if found:
        assert vc.status(written) == "cleared"
    else:  # only the amount agrees: never taken for it
        with pytest.raises(services.BankFeedError):
            matching.confirm(line, kind="payment", object_id=written.payment_id, actor=w["board"])


@pytest.mark.parametrize("age", [10, 55])
def test_a_voided_checks_bank_line_waits_for_a_person(w, age):
    today = timezone.localdate()
    _inv, check = _vendor_check(w, today - age * DAY)
    vc.void_check(check, reason="Lost in the mail", actor=w["board"])
    line = _line(w, today, -50_000, "CHECK 2001", check="2001")
    assert coding.auto_match() == 0
    assert line in coding.unhandled_lines()
    with pytest.raises(services.BankFeedError):
        matching.confirm(line, kind="payment", object_id=check.payment_id, actor=w["board"])


def test_the_close_and_the_records_package_say_a_matched_refund_check_cleared(w):
    today = timezone.localdate()
    _refund_check(w)
    later = today + 120 * DAY
    assert [i.title for i in close._stale_check(later).items] == [
        f"Check #1042 of {today:%b} {today.day}, {today.year}"
    ]
    _line(w, today, -12_345, "CHECK 1042", check="1042")
    coding.auto_match()
    assert close._stale_check(later).items == []
    with system_access("test"):
        files = package._disbursement_files(today, today, str)
    assert "Cleared by the bank" in str(files["disbursements/checks.csv"])


def test_a_bank_line_with_a_category_is_not_matched_too(w):
    today = timezone.localdate()
    _inv, check = _vendor_check(w, today - 2 * DAY)
    line = _line(w, today, -50_000, "GREEN CO")
    assert line in matching.unmatched_lines()
    entry = coding.code_line(line, GLCategory.objects.get(key="bank_fees"), actor=w["board"])
    assert line not in matching.unmatched_lines()
    with pytest.raises(services.BankFeedError, match="already has a category"):
        matching.confirm(line, kind="payment", object_id=check.payment_id, actor=w["board"])
    coding.uncode(entry, reason="Wrong category", actor=w["board"])
    matching.confirm(line, kind="payment", object_id=check.payment_id, actor=w["board"])
    assert vc.status(check) == "cleared"


def test_a_bank_line_with_a_category_is_no_owners_payment_too(w):
    lot = LotFactory(street_address="77 Quarry Lane")
    make_member(lots=[lot])
    line = _line(w, timezone.localdate() - 3 * DAY, 40_000, "ZELLE FROM 77 QUARRY LN")
    (hint,) = owner_hints.hints_for(line)
    coding.code_line(line, GLCategory.objects.get(key="other_income"), actor=w["board"])
    with pytest.raises(services.BankFeedError, match="already has a category"):
        owner_hints.confirm(line, lot_id=hint.lot_id, account_id=hint.account_id, actor=w["board"])
    assert owner_ledger.balance(lot.pk) == 0


def test_a_voided_check_waits_for_nothing_at_the_bank(w):
    """Not its reversal either: a deposit of the same amount is another matter."""
    today = timezone.localdate()
    _inv, check = _vendor_check(w, today - 2 * DAY)
    assert [i.amount_cents for i in close._stale_check(today + 120 * DAY).items] == [-50_000]
    event = vc.void_check(check, reason="Lost in the mail", actor=w["board"])
    line = _line(w, today, 50_000, "DEPOSIT")
    with pytest.raises(services.BankFeedError):
        matching.confirm(line, kind="payment", object_id=event.reversal_id, actor=w["board"])
    assert close._stale_check(today + 120 * DAY).items == []


def test_a_check_marked_cleared_by_hand_is_not_stale(w):
    today = timezone.localdate()
    _inv, check = _vendor_check(w, today - 2 * DAY)
    vc.mark_cleared(check, on=today, actor=w["board"])
    assert close._stale_check(today + 120 * DAY).items == []


@pytest.mark.parametrize("kind", ["vendor", "refund"])
def test_a_bank_line_with_a_category_clears_no_check_too(w, kind):
    today = timezone.localdate()
    if kind == "vendor":
        (_inv, check), clear, cents = _vendor_check(w, today - 2 * DAY), vc.mark_cleared, 50_000
    else:
        check, clear, cents = _refund_check(w)[2], disb.mark_cleared, 12_345
    line = _line(w, today, -cents, "GREEN CO")
    coding.code_line(line, GLCategory.objects.get(key="bank_fees"), actor=w["board"])
    with pytest.raises((vc.VendorCheckError, disb.DisbursementError), match="has a category"):
        clear(check, bank_transaction=line, actor=w["board"])
