"""Month-end and year-end close (D70, D71), as automatic as the books allow.

A scheduled task (``ledger.tasks.books_auto_close``, daily) first codes new
bank lines by the board's rules and confirms unambiguous matches, then
checks each open month in order from day ``books.close_day`` of the next
month. When every blocking check passes and ``books.auto_close`` is on, the
month closes by itself (as SYSTEM, audited). Otherwise each problem is an
exception for the treasurer, on My items and the Close page, where each one
can be resolved. Once every month of a fiscal year is closed, the year
closes the same way and the year-end package is built.

A close run's stored results carry ids, counts and amounts only, never a
bank description or a name.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from community.terms import term_text
from core import features
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from ledger.books import coding, funds, journal, periods
from ledger.books.funds import BooksError
from ledger.books.models import (
    CategoryKind,
    CloseHow,
    CloseRun,
    ExceptionAgreement,
    ExceptionNote,
    Fund,
    GLEntry,
    PeriodClose,
    PeriodKind,
)

RULE = "books.close_note"  # its approval rule (D181, core.approval_rules)


def _user(actor):
    return None if actor is SYSTEM else actor


# --- Results ----------------------------------------------------------------------------------


@dataclass
class Item:
    key: str
    title: str
    detail: str = ""
    amount_cents: int = 0
    obj: object = None  # for the page only (a bank line, an account...)
    note: ExceptionNote | None = None
    accepted: bool = False
    explainable: bool = True  # may be explained with a note instead of fixed
    money: bool = False  # a note about it is a money difference (second board member)
    show_amount: bool = True  # False when the title already says the amount (D123)
    link: str = ""  # a page that helps fix it (the reconciliation workbench)
    link_label: str = ""
    hint: str = ""
    hint_link: str = ""

    def as_json(self) -> dict:
        return {"key": self.key, "amount_cents": self.amount_cents, "accepted": self.accepted}


@dataclass
class Check:
    key: str
    title: str
    blocking: bool
    ok_text: str
    items: list[Item] = field(default_factory=list)
    skipped: str = ""
    help: str = ""
    # Finance review U2: a check that needs the books set up, while they are
    # not, reads "Not started" (neutral) instead of a green OK.
    pending: str = ""
    note: str = ""  # one plain line under the result, whatever it is

    @property
    def open_items(self) -> list[Item]:
        return [i for i in self.items if not i.accepted]

    @property
    def open_total(self) -> int:
        return sum(i.amount_cents for i in self.open_items)

    @property
    def status(self) -> str:
        if self.skipped:
            return "skip"
        if not self.open_items:
            return "pending" if self.pending else "pass"
        return "fail" if self.blocking else "warn"

    def as_json(self) -> dict:
        return {
            "key": self.key,
            "status": self.status,
            "open": len(self.open_items),
            "items": [i.as_json() for i in self.items][:200],
        }


@dataclass
class Evaluation:
    kind: str
    period: str
    starts_on: datetime.date
    ends_on: datetime.date
    checks: list[Check]
    close: PeriodClose | None
    accounts: list = field(default_factory=list)  # journal.AccountRec, months only

    @property
    def is_closed(self) -> bool:
        return self.close is not None

    @property
    def ended(self) -> bool:
        return self.ends_on < timezone.localdate()

    @property
    def blocking(self) -> int:
        return sum(len(c.open_items) for c in self.checks if c.blocking and not c.skipped)

    @property
    def warnings(self) -> int:
        return sum(len(c.open_items) for c in self.checks if not c.blocking and not c.skipped)

    @property
    def passed(self) -> bool:
        return self.blocking == 0

    @property
    def closable(self) -> bool:
        return self.passed and self.ended and not self.is_closed

    @property
    def label(self) -> str:
        if self.kind == PeriodKind.MONTH:
            return f"{self.starts_on:%B %Y}"
        return f"Fiscal year {self.period[2:]}"

    def results(self) -> list[dict]:
        return [c.as_json() for c in self.checks]

    def summary(self) -> dict:
        return {
            "checks": self.results(),
            "accounts": [a.summary() for a in self.accounts],
            "blocking": self.blocking,
            "warnings": self.warnings,
        }


# --- Notes on exceptions ------------------------------------------------------------------------


def _notes(period: str) -> dict[tuple[str, str], ExceptionNote]:
    out = {}
    for note in (
        ExceptionNote.objects.filter(period=period).order_by("id").select_related("recorded_by")
    ):
        out[(note.check_key, note.item)] = note  # the latest wins
    return out


def note_accepted(note: ExceptionNote | None) -> bool:
    if note is None:
        return False
    if not note.needs_agreement:
        return True
    return ExceptionAgreement.objects.filter(note=note).exists()


def waived_late_fee_lots(period: str) -> set[int]:
    """Lot ids whose late fee for the month was waived on Month close (U1:
    "Post all" leaves them out)."""
    return {
        int(item[4:])
        for (check, item), note in _notes(period).items()
        if check == "late_fees" and item.startswith("lot:") and note_accepted(note)
    }


# Checks whose agreed note stands at later closes while the amount is the
# same (0.122.0 review BUG-003): a closed month's difference is about that
# month, not the month being closed, so it is not asked again every month.
CARRY_FORWARD = {"closed_unchanged"}


def _carried(check_key: str, item_key: str, amount_cents: int, period: str):
    """The newest accepted note from an earlier month for the same item and
    amount, or None."""
    for note in (
        ExceptionNote.objects.filter(
            check_key=check_key, item=item_key, amount_cents=amount_cents, period__lt=period
        )
        .order_by("-period", "-id")
        .select_related("recorded_by")
    ):
        if note_accepted(note):
            return note
    return None


def _month_only(item_key: str) -> str:
    """A carried item's key as notes made before 0.126.0 named it: the month
    without the fingerprint of what moved ("drift:2026-10")."""
    return item_key.rsplit(":", 1)[0] if item_key.count(":") == 2 else item_key


def _explain(check: Check, notes: dict, period: str = "") -> Check:
    for item in check.items:
        note = notes.get((check.key, item.key))
        if note is None and check.key in CARRY_FORWARD:
            # A note recorded this month before 0.126.0 named the month only;
            # it still stands this month while the amount is the same.
            note = notes.get((check.key, _month_only(item.key)))
        if note is None and period and check.key in CARRY_FORWARD and item.explainable:
            note = _carried(check.key, item.key, item.amount_cents, period)
        if note is None or not item.explainable:
            continue
        if item.money and note.amount_cents != item.amount_cents:
            continue  # the difference changed since it was explained
        item.note = note
        item.accepted = note_accepted(note)
    return check


def record_note(
    *,
    period: str,
    check_key: str,
    item: str,
    reason: str,
    amount_cents: int = 0,
    actor,
    request=None,
) -> ExceptionNote:
    """Explain an exception. A note the manager records needs a board
    member's agreement to count; so does a board member's money difference
    at the High security level (at Medium and Low the closer's own note
    suffices, D111)."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BooksError("Say what the difference is and why it is right.")
    if check_key not in CHECK_KEYS:
        raise BooksError("Choose the exception to explain.")
    if check_key == "late_fees":
        require(actor, "books.waive_late_fee")
        _refuse_own_lot(actor, item, request)
    else:
        require(actor, "books.difference")
    from core import approval_rules

    money = amount_cents != 0
    # Its approval rule (D181): by default a second board member at High, the
    # closer's own note at Medium and Low; a manager's note always.
    needs = (money and approval_rules.needs_second(RULE)) or not can(
        actor, "books.difference_agree"
    )
    if check_key == "late_fees":
        needs = False  # a board decision not to charge the fee
    alone = ""
    if money and not needs and check_key != "late_fees":
        # The closer's own note is enough: always with a check, and recorded (#589).
        alone = approval_rules.starter_alone(
            RULE,
            actor,
            request,
            is_starter=True,
            error=BooksError,
            words="Another board member must agree with a difference you note.",
        )
    with transaction.atomic():
        note = ExceptionNote.objects.create(
            period=period[:8],
            check_key=check_key,
            item=(item or "")[:40],
            amount_cents=int(amount_cents),
            reason=reason[:2000],
            needs_agreement=needs,
            recorded_by=actor,
        )
        if alone:
            approval_rules.record_alone(
                RULE, actor, request, "books.difference_note", note, basis=alone
            )
    record_event(
        "books.exception_noted",
        actor=actor,
        request=request,
        target=note,
        metadata={
            "period": note.period,
            "check": check_key,
            "item": note.item,
            "amount_cents": note.amount_cents,
            "needs_agreement": needs,
        },
    )
    return note


def agree(note: ExceptionNote, *, actor, request=None) -> ExceptionAgreement:
    """A board member other than the one who noted it agrees (in initial
    setup mode, D112, the one who noted it with a fresh second factor)."""
    from core import approval_rules

    require(actor, "books.difference_agree")
    alone = ""
    if note.recorded_by_id == actor.pk:
        alone = approval_rules.alone(RULE, actor, request, started_at=note.recorded_at)
        if not alone:
            raise BooksError(
                approval_rules.refusal(
                    RULE, "Another board member must agree with a difference you noted."
                )
            )
    if not note.needs_agreement:
        raise BooksError("This note needs no agreement.")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ExceptionNote, note.pk)
        note = ExceptionNote.objects.get(pk=note.pk)
        if ExceptionAgreement.objects.filter(note=note).exists():
            raise BooksError("Already agreed.")
        agreement = ExceptionAgreement.objects.create(note=note, agreed_by=actor)
        if alone:
            approval_rules.record_alone(
                RULE, actor, request, "books.difference_agree", note, basis=alone
            )
    record_event(
        "books.exception_agreed",
        actor=actor,
        request=request,
        target=note,
        metadata={
            "period": note.period,
            "check": note.check_key,
            "amount_cents": note.amount_cents,
        },
    )
    return agreement


def pending_agreements(user=None) -> list[ExceptionNote]:
    qs = ExceptionNote.objects.filter(needs_agreement=True, agreement__isnull=True)
    if user is not None:
        qs = qs.exclude(recorded_by=user)
    closed = periods.standing_closes()
    return [n for n in qs.order_by("recorded_at") if n.period not in closed]


def _refuse_own_lot(actor, item: str, request) -> None:
    from community.models import Lot
    from core import conflicts

    if not item.startswith("lot:"):
        raise BooksError("Choose the home whose late fee is waived.")
    with system_access("books: waiver lot"):
        lot = Lot.objects.filter(pk=int(item[4:] or 0)).first()
    if lot is None:
        raise BooksError("Choose the home whose late fee is waived.")
    conflicts.refuse(
        actor, lot, area="ledger", action="waive_late_fee", request=request, error=BooksError
    )


# --- Statement balance typed by the treasurer -----------------------------------------------


def enter_balance(connection, *, as_of: datetime.date, balance_cents: int, actor, request=None):
    """The bank statement's ending balance, when the feed or file did not
    give it (D70)."""
    from ledger.models import BankBalance, BankTransactionSource

    require(actor, "books.balance")
    if as_of > timezone.localdate():
        raise BooksError("A statement balance cannot be in the future.")
    periods.refuse_closed(as_of, error=BooksError, what="That statement date")
    if funds.setup_for(connection.pk) is None:
        raise BooksError("Put this bank account in the books first.")
    row = BankBalance.objects.create(
        connection=connection,
        as_of=as_of,
        balance_cents=int(balance_cents),
        source=BankTransactionSource.ENTERED,
    )
    record_event(
        "books.balance_entered",
        actor=_user(actor),
        request=request,
        target=connection,
        metadata={"connection_id": connection.pk, "as_of": as_of.isoformat()},
    )
    return row


# --- Matching into a closed month ----------------------------------------------------------------


def refuse_match_into_closed(line, item_on, *, returned: int = 0, error=ValueError) -> None:
    """A match decides which bank account holds an item: once a month is
    closed, its items stay in the account they were in (D70). ``returned``: the entry of a
    returned payment, which is where its deposit is until it has a match of its own."""
    p = funds.primary()
    here = _returned_in(returned) if returned else p and p.connection_id
    if here is None or line.connection_id == here:
        if periods.is_closed(line.posted_on):
            raise error("This bank line is in a closed month.")
        return
    if periods.is_closed(item_on) or periods.is_closed(line.posted_on):
        raise error(
            f"That item is in a closed month: it stays in {'its' if returned else 'the primary'} "
            "account. Post a "
            "correction in the open month instead."
        )


def undo_moves_closed_item(match) -> bool:
    """Undoing a match puts its item back in the primary account (a returned
    payment: where its deposit is). An item of a closed month would move there
    after its reports were closed (D70)."""
    from ledger.bankfeeds.matching import item_date

    if match.kind == "returned":
        if not _returned_moves(match.object_id):
            return False
    else:
        p = funds.primary()
        if p is None or match.transaction.connection_id == p.connection_id:
            return False
        if funds.setup_for(match.transaction.connection_id) is None:
            return False  # not in the books: the item is in the primary one already
    on = item_date(match.kind, match.object_id)
    return on is not None and periods.is_closed(on)


def _returned_in(entry_id: int) -> int | None:
    from ledger.books.journal import cash_locator
    from ledger.models import LedgerEntry

    with system_access("bank matching: where a returned payment is"):
        entry = LedgerEntry.objects.get(pk=entry_id)
    return cash_locator().entry_connection(entry)


def _returned_moves(entry_id: int) -> bool:
    """Whether a returned payment is in another account without its own match."""
    from ledger.books.journal import cash_locator
    from ledger.models import LedgerEntry

    with system_access("bank matching: where a returned payment is"):
        entry = LedgerEntry.objects.get(pk=entry_id)
    locate = cash_locator()
    now = locate.entry_connection(entry)
    locate.matched.pop(("returned", entry_id), None)
    return locate.entry_connection(entry) != now


# --- The month checks ---------------------------------------------------------------------------

CHECK_KEYS = {
    "setup",
    "previous",
    "bank_lines",
    "bank_balance",
    "reconciliation",
    "assessments",
    "late_fees",
    "undeposited",
    "payouts",
    "transfers",
    "funds",
    "stale_checks",
    "reserve_contribution",
    "closed_unchanged",  # finance review F7
    # year
    "months",
    "budget",
    "statements",
    "reserve_activity",
    "vendor_1099",
    "tax_tests",
    "allowance",  # finance review F13
}


LEFT_OUT = "account-left-out:"


def accounts_left_out(setup: Check | None) -> int:
    """How many bank accounts are missing from books that are otherwise set
    up (0: something else is missing too, or nothing is)."""
    left = setup.open_items if setup else []
    return len(left) if all(i.key.startswith(LEFT_OUT) for i in left) else 0


def _setup_check() -> Check:
    check = Check(
        "setup",
        "The books are set up",
        True,
        "Start date, bank accounts, funds and opening balances are recorded.",
    )
    url = reverse("books_accounts")
    if funds.books_start() is None:
        check.items.append(
            Item(
                "start",
                "Record the books' start date and opening balance",
                "Accounting → Setup: the date the books start from.",
                obj=reverse("accounting") + "?tab=setup",
                explainable=False,
            )
        )
    setups = funds.accounts()
    if not setups:
        check.items.append(
            Item(
                "accounts",
                "Put the association's bank accounts in the books",
                "Each account the association has, with its fund and its balance on the "
                "start date. The accounts come from the bank feed.",
                obj=url,
                explainable=False,
            )
        )
    elif not any(s.is_primary for s in setups):
        check.items.append(
            Item(
                "primary",
                "Choose the primary operating account",
                "Where deposits, Stripe payouts and checks are, unless matched elsewhere.",
                obj=url,
                explainable=False,
            )
        )
    for s in setups:
        if s.opening_balance_cents is None:
            check.items.append(
                Item(
                    f"account:{s.connection_id}",
                    f"{s.connection.label}: opening balance missing",
                    "Its balance on the books' start date.",
                    obj=url,
                    explainable=False,
                )
            )
    from ledger.bankfeeds.services import connections

    in_books = {s.connection_id for s in setups}
    for conn in connections():
        if conn.pk not in in_books:
            check.items.append(
                Item(
                    f"{LEFT_OUT}{conn.pk}",
                    f"{conn.label} is not in the books",
                    "Choose its fund (operating or reserve).",
                    obj=url,
                    explainable=False,
                )
            )
    return check


def _months_open_before(key: str) -> list[str]:
    first = funds.first_month()
    if first is None:
        return []
    start, _ = periods.month_bounds(key)
    closed = periods.standing_closes()
    return [
        k
        for k in periods.months_between(first, start - datetime.timedelta(days=1))
        if k not in closed
    ]


def _bank_line_check(end: datetime.date) -> Check:
    check = Check(
        "bank_lines",
        "Every bank line is matched or coded",
        True,
        "Each line on every account is matched (deposit, payout, check, vendor payment) or "
        "coded to a category.",
        help="Code the line to a category, or match it on the Bank feed page. A rule codes "
        "lines like it by itself from now on.",
    )
    for line in coding.unhandled_lines(through=end):
        check.items.append(
            Item(
                f"line:{line.pk}",
                f"{line.posted_on:%b %-d} · {line.connection.label}",
                line.description,
                amount_cents=line.amount_cents,
                obj=line,
                explainable=False,
            )
        )
    return check


def _reconciliation_checks(end: datetime.date) -> tuple[Check, Check, list]:
    balance = Check(
        "bank_balance",
        "The bank's balance at month end is known",
        True,
        "Each account's ending balance came from the feed or the statement file.",
        help="Import the month's statement file (OFX/QFX carries the balance), sync the feed, "
        "or type the statement's ending balance.",
    )
    rec = Check(
        "reconciliation",
        "Each account reconciles to the bank",
        True,
        "Bank balance plus items in transit equals the books for every account.",
        help="A difference usually means a missing bank line or a wrong opening balance. A "
        "known difference can be explained; a second board member must agree.",
    )
    recs = []
    items = journal.cash_items(max(timezone.localdate(), end))
    for setup in funds.accounts():
        r = journal.reconcile_account(setup, end, items)
        recs.append(r)
        if r.bank_cents is None:
            balance.items.append(
                Item(
                    f"account:{setup.connection_id}",
                    f"{setup.connection.label}: enter the balance on {end:%B %-d, %Y}",
                    "A statement file brought a line after the bank feed read the balance, and "
                    "it isn't sure whether that balance includes it. The bank's next balance "
                    "can settle it, or enter the one on the statement."
                    if r.bank_unsure
                    else "No balance from the feed or a statement file for that day.",
                    obj=setup,
                    explainable=False,
                )
            )
        elif r.difference:
            from ledger.books import workbench

            gap = workbench.opening_gap(setup)
            rec.items.append(
                Item(
                    f"account:{setup.connection_id}",
                    f"{setup.connection.label}: {workbench.direction(r.difference)}",
                    f"Bank {format_cents(r.bank_cents)}, books {format_cents(r.book_cents)}, "
                    f"in transit {format_cents(r.outstanding_in + r.outstanding_out)}.",
                    amount_cents=r.difference,
                    obj=setup,
                    money=True,
                    show_amount=False,
                    link=reverse("books_workbench", args=[setup.connection_id])
                    + f"?period={periods.month_key(end)}",
                    link_label="Find the difference",
                    hint="The difference equals the gap between the books' opening balance and "
                    "the bank's balance at the books' start: the opening balance may be wrong."
                    if gap is not None and gap == r.difference
                    else "",
                    hint_link=reverse("books_accounts"),
                )
            )
    return balance, rec, recs


def _assessment_check(key: str) -> Check:
    from community import owned_homes
    from community.models import Lot
    from ledger.models import EntryKind, LedgerEntry
    from ledger.services import _prorate_on, first_owner_start

    check = Check(
        "assessments",
        term_text("The month's {terms} are posted"),
        True,
        term_text("Every home has the month's {term}."),
    )
    from ledger.dues import amount_for

    year, month = (int(x) for x in key.split("-")[:2])
    if not amount_for(year, month):
        check.skipped = term_text("No monthly {term} amount is set.")
        return check
    start, _ = periods.month_bounds(key)
    books = funds.books_start()
    if books is not None and start <= books:
        check.skipped = "Before the books' start."
        return check
    with system_access("books: assessments posted"):
        posted = set(
            LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=key).values_list(
                "lot_id", flat=True
            )
        )
        # Only the homes the posting charges (D175): one with no owner on the 1st is not,
        # unless its first owner's days are.
        owned, others = owned_homes.split(Lot.objects.order_by("pk"), start)
        missing = [x for x in owned if x.pk not in posted]
        if _prorate_on():
            missing += [
                x
                for x in others
                if x.pk not in posted and first_owner_start(x.pk, year, month) is not None
            ]
    if missing:
        check.items.append(
            Item(
                "",
                term_text(f"{len(missing)} home(s) without the {{term}} for {start:%B %Y}"),
                term_text("Post the month's {terms} on Owner accounts."),
                obj=reverse("ledger_home"),
                explainable=False,
            )
        )
    return check


def late_fee_rows(period: str, on_the_way: list | None = None) -> tuple[list[dict], int]:
    """(the homes late at the month's end that still are today, how many of
    the late ones no longer are). The check and "Post all" read this one list,
    so what is asked for is what can be posted: a home that has paid since, or
    has a payment plan now, owes no fee and never holds the month open.
    ``on_the_way``, a list, is given the homes that paid in time by bank."""
    from ledger.services import late_fee_candidates

    start, end = periods.month_bounds(period)
    today = timezone.localdate()
    # Before the month's end, only homes already past the grace days.
    rows = late_fee_candidates(
        year=start.year, month=start.month, on=min(today, end), on_the_way=on_the_way
    )
    if not rows or today <= end:
        return rows, 0
    still = {
        r["lot"].pk: r for r in late_fee_candidates(year=start.year, month=start.month, on=today)
    }
    # Today's amount: part of the month may have been paid since.
    due = [still[r["lot"].pk] for r in rows if r["lot"].pk in still]
    return due, len(rows) - len(due)


def _late_fee_check(key: str) -> Check:
    from ledger.services import late_fee_cited

    check = Check(
        "late_fees",
        "Late fees due under the rules are posted or waived",
        True,
        "No home has an unpaid month past the grace period without its late fee.",
        help="Post the late fees, or waive one with the reason (a board decision).",
    )
    if not rule("late_fee.cents") or not settings.LEDGER_LATE_FEES_ENABLED:
        check.skipped = "No late fee is set."
        return check
    if not late_fee_cited():
        check.skipped = "The late fee names no board resolution, so none is charged."
        return check
    on_the_way: list[str] = []
    rows, settled = late_fee_rows(key, on_the_way)
    if settled:
        _start, end = periods.month_bounds(key)
        homes = "1 home was" if settled == 1 else f"{settled} homes were"
        check.note = (
            f"{homes} late on {end:%B %-d} and owe{'s' if settled == 1 else ''} no late fee now: "
            "paid since, on a payment plan, or not to be charged one."
        )
    if on_the_way:
        waiting = (
            f" Paid in time by bank payment, cleared or still on its way: {', '.join(on_the_way)}. "
            "No late fee is due unless the bank refuses the payment: the home is then listed here, "
            "or, once this month is closed, under Late this month on Owner accounts."
        )
        check.help += waiting
        check.ok_text += waiting
    for row in rows:
        check.items.append(
            Item(
                f"lot:{row['lot'].pk}",
                row["lot"].label,
                f"{format_cents(row['balance_cents'])} of the month still unpaid",
                amount_cents=rule("late_fee.cents"),
                obj=row["lot"],
            )
        )
    return check


def _undeposited_check(end: datetime.date) -> Check:
    from ledger.accounting import undeposited_payments

    days = int(rule("books.undeposited_days") or 5)
    check = Check(
        "undeposited",
        f"No payment waits more than {days} days to be deposited",
        True,
        "Every check or cash payment received is in a deposit.",
        help="Record the deposit on the Accounting page.",
    )
    limit = end - datetime.timedelta(days=days)
    start = funds.books_start() or datetime.date(1900, 1, 1)
    for e in undeposited_payments():
        if start < e.posted_on <= limit:
            check.items.append(
                Item(
                    f"entry:{e.pk}",
                    f"{e.posted_on:%b %-d} · {e.lot.label}",
                    e.reference or "Payment",
                    amount_cents=-e.amount_cents,
                    obj=reverse("accounting"),
                )
            )
    return check


def _payout_check(start: datetime.date, end: datetime.date) -> Check:
    from ledger.bankfeeds.matching import active_matches
    from payments.sync import payouts_for_matching

    check = Check(
        "payouts",
        "Stripe payouts arrived and are matched",
        True,
        "Every payout due in the month reached the bank and is matched to its line.",
        help="Match the payout on the Bank feed page. A payout Stripe has not paid yet "
        "appears here until it arrives.",
    )
    rows = [
        p for p in payouts_for_matching(start, end) if p["status"] not in ("failed", "canceled")
    ]
    if not rows:
        check.skipped = "No Stripe payouts this month."
        return check
    matched = set(active_matches().filter(kind="payout").values_list("object_id", flat=True))
    for p in rows:
        if p["id"] in matched:
            continue
        what = "not arrived yet" if p["status"] != "paid" else "not matched to a bank line"
        check.items.append(
            Item(
                f"payout:{p['id']}",
                f"Payout of {p['arrival_date']:%b %-d}: {what}",
                p["payout_id"],
                amount_cents=p["amount_cents"],
                obj=reverse("bank_feed"),
                money=True,
            )
        )
    return check


TRANSFER_DAYS = 5


def _transfer_check(start: datetime.date, end: datetime.date) -> Check:
    check = Check(
        "transfers",
        "Transfers between the association's accounts have both sides",
        True,
        "Each transfer out of one account is matched by the same amount into another.",
        help="Code the other account's line as a transfer too. A transfer still in transit "
        "at month end can be explained.",
    )
    entries = list(
        GLEntry.objects.filter(
            category__kind=CategoryKind.TRANSFER,
            reverses__isnull=True,
            reversed_by__isnull=True,
            posted_on__gte=start - datetime.timedelta(days=TRANSFER_DAYS),
            posted_on__lte=end + datetime.timedelta(days=TRANSFER_DAYS),
        ).select_related("transaction__connection")
    )
    used: set[int] = set()
    for g in sorted(entries, key=lambda x: (x.posted_on, x.pk)):
        if g.pk in used:
            continue
        other = next(
            (
                o
                for o in entries
                if o.pk not in used
                and o.pk != g.pk
                and o.amount_cents == -g.amount_cents
                and o.transaction.connection_id != g.transaction.connection_id
                and abs((o.posted_on - g.posted_on).days) <= TRANSFER_DAYS
            ),
            None,
        )
        if other is not None:
            used |= {g.pk, other.pk}
            continue
        if start <= g.posted_on <= end:
            check.items.append(
                Item(
                    f"gl:{g.pk}",
                    f"{g.posted_on:%b %-d} · {g.transaction.connection.label}",
                    "Transfer with no matching line on another account",
                    amount_cents=g.amount_cents,
                    obj=g,
                    money=True,
                )
            )
    return check


@internal("books: fund_positions")
def fund_positions(as_of: datetime.date, basis: str | None = None) -> dict[str, dict]:
    """Each fund's cash and balance at the end of ``as_of`` (from the books),
    the balance on the official basis of that fiscal year unless ``basis``
    says otherwise (D138); cash is the same on both bases."""
    from ledger.books import basis as basis_mod

    b = journal.balances_as_of(as_of, basis_mod.clean(basis) or basis_mod.official_for(as_of))
    cash_accounts = {s.gl_account for s in funds.accounts()}
    out = {}
    for fund in funds.FUNDS:
        assets = b.by_kind(funds.ASSET, fund)
        out[fund] = {
            "cash": sum(v for a, v in assets.items() if a in cash_accounts),
            "balance": b.total(funds.ASSET, fund) + b.total(funds.LIABILITY, fund),
            # What other funds owe this one, less what it owes them (due to /
            # due from and loans between funds; finance review F3).
            "between": sum(b.net.get((fund, a), 0) for a in funds.INTERFUND_BALANCE_ACCOUNTS),
        }
    return out


def books_in_use() -> bool:
    """The books are switched on and set up (a start date)."""
    return features.enabled("books") and funds.books_start() is not None


@internal("books: closed_fund_positions")
def closed_fund_positions() -> tuple[datetime.date, dict[str, dict]] | None:
    """(last day of the last closed month, ``fund_positions`` then), or None
    while the books are not in use or no month is closed. Other areas (the
    cash-flow forecast, the owners' finance summary) read fund balances here."""
    if not books_in_use():
        return None
    key = periods.last_closed_month()
    if key is None:
        return None
    _start, end = periods.month_bounds(key)
    return end, fund_positions(end)


def _fund_check(end: datetime.date) -> Check:
    check = Check(
        "funds",
        "No fund is below zero",
        True,
        "The operating and reserve funds' cash and balances are zero or more.",
        help="A fund below zero means money was spent from the wrong fund or an entry is "
        "missing. If it is right (a board-approved loan between funds), explain it.",
    )
    for fund, pos in fund_positions(end).items():
        label = funds.FUND_LABELS[fund]
        if pos["cash"] < 0:
            check.items.append(
                Item(
                    f"fund:{fund}:cash",
                    f"{label}: cash is {format_cents(pos['cash'])}",
                    amount_cents=pos["cash"],
                    money=True,
                )
            )
        if pos["balance"] < 0:
            check.items.append(
                Item(
                    f"fund:{fund}",
                    f"{label}: balance is {format_cents(pos['balance'])}",
                    amount_cents=pos["balance"],
                    money=True,
                )
            )
    return check


def _stale_check(end: datetime.date) -> Check:
    from ledger import disbursements
    from ledger.bankfeeds.matching import active_matches, matched_ids
    from ledger.bankfeeds.settle import undone_payment_ids
    from operations.models import InvoicePayment
    from operations.vendor_checks import cleared_by_hand, voided_payment_ids

    days = int(rule("books.stale_check_days") or 90)
    check = Check(
        "stale_checks",
        f"No check is outstanding more than {days} days",
        False,
        "Every check written has cleared the bank, or is recent.",
        help="Ask the payee; Pennsylvania's unclaimed property law applies to long-uncashed "
        "checks. A warning: it does not stop the close.",
    )
    start = funds.books_start() or datetime.date(1900, 1, 1)
    limit = end - datetime.timedelta(days=days)
    refunds = disbursements.outstanding_checks(start, end)
    paid = matched_ids("check", [c.pk for c in refunds])
    for c in refunds:
        if c.issued_on <= limit and not c.cleared_on and c.pk not in paid:
            check.items.append(
                Item(
                    f"check:{c.pk}",
                    f"Check #{c.number} of {c.issued_on:%b %-d, %Y}",
                    c.lot_label,
                    amount_cents=-c.amount_cents,
                )
            )
    matched = set(active_matches().filter(kind="payment").values_list("object_id", flat=True))
    matched |= undone_payment_ids()  # taken back whole: nothing will clear (D-BILL-SETTLE)
    matched |= voided_payment_ids() | cleared_by_hand(end)
    for p in InvoicePayment.objects.filter(
        paid_on__gt=start, paid_on__lte=limit, method="check"
    ).select_related("invoice__vendor"):
        if p.pk not in matched:
            check.items.append(
                Item(
                    f"payment:{p.pk}",
                    f"Check to {p.invoice.vendor.name} of {p.paid_on:%b %-d, %Y}",
                    p.reference,
                    amount_cents=-p.amount_cents,
                )
            )
    return check


def monthly_reserve_cents() -> int:
    value = rule("books.reserve_monthly_cents")
    if value:
        return int(value)
    from ledger.models import ReservePlanSettings

    return max(0, ReservePlanSettings.get().annual_contribution_cents or 0) // 12


def _reserve_check(start: datetime.date, end: datetime.date) -> Check:
    """0.111.0 (D-RESERVE-DUE, owner 2026-12-15): the month's budgeted reserve
    contribution is recorded as due to the reserve while the cash stays in
    operating until the sweep; nothing is transferred monthly. A warning when
    the month's due is not recorded yet, or when operating is using the
    reserve's money."""
    from ledger import reserve_due
    from ledger.models import ReserveDue, ReserveDueKind

    check = Check(
        "reserve_contribution",
        "The month's reserve contribution is recorded as due to the reserve",
        False,
        "The budgeted reserve contribution is owed to the reserve and held in operating until "
        "the November sweep moves it.",
        help="The portal records it the day after the month ends (Declaration §8.7: the "
        "reserve the board determines). If operating has spent the reserve's money, the sweep "
        "repays it, or the board records a loan between funds. A warning: it does not stop the "
        "close.",
    )
    if not any(s.fund == Fund.RESERVE for s in funds.accounts()):
        check.skipped = "No reserve account is set."
        return check
    month = datetime.date(start.year, start.month, 1)
    planned = next(
        (
            c
            for first, c, _b in reserve_due.budget_months(periods.fiscal_year_of(start))
            if first == month
        ),
        0,
    )
    if not planned:
        check.skipped = "No reserve contribution is budgeted for the month."
        return check
    if not ReserveDue.objects.filter(kind=ReserveDueKind.ACCRUED, month=month).exists():
        check.items.append(
            Item(
                "",
                f"{format_cents(planned)} for {month:%B %Y} not recorded as due yet",
                amount_cents=planned,
            )
        )
    _owed, short = reserve_due.operating_short()
    if short:
        check.items.append(
            Item(
                "reserve_due_short",
                f"Operating is using {format_cents(short)} of the reserve's money",
                "to be repaid by the November sweep, or recorded as a loan between funds",
                amount_cents=short,
            )
        )
    return check


def _reversal_check(start: datetime.date, end: datetime.date) -> Check:
    """D123: a requested reversal of a statement import with lines in the
    month is decided before the month closes."""
    from ledger.bankfeeds.reversal import open_requests

    check = Check(
        "reversals",
        "No statement import reversal is waiting",
        True,
        "Every requested reversal of an imported statement is decided.",
        help="A board member reverses the import, or refuses the request, on the import's "
        "page. After a reversal the right statement is imported.",
    )
    for req in open_requests():
        b = req.batch
        if b.first_date and b.last_date and b.first_date <= end and b.last_date >= start:
            check.items.append(
                Item(
                    f"reversal:{req.pk}",
                    f"Reversal requested for an import into {b.connection.label}",
                    req.reason[:60],
                    obj=reverse("bank_import_review", args=[b.statement_id]),
                    explainable=False,
                )
            )
    if not check.items:
        check.skipped = "No reversal requested."
    return check


def _journal_check(start: datetime.date, end: datetime.date) -> Check:
    """0.54.0: an adjusting journal entry dated in the month is decided first."""
    from ledger.books.adjustments import close_check

    return close_check(start, end)


def _closed_unchanged_check() -> Check:
    """Finance review F7: every closed month is as it closed."""
    from ledger.books import closed_figures

    return closed_figures.drift_check()


@internal("books: evaluate_month")
def evaluate_month(key: str) -> Evaluation:
    start, end = periods.month_bounds(key)
    notes = _notes(key)
    standing = periods.standing_closes()
    previous = Check(
        "previous",
        "Earlier months are closed",
        True,
        "Months close in order.",
    )
    for k in _months_open_before(key):
        s, _e = periods.month_bounds(k)
        previous.items.append(Item(k, f"{s:%B %Y} is not closed", obj=k, explainable=False))
    balance, rec, recs = _reconciliation_checks(end)
    checks = [
        _setup_check(),
        previous,
        _bank_line_check(end),
        balance,
        rec,
        _assessment_check(key),
        _late_fee_check(key),
        _undeposited_check(end),
        _payout_check(start, end),
        _transfer_check(start, end),
        _fund_check(end),
        _stale_check(end),
        _reserve_check(start, end),
        _reversal_check(start, end),
        _journal_check(start, end),
        _closed_unchanged_check(),
    ]
    if end.month == periods.year_bounds(periods.fiscal_year_of(end))[1].month:
        # Finance review F13: the allowance is set before the year's last
        # month closes, so its adjusting entry can be dated the year end.
        from ledger.books import allowance

        checks.append(allowance.check(periods.fiscal_year_of(end)))
    checks = [_explain(c, notes, key) for c in checks]
    _mark_waiting_for_setup(checks)
    return Evaluation(PeriodKind.MONTH, key, start, end, checks, standing.get(key), recs)


# The checks that read the books (bank accounts, coded lines, fund cash): with
# nothing set up they have nothing to find, which is not the same as "OK".
NEEDS_BOOKS = frozenset(
    {
        "bank_lines",
        "bank_balance",
        "reconciliation",
        "transfers",
        "funds",
        "stale_checks",
        "reserve_contribution",
    }
)
NOT_STARTED = "Not checked yet: set up the books first."


def _mark_waiting_for_setup(checks: list[Check]) -> None:
    setup = next((c for c in checks if c.key == "setup"), None)
    if setup is None or not setup.open_items:
        return
    for c in checks:
        if c.key in NEEDS_BOOKS and not c.skipped and not c.open_items:
            c.pending = NOT_STARTED


# --- The year checks ----------------------------------------------------------------------------


@internal("books: evaluate_year")
def evaluate_year(fiscal_year: int) -> Evaluation:
    from ledger.books import statements
    from ledger.models import Budget, BudgetStatus

    key = periods.year_key(fiscal_year)
    start, end = periods.year_bounds(fiscal_year)
    notes = _notes(key)
    months = Check("months", "Every month of the year is closed", True, "All twelve months closed.")
    closed = periods.standing_closes()
    first = funds.first_month()
    for k in periods.year_months(fiscal_year):
        s, e = periods.month_bounds(k)
        if first is None or e < first:
            continue
        if k not in closed:
            months.items.append(Item(k, f"{s:%B %Y} is not closed", obj=k, explainable=False))
    budget = Check(
        "budget",
        "An adopted budget to compare with",
        False,
        "Budget against actual is computed for the year.",
        help="Without an adopted budget the statements show actual figures only.",
    )
    if not Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).exists():
        budget.items.append(Item("", f"No adopted budget for {fiscal_year}"))
    sheet = Check(
        "statements",
        "The statements balance",
        True,
        "Assets less liabilities equal each fund's balance, on the year's official basis (D138).",
    )
    reserve = Check(
        "reserve_activity",
        "Reserve activity reconciles",
        True,
        "The reserve fund's cash in the books equals its bank accounts' reconciled balances.",
    )
    if first is not None and end >= first:
        from ledger.books import basis as basis_mod

        official = basis_mod.official_basis(fiscal_year)
        # Both bases must balance; the official one is named first (D138).
        for basis in sorted(basis_mod.BASES, key=lambda x: x != official):
            bs = statements.balance_sheet(end, basis)
            for fund, f in bs["funds"].items():
                if f["assets"] - f["liabilities"] != f["fund_balance"]:
                    sheet.items.append(
                        Item(
                            f"fund:{fund}" + ("" if basis == official else f":{basis}"),
                            f"{funds.FUND_LABELS.get(fund, fund)} does not balance "
                            f"({basis_mod.LABELS[basis].lower()})",
                            amount_cents=f["assets"] - f["liabilities"] - f["fund_balance"],
                            explainable=False,
                        )
                    )
        positions = fund_positions(end)
        items = journal.cash_items(max(timezone.localdate(), end))
        reserve_book = sum(
            journal.reconcile_account(s, end, items).book_cents
            for s in funds.accounts()
            if s.fund == Fund.RESERVE
        )
        if reserve_book != positions[Fund.RESERVE]["cash"]:
            reserve.items.append(
                Item(
                    "fund:reserve",
                    "Reserve cash in the books differs from its accounts",
                    amount_cents=positions[Fund.RESERVE]["cash"] - reserve_book,
                    money=True,
                )
            )
    vendors = Check(
        "vendor_1099",
        "1099 totals are ready",
        True,
        "Vendors paid at or over the 1099 threshold have a W-9 on file.",
        help="Get the vendor's W-9 and check W-9 on file on the vendor, or explain (for "
        "example a corporation that needs no 1099).",
    )
    from ledger.books import tax as tax_docs

    for row in tax_docs.vendor_1099s(end.year):
        if not row["w9"]:
            vendors.items.append(
                Item(
                    f"vendor:{row['vendor'].pk}",
                    f"{row['vendor'].name}: W-9 missing",
                    amount_cents=row["total_cents"],
                )
            )
    from ledger.books import tax

    tax_check = Check(
        "tax_tests",
        "The association qualifies to file Form 1120-H",
        True,
        "At least 60% of gross income is exempt-function income, at least 90% of spending "
        "is on association property and at least 85% of the lots are for residences "
        "(IRC § 528(c); Treas. Reg. § 1.528-4).",
        help="A failed test means Form 1120 may be needed instead of Form 1120-H: ask the tax "
        "preparer, then explain with their advice.",
    )
    w = tax.form_1120h(fiscal_year) if first is not None and end >= first else None
    # 0.125 review BUG-005: a board that records Form 1120 has nothing to explain here.
    if w is not None and w["choice"]["key"] == "1120h":
        if not w["sixty"]["passes"]:
            tax_check.items.append(
                Item(
                    "sixty",
                    f"60% test fails ({w['sixty']['percent']}% exempt-function "
                    "income): Form 1120 may be needed",
                )
            )
        if not w["ninety"]["passes"]:
            tax_check.items.append(
                Item(
                    "ninety",
                    f"90% test fails ({w['ninety']['percent']}% on association "
                    "property): Form 1120 may be needed",
                )
            )
        if not w["eighty_five"]["passes"]:
            tax_check.items.append(
                Item(
                    "eighty_five",
                    f"85% test fails ({w['eighty_five']['percent']}% of lots for "
                    "residences): Form 1120 may be needed",
                )
            )
    from ledger.books import allowance

    checks = [
        _explain(c, notes)
        for c in (
            months,
            sheet,
            reserve,
            budget,
            vendors,
            tax_check,
            allowance.check(fiscal_year),  # finance review F13 (a reminder)
        )
    ]
    return Evaluation(
        PeriodKind.YEAR, key, start, end, checks, periods.standing_closes(PeriodKind.YEAR).get(key)
    )


# --- Closing ------------------------------------------------------------------------------------


def close_month(key: str, *, actor, how=CloseHow.MANUAL, request=None) -> PeriodClose:
    if actor is not SYSTEM:
        require(actor, "books.close")
    with transaction.atomic():
        # Before the checks, so a match undone meanwhile never closes with them.
        periods.lock_books()
        ev = evaluate_month(key)
        if not ev.ended:
            raise BooksError("A month can close only after it has ended.")
        if not ev.passed:
            raise BooksError(
                f"{ev.blocking} exception(s) must be resolved before {ev.label} closes."
            )
        close = periods.close_period(
            kind=PeriodKind.MONTH,
            key=key,
            summary=ev.summary(),
            how=how,
            actor=actor,
            request=request,
        )
    # Finance review F7: the month's figures as they closed, for the
    # "Closed months are unchanged" check.
    from ledger.books import closed_figures

    closed_figures.record(close)
    closed_figures.backfill()  # months closed before 0.122.0 (BUG-004), once
    # Owner 2026-12-12: each closed month's statements go into Documents.
    from ledger.books import filing

    filing.after_close(key)
    return close


def close_year(fiscal_year: int, *, actor, how=CloseHow.MANUAL, request=None) -> PeriodClose:
    if actor is not SYSTEM:
        require(actor, "books.close")
    with transaction.atomic():
        periods.lock_books()
        ev = evaluate_year(fiscal_year)
        if not ev.ended:
            raise BooksError("A year can close only after it has ended.")
        if not ev.passed:
            raise BooksError(f"{ev.blocking} exception(s) must be resolved before the year closes.")
        from ledger.books import basis as basis_mod
        from ledger.books import statements

        summary = ev.summary()
        # The year keeps the basis it closed on (D138): its statements stay as issued.
        summary["basis"] = basis_mod.official_basis(fiscal_year)
        summary["annual_accounting"] = statements.annual_accounting(fiscal_year)
        close = periods.close_period(
            kind=PeriodKind.YEAR,
            key=ev.period,
            summary=summary,
            how=how,
            actor=actor,
            request=request,
        )
    from ledger.books import package, tax

    tax.ensure_deadlines(actor=SYSTEM, fiscal_year=fiscal_year)
    transaction.on_commit(
        lambda: package.build(
            fiscal_year, actor=SYSTEM if how == CloseHow.AUTO else actor, automatic=True
        )
    )
    return close


def _record_run(ev: Evaluation, closed: bool) -> CloseRun | None:
    results = ev.results()
    latest = CloseRun.objects.filter(kind=ev.kind, period=ev.period).first()
    if latest and latest.results == results and latest.closed == closed:
        return latest
    return CloseRun.objects.create(
        kind=ev.kind,
        period=ev.period,
        passed=ev.passed,
        closed=closed,
        blocking=ev.blocking,
        warnings=ev.warnings,
        results=results,
    )


def due_months(today: datetime.date | None = None) -> list[str]:
    """Open months the automatic close may look at today: ended, from the
    books' first month, and past ``books.close_day`` of the next month."""
    today = today or timezone.localdate()
    first = funds.first_month()
    if first is None:
        return []
    day = max(1, min(int(rule("books.close_day") or 3), 28))
    closed = periods.standing_closes()
    out = []
    for key in periods.months_between(first, today):
        start, end = periods.month_bounds(key)
        opens = periods.next_month(start) + datetime.timedelta(days=day - 1)
        if end < today and today >= opens and key not in closed:
            out.append(key)
    return out


@internal("books: run")
def run(today: datetime.date | None = None) -> dict:
    """The daily automatic close (D70, D71)."""
    if not features.enabled("books"):
        return {"coded": 0, "matched": 0, "closed": [], "waiting": []}
    from ledger.books import learned_rules

    learned_rules.learn()  # once the board turned it on (D-LEARN-RULES)
    coded = coding.apply_rules()
    matched = coding.auto_match()
    if features.enabled("reserves"):
        from ledger import reserve_due

        reserve_due.repay(today)  # in the month it was, before that month closes
    closed, waiting = [], []
    for key in due_months(today):
        ev = evaluate_month(key)
        do_close = ev.closable and bool(rule("books.auto_close"))
        if do_close:
            try:
                close_month(key, actor=SYSTEM, how=CloseHow.AUTO)
            except (BooksError, periods.PeriodError):
                do_close = False
        _record_run(ev, do_close)
        if not do_close:
            waiting.append(key)
            break
        closed.append(key)
    # Fiscal years whose months are all closed.
    first = funds.first_month()
    if first is not None:
        today = today or timezone.localdate()
        year_closes = periods.standing_closes(PeriodKind.YEAR)
        for fy in range(periods.fiscal_year_of(first), periods.fiscal_year_of(today) + 1):
            key = periods.year_key(fy)
            _start, end = periods.year_bounds(fy)
            if key in year_closes or end >= today:
                continue
            ev = evaluate_year(fy)
            if ev.checks[0].open_items:
                continue  # months still open: nothing to say about the year yet
            do_close = ev.closable and bool(rule("books.auto_close_year"))
            if do_close:
                try:
                    close_year(fy, actor=SYSTEM, how=CloseHow.AUTO)
                except (BooksError, periods.PeriodError):
                    do_close = False
            _record_run(ev, do_close)
            (closed if do_close else waiting).append(key)
    if coded or matched or closed:
        record_event(
            "books.auto_close_ran",
            actor=None,
            metadata={"coded": coded, "matched": matched, "closed": len(closed)},
        )
    return {"coded": coded, "matched": matched, "closed": closed, "waiting": waiting}


# --- My items -----------------------------------------------------------------------------------


def open_runs() -> list[CloseRun]:
    """The latest close run of every period still open whose checks failed."""
    standing = {
        PeriodKind.MONTH: periods.standing_closes(),
        PeriodKind.YEAR: periods.standing_closes(PeriodKind.YEAR),
    }
    out, seen = [], set()
    for run_ in CloseRun.objects.order_by("-ran_at", "-id")[:200]:
        if (run_.kind, run_.period) in seen:
            continue
        seen.add((run_.kind, run_.period))
        if not run_.passed and run_.period not in standing[run_.kind]:
            out.append(run_)
    return sorted(out, key=lambda r: r.period)


def run_label(run_: CloseRun) -> str:
    if run_.kind == PeriodKind.MONTH:
        start, _e = periods.month_bounds(run_.period)
        return f"{start:%B %Y}"
    return f"Fiscal year {run_.period[2:]}"


def open_exception_lines() -> list[str]:
    """Plain lines for the handover sheet."""
    out = [
        f"{run_label(r)}: {r.blocking} exception(s) and {r.warnings} warning(s), found "
        f"{timezone.localtime(r.ran_at):%B %-d, %Y}"
        for r in open_runs()
    ]
    out += [
        f"{n.period}: a note of {format_cents(n.amount_cents)} waits for a second board member"
        for n in pending_agreements()
    ]
    out += [
        f"{r.close.period}: a reopen request waits for a decision"
        for r in periods.pending_reopens()
    ]
    return out


def board_items(user) -> list:
    """What waits on the treasurer and the board (core.my_items)."""
    from core.my_items import Item as MyItem

    if not features.enabled("books"):
        return []
    out = []
    url = reverse("books_close")
    for run_ in open_runs():
        out.append(
            MyItem(
                "Finance overview",
                f"{run_label(run_)} books: {run_.blocking} exception"
                f"{'' if run_.blocking == 1 else 's'} to resolve",
                "The automatic close found these; everything else balanced.",
                f"{url}?period={run_.period}",
                "warning",
                nav="books_close",
                action_label="Resolve",
                action_url=f"{url}?period={run_.period}",
            )
        )
    if can(user, "books.difference_agree"):
        for note in pending_agreements(user):
            out.append(
                MyItem(
                    "Finance overview",
                    f"Agree a books difference of {format_cents(note.amount_cents)}"
                    if note.amount_cents
                    else "Agree a note on the books",
                    f"{note.period}: noted by another board member, needs a second board member.",
                    f"{url}?period={note.period}",
                    "warning",
                    nav="books_close",
                )
            )
    if can(user, "books.reopen_approve"):
        for req in periods.pending_reopens():
            if req.requested_by_id == user.pk:
                continue
            out.append(
                MyItem(
                    "Finance overview",
                    f"Approve or decline reopening {req.close.period}",
                    "Another board member asked to reopen a closed period.",
                    f"{url}?period={req.close.period}",
                    "warning",
                    nav="books_close",
                )
            )
    return out
