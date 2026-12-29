"""Adjusting journal entries in the books (0.54.0).

A board member or the manager (who prepares, never decides) enters a
balanced entry: a date, two or more lines (account, fund, debit or credit in
cents, memo), a required reason and optionally a supporting document
(uploads checked, scanned and private: ``documents.attachments``). It is a
proposal until a **different** board member approves it: never the person
who entered it (``core.conflicts``: ``JournalEntry.conflict_user_fields``),
never the manager. Two people at every security level; in initial setup mode
one board member with a fresh second factor completes it alone, recorded as
approved alone (D112). A refused or withdrawn proposal is kept with its
reason.

An approved entry is in the books from its date: ``journal_items`` feeds
``ledger.accounting.journal_lines``, so it is in the journal export, the
statements, the trial balance and the month close. A date in a closed month
is refused (D70 ``periods.refuse_closed``, and the database trigger), so is a
date on or before the books' start. Append-only: the correction is a
reversing entry (``reverse``), itself a proposal needing a second approver.

Accounts come from ``account_choices`` (the one place an account list is
read: the chart of accounts, ``ledger.chart``); each line's account is
claimed through ``chart.claim`` when the entry is saved. Bank accounts, owner
receivables and Stripe clearing are left out: their balances are kept by the
bank lines, the owner ledger and Stripe, and the month close reconciles them
against those.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from core.scoping import system_access
from ledger.books import funds, periods
from ledger.books.models import Fund
from ledger.models_adjustments import (
    JournalBasis,
    JournalDecision,
    JournalEntry,
    JournalLine,
    Outcome,
)

JOURNAL_NAME = "Adjusting entries"
ACTION = "books.journal_approve"
MAX_LINES = 20
REPEAT_MINUTES = 5  # the same entry again within this is a form sent twice
FILE_LABEL = "Journal entry"

RULE = "books.adjustment"  # its approval rule (D181, core.approval_rules)


class JournalError(ValueError):
    """A refusal with a message safe to show."""


@dataclass(frozen=True)
class AccountChoice:
    account: str
    kind: str
    group: str


# --- The accounts an entry may use --------------------------------------------------------------


def _controlled_accounts() -> set[str]:
    """Accounts whose balance another record keeps (bank lines, the owner
    ledger, Stripe): never in an adjusting entry."""
    from ledger.models import AccountingSetup

    gl = AccountingSetup.get().accounts()
    out = {gl.get("cash", ""), gl.get("receivable", ""), gl.get("stripe_clearing", "")}
    out |= {s.gl_account for s in funds.accounts()}
    # Added by the books where funds differ (F1: due to / due from) or by
    # the reserve contribution and loan records.
    out.add(funds.INTERFUND_ACCOUNT)
    out |= set(funds.INTERFUND_BALANCE_ACCOUNTS)
    return {a for a in out if a}


def account_choices() -> list[AccountChoice]:
    """The accounts an adjusting entry may use: the chart of accounts
    (``ledger.chart.choices()``, active accounts by number), grouped by type,
    less the accounts another record keeps (bank accounts, owner receivables,
    Stripe clearing, 3950 interfund). ``account`` is the chart label the
    journal line stores; a renamed or renumbered account's earlier lines
    follow it through ``chart.renames()`` in ``accounting.journal_lines``."""
    from ledger import chart

    skip = {chart.canonical(a) for a in _controlled_accounts()}
    out: list[AccountChoice] = []
    for account in chart.choices():
        label = account.label
        if label and label not in skip:
            out.append(AccountChoice(label, account.kind, chart.KINDS.get(account.kind, "")))
    return out


def _choice_map() -> dict[str, AccountChoice]:
    return {c.account: c for c in account_choices()}


# --- Reading ------------------------------------------------------------------------------------


def status(entry: JournalEntry) -> str:
    return entry.decision.outcome if _has_decision(entry) else "waiting"


def _has_decision(entry) -> bool:
    try:
        entry.decision  # noqa: B018
    except JournalDecision.DoesNotExist:
        return False
    return True


def entries(limit: int = 100):
    return list(
        JournalEntry.objects.select_related("entered_by", "decision__decided_by", "reverses")
        .prefetch_related("lines")
        .order_by("-entered_at", "-id")[:limit]
    )


def pending():
    return list(
        JournalEntry.objects.filter(decision__isnull=True)
        .select_related("entered_by")
        .order_by("entered_at", "id")
    )


def approved_between(start: datetime.date, end: datetime.date):
    return (
        JournalEntry.objects.filter(
            decision__outcome=Outcome.APPROVED, decision__posted_on__range=(start, end)
        )
        .prefetch_related("lines")
        .order_by("entry_on", "id")
    )


def standing_reversal(entry: JournalEntry):
    """A reversal of ``entry`` waiting or approved (one at a time)."""
    return (
        JournalEntry.objects.filter(reverses=entry)
        .exclude(decision__outcome__in=[Outcome.REFUSED, Outcome.WITHDRAWN])
        .first()
    )


def is_reversed(entry: JournalEntry) -> bool:
    """An approved entry whose reversal is approved no longer stands."""
    if status(entry) != Outcome.APPROVED:
        return False
    reversal = standing_reversal(entry)
    return reversal is not None and status(reversal) == Outcome.APPROVED


def journal_items(start: datetime.date, end: datetime.date, basis: str):
    """Approved entries dated ``start``..``end`` as balanced pairs for
    ``ledger.accounting.journal_lines``: (date, journal, ref, debit account,
    credit account, cents, memo, debit fund, credit fund, debit kind, credit
    kind). Each entry's debits are paired with its credits in line order, so
    a pair between two funds gets the books' interfund lines."""
    out = []
    for entry in approved_between(start, end):
        if entry.basis == JournalBasis.ACCRUAL and basis != "accrual":
            continue
        lines = list(entry.lines.all())
        debits = [[ln, ln.debit_cents] for ln in lines if ln.debit_cents]
        credits = [[ln, ln.credit_cents] for ln in lines if ln.credit_cents]
        i = j = 0
        while i < len(debits) and j < len(credits):
            d, c = debits[i], credits[j]
            cents = min(d[1], c[1])
            memo = (d[0].memo or c[0].memo or entry.reason).strip()
            prefix = f"{entry.number}" + (
                f" reverses {entry.reverses.number}" if entry.reverses_id else ""
            )
            out.append(
                (
                    entry.decision.posted_on,
                    JOURNAL_NAME,
                    entry.number,
                    d[0].account,
                    c[0].account,
                    cents,
                    f"{prefix}: {memo}"[:120],
                    d[0].fund,
                    c[0].fund,
                    d[0].account_kind,
                    c[0].account_kind,
                )
            )
            d[1] -= cents
            c[1] -= cents
            if not d[1]:
                i += 1
            if not c[1]:
                j += 1
    return out


# --- Entering -----------------------------------------------------------------------------------


@dataclass
class LineInput:
    account: str
    fund: str
    debit_cents: int = 0
    credit_cents: int = 0
    memo: str = ""


def _clean_lines(lines: list[LineInput]) -> list[LineInput]:
    choices = _choice_map()
    out = []
    for n, line in enumerate(lines, start=1):
        if not (line.account or line.debit_cents or line.credit_cents or line.memo):
            continue  # an empty row on the form
        account = " ".join((line.account or "").split())
        if account not in choices:
            raise JournalError(f"Line {n}: choose an account from the list.")
        if line.fund not in dict(Fund.choices):
            raise JournalError(f"Line {n}: choose the fund.")
        debit, credit = int(line.debit_cents or 0), int(line.credit_cents or 0)
        if debit < 0 or credit < 0 or bool(debit) == bool(credit):
            raise JournalError(f"Line {n}: give a debit or a credit (one, more than zero).")
        out.append(
            LineInput(account, line.fund, debit, credit, " ".join((line.memo or "").split())[:200])
        )
    if len(out) < 2:
        raise JournalError("An entry needs at least two lines.")
    if len(out) > MAX_LINES:
        raise JournalError(f"An entry has at most {MAX_LINES} lines.")
    debits = sum(x.debit_cents for x in out)
    credits = sum(x.credit_cents for x in out)
    if debits != credits:
        raise JournalError(
            f"The entry does not balance: debits {format_cents(debits)}, credits "
            f"{format_cents(credits)}."
        )
    return out


def _claim_accounts(lines: list[LineInput], *, actor, request=None) -> dict[str, str]:
    """Each line's account through the chart (``chart.claim``, as every other
    write path names an account): the chart account it is, so the line stores
    the chart's label and type. Returns label -> type."""
    from ledger import chart

    offered = _choice_map()
    kinds: dict[str, str] = {}
    for n, line in enumerate(lines, start=1):
        if line.account in kinds:
            continue
        choice = offered.get(line.account)
        try:
            account = chart.claim(
                line.account, kind=choice.kind if choice else "", actor=actor, request=request
            )
        except chart.ChartError as exc:
            raise JournalError(f"Line {n}: {exc}") from exc
        if account.label != line.account or not account.active:
            raise JournalError(f"Line {n}: choose an account from the list.")
        kinds[line.account] = account.kind
    return kinds


def small(total_cents: int, lines) -> bool:
    """Small enough for one board member, and in the operating fund alone (D-ONE-APPROVER)."""
    from operations import one_approver

    return one_approver.journal(total_cents, {ln.fund for ln in lines})


def _allowance_words(reason: str) -> bool:
    from ledger.books import allowance

    return reason.startswith(allowance._reason_start("").rstrip(": "))


def _from_a_page(entry) -> bool:
    """Whether another page prepared the entry (the year-end allowance, PostGrid's
    bill), or the one it reverses: a second board member approves it."""
    from comms.models import PostGridTrueUp

    if entry.reverses_id and _from_a_page(entry.reverses):
        return True
    if _allowance_words(entry.reason):
        return True
    with system_access("journal entry: whether PostGrid's bill prepared it"):
        return PostGridTrueUp.objects.filter(journal_entry_id=entry.pk).exists()


def small_entry(entry) -> bool:
    """Whether the board member who entered it may finish it alone (D-ONE-APPROVER)."""
    return small(entry.total_cents, list(entry.lines.all())) and not _from_a_page(entry)


def _refuse_date(day: datetime.date | None) -> None:
    start = funds.books_start()
    if start is None:
        raise JournalError("Set up the books first (the books' start date in Accounting setup).")
    if day is None:
        raise JournalError("Give the entry's date.")
    if day <= start:
        raise JournalError(
            f"The books start on {start:%B %-d, %Y}: an entry is dated after that day."
        )
    if day > timezone.localdate():
        raise JournalError("An entry cannot be dated in the future.")
    periods.refuse_closed(day, error=JournalError, what="The entry's date")


def _refuse_repeat(actor, **same) -> None:
    """A form sent twice makes one entry: a small one is in the books at once, with nobody
    else to notice the second (D-ONE-APPROVER)."""
    lock(JournalEntry, f"typed:{actor.pk}")
    since = timezone.now() - datetime.timedelta(minutes=REPEAT_MINUTES)
    before = JournalEntry.objects.filter(entered_by=actor, entered_at__gte=since, **same)
    for entry in before.order_by("-pk")[:5]:
        if status(entry) in ("waiting", Outcome.APPROVED):
            raise JournalError(
                f"You just saved this entry as {entry.number}. If you need another one like it, "
                "say in the reason how it differs."
            )


def enter(
    *,
    entry_on: datetime.date,
    reason: str,
    lines: list[LineInput],
    basis: str = JournalBasis.BOTH,
    document=None,
    reverses: JournalEntry | None = None,
    actor,
    request=None,
    typed: bool = False,
) -> JournalEntry:
    """Enter an entry (a proposal). In initial setup mode a board member
    with a fresh second factor completes it alone. ``typed``: they entered it on its own
    page, where a small one may be finished alone (D-ONE-APPROVER); one that another page
    prepares (the allowance, PostGrid's bill) waits, as that page says."""
    from core import approval_rules

    require(actor, "books.journal_enter")
    reason = (reason or "").strip()[:2000]
    if len(reason) < 3:
        raise JournalError("Give the reason for the entry.")
    if basis not in JournalBasis.values:
        raise JournalError("Choose the bases the entry applies to.")
    _refuse_date(entry_on)
    if reverses is None:
        lines = _clean_lines(lines)
    kinds = _claim_accounts(lines, actor=actor, request=request) if reverses is None else {}
    total = sum(x.debit_cents for x in lines)
    prepared = _allowance_words(reason) or (reverses is not None and _from_a_page(reverses))
    fits = typed and not prepared and small(total, lines)
    alone = can(actor, ACTION) and approval_rules.alone(RULE, actor, request, within_limit=fits)
    with transaction.atomic():
        if typed and reverses is None:
            _refuse_repeat(actor, entry_on=entry_on, reason=reason, basis=basis, total_cents=total)
        if reverses is not None:
            # Append-only: an advisory lock, never a row lock (core.locks).
            lock(JournalEntry, reverses.pk)
            if standing_reversal(reverses) is not None:
                raise JournalError("A reversal of this entry is already waiting or approved.")
        try:
            entry = JournalEntry.objects.create(
                entry_on=entry_on,
                reason=reason,
                basis=basis,
                total_cents=total,
                reverses=reverses,
                entered_by=actor,
            )
            JournalLine.objects.bulk_create(
                [
                    JournalLine(
                        entry=entry,
                        position=n,
                        account=x.account,
                        account_kind=kinds.get(x.account, "") if reverses is None else x.kind,
                        fund=x.fund,
                        debit_cents=x.debit_cents,
                        credit_cents=x.credit_cents,
                        memo=x.memo,
                    )
                    for n, x in enumerate(lines, start=1)
                ]
            )
        except IntegrityError as exc:  # the closed-month trigger
            raise JournalError("The entry's date is in a closed month.") from exc
        if document:
            from documents.attachments import attach
            from documents.services import DocumentError

            try:
                attach(entry, document, actor=actor, label=FILE_LABEL, request=request)
            except DocumentError as exc:
                raise JournalError(str(exc)) from exc
        record_event(
            "books.journal_entered",
            actor=actor,
            request=request,
            target=entry,
            metadata={
                "entry_id": entry.pk,
                **({"reverses_id": reverses.pk} if reverses else {}),
                "lines": len(lines),
                "total_cents": total,
                "entry_on": entry_on.isoformat(),
            },
        )
        if alone:
            _decide(entry, Outcome.APPROVED, "", actor, request, alone=alone)
    return entry


@dataclass
class _Reversed:
    account: str
    fund: str
    debit_cents: int
    credit_cents: int
    memo: str
    kind: str


def reverse(
    entry: JournalEntry, *, entry_on: datetime.date, reason: str, actor, request=None
) -> JournalEntry:
    """A reversing proposal: every line's sides swapped, needing a second
    approver like any entry."""
    require(actor, "books.journal_enter")
    if status(entry) != Outcome.APPROVED:
        raise JournalError("Only an approved entry is reversed; a waiting one is withdrawn.")
    if entry.reverses_id:
        raise JournalError("A reversal is not reversed again: enter a new entry instead.")
    lines = [
        _Reversed(
            ln.account,
            ln.fund,
            ln.credit_cents,
            ln.debit_cents,
            f"Reversal: {ln.memo}"[:200] if ln.memo else "Reversal",
            ln.account_kind,
        )
        for ln in entry.lines.all()
    ]
    return enter(
        entry_on=entry_on,
        reason=reason,
        lines=lines,
        basis=entry.basis,
        reverses=entry,
        actor=actor,
        request=request,
        typed=True,
    )


# --- Deciding -----------------------------------------------------------------------------------


def _refuse_decided(entry) -> None:
    if JournalDecision.objects.filter(entry_id=entry.pk).exists():
        raise JournalError("This entry is already decided.")


def _decide(entry, outcome, note, actor, request, *, alone="") -> JournalDecision:
    from core import approval_rules

    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(JournalEntry, entry.pk)
        _refuse_decided(entry)
        posted_on = None
        if alone == approval_rules.BASIS_STANDING:
            from operations import one_approver

            one_approver.still_within(
                one_approver.ONE_JOURNAL, lambda: small_entry(entry), JournalError
            )
        if outcome == Outcome.APPROVED:
            _refuse_date(entry.entry_on)
            posted_on = entry.entry_on
            if entry.reverses_id and standing_reversal(entry.reverses) not in (None, entry):
                raise JournalError("Another reversal of the same entry is already approved.")
        try:
            decision = JournalDecision.objects.create(
                entry=entry,
                outcome=outcome,
                note=(note or "").strip()[:500],
                posted_on=posted_on,
                alone=bool(alone),
                decided_by=actor,
            )
        except IntegrityError as exc:
            raise JournalError("The entry's date is in a closed month.") from exc
        if alone:
            approval_rules.record_alone(RULE, actor, request, ACTION, entry, basis=alone)
        record_event(
            "books.journal_decided",
            actor=actor,
            request=request,
            target=entry,
            metadata={
                "entry_id": entry.pk,
                "outcome": outcome,
                "how": "alone" if alone else ("second" if outcome == Outcome.APPROVED else ""),
                **({"posted_on": posted_on.isoformat()} if posted_on else {}),
            },
        )
    return decision


def approve(entry: JournalEntry, *, note: str = "", actor, request=None) -> JournalDecision:
    """A board member other than the one who entered it approves."""
    require(actor, ACTION)
    from core import approval_rules

    _refuse_decided(entry)  # before any check that couldn't help (#556)
    alone = ""
    if entry.entered_by_id == getattr(actor, "pk", None):
        # As when it was entered: its approval rule may let one person finish it.
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words="A different board member must approve an entry you entered.",
            error=JournalError,
            started_at=entry.entered_at,
            within_limit=small_entry(entry),
        )
    if not alone:  # an entry's only own matter is who entered it, checked above
        conflicts.refuse(
            actor,
            entry,
            area="books",
            action="journal_approve",
            request=request,
            error=JournalError,
        )
    return _decide(entry, Outcome.APPROVED, note, actor, request, alone=alone)


def refuse(entry: JournalEntry, *, note: str, actor, request=None) -> JournalDecision:
    """A board member refuses with a reason; the person who entered it
    withdraws it (board member or manager)."""
    note = (note or "").strip()
    if entry.entered_by_id == getattr(actor, "pk", None):
        require(actor, "books.journal_enter")
        return _decide(entry, Outcome.WITHDRAWN, note, actor, request)
    require(actor, ACTION)
    if len(note) < 3:
        raise JournalError("Say why the entry is refused.")
    return _decide(entry, Outcome.REFUSED, note, actor, request)


# --- Elsewhere: My items and the month close ----------------------------------------------------


def board_items(user) -> list:
    from django.urls import reverse as url

    from core.my_items import Item as MyItem

    if not can(user, ACTION):
        return []
    out = []
    for entry in pending():
        if entry.entered_by_id == user.pk:
            continue
        link = url("journal_entry", args=[entry.pk])
        out.append(
            MyItem(
                "Finance overview",
                f"Approve journal entry {entry.number} of {entry.entry_on:%b %-d, %Y} "
                f"({format_cents(entry.total_cents)})",
                "An adjusting entry for the books waits for a second board member.",
                link,
                "warning",
                action_label="Review",
                action_url=link,
            )
        )
    return out


def close_check(start: datetime.date, end: datetime.date):
    """For ``ledger.books.close.evaluate_month``: entries dated in the month
    and still waiting are decided before it closes."""
    from django.urls import reverse as url

    from ledger.books.close import Check, Item

    approved = approved_between(start, end).count()
    check = Check(
        "journal_entries",
        "No adjusting journal entry is waiting",
        True,
        f"Every journal entry dated in the month is decided ({approved} approved, in the books)."
        if approved
        else "No journal entry is waiting for approval.",
        help="A second board member approves or refuses it on Journal entries; the person "
        "who entered it may withdraw it.",
    )
    for entry in JournalEntry.objects.filter(
        decision__isnull=True, entry_on__range=(start, end)
    ).order_by("entry_on", "id"):
        check.items.append(
            Item(
                f"journal:{entry.pk}",
                f"Journal entry {entry.number} of {entry.entry_on:%b %-d} waits for approval",
                amount_cents=entry.total_cents,
                explainable=False,
                link=url("journal_entry", args=[entry.pk]),
                link_label="Review",
            )
        )
    return check
