"""Bank lines that pay approved bills (D-BILL-SETTLE): a clear fit records the payment,
anything else waits for a person, and a wrong one can be taken back."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import conflicts
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import accounting
from ledger.bankfeeds import imports, matching, reversal, services, settle
from ledger.bankfeeds.models import ImportBatch
from ledger.bankfeeds.settle import SettleError
from ledger.books import coding, funds
from ledger.books.models import Fund, GLCategory, GLEntry, PeriodClose
from ledger.models import AccountingSetup, BankMatch, BankSettlement, BankTransaction
from ledger.tests.test_import_safety import _commit, _import
from operations import services as operations
from operations import standing
from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
DAY = datetime.date(2026, 6, 10)


@pytest.fixture
def w():
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.create(key=key, enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2025, 12, 31)
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    reserve = services.add_file_account(display_name="Reserve", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    funds.save_account(reserve, fund=Fund.RESERVE, opening_balance_cents=0, actor=SYSTEM)
    out = {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
        "conn": conn,
        "reserve": reserve,
        "lawns": Vendor.objects.create(name="Bramblewick Lawns LLC (test)"),
        "ponds": Vendor.objects.create(name="Tanglefoot Ponds (test)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
    }
    out["row"] = standing.propose(settle.KIND, limits={}, actor=board)
    standing.approve(out["row"].pk, actor=out["board2"])
    return out


def bill(w, cents=50_000, *, vendor="lawns", number="B-1", day=DAY, state="approved"):
    return Invoice.objects.create(
        vendor=w[vendor],
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=w["cat"],
        state=state,
        entered_by=w["manager"],
    )


def line(w, cents=50_000, text="ACH DEBIT BRAMBLEWICK LAWNS", *, conn="conn", day=12, check=""):
    return BankTransaction.objects.create(
        connection=w[conn],
        bank_id=f"st{BankTransaction.objects.count()}",
        posted_on=DAY.replace(day=day),
        amount_cents=-cents,
        description=text,
        check_number=check,
        source="csv",
    )


def state(invoice) -> str:
    invoice.refresh_from_db()
    return invoice.state


def held(words: str) -> settle.Waiting:
    """Nothing is recorded, and the one line waits for a person with this reason."""
    assert settle.settle_waiting() == 0
    assert not InvoicePayment.objects.exists()
    (row,) = settle.waiting()
    assert words in row.why
    return row


# --- By itself ---------------------------------------------------------------------


def test_one_line_that_fits_one_bill_is_its_payment(w):
    invoice, paid = bill(w), line(w)
    assert settle.settle_waiting() == 1
    assert state(invoice) == "paid"
    payment = invoice.payments.get()
    assert (payment.paid_on, payment.amount_cents, payment.recorded_by) == (
        paid.posted_on,
        50_000,
        None,
    )
    match = BankMatch.objects.get()
    assert (match.kind, match.object_id, match.transaction) == ("payment", payment.pk, paid)
    event = AuditEvent.objects.get(action="bank_feed.bill_paid")
    assert event.actor is None and event.metadata["automatic"] is True
    assert "BRAMBLEWICK" not in str(event.metadata)
    assert settle.waiting() == [] and settle.settle_waiting() == 0
    assert invoice.number in settle.recent()[0][1]


def test_all_of_a_vendors_open_bills_paid_together(w):
    bills = [bill(w, c, number=f"B-{c}") for c in (10_000, 20_000, 30_000)]
    line(w, 60_000)
    assert settle.settle_waiting() == 1
    assert {state(b) for b in bills} == {"paid"}
    assert BankMatch.objects.count() == 3
    assert BankSettlement.objects.get().items.count() == 3


def test_the_import_records_it_before_a_rule_books_the_cost_twice(w):
    invoice = bill(w)
    data = b"Date,Description,Amount\n2026-06-12,ACH DEBIT BRAMBLEWICK LAWNS,-500.00\n"
    _commit(w, _import(w, data))
    coding.apply_rules()
    assert state(invoice) == "paid" and not GLEntry.objects.exists()


def test_the_words_a_person_matched_before_are_remembered(w):
    first = bill(w, 41_000, number="B-1")
    old = line(w, 41_000, "ACH DEBIT BWL GRASSCO 0091", day=11)
    held("doesn't clearly name the vendor")
    settle.settle(old, [first], actor=w["board"])
    second = bill(w, 42_000, number="B-2")
    line(w, 42_000, "ACH DEBIT BWL GRASSCO 0107")
    assert settle.settle_waiting() == 1
    assert state(second) == "paid"


def test_a_check_keeps_its_number(w):
    invoice = bill(w)
    line(w, text="CHECK 1042 BRAMBLEWICK LAWNS", check="1042")
    settle.settle_waiting()
    payment = invoice.payments.get()
    assert (payment.method, payment.reference) == ("check", "1042")


# --- For a person ----------------------------------------------------------------------


def test_another_amount_waits(w):
    bill(w)
    paid = line(w, 48_000)
    row = held("The amount differs: $500.00 is open")
    assert [b.invoice.number for b in row.part] == ["B-1"]
    assert settle.held_for_person() == {paid.pk}


def test_two_bills_that_fit_wait(w):
    bill(w)
    bill(w, number="B-2")
    line(w)
    assert len(held("More than one of this vendor's bills").choices) == 2


def test_two_lines_that_fit_one_bill_wait(w):
    bill(w)
    line(w)
    line(w, day=14)
    assert settle.settle_waiting() == 0
    rows = settle.waiting()
    assert len(rows) == 2 and all("paid twice" in r.why for r in rows)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("ACH DEBIT TANGLEFOOT PONDS", "the bank line names Tanglefoot Ponds"),
        ("ACH DEBIT 99120", "doesn't clearly name the vendor"),
        ("ACH DEBIT LAWNS LLC", "doesn't clearly name the vendor"),
    ],
)
def test_a_line_naming_another_vendor_or_nobody_waits(w, text, why):
    bill(w)
    line(w, text=text)
    held(why)


def test_part_of_a_name_waits_until_a_person_matched_it_once(w):
    w["lawns"] = Vendor.objects.create(name="Smith Tree Service")
    bill(w, 30_000)
    paid = line(w, 30_000, "ZELLE TO JOHN SMITH")
    row = held("only part of this vendor's name")
    settle.settle(paid, [row.choices[0].invoice], actor=w["board"])
    bill(w, 31_000, number="B-2")
    line(w, 31_000, "ZELLE TO JOHN SMITH", day=14)
    assert settle.settle_waiting() == 1


def why_waits() -> str:
    assert settle.settle_waiting() == 0
    return settle.waiting()[0].why


def test_words_that_dont_say_who_was_paid_are_never_learned(w):
    bill(w, 30_000)
    paid = line(w, 30_000, "SHARE DRAFT 1021")
    row = held("doesn't clearly name the vendor")
    settle.settle(paid, [row.choices[0].invoice], actor=w["board"])
    bill(w, 31_000, number="B-2")
    line(w, 31_000, "SHARE DRAFT 1034", day=14)
    assert "doesn't clearly name the vendor" in why_waits()


def test_learned_words_wait_when_another_vendors_bill_fits_too(w):
    bill(w, 30_000)
    paid = line(w, 30_000, "PAYEE QUILLFEATHER 77")
    settle.settle(paid, [settle.waiting()[0].choices[0].invoice], actor=w["board"])
    bill(w, 31_000, number="B-2")
    w["other"] = Vendor.objects.create(name="Pretend Roofing (test)")
    other = bill(w, 31_000, number="R-1", vendor="other")
    line(w, 31_000, "PAYEE QUILLFEATHER 78", day=14)
    assert "only part of this vendor's name" in why_waits()
    Invoice.objects.filter(pk=other.pk).update(state="void")
    assert settle.settle_waiting() == 1


def test_a_line_above_the_open_bill_is_kept_from_the_coding_rules(w):
    """Say a late fee was added: a rule would book the whole cost again."""
    bill(w, 10_000)
    above = line(w, 10_300)
    row = held("The amount differs: $100.00 is open")
    assert not row.bills and row.named_open_bill()
    assert above.pk in settle.held_for_person()


def test_a_bill_that_cant_be_paid_leaves_the_others(w, monkeypatch):
    first, second = bill(w), bill(w, number="B-2")
    line(w)
    monkeypatch.setattr(
        operations, "payment_block_reason", lambda i: "Not now." if i.pk == first.pk else ""
    )
    row = held("More than one of this vendor's bills")
    assert [b.invoice for b in row.choices] == [second] and not row.blocked


def test_a_vendor_with_no_approved_bill_waits(w):
    bill(w, state="pending_approval")
    line(w)
    row = held("No approved bill from Bramblewick Lawns")
    assert not row.named_open_bill()


def test_money_in_another_account_and_unrelated_lines_are_left(w):
    bill(w)
    line(w, conn="reserve")
    line(w, -50_000)
    line(w, 1_200, "ACH DEBIT 5512")
    assert settle.settle_waiting() == 0 and settle.waiting() == []


def test_an_old_line_is_not_this_bills_payment(w):
    bill(w, day=DAY.replace(day=25))
    line(w, day=2)
    held("dated long before or after")


def test_a_bill_the_bank_paid_before_it_arrived_is_pointed_out(w):
    """A vendor that takes its money from the bank: the line is an expense already."""
    from operations import bills

    paid = line(w, day=11)
    coding.code_line(paid, GLCategory.objects.get(key="insurance"), actor=w["board"])
    asked = {"number": "B-9", "amount_cents": 50_000, "invoice_date": DAY}

    def booked(vendor="lawns", **over):
        found = bills.possible_duplicates(vendor=w[vendor], **{**asked, **over})
        return [d.pk for d in found if d.kind == "booked"]

    assert booked() == [paid.pk]
    (caution,) = [
        c
        for c in bills.typed_warnings(vendor=w["lawns"], user=w["board"], **asked)
        if "The bank paid" in c.text
    ]
    assert "$500.00 on Jun 11, 2026" in caution.text and caution.group == bills.DUPLICATE
    assert not booked("ponds") and not booked(amount_cents=50_001)
    assert not booked(invoice_date=DAY.replace(month=9))
    coding.uncode(coding.coded_entries().get(), reason="wrong line", actor=w["board"])
    assert not booked()


def close_june():
    PeriodClose.objects.create(
        kind="month",
        period="2026-06",
        starts_on=datetime.date(2026, 6, 1),
        ends_on=datetime.date(2026, 6, 30),
        how="manual",
    )


def test_a_closed_month_takes_nothing(w):
    invoice, paid = bill(w), line(w)
    close_june()
    assert settle.settle_waiting() == 0
    (row,) = settle.waiting()
    assert "closed month" in row.blocked  # so the page offers no button that is refused
    with pytest.raises(SettleError):
        settle.settle(paid, [invoice], actor=w["board"])
    assert state(invoice) == "approved"


def test_off_does_nothing(w):
    bill(w)
    line(w)
    standing.stop(w["row"].pk, actor=w["board"])
    assert settle.settle_waiting() == 0
    assert settle.waiting() == [] and settle.held_for_person() == set()


def test_a_vendor_with_its_own_matcher_is_left_to_it(w, monkeypatch):
    bill(w)
    paid = line(w)
    monkeypatch.setattr(settle, "OWN_MATCHERS", ("ledger.tests.test_settle.every_line",))
    assert settle.settle_waiting() == 0 and settle.waiting() == []
    assert paid.pk in every_line([paid])


def every_line(lines) -> set[int]:
    return {x.pk for x in lines}


def one_row() -> list[settle.Waiting]:
    (invoice,), (paid,) = Invoice.objects.all(), BankTransaction.objects.all()
    return [
        settle.Waiting(
            paid,
            why="Over the tolerance (test).",
            together=[settle.Bill(invoice, invoice.amount_cents)],
            expected=invoice.amount_cents,
            accept_url="/accept/",
        )
    ]


def test_its_exceptions_are_in_the_same_list_even_with_this_one_off(w, client, monkeypatch):
    bill(w)
    paid = line(w, 52_000)
    monkeypatch.setattr(settle, "OWN_MATCHERS", ("ledger.tests.test_settle.every_line",))
    monkeypatch.setattr(settle, "MORE_ROWS", ("ledger.tests.test_settle.one_row",))
    standing.stop(w["row"].pk, actor=w["board"])
    client.force_login(w["board"])
    page = client.get("/finance/invoices/").content.decode()
    assert "Expected $500.00, the bank took $520.00" in page and 'action="/accept/"' in page
    assert len(settle.my_items(w["board"])) == 1
    assert settle.elsewhere([paid]) == {paid.pk}  # and no coding rule books it
    monkeypatch.setattr(conflicts, "own_matter", lambda user, obj, **k: user == w["board"])
    assert settle.page(w["board"])[0].accept_url == ""


# --- A person records it ------------------------------------------------------------------


def test_a_part_payment_needs_a_note(w):
    invoice, paid = bill(w), line(w, 20_000)
    with pytest.raises(SettleError, match="don't add up"):
        settle.settle(paid, [invoice], actor=w["board"])
    with pytest.raises(SettleError, match="Add a note"):
        settle.settle(paid, [invoice], actor=w["board"], part=True)
    settle.settle(paid, [invoice], actor=w["board"], part=True, note="First half")
    assert state(invoice) == "approved" and operations.paid_cents(invoice) == 20_000
    line(w, 30_000, day=20)  # what is left
    assert settle.settle_waiting() == 1
    assert state(invoice) == "paid"


def test_what_is_never_settled(w):
    good, other = bill(w), bill(w, 10_000, vendor="ponds", number="T-1")
    unapproved = bill(w, number="B-9", state="submitted")
    paid = line(w, 60_000)
    for invoices, words in (
        ([], "Choose the invoice"),
        ([good, other], "one vendor"),
        ([unapproved], "Only approved invoices"),
    ):
        with pytest.raises(SettleError, match=words):
            settle.settle(paid, invoices, actor=w["board"])
    with pytest.raises(SettleError, match="Only money paid out"):
        settle.settle(line(w, -50_000), [good], actor=w["board"])
    with pytest.raises(SettleError, match="primary operating account"):
        settle.settle(line(w, conn="reserve"), [good], actor=w["board"])
    assert not InvoicePayment.objects.exists() and not BankSettlement.objects.exists()


def test_a_line_pays_once(w):
    first, second, paid = bill(w), bill(w, number="B-2"), line(w)
    settle.settle(paid, [first], actor=w["board"])
    with pytest.raises(SettleError, match="already matched"):
        settle.settle(paid, [second], actor=w["board"])


def test_an_owner_may_not(w, client):
    invoice, paid = bill(w), line(w)
    with pytest.raises(PermissionDenied):
        settle.settle(paid, [invoice], actor=w["owner"])
    client.force_login(w["owner"])
    sent = {"action": "pay", "line": paid.pk, "invoice": invoice.pk}
    assert client.post("/finance/accounting/bank/match/", sent).status_code in (403, 404)
    assert settle.page(w["owner"]) == [] and settle.my_items(w["owner"]) == []
    assert state(invoice) == "approved"


def test_a_persons_own_matter_is_refused(w, monkeypatch):
    invoice, paid = bill(w), line(w, 48_000)
    monkeypatch.setattr(conflicts, "own_matter", lambda user, obj, **k: user == w["board"])
    monkeypatch.setattr(conflicts, "is_own", lambda user, obj, **k: user == w["board"])
    with pytest.raises(SettleError):
        settle.settle(paid, [invoice], actor=w["board"], part=True, note="First half")
    assert settle.page(w["board"])[0].part == []
    assert settle.page(w["board2"])[0].part


# --- Taking it back ---------------------------------------------------------------------------


def test_undone_the_bill_waits_again_and_the_portal_leaves_the_line(w):
    invoice, paid = bill(w), line(w)
    settle.settle_waiting()
    settle.undo(BankSettlement.objects.get(), actor=w["board"])
    assert state(invoice) == "approved" and operations.paid_cents(invoice) == 0
    assert not matching.active_matches().exists()
    assert paid.pk in {x.pk for x in coding.unhandled_lines()}
    assert settle.settle_waiting() == 0
    (row,) = settle.waiting()
    assert "undone" in row.why
    # Neither the payment nor its reversal waits for the bank.
    assert accounting.uncleared(datetime.date(2026, 6, 30))["payments"] == []
    with pytest.raises(SettleError, match="already undone"):
        settle.undo(BankSettlement.objects.filter(undoes=None).get(), actor=w["board"])
    settle.settle(paid, [invoice], actor=w["board"])  # a person still may
    assert state(invoice) == "paid"


def test_undoing_one_match_takes_back_the_whole_payment(w):
    bills = [bill(w, c, number=f"B-{c}") for c in (10_000, 20_000)]
    line(w, 30_000)
    settle.settle_waiting()
    matching.undo(BankMatch.objects.first(), actor=w["board"])
    assert {state(b) for b in bills} == {"approved"}
    assert not matching.active_matches().exists()


def test_a_closed_month_keeps_its_payment(w):
    invoice = bill(w)
    line(w)
    settle.settle_waiting()
    close_june()
    with pytest.raises(SettleError):
        settle.undo(BankSettlement.objects.get(), actor=w["board"])
    assert state(invoice) == "paid"


def test_reversing_a_wrong_statement_takes_back_its_payments(w):
    invoice = bill(w)
    data = b"Date,Description,Amount\n2026-06-12,ACH DEBIT BRAMBLEWICK LAWNS,-500.00\n"
    imp = _import(w, data)
    imports.commit(imp, actor=w["manager"])
    settle.settle_waiting()
    assert state(invoice) == "paid"
    reversal.reverse(
        ImportBatch.objects.get(statement=imp), reason="Wrong statement imported", actor=w["board"]
    )
    assert state(invoice) == "approved" and operations.paid_cents(invoice) == 0
    assert settle.waiting() == []


def test_the_records_never_change(w):
    bill(w)
    line(w)
    settle.settle_waiting()
    done = BankSettlement.objects.get()
    done.note = "changed"
    with pytest.raises(AppendOnlyError):
        done.save()
    for sql in ("DELETE FROM ledger_banksettlement", "DELETE FROM ledger_banksettlementitem"):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql)


# --- The pages ----------------------------------------------------------------------------------


def test_invoices_and_my_items_show_what_waits(w, client):
    invoice, paid = bill(w), line(w, 20_000)
    client.force_login(w["board"])
    page = client.get("/finance/invoices/").content.decode()
    assert f"bank-payment-{paid.pk}" in page and "The amount differs" in page
    (item,) = settle.my_items(w["board"])
    assert "1 bank payment to check" in str(item)
    client.post(
        "/finance/accounting/bank/match/",
        {"action": "pay", "line": paid.pk, "invoice": invoice.pk, "part": 1, "note": "Half now"},
    )
    assert operations.paid_cents(invoice) == 20_000
    page = client.get("/finance/invoices/").content.decode()
    assert 'data-testid="bank-payments"' not in page
    page = client.get(f"/finance/invoices/{invoice.pk}/").content.decode()
    assert "from the bank" in page.lower()


def test_without_the_books_it_is_not_on(w):
    FeatureSetting.objects.filter(key="books").update(enabled=False)
    assert not settle.enabled() and "Books" in settle.not_ready()


def test_an_undone_check_is_not_outstanding(w):
    from ledger.books.close import _stale_check

    bill(w)
    line(w, text="CHECK 1042 BRAMBLEWICK LAWNS", check="1042")
    settle.settle_waiting()
    settle.undo(BankSettlement.objects.get(), actor=w["board"])
    assert _stale_check(datetime.date(2026, 12, 31)).items == []


def test_the_managers_page_links_nothing_they_cant_open(w, client):
    bill(w)
    line(w, 48_000)
    client.force_login(w["manager"])
    page = client.get("/finance/invoices/").content.decode()
    assert "bank-payments" in page and "/settings/automations/" not in page


# --- Whose payment it is (0.185.0's release review) -------------------------------------


def paid_by_hand(w, *, vendor="lawns", number="B-0", day, method="ach", reference=""):
    before = bill(w, vendor=vendor, number=number, day=DAY - datetime.timedelta(days=60))
    operations.record_payment(
        before,
        paid_on=day,
        method=method,
        amount_cents=50_000,
        reference=reference,
        note="",
        actor=w["board"],
    )
    return before


@pytest.mark.parametrize("days", [-50, 9], ids=["long-before", "after"])
def test_a_payment_recorded_on_another_date_is_never_paid_onto_the_next_bill(w, days):
    paid_by_hand(w, day=DAY.replace(day=12) + datetime.timedelta(days=days))
    invoice, _ = bill(w), line(w)
    assert settle.settle_waiting() == 0
    (row,) = settle.waiting()
    assert "already recorded" in row.why and state(invoice) == "approved"


def test_a_check_number_already_recorded_waits(w):
    before = paid_by_hand(w, day=DAY, method="check", reference="1042")
    match = matching.confirm(
        line(w, text="CHECK", check="1042"),
        kind="payment",
        object_id=before.payments.get().pk,
        actor=w["board"],
    )
    assert match
    invoice, _ = bill(w), line(w, text="CHECK BRAMBLEWICK LAWNS", check="1042")
    assert settle.settle_waiting() == 0
    assert "Check 1042 is already recorded" in settle.waiting()[0].why
    assert state(invoice) == "approved"


def test_another_vendors_payment_of_the_same_amount_doesnt_hide_the_line(w):
    theirs = paid_by_hand(w, vendor="ponds", day=DAY.replace(day=9))
    invoice, _ = bill(w), line(w)
    assert settle.settle_waiting() == 1
    assert state(invoice) == "paid"
    assert not matching.active_matches().filter(object_id=theirs.payments.get().pk).exists()


def test_a_line_naming_a_vendor_with_an_open_bill_is_never_anothers_payment(w):
    """The bank feed's own match goes by amount and date: it leaves such a line."""
    paid_by_hand(w, vendor="ponds", day=DAY.replace(day=9))
    bill(w, cents=70_000)
    line(w)
    assert settle.settle_waiting() == 0
    assert "The amount differs" in settle.waiting()[0].why
    assert coding.auto_match() == 0


def test_a_bill_nobody_approved_yet_keeps_the_line_from_anothers_payment(w):
    """#741: with the automation off too; a payment to the vendor the line names is taken."""
    paid_by_hand(w, vendor="ponds", day=DAY.replace(day=9))
    waiting, _ = bill(w), line(w)
    waiting.__class__.objects.filter(pk=waiting.pk).update(state="pending_approval")
    assert coding.auto_match() == 0


def test_a_payment_to_the_named_vendor_is_matched_with_another_bill_open(w):
    paid = paid_by_hand(w, day=DAY.replace(day=9))
    waiting, _ = bill(w, cents=70_000), line(w)
    waiting.__class__.objects.filter(pk=waiting.pk).update(state="pending_approval")
    assert coding.auto_match() == 1
    assert matching.active_matches().get().object_id == paid.payments.get().pk


def test_other_words_beside_the_vendors_name_wait_once(w):
    text = "ZELLE PAYMENT TO REED CONSULTING MEMO BRAMBLEWICK LAWNS"
    invoice, first = bill(w), line(w, text=text)
    assert held("more words than").vendor == w["lawns"]
    settle.settle(first, [invoice], actor=w["board"])  # a person looked: the words are known
    after = bill(w, number="B-2")
    line(w, text=text, day=20)
    assert settle.settle_waiting() == 1 and state(after) == "paid"
    short = settle._words("ZELLE TO AMY LEE BRAMBLEWICK LAWNS")
    assert settle._others(short, [w["lawns"].name])
    shorter = settle._words("ZELLE TO LI WU MEMO BRAMBLEWICK LAWNS")
    assert settle._others(shorter, [w["lawns"].name])
    assert not settle._others(settle._words("ACH TO BRAMBLEWICK LAWNS PA"), [w["lawns"].name])


@pytest.mark.parametrize(
    ("text", "method"),
    [("DEBIT CARD PURCHASE BRAMBLEWICK LAWNS", "card"), ("CHECK CARD BRAMBLEWICK LAWNS", "card")],
    ids=["debit-card", "check-card"],
)
def test_a_card_payment_is_recorded_as_one(w, text, method):
    """The card's processor reports it, so it stays out of the vendor's Form 1099."""
    bill(w)
    line(w, text=text)
    assert settle.settle_waiting() == 1
    assert InvoicePayment.objects.get().method == method


def test_an_old_open_bill_holds_the_line_from_the_coding_rules(w):
    invoice, old = bill(w, cents=100_000, day=DAY - datetime.timedelta(days=130)), line(w)
    row = held("long before or after")
    assert row.part[0].invoice == invoice and old.pk in settle.held_for_person()


def test_a_line_that_cleared_a_check_pays_no_bill(w, monkeypatch):
    invoice, used = bill(w), line(w)
    monkeypatch.setattr(settle.check_numbers, "bank_lines_used", lambda ids: {used.pk})
    monkeypatch.setattr(settle.check_numbers, "bank_line_used", lambda x: True)
    assert settle.settle_waiting() == 0 and settle.waiting() == []
    with pytest.raises(SettleError, match="already cleared a check"):
        settle.settle(used, [invoice], actor=w["board"])


def test_a_line_that_paid_a_bill_clears_no_check(w):
    from operations import vendor_checks

    other = bill(w, number="B-9")
    (check,) = vendor_checks.issue([other.pk], first_number="7001", issued_on=DAY, actor=w["board"])
    invoice, paid = bill(w), line(w)
    settle.settle(paid, [invoice], actor=w["board"])
    with pytest.raises(vendor_checks.VendorCheckError, match="a bill's payment"):
        vendor_checks.mark_cleared(
            check, on=paid.posted_on, bank_transaction=paid, actor=w["board"]
        )
    assert vendor_checks.status(check) == "issued"


def test_a_payment_recorded_since_the_lines_were_read_stops_it(w, monkeypatch):
    invoice, _paid = bill(w), line(w)
    rows = settle._all_rows()
    assert rows[0].ready
    paid_by_hand(w, day=DAY)
    monkeypatch.setattr(settle, "_all_rows", lambda: rows)
    assert settle.settle_waiting() == 0 and state(invoice) == "approved"
