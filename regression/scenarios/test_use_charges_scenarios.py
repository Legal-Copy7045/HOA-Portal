"""Persona walks for D-USE-CHARGES (owner 2026-12-24): a vendor that charges the
association as it is used. The bank took $44.64 for a mailing estimated at $44.00: inside
the tolerance nobody is asked; outside it the board accepts the difference, and nobody
else can. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

FUNCTION = "board.use_charges"
REFUSED = ("sysadmin", "manager", "auditor", "sole_owner", "phone_only")


@pytest.fixture
def charge(world):
    """``charge(cents)``: the bank's line for the vendor's one approved $44.00 invoice."""
    from community.tests.factories import make_member
    from core.models import FeatureSetting
    from core.policy import SYSTEM
    from ledger.bankfeeds import services as feeds
    from ledger.books import funds
    from ledger.books.models import BankAccountSetup, Fund
    from ledger.models import AccountingSetup, BankTransaction
    from operations import standing
    from operations.models import ExpenseCategory, Invoice, Vendor

    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": True})
    funds.ensure_default_categories()
    today = timezone.localdate()
    setup = AccountingSetup.get()
    if setup.opening_cash_on is None:
        setup.opening_cash_on = today - datetime.timedelta(days=60)
        setup.save()
    by, second = make_member(board=True), make_member(board=True)
    primary = BankAccountSetup.objects.filter(is_primary=True, fund=Fund.OPERATING).first()
    if primary is None:
        conn = feeds.add_file_account(display_name="Operating (test)", actor=by)
        funds.save_account(
            conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
        )
    else:
        conn = primary.connection
    vendor = Vendor.objects.create(name="Quillfeather Mailhouse (test)")
    line = ExpenseCategory.objects.create(code="5388", name="Mailings (test)")
    invoice = Invoice.objects.create(
        vendor=vendor,
        number="QM-1",
        invoice_date=today,
        amount_cents=44_00,
        category=line,
        state="approved",
        entered_by=by,
    )
    limits = {"charge_cents": 100_00, "tolerance_cents": 1_00}
    row = standing.propose("use_charges", limits=limits, vendor=vendor, actor=by)
    standing.approve(row.pk, actor=second)

    def make(cents):
        bank = BankTransaction.objects.create(
            connection=conn,
            bank_id="quill-1",
            posted_on=today,
            amount_cents=-cents,
            description="DEBIT CARD QUILLFEATHER MAILHOUSE",
            source="csv",
        )
        return invoice, bank

    return make


@pytest.mark.scenario(FUNCTION, persona="president")
def test_inside_the_tolerance_nobody_is_asked(charge, as_):
    from operations import use_charges

    invoice, _bank = charge(44_64)
    assert use_charges.settle_waiting() == 1
    invoice.refresh_from_db()
    assert invoice.state == "paid"
    page = as_("president").get(reverse("invoice_detail", args=[invoice.pk])).content.decode()
    assert "$44.64" in page and "$0.64 more" in page


@pytest.mark.scenario(FUNCTION, persona="president")
def test_outside_it_the_board_accepts_the_difference(charge, as_, effects):
    from operations import use_charges

    invoice, bank = charge(47_00)
    assert use_charges.settle_waiting() == 0
    president = as_("president")
    effects.mark()
    page = president.get(reverse("invoices")).content.decode()
    assert "Expected $44.00, the bank took $47.00" in page and "Accept the difference" in page
    assert effects.nothing_changed(), effects.changes()
    president.post(reverse("charge_accept"), {"line": bank.pk, "invoice": invoice.pk})
    invoice.refresh_from_db()
    assert invoice.state == "paid" and use_charges.outcome(invoice).charged_cents == 47_00


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_nobody_else_accepts_it(charge, as_, effects, who):
    invoice, bank = charge(47_00)
    client = as_(who)
    effects.mark()
    sent = client.post(reverse("charge_accept"), {"line": bank.pk, "invoice": invoice.pk})
    assert sent.status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(charge, as_, effects):
    invoice, bank = charge(47_00)
    effects.mark()
    sent = as_("anonymous").post(reverse("charge_accept"), {"line": bank.pk, "invoice": invoice.pk})
    assert sent.status_code == 302 and "login" in sent["Location"]
    assert effects.nothing_changed(), effects.changes()
