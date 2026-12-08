"""Books and finance-controls scenarios (B084, area "books").

The books' pages by role, month close and reopening (D70), the official
reporting basis and accrual (D138), the chart of accounts and the general
ledger, the configuration export with the books, journal entries and
charge-backs, write-offs and payables, reserves, investments, bank signers
and duties, the finance options (D80-D85), the audit export, anomalies and
budgets (D105, D106, D115), the streamlined collection case, and query
budgets per persona.

How the walk is built (owner, 2026-12-08: "No quick and dirty on this"):

* Every function in ``DECISIONS`` decides every persona: allowed (walked to
  its outcome), refused (the exact status, and nothing changed), or not
  applicable with the reason. ``test_every_persona_is_decided_for_every_function``
  guards it, and the not-applicable cells are recorded as skips that carry
  their reason, so the coverage report shows them.
* Steps go through the pages as the signed-in persona (password and
  authenticator code). A service is called directly only to set a scenario
  up (as SYSTEM, the way the register import and the worker would) or where
  no page exists; each such call says so.
* The settings that change a function's behavior are walked state by state
  (``VARIANTS``; ``variant()`` records which scenario covers which state and
  ``test_every_declared_variant_state_has_a_scenario`` guards it). This is
  the local form of the suite's variants mechanism and moves to it when that
  lands.
* Dates are built from ``timezone.localdate()`` when the test runs, so
  ``pytest --now ...`` pins them; nothing depends on test order.
"""

from __future__ import annotations

import ast
import datetime
import re
from pathlib import Path

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

M = P.MONTHLY_CENTS
BOARD = P.BOARD
WITH_MFA = tuple(k for k in P.LOGINS if k != "unenrolled")
B = frozenset(BOARD)
BMA = B | {"manager", "auditor"}


# --- Who is decided how, per function -----------------------------------------------------

_NO_LOGIN = {
    k: "no login: a paper or household record only, nothing to sign in with"
    for k in P.KEYS
    if not P.BY_KEY[k].login and k not in ("anonymous", "vendor")
}
_NO_LOGIN["vendor"] = "the vendor has only the onboarding form, never a login"


def _decide(allowed, *, na=None):
    na = {**_NO_LOGIN, **(na or {})}
    allowed = frozenset(allowed)
    refused = tuple(k for k in P.KEYS if k not in allowed and k not in na)
    return {"allowed": allowed, "refused": refused, "na": na}


DECISIONS = {
    "books.pages": _decide(BMA | {"sysadmin"}),
    "books.close": _decide(B),
    "books.basis": _decide(B),
    "books.accrual": _decide(B),
    "books.chart": _decide(B),
    "books.config_export": _decide(B | {"sysadmin"}),
    "books.journal": _decide(B | {"manager"}),
    "books.chargeback": _decide(B),
    "books.writeoff": _decide(B | {"manager"}),
    "books.payables": _decide(BMA),
    "finance.reserves": _decide(B),
    "finance.investments": _decide(B),
    "finance.controls": _decide(B),
    "finance.options": _decide(B),
    "finance.audit_export": _decide(B | {"auditor"}),
    "finance.anomalies": _decide(B),
    "finance.budgets": _decide(B),
    "finance.streamline": _decide(B | {"manager"}),
    "finance.query_budget": _decide(
        WITH_MFA,
        na={
            "anonymous": "query budgets are measured on signed-in pages",
            "unenrolled": "a login without a second factor reaches only enrollment",
        },
    ),
}


# Settings that change what a function does, and their states (owner,
# 2026-12-08). Every state has a scenario (guarded below).
VARIANTS = {
    "books.close": {"period": ("open", "closed"), "security_level": ("high", "medium", "low")},
    "books.basis": {
        "official_basis": ("accrual", "modified_cash"),
        "security_level": ("high", "medium", "low"),
        "setup_mode": ("off", "on"),
    },
    "books.accrual": {"statement_basis": ("accrual", "modified_cash")},
    "books.journal": {
        "setup_mode": ("off", "on"),
        "security_level": ("high", "medium", "low"),
        "period": ("open", "closed"),
    },
    "books.chargeback": {"setup_mode": ("off", "on")},
    "books.writeoff": {"lien": ("none", "kept")},
    "finance.reserves": {"feature.reserves": ("on", "off")},
    "finance.investments": {
        "fund": ("reserve", "operating_below_rule", "operating_at_rule"),
        "setup_mode": ("off", "on"),
    },
    "finance.controls": {
        "rule.checks.two_signatures_cents": ("unset", "set"),
        "rule.assessment.max_increase_bp": ("unset", "set"),
    },
    "finance.options": {
        "feature.overdue_interest": ("off", "on"),
        "feature.cashflow_forecast": ("off", "on"),
        "feature.capital_projects": ("off", "on"),
        "feature.insurance_claims": ("off", "on"),
        "rule.capital.second_approval_cents": ("below", "at_or_above"),
    },
    "finance.anomalies": {"feature.anomaly_checks": ("on", "off")},
}
_VARIANT_COVERED: set[tuple[str, str, str]] = set()


def variant(function: str, setting: str, *states: str):
    """Record that the decorated scenario walks ``setting`` in ``states``."""

    def mark(fn):
        for state in states:
            _VARIANT_COVERED.add((function, setting, state))
        return fn

    return mark


# --- Shared helpers ---------------------------------------------------------------------------


def _sys(reason="persona books"):
    from core.scoping import system_access

    return system_access(reason)


def _today():
    return timezone.localdate()


def _other_board(who):
    return next(b for b in BOARD if b != who)


def _flashes(response) -> list[str]:
    return [str(m) for m in get_messages(response.wsgi_request)]


def _assert_refused(response, who, code=403):
    """The exact refusal: a visitor is sent to sign in, a login without a
    second factor to enrollment, everyone else gets ``code``."""
    if who == "anonymous":
        assert response.status_code == 302, response.status_code
        assert response["Location"].startswith(reverse("account_login")), response["Location"]
    elif who == "unenrolled":
        assert response.status_code == 302, response.status_code
        # Only enrollment (or, once the invitation lapsed, its expiry page).
        # Only enrollment, its expiry page, or back to sign in: never the page.
        assert response["Location"].startswith(
            ("/accounts/2fa/", "/account/setup", reverse("account_login"))
        ), response["Location"]
    else:
        assert response.status_code == code, f"{who}: {response.status_code}"


def _count(model, **filters) -> int:
    with _sys():
        return model.objects.filter(**filters).count()


def _balance(lot):
    from ledger import services as ledger

    with _sys():
        return ledger.balance(lot.pk)


@pytest.fixture
def setup_mode_on(world):
    """Initial setup mode (D112): one board member with a fresh second factor
    completes two-person steps alone (never their own matters)."""
    from core import setup_mode

    assert setup_mode.start(reason="persona: fresh install") is not None
    assert setup_mode.on()


def _level(level):
    from core import security_level

    security_level.set_initial(level)  # trusted set-up, as the demo datasets do
    assert security_level.current() == level


# --- The books, set up for a scenario --------------------------------------------------


def _books_start():
    """The day before the books start: the first of the month five months back, less a day."""
    first = _today().replace(day=1)
    for _ in range(5):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return first - datetime.timedelta(days=1)


def _closed_key():
    """Two months ago: ended, inside the books, before the world's payments."""
    from ledger.books import periods

    return periods.month_key(_today().replace(day=1) - datetime.timedelta(days=40))


@pytest.fixture
def books(world):
    """Accounting set up with an operating and a reserve bank account, as the
    books' unit tests do (setup as SYSTEM; the bank-account page needs a
    file import first)."""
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


@pytest.fixture
def closed_month(books):
    """Two months ago closed as SYSTEM (setup: the automatic close does this
    on its day once the checks pass; the scenario is about what follows)."""
    from core.policy import SYSTEM
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    with _sys():
        return periods.close_period(
            kind=PeriodKind.MONTH, key=_closed_key(), summary={}, how="auto", actor=SYSTEM
        )


@pytest.fixture
def vendor_bits(world):
    from operations.models import ExpenseCategory, Vendor

    with _sys():
        vendor = Vendor.objects.create(name="Pond Pros (persona)", active=True)
        cat = ExpenseCategory.objects.create(code="5191", name="Pond care (persona)")
    return {"vendor": vendor, "cat": cat}


def _approved_invoice(world, vb, cents=20_000, number="PB-1", by="manager"):
    """An invoice entered by ``by`` and approved by the board (setup through
    the operations services; the invoice pages are the invoice area's walk)."""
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
    for b in (b for b in BOARD if b != by):
        inv.refresh_from_db()
        if inv.state == "approved":
            break
        ops.approve(inv, note="Persona", actor=world.user(b))
    inv.refresh_from_db()
    assert inv.state == "approved"
    return inv


# --- Every persona decided; every variant walked --------------------------------------------


def test_every_persona_is_decided_for_every_function():
    from regression.scenarios import matrix

    for function, d in DECISIONS.items():
        cells = set(d["allowed"]) | set(d["refused"]) | set(d["na"])
        assert cells == set(P.KEYS), (function, sorted(set(P.KEYS) - cells))
        assert not set(d["allowed"]) & set(d["na"]), function
        assert all(len(reason) > 10 for reason in d["na"].values()), function
        assert matrix.BY_KEY[function].who == P.KEYS, f"{function}: who must be every persona"


def test_every_declared_variant_state_has_a_scenario():
    declared = {
        (f, s, st) for f, settings in VARIANTS.items() for s, sts in settings.items() for st in sts
    }
    # The decorators ran at import; also read them from the source, so the
    # guard holds when it runs alone.
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "variant":
            args = [a.value for a in node.args if isinstance(a, ast.Constant)]
            found |= {(args[0], args[1], st) for st in args[2:]}
    assert found == _VARIANT_COVERED or found >= _VARIANT_COVERED
    assert sorted(declared - found) == [], "variant states without a scenario"


def _na_cells():
    return [
        pytest.param(r, id=f"{f}-{k}", marks=pytest.mark.scenario(f, persona=k))
        for f, d in DECISIONS.items()
        for k, r in d["na"].items()
    ]


@pytest.mark.parametrize("reason", _na_cells())
def test_not_applicable_cells_carry_their_reason(reason):
    pytest.skip(f"not applicable: {reason}")


# --- books.pages: every books page by role ------------------------------------------------

# page -> the personas that open it; everyone else is refused with 403.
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
    "tax_worksheet": B | {"auditor"},
    "audit_exports": B | {"auditor"},
    "finance_duties": B | {"auditor"},
    "books_start_from_history": B,
    "config_export": B | {"sysadmin"},
}


@pytest.mark.scenario("books.pages")
@pytest.mark.parametrize("who", sorted(DECISIONS["books.pages"]["allowed"]))
def test_staff_open_exactly_the_books_pages_their_role_reads(world, as_, who):
    client = as_(who)
    opened = {name for name in PAGES if client.get(reverse(name)).status_code == 200}
    refused = {name: client.get(reverse(name)).status_code for name in PAGES if name not in opened}
    assert opened == {n for n, allowed in PAGES.items() if who in allowed}, who
    assert set(refused.values()) <= {403}, f"{who}: {refused}"


@pytest.mark.scenario("books.pages")
@pytest.mark.parametrize("who", DECISIONS["books.pages"]["refused"])
def test_everyone_else_is_refused_every_books_page(world, as_, who):
    client = as_(who)
    for name in PAGES:
        _assert_refused(client.get(reverse(name)), who)


# --- books.close: closed months and reopening (D70) ------------------------------------------


@pytest.mark.scenario("books.close")
@variant("books.close", "period", "closed")
@pytest.mark.parametrize("who", ["treasurer", "manager"])
def test_a_check_dated_in_a_closed_month_is_refused_and_posts_nothing(
    world, as_, closed_month, effects, who
):
    from ledger import services as ledger
    from ledger.books import periods
    from ledger.models import LedgerEntry

    day, _end = periods.month_bounds(_closed_key())
    lot = world.lots["sole_owner"]
    before = _count(LedgerEntry, lot=lot)
    # The checks page enters through ledger.record_payment (setup-free).
    with pytest.raises(ledger.LedgerError, match="closed"):
        ledger.record_payment(
            lot=lot,
            amount_cents=1_000,
            received_on=day + datetime.timedelta(days=3),
            method="check",
            reference="PERSONA-CLOSED",
            actor=world.user(who),
        )
    assert _count(LedgerEntry, lot=lot) == before
    assert _balance(lot) == 0


@pytest.mark.scenario("books.close", persona="treasurer")
@variant("books.close", "period", "open")
def test_a_check_dated_in_an_open_month_posts_to_the_home(world, books, effects):
    from ledger import services as ledger

    lot = world.lots["sole_owner"]
    ledger.record_payment(
        lot=lot,
        amount_cents=1_000,
        received_on=_today(),
        method="check",
        reference="PERSONA-OPEN",
        actor=world.user("treasurer"),
    )
    assert _balance(lot) == -1_000


def _reopen_request(as_, close, who):
    return as_(who).post(
        reverse("books_action"),
        {
            "action": "reopen_request",
            "close": close.pk,
            "period": close.period,
            "reason": "Bank line coded to the wrong fund (persona)",
        },
    )


@pytest.mark.scenario("books.close")
@variant("books.close", "security_level", "high", "medium", "low")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_asks_to_reopen_and_only_another_board_member_reopens_at_every_level(
    world, as_, closed_month, effects, who, level
):
    from ledger.books import periods
    from ledger.books.models import PeriodReopenRequest

    _level(level)
    day, _end = periods.month_bounds(_closed_key())
    assert _reopen_request(as_, closed_month, who).status_code == 302
    req = PeriodReopenRequest.objects.get(close=closed_month)
    asked = effects.audit("books.reopen_requested")
    assert [e.actor_id for e in asked] == [world.user(who).pk]
    own = as_(who).post(reverse("books_action"), {"action": "reopen_approve", "request_id": req.pk})
    assert any("Another board member" in m for m in _flashes(own))
    assert periods.is_closed(day), "the asker reopened alone"
    second = _other_board(who)
    as_(second).post(reverse("books_action"), {"action": "reopen_approve", "request_id": req.pk})
    assert not periods.is_closed(day)
    approved = effects.audit("books.reopen_approved")
    assert [e.actor_id for e in approved] == [world.user(second).pk]
    assert approved[0].metadata == {"period": _closed_key(), "kind": "month"}


@pytest.mark.scenario("books.close")
@pytest.mark.parametrize("who", DECISIONS["books.close"]["refused"])
def test_off_the_board_a_reopen_request_is_refused_and_the_month_stays_closed(
    world, as_, closed_month, effects, who
):
    from ledger.books import periods
    from ledger.books.models import PeriodReopenRequest

    _assert_refused(_reopen_request(as_, closed_month, who), who)
    assert _count(PeriodReopenRequest) == 0
    assert periods.is_closed(periods.month_bounds(_closed_key())[0])
    assert effects.audit("books.reopen_requested") == []


# --- books.basis: the official reporting basis (D138) -----------------------------------


def _next_fy():
    from ledger.books import periods

    return periods.fiscal_year_of(_today()) + 1


def _propose_basis(as_, who, basis="modified_cash", year=None):
    return as_(who).post(
        reverse("books_basis"),
        {
            "action": "propose",
            "fiscal_year": year or _next_fy(),
            "basis": basis,
            "citation": "R-2026-20 (persona)",
        },
    )


@pytest.mark.scenario("books.basis")
@variant("books.basis", "security_level", "high", "medium", "low")
@variant("books.basis", "setup_mode", "off")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
@pytest.mark.parametrize("who", BOARD)
def test_a_basis_change_for_next_year_takes_a_second_board_member_at_every_level(
    world, as_, books, effects, who, level
):
    from core.my_items import items_for
    from ledger.books import basis
    from ledger.books.models import ReportingBasisChange

    _level(level)
    assert _propose_basis(as_, who).status_code == 302
    change = ReportingBasisChange.objects.get()
    assert (change.fiscal_year, change.basis, change.proposed_by_id) == (
        _next_fy(),
        "modified_cash",
        world.user(who).pk,
    )
    second = _other_board(who)
    assert any("basis" in i.title.lower() for i in items_for(world.user(second)))
    own = as_(who).post(reverse("books_basis"), {"action": "agree", "change": change.pk})
    assert any("different board member" in m for m in _flashes(own))
    assert basis.official_basis(_next_fy()) == basis.ACCRUAL
    as_(second).post(reverse("books_basis"), {"action": "agree", "change": change.pk})
    assert basis.official_basis(_next_fy()) == basis.MODIFIED_CASH
    done = effects.audit("books.basis_changed")
    assert [e.actor_id for e in done] == [world.user(second).pk]
    assert done[0].metadata["how"] == "agreed"


@pytest.mark.scenario("books.basis", persona="president")
@variant("books.basis", "setup_mode", "on")
def test_in_setup_mode_one_board_member_with_a_fresh_factor_changes_the_basis_alone(
    world, as_, books, setup_mode_on, effects
):
    from core.models import SoloApproval
    from ledger.books import basis

    assert _propose_basis(as_, "president").status_code == 302
    assert basis.official_basis(_next_fy()) == basis.MODIFIED_CASH
    assert effects.audit("books.basis_changed")[0].metadata["how"] == "alone"
    assert _count(SoloApproval, action="books.basis_change") == 1


@pytest.mark.scenario("books.basis", persona="treasurer")
def test_the_basis_of_the_year_under_way_never_changes(world, as_, books, effects):
    from ledger.books.models import ReportingBasisChange

    response = _propose_basis(as_, "treasurer", year=_next_fy() - 1)
    assert any("under way" in m for m in _flashes(response))
    assert _count(ReportingBasisChange) == 0
    assert effects.audit("books.basis_change_proposed") == []


@pytest.mark.scenario("books.basis")
@pytest.mark.parametrize("who", DECISIONS["books.basis"]["refused"])
def test_off_the_board_a_basis_change_is_refused_and_nothing_is_proposed(
    world, as_, books, effects, who
):
    from ledger.books.models import ReportingBasisChange

    _assert_refused(_propose_basis(as_, who), who)
    assert _count(ReportingBasisChange) == 0
    assert effects.audit("books.basis_change_proposed") == []


@pytest.mark.scenario("books.basis")
@variant("books.basis", "official_basis", "accrual", "modified_cash")
@pytest.mark.parametrize("official", ["accrual", "modified_cash"])
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_the_statements_label_the_official_basis_and_the_other_as_supplementary(
    world, as_, books, who, official
):
    """A closed fiscal year keeps the basis it closed on: the year before
    the one under way is closed as modified cash for the other state."""
    from core.policy import SYSTEM
    from ledger.books import basis, periods
    from ledger.books.models import PeriodKind

    year = periods.fiscal_year_of(_today())
    if official == "modified_cash":
        # Setup as SYSTEM: the year closed while the community reported on
        # modified cash (the default before D138 for closed years).
        with _sys():
            periods.close_period(
                kind=PeriodKind.YEAR,
                key=periods.year_key(year - 1),
                summary={},
                how="auto",
                actor=SYSTEM,
            )
        year -= 1
    assert basis.official_basis(year) == official
    other = "accrual" if official == "modified_cash" else "modified_cash"
    page = as_(who).get(reverse("financial_statements"), {"year": year, "basis": other})
    text = page.content.decode()
    assert page.status_code == 200
    assert "Supplementary" in text
    page = as_(who).get(reverse("financial_statements"), {"year": year, "basis": official})
    assert "(official)" in page.content.decode()


# --- books.accrual: approved invoices are expenses; voiding (D138) ------------------------


def _void(as_, who, inv, note="Duplicate of PB-0 (persona)"):
    return as_(who).post(reverse("invoice_action", args=[inv.pk, "void_approved"]), {"note": note})


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_voids_an_approved_invoice_by_a_reversing_accrual_and_the_board_is_told(
    world, as_, books, vendor_bits, effects, who
):
    from core.append_only import AppendOnlyError
    from ledger.books.models import AccrualKind, InvoiceAccrual

    inv = _approved_invoice(world, vendor_bits, 20_000)
    with _sys():
        row = InvoiceAccrual.objects.get(invoice=inv, kind=AccrualKind.APPROVED)
    assert (row.fund, row.expense_account) == ("operating", "5191 Pond care (persona)")
    effects.mark()
    assert _void(as_, who, inv).status_code == 302
    inv.refresh_from_db()
    assert inv.state != "approved"
    with _sys():
        rev = InvoiceAccrual.objects.get(invoice=inv, kind=AccrualKind.REVERSED)
    assert rev.reverses_id == row.pk and rev.posted_on == _today()
    reversed_ = effects.audit("books.invoice_accrual_reversed")
    assert len(reversed_) == 1
    voided = [m for m in effects.emails if "voided" in m.subject.lower()]
    assert {m.to[0] for m in voided} == {world[b].email for b in BOARD}
    body = voided[0].body
    assert "PB-1" in body and "$200.00" in body and "Duplicate of PB-0" in body
    with pytest.raises(AppendOnlyError), _sys():
        row.save()


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", ["treasurer", "secretary"])
def test_the_board_member_who_entered_an_invoice_never_voids_it_and_the_refusal_is_audited(
    world, as_, books, vendor_bits, effects, who
):
    from ledger.books.models import AccrualKind, InvoiceAccrual

    inv = _approved_invoice(world, vendor_bits, 20_000, number=f"PB-{who}", by=who)
    effects.mark()
    response = _void(as_, who, inv, note="Mine")
    assert any("entered this invoice" in m for m in _flashes(response))
    inv.refresh_from_db()
    assert inv.state == "approved"
    assert _count(InvoiceAccrual, invoice=inv, kind=AccrualKind.REVERSED) == 0
    refused = effects.audit("policy.own_matter_refused")
    assert refused and refused[-1].metadata.get("action") == "void_approved"
    assert effects.emails == []


@pytest.mark.scenario("books.accrual")
@pytest.mark.parametrize("who", DECISIONS["books.accrual"]["refused"])
def test_off_the_board_voiding_an_approved_invoice_is_refused_and_nothing_changes(
    world, as_, books, vendor_bits, effects, who
):
    from ledger.books.models import AccrualKind, InvoiceAccrual

    inv = _approved_invoice(world, vendor_bits, 20_000, number="PB-R")
    effects.mark()
    response = _void(as_, who, inv)
    _assert_refused(response, who, code=_INVOICE_REFUSAL.get(who, 403))
    inv.refresh_from_db()
    assert inv.state == "approved"
    assert _count(InvoiceAccrual, invoice=inv, kind=AccrualKind.REVERSED) == 0
    assert effects.emails == []


# The manager enters invoices (so reaches the invoice) but never voids an
# approved one: 403; anyone else is filled in from the first run below.
_INVOICE_REFUSAL: dict[str, int] = {}


@pytest.mark.scenario("books.accrual", persona="treasurer")
@variant("books.accrual", "statement_basis", "accrual", "modified_cash")
def test_an_approved_unpaid_invoice_is_an_expense_on_the_accrual_basis_only(
    world, books, vendor_bits
):
    from ledger.books import statements

    start = _today().replace(day=1) - datetime.timedelta(days=40)
    before = {
        b: statements.income_statement(start, _today(), basis=b)["expense_total"]
        for b in ("accrual", "modified_cash")
    }
    _approved_invoice(world, vendor_bits, 20_000, number="PB-ACC")
    after = {
        b: statements.income_statement(start, _today(), basis=b)["expense_total"]
        for b in ("accrual", "modified_cash")
    }
    assert after["accrual"] - before["accrual"] == 20_000
    assert after["modified_cash"] == before["modified_cash"], "unpaid: not an expense on cash"


# --- books.chart: the chart of accounts and the general ledger --------------------------


def _add_account(as_, who, number="5195"):
    return as_(who).post(
        reverse("chart_of_accounts"),
        {"action": "add", "number": number, "name": "Fountain (persona)", "kind": "expense"},
    )


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_adds_an_account_with_its_own_number(world, as_, books, effects, who):
    from ledger.models import ChartAccount

    assert _add_account(as_, who).status_code == 302
    with _sys():
        acc = ChartAccount.objects.get(number="5195")
    assert (acc.name, acc.kind, acc.active) == ("Fountain (persona)", "expense", True)
    added = effects.audit("chart.account_added")
    assert [e.actor_id for e in added] == [world.user(who).pk]


@pytest.mark.scenario("books.chart", persona="secretary")
def test_no_two_accounts_ever_share_a_number(world, as_, books, effects):
    from ledger.models import ChartAccount

    _add_account(as_, "secretary")
    effects.mark()
    response = _add_account(as_, "secretary")
    assert any("already" in m for m in _flashes(response))
    assert _count(ChartAccount, number="5195") == 1
    assert effects.audit("chart.account_added") == []


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", DECISIONS["books.chart"]["refused"])
def test_off_the_board_changing_the_chart_is_refused_and_no_account_is_made(
    world, as_, books, effects, who
):
    from ledger.models import ChartAccount

    _assert_refused(_add_account(as_, who, number="5196"), who)
    assert _count(ChartAccount, number="5196") == 0
    assert effects.audit("chart.account_added") == []


@pytest.mark.scenario("books.chart")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_the_general_ledger_csv_downloads_for_readers_of_the_books_and_is_audited(
    world, as_, books, effects, who
):
    response = as_(who).get(reverse("general_ledger_csv"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    body = b"".join(response.streaming_content) if response.streaming else response.content
    assert body.decode().lstrip("﻿").startswith("Account number,Account,Date")
    exported = effects.audit("books.general_ledger_exported")
    assert [e.actor_id for e in exported] == [world.user(who).pk]


# --- books.config_export: the books travel only for who may view them ----------------------

PASSPHRASE = "maple willow harbor lantern quiet persona"  # nosec B105 - test-only passphrase


def _export(as_, who):
    return as_(who).post(reverse("config_export"), {"passphrase": PASSPHRASE, "again": PASSPHRASE})


@pytest.mark.scenario("books.config_export")
@pytest.mark.parametrize("who", sorted(DECISIONS["books.config_export"]["allowed"]))
def test_an_export_carries_the_books_only_for_a_board_member_and_the_board_is_told(
    world, as_, books, effects, who
):
    from community import config_transfer as ct

    response = _export(as_, who)
    assert response.status_code == 200, response.status_code
    assert "attachment" in response["Content-Disposition"]
    _header, payload = ct.open_file(response.content, PASSPHRASE)
    event = effects.audit("config.exported")
    assert [e.actor_id for e in event] == [world.user(who).pk]
    if who == "sysadmin":
        assert payload.get("books") is None
        assert event[0].metadata["books"] is False
    else:
        accounts = payload["books"]["bank_accounts"]
        assert {a["name"] for a in accounts} >= {"Operating (persona)", "Reserve (persona)"}
        for account in accounts:
            assert set(account) == {
                "name",
                "institution",
                "last_four",
                "fund",
                "account",
                "primary",
            }
        assert "0101" in {a["last_four"] for a in accounts}
        assert event[0].metadata["books"] is True
    told = [m for m in effects.emails if "configuration was exported" in m.subject]
    assert told and {a for m in told for a in (*m.to, *m.bcc)} >= {world[b].email for b in BOARD}


@pytest.mark.scenario("books.config_export", persona="president")
def test_an_export_without_a_fresh_second_factor_is_sent_to_confirm_first(
    world, as_, books, effects
):
    import time

    client = as_("president")
    session = client.session
    methods = session.get("account_authentication_methods", [])
    for m in methods:
        m["at"] = time.time() - 24 * 3600  # signed in yesterday
    session["account_authentication_methods"] = methods
    session.save()
    response = _export(as_, "president")
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert effects.audit("config.exported") == []


@pytest.mark.scenario("books.config_export")
@pytest.mark.parametrize("who", DECISIONS["books.config_export"]["refused"])
def test_nobody_else_exports_the_configuration_and_nothing_is_sent(world, as_, books, effects, who):
    _assert_refused(_export(as_, who), who)
    assert effects.audit("config.exported") == []
    assert [m for m in effects.emails if "configuration" in m.subject] == []


# --- books.journal: adjusting entries --------------------------------------------------------


def _journal_form(entry_on, debit="250.00", credit="250.00"):
    from ledger.books import funds

    return {
        "rows": "2",
        "entry_on": entry_on.isoformat(),
        "reason": "Insurance paid ahead (persona)",
        "basis": "both",
        "account_0": funds.PREPAID_ACCOUNT,
        "fund_0": "operating",
        "debit_0": debit,
        "memo_0": "Paid ahead",
        "account_1": "6950 Adjustments",
        "fund_1": "operating",
        "credit_1": credit,
    }


def _enter(as_, who, day=None, **amounts):
    return as_(who).post(
        reverse("journal_entries"),
        _journal_form(day or _today() - datetime.timedelta(days=1), **amounts),
    )


@pytest.mark.scenario("books.journal")
@variant("books.journal", "setup_mode", "off")
@variant("books.journal", "security_level", "high", "medium", "low")
@variant("books.journal", "period", "open")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
@pytest.mark.parametrize("who", sorted(DECISIONS["books.journal"]["allowed"]))
def test_an_entry_waits_and_only_another_board_member_approves_it_at_every_level(
    world, as_, books, effects, who, level
):
    from core.my_items import items_for
    from ledger.books import adjustments, journal
    from ledger.models_adjustments import JournalEntry

    _level(level)
    response = _enter(as_, who)
    assert response.status_code == 302
    entry = JournalEntry.objects.get()
    assert response["Location"] == reverse("journal_entry", args=[entry.pk])
    assert adjustments.status(entry) == "waiting"
    entered = effects.audit("books.journal_entered")
    assert [e.actor_id for e in entered] == [world.user(who).pk]
    assert entered[0].metadata["total_cents"] == 25_000
    assert "Paid ahead" not in str(entered[0].metadata)
    approver = _other_board(who) if who in B else "treasurer"
    assert any("journal entry" in i.title for i in items_for(world.user(approver)))
    assert not any("journal entry" in i.title for i in items_for(world.user(who)))
    if who in B:
        own = as_(who).post(reverse("journal_entry", args=[entry.pk]), {"action": "approve"})
        assert any("different board member" in m for m in _flashes(own))
        assert adjustments.status(JournalEntry.objects.get(pk=entry.pk)) == "waiting"
    as_(approver).post(reverse("journal_entry", args=[entry.pk]), {"action": "approve"})
    assert adjustments.status(JournalEntry.objects.get(pk=entry.pk)) == "approved"
    decided = effects.audit("books.journal_decided")
    assert [e.actor_id for e in decided] == [world.user(approver).pk]
    balances = journal.balances_as_of(_today(), "accrual").net
    from ledger.books import funds

    assert balances[("operating", funds.PREPAID_ACCOUNT)] == 25_000


@pytest.mark.scenario("books.journal", persona="manager")
def test_the_manager_never_approves_a_journal_entry(world, as_, books, effects):
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalEntry

    _enter(as_, "president")
    entry = JournalEntry.objects.get()
    response = as_("manager").post(reverse("journal_entry", args=[entry.pk]), {"action": "approve"})
    # The entry page answers a refused decision on the page (a 403 would lose the entry).
    assert response.status_code in (302, 403)
    assert adjustments.status(JournalEntry.objects.get(pk=entry.pk)) == "waiting"
    assert effects.audit("books.journal_decided") == []


@pytest.mark.scenario("books.journal", persona="secretary")
@variant("books.journal", "setup_mode", "on")
def test_in_setup_mode_a_board_member_with_a_fresh_factor_posts_an_entry_alone(
    world, as_, books, setup_mode_on, effects
):
    from core.models import SoloApproval
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalEntry

    assert _enter(as_, "secretary").status_code == 302
    entry = JournalEntry.objects.get()
    assert adjustments.status(entry) == "approved"
    assert entry.decision.alone is True
    assert _count(SoloApproval, action="books.journal_approve") == 1


@pytest.mark.scenario("books.journal", persona="manager")
@variant("books.journal", "setup_mode", "on")
def test_in_setup_mode_the_managers_entry_still_waits_for_a_board_member(
    world, as_, books, setup_mode_on
):
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalEntry

    _enter(as_, "manager")
    assert adjustments.status(JournalEntry.objects.get()) == "waiting"


@pytest.mark.scenario("books.journal", persona="treasurer")
@variant("books.journal", "period", "closed")
def test_an_entry_dated_in_a_closed_month_is_refused_and_nothing_is_saved(
    world, as_, closed_month, effects
):
    from ledger.books import periods
    from ledger.models_adjustments import JournalEntry

    day, _end = periods.month_bounds(_closed_key())
    response = _enter(as_, "treasurer", day=day + datetime.timedelta(days=5))
    assert response.status_code == 400
    assert any("closed" in m for m in _flashes(response))
    assert _count(JournalEntry) == 0
    assert effects.audit("books.journal_entered") == []


@pytest.mark.scenario("books.journal", persona="treasurer")
def test_an_unbalanced_entry_comes_back_with_what_was_typed(world, as_, books):
    from ledger.models_adjustments import JournalEntry

    response = _enter(as_, "treasurer", debit="100.00", credit="99.00")
    assert response.status_code == 400
    assert any("balance" in m for m in _flashes(response))
    assert 'value="100.00"' in response.content.decode()
    assert _count(JournalEntry) == 0


@pytest.mark.scenario("books.journal", persona="secretary")
def test_an_approved_entry_is_corrected_by_a_reversing_entry_never_an_edit(
    world, as_, books, effects
):
    from core.append_only import AppendOnlyError
    from ledger.models_adjustments import JournalEntry

    _enter(as_, "secretary")
    entry = JournalEntry.objects.get()
    as_("president").post(reverse("journal_entry", args=[entry.pk]), {"action": "approve"})
    with pytest.raises(AppendOnlyError), _sys():
        entry.save()
    as_("secretary").post(
        reverse("journal_entry", args=[entry.pk]),
        {"action": "reverse", "entry_on": _today().isoformat(), "reason": "Posted in error"},
    )
    rev = JournalEntry.objects.exclude(pk=entry.pk).get()
    assert rev.reverses_id == entry.pk
    assert effects.audit("books.journal_entered")[-1].metadata["reverses_id"] == entry.pk


@pytest.mark.scenario("books.journal")
@pytest.mark.parametrize("who", DECISIONS["books.journal"]["refused"])
def test_entering_a_journal_entry_is_refused_to_everyone_else_and_nothing_is_saved(
    world, as_, books, effects, who
):
    from ledger.models_adjustments import JournalEntry

    _assert_refused(_enter(as_, who), who)
    assert _count(JournalEntry) == 0
    assert effects.audit("books.journal_entered") == []


# --- books.chargeback ----------------------------------------------------------------------


def _propose_chargeback(as_, who, lot):
    return as_(who).post(
        reverse("lot_chargeback", args=[lot.pk]),
        {
            "amount": "125.00",
            "description": "Repair of the entrance sign (persona)",
            "citation_kind": "declaration",
            "citation": "Decl. 7.3 (damage to common elements)",
        },
    )


def _chargeback_notices(effects):
    return [m for m in effects.emails if "A charge on your account" in m.subject]


@pytest.mark.scenario("books.chargeback")
@variant("books.chargeback", "setup_mode", "off")
@pytest.mark.parametrize("who", BOARD)
def test_a_charge_back_is_posted_once_another_board_member_approves_and_the_home_is_told(
    world, as_, books, effects, who
):
    from ledger.models import LedgerEntry
    from ledger.models_adjustments import ChargeBack

    lot = world.lots["joint"]
    before = _balance(lot)
    response = _propose_chargeback(as_, who, lot)
    with _sys():
        cb = ChargeBack.objects.get()
    assert response["Location"] == reverse("chargeback_detail", args=[cb.pk])
    proposed = effects.audit("chargeback.proposed")
    assert proposed[0].metadata == {
        "chargeback_id": cb.pk,
        "lot_id": lot.pk,
        "amount_cents": 12_500,
    }
    assert _balance(lot) == before, "posted before approval"
    own = as_(who).post(reverse("chargeback_detail", args=[cb.pk]), {"action": "approve"})
    assert any("different board member" in m for m in _flashes(own))
    effects.mark()
    second = _other_board(who)
    as_(second).post(reverse("chargeback_detail", args=[cb.pk]), {"action": "approve"})
    assert _balance(lot) == before + 12_500
    with _sys():
        entry = LedgerEntry.objects.filter(lot=lot).latest("id")
    assert entry.description.startswith("Charge-back:") and "Decl. 7.3" in entry.description
    decided = effects.audit("chargeback.decided")
    assert decided[0].actor_id == world.user(second).pk
    notices = _chargeback_notices(effects)
    told = {a for m in notices for a in (*m.to, *m.cc, *m.bcc)}
    assert told == {world[k].email for k in ("joint_a", "joint_b", "authorized")}, told
    body = notices[0].body
    assert "$125.00" in body and "Decl. 7.3" in body and "about=billing" in body


@pytest.mark.scenario("books.chargeback", persona="treasurer")
@variant("books.chargeback", "setup_mode", "on")
def test_in_setup_mode_a_board_member_charges_back_alone_with_a_fresh_factor(
    world, as_, books, setup_mode_on, effects
):
    from core.models import SoloApproval

    lot = world.lots["sole_owner"]
    before = _balance(lot)
    _propose_chargeback(as_, "treasurer", lot)
    assert _balance(lot) == before + 12_500
    assert _count(SoloApproval, action="chargeback.approve") == 1
    told = {a for m in _chargeback_notices(effects) for a in m.to}
    assert told == {world["sole_owner"].email}, "a tenant is never sent the charge"


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_never_charges_back_to_their_own_home_and_the_refusal_is_audited(
    world, as_, books, effects, who
):
    from ledger.models_adjustments import ChargeBack

    response = _propose_chargeback(as_, who, world.lots[who])
    assert response.status_code == 400
    assert any("own home" in m for m in _flashes(response))
    assert _count(ChargeBack) == 0
    assert effects.audit("policy.own_matter_refused")
    assert _chargeback_notices(effects) == []


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", DECISIONS["books.chargeback"]["refused"])
def test_proposing_a_charge_back_is_refused_to_everyone_else_and_nothing_is_charged(
    world, as_, books, effects, who
):
    from ledger.models_adjustments import ChargeBack

    lot = world.lots["joint"]
    before = _balance(lot)
    _assert_refused(_propose_chargeback(as_, who, lot), who)
    assert _count(ChargeBack) == 0
    assert _balance(lot) == before
    assert _chargeback_notices(effects) == []


@pytest.mark.scenario("books.chargeback")
@pytest.mark.parametrize("who", ["joint_a", "joint_b", "authorized", "view_only", "sole_owner"])
def test_an_approved_charge_back_shows_on_its_own_homes_account_only(world, as_, books, who):
    from ledger.models_adjustments import ChargeBack

    _propose_chargeback(as_, "president", world.lots["joint"])
    with _sys():
        cb = ChargeBack.objects.get()
    as_("treasurer").post(reverse("chargeback_detail", args=[cb.pk]), {"action": "approve"})
    text = as_(who).get(reverse("my_account")).content.decode()
    assert ("Decl. 7.3" in text) is (who in ("joint_a", "joint_b", "authorized", "view_only")), who
    _assert_refused(as_(who).get(reverse("chargeback_detail", args=[cb.pk])), who)


# --- books.writeoff and books.payables -----------------------------------------------------------


def _open_charges(world, lot_name="arrears_owner"):
    from ledger.models import LedgerEntry

    with _sys():
        return list(
            LedgerEntry.objects.filter(lot=world.lots[lot_name], amount_cents__gt=0)
            .exclude(kind="payment")
            .values_list("pk", flat=True)
        )


def _propose_writeoff(as_, world, who, lien="none", lot_name="arrears_owner"):
    return as_(who).post(
        reverse("writeoff_new", args=[world.lots[lot_name].pk]),
        {
            "charge": _open_charges(world, lot_name),
            "reason": "bankruptcy",
            "citation": "Collection policy 6 (persona)",
            "lien": lien,
            "note": "",
        },
    )


@pytest.mark.scenario("books.writeoff")
@variant("books.writeoff", "lien", "none")
@pytest.mark.parametrize("who", sorted(DECISIONS["books.writeoff"]["allowed"]))
def test_a_write_off_is_approved_by_another_board_member_and_the_case_closes(
    world, as_, books, effects, who
):
    from ledger.models import CollectionCase
    from ledger.models_writeoff import WriteOff

    lot = world.lots["arrears_owner"]
    owed = _balance(lot)
    assert owed == 3 * M + 2_500
    response = _propose_writeoff(as_, world, who)
    with _sys():
        wo = WriteOff.objects.get()
    assert response["Location"] == reverse("writeoff_detail", args=[wo.pk])
    assert _balance(lot) == owed, "written off before approval"
    approver = _other_board(who) if who in B else "treasurer"
    if who in B:
        own = as_(who).post(reverse("writeoff_action", args=[wo.pk, "approve"]))
        assert any("another board member" in m for m in _flashes(own))
    as_(approver).post(reverse("writeoff_action", args=[wo.pk, "approve"]))
    assert _balance(lot) == 0
    with _sys():
        assert CollectionCase.objects.get(lot=lot).state == "closed"
    approved = effects.audit("writeoff.approved")
    assert [e.actor_id for e in approved] == [world.user(approver).pk]
    assert approved[0].metadata.get("case_closed") is True


@pytest.mark.scenario("books.writeoff", persona="president")
@variant("books.writeoff", "lien", "kept")
def test_a_write_off_that_keeps_the_lien_keeps_it_until_the_debt_is_recovered(world, as_, books):
    from ledger import writeoffs
    from ledger.models_writeoff import WriteOff

    _propose_writeoff(as_, world, "president", lien="kept")
    with _sys():
        wo = WriteOff.objects.get()
    as_("treasurer").post(reverse("writeoff_action", args=[wo.pk, "approve"]))
    assert wo.lien == "kept"
    assert writeoffs.unrecovered_cents(wo) == 3 * M + 2_500


@pytest.mark.scenario("books.writeoff", persona="manager")
def test_the_manager_proposes_but_never_approves_a_write_off(world, as_, books, effects):
    from ledger.models_writeoff import WriteOff

    lot = world.lots["arrears_owner"]
    _propose_writeoff(as_, world, "president")
    with _sys():
        wo = WriteOff.objects.get()
    response = as_("manager").post(reverse("writeoff_action", args=[wo.pk, "approve"]))
    assert response.status_code == 403
    assert _balance(lot) == 3 * M + 2_500
    assert effects.audit("writeoff.approved") == []


@pytest.mark.scenario("books.writeoff")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_member_never_writes_off_their_own_home(world, as_, books, effects, who):
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models_writeoff import WriteOff

    # Setup as SYSTEM: an unpaid fine on the board member's own home, the
    # one charge chosen, so the own-home rule is the only reason to refuse.
    fee = ledger.post_charge(
        lot=world.lots[who],
        kind="other_charge",
        amount_cents=12_000,
        description="Pond fine (persona)",
        actor=SYSTEM,
    )
    effects.mark()
    response = as_(who).post(
        reverse("writeoff_new", args=[world.lots[who].pk]),
        {"charge": [fee.pk], "reason": "small", "citation": "Persona", "lien": "none"},
    )
    assert response.status_code == 400
    assert _count(WriteOff) == 0
    refused = effects.audit("policy.own_matter_refused")
    assert [(e.actor_id, e.metadata.get("action")) for e in refused] == [
        (world.user(who).pk, "propose")
    ]
    assert _balance(world.lots[who]) == 12_000


@pytest.mark.scenario("books.writeoff")
@pytest.mark.parametrize("who", DECISIONS["books.writeoff"]["refused"])
def test_proposing_a_write_off_is_refused_to_everyone_else_and_the_debt_stays(
    world, as_, books, effects, who
):
    from ledger.models_writeoff import WriteOff

    _assert_refused(_propose_writeoff(as_, world, who), who)
    assert _count(WriteOff) == 0
    assert _balance(world.lots["arrears_owner"]) == 3 * M + 2_500
    assert effects.audit("writeoff.proposed") == []


@pytest.mark.scenario("books.payables")
@pytest.mark.parametrize("who", sorted(DECISIONS["books.payables"]["allowed"]))
def test_what_the_association_owes_and_the_vendor_statement_show_the_open_invoice(
    world, as_, books, vendor_bits, effects, who
):
    inv = _approved_invoice(world, vendor_bits, 30_000, number="PAY-1")
    page = as_(who).get(reverse("payables_aging")).content.decode()
    assert "What the association owes" in page
    assert "Pond Pros (persona)" in page and "1 invoice" in page and "$300.00" in page
    response = as_(who).get(reverse("vendor_statement_csv", args=[inv.vendor_id]))
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    assert response["Content-Disposition"].endswith(f'vendor-{inv.vendor_id}-statement.csv"')
    text = response.content.decode()
    assert "Balance owed" in text and "PAY-1" in text
    exported = effects.audit("payables.statement_exported")
    assert [e.actor_id for e in exported] == [world.user(who).pk]
    assert exported[0].metadata["vendor_id"] == inv.vendor_id


@pytest.mark.scenario("books.payables")
@pytest.mark.parametrize("who", DECISIONS["books.payables"]["refused"])
def test_nobody_else_sees_what_the_association_owes(world, as_, books, vendor_bits, effects, who):
    inv = _approved_invoice(world, vendor_bits, 30_000, number="PAY-2")
    for name, args in (
        ("payables_aging", []),
        ("vendor_statement", [inv.vendor_id]),
        ("vendor_statement_csv", [inv.vendor_id]),
    ):
        _assert_refused(as_(who).get(reverse(name, args=args)), who)
    assert effects.audit("payables.statement_exported") == []


# --- finance.reserves ---------------------------------------------------------------------------


def _component_form():
    return {
        "section": "component",
        "name": "Main road paving (persona)",
        "category": "roads",
        "quantity": "1,200 sq yd",
        "replacement_cost_cents": "180,000.00",
        "useful_life_years": "25",
        "remaining_life_years": "6",
        "notes": "Board note: get three paving bids",
        "active": "on",
    }


@pytest.mark.scenario("finance.reserves")
@variant("finance.reserves", "feature.reserves", "on")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_adds_a_component_and_records_the_plan_as_adopted(
    world, as_, books, effects, who
):
    from core.append_only import AppendOnlyError
    from ledger.models import ReserveComponent, ReserveStudySnapshot

    assert as_(who).post(reverse("reserve_plan"), _component_form()).status_code == 302
    with _sys():
        c = ReserveComponent.objects.get()
    assert (c.replacement_cost_cents, c.useful_life_years, c.remaining_life_years) == (
        18_000_000,
        25,
        6,
    )
    assert as_(who).post(reverse("reserve_adopt")).status_code == 302
    with _sys():
        snap = ReserveStudySnapshot.objects.get()
    assert snap.adopted_by_id == world.user(who).pk and snap.adopted_on == _today()
    assert [x["name"] for x in snap.components] == ["Main road paving (persona)"]
    assert all("notes" not in x for x in snap.components)
    assert effects.audit("reserves.component_saved")[0].actor_id == world.user(who).pk
    assert effects.audit("reserves.adopted")[0].metadata["components"] == 1
    with pytest.raises(AppendOnlyError), _sys():
        snap.save()


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", DECISIONS["finance.reserves"]["refused"])
def test_changing_the_reserve_plan_is_refused_to_everyone_else_and_nothing_is_saved(
    world, as_, books, effects, who
):
    from ledger.models import ReserveComponent, ReserveStudySnapshot

    _assert_refused(as_(who).post(reverse("reserve_plan"), _component_form()), who)
    _assert_refused(as_(who).post(reverse("reserve_adopt")), who)
    assert _count(ReserveComponent) == 0 and _count(ReserveStudySnapshot) == 0
    assert effects.audit("reserves.component_saved") == []


@pytest.mark.scenario("finance.reserves")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "phone_only"])
def test_owners_see_the_adopted_plan_without_the_boards_notes(world, as_, books, who):
    as_("treasurer").post(reverse("reserve_plan"), _component_form())
    as_("treasurer").post(reverse("reserve_adopt"))
    text = as_(who).get(reverse("owner_budget")).content.decode()
    assert "Main road paving (persona)" in text
    assert "three paving bids" not in text


@pytest.mark.scenario("finance.reserves", persona="president")
@variant("finance.reserves", "feature.reserves", "off")
def test_with_reserves_switched_off_every_reserve_page_is_404(world, as_, books):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("reserves", False, actor=SYSTEM)
    for name in ("reserve_plan", "reserve_export"):
        assert as_("president").get(reverse(name)).status_code == 404, name
    assert as_("president").post(reverse("reserve_plan"), _component_form()).status_code == 404


# --- finance.investments ------------------------------------------------------------------------


def _buy(as_, books, who, fund="reserve", principal="50,000.00"):
    return as_(who).post(
        reverse("investments"),
        {
            "kind": "cd",
            "institution": "Example Bank",
            "last_four": "1234",
            "fund": fund,
            "principal": principal,
            "rate": "4.25",
            "purchased_on": (_today() - datetime.timedelta(days=1)).isoformat(),
            "matures_on": (_today() + datetime.timedelta(days=300)).isoformat(),
            "interest_paid": "maturity",
            "connection": books["rs" if fund == "reserve" else "op"].pk,
        },
    )


@pytest.mark.scenario("finance.investments")
@variant("finance.investments", "fund", "reserve")
@variant("finance.investments", "setup_mode", "off")
@pytest.mark.parametrize("who", BOARD)
def test_buying_with_reserve_money_waits_for_a_second_board_member_and_posts_nothing_until_then(
    world, as_, books, effects, who
):
    from core.my_items import items_for
    from ledger import investments as inv
    from ledger.models_investments import Investment, InvestmentEvent

    assert _buy(as_, books, who).status_code == 302
    holding = Investment.objects.get()
    assert (holding.principal_cents, holding.fund, holding.last_four) == (
        5_000_000,
        "reserve",
        "1234",
    )
    assert inv.status(holding) == inv.AWAITING
    assert _count(InvestmentEvent) == 0, "posted before approval"
    second = _other_board(who)
    assert any("Approve or decline buying" in i.title for i in items_for(world.user(second)))
    own = as_(who).post(reverse("investment_detail", args=[holding.pk]), {"action": "approve"})
    assert any("Another board member" in m for m in _flashes(own))
    as_(second).post(reverse("investment_detail", args=[holding.pk]), {"action": "approve"})
    assert inv.status(holding) == inv.ACTIVE
    assert inv.totals()["reserve"] == 5_000_000
    recorded = effects.audit("investments.purchase_recorded")[0]
    assert "Example Bank" not in str(recorded.metadata) and "1234" not in str(recorded.metadata)
    assert effects.audit("investments.purchase_approved")[0].actor_id == world.user(second).pk


def _second_rule(cents):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="disbursement.second_approval_cents",
        value=str(cents),
        citation="Board policy 3 (persona)",
        actor=SYSTEM,
    )


@pytest.mark.scenario("finance.investments", persona="treasurer")
@variant("finance.investments", "fund", "operating_below_rule")
def test_operating_money_below_the_second_approval_amount_posts_at_once(world, as_, books):
    from ledger import investments as inv
    from ledger.models_investments import Investment

    _second_rule(1_000_000)
    _buy(as_, books, "treasurer", fund="operating", principal="5,000.00")
    assert inv.status(Investment.objects.get()) == inv.ACTIVE


@pytest.mark.scenario("finance.investments", persona="treasurer")
@variant("finance.investments", "fund", "operating_at_rule")
def test_operating_money_at_the_second_approval_amount_waits_for_a_second_board_member(
    world, as_, books
):
    from ledger import investments as inv
    from ledger.models_investments import Investment

    _second_rule(500_000)
    _buy(as_, books, "treasurer", fund="operating", principal="5,000.00")
    assert inv.status(Investment.objects.get()) == inv.AWAITING


@pytest.mark.scenario("finance.investments", persona="secretary")
@variant("finance.investments", "setup_mode", "on")
def test_in_setup_mode_the_board_member_who_recorded_a_reserve_purchase_approves_it_alone(
    world, as_, books, setup_mode_on
):
    from core.models import SoloApproval
    from ledger import investments as inv
    from ledger.models_investments import Investment

    _buy(as_, books, "secretary")
    holding = Investment.objects.get()
    assert inv.status(holding) == inv.AWAITING
    as_("secretary").post(reverse("investment_detail", args=[holding.pk]), {"action": "approve"})
    assert inv.status(Investment.objects.get(pk=holding.pk)) == inv.ACTIVE
    assert _count(SoloApproval, action="investments.approve") == 1


@pytest.mark.scenario("finance.investments", persona="treasurer")
def test_more_than_the_last_four_digits_of_an_account_is_refused(world, as_, books):
    from ledger.models_investments import Investment

    response = as_("treasurer").post(
        reverse("investments"),
        {
            "kind": "cd",
            "institution": "Example Bank",
            "last_four": "12345",
            "fund": "reserve",
            "principal": "1,000.00",
            "rate": "4",
            "purchased_on": _today().isoformat(),
            "matures_on": (_today() + datetime.timedelta(days=90)).isoformat(),
            "interest_paid": "maturity",
        },
    )
    assert _flashes(response)
    assert _count(Investment) == 0


@pytest.mark.scenario("finance.investments")
@pytest.mark.parametrize("who", DECISIONS["finance.investments"]["refused"])
def test_buying_an_investment_is_refused_to_everyone_else_and_nothing_is_recorded(
    world, as_, books, effects, who
):
    from ledger.models_investments import Investment

    _assert_refused(_buy(as_, books, who), who)
    assert _count(Investment) == 0
    assert effects.audit("investments.purchase_recorded") == []


# --- finance.controls: bank signers, two signatures, duties, the increase cap ----------------


def _add_signer(as_, books, who, person, ref="R-2026-21 (persona)"):
    return as_(who).post(
        reverse("bank_signers"),
        {
            "connection": books["op"].pk,
            "action": "add",
            "person": person.pk,
            "on": _today().isoformat(),
            "resolution_ref": ref,
        },
    )


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_records_a_bank_signer_under_a_resolution(world, as_, books, effects, who):
    from ledger import signers

    assert _add_signer(as_, books, who, world["treasurer"].person).status_code == 302
    current = signers.current()[books["op"].pk]
    assert [(s.person_id, s.on_board) for s in current] == [(world["treasurer"].person.pk, True)]
    assert signers.capacity_of(world["treasurer"].person.pk) == "Treasurer"
    added = effects.audit("signers.added")
    assert [e.actor_id for e in added] == [world.user(who).pk]
    assert set(added[0].metadata) <= {"connection_id", "person_id", "event_id", "on"}


@pytest.mark.scenario("finance.controls", persona="president")
def test_a_signer_without_a_board_seat_or_a_resolution_is_refused(world, as_, books):
    from ledger.models_controls import BankSignerEvent

    response = _add_signer(as_, books, "president", world["sole_owner"].person)
    assert response.status_code == 400 and "board seat" in response.content.decode()
    response = _add_signer(as_, books, "president", world["treasurer"].person, ref="")
    assert response.status_code == 400 and "resolution" in response.content.decode()
    assert _count(BankSignerEvent) == 0


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", DECISIONS["finance.controls"]["refused"])
def test_recording_a_bank_signer_is_refused_to_everyone_else(world, as_, books, effects, who):
    from ledger.models_controls import BankSignerEvent

    _assert_refused(_add_signer(as_, books, who, world["treasurer"].person), who)
    assert _count(BankSignerEvent) == 0
    assert effects.audit("signers.added") == []


@pytest.mark.scenario("finance.controls")
@pytest.mark.parametrize("who", ["president", "auditor"])
def test_duties_and_controls_list_who_can_enter_approve_sign_and_reconcile(world, as_, books, who):
    text = as_(who).get(reverse("finance_duties")).content.decode()
    assert 'data-testid="duties-table"' in text
    assert "Treasurer [treasurer]" in text or "[treasurer]" in text


def _vendor_check_pdf(world, vendor_bits):
    from core.tests.pdftext import pdf_text
    from operations import vendor_checks as vc

    inv = _approved_invoice(world, vendor_bits, 30_000, number="CHK-1")
    # The checks page prints through vc.checks_pdf; it is called directly
    # here for the PDF's text (the page streams the same bytes).
    return pdf_text(vc.checks_pdf([inv.pk], on=_today(), actor=world.user("manager")))


@pytest.mark.scenario("finance.controls", persona="manager")
@variant("finance.controls", "rule.checks.two_signatures_cents", "set")
def test_a_check_at_the_two_signature_amount_prints_two_signatures_required(
    world, books, vendor_bits
):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="checks.two_signatures_cents", value="25000", citation="R-2026-07", actor=SYSTEM
    )
    assert "TWO SIGNATURES REQUIRED" in _vendor_check_pdf(world, vendor_bits)


@pytest.mark.scenario("finance.controls", persona="manager")
@variant("finance.controls", "rule.checks.two_signatures_cents", "unset")
def test_without_the_two_signature_rule_a_check_prints_without_the_warning(
    world, books, vendor_bits
):
    assert "TWO SIGNATURES REQUIRED" not in _vendor_check_pdf(world, vendor_bits)


@pytest.mark.scenario("finance.controls", persona="treasurer")
@variant("finance.controls", "rule.assessment.max_increase_bp", "set", "unset")
@pytest.mark.parametrize("cap", ["unset", "set"])
def test_the_yearly_increase_cap_applies_only_when_the_declaration_sets_one(world, cap):
    from community import services as community
    from core.policy import SYSTEM
    from ledger import dues_cap

    if cap == "set":
        community.set_rule(
            key="assessment.max_increase_bp", value="1000", citation="Decl. 8.4", actor=SYSTEM
        )
    over = dues_cap.check(M, M + 5_000)
    assert over.over is (cap == "set")
    if cap == "set":
        assert over.max_cents == M + 2_500
        assert not dues_cap.check(M, M + 2_500).over


# --- finance.options (D80-D85) -------------------------------------------------------------------

OPTION_PAGES = {
    "overdue_interest": "interest",
    "cashflow_forecast": "cashflow",
    "capital_projects": "capital_projects",
    "insurance_claims": "insurance_claims",
}


@pytest.mark.scenario("finance.options")
@variant("finance.options", "feature.overdue_interest", "off")
@variant("finance.options", "feature.cashflow_forecast", "off")
@variant("finance.options", "feature.capital_projects", "off")
@variant("finance.options", "feature.insurance_claims", "off")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_each_finance_option_is_404_for_everyone_while_it_is_off(world, as_, who):
    for name in OPTION_PAGES.values():
        assert as_(who).get(reverse(name)).status_code == 404, name


@pytest.mark.scenario("finance.options")
@variant("finance.options", "feature.overdue_interest", "on")
@variant("finance.options", "feature.cashflow_forecast", "on")
@variant("finance.options", "feature.capital_projects", "on")
@variant("finance.options", "feature.insurance_claims", "on")
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_each_finance_option_opens_for_staff_once_it_is_on(world, as_, who):
    from core import features
    from core.policy import SYSTEM

    for key in OPTION_PAGES:
        features.set_feature(key, True, actor=SYSTEM)
    for name in OPTION_PAGES.values():
        assert as_(who).get(reverse(name)).status_code == 200, name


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
    community.set_rule(key="interest.posting_day", value="1", citation="Decl. 8.6", actor=SYSTEM)


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_posts_this_months_interest_once_and_never_on_their_own_home(
    world, as_, interest_on, effects, who
):
    # Setup as SYSTEM: the board member's own home owes an unpaid late fee
    # from last month and the Declaration's rule includes fees, so the home
    # is a candidate the poster must leave alone.
    from community import services as community
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind, LedgerEntry

    community.set_rule(
        key="interest.include_fees", value="true", citation="Decl. 8.6", actor=SYSTEM
    )
    ledger.post_charge(
        lot=world.lots[who],
        kind=EntryKind.LATE_FEE,
        amount_cents=2_500,
        description="Late fee (persona, unpaid)",
        posted_on=_today().replace(day=1) - datetime.timedelta(days=20),
        actor=SYSTEM,
    )
    from ledger import interest

    today = _today()
    with _sys():
        due_own = [
            r
            for r in interest.candidates(
                year=today.year, month=today.month, policy=interest.current_policy()
            )
            if r.lot.pk in {lot.pk for lot in world[who].lots}
        ]
    assert due_own, "the poster's own home owes interest this month (setup)"
    as_(who).post(reverse("interest"), {"do": "post"})
    with _sys():
        rows = list(LedgerEntry.objects.filter(kind=EntryKind.INTEREST))
    charged = {r.lot_id for r in rows}
    assert world.lots["arrears_owner"].pk in charged
    # Every home the poster is on the deed of is left alone (the director
    # owns two: their own and the one they joined as a joint owner today).
    own = {lot.pk for lot in world[who].lots}
    assert not own & charged, "own home charged by its owner"
    for r in rows:
        # 12% a year is 1% a month of the past-due principal the row names,
        # in whole cents (half up).
        found = re.search(
            r"\(\$([\d,]+\.\d\d) past due\), 12% a year \(Decl\. 8\.6\)", r.description
        )
        assert found, r.description
        principal = int(found.group(1).replace(",", "").replace(".", ""))
        assert r.amount_cents == (principal + 50) // 100, (r.description, r.amount_cents)
    posted = effects.audit("ledger.interest_posted")
    assert [e.actor_id for e in posted] == [world.user(who).pk]
    assert posted[0].metadata["skipped_own"] == len(due_own)
    as_(who).post(reverse("interest"), {"do": "post"})
    assert _count(LedgerEntry, kind=EntryKind.INTEREST) == len(rows), "posted twice"


@pytest.mark.scenario("finance.options")
@pytest.mark.parametrize("who", DECISIONS["finance.options"]["refused"])
def test_posting_interest_is_refused_to_everyone_else_and_nothing_is_charged(
    world, as_, interest_on, effects, who
):
    from ledger.models import EntryKind, LedgerEntry

    _assert_refused(as_(who).post(reverse("interest"), {"do": "post"}), who)
    assert _count(LedgerEntry, kind=EntryKind.INTEREST) == 0
    assert effects.audit("ledger.interest_posted") == []


def _capital_project(as_, who, cents="9,000.00"):
    from core import features
    from core.policy import SYSTEM
    from operations.models_options import CapitalProject

    features.set_feature("capital_projects", True, actor=SYSTEM)
    as_(who).post(
        reverse("capital_projects"),
        {"title": "Pond dredging (persona)", "budget_cents": cents, "funding": "reserve"},
    )
    p = CapitalProject.objects.get()
    as_(who).post(
        reverse("capital_project_detail", args=[p.pk]),
        {"do": "ask_approval", "resolution_ref": "R-2026-22"},
    )
    return p


@pytest.mark.scenario("finance.options")
@variant("finance.options", "rule.capital.second_approval_cents", "at_or_above")
@pytest.mark.parametrize("who", BOARD)
def test_a_capital_project_at_the_threshold_takes_two_different_board_members(
    world, as_, effects, who
):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="capital.second_approval_cents", value="500000", citation="Policy 4", actor=SYSTEM
    )
    p = _capital_project(as_, who)
    url = reverse("capital_project_detail", args=[p.pk])
    as_(who).post(url, {"do": "approve"})
    p.refresh_from_db()
    assert p.state == "planned", "one approval is not enough at the threshold"
    as_(who).post(url, {"do": "approve"})
    p.refresh_from_db()
    assert p.state == "planned", "the same member counted twice"
    as_(_other_board(who)).post(url, {"do": "approve"})
    p.refresh_from_db()
    assert p.state == "approved"
    approved = effects.audit("capital.approved")
    assert approved[-1].metadata["approvals"] == approved[-1].metadata["required"] == 2


@pytest.mark.scenario("finance.options", persona="treasurer")
@variant("finance.options", "rule.capital.second_approval_cents", "below")
def test_a_capital_project_below_the_threshold_is_approved_by_one_board_member(world, as_, effects):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="capital.second_approval_cents", value="5000000", citation="Policy 4", actor=SYSTEM
    )
    p = _capital_project(as_, "treasurer")
    as_("president").post(reverse("capital_project_detail", args=[p.pk]), {"do": "approve"})
    p.refresh_from_db()
    assert p.state == "approved"


@pytest.mark.scenario("finance.options", persona="manager")
def test_the_manager_records_a_capital_project_but_never_approves_it(world, as_, effects):
    p = _capital_project(as_, "manager")
    response = as_("manager").post(
        reverse("capital_project_detail", args=[p.pk]), {"do": "approve"}
    )
    assert response.status_code == 403
    p.refresh_from_db()
    assert p.state == "planned"
    assert effects.audit("capital.approved") == []


# --- finance.audit_export (D105) ----------------------------------------------------------------


@pytest.mark.scenario("finance.audit_export")
@pytest.mark.parametrize("who", sorted(DECISIONS["finance.audit_export"]["allowed"]))
def test_an_audit_export_is_built_signed_and_downloaded_with_each_step_audited(
    world, as_, books, effects, who
):
    from ledger.books import audit_export, package
    from ledger.models_anomalies import AuditExport

    start = _books_start() + datetime.timedelta(days=1)
    response = as_(who).post(
        reverse("audit_exports"), {"start": start.isoformat(), "end": _today().isoformat()}
    )
    assert response.status_code == 302
    export = AuditExport.objects.get()
    assert effects.audit("books.audit_export_requested")[0].actor_id == world.user(who).pk
    with _sys():
        # The worker's job (ledger.tasks.build_audit_export), run as the worker would.
        result = audit_export.build(export)
    assert result.ok and audit_export.status(export) == "ready"
    download = as_(who).get(reverse("audit_export_download", args=[export.pk]))
    data = b"".join(download.streaming_content)
    assert download["Content-Type"] == "application/zip" and data.startswith(b"PK")
    assert package.verify(data) == [], "the manifest's signature checks"
    downloaded = effects.audit("books.audit_export_downloaded")
    assert [e.actor_id for e in downloaded] == [world.user(who).pk]
    assert set(downloaded[0].metadata) <= {"files", "size"}


@pytest.mark.scenario("finance.audit_export")
@pytest.mark.parametrize("who", DECISIONS["finance.audit_export"]["refused"])
def test_asking_for_an_audit_export_is_refused_to_everyone_else(world, as_, books, effects, who):
    from ledger.models_anomalies import AuditExport

    response = as_(who).post(
        reverse("audit_exports"),
        {
            "start": (_today() - datetime.timedelta(days=30)).isoformat(),
            "end": _today().isoformat(),
        },
    )
    _assert_refused(response, who)
    assert _count(AuditExport) == 0
    assert effects.audit("books.audit_export_requested") == []


# --- finance.anomalies (D106) ---------------------------------------------------------------------


@pytest.fixture
def credit_finding(world):
    """A large owner credit posted by the president, then the checks run as
    the worker does (setup; the posting page is the ledger area's walk)."""
    from core import features
    from core.policy import SYSTEM
    from ledger import anomalies
    from ledger import services as ledger
    from ledger.models_anomalies import AnomalyFinding

    features.set_feature("anomaly_checks", True, actor=SYSTEM)
    ledger.post_credit(
        lot=world.lots["sole_owner"],
        amount_cents=40_000,
        description="Persona goodwill",
        actor=world.user("president"),
    )
    anomalies.run(actor=SYSTEM)
    with _sys():
        return AnomalyFinding.objects.get(rule="owner_credit")


def _decide_finding(as_, who, finding):
    return as_(who).post(
        reverse("anomaly_detail", args=[finding.pk]),
        {"outcome": "dismissed", "reason": "Agreed goodwill credit (persona)"},
    )


@pytest.mark.scenario("finance.anomalies")
@variant("finance.anomalies", "feature.anomaly_checks", "on")
@pytest.mark.parametrize("who", [b for b in BOARD if b != "president"])
def test_another_board_member_dismisses_a_finding_about_the_presidents_credit(
    world, as_, credit_finding, effects, who
):
    from ledger.models_anomalies import AnomalyDecision

    effects.mark()
    assert _decide_finding(as_, who, credit_finding).status_code == 302
    with _sys():
        decision = AnomalyDecision.objects.get(finding=credit_finding)
    assert (decision.outcome, decision.decided_by_id) == ("dismissed", world.user(who).pk)
    assert effects.audit("anomaly.decided")[0].metadata["outcome"] == "dismissed"


@pytest.mark.scenario("finance.anomalies", persona="president")
def test_the_president_never_decides_a_finding_about_their_own_credit(
    world, as_, credit_finding, effects
):
    from ledger.models_anomalies import AnomalyDecision

    effects.mark()
    response = _decide_finding(as_, "president", credit_finding)
    assert any("own action" in m for m in _flashes(response))
    assert _count(AnomalyDecision) == 0
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("finance.anomalies")
@pytest.mark.parametrize("who", DECISIONS["finance.anomalies"]["refused"])
def test_deciding_a_finding_is_refused_to_everyone_else(world, as_, credit_finding, effects, who):
    from ledger.models_anomalies import AnomalyDecision

    effects.mark()
    _assert_refused(_decide_finding(as_, who, credit_finding), who)
    assert _count(AnomalyDecision) == 0
    assert effects.audit("anomaly.decided") == []


@pytest.mark.scenario("finance.anomalies", persona="treasurer")
@variant("finance.anomalies", "feature.anomaly_checks", "off")
def test_with_the_checks_switched_off_nothing_is_found_and_the_pages_are_404(world, as_):
    from core import features
    from core.policy import SYSTEM
    from ledger import anomalies
    from ledger.models_anomalies import AnomalyFinding

    features.set_feature("anomaly_checks", False, actor=SYSTEM)
    assert anomalies.run(actor=SYSTEM) is None
    assert _count(AnomalyFinding) == 0
    assert as_("treasurer").get(reverse("anomalies")).status_code == 404


# --- finance.budgets (D115) -------------------------------------------------------------------


@pytest.fixture
def draft_budget(world):
    """Next year's draft, drafted by the manager (setup through the budget
    services; the line form is the budgets area's walk)."""
    from ledger import services as ledger
    from ledger.books import periods
    from operations.models import ExpenseCategory

    manager = world.user("manager")
    with _sys():
        grounds = ExpenseCategory.objects.create(code="5197", name="Grounds (persona)")
    budget = ledger.create_budget(fiscal_year=periods.fiscal_year_of(_today()) + 1, actor=manager)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=12 * M * 21,
        income_source="assessments",
        actor=manager,
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Grounds (persona)",
        annual_cents=4_000_000,
        category=grounds,
        actor=manager,
    )
    return budget


@pytest.mark.scenario("finance.budgets")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_balances_the_draft_and_sends_it_to_the_board_agenda(
    world, as_, draft_budget, effects, who
):
    from governance.models_agenda import AgendaItem

    surplus = 12 * M * 21 - 4_000_000
    as_(who).post(reverse("budget_action", args=[draft_budget.pk]), {"action": "balance"})
    from ledger.models import BudgetLine

    with _sys():
        reserve = BudgetLine.objects.get(budget=draft_budget, role="reserve")
    assert reserve.annual_cents == surplus
    response = as_(who).post(reverse("budget_detail", args=[draft_budget.pk]), {"adopt": "1"})
    assert response.status_code == 302
    with _sys():
        item = AgendaItem.objects.latest("id")
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    draft_budget.refresh_from_db()
    assert draft_budget.status == "draft", "adopted by the button alone"


@pytest.mark.scenario("finance.budgets")
@pytest.mark.parametrize("who", DECISIONS["finance.budgets"]["refused"])
def test_sending_a_budget_for_adoption_is_refused_to_everyone_else(
    world, as_, draft_budget, effects, who
):
    from governance.models_agenda import AgendaItem

    before = _count(AgendaItem)
    response = as_(who).post(reverse("budget_detail", args=[draft_budget.pk]), {"adopt": "1"})
    _assert_refused(response, who)
    assert _count(AgendaItem) == before
    draft_budget.refresh_from_db()
    assert draft_budget.status == "draft"


# --- finance.streamline: the collection case from the home, quick actions ----------------------


def _open_case(as_, world, who):
    return as_(who).post(
        reverse("lot_ledger_action", args=[world.lots["two_lots_1"].pk, "collection"])
    )


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", sorted(DECISIONS["finance.streamline"]["allowed"]))
def test_open_collection_case_opens_one_case_and_goes_to_it(world, as_, effects, who):
    from ledger.models import CollectionCase

    first, second = _open_case(as_, world, who), _open_case(as_, world, who)
    with _sys():
        case = CollectionCase.objects.get(lot=world.lots["two_lots_1"])
    assert first["Location"] == second["Location"] == reverse("collection_detail", args=[case.pk])
    opened = effects.audit("collection.opened")
    assert [e.actor_id for e in opened] == [world.user(who).pk]


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", DECISIONS["finance.streamline"]["refused"])
def test_opening_a_collection_case_is_refused_to_everyone_else(world, as_, effects, who):
    from ledger.models import CollectionCase

    _assert_refused(_open_case(as_, world, who), who, code=_CASE_REFUSAL.get(who, 403))
    assert _count(CollectionCase, lot=world.lots["two_lots_1"]) == 0
    assert effects.audit("collection.opened") == []


# The home's page is scoped: a login that does not read every home gets 404.
_CASE_REFUSAL: dict[str, int] = {}


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", sorted(DECISIONS["finance.streamline"]["allowed"]))
def test_a_reprinted_notice_comes_from_the_case_as_a_pdf_and_is_audited(world, as_, effects, who):
    from core.tests.pdftext import pdf_text
    from ledger.models import CollectionCase

    with _sys():
        case = CollectionCase.objects.get(lot=world.lots["arrears_owner"])
    response = as_(who).get(reverse("collection_notice_pdf", args=[case.pk, "first"]))
    assert response["Content-Type"] == "application/pdf"
    body = b"".join(response.streaming_content) if response.streaming else response.content
    text = pdf_text(body)
    assert world.lots["arrears_owner"].street_address in text
    assert f"{(3 * M + 2_500) / 100:,.2f}" in text
    generated = effects.audit("ledger.notice_generated")
    assert generated[0].metadata == {"kind": "first", "lot_id": world.lots["arrears_owner"].pk}


@pytest.mark.scenario("finance.streamline")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "sysadmin"])
def test_record_checks_is_a_quick_action_for_the_board_and_manager_only(world, who):
    from core.my_items import quick_actions

    urls = [a["url"] for a in quick_actions(world.user(who))]
    assert (reverse("record_payments") in urls) is (who in ("president", "manager")), who


# --- finance.query_budget ---------------------------------------------------------------------

# Each persona's own pages (home for everyone, plus their main working page).
QUERY_PAGES = dict.fromkeys(WITH_MFA, ("home",))
QUERY_PAGES.update(
    {
        **dict.fromkeys(BOARD, ("home", "finance_overview")),
        "manager": ("home", "finance_overview"),
        "auditor": ("home", "finance_overview"),
        "sysadmin": ("home", "error_reports"),
        **{k: ("home", "my_account") for k in P.OWNER_LOGINS if k not in BOARD},
    }
)


def _queries(client, name):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client.get(reverse(name))  # warm: the session's first visit
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(reverse(name))
    assert response.status_code == 200, (name, response.status_code)
    return ctx


@pytest.mark.scenario("finance.query_budget")
@pytest.mark.parametrize("who", WITH_MFA)
def test_a_personas_pages_do_not_grow_with_the_number_of_homes(world, as_, who):
    from community import services as community
    from community.models import Lot, Person
    from core.policy import SYSTEM

    client = as_(who)
    before = {n: len(_queries(client, n).captured_queries) for n in QUERY_PAGES[who]}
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
    after = {n: len(_queries(client, n).captured_queries) for n in QUERY_PAGES[who]}
    grew = {n: after[n] - before[n] for n in before if after[n] - before[n] > 2}
    assert grew == {}, f"{who}: {before} -> {after}"


@pytest.mark.scenario("finance.query_budget")
@pytest.mark.parametrize("who", WITH_MFA)
def test_features_rules_and_the_security_level_are_read_once_per_page(world, as_, who):
    sql = [q["sql"] for q in _queries(as_(who), "home").captured_queries]
    assert sum('FROM "core_featuresetting"' in s for s in sql) <= 2
    assert sum('FROM "community_governingrule"' in s for s in sql) <= 3
    assert sum('FROM "core_securitylevelchange"' in s for s in sql) <= 2
