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
"""

from __future__ import annotations

import dataclasses
import datetime

from django.urls import reverse
from django.utils import timezone

from core import features, policy

FEED = "feed"
STATEMENT = "statement"


@dataclasses.dataclass(frozen=True)
class BankFigure:
    cents: int
    on: datetime.date
    source: str  # FEED or STATEMENT

    def label(self, today: datetime.date) -> str:
        day = f"{self.on:%b} {self.on.day}"
        if self.on.year != today.year:
            day += f", {self.on.year}"
        return f"Bank feed, {day}" if self.source == FEED else f"Statement to {day}"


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


def bank_figure(connection) -> BankFigure | None:
    """The newer of the two; the feed when both are of the same day."""
    found = [f for f in (feed_figure(connection), statement_figure(connection)) if f]
    if not found:
        return None
    return max(found, key=lambda f: (f.on, f.source == FEED))


def accounts(request) -> dict:
    """The tiles' data for this person, or ``{}`` when there are none to show.
    The page's own permission (finance.view) decides who sees them; the book
    figures and the reconcile link also need books.view, and the connect and
    import links the bank feed's own permissions (so an auditor gets none)."""
    from ledger.books import close, funds, journal

    user = request.user
    if not policy.can(user, "finance.view") or not features.enabled("books", request):
        return {}
    setups = funds.accounts()
    if not setups:
        return {}
    today = timezone.localdate()
    books_on = close.books_in_use() and policy.can(user, "books.view")
    start = funds.books_start()
    feed_on = features.enabled("bank_feeds", request)
    can_connect = feed_on and policy.can(user, "bank_feed.connect")
    connect_url = reverse("bank_connect") if can_connect else ""
    import_url = (
        reverse("bank_feed") + "#import-statement"
        if feed_on and policy.can(user, "bank_feed.import")
        else ""
    )
    figures = {s.connection_id: bank_figure(s.connection) for s in setups}
    items = None
    if books_on:
        latest = max([today] + [f.on for f in figures.values() if f])
        items = journal.cash_items(latest)
    rows = []
    for setup in setups:
        conn = setup.connection
        fig = figures[conn.pk]
        row = {
            "connection_id": conn.pk,
            "name": conn.display_name,
            "last_four": conn.account_last_four,
            "fund": setup.fund,
            "fund_label": funds.FUND_LABELS.get(setup.fund, setup.fund),
            "bank": fig,
            "bank_label": fig.label(today) if fig else "",
            "books": None,
            "difference": None,
            "in_transit": 0,
            "reconcile_url": "",
            "connect_url": "" if fig else connect_url,
            "import_url": "" if fig else import_url,
        }
        if books_on:
            row["books"] = journal.reconcile_account(setup, today, items).book_cents
            if fig and start is not None and fig.on >= start:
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
    if len(rows) > 1 and known:
        by_fund = []
        for fund in funds.FUNDS:
            mine = [r["bank"].cents for r in known if r["fund"] == fund]
            if mine:
                by_fund.append({"label": funds.FUND_LABELS[fund], "cents": sum(mine)})
        total = {
            "cents": sum(r["bank"].cents for r in known),
            "by_fund": by_fund,
            "missing": len(rows) - len(known),
        }
    return {"accounts": rows, "total": total}
