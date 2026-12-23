"""Finance extras (0.55): insurance claim proceeds in the books, loans between
funds, petty cash, annual payment slips, the reserve study import and the
Form 1120 against Form 1120-H comparison. Authorization, cross-owner access,
the two-person rule, append-only records and audit metadata are covered for
each."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, InternalError, ProgrammingError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import interfund, payment_slips, petty_cash, reserve_import, reserve_plan
from ledger.books import coding, funds, statements, tax
from ledger.books.funds import BooksError
from ledger.books.models import Fund, GLCategory, GLEntry
from ledger.models import (
    AccountingSetup,
    BankConnection,
    BankTransaction,
    InterfundLoan,
    PettyCashReceipt,
    ReserveComponent,
)
from operations import insurance_claims as ic

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()
START = datetime.date(2026, 9, 30)
_SEQ = [0]


def _line(conn, day, cents, text="LINE"):
    _SEQ[0] += 1
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"fx{_SEQ[0]}",
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member(lots=[lot_a])
    owner_b = make_member(lots=[lot_b])
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 100000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "op": op,
        "rs": rs,
    }


def _events(action):
    return list(AuditEvent.objects.filter(action=action))


def _no_names(event, *people):
    text = str(event.metadata)
    for p in people:
        assert p.email not in text


# --- Insurance claim proceeds ---------------------------------------------------------------


def _claim(w, state="approved"):
    claim = ic.create(
        actor=w["manager"],
        carrier="Fictional Mutual",
        policy_number="GL-1",
        incident_on=TODAY - datetime.timedelta(days=20),
        description="Storm damage to the entrance sign",
    )
    claim = ic.change_state(claim, "review", actor=w["manager"])
    if state == "approved":
        offer = ic.record_offer(claim, amount_cents=500000, note="", actor=w["manager"])
        ic.approve_offer(offer, actor=w["board"])
        claim.refresh_from_db()
        if claim.state != "approved":
            ic.approve_offer(offer, actor=w["board2"])
            claim.refresh_from_db()
        assert claim.state == "approved"
    return claim


def test_a_claim_payment_is_coded_to_proceeds_in_the_repair_fund_and_linked(w):
    claim = _claim(w)
    deposit = _line(w["op"], TODAY - datetime.timedelta(days=2), 480000, "FICTIONAL MUTUAL")
    assert deposit in ic.deposit_choices()
    row = ic.record_proceeds(
        claim, line_id=deposit.pk, fund=Fund.RESERVE, reference="chk 1001", actor=w["manager"]
    )
    entry = row.gl_entry
    assert entry.transaction_id == deposit.pk
    assert entry.category.key == "insurance_proceeds"
    assert entry.category_account == funds.INSURANCE_PROCEEDS_ACCOUNT
    assert entry.fund == Fund.RESERVE and entry.cash_fund == Fund.OPERATING
    assert row.amount_cents == 480000 and row.on == deposit.posted_on
    claim.refresh_from_db()
    assert claim.state == "paid"
    assert ic.money_totals(claim)["received"] == ic.books_totals(claim)["in_books"] == 480000
    assert ic.books_status(row) == "in_books"
    event = _events("insurance.proceeds_recorded")[0]
    assert event.metadata["fund"] == "reserve" and event.metadata["line_id"] == deposit.pk
    # The same line cannot be coded twice.
    with pytest.raises(ic.ClaimError):
        ic.record_proceeds(claim, line_id=deposit.pk, fund=Fund.RESERVE, actor=w["board"])
    # Undoing the coding in the books shows on the claim.
    coding.uncode(entry, reason="Wrong deposit", actor=w["board"])
    assert ic.books_status(row) == "undone"
    assert ic.books_totals(claim)["not_in_books"] == 480000


def test_proceeds_refuse_money_out_unknown_funds_and_people_without_the_permission(w):
    claim = _claim(w)
    out = _line(w["op"], TODAY, -5000, "CHECK 5")
    with pytest.raises(ic.ClaimError):
        ic.record_proceeds(claim, line_id=out.pk, fund=Fund.OPERATING, actor=w["board"])
    deposit = _line(w["op"], TODAY, 5000, "INSURER")
    with pytest.raises(ic.ClaimError):
        ic.record_proceeds(claim, line_id=deposit.pk, fund="mystery", actor=w["board"])
    for who in ("owner_a", "auditor"):
        with pytest.raises(PermissionDenied):
            ic.record_proceeds(claim, line_id=deposit.pk, fund=Fund.OPERATING, actor=w[who])
    reported = ic.create(
        actor=w["manager"],
        carrier="Fictional Mutual",
        incident_on=TODAY,
        description="Fence",
    )
    with pytest.raises(ic.ClaimError):
        ic.record_proceeds(reported, line_id=deposit.pk, fund=Fund.OPERATING, actor=w["board"])
    assert not GLEntry.objects.filter(transaction=deposit).exists()


def test_typed_receipts_without_a_deposit_show_as_not_in_the_books(client, w):
    FeatureSetting.objects.create(key="insurance_claims", enabled=True)
    claim = _claim(w)
    ic.record_money(claim, kind="received", amount_cents=1000, on=TODAY, actor=w["manager"])
    _line(w["op"], TODAY, 2500, "INSURER PAYMENT")
    client.force_login(w["manager"])
    page = client.get(reverse("insurance_claim_detail", args=[claim.pk])).content.decode()
    assert "Not linked to a bank deposit" in page
    assert 'data-testid="claim-not-in-books"' in page
    assert "<summary>Payment received into the bank</summary>" in page
    assert "INSURER PAYMENT" in page
    client.force_login(w["auditor"])
    page = client.get(reverse("insurance_claim_detail", args=[claim.pk])).content.decode()
    assert "<summary>Payment received into the bank</summary>" not in page


def test_loan_categories_are_not_offered_or_coded_by_hand_or_by_rule(w):
    keys = {c.key for c in funds.codable_categories()}
    assert "insurance_proceeds" in keys and "petty_cash" in keys
    assert not keys & funds.RESERVED_CATEGORIES
    line = _line(w["op"], TODAY, 1000)
    loan_cat = GLCategory.objects.get(key="interfund_loan_payable")
    with pytest.raises(BooksError):
        coding.code_line(line, loan_cat, actor=w["board"])
    with pytest.raises(BooksError):
        coding.save_rule(
            name="x", contains="TRANSFER", sign="in", category=loan_cat, actor=w["board"]
        )


# --- Tax: Form 1120 against Form 1120-H ------------------------------------------------------


def test_the_tax_worksheet_compares_1120_and_1120h_and_leaves_out_proceeds(client, w):
    interest = GLCategory.objects.get(key="interest_income")
    coding.code_line(_line(w["rs"], TODAY, 50000, "INTEREST"), interest, actor=w["board"])
    claim = _claim(w)
    deposit = _line(w["op"], TODAY, 300000, "INSURER")
    ic.record_proceeds(claim, line_id=deposit.pk, fund=Fund.OPERATING, actor=w["board"])
    from ledger.books import periods

    fy = periods.fiscal_year_of(TODAY)
    sheet = tax.form_1120h(fy)
    assert sheet["insurance_proceeds_cents"] == 300000
    assert sheet["gross_income_cents"] == 50000  # interest only, proceeds left out
    assert sheet["tax_cents"] == (50000 - 10000) * 3000 // 10000
    c = sheet["comparison"]
    forms = [r["form"] for r in c["rows"]]
    assert forms[0] == "Form 1120-H" and len(forms) == 3
    with_election = c["rows"][1]
    assert with_election["taxable_cents"] == 50000  # no $100 deduction on Form 1120
    assert with_election["tax_cents"] == 50000 * 2100 // 10000
    assert all(r["assumptions"] for r in c["rows"])
    assert "accountant" in c["ask"]
    assert c["lowest"] in forms
    assert any("Form 1120 against Form 1120-H" in " ".join(r) for r in tax.worksheet_rows(sheet))
    client.force_login(w["board"])
    page = client.get(reverse("tax_worksheet") + f"?year={fy}").content.decode()
    assert 'data-testid="form-1120-comparison"' in page and "with your accountant" in page
    assert "Rev. Rul. 70-604" in page


# --- Loans between funds ---------------------------------------------------------------------


def _propose(w, who="board", principal=300000, count=3, first=None):
    first = first or TODAY + datetime.timedelta(days=10)
    return interfund.propose(
        lender_fund=Fund.RESERVE,
        borrower_fund=Fund.OPERATING,
        principal_cents=principal,
        purpose="Pond repair before the insurer pays",
        resolution="Resolution 2026-07 (fictional)",
        schedule=interfund.even_schedule(principal, first, count),
        actor=w[who],
    )


def _advance(w, loan, cents=300000):
    out = _line(w["rs"], TODAY - datetime.timedelta(days=1), -cents, "TRANSFER TO CHECKING")
    into = _line(w["op"], TODAY - datetime.timedelta(days=1), cents, "TRANSFER FROM SAVINGS")
    return interfund.record_movement(
        loan,
        kind="advance",
        lender_line_id=out.pk,
        borrower_line_id=into.pk,
        actor=w["manager"],
    )


def test_even_schedule_adds_up_and_bad_schedules_are_refused(w):
    rows = interfund.even_schedule(100000, TODAY, 3)
    assert sum(c for _d, c in rows) == 100000 and rows[-1][1] == 33334
    with pytest.raises(interfund.LoanError):
        interfund.propose(
            lender_fund=Fund.RESERVE,
            borrower_fund=Fund.OPERATING,
            principal_cents=100000,
            purpose="Short",
            resolution="Resolution 9",
            schedule=[(TODAY + datetime.timedelta(days=5), 90000)],
            actor=w["board"],
        )
    with pytest.raises(interfund.LoanError):
        interfund.propose(
            lender_fund=Fund.RESERVE,
            borrower_fund=Fund.RESERVE,
            principal_cents=100000,
            purpose="Same fund",
            resolution="Resolution 9",
            schedule=rows,
            actor=w["board"],
        )
    with pytest.raises(PermissionDenied):
        _propose(w, who="manager")


def test_a_loan_needs_a_second_board_member_and_the_manager_never_decides(w):
    loan = _propose(w)
    assert interfund.status(loan) == "waiting"
    with pytest.raises(interfund.LoanError):
        interfund.approve(loan, actor=w["board"])  # the proposer
    with pytest.raises(PermissionDenied):
        interfund.approve(loan, actor=w["manager"])
    with pytest.raises(interfund.LoanError):  # nothing moves before approval
        _advance(w, loan)
    assert next(i.title for i in interfund.board_items(w["board2"])).startswith("Approve loan")
    assert interfund.board_items(w["board"]) == []
    interfund.approve(loan, actor=w["board2"])
    loan = InterfundLoan.objects.get(pk=loan.pk)
    assert interfund.status(loan) == "approved"
    with pytest.raises(interfund.LoanError):
        interfund.refuse(loan, note="too late", actor=w["board2"])
    event = _events("interfund.decided")[0]
    assert event.metadata == {"loan_id": loan.pk, "outcome": "approved", "how": "second"}
    _no_names(event, w["board"], w["board2"])
    from core.approval_rules import REGISTRY

    assert REGISTRY["ledger.interfund"].was_always_two


def test_withdrawn_and_refused_loans_stay_on_record(w):
    loan = _propose(w)
    with pytest.raises(interfund.LoanError):
        interfund.refuse(loan, note="", actor=w["board2"])  # a reason is required
    interfund.refuse(loan, note="", actor=w["board"])
    assert InterfundLoan.objects.get(pk=loan.pk).decision.outcome == "withdrawn"
    other = _propose(w)
    interfund.refuse(other, note="Use the line of credit", actor=w["board2"])
    assert interfund.status(InterfundLoan.objects.get(pk=other.pk)) == "refused"


def test_the_advance_codes_both_lines_and_keeps_each_fund_balance(w):
    loan = _propose(w)
    interfund.approve(loan, actor=w["board2"])
    before = statements.balance_sheet(TODAY)
    move = _advance(w, loan)
    assert move.lender_entry.category_account == funds.LOAN_RECEIVABLE_ACCOUNT
    assert move.lender_entry.fund == Fund.RESERVE
    assert move.borrower_entry.category_account == funds.LOAN_PAYABLE_ACCOUNT
    assert move.borrower_entry.fund == Fund.OPERATING
    after = statements.balance_sheet(TODAY)
    for fund in (Fund.OPERATING, Fund.RESERVE):
        assert after["funds"][fund]["fund_balance"] == before["funds"][fund]["fund_balance"]
    reserve_assets = dict(after["funds"][Fund.RESERVE]["assets_rows"])
    operating_owes = dict(after["funds"][Fund.OPERATING]["liabilities_rows"])
    assert reserve_assets[funds.LOAN_RECEIVABLE_ACCOUNT] == 300000
    assert operating_owes[funds.LOAN_PAYABLE_ACCOUNT] == 300000
    # The disclosure on the statements.
    text = interfund.disclosure(TODAY)[0]["text"]
    assert text.startswith("The reserve fund is owed $3,000.00 by the operating fund")
    # More than the loan is refused.
    with pytest.raises(interfund.LoanError):
        _advance(w, loan, cents=100)
    event = _events("interfund.moved")[0]
    assert event.metadata["amount_cents"] == 300000 and event.metadata["kind"] == "advance"


def test_two_lines_weeks_apart_are_not_one_transfer(w):
    """Aikido #38."""
    loan = _propose(w)
    interfund.approve(loan, actor=w["board2"])
    out = _line(w["rs"], TODAY - datetime.timedelta(days=30), -300000, "TRANSFER TO CHECKING")
    into = _line(w["op"], TODAY - datetime.timedelta(days=1), 300000, "DEPOSIT")
    with pytest.raises(interfund.LoanError, match="days apart"):
        interfund.record_movement(
            loan,
            kind="advance",
            lender_line_id=out.pk,
            borrower_line_id=into.pk,
            actor=w["manager"],
        )


def test_repayments_reduce_what_is_owed_and_a_due_repayment_is_a_my_item(w):
    loan = _propose(w)
    interfund.approve(loan, actor=w["board2"])
    _advance(w, loan)
    titles = [i.title for i in interfund.board_items(w["manager"])]
    assert titles == [f"Repay loan L{loan.pk}: $1,000.00 to the reserve fund"]
    back_out = _line(w["op"], TODAY, -100000, "TRANSFER TO SAVINGS")
    back_in = _line(w["rs"], TODAY, 100000, "TRANSFER FROM CHECKING")
    with pytest.raises(interfund.LoanError):  # the sides swapped
        interfund.record_movement(
            loan,
            kind="repayment",
            lender_line_id=back_out.pk,
            borrower_line_id=back_in.pk,
            actor=w["manager"],
        )
    interfund.record_movement(
        loan,
        kind="repayment",
        lender_line_id=back_in.pk,
        borrower_line_id=back_out.pk,
        actor=w["manager"],
    )
    assert interfund.balance(loan).outstanding == 200000
    nd = interfund.next_due(loan)
    assert nd[1] == 100000 and nd[0] > TODAY + datetime.timedelta(days=14)
    assert interfund.board_items(w["manager"]) == []
    # Undoing a coding takes the movement out of the balance.
    move = interfund.standing_movements(loan)[-1]
    coding.uncode(move.lender_entry, reason="Wrong line", actor=w["board"])
    assert interfund.balance(loan).outstanding == 300000
    with pytest.raises(PermissionDenied):
        interfund.record_movement(
            loan, kind="repayment", lender_line_id=1, borrower_line_id=2, actor=w["auditor"]
        )


def test_the_statements_page_and_its_files_disclose_the_loan(client, w):
    loan = _propose(w)
    interfund.approve(loan, actor=w["board2"])
    _advance(w, loan)
    client.force_login(w["auditor"])
    page = client.get(reverse("financial_statements") + f"?month={TODAY:%Y-%m}").content.decode()
    assert 'data-testid="interfund-disclosure"' in page
    assert "is owed $3,000.00 by the operating fund" in page
    page = client.get(reverse("interfund_loan", args=[loan.pk])).content.decode()
    assert "Record a transfer" not in page  # the auditor reads only
    client.force_login(w["owner_a"])
    assert client.get(reverse("interfund_loans")).status_code == 403
    assert client.get(reverse("interfund_loan", args=[loan.pk])).status_code == 403


def test_loan_pages_propose_and_approve(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("interfund_loans"),
        {
            "lender_fund": "reserve",
            "borrower_fund": "operating",
            "principal": "1200.00",
            "purpose": "Mowing contract before dues arrive",
            "resolution": "Resolution 2026-09 (fictional)",
            "first_due": (TODAY + datetime.timedelta(days=30)).isoformat(),
            "count": "4",
        },
    )
    loan = InterfundLoan.objects.get()
    assert response.status_code == 302 and loan.installments.count() == 4
    client.force_login(w["board2"])
    page = client.get(reverse("interfund_loan", args=[loan.pk])).content.decode()
    assert "Approve the loan" in page
    client.post(reverse("interfund_loan", args=[loan.pk]), {"do": "approve"})
    assert interfund.status(InterfundLoan.objects.get(pk=loan.pk)) == "approved"


def test_loan_records_are_append_only(w):
    loan = _propose(w)
    with (
        pytest.raises((IntegrityError, InternalError, ProgrammingError, AppendOnlyError)),
        transaction.atomic(),
    ):
        InterfundLoan.objects.filter(pk=loan.pk).update(principal_cents=1)
    with (
        pytest.raises((IntegrityError, InternalError, ProgrammingError, AppendOnlyError)),
        transaction.atomic(),
    ):
        loan.installments.first().delete()


# --- Petty cash --------------------------------------------------------------------------------


@pytest.fixture
def box(w):
    FeatureSetting.objects.create(key="petty_cash", enabled=True)
    petty_cash.set_up(custodian=w["manager"], float_cents=20000, from_on=TODAY, actor=w["board"])
    return w


def _expense():
    return next(c.account for c in petty_cash._expense_choices())


def test_petty_cash_setup_is_the_boards_and_the_custodian_is_staff(w):
    with pytest.raises(PermissionDenied):
        petty_cash.set_up(
            custodian=w["manager"], float_cents=20000, from_on=TODAY, actor=w["manager"]
        )
    with pytest.raises(petty_cash.PettyCashError):
        petty_cash.set_up(
            custodian=w["owner_a"], float_cents=20000, from_on=TODAY, actor=w["board"]
        )
    with pytest.raises(petty_cash.PettyCashError):
        petty_cash.set_up(
            custodian=w["manager"], float_cents=10_000_000, from_on=TODAY, actor=w["board"]
        )


def test_receipts_post_to_the_journal_and_replenishment_restores_the_float(box):
    w = box
    account = _expense()
    receipt = petty_cash.record_receipt(
        spent_on=TODAY,
        amount_cents=4500,
        account=account,
        paid_to="Hardware store",
        description="Padlock for the pump house",
        actor=w["manager"],
    )
    assert petty_cash.expected_cash_cents() == 15500
    from ledger.accounting import journal_lines

    lines = [x for x in journal_lines(TODAY, TODAY) if x.ref == f"PC{receipt.pk}"]
    assert {(x.account, x.debit, x.credit) for x in lines} == {
        (account, 4500, 0),
        (funds.PETTY_CASH_ACCOUNT, 0, 4500),
    }
    with pytest.raises(petty_cash.PettyCashError):  # more than the box holds
        petty_cash.record_receipt(
            spent_on=TODAY,
            amount_cents=16000,
            account=account,
            paid_to="Store",
            description="Too much",
            actor=w["manager"],
        )
    with pytest.raises(petty_cash.PettyCashError):  # not the custodian
        petty_cash.record_receipt(
            spent_on=TODAY,
            amount_cents=100,
            account=account,
            paid_to="Store",
            description="Stamps",
            actor=make_member(roles=[Role.MANAGER]),
        )
    with pytest.raises(PermissionDenied):
        petty_cash.replenish(on=TODAY, check_number="1201", actor=w["manager"])
    row = petty_cash.replenish(on=TODAY, check_number="1201", actor=w["board"])
    assert row.amount_cents == 4500 and row.receipt_count == 1
    assert petty_cash.expected_cash_cents() == 20000
    with pytest.raises(petty_cash.PettyCashError):
        petty_cash.replenish(on=TODAY, check_number="1202", actor=w["board"])
    event = _events("petty_cash.replenished")[0]
    assert event.metadata == {"replenishment_id": row.pk, "amount_cents": 4500, "receipts": 1}


def test_a_wrong_receipt_is_reversed_never_edited(box):
    w = box
    receipt = petty_cash.record_receipt(
        spent_on=TODAY,
        amount_cents=1200,
        account=_expense(),
        paid_to="Post office",
        description="Stamps",
        actor=w["manager"],
    )
    with (
        pytest.raises((IntegrityError, InternalError, ProgrammingError, AppendOnlyError)),
        transaction.atomic(),
    ):
        PettyCashReceipt.objects.filter(pk=receipt.pk).update(amount_cents=1)
    reversal = petty_cash.reverse_receipt(receipt, reason="Paid twice", actor=w["board"])
    assert reversal.amount_cents == -1200 and petty_cash.outstanding_cents() == 0
    with pytest.raises(petty_cash.PettyCashError):
        petty_cash.reverse_receipt(receipt, reason="Again", actor=w["board"])


def test_the_count_is_by_someone_other_than_the_custodian(box):
    w = box
    with pytest.raises(petty_cash.PettyCashError):
        petty_cash.count(counted_on=TODAY, cash_cents=20000, actor=w["manager"])
    assert [i.title for i in petty_cash.board_items(w["board"])] == [
        f"Count the petty cash for {TODAY:%B %Y}"
    ]
    with pytest.raises(petty_cash.PettyCashError):  # short without a note
        petty_cash.count(counted_on=TODAY, cash_cents=19000, actor=w["board"])
    row = petty_cash.count(
        counted_on=TODAY, cash_cents=19000, note="Receipt for $10 missing", actor=w["board2"]
    )
    assert row.difference_cents == -1000 and row.expected_cents == 20000
    assert petty_cash.board_items(w["board"]) == []


def test_petty_cash_page_by_role(client, box):
    w = box
    client.force_login(w["manager"])
    page = client.get(reverse("petty_cash")).content.decode()
    assert "Record a receipt" in page and "Count the box" not in page
    client.force_login(w["board"])
    page = client.get(reverse("petty_cash")).content.decode()
    assert "Count the box" in page and "Change the custodian or float" in page
    client.force_login(w["auditor"])
    page = client.get(reverse("petty_cash")).content.decode()
    assert "Record a receipt" not in page and "Count the box" not in page
    client.force_login(w["owner_a"])
    assert client.get(reverse("petty_cash")).status_code == 403
    assert client.post(reverse("petty_cash"), {"do": "count"}).status_code == 403


# --- Payment slips -------------------------------------------------------------------------------


def test_slips_take_the_monthly_amount_from_the_one_function(w, monkeypatch):
    community.set_rule(
        key="dues.monthly_cents", value="15000", citation="Declaration §6.1 (QA)", actor=SYSTEM
    )
    rows = payment_slips.slips(w["lot_a"], TODAY.year)
    assert len(rows) == 12 and {s.amount_cents for s in rows} == {15000}
    from ledger import services

    monkeypatch.setattr(
        services,
        "monthly_assessment_cents",
        lambda month: 16000 if month.month >= 7 else 15000,
    )
    rows = payment_slips.slips(w["lot_a"], TODAY.year)
    assert rows[5].amount_cents == 15000 and rows[6].amount_cents == 16000


def test_owners_print_only_their_own_homes_slips(client, w):
    client.force_login(w["owner_a"])
    page = client.get(reverse("my_account")).content.decode()
    assert reverse("my_payment_slips", args=[w["lot_a"].pk]) in page
    response = client.get(reverse("my_payment_slips", args=[w["lot_a"].pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert client.get(reverse("my_payment_slips", args=[w["lot_b"].pk])).status_code == 404
    assert client.get(reverse("payment_slips")).status_code == 403
    event = _events("ledger.payment_slips")[0]
    assert event.metadata == {"year": TODAY.year, "homes": 1, "lot_id": w["lot_a"].pk}
    assert (
        client.get(reverse("my_payment_slips", args=[w["lot_a"].pk]) + "?year=1999").status_code
        == 404
    )


def test_the_board_and_manager_print_every_homes_slips(client, w):
    for who in ("board", "manager"):
        client.force_login(w[who])
        assert client.get(reverse("payment_slips")).status_code == 200
        response = client.get(reverse("payment_slips") + f"?download=1&year={TODAY.year}&lot=all")
        assert response.status_code == 200 and response.content.startswith(b"%PDF")
    client.force_login(w["auditor"])
    assert client.get(reverse("payment_slips")).status_code == 403


# --- Reserve study import -------------------------------------------------------------------


CSV = (
    "name,category,quantity,replacement_cost,useful_life_years,remaining_life_years,"
    "last_replaced_year,notes\n"
    'Main road overlay,roads,"4,200 sq yd","185,000.00",20,8,,\n'
    "Entrance sign,Signs and entrance,1,7000.00,25,,2012,\n"
)


def _component(name, cost=650000, life=25):
    return reserve_plan.save_component(
        actor=SYSTEM,
        name=name,
        category="signs",
        replacement_cost_cents=cost,
        useful_life_years=life,
        last_replaced_year=2012,
        notes="Board note",
    )


def test_the_template_parses_and_bad_rows_are_named(w):
    rows = reserve_import.parse(reserve_import.template_csv())
    assert [r["name"] for r in rows] == ["Main road asphalt overlay", "Entrance sign"]
    with pytest.raises(reserve_import.ReserveImportError) as exc:
        reserve_import.parse(
            b"name,category,quantity,replacement_cost,useful_life_years\n"
            b"Pond,swamp,,100.00,10\nPond,roads,,abc,10\n"
        )
    assert "Row 2" in str(exc.value) and "Row 3" in str(exc.value)
    with pytest.raises(reserve_import.ReserveImportError):
        reserve_import.parse(b"name,cost\nx,1\n")
    with pytest.raises(reserve_import.ReserveImportError):
        reserve_import.parse(b"\xff\xfe")


def test_the_preview_shows_the_difference_and_a_board_member_applies_it(w):
    sign = _component("Entrance sign")
    fence = _component("Split rail fence", cost=900000)
    study = reserve_import.upload(
        data=CSV.encode(), study_name="Fictional Reserve Co. 2026", actor=w["manager"]
    )
    d = reserve_import.diff(study)
    assert [r["name"] for r in d.add] == ["Main road overlay"]
    assert [c.pk for c, _row, _ch in d.change] == [sign.pk]
    assert ("Replacement cost", "$6,500.00", "$7,000.00") in d.change[0][2]
    assert [c.pk for c in d.not_in_study] == [fence.pk]
    assert ReserveComponent.objects.count() == 2  # nothing changes before applying
    assert [i.title for i in reserve_import.board_items(w["board"])] == [
        "Review the reserve study import"
    ]
    with pytest.raises(PermissionDenied):
        reserve_import.apply(study, actor=w["manager"])
    decision = reserve_import.apply(study, actor=w["board"])
    assert (decision.added, decision.changed) == (1, 1)
    sign.refresh_from_db()
    assert sign.replacement_cost_cents == 700000 and sign.notes == "Board note"
    assert ReserveComponent.objects.filter(name="Main road overlay").exists()
    with pytest.raises(reserve_import.ReserveImportError):
        reserve_import.apply(study, actor=w["board"])
    event = _events("reserves.study_decided")[0]
    assert event.metadata == {
        "import_id": study.pk,
        "outcome": "applied",
        "added": 1,
        "changed": 1,
    }


def test_reserve_import_pages_by_role(client, w):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.force_login(w["manager"])
    assert client.get(reverse("reserve_import_template")).status_code == 200
    response = client.post(
        reverse("reserve_import"),
        {
            "study_name": "Fictional Reserve Co. 2026",
            "file": SimpleUploadedFile("study.csv", CSV.encode(), content_type="text/csv"),
        },
    )
    study = reserve_import.ReserveStudyImport.objects.get()
    assert response.status_code == 302
    page = client.get(reverse("reserve_import_detail", args=[study.pk])).content.decode()
    assert "Main road overlay" in page and "Apply to the reserve plan" not in page
    client.force_login(w["board"])
    page = client.get(reverse("reserve_import_detail", args=[study.pk])).content.decode()
    assert "Apply to the reserve plan" in page
    client.post(reverse("reserve_import_detail", args=[study.pk]), {"do": "discard"})
    assert study.decision.outcome == "discarded"
    assert ReserveComponent.objects.count() == 0
    for who in ("owner_a", "auditor"):
        client.force_login(w[who])
        assert client.get(reverse("reserve_import")).status_code == 403
        assert client.get(reverse("reserve_import_detail", args=[study.pk])).status_code == 403


def test_amount_fields_refuse_a_misplaced_comma():
    """CodeRabbit sweep (ledger-money-2): "12,50" is refused, never read as
    $1,250.00; real thousands separators and a leading "$" still work."""
    from ledger.views_finextras import _cents

    with pytest.raises(ValueError):
        _cents("12,50")
    assert _cents("$1,250.00") == 125000
    assert _cents(" 75 ") == 7500


def _lines_on(w, day, cents=300000):
    return (
        _line(w["rs"], day, -cents, "TRANSFER TO CHECKING"),
        _line(w["op"], day, cents, "TRANSFER FROM SAVINGS"),
    )


def _close(day):
    from ledger.books import periods

    periods.close_period(
        kind=periods.PeriodKind.MONTH,
        key=periods.month_key(day),
        summary={},
        how="manual",
        actor=SYSTEM,
    )


def test_a_loan_is_owed_when_the_journal_has_it_and_until_it_is_undone(w):
    """The disclosure of a closed month never differs from that month's journal."""
    from ledger.books import coding

    october = datetime.date(2026, 10, 20)
    loan = _propose(w)
    interfund.approve(loan, actor=w["board2"])
    out, into = _lines_on(w, october)
    move = interfund.record_movement(
        loan, kind="advance", lender_line_id=out.pk, borrower_line_id=into.pk, actor=w["manager"]
    )
    assert move.on == october
    _close(october)
    coding.uncode(move.lender_entry, reason="Wrong line", actor=w["board"])
    coding.uncode(move.borrower_entry, reason="Wrong line", actor=w["board"])
    assert interfund.balance(loan, datetime.date(2026, 10, 31)).outstanding == 300000
    assert interfund.balance(loan, TODAY).outstanding == 0
    assert interfund.balance(loan).outstanding == 0
    # Coded again once October is closed: the movement is in the open month too.
    again = interfund.record_movement(
        loan, kind="advance", lender_line_id=out.pk, borrower_line_id=into.pk, actor=w["manager"]
    )
    assert again.on == again.lender_entry.posted_on == TODAY


def test_a_replenishment_entered_with_an_earlier_date_still_settles_its_receipts(box):
    def spend(cents):
        petty_cash.record_receipt(
            spent_on=TODAY,
            amount_cents=cents,
            account=_expense(),
            paid_to="Store",
            description="Stamps",
            actor=box["manager"],
        )

    spend(1000)
    petty_cash.replenish(on=TODAY, check_number="1201", actor=box["board"])
    spend(2500)
    earlier = TODAY - datetime.timedelta(days=1)
    petty_cash.replenish(on=earlier, check_number="1200", actor=box["board"])
    assert petty_cash.expected_cash_cents() == 20000
    with pytest.raises(petty_cash.PettyCashError, match="No receipts"):
        petty_cash.replenish(on=TODAY, check_number="1202", actor=box["board"])
