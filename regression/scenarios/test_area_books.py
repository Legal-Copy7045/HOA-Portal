"""Books and finance-controls scenarios (B084, area "books"): the books'
pages by role, month close and reopening (D70), the reporting basis and
accrual (D138), the chart of accounts and general ledger, configuration
export with the books, journal entries and charge-backs, write-offs and
payables, reserves, investments, bank signers and duties, the finance
options (D80-D85), the audit export, anomalies and budgets (D105, D106,
D115), the streamlined collection case, and query budgets per persona.

Each function is walked as the personas it concerns: who may do it
succeeds with its records, journal lines in integer cents, audit rows and
emails; every other persona is refused (403/404 on pages,
PermissionDenied or the feature's own error in services); own-matter
recusal (D65), two-person rules, closed months and append-only rows are
asserted where they apply."""

from __future__ import annotations

import datetime
from importlib import import_module

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

M = P.MONTHLY_CENTS
WITH_MFA = tuple(k for k in P.LOGINS if k != "unenrolled")
BOARD = P.BOARD
B = frozenset(BOARD)
BM = B | {"manager"}
BA = B | {"auditor"}
BMA = B | {"manager", "auditor"}
BS = B | {"sysadmin"}
# Logins outside the board and staff: every one is refused the books' pages.
OFF_BOOKS = tuple(k for k in WITH_MFA if k not in BMA and k != "sysadmin")
# A sample of refused personas for service-level refusals (each a different role).
NOT_BOARD = ("manager", "auditor", "sysadmin", "sole_owner", "tenant", "arc_reviewer")


def _sys(reason="persona books"):
    from core.scoping import system_access

    return system_access(reason)


def _today():
    return timezone.localdate()


def _fresh_request(as_, world, who):
    """A request on the session the persona signed in with (the
    authenticator code's use is recorded there; never a shortcut)."""
    from django.test import RequestFactory

    client = as_(who)
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user(who)
    return request


def _other_board(who):
    return next(b for b in BOARD if b != who)


# --- The books, set up for a scenario -----------------------------------------------------


def _books_start():
    """The day before the books start: the first of the month five months back, less a day."""
    first = _today().replace(day=1)
    for _ in range(5):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return first - datetime.timedelta(days=1)


def _closed_key():
    """Two months ago: ended, after the books' start, before the world's payments."""
    from ledger.books import periods

    day = _today().replace(day=1) - datetime.timedelta(days=40)
    return periods.month_key(day)


@pytest.fixture
def books(world):
    """Accounting set up with an operating and a reserve bank account, as the
    unit tests of the books do (ledger/tests/test_books.py)."""
    from core.policy import SYSTEM
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    board = world.user("president")
    with _sys():
        funds.ensure_default_categories()
        setup = AccountingSetup.get()
        setup.opening_cash_on = _books_start()
        setup.opening_cash_cents = 1_000_000
        setup.save()
        op = BankConnection.objects.create(
            provider="file",
            display_name="Operating (persona)",
            account_last_four="0101",
            created_by=board,
        )
        rs = BankConnection.objects.create(
            provider="file",
            display_name="Reserve (persona)",
            account_last_four="0202",
            created_by=board,
        )
        funds.save_account(
            op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=1_000_000, actor=SYSTEM
        )
        funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=8_000_000, actor=SYSTEM)
    return {"op": op, "rs": rs}


def _close_month(key=None):
    from core.policy import SYSTEM
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    with _sys():
        return periods.close_period(
            kind=PeriodKind.MONTH, key=key or _closed_key(), summary={}, how="manual", actor=SYSTEM
        )


# --- Pages by role --------------------------------------------------------------------------

# page -> the roles that open it (board B, manager, auditor, sysadmin); everyone
# else is refused with 403 or 404, and a visitor is sent to sign in.
PAGES = {
    "finance_overview": BMA,
    "ledger_home": BMA,
    "accounting": BMA,
    "financial_statements": BMA,
    "books_basis": BMA,
    "books_close": BMA,
    "books_accounts": BMA,
    "books_coding": BMA,
    "journal_entries": BMA,
    "chart_of_accounts": BMA,
    "general_ledger": BMA,
    "general_ledger_csv": BMA,
    "anomalies": BMA,
    "budgets": BMA,
    "bank_signers": BMA,
    "investments": BMA,
    "writeoffs": BMA,
    "payables_aging": BMA,
    "reserve_plan": BMA,
    "reserve_export": BMA,
    "collections": BMA,
    "tax_worksheet": BA,
    "audit_exports": BA,
    "finance_duties": BA,
    "books_start_from_history": B,
    "config_export": BS,
}


@pytest.mark.scenario("books.pages")
@pytest.mark.parametrize("who", WITH_MFA)
def test_the_books_pages_open_for_their_roles_and_refuse_everyone_else(world, as_, who):
    client = as_(who)
    wrong = {}
    for name, allowed in PAGES.items():
        status = client.get(reverse(name)).status_code
        if who in allowed:
            if status != 200:
                wrong[name] = status
        elif status not in (403, 404):
            wrong[name] = status
    assert wrong == {}, f"{who}: {wrong}"


@pytest.mark.scenario("books.pages", persona="anonymous")
def test_a_visitor_is_sent_to_sign_in_from_every_books_page(world, as_):
    client = as_("anonymous")
    for name in PAGES:
        response = client.get(reverse(name))
        assert response.status_code == 302, name
        assert reverse("account_login") in response["Location"], name


# --- Month close and reopening (D70) -----------------------------------------------------


@pytest.mark.scenario("books.close")
@pytest.mark.parametrize("who", BOARD)
def test_a_closed_month_refuses_postings_and_two_board_members_reopen_it(
    world, books, effects, who
):
    from ledger import services as ledger
    from ledger.books import periods

    close = _close_month()
    day, _end = periods.month_bounds(_closed_key())
    assert periods.is_closed(day)
    assert effects.audit("books.period_closed")
    with pytest.raises(ledger.LedgerError):
        ledger.record_payment(
            lot=world.lots["sole_owner"],
            amount_cents=1_000,
            received_on=day + datetime.timedelta(days=3),
            method="check",
            reference="PERSONA-CLOSED",
            actor=world.user(who),
        )
    req = periods.request_reopen(
        close, reason="Bank line coded to the wrong fund", actor=world.user(who)
    )
    with pytest.raises(periods.PeriodError, match="Another board member"):
        periods.decide_reopen(req, approve=True, actor=world.user(who))
    second = _other_board(who)
    periods.decide_reopen(req, approve=True, note="Agreed", actor=world.user(second))
    assert not periods.is_closed(day)
    approved = effects.audit("books.reopen_approved")
    assert approved and approved[-1].actor_id == world.user(second).pk


@pytest.mark.scenario("books.close")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_closes_or_reopens_a_month(world, books, who):
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    with pytest.raises(PermissionDenied):
        periods.close_period(
            kind=PeriodKind.MONTH,
            key=_closed_key(),
            summary={},
            how="manual",
            actor=world.user(who),
        )
    close = _close_month()
    with pytest.raises(PermissionDenied):
        periods.request_reopen(close, reason="Persona reopen please", actor=world.user(who))


@pytest.mark.scenario("books.close")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_the_manager_codes_bank_lines_but_only_the_board_makes_rules(world, books, effects, who):
    from ledger.books import coding
    from ledger.books.models import GLCategory, LineSign
    from ledger.models import BankTransaction

    with _sys():
        line = BankTransaction.objects.create(
            connection=books["op"],
            bank_id="persona-t1",
            posted_on=_today() - datetime.timedelta(days=3),
            amount_cents=-1_500,
            description="MONTHLY SERVICE CHARGE (persona)",
            source="csv",
        )
        fees = GLCategory.objects.get(key="bank_fees")
    coding.code_line(line, fees, actor=world.user(who))
    assert effects.audit()
    rule = {
        "name": "SERVICE CHARGE",
        "contains": "SERVICE CHARGE",
        "sign": LineSign.OUT,
        "category": fees,
    }
    if who == "manager":
        with pytest.raises(PermissionDenied):
            coding.save_rule(**rule, actor=world.user(who), apply_now=False)
    else:
        coding.save_rule(**rule, actor=world.user(who), apply_now=False)


@pytest.mark.scenario("books.close")
@pytest.mark.parametrize("who", ["sole_owner", "auditor", "sysadmin", "tenant"])
def test_nobody_else_codes_a_bank_line(world, books, who):
    from ledger.books import coding
    from ledger.books.models import GLCategory
    from ledger.models import BankTransaction

    with _sys():
        line = BankTransaction.objects.create(
            connection=books["op"],
            bank_id=f"persona-{who}",
            posted_on=_today() - datetime.timedelta(days=3),
            amount_cents=-900,
            description="WIRE FEE (persona)",
            source="csv",
        )
        fees = GLCategory.objects.get(key="bank_fees")
    with pytest.raises(PermissionDenied):
        coding.code_line(line, fees, actor=world.user(who))


# --- Reporting basis (D138) ----------------------------------------------------------------


@pytest.mark.scenario("books.basis")
@pytest.mark.parametrize("who", BOARD)
def test_changing_the_official_basis_takes_two_board_members_next_year_only(
    world, books, effects, who
):
    from ledger.books import basis, periods

    nxt = periods.fiscal_year_of(_today()) + 1
    with pytest.raises(basis.BasisError, match="under way"):
        basis.propose(
            fiscal_year=nxt - 1,
            basis=basis.MODIFIED_CASH,
            citation="R-2026-20",
            actor=world.user(who),
        )
    change = basis.propose(
        fiscal_year=nxt,
        basis=basis.MODIFIED_CASH,
        citation="R-2026-20 (persona)",
        actor=world.user(who),
    )
    assert basis.board_items(world.user(_other_board(who)))
    assert not basis.board_items(world.user(who))
    with pytest.raises(basis.BasisError, match="different board member"):
        basis.decide(change, agree=True, actor=world.user(who))
    basis.decide(change, agree=True, actor=world.user(_other_board(who)))
    assert basis.official_basis(nxt) == basis.MODIFIED_CASH
    assert effects.audit("books.basis_changed")


@pytest.mark.scenario("books.basis")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_proposes_a_basis_change(world, books, who):
    from ledger.books import basis, periods

    with pytest.raises(PermissionDenied):
        basis.propose(
            fiscal_year=periods.fiscal_year_of(_today()) + 1,
            basis=basis.MODIFIED_CASH,
            citation="R-2026-20",
            actor=world.user(who),
        )


# --- Accrual: approved invoices, void (D138) ------------------------------------------------


@pytest.fixture
def vendor_bits(world):
    from operations.models import ExpenseCategory, Vendor

    with _sys():
        vendor = Vendor.objects.create(name="Pond Pros (persona)", active=True)
        cat = ExpenseCategory.objects.create(code="5191", name="Pond care (persona)")
    return {"vendor": vendor, "cat": cat}


def _approved_invoice(world, vb, cents=20_000, number="PB-1", by="manager"):
    from operations import services as ops
    from operations.demo_files import attach_sample_invoice

    inv = ops.create_invoice(
        vendor=vb["vendor"],
        number=number,
        invoice_date=_today() - datetime.timedelta(days=5),
        due_date=_today() + datetime.timedelta(days=25),
        amount_cents=cents,
        category=vb["cat"],
        actor=world.user(by),
    )
    attach_sample_invoice(inv, world.user(by))
    ops.INVOICE.apply(inv, "submit", actor=world.user(by))
    approvers = [b for b in BOARD if b != by]
    for b in approvers:
        inv.refresh_from_db()
        if inv.state == "approved":
            break
        ops.approve(inv, note="Persona", actor=world.user(b))
    inv.refresh_from_db()
    assert inv.state == "approved"
    return inv


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", BOARD)
def test_an_approved_invoice_accrues_and_a_board_member_voids_it_with_the_board_told(
    world, books, vendor_bits, effects, who
):
    from ledger.books.models import AccrualKind, InvoiceAccrual
    from operations import services as ops

    inv = _approved_invoice(world, vendor_bits, 20_000)
    with _sys():
        row = InvoiceAccrual.objects.get(invoice=inv, kind=AccrualKind.APPROVED)
    assert row.fund == "operating"
    assert effects.audit("books.invoice_accrued")
    effects.mark()
    ops.void_approved(inv, note="Duplicate of PB-0 (persona)", actor=world.user(who))
    with _sys():
        rev = InvoiceAccrual.objects.get(invoice=inv, kind=AccrualKind.REVERSED)
    assert rev.reverses_id == row.pk
    assert effects.audit("books.invoice_accrual_reversed")
    voided = [m for m in effects.emails if "Approved invoice voided" in m.subject]
    told = {m.to[0] for m in voided}
    assert told == {world[b].email for b in BOARD}, told
    body = voided[0].body
    assert "PB-1" in body and "$200.00" in body and "Duplicate of PB-0" in body
    # The accrual rows are append-only: the void is a new row, the old one unchanged.
    from core.append_only import AppendOnlyError

    with pytest.raises(AppendOnlyError), _sys():
        row.save()


@pytest.mark.scenario("books.accrual", persona="manager")
def test_the_manager_never_voids_an_approved_invoice(world, books, vendor_bits):
    from operations import services as ops

    inv = _approved_invoice(world, vendor_bits, 20_000, number="PB-M")
    with pytest.raises(PermissionDenied):
        ops.void_approved(inv, note="Persona", actor=world.user("manager"))


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", ["treasurer", "secretary"])
def test_the_board_member_who_entered_an_invoice_never_voids_it(
    world, books, vendor_bits, effects, who
):
    from operations import services as ops

    inv = _approved_invoice(world, vendor_bits, 20_000, number=f"PB-{who}", by=who)
    with pytest.raises(ops.OperationsError, match="entered this invoice"):
        ops.void_approved(inv, note="Mine", actor=world.user(who))
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "tenant", "former_owner"])
def test_owners_never_reach_an_invoice_page(world, as_, books, vendor_bits, who):
    inv = _approved_invoice(world, vendor_bits, 20_000, number=f"PB-O-{who}")
    status = as_(who).get(reverse("invoice_detail", args=[inv.pk])).status_code
    assert status in (403, 404), f"{who}: {status}"


# --- Journal entries ---------------------------------------------------------------------------


def _journal_lines(cents=25_000):
    from ledger.books import funds
    from ledger.books.adjustments import LineInput
    from ledger.books.models import Fund

    return [
        LineInput(funds.PREPAID_ACCOUNT, Fund.OPERATING, debit_cents=cents, memo="Paid ahead"),
        LineInput("6950 Adjustments", Fund.OPERATING, credit_cents=cents),
    ]


@pytest.mark.scenario("books.journal")
@pytest.mark.parametrize("who", ["manager", *BOARD])
def test_a_journal_entry_is_entered_and_another_board_member_approves_it(
    world, books, effects, who
):
    from core.my_items import items_for
    from ledger.books import adjustments

    entry = adjustments.enter(
        entry_on=_today() - datetime.timedelta(days=1),
        reason="Insurance paid ahead (persona)",
        lines=_journal_lines(),
        actor=world.user(who),
    )
    entered = effects.audit("books.journal_entered")[-1]
    assert entered.metadata["total_cents"] == 25_000
    assert "Paid ahead" not in str(entered.metadata)
    assert adjustments.status(entry) == "waiting"
    approver = _other_board(who) if who in B else "treasurer"
    assert any("journal entry" in i.title for i in items_for(world.user(approver)))
    if who in B:
        assert not any("journal entry" in i.title for i in items_for(world.user(who)))
        with pytest.raises(adjustments.JournalError, match="different board member"):
            adjustments.approve(entry, actor=world.user(who))
    adjustments.approve(entry, actor=world.user(approver))
    assert adjustments.status(entry) == "approved"
    decided = effects.audit("books.journal_decided")[-1]
    assert decided.actor_id == world.user(approver).pk


@pytest.mark.scenario("books.journal")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"])
def test_nobody_but_the_board_and_manager_enters_a_journal_entry(world, books, who):
    from ledger.books import adjustments

    with pytest.raises(PermissionDenied):
        adjustments.enter(
            entry_on=_today() - datetime.timedelta(days=1),
            reason="Persona",
            lines=_journal_lines(),
            actor=world.user(who),
        )


@pytest.mark.scenario("books.journal", persona="manager")
def test_the_manager_never_approves_a_journal_entry(world, books):
    from ledger.books import adjustments

    entry = adjustments.enter(
        entry_on=_today() - datetime.timedelta(days=1),
        reason="Persona",
        lines=_journal_lines(),
        actor=world.user("president"),
    )
    with pytest.raises(PermissionDenied):
        adjustments.approve(entry, actor=world.user("manager"))


@pytest.mark.scenario("books.journal", persona="treasurer")
def test_a_journal_entry_never_goes_into_a_closed_month_and_never_unbalanced(world, books):
    from ledger.books import adjustments, periods
    from ledger.books.adjustments import LineInput
    from ledger.books.models import Fund

    _close_month()
    day, _end = periods.month_bounds(_closed_key())
    with pytest.raises(adjustments.JournalError, match="closed"):
        adjustments.enter(
            entry_on=day + datetime.timedelta(days=5),
            reason="Persona backdated",
            lines=_journal_lines(),
            actor=world.user("treasurer"),
        )
    with pytest.raises(adjustments.JournalError, match="balance"):
        adjustments.enter(
            entry_on=_today() - datetime.timedelta(days=1),
            reason="Persona unbalanced",
            lines=[
                LineInput("6950 Adjustments", Fund.OPERATING, debit_cents=100),
                LineInput("6950 Adjustments", Fund.OPERATING, credit_cents=99),
            ],
            actor=world.user("treasurer"),
        )


@pytest.mark.scenario("books.journal", persona="secretary")
def test_an_approved_entry_is_corrected_by_a_reversing_entry_never_an_edit(world, books, effects):
    from core.append_only import AppendOnlyError
    from ledger.books import adjustments

    entry = adjustments.enter(
        entry_on=_today() - datetime.timedelta(days=2),
        reason="Persona",
        lines=_journal_lines(10_000),
        actor=world.user("secretary"),
    )
    adjustments.approve(entry, actor=world.user("president"))
    with pytest.raises(AppendOnlyError), _sys():
        entry.save()
    rev = adjustments.reverse(
        entry, entry_on=_today(), reason="Posted in error (persona)", actor=world.user("secretary")
    )
    assert rev.reverses_id == entry.pk
    assert effects.audit("books.journal_entered")[-1].metadata.get("reverses_id") == entry.pk


# --- Charge-backs -----------------------------------------------------------------------------


def _chargeback(world, who, lot="joint"):
    from ledger import chargebacks

    return chargebacks.propose(
        lot=world.lots[lot],
        amount_cents=12_500,
        description="Repair of the entrance sign (persona)",
        citation_kind="declaration",
        citation="Decl. 7.3 (damage to common elements)",
        actor=world.user(who),
    )


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", BOARD)
def test_a_charge_back_on_a_home_is_approved_by_another_board_member_and_the_home_told(
    world, books, effects, who
):
    from core.scoping import system_access
    from ledger import chargebacks
    from ledger.models import LedgerEntry

    cb = _chargeback(world, who)
    assert effects.audit("chargeback.proposed")[-1].metadata["amount_cents"] == 12_500
    with pytest.raises(chargebacks.ChargeBackError, match="different board member"):
        chargebacks.approve(cb, actor=world.user(who))
    effects.mark()
    chargebacks.approve(cb, actor=world.user(_other_board(who)))
    with system_access("persona charge-back"):
        entry = LedgerEntry.objects.filter(lot=world.lots["joint"]).latest("id")
    assert entry.amount_cents == 12_500
    assert entry.description.startswith("Charge-back:")
    notices = [m for m in effects.emails if "A charge on your account" in m.subject]
    told = {a for m in notices for a in (*m.to, *m.cc, *m.bcc)}
    # Both joint owners and the authorized contact; never the view-only contact.
    assert {world[k].email for k in ("joint_a", "joint_b", "authorized")} <= told, told
    assert world["view_only"].email not in told
    body = notices[0].body
    assert "$125.00" in body and "Decl. 7.3" in body and "about=billing" in body


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_never_charges_back_to_their_own_home(world, books, effects, who):
    from ledger import chargebacks

    with pytest.raises(chargebacks.ChargeBackError, match="own home"):
        _chargeback(world, who, lot=who)
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_proposes_or_approves_a_charge_back(world, books, who):
    from ledger import chargebacks

    with pytest.raises(PermissionDenied):
        _chargeback(world, who)
    cb = _chargeback(world, "president")
    with pytest.raises((PermissionDenied, chargebacks.ChargeBackError)):
        chargebacks.approve(cb, actor=world.user(who))


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", ["joint_a", "joint_b", "authorized", "sole_owner", "tenant"])
def test_the_charge_back_shows_on_its_own_homes_account_only(world, as_, books, who):
    from ledger import chargebacks

    cb = _chargeback(world, "president")
    chargebacks.approve(cb, actor=world.user("treasurer"))
    text = as_(who).get(reverse("my_account")).content.decode()
    on_home = who in ("joint_a", "joint_b", "authorized")
    assert ("Decl. 7.3" in text) is on_home, who
    status = as_(who).get(reverse("chargeback_detail", args=[cb.pk])).status_code
    assert status in (403, 404), f"{who}: {status}"


# --- Chart of accounts and the general ledger ---------------------------------------------


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_adds_an_account_and_no_two_accounts_share_a_number(
    world, as_, books, effects, who
):
    from ledger import chart
    from ledger.models import ChartAccount

    response = as_(who).post(
        reverse("chart_of_accounts"),
        {"action": "add", "number": "5195", "name": "Fountain (persona)", "kind": "expense"},
    )
    assert response.status_code == 302
    with _sys():
        acc = ChartAccount.objects.get(number="5195")
    assert acc.name == "Fountain (persona)"
    assert effects.audit("chart.account_added")[-1].actor_id == world.user(who).pk
    with pytest.raises(chart.ChartError, match="already"):
        chart.add(number="5195", name="Another", kind="expense", actor=world.user(who))


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", ["manager", "auditor"])
def test_the_manager_and_auditor_read_the_chart_but_never_change_it(world, as_, books, who):
    from ledger import chart

    client = as_(who)
    assert client.get(reverse("chart_of_accounts")).status_code == 200
    response = client.post(
        reverse("chart_of_accounts"),
        {"action": "add", "number": "5196", "name": "Persona", "kind": "expense"},
    )
    assert response.status_code == 403
    with pytest.raises(PermissionDenied):
        chart.add(number="5196", name="Persona", kind="expense", actor=world.user(who))


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_the_general_ledger_downloads_as_csv_and_is_audited(world, as_, books, effects, who):
    response = as_(who).get(reverse("general_ledger_csv"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    body = b"".join(response.streaming_content) if response.streaming else response.content
    assert body.decode().lstrip("﻿").startswith("Account number,Account,Date")
    assert effects.audit("books.general_ledger_exported")


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", ["sysadmin", "sole_owner", "joint_b", "tenant", "former_owner"])
def test_nobody_else_downloads_the_general_ledger(world, as_, books, who):
    status = as_(who).get(reverse("general_ledger_csv")).status_code
    assert status in (403, 404), f"{who}: {status}"


# --- Configuration export with the books' structure -------------------------------------

PASSPHRASE = "maple willow harbor lantern quiet persona"  # nosec B105 - test passphrase


@pytest.mark.scenario("books.config_export")
@pytest.mark.parametrize("who", ["president", "treasurer", "sysadmin"])
def test_the_books_travel_only_in_an_export_by_someone_who_may_view_them(
    world, as_, books, effects, who
):
    from community import config_transfer as ct

    text, _left_out = ct.export(
        actor=world.user(who),
        passphrase=PASSPHRASE,
        include_keys=False,
        request=_fresh_request(as_, world, who),
    )
    _header, payload = ct.open_file(text.encode(), PASSPHRASE)
    event = effects.audit("config.exported")[-1]
    if who == "sysadmin":
        assert payload.get("books") is None
        assert event.metadata["books"] is False
    else:
        names = {a["name"] for a in payload["books"]["bank_accounts"]}
        assert "Operating (persona)" in names
        for account in payload["books"]["bank_accounts"]:
            assert set(account) == {
                "name",
                "institution",
                "last_four",
                "fund",
                "account",
                "primary",
            }
        assert event.metadata["books"] is True
    told = [m for m in effects.emails if "configuration was exported" in m.subject]
    assert told, "the board is told of an export"


@pytest.mark.scenario("books.config_export")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "arc_reviewer"])
def test_nobody_else_exports_the_configuration(world, as_, books, who):
    from community import config_transfer as ct

    with pytest.raises((PermissionDenied, ct.ConfigTransferError)):
        ct.export(
            actor=world.user(who),
            passphrase=PASSPHRASE,
            include_keys=False,
            request=_fresh_request(as_, world, who),
        )
    assert as_(who).get(reverse("config_export")).status_code in (403, 404)


@pytest.mark.scenario("books.config_export", persona="president")
def test_an_export_needs_a_fresh_second_factor(world, books):
    from django.test import RequestFactory

    from community import config_transfer as ct

    request = RequestFactory().post("/")
    request.session = {}
    request.user = world.user("president")
    with pytest.raises(ct.ConfigTransferError):
        ct.export(
            actor=world.user("president"),
            passphrase=PASSPHRASE,
            include_keys=False,
            request=request,
        )


@pytest.mark.scenario("books.config_export", persona="president")
def test_importing_into_a_portal_whose_books_are_in_use_is_refused(world, as_, books, effects):
    from community import config_transfer as ct

    request = _fresh_request(as_, world, "president")
    text, _ = ct.export(
        actor=world.user("president"), passphrase=PASSPHRASE, include_keys=False, request=request
    )
    with pytest.raises(ct.ConfigTransferError):
        ct.import_file(
            actor=world.user("president"), raw=text.encode(), passphrase=PASSPHRASE, request=request
        )
    assert effects.audit("config.import_refused")


# --- Write-offs and payables ---------------------------------------------------------------


def _arrears_charges(world):
    from ledger.models import LedgerEntry

    with _sys():
        return list(
            LedgerEntry.objects.filter(
                lot=world.lots["arrears_owner"], amount_cents__gt=0
            ).values_list("pk", flat=True)
        )


def _balance(lot):
    from ledger import services as ledger

    with _sys():
        return ledger.balance(lot.pk)


@pytest.mark.scenario("books.writeoff")
@pytest.mark.parametrize("who", ["manager", *BOARD])
def test_a_write_off_is_proposed_and_another_board_member_approves_it(world, books, effects, who):
    from ledger import writeoffs
    from ledger.models import CollectionCase

    lot = world.lots["arrears_owner"]
    owed = _balance(lot)
    assert owed == 3 * M + 2_500
    wo = writeoffs.propose(
        lot=lot,
        charge_ids=_arrears_charges(world),
        reason="bankruptcy",
        citation="Collection policy 6 (persona)",
        lien="none",
        actor=world.user(who),
    )
    assert effects.audit("writeoff.proposed")
    approver = _other_board(who) if who in B else "treasurer"
    if who in B:
        with pytest.raises(writeoffs.WriteOffError, match="another board member"):
            writeoffs.approve(wo, actor=world.user(who))
    postings = writeoffs.approve(wo, actor=world.user(approver))
    assert sum(p.amount_cents for p in postings) == owed
    assert _balance(lot) == 0
    with _sys():
        assert CollectionCase.objects.get(lot=lot).state == "closed"
    assert effects.audit("writeoff.approved")[-1].metadata.get("case_closed") is True


@pytest.mark.scenario("books.writeoff")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "arrears_owner"])
def test_nobody_off_the_board_approves_a_write_off_and_owners_never_propose(world, books, who):
    from ledger import writeoffs

    if who not in ("manager",):
        with pytest.raises(PermissionDenied):
            writeoffs.propose(
                lot=world.lots["arrears_owner"],
                charge_ids=_arrears_charges(world),
                reason="small",
                citation="Persona",
                lien="none",
                actor=world.user(who),
            )
    wo = writeoffs.propose(
        lot=world.lots["arrears_owner"],
        charge_ids=_arrears_charges(world),
        reason="small",
        citation="Persona",
        lien="none",
        actor=world.user("president"),
    )
    with pytest.raises(PermissionDenied):
        writeoffs.approve(wo, actor=world.user(who))


@pytest.mark.scenario("books.writeoff")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_member_never_writes_off_their_own_home(world, books, effects, who):
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger import writeoffs

    fee = ledger.post_charge(
        lot=world.lots[who],
        kind="other_charge",
        amount_cents=12_000,
        description="Pond fine (persona)",
        actor=SYSTEM,
    )
    with pytest.raises(writeoffs.WriteOffError, match="own home"):
        writeoffs.propose(
            lot=world.lots[who],
            charge_ids=[fee.pk],
            reason="small",
            citation="Persona",
            lien="none",
            actor=world.user(who),
        )
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("books.payables")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_what_the_association_owes_shows_the_approved_invoice_and_its_vendor_statement(
    world, as_, books, vendor_bits, effects, who
):
    inv = _approved_invoice(world, vendor_bits, 30_000, number=f"PAY-{who}")
    page = as_(who).get(reverse("payables_aging")).content.decode()
    assert "What the association owes" in page and "Pond Pros (persona)" in page
    response = as_(who).get(reverse("vendor_statement_csv", args=[inv.vendor_id]))
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    assert "Balance owed" in response.content.decode()
    assert effects.audit("payables.statement_exported")


@pytest.mark.scenario("books.payables")
@pytest.mark.parametrize("who", ["sysadmin", "sole_owner", "two_lots", "tenant", "view_only"])
def test_nobody_else_sees_what_the_association_owes(world, as_, books, vendor_bits, who):
    inv = _approved_invoice(world, vendor_bits, 30_000, number=f"PAY-{who}")
    for name, args in (
        ("payables_aging", []),
        ("vendor_statement", [inv.vendor_id]),
        ("vendor_statement_csv", [inv.vendor_id]),
    ):
        status = as_(who).get(reverse(name, args=args)).status_code
        assert status in (403, 404), f"{who} {name}: {status}"


# --- Reserves -------------------------------------------------------------------------------


def _component(world, who):
    from ledger import reserve_plan

    return reserve_plan.save_component(
        actor=world.user(who),
        name="Main road paving (persona)",
        category="roads",
        quantity="1,200 sq yd",
        replacement_cost_cents=18_000_000,
        useful_life_years=25,
        remaining_life_years=6,
        last_replaced_year=None,
        notes="Board note: get three paving bids",
        active=True,
    )


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_plans_and_adopts_the_reserves_append_only(world, books, effects, who):
    from core.append_only import AppendOnlyError
    from ledger import reserve_plan

    _component(world, who)
    reserve_plan.save_settings(
        starting_balance_cents=2_500_000,
        balance_as_of=_today().replace(month=1, day=1),
        annual_contribution_cents=600_000,
        inflation_bp=300,
        interest_bp=100,
        horizon_years=30,
        actor=world.user(who),
    )
    projection, _balance_now = reserve_plan.current_projection()
    assert all(isinstance(r.expense_cents, int) for r in projection.rows)
    snap = reserve_plan.adopt(actor=world.user(who))
    assert effects.audit("reserves.adopted")[-1].actor_id == world.user(who).pk
    assert all("notes" not in c for c in snap.components)
    with pytest.raises(AppendOnlyError), _sys():
        snap.save()


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_changes_or_adopts_the_reserve_plan(world, books, who):
    from ledger import reserve_plan

    with pytest.raises(PermissionDenied):
        _component(world, who)
    with pytest.raises(PermissionDenied):
        reserve_plan.adopt(actor=world.user(who))


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "phone_only"])
def test_owners_see_the_adopted_summary_without_board_notes(world, as_, books, who):
    from ledger import reserve_plan

    _component(world, "treasurer")
    reserve_plan.adopt(actor=world.user("treasurer"))
    text = as_(who).get(reverse("owner_budget")).content.decode()
    assert "Main road paving (persona)" in text
    assert "three paving bids" not in text
    assert as_(who).get(reverse("reserve_plan")).status_code in (403, 404)


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_the_reserve_projection_csv_is_audited(world, as_, books, effects, who):
    _component(world, "president")
    response = as_(who).get(reverse("reserve_export"))
    assert response.status_code == 200
    assert response.content.decode().lstrip("﻿").startswith("Year,Starting balance")
    assert effects.audit("reserves.exported")


# --- Investments ----------------------------------------------------------------------------


def _buy(world, books, who, fund="reserve", cents=5_000_000):
    from ledger import investments as inv

    return inv.record_purchase(
        kind="cd",
        institution="Example Bank",
        last_four="1234",
        fund=fund,
        purchased_on=_today() - datetime.timedelta(days=1),
        principal_cents=cents,
        rate_bp=425,
        matures_on=_today() + datetime.timedelta(days=300),
        interest_paid="maturity",
        connection=books["rs"] if fund == "reserve" else books["op"],
        line=None,
        actor=world.user(who),
    )


@pytest.mark.scenario("finance.investments")
@pytest.mark.parametrize("who", BOARD)
def test_buying_with_reserve_money_always_takes_a_second_board_member(world, books, effects, who):
    from core.my_items import items_for
    from ledger import investments as inv
    from ledger.models_investments import InvestmentEvent

    holding = _buy(world, books, who)
    assert inv.status(holding) == inv.AWAITING
    with _sys():
        assert not InvestmentEvent.objects.filter(investment=holding).exists(), "posted early"
    second = _other_board(who)
    assert any("Approve or decline buying" in i.title for i in items_for(world.user(second)))
    with pytest.raises(inv.InvestmentError, match="Another board member"):
        inv.decide_purchase(holding, approve=True, actor=world.user(who))
    inv.decide_purchase(holding, approve=True, actor=world.user(second))
    assert inv.status(holding) == inv.ACTIVE
    assert inv.totals()["reserve"] == 5_000_000
    recorded = effects.audit("investments.purchase_recorded")[-1]
    assert "Example Bank" not in str(recorded.metadata) and "1234" not in str(recorded.metadata)


@pytest.mark.scenario("finance.investments")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_buys_or_approves_an_investment(world, books, who):
    from ledger import investments as inv

    with pytest.raises(PermissionDenied):
        _buy(world, books, who)
    holding = _buy(world, books, "president")
    with pytest.raises(PermissionDenied):
        inv.decide_purchase(holding, approve=True, actor=world.user(who))


@pytest.mark.scenario("finance.investments", persona="treasurer")
def test_an_account_number_never_goes_in_beyond_the_last_four(world, books):
    from ledger import investments as inv

    with pytest.raises(inv.InvestmentError):
        inv.record_purchase(
            kind="cd",
            institution="Example Bank",
            last_four="12345",
            fund="reserve",
            purchased_on=_today(),
            principal_cents=100_000,
            rate_bp=400,
            matures_on=_today() + datetime.timedelta(days=90),
            interest_paid="maturity",
            actor=world.user("treasurer"),
        )


# --- Bank signers, two signatures, duties ---------------------------------------------------


def _person(world, key):
    return world[key].person.pk


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", BOARD)
def test_the_board_records_bank_signers_with_a_resolution(world, books, effects, who):
    from ledger import signers

    with pytest.raises(signers.SignerError, match="resolution"):
        signers.add(
            books["op"], person_id=_person(world, "treasurer"), on=_today(), actor=world.user(who)
        )
    signers.add(
        books["op"],
        person_id=_person(world, "treasurer"),
        on=_today(),
        resolution_ref="R-2026-21 (persona)",
        actor=world.user(who),
    )
    current = signers.current()[books["op"].pk]
    assert [s.person_id for s in current] == [_person(world, "treasurer")]
    assert effects.audit("signers.added")
    with pytest.raises(signers.SignerError, match="board seat"):
        signers.add(
            books["op"],
            person_id=_person(world, "sole_owner"),
            on=_today(),
            resolution_ref="R-2026-21",
            actor=world.user(who),
        )


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_records_a_signer(world, books, who):
    from ledger import signers

    with pytest.raises(PermissionDenied):
        signers.add(
            books["op"],
            person_id=_person(world, "treasurer"),
            on=_today(),
            resolution_ref="R-2026-21",
            actor=world.user(who),
        )


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", ["president", "auditor", "manager", "sole_owner"])
def test_duties_and_controls_are_for_the_board_and_auditor(world, as_, books, who):
    response = as_(who).get(reverse("finance_duties"))
    if who in ("president", "auditor"):
        assert response.status_code == 200
        assert 'data-testid="duties-table"' in response.content.decode()
    else:
        assert response.status_code in (403, 404)


@pytest.mark.scenario("finance.controls", persona="treasurer")
def test_the_assessment_increase_cap_refuses_adoption_until_an_owners_vote(world, books, effects):
    from community import services as community
    from core.policy import SYSTEM
    from ledger import dues_cap

    community.set_rule(
        key="assessment.max_increase_bp", value="1000", citation="Decl. 8.4", actor=SYSTEM
    )
    within = dues_cap.check(M, M + 2_000)
    over = dues_cap.check(M, M + 5_000)
    assert not within.over and over.over
    assert over.max_cents == M + 2_500


# --- Finance options (D80-D85) ----------------------------------------------------------------

OPTION_PAGES = {
    "overdue_interest": "interest",
    "cashflow_forecast": "cashflow",
    "capital_projects": "capital_projects",
    "insurance_claims": "insurance_claims",
}


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "tenant"])
def test_each_finance_option_is_404_while_off_and_for_staff_only_when_on(world, as_, who):
    from core import features
    from core.policy import SYSTEM

    client = as_(who)
    for key, name in OPTION_PAGES.items():
        assert client.get(reverse(name)).status_code == 404, f"{who} {name} while off"
        features.set_feature(key, True, actor=SYSTEM)
        status = client.get(reverse(name)).status_code
        if who in ("sole_owner", "tenant"):
            assert status in (403, 404), f"{who} {name}: {status}"
        elif who == "auditor" and name == "interest":
            assert status in (200, 403), f"{who} {name}: {status}"
        else:
            assert status == 200, f"{who} {name}: {status}"


@pytest.fixture
def interest_on(world):
    from community import services as community
    from core import features
    from core.policy import SYSTEM

    features.set_feature("overdue_interest", True, actor=SYSTEM)
    community.set_rule(
        key="interest.annual_rate_bp", value="1200", citation="Decl. 8.6", actor=SYSTEM
    )
    community.set_rule(key="interest.grace_days", value="0", citation="Decl. 8.6", actor=SYSTEM)


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", BOARD)
def test_overdue_interest_is_posted_by_the_board_in_cents_once_a_month(
    world, interest_on, effects, who
):
    from ledger import interest
    from ledger.models import EntryKind, LedgerEntry

    month = _today().replace(day=1) - datetime.timedelta(days=1)
    count = interest.post_interest(year=month.year, month=month.month, actor=world.user(who))
    assert count >= 1
    with _sys():
        rows = list(LedgerEntry.objects.filter(kind=EntryKind.INTEREST))
    assert rows and all(isinstance(r.amount_cents, int) and r.amount_cents > 0 for r in rows)
    charged = {r.lot_id for r in rows}
    # Last month's assessment was past due at its end on every home (the
    # payments came this month); the arrears home is charged, and the board
    # member's own home is skipped (D65), recorded in the audit.
    assert world.lots["arrears_owner"].pk in charged
    assert world.lots[who].pk not in charged, "own home charged by its owner"
    assert effects.audit("ledger.interest_posted")[-1].metadata["skipped_own"]
    assert interest.post_interest(year=month.year, month=month.month, actor=world.user(who)) == 0
    assert effects.audit("ledger.interest_posted")


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_posts_interest(world, interest_on, who):
    from ledger import interest

    month = _today().replace(day=1) - datetime.timedelta(days=1)
    with pytest.raises(PermissionDenied):
        interest.post_interest(year=month.year, month=month.month, actor=world.user(who))


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", ["manager", *BOARD])
def test_a_capital_project_at_the_threshold_takes_two_board_members(world, effects, who):
    from community import services as community
    from core import features
    from core.policy import SYSTEM
    from operations import capital_projects as cp

    features.set_feature("capital_projects", True, actor=SYSTEM)
    community.set_rule(
        key="capital.second_approval_cents", value="500000", citation="Policy 4", actor=SYSTEM
    )
    p = cp.create(
        title="Pond dredging (persona)",
        budget_cents=900_000,
        funding="reserve",
        actor=world.user(who),
    )
    cp.ask_approval(p, resolution_ref="R-2026-22", actor=world.user(who))
    if who == "manager":
        with pytest.raises(PermissionDenied):
            cp.approve(p, actor=world.user(who))
        first, second = "president", "treasurer"
    else:
        first, second = who, _other_board(who)
    p = cp.approve(p, actor=world.user(first))
    assert p.state == "planned", "one approval is not enough at the threshold"
    with pytest.raises(cp.ProjectError):
        cp.approve(p, actor=world.user(first))
    p = cp.approve(p, actor=world.user(second))
    assert p.state != "planned"
    assert effects.audit("capital.approved")


# --- Audit export, anomalies and budgets (D105, D106, D115) ---------------------------------


@pytest.mark.scenario("finance.audit_export")
@pytest.mark.parametrize("who", ["president", "treasurer", "auditor"])
def test_the_board_or_auditor_builds_a_signed_audit_export(world, books, effects, who):
    from unittest import mock

    from ledger.books import audit_export, package

    start = _books_start() + datetime.timedelta(days=1)
    with mock.patch("ledger.tasks.build_audit_export.defer"):
        export = audit_export.request_export(start, _today(), actor=world.user(who))
    assert effects.audit("books.audit_export_requested")[-1].actor_id == world.user(who).pk
    with _sys():
        result = audit_export.build(export)
    assert result.ok
    fh = audit_export.open_for_download(export, actor=world.user(who))
    data = fh.read()
    assert data.startswith(b"PK")
    assert package.verify(data) == [], "the manifest's signature checks"
    assert effects.audit("books.audit_export_downloaded")


@pytest.mark.scenario("finance.audit_export")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "sole_owner", "tenant"])
def test_nobody_else_asks_for_an_audit_export(world, books, who):
    from ledger.books import audit_export

    with pytest.raises(PermissionDenied):
        audit_export.request_export(
            _books_start() + datetime.timedelta(days=1), _today(), actor=world.user(who)
        )


@pytest.mark.scenario("finance.anomalies")
@pytest.mark.parametrize("who", BOARD)
def test_a_finding_about_a_board_members_own_action_is_decided_by_another(
    world, books, effects, who
):
    from core import features
    from core.policy import SYSTEM
    from ledger import anomalies
    from ledger import services as ledger
    from ledger.models import AnomalyFinding

    features.set_feature("anomaly_checks", True, actor=SYSTEM)
    target = "sole_owner"
    ledger.post_credit(
        lot=world.lots[target],
        amount_cents=40_000,
        description="Persona goodwill",
        actor=world.user(who),
    )
    anomalies.run(actor=SYSTEM)
    with _sys():
        finding = AnomalyFinding.objects.filter(rule="owner_credit").latest("id")
    effects.mark()
    with pytest.raises(anomalies.AnomalyError, match="own action"):
        anomalies.decide(finding, outcome="dismissed", reason="Fine", actor=world.user(who))
    assert effects.audit("policy.own_matter_refused")
    anomalies.decide(
        finding,
        outcome="dismissed",
        reason="Agreed goodwill (persona)",
        actor=world.user(_other_board(who)),
    )
    assert effects.audit("anomaly.decided")


@pytest.mark.scenario("finance.anomalies")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner"])
def test_staff_see_findings_but_only_the_board_decides(world, as_, books, who):
    from core import features
    from core.policy import SYSTEM
    from ledger import anomalies
    from ledger import services as ledger
    from ledger.models import AnomalyFinding

    features.set_feature("anomaly_checks", True, actor=SYSTEM)
    ledger.post_credit(
        lot=world.lots["two_lots_1"],
        amount_cents=40_000,
        description="Persona",
        actor=world.user("president"),
    )
    anomalies.run(actor=SYSTEM)
    with _sys():
        finding = AnomalyFinding.objects.filter(rule="owner_credit").latest("id")
    with pytest.raises((PermissionDenied, anomalies.AnomalyError)):
        anomalies.decide(finding, outcome="dismissed", reason="x" * 5, actor=world.user(who))
    status = as_(who).get(reverse("anomaly_detail", args=[finding.pk])).status_code
    assert status == (200 if who in ("manager", "auditor") else status), who
    if who in ("sysadmin", "sole_owner"):
        assert status in (403, 404)


@pytest.mark.scenario("finance.budgets")
@pytest.mark.parametrize("who", ["manager", *BOARD])
def test_the_manager_drafts_a_budget_and_only_the_board_adopts_it(world, effects, who):
    from ledger import budget_versions as bv
    from ledger import services as ledger
    from ledger.books import periods

    fy = periods.fiscal_year_of(_today()) + 1
    budget = ledger.create_budget(fiscal_year=fy, actor=world.user(who))
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=12 * M * 21,
        income_source="assessments",
        actor=world.user(who),
    )
    from operations.models import ExpenseCategory

    with _sys():
        grounds = ExpenseCategory.objects.create(code="5197", name="Grounds (persona)")
    ledger.add_line(
        budget,
        kind="expense",
        name="Grounds (persona)",
        annual_cents=4_000_000,
        category=grounds,
        actor=world.user(who),
    )
    result = bv.balance_to_zero(
        budget, actor=world.user(who) if who != "manager" else world.user("president")
    )
    assert result["amount_cents"] == 12 * M * 21 - 4_000_000
    if who == "manager":
        with pytest.raises(PermissionDenied):
            ledger.adopt_budget(budget, actor=world.user(who))
        return
    ledger.adopt_budget(budget, actor=world.user(who))
    assert effects.audit("budget.adopted")


# --- Streamlined collections, quick actions ------------------------------------------------


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", ["manager", "president", "secretary"])
def test_open_collection_case_opens_one_case_and_goes_to_it(world, as_, effects, who):
    from ledger.models import CollectionCase

    lot = world.lots["two_lots_1"]
    url = reverse("lot_ledger_action", args=[lot.pk, "collection"])
    first = as_(who).post(url)
    second = as_(who).post(url)
    with _sys():
        case = CollectionCase.objects.get(lot=lot)
    assert first.status_code == second.status_code == 302
    assert first["Location"] == second["Location"] == reverse("collection_detail", args=[case.pk])
    assert len(effects.audit("collection.opened")) == 1


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "two_lots", "sole_owner", "authorized"])
def test_nobody_else_opens_a_collection_case(world, as_, who):
    from ledger.models import CollectionCase

    lot = world.lots["two_lots_1"]
    status = as_(who).post(reverse("lot_ledger_action", args=[lot.pk, "collection"])).status_code
    assert status in (403, 404), f"{who}: {status}"
    with _sys():
        assert not CollectionCase.objects.filter(lot=lot).exists()


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "sysadmin"])
def test_record_checks_is_a_quick_action_for_the_board_and_manager_only(world, who):
    from core.my_items import quick_actions

    labels = [a["url"] for a in quick_actions(world.user(who))]
    assert (reverse("record_payments") in labels) is (who in ("president", "manager")), who


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_a_reprinted_notice_comes_from_the_case_as_a_pdf_and_is_audited(world, as_, effects, who):
    from ledger.models import CollectionCase

    with _sys():
        case = CollectionCase.objects.get(lot=world.lots["arrears_owner"])
    response = as_(who).get(reverse("collection_notice_pdf", args=[case.pk, "first"]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    body = b"".join(response.streaming_content) if response.streaming else response.content
    assert body.startswith(b"%PDF")
    assert effects.audit("ledger.notice_generated")[-1].metadata["kind"] == "first"


# --- Query budgets per persona --------------------------------------------------------------

QUERY_PAGES = {
    "president": ("home", "my_items", "finance_overview"),
    "treasurer": ("home", "finance_overview"),
    "manager": ("home", "my_items", "finance_overview"),
    "sysadmin": ("home", "error_reports"),
    "sole_owner": ("home", "my_account", "my_lot"),
    "two_lots": ("home", "my_account"),
    "joint_a": ("home", "my_account"),
    "tenant": ("home",),
}


def _count(client, name):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client.get(reverse(name))  # warm: the session's first visit
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(reverse(name))
    assert response.status_code == 200, (name, response.status_code)
    return len(ctx.captured_queries), ctx


@pytest.mark.scenario("finance.query_budget")
@pytest.mark.parametrize("who", list(QUERY_PAGES))
def test_pages_do_not_grow_with_the_number_of_homes(world, as_, who):
    from community import services as community
    from community.models import Lot, Person
    from core.policy import SYSTEM

    client = as_(who)
    before = {name: _count(client, name)[0] for name in QUERY_PAGES[who]}
    with _sys():
        for n in range(8):
            lot = Lot.objects.create(
                number=900 + n, street_address=f"{900 + n} Extra Lane (fictional)"
            )
            person = Person.objects.create(
                display_name=f"Extra owner {n}", email=f"extra{n}@persona.example.com"
            )
            community.record_ownership(
                person=person,
                lot=lot,
                start_date=_today() - datetime.timedelta(days=10),
                actor=SYSTEM,
            )
    after = {name: _count(client, name)[0] for name in QUERY_PAGES[who]}
    grew = {n: after[n] - before[n] for n in before if after[n] - before[n] > 2}
    assert grew == {}, f"{who}: {before} -> {after}"


@pytest.mark.scenario("finance.query_budget")
@pytest.mark.parametrize("who", ["president", "manager", "sole_owner", "sysadmin"])
def test_features_rules_and_the_security_level_are_read_once_per_page(world, as_, who):
    _n, ctx = _count(as_(who), "home")
    sql = [q["sql"] for q in ctx.captured_queries]
    assert sum('FROM "core_featuresetting"' in s for s in sql) <= 2
    assert sum('FROM "community_governingrule"' in s for s in sql) <= 3
    assert sum('FROM "core_securitylevelchange"' in s for s in sql) <= 2
