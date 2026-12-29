"""Funds, the association's bank accounts in the books, and categories (D69).

Every association bank account (a bank feed connection) belongs to a fund:
operating or reserve (Declaration §8.7: a reserve the board determines). One
account is the primary operating account: deposits, Stripe payouts, vendor
payments and owner checks are in it unless matched to a line of another
account. Each account has its balance on the books' start date (Accounting
setup's opening date), so every month's reconciliation starts from a known
figure.

Categories are what bank lines are coded to: interest income, bank fees,
insurance or utilities paid by bank debit, a transfer between the
association's accounts... kept apart from assessments and the other owner
charges, which stay in the owner ledger.
"""

from __future__ import annotations

import datetime
import re

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.books.models import BankAccountSetup, CategoryKind, Fund, GLCategory


class BooksError(ValueError):
    """A refusal with a message safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


FUND_LABELS = dict(Fund.choices)
FUNDS = [Fund.OPERATING, Fund.RESERVE]
TRANSFER_ACCOUNT = "3900 Transfers between funds"
INTERFUND_ACCOUNT = "3950 Due to and from other funds"
OPENING_EQUITY = "3000 Fund balance at the start of the books"
# The budget's reserve contribution owed by operating to the reserve until
# the money moves (D-RESERVE-DUE, 0.111.0; in the standard chart since 0.121).
DUE_TO_RESERVE_ACCOUNT = "2960 Due to the reserve fund"
DUE_FROM_OPERATING_ACCOUNT = "1960 Due from the operating fund"
# What the reserve fund owes the operating fund (finance review F1, owner
# 2026-12-16): a surplus credit or an operating bill paid out of the reserve.
DUE_TO_OPERATING_ACCOUNT = "2970 Due to the operating fund"
DUE_FROM_RESERVE_ACCOUNT = "1970 Due from the reserve fund"


def interfund_accounts(owes: str, owed: str) -> tuple[str, str]:
    """(the liability in the fund that owes, the asset in the fund owed) for
    an amount one fund holds for another (finance review F1, owner
    2026-12-16: due to / due from, never fund balance). 3950 only for a fund
    pair the books do not know (none today; history keeps its 3950 lines)."""
    if (owes, owed) == (Fund.OPERATING, Fund.RESERVE):
        return DUE_TO_RESERVE_ACCOUNT, DUE_FROM_OPERATING_ACCOUNT
    if (owes, owed) == (Fund.RESERVE, Fund.OPERATING):
        return DUE_TO_OPERATING_ACCOUNT, DUE_FROM_RESERVE_ACCOUNT
    return INTERFUND_ACCOUNT, INTERFUND_ACCOUNT


# The accrual basis (D138): one of each per fund (the fund is the journal's
# class, as for cash).
PAYABLE_ACCOUNT = "2100 Accounts payable"
PREPAID_ACCOUNT = "1400 Prepaid expenses"
# Startup costs and other expenses a board or committee member paid out of
# their own pocket (D-ADVANCES, owner 2026-12-17): owed to that person, not
# to a vendor, so the approved claim is a liability of its own (amounts due
# to officers are shown apart from trade payables) until the association
# pays them back. Only reimbursement claims post here.
DUE_TO_MEMBERS_ACCOUNT = "2150 Due to board and committee members"
PAYABLE_ACCOUNTS = (PAYABLE_ACCOUNT, DUE_TO_MEMBERS_ACCOUNT)

# Finance extras (0.55). Insurance claim proceeds are income in the fund that
# pays the repair (shown gross, beside the repair expense). A loan between
# funds is a receivable in the lending fund and a payable in the borrowing
# fund, so neither fund balance moves; only the loan's own pages code to
# those two (``RESERVED_CATEGORIES``). Petty cash is an asset: the float and
# each replenishment check are coded to it, receipts are spent out of it.
INSURANCE_PROCEEDS_ACCOUNT = "4850 Insurance claim proceeds"
LOAN_RECEIVABLE_ACCOUNT = "1950 Loans to other funds"
LOAN_PAYABLE_ACCOUNT = "2950 Loans from other funds"
PETTY_CASH_ACCOUNT = "1060 Petty cash"
RESERVED_CATEGORIES = frozenset({"interfund_loan_receivable", "interfund_loan_payable"})
# Accounts that only ever hold what one fund owes another: both sides cancel
# in the all-funds totals of the balance sheet (owner 2026-12-16).
INTERFUND_BALANCE_ACCOUNTS = frozenset(
    {
        DUE_TO_RESERVE_ACCOUNT,
        DUE_FROM_OPERATING_ACCOUNT,
        DUE_TO_OPERATING_ACCOUNT,
        DUE_FROM_RESERVE_ACCOUNT,
        LOAN_RECEIVABLE_ACCOUNT,
        LOAN_PAYABLE_ACCOUNT,
    }
)

REFUND_NAME = "Refund from a vendor (back to the expense)"

# key, name, account, kind, exempt-function income (Form 1120-H)
DEFAULT_CATEGORIES = [
    ("interest_income", "Interest income", "4500 Interest income", "income", False),
    # Finance review F10: a refund goes back to the expense it refunds (the
    # coder picks it, ``coding.refund_of``); 4800 is kept for earlier lines.
    ("refunds_received", REFUND_NAME, "4800 Refunds received", "income", False),
    ("other_income", "Other income", "4900 Other income", "income", False),
    ("bank_fees", "Bank fees", "6100 Bank fees", "expense", False),
    (
        "processing_fees",
        "Payment processing fees",
        "6150 Payment processing fees",
        "expense",
        False,
    ),
    ("insurance", "Insurance", "5300 Insurance", "expense", False),
    ("utilities", "Utilities", "5600 Utilities", "expense", False),
    ("taxes", "Taxes and government fees", "6400 Taxes and fees", "expense", False),
    (
        "penalties_paid",
        "Penalties and interest paid",
        "6900 Penalties and interest paid",
        "expense",
        False,
    ),
    ("adjustments", "Adjustments", "6950 Adjustments", "expense", False),
    (
        "transfer",
        "Transfer between the association's accounts",
        TRANSFER_ACCOUNT,
        "transfer",
        False,
    ),
    (
        "insurance_proceeds",
        "Insurance claim proceeds",
        INSURANCE_PROCEEDS_ACCOUNT,
        "income",
        False,
    ),
    ("petty_cash", "Petty cash (float or replenishment)", PETTY_CASH_ACCOUNT, "asset", False),
    (
        "interfund_loan_receivable",
        "Loan to another fund",
        LOAN_RECEIVABLE_ACCOUNT,
        "asset",
        False,
    ),
    (
        "interfund_loan_payable",
        "Loan from another fund",
        LOAN_PAYABLE_ACCOUNT,
        "liability",
        False,
    ),
]


def ensure_default_categories() -> None:
    """The standard categories (the migration adds them; tests that flush
    the database call this)."""
    for key, name, account, kind, exempt in DEFAULT_CATEGORIES:
        GLCategory.objects.get_or_create(
            key=key,
            defaults={"name": name, "account": account, "kind": kind, "exempt_function": exempt},
        )


# --- Account kinds ------------------------------------------------------------------------

ASSET, LIABILITY, EQUITY, INCOME, EXPENSE = "asset", "liability", "equity", "income", "expense"
_BY_DIGIT = {"1": ASSET, "2": LIABILITY, "3": EQUITY, "4": INCOME}


def account_kind(account: str, hint: str = "") -> str:
    """What an account is, from its number's first digit (1 assets, 2
    liabilities, 3 fund balance, 4 income, 5-9 expenses), else the hint."""
    text = (account or "").strip()
    if text[:1].isdigit():
        return _BY_DIGIT.get(text[0], EXPENSE)
    if hint == CategoryKind.TRANSFER:
        return EQUITY
    return hint or EXPENSE


# --- Books start and bank accounts --------------------------------------------------------


def books_start() -> datetime.date | None:
    """The books' start date: the opening balance date in Accounting setup.
    Balances are as at the end of that day."""
    from core import request_cache
    from ledger.models import AccountingSetup

    # Read once per page (core.request_cache; a form sent always reads it).
    # A plain read: no setup row yet means no start (never creates one here).
    return request_cache.remember(
        "books_start",
        lambda: (
            AccountingSetup.objects.filter(pk=1).values_list("opening_cash_on", flat=True).first()
        ),
    )


def first_month() -> datetime.date | None:
    """The first day of the first month the books cover."""
    start = books_start()
    if start is None:
        return None
    return (start + datetime.timedelta(days=1)).replace(day=1)


def accounts():
    """The association's bank accounts in the books (connected or not)."""
    from core import request_cache

    # Read once per page, like the books' start.
    return list(
        request_cache.remember(
            "bank_accounts", lambda: tuple(BankAccountSetup.objects.select_related("connection"))
        )
    )


def primary():
    return next((s for s in accounts() if s.is_primary), None)


def setup_for(connection_id) -> BankAccountSetup | None:
    return (
        BankAccountSetup.objects.filter(connection_id=connection_id)
        .select_related("connection")
        .first()
    )


def default_gl(fund: str, primary_account: bool) -> str:
    from ledger.models import AccountingSetup

    if fund == Fund.OPERATING and primary_account:
        return AccountingSetup.get().accounts()["cash"]
    return "1010 Reserve bank account" if fund == Fund.RESERVE else "1005 Operating bank account"


_GL_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z .&()/,'-]{0,79}$")


def _clean_gl(value: str) -> str:
    value = " ".join((value or "").replace("=", " ").split())[:80]
    if not value or not _GL_RE.match(value):
        raise BooksError("Give the account its number and name, e.g. 1010 Reserve savings.")
    return value


def _locked_by_close(day: datetime.date | None) -> bool:
    from ledger.books import periods

    return day is not None and periods.any_closed_after(day)


def save_account(
    connection,
    *,
    fund: str,
    gl_account: str = "",
    is_primary: bool = False,
    opening_balance_cents: int | None,
    actor,
    request=None,
) -> BankAccountSetup:
    """Put a bank account in the books, or change its fund, account or
    opening balance. Refused once a month is closed (the closed figures
    rest on them): reopen first."""
    require(actor, "books.setup")
    if fund not in FUND_LABELS:
        raise BooksError("Choose the fund this account belongs to.")
    if is_primary and fund != Fund.OPERATING:
        raise BooksError("The primary account (where deposits go) must be an operating account.")
    from ledger.books import periods

    with transaction.atomic():
        periods.lock_books()
        existing = (
            BankAccountSetup.objects.select_for_update().filter(connection=connection).first()
        )
        changed_money = existing is None or (
            existing.fund != fund or existing.opening_balance_cents != opening_balance_cents
        )
        if changed_money and _locked_by_close(books_start()):
            raise BooksError(
                "A month is closed: the fund and opening balance of an account cannot change. "
                "Reopen the months first, or post a correction in the open month."
            )
        changed_opening = (
            existing.opening_balance_cents if existing else None
        ) != opening_balance_cents
        if changed_opening:
            from ledger.books.opening import lock_reason

            reason = lock_reason(connection)
            if reason:
                raise BooksError(
                    f"{reason} Post a correction instead (Bank accounts and funds → Correct "
                    "the opening balance)."
                )
        gl = _clean_gl(gl_account) if gl_account else default_gl(fund, is_primary)
        from ledger import chart

        try:
            claimed = chart.claim(
                gl,
                kind="asset",
                fund=fund,
                previous=existing.gl_account if existing is not None else "",
                actor=actor,
                request=request,
            )
        except chart.ChartError as exc:
            raise BooksError(str(exc)) from exc
        if claimed.kind != "asset":
            # A bank account's chart account holds cash (CodeRabbit sweep):
            # never an income, expense or equity account.
            raise BooksError(
                f"{claimed.label} is not an asset account: "
                "pick or add a cash account for this bank."
            )
        gl = claimed.label
        if (
            existing is not None
            and existing.gl_account
            and chart.canonical(existing.gl_account) != gl
            and _locked_by_close(books_start())
        ):
            # Its opening balance and every match would move there in the closed
            # figures, while its codings stay (a rename of the account is fine).
            raise BooksError(
                "A month is closed: the chart account of a bank account cannot change. Reopen "
                "the months first, or rename the account in the chart."
            )
        if is_primary:
            for other in BankAccountSetup.objects.exclude(connection=connection).filter(
                is_primary=True
            ):
                other.is_primary, other.was_primary = False, True
                other.updated_by = _user(actor)
                other.updated_at = timezone.now()
                other.save()
        if existing is None:
            setup = BankAccountSetup.objects.create(
                connection=connection,
                fund=fund,
                gl_account=gl,
                is_primary=is_primary,
                opening_balance_cents=opening_balance_cents,
                updated_by=_user(actor),
            )
        else:
            setup = existing
            setup.fund = fund
            setup.gl_account = gl
            setup.was_primary = setup.was_primary or (setup.is_primary and not is_primary)
            setup.is_primary = is_primary
            setup.opening_balance_cents = opening_balance_cents
            setup.updated_by = _user(actor)
            setup.updated_at = timezone.now()
            setup.save()
        if changed_opening and opening_balance_cents is not None and books_start() is not None:
            from ledger.books.models import OpeningBalance

            # The history of every opening figure (D123); the page's own
            # path (opening.record) also keeps the statement that shows it.
            OpeningBalance.objects.create(
                connection=connection,
                as_of=books_start(),
                balance_cents=opening_balance_cents,
                note="Set with the account's fund",
                recorded_by=_user(actor),
            )
    record_event(
        "books.account_saved",
        actor=_user(actor),
        request=request,
        target=setup,
        metadata={
            "connection_id": connection.pk,
            "fund": fund,
            "primary": bool(is_primary),
            "opening_set": opening_balance_cents is not None,
        },
    )
    return setup


def fund_of_connection(connection_id) -> str:
    setup = setup_for(connection_id)
    return setup.fund if setup else Fund.OPERATING


def cash_account_of(connection_id) -> tuple[str, str]:
    """(GL account, fund) of a bank account; the primary's for unknown ones."""
    from ledger.models import AccountingSetup

    setup = setup_for(connection_id) if connection_id else None
    if setup is None:
        setup = primary()
    if setup is None:
        return AccountingSetup.get().accounts()["cash"], Fund.OPERATING
    return setup.gl_account, setup.fund


# --- Categories -----------------------------------------------------------------------------


def active_categories():
    return list(GLCategory.objects.filter(active=True))


def codable_categories():
    """The categories a person codes a bank line to by hand: the loan
    accounts are coded only from a loan's page (``ledger.interfund``)."""
    return [c for c in active_categories() if c.key not in RESERVED_CATEGORIES]


_KEY_RE = re.compile(r"[^a-z0-9]+")
_GIVEN_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def save_category(
    *,
    name: str,
    account: str,
    kind: str,
    fund: str = "",
    exempt_function: bool = False,
    active: bool = True,
    category: GLCategory | None = None,
    key: str = "",
    actor,
    request=None,
) -> GLCategory:
    """Add or change a books category. ``key``: the key a new category
    keeps when it is free (a configuration import keeps the exporting
    portal's keys, D-CONFIG); otherwise one is made from the name."""
    require(actor, "books.setup")
    name = " ".join((name or "").split())[:80]
    if not name:
        raise BooksError("Name the category.")
    if kind not in CategoryKind.values:
        raise BooksError("Choose what type of category this is.")
    if fund and fund not in FUND_LABELS:
        raise BooksError("Choose a fund, or leave it to the bank account's fund.")
    account = _clean_gl(account)
    if kind == CategoryKind.TRANSFER and account_kind(account) != EQUITY:
        raise BooksError("A transfer category needs a fund-balance account (3xxx).")
    from ledger import chart

    try:
        # One chart of accounts (0.54.0): an account number another account
        # already has is refused; the current label of a renamed one is kept.
        account = chart.claim(
            account,
            kind=kind,
            fund=fund,
            previous=category.account if category is not None else "",
            actor=actor,
            request=request,
        ).label
    except chart.ChartError as exc:
        raise BooksError(str(exc)) from exc
    with transaction.atomic():
        if category is None:
            wanted = (key or "").strip()
            if (
                wanted
                and _GIVEN_KEY_RE.match(wanted)
                and not GLCategory.objects.filter(key=wanted).exists()
            ):
                key = wanted
            else:
                base = _KEY_RE.sub("_", name.lower()).strip("_")[:30] or "category"
                key, n = base, 2
                while GLCategory.objects.filter(key=key).exists():
                    key, n = f"{base[:26]}_{n}", n + 1
            category = GLCategory(key=key)
        elif category.kind != kind and category.rules.exists():
            raise BooksError("Coding rules use this category; its type cannot change.")
        category.name = name
        category.account = account
        category.kind = kind
        category.fund = fund
        category.exempt_function = bool(exempt_function)
        category.active = bool(active)
        category.updated_by = _user(actor)
        category.updated_at = timezone.now()
        category.save()
    record_event(
        "books.category_saved",
        actor=_user(actor),
        request=request,
        target=category,
        metadata={"category_id": category.pk, "kind": kind, "active": bool(active)},
    )
    return category
