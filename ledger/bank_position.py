"""What is in the association's bank accounts, for the Finance overview.

The owner: "The finance overview should show the amount in the bank accounts
here." One tile per bank account in the books (``BankAccountSetup``), read
only (nothing is written):

* In the bank: the newest balance the bank itself reported, either the
  bank feed's balance for the linked account (SimpleFIN or Stripe, D148) or the closing balance of
  the newest committed statement import (a reversed import does not count).
* In the books: the account's balance in the books today, from the same
  function the month close and the reconciliation workbench use
  (``journal.reconcile_account``), never worked out here.
* The difference: the reconciliation on the bank figure's own date (bank plus
  items in transit against the books that day), so like is compared with
  like; a difference links to that account's reconciliation for the month.

Only the account's last four digits are shown (the models keep no more).

Every bank account gets a tile (owner 2026-11-30: "In the bank should include
a tile for the balance of every bank account, and show the historical data
balance if nothing supersedes it"). The accounts come from ``PROVIDERS``
(each a function returning ``Account`` rows: the books' accounts, the bank
connections not yet in the books, and funds known only from the historic
import; another source, such as a second feed, adds a provider). Each tile
shows one figure, the newest of: the bank feed's balance, the newest
statement's closing balance, the books at the last close, the historic
data's closing balance; a newer one supersedes an older one and sources are
never added together.
"""

from __future__ import annotations

import dataclasses
import datetime

from django.urls import reverse
from django.utils import timezone

from core import features, policy

FEED = "feed"
STATEMENT = "statement"
BOOKS = "books"
HISTORIC = "historic"
# Same date: the bank's own figure first, then the statement, the books, history.
RANK = {FEED: 3, STATEMENT: 2, BOOKS: 1, HISTORIC: 0}


@dataclasses.dataclass(frozen=True)
class BankFigure:
    cents: int
    on: datetime.date
    source: str  # FEED, STATEMENT, BOOKS or HISTORIC
    fund_note: str = ""  # historic data kept per fund: "operating fund"

    def label(self, today: datetime.date) -> str:
        day = f"{self.on:%b} {self.on.day}"
        if self.source in (BOOKS, HISTORIC) or self.on.year != today.year:
            day += f", {self.on.year}"
        if self.source == FEED:
            return f"Bank feed, {day}"
        if self.source == STATEMENT:
            return f"Statement to {day}"
        if self.source == BOOKS:
            return f"From the books at the last close, {day}"
        note = f" ({self.fund_note})" if self.fund_note else ""
        return f"From historic data{note}, {day}"

    @property
    def from_bank(self) -> bool:
        return self.source in (FEED, STATEMENT)


@dataclasses.dataclass
class Account:
    """One bank account to show: ``key`` is unique across providers."""

    key: str
    name: str
    last_four: str = ""
    fund: str = ""
    connection: object = None  # a BankConnection, when there is one
    setup: object = None  # its BankAccountSetup, when it is in the books


def feed_figure(connection) -> BankFigure | None:
    """The feed's balance for the account it is linked to: its bank
    connection's account (SimpleFIN or a Stripe financial account, D148)."""
    from ledger.bankfeeds.models import FeedAccount
    from ledger.models import FEED_PROVIDERS

    if connection.provider not in FEED_PROVIDERS or not connection.external_account_id:
        return None
    sf = FeedAccount.objects.filter(
        feed_id=connection.feed_id, external_id=connection.external_account_id
    ).first()
    if sf is None or sf.balance_cents is None or sf.balance_on is None:
        return None
    return BankFigure(sf.balance_cents, sf.balance_on, FEED)


def statement_figure(connection) -> BankFigure | None:
    """The closing balance of the newest committed statement import: stored
    at commit as the import's ``BankBalance`` (``imports._closing_balance``,
    a PDF's or OFX's own closing figure, or a CSV's last balance column)."""
    from ledger.bankfeeds.models import ImportStatus
    from ledger.bankfeeds.services import live_balances

    row = (
        live_balances()
        .filter(connection=connection, statement_import__status=ImportStatus.COMMITTED)
        .order_by("-as_of", "-id")
        .first()
    )
    return BankFigure(row.balance_cents, row.as_of, STATEMENT) if row else None


def newest(found) -> BankFigure | None:
    """The newest figure; on the same date the bank's own first (``RANK``).
    Never a sum of sources."""
    found = [f for f in found if f]
    if not found:
        return None
    return max(found, key=lambda f: (f.on, RANK[f.source]))


def bank_figure(connection) -> BankFigure | None:
    """The newer of the bank's two figures; the feed when both are of the same day."""
    return newest([feed_figure(connection), statement_figure(connection)])


def books_close_figure(setup) -> BankFigure | None:
    """The account's balance in the books at the end of the last closed month."""
    import calendar

    from ledger.books import close, journal, periods

    if setup is None or not close.books_in_use():
        return None
    key = periods.last_closed_month()
    if not key:
        return None
    year, month = (int(x) for x in key.split("-"))
    end = datetime.date(year, month, calendar.monthrange(year, month)[1])
    return BankFigure(journal.reconcile_account(setup, end).book_cents, end, BOOKS)


def historic_closing() -> dict[str, BankFigure]:
    """The historic data's newest closing bank balance per fund (the import
    keeps balances per fund, not per account): {fund: figure}."""
    import calendar

    from ledger.historic import package, services

    newest_by_fund: dict[str, BankFigure] = {}
    months: dict[tuple[str, datetime.date], int] = {}
    for v in services.current_values("balances"):
        fund, cents, month = v.get("account"), v.get("bank_balance"), v.get("month")
        if fund not in package.FUNDS or cents is None or not month:
            continue
        if isinstance(month, str):
            # "2026-07" in the package; a full date is accepted too.
            try:
                month = datetime.date.fromisoformat(month[:7] + "-01")
            except ValueError:
                continue
        month = month.replace(day=1)
        months[(fund, month)] = months.get((fund, month), 0) + cents
    for (fund, month), cents in months.items():
        end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        known = newest_by_fund.get(fund)
        if known is None or end > known.on:
            newest_by_fund[fund] = BankFigure(cents, end, HISTORIC, f"{fund} fund")
    return newest_by_fund


# --- Where bank accounts come from ----------------------------------------------------------


def _books_accounts() -> list[Account]:
    from ledger.books import funds

    return [
        Account(
            key=f"conn:{s.connection_id}",
            name=s.connection.display_name,
            last_four=s.connection.account_last_four,
            fund=s.fund,
            connection=s.connection,
            setup=s,
        )
        for s in funds.accounts()
    ]


def _connected_accounts() -> list[Account]:
    """Bank connections (feed or statement imports) not yet in the books."""
    from ledger.models import BankConnection, BankConnectionStatus

    return [
        Account(
            key=f"conn:{c.pk}",
            name=c.display_name,
            last_four=c.account_last_four,
            connection=c,
        )
        for c in BankConnection.objects.exclude(status=BankConnectionStatus.DISCONNECTED)
        .filter(books__isnull=True)
        .order_by("display_name", "pk")
    ]


PROVIDERS = [_books_accounts, _connected_accounts]


def all_accounts() -> list[Account]:
    """Every bank account any provider names, each once (first provider wins)."""
    out: dict[str, Account] = {}
    for provider in PROVIDERS:
        for account in provider():
            out.setdefault(account.key, account)
    return list(out.values())


def accounts(request) -> dict:
    """The tiles' data for this person, or ``{}`` when there are none to show.
    The page's own permission (finance.view) decides who sees them; the book
    figures and the reconcile link also need books.view, the historic figure
    historic.view, and the connect and import links the bank feed's own
    permissions (so an auditor gets none)."""
    from ledger.books import close, funds, journal

    user = request.user
    if not policy.can(user, "finance.view"):
        return {}
    today = timezone.localdate()
    books_on = (
        features.enabled("books", request)
        and close.books_in_use()
        and policy.can(user, "books.view")
    )
    start = funds.books_start() if books_on else None
    feed_on = features.enabled("bank_feeds", request)
    can_connect = feed_on and policy.can(user, "bank_feed.connect")
    connect_url = reverse("bank_connect") if can_connect else ""
    import_url = (
        reverse("bank_feed") + "#import-statement"
        if feed_on and policy.can(user, "bank_feed.import")
        else ""
    )
    listed = all_accounts()
    history = historic_closing() if policy.can(user, "historic.view") else {}
    # Historic balances are per fund: one fund's figure belongs to an account
    # only when it is that fund's one account; a fund with no account gets a
    # tile of its own; a fund with several accounts cannot be split.
    by_fund: dict[str, list[Account]] = {}
    for account in listed:
        if account.fund:
            by_fund.setdefault(account.fund, []).append(account)
    for fund in history:
        if fund not in by_fund:
            listed.append(
                Account(
                    key=f"historic:{fund}",
                    name=funds.FUND_LABELS.get(fund, f"{fund.title()} fund"),
                    fund=fund,
                )
            )
    figures: dict[str, BankFigure | None] = {}
    for account in listed:
        found = []
        if account.connection is not None:
            found.append(bank_figure(account.connection))
        if books_on:
            found.append(books_close_figure(account.setup))
        if account.fund in history and len(by_fund.get(account.fund, [])) <= 1:
            found.append(history[account.fund])
        figures[account.key] = newest(found)
    if not listed:
        return {}
    items = None
    if books_on:
        latest = max([today] + [f.on for f in figures.values() if f])
        items = journal.cash_items(latest)
    rows = []
    for account in listed:
        setup, conn = account.setup, account.connection
        fig = figures[account.key]
        bank_known = bool(fig and fig.from_bank)
        row = {
            "key": account.key,
            "connection_id": conn.pk if conn is not None else None,
            "name": account.name,
            "last_four": account.last_four,
            "fund": account.fund,
            "fund_label": funds.FUND_LABELS.get(account.fund, account.fund)
            if account.fund
            else "Not in the books yet",
            "bank": fig,
            "bank_label": fig.label(today) if fig else "",
            "from_bank": bank_known,
            "books": None,
            "difference": None,
            "in_transit": 0,
            "reconcile_url": "",
            "connect_url": "" if bank_known or conn is None else connect_url,
            "import_url": "" if bank_known or conn is None else import_url,
        }
        if books_on and setup is not None:
            row["books"] = journal.reconcile_account(setup, today, items).book_cents
            if bank_known and start is not None and fig.on >= start:
                rec = dataclasses.replace(
                    journal.reconcile_account(setup, fig.on, items), bank_cents=fig.cents
                )
                row["difference"] = rec.difference
                row["in_transit"] = rec.outstanding_in + rec.outstanding_out - rec.bank_ahead
                row["reconcile_url"] = reverse("books_workbench", args=[conn.pk]) + (
                    f"?period={fig.on:%Y-%m}"
                )
        row["difference_abs"] = abs(row["difference"] or 0)
        rows.append(row)
    known = [r for r in rows if r["bank"]]
    total = None
    # "All accounts" (two or more): each account's own newest figure added
    # up; one account's sources are never added together.
    if len(rows) > 1 and known:
        by_fund_total = []
        for fund in funds.FUNDS:
            mine = [r["bank"].cents for r in known if r["fund"] == fund]
            if mine:
                by_fund_total.append({"label": funds.FUND_LABELS[fund], "cents": sum(mine)})
        total = {
            "cents": sum(r["bank"].cents for r in known),
            "by_fund": by_fund_total,
            "missing": len(rows) - len(known),
            "mixed": len({r["bank"].source for r in known}) > 1
            or len({r["bank"].on for r in known}) > 1,
        }
    return {"accounts": rows, "total": total}
