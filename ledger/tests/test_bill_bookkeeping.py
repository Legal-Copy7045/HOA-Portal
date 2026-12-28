"""An invoice payment typed by mistake is undone, a bill is closed for less
(review 2026-12-28, B1 and B2)."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from audit.models import AuditEvent
from comms.models import BoardNotice
from community.models import Role
from community.tests.factories import make_member
from core.models import FeatureSetting
from core.policy import SYSTEM, PermissionDenied
from ledger import accounting, payables
from ledger import services as ledger_services
from ledger.bankfeeds import matching, services, settle
from ledger.books import funds, journal
from ledger.books.models import Fund, PeriodClose
from ledger.models import AccountingSetup, BankTransaction
from operations import inspections, register, routine_bills, spending, use_charges
from operations import services as operations
from operations.models import Contract, ExpenseCategory, Invoice, InvoicePayment, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 2, 20)
DAY = datetime.date(2027, 1, 10)
END = datetime.date(2027, 1, 31)


@pytest.fixture
def w():
    for key in ("bank_feeds", "books", "reserves"):
        FeatureSetting.objects.create(key=key, enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 12, 31)
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    reserve = services.add_file_account(display_name="Reserve", actor=board)
    funds.save_account(reserve, fund=Fund.RESERVE, opening_balance_cents=5_000_000, actor=SYSTEM)
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(),
        "conn": conn,
        "reserve": reserve,
        "lawns": Vendor.objects.create(name="Bramblewick Lawns LLC (test)"),
        "ponds": Vendor.objects.create(name="Tanglefoot Ponds (test)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
    }


def bill(w, cents, *, vendor="lawns", number="B-1", fund="operating", accrue=True, **fields):
    invoice = Invoice.objects.create(
        vendor=w[vendor],
        number=number,
        invoice_date=DAY,
        amount_cents=cents,
        category=w["cat"],
        fund=fund,
        state="approved",
        entered_by=w["manager"],
        **fields,
    )
    if accrue:
        ledger_services.accrue_invoice(invoice, actor=SYSTEM)
    return invoice


def line(w, cents, text, *, on=datetime.date(2027, 1, 12), conn="conn"):
    return BankTransaction.objects.create(
        connection=w[conn],
        bank_id=f"bb{BankTransaction.objects.count()}",
        posted_on=on,
        amount_cents=cents,
        description=text,
        source="csv",
    )


def typed(w, invoice, cents, **fields):
    data = {"paid_on": DAY, "method": "ach", "amount_cents": cents, "actor": w["board"]}
    return operations.record_payment(invoice, **(data | fields))


def close(invoice, **fields):
    rest = invoice.amount_cents - operations.paid_cents(invoice)
    return operations.close_rest(invoice, **({"rest_cents": rest} | fields))


def close_january():
    PeriodClose.objects.create(
        kind="month",
        period="2027-01",
        starts_on=datetime.date(2027, 1, 1),
        ends_on=END,
        how="manual",
    )


def net(day, basis="accrual"):
    return journal.balances_as_of(day, basis).net


def balanced(day):
    for basis in ("accrual", "modified_cash"):
        by_fund: dict = {}
        for (fund, _account), cents in net(day, basis).items():
            by_fund[fund] = by_fund.get(fund, 0) + cents
        assert not any(by_fund.values()), basis


# --- B1: undo a payment typed on an invoice ------------------------------------------------


def test_a_payment_typed_on_the_wrong_invoice_is_undone_and_its_bank_line_free(w):
    wrong = bill(w, 48_000)
    right = bill(w, 48_000, vendor="ponds", number="P-9")
    payment = typed(w, wrong, 48_000)
    paid = line(w, -48_000, "ACH DEBIT TANGLEFOOT PONDS")
    # The nightly match may have taken the amount for it already.
    matching.confirm(paid, kind="payment", object_id=payment.pk, actor=SYSTEM)
    back = operations.undo_payment(payment, actor=w["board"])
    wrong.refresh_from_db()
    assert wrong.state == "approved" and operations.paid_cents(wrong) == 0
    assert (back.takes_back_id, back.paid_on, back.amount_cents) == (payment.pk, DAY, -48_000)
    assert not matching.active_matches().filter(transaction=paid).exists()
    # Neither waits for the bank, and the right bill takes the line.
    assert not [c for c in matching._open_items(FIXED_DAY) if c.kind == "payment"]
    assert not [i for i in journal.cash_items(FIXED_DAY) if i.kind == "payment"]
    settle.settle(paid, [right], actor=w["board"])
    totals = {r["vendor"].pk: r["total_cents"] for r in accounting.vendor_1099_totals(2027)}
    assert totals.get(w["ponds"].pk) == 48_000 and not totals.get(w["lawns"].pk)
    balanced(FIXED_DAY)


def test_a_payment_is_undone_once_and_the_invoice_can_then_be_voided(w):
    invoice = bill(w, 48_000)
    payment = typed(w, invoice, 48_000)
    back = operations.undo_payment(payment, actor=w["manager"])
    for one in (payment, back):
        with pytest.raises(operations.OperationsError, match="already undone"):
            operations.undo_payment(one, actor=w["board"])
    invoice.refresh_from_db()
    operations.void_approved(invoice, note="never ours", actor=w["board2"])
    assert net(FIXED_DAY).get((Fund.OPERATING, funds.PAYABLE_ACCOUNT), 0) == 0


def test_a_payment_in_a_closed_month_or_on_a_statement_stays(w):
    from ledger.models import BankReconciliation, ReconciledItem

    payment = typed(w, bill(w, 48_000), 48_000)
    rec = BankReconciliation.objects.create(
        statement_date=END,
        statement_balance_cents=0,
        book_balance_cents=0,
        outstanding_payments_cents=0,
        outstanding_deposits_cents=0,
        difference_cents=0,
        reconciled_by=w["board"],
    )
    ReconciledItem.objects.create(
        reconciliation=rec, kind="payment", object_id=payment.pk, amount_cents=-48_000
    )
    with pytest.raises(operations.OperationsError, match="reconciled statement"):
        operations.undo_payment(payment, actor=w["board"])
    other = typed(w, bill(w, 100, number="B-2"), 100)
    close_january()
    with pytest.raises(operations.OperationsError, match="January 2027 is closed"):
        operations.undo_payment(other, actor=w["board"])
    assert not InvoicePayment.objects.filter(amount_cents__lt=0).exists()


def test_a_payment_the_bank_line_recorded_is_undone_with_its_line(w):
    invoice = bill(w, 48_000)
    settle.settle(line(w, -48_000, "ACH BRAMBLEWICK LAWNS"), [invoice], actor=w["board"])
    with pytest.raises(operations.OperationsError, match="undo it there"):
        operations.undo_payment(invoice.payments.get(), actor=w["board"])


def test_undoing_takes_the_right_to_record(w):
    payment = typed(w, bill(w, 48_000), 48_000)
    with pytest.raises(PermissionDenied):
        operations.undo_payment(payment, actor=w["owner"])


def test_the_undo_button_on_the_invoice(w, client):
    invoice, other = bill(w, 48_000), bill(w, 700, number="B-2")
    payment, theirs = typed(w, invoice, 48_000), typed(w, other, 700)
    client.force_login(w["board"])
    page = reverse("invoice_detail", args=[invoice.pk])
    assert b"undo-typed-payment" in client.get(page).content
    url = reverse("invoice_action", args=[invoice.pk, "undo_payment"])
    client.force_login(w["owner"])
    for pk in (payment.pk, theirs.pk, 0):  # the same answer whether it exists or not
        assert client.post(url, {"payment": pk}).status_code in (403, 404)
    assert len({client.post(url, {"payment": pk}).status_code for pk in (payment.pk, 0)}) == 1
    client.force_login(w["board"])
    assert client.post(url, {"payment": theirs.pk}).status_code == 404  # another invoice's
    client.post(url, {"payment": payment.pk})
    invoice.refresh_from_db()
    assert invoice.state == "approved"
    after = client.get(page).content
    assert b"undo-typed-payment" not in after and b"Takes back a payment" in after


def told():
    return list(BoardNotice.objects.order_by("pk").values_list("subject", flat=True))


def own_vendor(w, invoice):
    """The board member is the vendor (the same email address)."""
    Vendor.objects.filter(pk=invoice.vendor_id).update(email=w["board"].email)
    return Invoice.objects.get(pk=invoice.pk)


def refusals(actor):
    return AuditEvent.objects.filter(actor=actor, action="policy.own_matter_refused").count()


def test_the_board_is_told_of_an_undone_payment_and_it_is_recorded(w):
    payment = typed(w, bill(w, 48_000), 48_000)
    operations.undo_payment(payment, actor=w["manager"])
    assert told() == ["Invoice payment undone"]
    body = BoardNotice.objects.get().body
    assert "$480.00" in body and "B-1" in body and "January 10" in body
    assert AuditEvent.objects.filter(
        actor=w["manager"], action__startswith="invoice.payment"
    ).exists()


def test_nobody_undoes_a_payment_on_their_own_bill(w, client):
    invoice = bill(w, 48_000)
    typed(w, invoice, 48_000)
    invoice = own_vendor(w, invoice)
    with pytest.raises(operations.OperationsError, match="somebody else undoes it"):
        operations.undo_payment(invoice.payments.get(), actor=w["board"])
    assert refusals(w["board"]) == 1 and told() == []
    client.force_login(w["board"])
    page = reverse("invoice_detail", args=[invoice.pk])
    assert b"undo-typed-payment" not in client.get(page).content
    client.force_login(w["board2"])
    assert b"undo-typed-payment" in client.get(page).content


# --- B2: close the rest of a part-paid bill -------------------------------------------------


def part_paid(w, **fields):
    """$1,300 approved, $1,200 paid by the bank line; January is then closed."""
    invoice = bill(w, 130_000, **fields)
    paid = line(w, -120_000, "ACH DEBIT BRAMBLEWICK LAWNS")
    settle.settle(paid, [invoice], actor=w["board"], part=True, note="Missed mowing")
    close_january()
    return invoice


def test_the_rest_of_a_part_paid_bill_is_closed_and_leaves_the_books(w):
    invoice = part_paid(w)
    before, january = net(FIXED_DAY), net(END)
    assert before[(Fund.OPERATING, funds.PAYABLE_ACCOUNT)] == -10_000
    closed = close(invoice, note="Credit, missed mowing", actor=w["board"])
    invoice.refresh_from_db()
    assert invoice.state == "paid" and closed.amount_cents == 10_000
    after = net(FIXED_DAY)
    assert after.get((Fund.OPERATING, funds.PAYABLE_ACCOUNT), 0) == 0
    assert after[(Fund.OPERATING, "5200 Landscaping")] == 120_000  # what was paid
    assert net(END) == january  # the closed month stands
    cash = [a for a in before if a[1].startswith("10")]
    assert cash and all(before[a] == after[a] for a in cash)
    balanced(FIXED_DAY)
    assert not settle.open_bills()
    assert not any(g.total for g in payables.aging(FIXED_DAY)["groups"])
    # Nobody received it: not on the 1099 worksheet, the register or a bank list.
    assert [r["total_cents"] for r in accounting.vendor_1099_totals(2027)] == [120_000]
    assert register.payments("2027-02") == []
    assert not [c for c in matching._open_items(FIXED_DAY) if c.kind == "payment"]


def test_the_rest_closed_by_mistake_is_owed_again_even_after_its_month_closed(w):
    invoice = part_paid(w)
    closed = close(invoice, note="Credit", actor=w["board"])
    PeriodClose.objects.create(
        kind="month",
        period="2027-02",
        starts_on=datetime.date(2027, 2, 1),
        ends_on=datetime.date(2027, 2, 28),
        how="manual",
    )
    march = datetime.date(2027, 3, 5)
    with time_machine.travel(datetime.datetime(2027, 3, 5, 17, tzinfo=datetime.UTC)):
        with pytest.raises(PermissionDenied):
            operations.undo_payment(closed, actor=w["manager"])  # closing was the board's
        back = operations.undo_payment(closed, actor=w["board2"])
    invoice.refresh_from_db()
    assert back.paid_on == march and invoice.state == "approved"
    assert [b.remaining for b in settle.open_bills()] == [10_000]
    assert net(march)[(Fund.OPERATING, funds.PAYABLE_ACCOUNT)] == -10_000


def test_who_may_close_the_rest_and_when(w):
    from operations.models import InvoicePayment as Payment

    invoice = part_paid(w)
    for actor in (w["manager"], w["owner"]):
        with pytest.raises(PermissionDenied):
            close(invoice, note="Credit", actor=actor)
    with pytest.raises(operations.OperationsError, match="Add a note"):
        close(invoice, note=" ", actor=w["board"])
    unpaid = bill(w, 500, number="B-7")
    with pytest.raises(operations.OperationsError, match="void it instead"):
        close(unpaid, note="Credit", actor=w["board"])
    # Never by the vendor.
    w["lawns"].email = w["board"].email
    w["lawns"].save()
    with pytest.raises(operations.OperationsError, match="another board member decides"):
        close(invoice, note="Credit", actor=w["board"])
    # And never typed as a payment.
    with pytest.raises(operations.OperationsError, match="payment method"):
        typed(w, unpaid, 500, method="less", paid_on=FIXED_DAY)
    assert not Payment.objects.filter(method="less").exists()


def test_the_vendor_never_reopens_their_own_bill(w):
    invoice = part_paid(w)
    closed = close(invoice, note="Credit", actor=w["board2"])
    own_vendor(w, invoice)
    with pytest.raises(operations.OperationsError, match="somebody else undoes it"):
        operations.undo_payment(InvoicePayment.objects.get(pk=closed.pk), actor=w["board"])
    assert refusals(w["board"]) == 1 and told() == ["Invoice closed for less"]
    operations.undo_payment(InvoicePayment.objects.get(pk=closed.pk), actor=w["board2"])
    assert told() == ["Invoice closed for less", "Invoice is owed again"]


def test_a_page_opened_before_another_payment_closes_nothing(w):
    invoice = part_paid(w)
    typed(w, invoice, 4_000, paid_on=FIXED_DAY)
    for seen in (10_000, None):
        with pytest.raises(operations.OperationsError, match=r"\$60.00 is open now"):
            operations.close_rest(invoice, rest_cents=seen, note="Credit", actor=w["board"])
    assert close(invoice, note="Cre\x00dit", actor=w["board"]).note == "Credit"


def test_the_closed_rest_counts_as_spent_nowhere(w):
    contract = Contract.objects.create(
        vendor=w["lawns"],
        title="Mowing (test)",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=130_000,
        starts_on=DAY,
        citation="Test",
        state="active",
        entered_by=w["manager"],
    )
    invoice = part_paid(w, contract=contract)
    now = lambda: (  # noqa: E731
        spending.contract_spent_cents(contract),
        routine_bills.year_spent(w["lawns"].pk, DAY),
        use_charges.now_owed([Invoice.objects.get(pk=invoice.pk)])[invoice.pk],
        inspections._spent(Invoice.objects.filter(pk=invoice.pk))["operating"],
    )
    assert now() == (130_000,) * 4
    closed = close(invoice, note="Credit", actor=w["board"])
    assert now() == (120_000,) * 4
    operations.undo_payment(closed, actor=w["board"])
    assert now() == (130_000,) * 4


def test_a_prepaid_bill_closed_for_less_costs_less_in_every_month_it_covers(w):
    """$1,200 for January to December, $900 paid: $75 a month in the end, not $100."""
    invoice = bill(w, 120_000, covers_from=datetime.date(2027, 1, 1), covers_months=12)
    typed(w, invoice, 90_000)
    close_january()
    january = net(END)
    closed = close(invoice, note="Corrected bill", actor=w["board"])
    cost, prepaid = (Fund.OPERATING, "5200 Landscaping"), (Fund.OPERATING, funds.PREPAID_ACCOUNT)
    assert net(END) == january and january[cost] == 10_000
    february = net(FIXED_DAY)
    assert february[cost] == 2 * 7_500 and february[prepaid] == 10 * 7_500
    assert february.get((Fund.OPERATING, funds.PAYABLE_ACCOUNT), 0) == 0
    december = net(datetime.date(2027, 12, 31))
    assert december[cost] == 90_000 and december.get(prepaid, 0) == 0
    balanced(FIXED_DAY)
    operations.undo_payment(closed, actor=w["board"])
    again = net(datetime.date(2027, 12, 31))
    assert again[cost] == 120_000 and again.get(prepaid, 0) == 0
    assert again[(Fund.OPERATING, funds.PAYABLE_ACCOUNT)] == -30_000


def test_a_prepaid_rest_taken_back_leaves_every_month_as_it_was_to_the_cent(w):
    start = datetime.date(2027, 2, 1)
    invoice = bill(w, 100_000, covers_from=start, covers_months=7)
    typed(w, invoice, 89_999)
    ends = [datetime.date(2027, month, 28) for month in range(2, 9)]
    before = [net(day) for day in ends]
    closed = close(invoice, note="Discount", actor=w["board"])
    operations.undo_payment(closed, actor=w["board"])
    for day, was in zip(ends, before, strict=True):
        assert {k: v for k, v in net(day).items() if v} == {k: v for k, v in was.items() if v}


def test_a_bill_the_accrual_books_never_had_closes_without_a_journal_line(w):
    invoice = bill(w, 130_000, accrue=False)
    typed(w, invoice, 120_000)
    before = net(FIXED_DAY)
    close(invoice, note="Discount", actor=w["board"])
    assert net(FIXED_DAY) == before


def test_closing_the_rest_on_the_invoice(w, client):
    invoice = part_paid(w)
    page = reverse("invoice_detail", args=[invoice.pk])
    client.force_login(w["manager"])
    assert b"invoice-close-rest" not in client.get(page).content
    client.force_login(w["board"])
    assert b"invoice-close-rest" in client.get(page).content
    client.post(
        reverse("invoice_action", args=[invoice.pk, "close_rest"]),
        {"note": "Credit", "rest": 10_000},
    )
    after = client.get(page).content.decode()
    assert "of it $100.00 closed without paying" in after and "invoice-close-rest" not in after
