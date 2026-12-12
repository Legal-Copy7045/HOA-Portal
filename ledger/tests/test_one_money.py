"""One money source (D147): the books are the answer to "how much money we
have" on every page, the same figure as the month close and the forecast;
typed figures only before the books start, so labelled. One reconciliation
engine; the meeting packet and the resale certificate (68 Pa.C.S. § 5407)
read the same figures and attach the books' statements and the current
year's budget."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core import features
from core.policy import SYSTEM
from ledger import accounting, cashflow, money, owner_finance, reserve_minimum, reserve_plan
from ledger.books import close
from ledger.tests.test_books import (  # noqa: F401
    OCT_END,
    _close_october,
    _october,
    _rules,
    w,
)

pytestmark = pytest.mark.django_db

TYPED_ON = datetime.date(2026, 1, 1)


def _plan(board, *, cents=4200000, as_of=TYPED_ON):
    features.set_feature("reserves", True, actor=SYSTEM)
    reserve_plan.save_settings(
        starting_balance_cents=cents,
        balance_as_of=as_of,
        annual_contribution_cents=1500000,
        inflation_bp=0,
        interest_bp=150,
        horizon_years=10,
        actor=board,
    )


def _snapshot(board, fully_funded=24000000, percent=17):
    from ledger.models import ReserveStudySnapshot

    return ReserveStudySnapshot.objects.create(
        adopted_by=board,
        adopted_on=datetime.date(2026, 2, 1),
        start_year=2026,
        horizon_years=10,
        starting_balance_cents=4200000,
        annual_contribution_cents=1500000,
        inflation_bp=0,
        interest_bp=150,
        fully_funded_cents=fully_funded,
        percent_funded=percent,
        needed_contribution_cents=0,
        total_expense_cents=0,
        lowest_end_cents=0,
        lowest_year=2026,
    )


def _minimum(board, cents=100000):
    reserve_minimum.adopt(amount_cents=cents, resolution_ref="R-1 (test)", actor=board)


# --- The figure before the books start ------------------------------------------------------


def test_before_the_books_every_page_reads_the_typed_figure_so_labelled(w):  # noqa: F811
    """The $42,000 vs $48,077.50 disagreement: the minimum tile read the typed
    balance, the owners' page the reserve plan's projection from it. Now both
    (and the forecast, the plan, the dashboard) read the typed figure."""
    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"])
    _minimum(w["board"])
    today = timezone.localdate()
    pos = money.position(today)
    assert pos.source == money.TYPED and not pos.from_books and not pos.closed
    assert pos.reserve == 4200000 and pos.reserve_as_of == TYPED_ON
    assert pos.label.startswith("Typed, before the books started")
    assert pos.operating == accounting.book_balance(today)  # the typed opening, nothing since
    assert owner_finance.fund_balances(today).reserve == 4200000
    assert cashflow.opening_balances(today).reserve == 4200000
    assert cashflow.opening_balances(today).source == money.TYPED_LABEL
    assert reserve_minimum.status()["balance_cents"] == 4200000
    assert reserve_plan.plan_balance().cents == 4200000


def test_the_investments_hook_adds_to_each_fund(w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    before = money.position()
    hook = lambda as_of: {"reserve": 25000}  # noqa: E731
    money.register_investments(hook)
    try:
        after = money.position()
        assert after.reserve == before.reserve + 25000
        assert after.funds["reserve"].cash == before.funds["reserve"].cash
        assert after.investments == 25000 and after.total == before.total + 25000
    finally:
        money._INVESTMENT_SOURCES.remove(hook)


# --- With the books --------------------------------------------------------------------------


def test_with_the_books_every_page_agrees_with_the_month_close(w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])  # typed $42,000: never used once the books are in use
    _snapshot(w["board"])
    _minimum(w["board"])
    _close_october(w)
    end, positions = close.closed_fund_positions()
    pos = money.position()
    assert (pos.as_of, pos.closed, pos.source) == (end, True, money.BOOKS)
    assert pos.reserve == positions["reserve"]["cash"] == 550125
    assert pos.operating == positions["operating"]["cash"]
    assert pos.label == "From the books, end of October 2026 (closed)"
    funds = owner_finance.fund_balances()
    opening = cashflow.opening_balances(timezone.localdate())
    assert funds.reserve == opening.reserve == pos.reserve
    assert reserve_minimum.status()["balance_cents"] == pos.reserve
    assert reserve_plan.plan_balance().cents == pos.reserve
    assert reserve_plan.plan_balance().source == "books"
    # Percent funded today: the same reserve against the adopted plan's target.
    assert funds.percent_funded == pos.reserve * 100 // 24000000
    assert funds.plan_percent_at_adoption == 17


def test_board_and_owner_pages_show_the_same_figures_with_their_source(client, w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    _plan(w["board"])
    _snapshot(w["board"])
    _minimum(w["board"])
    _close_october(w)
    label = "From the books, end of October 2026 (closed)"
    client.force_login(w["board"])
    board_page = client.get(reverse("finance_overview")).content.decode()
    assert "$5,501.25" in board_page and label in board_page
    assert 'data-testid="money-source"' in board_page
    client.force_login(w["owner"])
    owner_page = client.get(reverse("owner_budget")).content.decode()
    assert "$5,501.25" in owner_page and label in owner_page
    assert "$42,000.00" not in owner_page
    assert "17% at adoption" in owner_page
    # Owners see totals only: no home, no account, nothing past due.
    assert "1 Alpha Way" not in owner_page and "2 Bravo Way" not in owner_page
    assert client.get(reverse("finance_overview")).status_code in (302, 403, 404)


def test_the_overview_plan_card_says_its_percent_is_at_adoption(client, w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])
    _snapshot(w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("finance_overview")).content.decode()
    assert "17% funded at adoption" in page


# --- One reconciliation engine ------------------------------------------------------------


def test_reconcile_before_the_books_says_so_and_links_to_starting_them(client, w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    from ledger.models import AccountingSetup

    AccountingSetup.objects.update(opening_cash_on=None)
    client.force_login(w["board"])
    page = client.get(reverse("reconcile")).content.decode()
    assert 'data-testid="books-not-started"' in page
    assert "?tab=setup" in page
    # Nothing is recorded from this page any more.
    response = client.post(reverse("reconcile"), {"statement_date": "2026-10-31"})
    assert response.status_code == 302
    from ledger.models import BankReconciliation

    assert not BankReconciliation.objects.exists()


def test_reconcile_with_the_books_lists_each_account_with_the_books_figure(client, w):  # noqa: F811
    from ledger.books import funds, journal

    features.set_feature("books", True, actor=SYSTEM)
    _rules(w)
    _october(w)
    client.force_login(w["board"])
    page = client.get(reverse("reconcile") + "?date=2026-10-31").content.decode()
    assert 'data-testid="reconcile-accounts"' in page
    for setup in funds.accounts():
        rec = journal.reconcile_account(setup, OCT_END)
        url = reverse("books_workbench", args=[setup.connection_id]) + "?period=2026-10"
        assert url in page
        from core.money import format_cents

        assert format_cents(rec.book_cents) in page
    # The old engine refuses once the books are in use.
    with pytest.raises(accounting.AccountingError):
        accounting.reconcile(
            statement_date=OCT_END,
            statement_balance_cents=0,
            cleared_deposit_ids=[],
            cleared_payment_ids=[],
            actor=w["board"],
        )


def test_reconcile_with_one_account_goes_to_its_page(client, w):  # noqa: F811
    from ledger.books.models import BankAccountSetup

    features.set_feature("books", True, actor=SYSTEM)
    BankAccountSetup.objects.filter(connection=w["rs"]).delete()
    client.force_login(w["board"])
    response = client.get(reverse("reconcile") + "?date=2026-10-31")
    assert response.status_code == 302
    assert response["Location"] == (
        reverse("books_workbench", args=[w["op"].pk]) + "?period=2026-10"
    )


def test_reconcile_is_read_by_the_books_readers_and_changed_by_no_auditor(client, w):  # noqa: F811
    # 0.55.0 full check (PAGE-2098): the auditor reads it, like the books'
    # per-account pages it links to; owners never.
    features.set_feature("books", True, actor=SYSTEM)
    client.force_login(w["owner"])
    assert client.get(reverse("reconcile")).status_code in (403, 404)
    client.force_login(w["auditor"])
    assert client.get(reverse("reconcile")).status_code == 200
    assert client.post(reverse("reconcile"), {"statement_date": "2026-10-31"}).status_code == 403


def test_past_reconciliations_stay_readable_on_accounting(client, w):  # noqa: F811
    from ledger.models import BankReconciliation

    features.set_feature("books", True, actor=SYSTEM)
    BankReconciliation.objects.create(
        statement_date=datetime.date(2026, 9, 30),
        statement_balance_cents=123400,
        book_balance_cents=123400,
        outstanding_deposits_cents=0,
        outstanding_payments_cents=0,
        difference_cents=0,
        reconciled_by=w["board"],
    )
    client.force_login(w["board"])
    page = client.get(reverse("accounting")).content.decode()
    assert "$1,234.00" in page and "Sep 30, 2026" in page


# --- The meeting packet --------------------------------------------------------------------


def _meeting(board):
    from governance import services as gov

    return gov.create_meeting(
        title="December board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=board,
    )


def _packet_text(packet) -> str:
    from core.tests.pdftext import pdf_text

    with packet.version.file.open("rb") as f:
        return pdf_text(f.read())


def test_packets_use_the_money_source_and_attach_the_closed_months_statements(w):  # noqa: F811
    from governance import packets

    features.set_feature("books", True, actor=SYSTEM)
    _close_october(w)
    meeting = _meeting(w["board"])
    for variant in ("board", "owner"):
        text = _packet_text(packets.build_packet(meeting, variant=variant, actor=w["board"]))
        assert "From the books, end of October 2026 (closed)" in text
        assert "5,501.25" in text  # the reserve, as the close
        assert "Financial statements: October 2026" in text
        assert "Balance sheet at October 31, 2026" in text
        assert "Budget against actual" in text
        # Totals only: never the unpaid balances by age of the statements.
        assert "Unpaid balances by age" not in text
        assert "board's figure" not in text and "cash book" not in text


def test_packet_before_the_books_names_the_typed_figures(w):  # noqa: F811
    from governance import packets

    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"])
    text = _packet_text(
        packets.build_packet(_meeting(w["board"]), variant="owner", actor=w["board"])
    )
    assert "Typed, before the books started" in text and "42,000.00" in text
    assert "no financial statements attached" in text


# --- The resale certificate ------------------------------------------------------------------


def _budget(fy: int, board, *, adopt=True):
    from ledger.models import Budget, BudgetLine, BudgetStatus

    budget = Budget.objects.create(fiscal_year=fy)
    BudgetLine.objects.create(
        budget=budget, kind="income", name=f"Dues FY{fy}", annual_cents=5280000
    )
    BudgetLine.objects.create(
        budget=budget, kind="expense", name=f"Mowing FY{fy}", annual_cents=1200000
    )
    if adopt:
        Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    return budget


def _certificate(w) -> str:  # noqa: F811
    from ledger import services as ledger

    obj = ledger.request_resale(lot=w["lot"], requester_name="Buyer (test)", actor=w["owner"])
    from core.tests.pdftext import pdf_text

    return pdf_text(ledger.resale_certificate(obj))


def test_resale_certificate_reads_the_books_and_attaches_statements_and_this_years_budget(w):  # noqa: F811
    from ledger.books import periods

    features.set_feature("books", True, actor=SYSTEM)
    _close_october(w)
    fy = periods.fiscal_year_of(timezone.localdate())
    _budget(fy, w["board"])
    _budget(fy + 1, w["board"])  # next year's, already adopted: never the attached one
    text = _certificate(w)
    assert "5,501.25" in text
    assert "per the books as of the end of October 2026, the last month closed" in text
    assert "Attachment B: Balance sheet and income and expense statement" in text
    assert "October 2026, from the books" in text
    assert "Balance sheet at October 31, 2026" in text
    assert "Attachment C: Current operating budget" in text
    assert f"Mowing FY{fy}" in text and f"Mowing FY{fy + 1}" not in text
    assert "Unpaid balances by age" not in text
    # Every § 5407(a) item is stated (or says it is not applicable).
    for n in range(1, 14):
        assert f"{n}. " in text, n
    assert "governmental requirements" in text and "leasehold estate" in text
    # C-8 (0.89.0 review): a blank item 12 is unanswered, never a silent "None".
    assert "[not yet answered: item 12]" in text


def test_resale_certificate_before_the_books_keeps_the_typed_figures_labelled(w):  # noqa: F811
    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"])
    text = _certificate(w)
    assert "42,000.00" in text and "typed figures, before the books started" in text
    # Never labeled a regularly prepared statement (D192).
    # Owner 2026-12-10: the title is just "Cash position by fund"; item 6 says none exist.
    assert "Attachment B: Cash position by fund" in text
    assert "(no regularly prepared statements exist)" not in text
    assert "No regularly prepared balance sheet or income and expense statement" in text
    assert "no operating budget is adopted for the current fiscal year" in text


def test_resale_capital_expenditures_come_from_the_reserve_plan(w):  # noqa: F811
    from ledger import services as ledger
    from ledger.models import ReserveComponent

    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"])
    year = timezone.localdate().year
    ReserveComponent.objects.create(
        name="Sealcoat (test)",
        category="roads",
        replacement_cost_cents=1800000,
        useful_life_years=5,
        last_replaced_year=year - 4,
        updated_by=w["board"],
    )
    items = ledger.resale_capital_expenditures(timezone.localdate())
    assert any("Sealcoat (test)" in label for label, _cents in items)
    assert "Sealcoat (test) (reserve plan" in _certificate(w)


def test_resale_item_11_is_answered_on_the_certificate_and_12_on_letters(client, w):  # noqa: F811
    from community.models import CommunityProfile
    from core.tests.pdftext import pdf_text
    from ledger import services as ledger

    features.set_feature("books", False, actor=SYSTEM)
    client.force_login(w["board"])
    client.post(reverse("letters_settings"), {"section": "settings", "resale_leaseholds": ""})
    # D-NEEDS: what the board knows on the day is answered on each certificate.
    obj = ledger.request_resale(lot=w["lot"], requester_name="Buyer (test)", actor=w["owner"])
    client.post(
        reverse("resale_detail", args=[obj.pk]),
        {
            "section": "answers",
            "area_gov_answer": "stated",
            "area_gov": "Township notice about the culvert (test)",
        },
    )
    obj.refresh_from_db()
    assert obj.area_gov == "Township notice about the culvert (test)"
    text = pdf_text(ledger.resale_certificate(obj))
    assert "Township notice about the culvert (test)" in text
    # C-8 (0.89.0 review): a blank item 12 is unanswered, never a silent "None".
    assert "[not yet answered: item 12]" in text
    # Owners never change the certificate facts.
    client.force_login(w["owner"])
    client.post(reverse("letters_settings"), {"section": "settings", "resale_leaseholds": "x"})
    assert CommunityProfile.get().resale_leaseholds == ""
    client.post(
        reverse("resale_detail", args=[obj.pk]), {"section": "answers", "judgments": "x (test)"}
    )
    obj.refresh_from_db()
    assert obj.judgments == ""
