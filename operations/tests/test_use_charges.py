# ruff: noqa: F811  (the shared fixture)
"""Vendors that charge the association's account as it uses them (D-USE-CHARGES): a charge
settles the oldest open invoices by itself within the board's tolerance, the difference in
the books on the same lines, and everything else waits for a person. Any vendor."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from core import conflicts
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from ledger.bankfeeds import settle
from ledger.books import coding
from ledger.models import BankSettlement
from ledger.tests.test_settle import DAY, bill, line, state, w  # noqa: F401
from operations import services, standing, use_charges, vendor_onboarding
from operations.models import Contract, ExpenseCategory, Invoice, InvoicePayment, VendorCharge

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
CHARGE = "ACH DEBIT BRAMBLEWICK LAWNS"


def on(w, *, vendor="lawns", charge=100_000, **tolerance):
    limits = {"charge_cents": charge, **tolerance}
    row = standing.propose(use_charges.KIND, limits=limits, vendor=w[vendor], actor=w["board"])
    return standing.approve(row.pk, actor=w["board2"])


def sent(w, cents, **over):
    """An approved invoice that is in the accrual books, as a real one is."""
    invoice = bill(w, cents, state="pending_approval", **over)
    Invoice.objects.filter(pk=invoice.pk).update(required_approvals=0)
    return services.INVOICE.apply(invoice, "approve", actor=SYSTEM)


def only() -> settle.Waiting:
    """Nothing settles by itself, and the one charge waits for a person."""
    assert use_charges.settle_waiting() == 0
    (row,) = settle.waiting()
    return row


def paid(vendor) -> int:
    return sum(p.amount_cents for p in InvoicePayment.objects.filter(invoice__vendor=vendor))


def test_the_owners_example_settles_by_itself(w):
    """$44.00 estimated, $44.64 charged, $1.00 tolerance (owner 2026-12-24)."""
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    charge = line(w, 44_64, CHARGE)
    coding.apply_rules()
    more = Invoice.objects.get(number=f"CHARGE-{charge.pk}")
    assert (state(invoice), more.state, more.amount_cents) == ("paid", "paid", 64)
    assert more.category == invoice.category and more.fund == invoice.fund
    assert paid(w["lawns"]) == 44_64  # what the bank took
    assert more.authorization.standing.kind == use_charges.KIND
    row = VendorCharge.objects.get()
    assert (row.expected_cents, row.charged_cents, row.accepted_by) == (44_00, 44_64, None)
    found = use_charges.outcome(invoice)
    assert (found.estimated_cents, found.charged_cents, found.difference_cents) == (4400, 4464, 64)
    assert settle.waiting() == [] and "0.64 more" in use_charges.recent()[0][1]
    event = AuditEvent.objects.get(action="vendor.charge_settled")
    assert event.actor is None and event.metadata["automatic"] is True
    with pytest.raises(AppendOnlyError):
        row.save()


def test_a_lower_charge_reduces_the_expense(w):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    line(w, 43_40, CHARGE)
    assert use_charges.settle_waiting() == 1
    assert state(invoice) == "void"
    again = Invoice.objects.get(number="B-1-charged")
    assert (again.state, again.amount_cents, again.category) == ("paid", 43_40, invoice.category)
    assert paid(w["lawns"]) == 43_40
    found = use_charges.outcome(invoice)
    assert (found.charged_cents, found.difference_cents) == (43_40, -60)
    assert use_charges.now_owed([invoice]) == {invoice.pk: 43_40}


@pytest.mark.parametrize(
    ("tolerance", "cents", "settles"),
    [
        ({"tolerance_cents": 1_00}, 45_00, True),
        ({"tolerance_cents": 1_00}, 45_01, False),
        ({"tolerance_percent": 5}, 46_20, True),
        ({"tolerance_percent": 5}, 46_21, False),
        ({"tolerance_percent": 5, "tolerance_cents": 1_00}, 45_01, False),  # the smaller
        ({}, 44_00, True),
        ({}, 44_01, False),
    ],
)
def test_the_edge_of_the_tolerance(w, tolerance, cents, settles):
    on(w, **tolerance)
    sent(w, 44_00)
    line(w, cents, CHARGE)
    assert use_charges.settle_waiting() == int(settles)
    assert len(settle.waiting()) == int(not settles)


def test_one_charge_for_several_lines_is_split_to_the_cent(w):
    on(w, tolerance_cents=1_50)
    other = ExpenseCategory.objects.create(code="5210", name="Ponds")
    first, second = sent(w, 10_00), sent(w, 20_00, number="B-2")
    Invoice.objects.filter(pk=second.pk).update(category=other)
    third = sent(w, 3_33, number="B-3", day=DAY + datetime.timedelta(days=1))
    charge = line(w, 34_34, CHARGE)
    assert use_charges.settle_waiting() == 1
    row = VendorCharge.objects.get()
    shares = {b.invoice_id: b.charged_cents - b.estimated_cents for b in row.bills.all()}
    assert shares == {first.pk: 30, second.pk: 61, third.pk: 10}
    more = Invoice.objects.filter(number__startswith=f"CHARGE-{charge.pk}")
    assert dict(more.values_list("category_id", "amount_cents")) == {w["cat"].pk: 40, other.pk: 61}
    assert paid(w["lawns"]) == 34_34


def test_the_oldest_invoices_come_first_and_charges_in_order(w):
    on(w, tolerance_cents=50)
    old = sent(w, 10_00, day=DAY - datetime.timedelta(days=3))
    new = sent(w, 30_00, number="B-2")
    line(w, 30_10, CHARGE, day=13)
    line(w, 10_00, CHARGE, day=12)
    assert use_charges.settle_waiting() == 2
    assert state(old) == state(new) == "paid"


def test_outside_the_tolerance_a_board_member_decides(w, client):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    charge = line(w, 46_00, CHARGE)
    row = only()
    assert row.expected == 44_00 and "more than the board allows" in row.why
    assert any("bank payment" in i.title for i in items_for(w["board"]))
    client.force_login(w["board"])
    page = client.get(reverse("invoices")).content.decode()
    assert "Expected $44.00, the bank took $46.00" in page and "Accept the difference" in page
    client.post(reverse("charge_accept"), {"line": charge.pk, "invoice": invoice.pk})
    got = VendorCharge.objects.get()
    assert (got.accepted_by, got.approval) == (w["board"], None)
    more = Invoice.objects.get(number=f"CHARGE-{charge.pk}")
    assert more.amount_cents == 2_00 and more.authorization.person == w["board"]
    assert settle.waiting() == [] and paid(w["lawns"]) == 46_00


def test_a_person_may_pick_other_invoices(w, client):
    on(w)
    day = DAY - datetime.timedelta(days=20)  # not from the days just before the charge
    first, second = sent(w, 10_00, day=day), sent(w, 20_00, number="B-2", day=day)
    charge = line(w, 20_00, CHARGE)
    row = only()
    assert "an older one is still open" in row.why and len(row.others) == 2
    client.force_login(w["board"])
    assert "It paid other invoices" in client.get(reverse("invoices")).content.decode()
    client.post(reverse("charge_accept"), {"line": charge.pk, "invoice": second.pk})
    assert (state(first), state(second)) == ("approved", "paid")


def test_who_may_accept(w, client, monkeypatch):
    on(w)
    invoice = sent(w, 44_00)
    charge = line(w, 46_00, CHARGE)
    for who in ("manager", "owner"):
        with pytest.raises(PermissionDenied):
            use_charges.accept(charge, [invoice.pk], actor=w[who])
    assert all(not r.accept_url for r in settle.page(w["manager"]))
    assert "Accept the difference" not in _page(client, w["manager"])
    monkeypatch.setattr(conflicts, "is_own", lambda user, obj: user == w["board"])
    with pytest.raises(ValueError):
        use_charges.accept(charge, [invoice.pk], actor=w["board"])
    assert not BankSettlement.objects.exists()


def _page(client, user) -> str:
    client.force_login(user)
    return client.get(reverse("invoices")).content.decode()


def test_a_foreign_line_or_invoice_is_refused(w, client):
    on(w)
    sent(w, 44_00)
    other = sent(w, 10_00, vendor="ponds", number="P-1")
    mine = Invoice.objects.get(number="B-1")
    charge = line(w, 46_00, CHARGE)
    for ids in ([], [999_999], [mine.pk, other.pk]):
        with pytest.raises(use_charges.ChargeError):
            use_charges.accept(charge, ids, actor=w["board"])
    # Only this vendor's own charge: another payment never becomes its cost.
    away = line(w, 90_00, "ACH DEBIT TANGLEFOOT PONDS", day=13)
    with pytest.raises(use_charges.ChargeError, match="not a charge of"):
        use_charges.accept(away, [mine.pk], actor=w["board"])
    client.force_login(w["board"])
    assert client.post(reverse("charge_accept"), {"line": 999_999}).status_code == 404


def test_a_difference_that_needs_two_approvals_is_not_accepted_by_one(w, monkeypatch):
    from core import approval_rules

    on(w)
    invoice = sent(w, 44_00)
    charge = line(w, 90_00, CHARGE)
    monkeypatch.setattr(approval_rules, "approvals_needed", lambda key, cents=None: 2)
    with pytest.raises(use_charges.ChargeError, match="two approvals"):
        use_charges.accept(charge, [invoice.pk], actor=w["board"])


def test_two_sets_that_fit_wait(w):
    on(w, tolerance_cents=5_00)
    sent(w, 40_00)
    sent(w, 3_00, number="B-2")
    line(w, 42_00, CHARGE)
    assert "More than one set" in only().why


def test_one_more_small_letter_that_also_fits_does_not_stop_it(w):
    on(w, tolerance_cents=1_00)
    first, second = sent(w, 1_06), sent(w, 1_06, number="B-2")
    line(w, 1_16, CHARGE)  # $0.10 off the first, $0.96 off both
    assert use_charges.settle_waiting() == 1
    assert (state(first), state(second)) == ("paid", "approved")


def test_the_exact_sum_wins_over_a_near_one(w):
    on(w, tolerance_cents=5_00)
    first, second = sent(w, 40_00), sent(w, 3_00, number="B-2")
    line(w, 40_00, CHARGE)
    assert use_charges.settle_waiting() == 1
    assert (state(first), state(second)) == ("paid", "approved")


def test_an_invoice_not_approved_yet_waits_and_then_settles(w):
    on(w, tolerance_cents=1_00)
    invoice = bill(w, 44_00, state="pending_approval")
    line(w, 44_64, CHARGE)
    row = only()
    assert "B-1 is not approved yet" in row.blocked and not row.accept_url
    Invoice.objects.filter(pk=invoice.pk).update(required_approvals=0)
    services.INVOICE.apply(invoice, "approve", actor=SYSTEM)
    assert use_charges.settle_waiting() == 1


def test_no_invoice_over_the_limit_an_unsure_name_and_money_back_wait(w):
    on(w, charge=50_00, tolerance_cents=1_00)
    line(w, 12_00, CHARGE)
    assert "Nothing from Bramblewick Lawns LLC (test) is waiting" in only().why
    over = sent(w, 60_00)
    line(w, 60_00, CHARGE, day=13)
    line(w, 60_00, "ZELLE MORGAN REED BRAMBLEWICK LAWNS", day=14)
    line(w, -5_00, CHARGE, day=15)
    assert use_charges.settle_waiting() == 0 and state(over) == "approved"
    rows = {r.line.posted_on.day: r for r in settle.waiting()}
    assert "Over the $50.00 limit" in rows[13].why
    assert rows[14].why and rows[14].expected is None and rows[14].accept_url
    assert "Money back from Bramblewick" in rows[15].blocked


def test_the_same_charge_again_may_be_a_mistake(w, client):
    on(w)
    sent(w, 44_00)
    line(w, 44_00, CHARGE)
    assert use_charges.settle_waiting() == 1
    line(w, 44_00, CHARGE, day=13)
    assert "it may have charged twice" in only().why
    assert "charged twice" in _page(client, w["board"])


def test_undone_goes_back_and_never_settles_by_itself_again(w):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    charge = line(w, 44_64, CHARGE)
    use_charges.settle_waiting()
    settle.undo(BankSettlement.objects.get(), actor=w["board"])
    more = Invoice.objects.get(number=f"CHARGE-{charge.pk}")
    assert (state(invoice), more.state) == ("approved", "void")
    assert use_charges.outcome(invoice) is None
    row = only()
    assert "undone" in row.why
    use_charges.accept(charge, [invoice.pk], actor=w["board"])
    assert state(invoice) == "paid" and paid(w["lawns"]) == 44_64
    assert Invoice.objects.filter(number=f"CHARGE-{charge.pk}-2", state="paid").exists()
    assert use_charges.outcome(invoice).charged_cents == 44_64


def test_a_lower_charge_undone_then_settled_again_is_followed(w):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    charge = line(w, 43_40, CHARGE)
    use_charges.settle_waiting()
    settle.undo(BankSettlement.objects.get(), actor=w["board"])
    assert state(invoice) == "void"
    assert use_charges.now_owed([invoice]) == {invoice.pk: 43_40}
    again = Invoice.objects.get(number="B-1-charged")
    assert state(again) == "approved"
    use_charges.accept(charge, [again.pk], actor=w["board"])
    found = use_charges.outcome(invoice)
    assert (found.estimated_cents, found.charged_cents) == (44_00, 43_40)


def test_a_lower_charge_undone_on_a_later_day_still_finds_its_invoice(w):
    on(w, tolerance_cents=1_00)
    sent(w, 44_00)
    charge = line(w, 43_40, CHARGE, day=12)
    with time_machine.travel(datetime.datetime(2026, 6, 18, 16, tzinfo=datetime.UTC), tick=False):
        use_charges.settle_waiting()
        settle.undo(BankSettlement.objects.get(), actor=w["board"])
        row = only()
        again = Invoice.objects.get(number="B-1-charged")
        assert again.invoice_date.day == 18 and [b.invoice for b in row.together] == [again]
        use_charges.accept(charge, [again.pk], actor=w["board"])
    assert state(again) == "paid"


def test_an_invoice_entered_again_keeps_its_contract(w):
    on(w, tolerance_cents=1_00)
    contract = Contract.objects.create(
        vendor=w["lawns"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=100_00,
        starts_on=DAY.replace(day=1),
        citation="2026-01",
        state="active",
        entered_by=w["board"],
    )
    invoice = sent(w, 44_00)
    Invoice.objects.filter(pk=invoice.pk).update(contract=contract, contract_period="2026-06")
    line(w, 43_40, CHARGE)
    assert use_charges.settle_waiting() == 1
    again = Invoice.objects.get(number="B-1-charged")
    assert (again.contract, again.contract_period) == (contract, "2026-06")


def test_a_part_paid_invoice_counts_whole(w):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 100_00)
    services.record_payment(
        invoice, paid_on=DAY, method="ach", amount_cents=40_00, actor=w["board"], note="part"
    )
    line(w, 60_50, CHARGE)
    assert use_charges.settle_waiting() == 1
    assert use_charges.outcome(invoice).charged_cents == 100_50
    assert use_charges.now_owed([invoice]) == {invoice.pk: 100_50}


def test_a_difference_the_boards_approval_does_not_carry_waits(w, monkeypatch):
    """Somebody behind the automation has an interest in the vendor since."""
    on(w, tolerance_cents=1_00)
    sent(w, 44_00)
    line(w, 44_64, CHARGE)
    with monkeypatch.context() as m:
        m.setattr(services, "own_interest", lambda user, invoice: "It is their own")
        assert "needs a board member's approval" in only().why
    assert use_charges.settle_waiting() == 1


def test_part_paid_invoices_are_not_corrected(w):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    services.record_payment(
        invoice, paid_on=DAY, method="ach", amount_cents=4_00, actor=w["board"], note="part"
    )
    charge = line(w, 39_50, CHARGE)
    assert "part paid" in only().why
    with pytest.raises(use_charges.ChargeError, match="part paid"):
        use_charges.accept(charge, [invoice.pk], actor=w["board"])
    assert state(invoice) == "approved" and not VendorCharge.objects.exists()


def test_one_the_portal_could_not_settle_is_shown_after_a_day(w, monkeypatch):
    on(w, tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    charge = line(w, 44_64, CHARGE)

    def broken(*args, **kwargs):
        raise use_charges.ChargeError("no")

    with monkeypatch.context() as m:
        m.setattr(use_charges, "_settle", broken)
        assert use_charges.settle_waiting() == 0
    assert settle.waiting() == []  # new today: the night's run tries again
    with time_machine.travel(timezone.now() + datetime.timedelta(days=2)):
        row = only_shown()
        assert "has not settled it yet" in row.why and row.accept_url
        use_charges.accept(charge, [invoice.pk], actor=w["board"])
    assert state(invoice) == "paid" and settle.waiting() == []


def only_shown() -> settle.Waiting:
    (row,) = settle.waiting()
    return row


def test_off_or_another_vendor_nothing_changes(w):
    row = on(w, vendor="ponds", tolerance_cents=1_00)
    invoice = sent(w, 44_00)
    line(w, 44_64, CHARGE)
    assert use_charges.settle_waiting() == 0 and state(invoice) == "approved"
    assert "amount differs" in settle.waiting()[0].why.lower()  # the general matching has it
    sent(w, 10_00, vendor="ponds", number="P-1")
    line(w, 10_00, "ACH DEBIT TANGLEFOOT PONDS")
    standing.stop(row.pk, actor=w["board"])
    assert use_charges.settle_waiting() == 0
    assert settle.settle_waiting() == 1  # exact: the general automation takes it


def test_a_blocked_vendor_or_a_closed_month_waits(w, monkeypatch):
    on(w, tolerance_cents=1_00)
    sent(w, 44_00)
    line(w, 44_64, CHARGE)
    monkeypatch.setattr(vendor_onboarding, "invoice_block_reason", lambda v: "Not approved yet.")
    assert only().blocked == "Not approved yet."


def test_the_limits(w):
    was = {"charge_cents": 100_00, "tolerance_percent": 5, "tolerance_cents": 1_00}
    loosens = use_charges.loosens
    assert not loosens(was, was)
    assert loosens(was, {**was, "charge_cents": 100_01})
    assert loosens(was, {**was, "tolerance_percent": 6})
    assert loosens(was, {**was, "tolerance_cents": 1_01})
    assert loosens(was, {"charge_cents": 100_00, "tolerance_cents": 1_00})
    assert loosens(was, {"charge_cents": 100_00, "tolerance_percent": 5})
    assert not loosens(was, {"charge_cents": 100_00})
    assert not loosens(was, {"charge_cents": 50_00, "tolerance_percent": 5, "tolerance_cents": 90})
    # A lower percent reaches further when the dollars rise: a $250 invoice, a $100 charge.
    assert loosens(
        {"charge_cents": 100_00, "tolerance_percent": 100, "tolerance_cents": 100_00},
        {"charge_cents": 100_00, "tolerance_percent": 80, "tolerance_cents": 200_00},
    )
    assert not loosens({"charge_cents": 9, "tolerance_cents": 5}, {**was, "charge_cents": 9})


def test_the_treasurer_sets_the_tolerance_within_the_boards_maximum(w):
    row = on(w, tolerance_cents=5_00)
    standing.set_tolerances(row.pk, {"tolerance_cents": 50}, actor=w["board"])
    sent(w, 44_00)
    line(w, 44_64, CHARGE)
    assert only().expected == 44_00


def test_these_invoices_are_not_on_the_list_to_pay(w):
    def to_pay():
        return [i.title for i in items_for(w["board"]) if "to pay" in i.title]

    invoice = sent(w, 44_00)
    assert to_pay()
    on(w)
    assert not to_pay()
    old = timezone.localdate() - datetime.timedelta(days=use_charges.UNPAID_DAYS + 1)
    Invoice.objects.filter(pk=invoice.pk).update(invoice_date=old)
    assert to_pay()
