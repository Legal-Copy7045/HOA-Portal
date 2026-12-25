"""Synthetic books for the demo community (D69-D71): an operating and a
reserve account, bank lines coded by rules, the prior fiscal year closed with
its year-end package, closed months this year, and last month left open with
exceptions for the treasurer to resolve. Fictional data only; run by
``seed_demo`` (oak_creek) through ``manage.py seed_demo_books``.

The past months are recorded as closed directly (a demo shortcut with each
month's real check results in its summary); a live portal closes them
through the checks (ledger.books.close).
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from core.policy import SYSTEM
from core.scoping import system_access

DEMO = "DEMO - replace"


def _months(first: datetime.date, last: datetime.date):
    from ledger.books import periods

    return periods.months_between(first, last)


@transaction.atomic  # all or nothing: a run that stopped part-way is done again
def seed(today: datetime.date | None = None, *, activity: bool = False) -> dict:
    from community import demo
    from ledger.books import close, coding, funds, journal, package, periods
    from ledger.books.models import CloseHow, LineSign, PeriodClose, PeriodKind
    from ledger.models import AccountingSetup, BankBalance, BankConnection, BankTransaction

    today = today or timezone.localdate()
    # Its own two accounts mark the demo books as seeded; another demo bank
    # account (the statement-file one in seed_demo_operations) does not.
    if BankConnection.objects.filter(
        display_name__in=("Operating checking (demo)", "Reserve savings (demo)")
    ).exists():
        return {"skipped": True}
    funds.ensure_default_categories()
    with system_access("demo books"):
        fy_now = periods.fiscal_year_of(today)
        prior_start, _prior_end = periods.year_bounds(fy_now - 1)
        start = prior_start - datetime.timedelta(days=1)
        setup = AccountingSetup.get()
        setup.opening_cash_on = start
        setup.opening_cash_cents = 2500000
        setup.save()
        board_user = _a_board_user()
        if board_user is None:
            return {"skipped": True}
        # The operating account is fed by a fictional SimpleFIN Bridge account
        # (D123); the reserve account by statement files.
        from ledger.bankfeeds.models import BankFeedFetch, FeedConnection, SimpleFINAccount

        # Its own connection, marked demo: it never reads a bank, and a
        # SimpleFIN key the reseed kept is never attached to it (D-RESEED).
        demo_feed, _ = FeedConnection.objects.get_or_create(
            credential="demo",
            removed_at=None,
            defaults={"name": "SimpleFIN (demo)", "provider": "simplefin", "demo": True},
        )
        SimpleFINAccount.objects.get_or_create(
            feed=demo_feed,
            external_id="DEMO-ACT-operating",
            defaults={
                "name": "Operating checking (demo)",
                "org_name": "Example Community Bank (fictional)",
                "last_four": "0101",
                "currency": "USD",
            },
        )
        op = BankConnection.objects.create(
            provider="simplefin",
            feed=demo_feed,
            display_name="Operating checking (demo)",
            institution_name="Example Community Bank",
            account_last_four="0101",
            external_account_id="DEMO-ACT-operating",
            last_synced_at=timezone.now(),
            created_by=board_user,
        )
        BankFeedFetch.objects.create(kind="sync", ok=True, accounts=1, code="", feed=demo_feed)
        rs = BankConnection.objects.create(
            provider="file",
            display_name="Reserve savings (demo)",
            institution_name="Example Community Bank",
            account_last_four="0202",
            created_by=board_user,
        )
        funds.save_account(
            op, fund="operating", is_primary=True, opening_balance_cents=2500000, actor=SYSTEM
        )
        funds.save_account(rs, fund="reserve", opening_balance_cents=4000000, actor=SYSTEM)
        # The board's own value wins after a reseed that kept it (D-RESEED).
        demo.fill_rule("books.reserve_monthly_cents", "50000", DEMO)
        cats = {c.key: c for c in funds.active_categories()}
        for text, sign, key in (
            ("INTEREST", LineSign.IN, "interest_income"),
            ("SERVICE CHARGE", LineSign.OUT, "bank_fees"),
            ("TRANSFER TO SAVINGS", LineSign.OUT, "transfer"),
            ("TRANSFER FROM CHECKING", LineSign.IN, "transfer"),
            ("EXAMPLE MUTUAL INS", LineSign.OUT, "insurance"),
        ):
            if key not in cats:  # a category the board switched off (D-RESEED)
                continue
            coding.save_rule(
                name=f"{text.title()} (demo)",
                contains=text,
                sign=sign,
                category=cats[key],
                actor=SYSTEM,
                apply_now=False,
            )
        # The operating budget's spending, paid from operating each month
        # (owner 2026-12-12 via the coordinator: a realistic year of activity
        # for the statements, the walk and the guides).
        # ``activity`` (the full demo, ``manage.py seed_demo_books``): owners'
        # checks and the budget's spending too; tests that make their own
        # payments leave it off.
        spending = _spending_categories(cats) if activity else {}
        for text, category in spending.items():
            coding.save_rule(
                name=f"{text.title()} (demo)",
                contains=text,
                sign=LineSign.OUT,
                category=category,
                actor=SYSTEM,
                apply_now=False,
            )
        last_month_end = today.replace(day=1) - datetime.timedelta(days=1)
        n = 0
        keys = _months(start + datetime.timedelta(days=1), last_month_end)
        if activity:
            n = _owner_payments(keys, op, board_user, n)
        this_year = periods.year_bounds(fy_now)[0]
        for key in keys:
            m_start, m_end = periods.month_bounds(key)
            rows = [
                (rs, m_end, 1800 + (m_start.month * 7), "INTEREST PAYMENT"),
                (op, m_start + datetime.timedelta(days=4), -1200, "MONTHLY SERVICE CHARGE"),
                (op, m_start + datetime.timedelta(days=14), -50000, "ONLINE TRANSFER TO SAVINGS"),
                (rs, m_start + datetime.timedelta(days=14), 50000, "TRANSFER FROM CHECKING"),
            ]
            for text, (cents, months) in SPENDING.items():
                # From this fiscal year, when the demo's owners are charged.
                if text in spending and m_start.month in months and m_start >= this_year:
                    rows.append((op, m_start + datetime.timedelta(days=19), -cents, text))
            if m_start.month in (1, 7):
                rows.append(
                    (
                        op,
                        m_start + datetime.timedelta(days=9),
                        -185000,
                        "EXAMPLE MUTUAL INS PREMIUM",
                    )
                )
            for conn, day, cents, text in rows:
                n += 1
                fed = conn.pk == op.pk
                BankTransaction.objects.create(
                    connection=conn,
                    bank_id=f"sfin:demo-{n}" if fed else f"demo-{n}",
                    posted_on=day,
                    amount_cents=cents,
                    description=text,
                    source="simplefin" if fed else "ofx",
                )
        coding.apply_rules()
        coding.auto_match()
        # Month-end balances the bank would report: the books less what is in
        # transit (the demo's deposits and checks are not on these accounts).
        last_open = keys[-1] if keys else None
        items = journal.cash_items(today)
        for key in keys:
            _m_start, m_end = periods.month_bounds(key)
            for s in funds.accounts():
                if key == last_open and s.connection_id == op.pk:
                    continue  # last month: the operating balance is still to enter
                rec = journal.reconcile_account(s, m_end, items)
                bank = rec.book_cents - rec.outstanding_in - rec.outstanding_out + rec.bank_ahead
                BankBalance.objects.create(
                    connection=s.connection,
                    as_of=m_end,
                    balance_cents=bank,
                    source="simplefin" if s.connection_id == op.pk else "ofx",
                )
        # Last month: a line nobody has coded yet.
        if last_open:
            _m_start, m_end = periods.month_bounds(last_open)
            n += 1
            BankTransaction.objects.create(
                connection=op,
                bank_id=f"sfin:demo-{n}",
                posted_on=m_end - datetime.timedelta(days=3),
                amount_cents=-4500,
                description="CHECK 1043",
                source="simplefin",
            )
        closed = 0
        for key in keys[:-1]:
            ev = close.evaluate_month(key)
            m_start, m_end = periods.month_bounds(key)
            PeriodClose.objects.create(
                kind=PeriodKind.MONTH,
                period=key,
                starts_on=m_start,
                ends_on=m_end,
                how=CloseHow.MANUAL,
                summary={**ev.summary(), "demo": True},
            )
            closed += 1
        prior = periods.year_key(fy_now - 1)
        y_start, y_end = periods.year_bounds(fy_now - 1)
        if last_open and y_end < periods.month_bounds(last_open)[0]:
            PeriodClose.objects.create(
                kind=PeriodKind.YEAR,
                period=prior,
                starts_on=y_start,
                ends_on=y_end,
                how=CloseHow.MANUAL,
                summary={"demo": True},
            )
            package.build(fy_now - 1, actor=SYSTEM, automatic=True)
        if last_open:
            close._record_run(close.evaluate_month(last_open), False)
    return {"accounts": 2, "lines": n, "closed_months": closed}


# Monthly spending from operating: bank text -> (cents, months it is paid).
SPENDING = {
    "GREENSIDE LAWN CARE (DEMO)": (75000, (4, 5, 6, 7, 8, 9, 10, 11)),
    "EXAMPLE PROPERTY MGMT (DEMO)": (40000, tuple(range(1, 13))),
    "CLEARWATER POND SERVICE (DEMO)": (50000, (3, 6, 9, 12)),
    "EXAMPLE ELECTRIC (DEMO)": (6500, tuple(range(1, 13))),
}
_SPENDING_ACCOUNTS = {
    "GREENSIDE LAWN CARE (DEMO)": ("Landscaping", "5200 Landscaping"),
    "EXAMPLE PROPERTY MGMT (DEMO)": ("Management", "5500 Management"),
    "CLEARWATER POND SERVICE (DEMO)": ("Pond and stormwater", "5100 Pond and stormwater"),
    "EXAMPLE ELECTRIC (DEMO)": ("Utilities", "5600 Utilities"),
}


def _spending_categories(cats: dict) -> dict:
    """{bank text: category} for the demo's monthly spending: the budget's
    expense accounts (5100, 5200, 5500) and utilities; a category the board
    already has for that account is used as it is."""
    from ledger.books import funds
    from ledger.books.models import GLCategory

    out = {}
    for text, (name, account) in _SPENDING_ACCOUNTS.items():
        found = GLCategory.objects.filter(account=account, active=True).first()
        if found is None:
            try:
                found = funds.save_category(
                    name=name, account=account, kind="expense", actor=SYSTEM
                )
            except funds.BooksError:
                continue  # an account number the board uses otherwise (D-RESEED)
        out[text] = found
    return out


def _owner_payments(keys: list[str], op, board_user, n: int) -> int:
    """Each month most homes pay that month's assessment by check, the checks
    deposited together and the deposit on the operating account's feed (so
    the close matches it); a few homes fall behind (the collections demo)."""
    from ledger import accounting
    from ledger import services as ledger
    from ledger.books import periods
    from ledger.models import BankTransaction, EntryKind, LedgerEntry

    for key in keys:
        m_start, m_end = periods.month_bounds(key)
        charges = (
            LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, posted_on__range=(m_start, m_end))
            .select_related("lot")
            .order_by("lot__number", "id")
        )
        ids = []
        for charge in charges:
            if charge.lot.number % 9 == 0:
                continue  # behind: the collections and aging demo
            paid = ledger.record_payment(
                lot=charge.lot,
                amount_cents=charge.amount_cents,
                received_on=m_start + datetime.timedelta(days=9),
                method="check",
                reference=f"Demo check {charge.lot.number} ({m_start:%b %Y})",
                actor=SYSTEM,
            )
            ids.append(paid.pk)
        if not ids:
            continue
        day = m_start + datetime.timedelta(days=11)
        ref = f"DEMO DEP {m_start:%Y%m}"
        batch = accounting.create_deposit(
            entry_ids=ids, deposited_on=day, bank_reference=ref, actor=board_user
        )
        n += 1
        BankTransaction.objects.create(
            connection=op,
            bank_id=f"sfin:demo-{n}",
            posted_on=day,
            amount_cents=batch.total_cents,
            description=f"DEPOSIT {ref}",
            source="simplefin",
        )
    return n


def _a_board_user():
    from community.models import BoardSeat

    seat = (
        BoardSeat.objects.active()
        .filter(person__user__isnull=False)
        .select_related("person__user")
        .first()
    )
    if seat is not None:
        return seat.person.user
    from django.contrib.auth import get_user_model

    return get_user_model().objects.order_by("id").first()
