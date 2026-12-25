"""Petty cash (0.55, optional feature "petty_cash"): Finance → Accounting →
Petty cash.

An imprest fund. A board member sets it up: the custodian (a board member
or the manager) and the float, the fixed amount the box holds when every
receipt is replenished. The float is cashed by check from the operating
account; that bank line is coded to "1060 Petty cash" (a category).

- The custodian (or a board member) records each receipt: date, amount,
  who was paid, what for, and the expense account of the chart it is
  charged to. It enters the journal at once: the expense against 1060 Petty
  cash, operating fund (``journal_items``, read by
  ``ledger.accounting.journal_lines``). A wrong receipt is reversed, never
  edited.
- A board member replenishes: a check for the receipts since the last
  replenishment, so the box is back to its float. The check's bank line is
  coded to 1060 Petty cash, so 1060 holds the float again.
- Each month someone other than the custodian counts the box against what
  it should hold (the float less receipts not yet replenished); a
  difference needs a note. My items remind the board to count and to
  replenish once receipts pass half the float.

Append-only: setups, receipts, replenishments and counts are never edited
or deleted (DB triggers; receipts refused in a closed month by the D70
trigger too).
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from core import features
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from ledger.books import funds, periods
from ledger.models_finextras import (
    PettyCashCount,
    PettyCashReceipt,
    PettyCashReplenishment,
    PettyCashSetup,
)

FEATURE = "petty_cash"
MAX_FLOAT_CENTS = 200000  # $2,000: a petty cash box, not a bank account

for _name, _text, _fields in (
    ("petty_cash.set_up", "Petty cash fund set up or changed", ("setup_id", "float_cents")),
    (
        "petty_cash.receipt",
        "Petty cash receipt recorded",
        ("receipt_id", "amount_cents", "reverses_id"),
    ),
    (
        "petty_cash.replenished",
        "Petty cash replenished",
        ("replenishment_id", "amount_cents", "receipts"),
    ),
    (
        "petty_cash.counted",
        "Petty cash counted",
        ("count_id", "cash_cents", "difference_cents"),
    ),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))

COUNT_RULE = "ledger.petty_cash_count"  # its approval rule (D181)


class PettyCashError(ValueError):
    """A refusal with a message safe to show."""


# --- Reading -------------------------------------------------------------------------------------


def current_setup() -> PettyCashSetup | None:
    return PettyCashSetup.objects.select_related("custodian").order_by("-set_at", "-id").first()


def last_replenishment() -> PettyCashReplenishment | None:
    """The last one recorded: a check entered after its date still settles the
    receipts it covered."""
    return PettyCashReplenishment.objects.order_by("-id").first()


def outstanding_receipts():
    """Receipts (and reversals) recorded since the last replenishment."""
    last = last_replenishment()
    qs = PettyCashReceipt.objects.select_related("recorded_by").order_by("spent_on", "id")
    if last is not None:
        qs = qs.filter(pk__gt=last.through_receipt_id)
    return qs


def outstanding_cents() -> int:
    return outstanding_receipts().aggregate(s=Sum("amount_cents"))["s"] or 0


def expected_cash_cents() -> int:
    """What the box should hold: the float less receipts not replenished."""
    setup = current_setup()
    return (setup.float_cents if setup else 0) - outstanding_cents()


def journal_items(start: datetime.date, end: datetime.date) -> list[tuple]:
    """Receipts dated ``start``..``end`` for ``ledger.accounting.journal_lines``:
    (date, ref, expense account, its kind, cents, memo); a reversal is
    negative (the journal swaps its sides)."""
    return [
        (
            r.spent_on,
            f"PC{r.pk}",
            r.account,
            r.account_kind,
            r.amount_cents,
            (("Reversal: " if r.reverses_id else "") + r.description)[:120],
        )
        for r in PettyCashReceipt.objects.filter(spent_on__range=(start, end)).order_by(
            "spent_on", "id"
        )
    ]


def counted_this_month(today: datetime.date | None = None) -> PettyCashCount | None:
    today = today or timezone.localdate()
    return (
        PettyCashCount.objects.filter(counted_on__year=today.year, counted_on__month=today.month)
        .order_by("-counted_on", "-id")
        .first()
    )


# --- Changes -------------------------------------------------------------------------------------


def _refuse_date(day: datetime.date | None) -> None:
    start = funds.books_start()
    if start is None:
        raise PettyCashError("Set up the books first (the books' start date in Accounting setup).")
    if day is None:
        raise PettyCashError("Give the date.")
    if day <= start:
        raise PettyCashError(f"The books start on {start:%B %-d, %Y}: date it after that day.")
    if day > timezone.localdate():
        raise PettyCashError("The date cannot be in the future.")
    periods.refuse_closed(day, error=PettyCashError, what="The date")


def set_up(
    *,
    custodian,
    float_cents: int,
    from_on: datetime.date,
    note: str = "",
    actor,
    request=None,
) -> PettyCashSetup:
    require(actor, "petty_cash.manage")
    if custodian is None or not can(custodian, "petty_cash.record"):
        raise PettyCashError("The custodian is a board member or the manager.")
    if not float_cents or float_cents <= 0:
        raise PettyCashError("Enter the float, e.g. 200.00.")
    if float_cents > MAX_FLOAT_CENTS:
        raise PettyCashError(f"A petty cash float is at most {format_cents(MAX_FLOAT_CENTS)}.")
    if from_on is None:
        raise PettyCashError("Give the date the fund starts.")
    current = current_setup()
    if current is not None and float_cents < outstanding_cents():
        raise PettyCashError("Replenish the receipts first: they are more than the new float.")
    setup = PettyCashSetup.objects.create(
        custodian=custodian,
        float_cents=float_cents,
        from_on=from_on,
        note=" ".join((note or "").split())[:300],
        set_by=actor,
    )
    record_event(
        "petty_cash.set_up",
        actor=actor,
        request=request,
        target=setup,
        metadata={"setup_id": setup.pk, "float_cents": float_cents},
    )
    return setup


def _may_record(actor, setup) -> bool:
    return can(actor, "petty_cash.manage") or (
        can(actor, "petty_cash.record") and setup.custodian_id == actor.pk
    )


def record_receipt(
    *,
    spent_on: datetime.date,
    amount_cents: int,
    account: str,
    paid_to: str,
    description: str,
    actor,
    request=None,
) -> PettyCashReceipt:
    """The custodian or a board member records cash paid out of the box."""
    require(actor, "petty_cash.record")
    setup = current_setup()
    if setup is None:
        raise PettyCashError("Set up the petty cash fund first.")
    if not _may_record(actor, setup):
        raise PettyCashError("Only the custodian or a board member records petty cash receipts.")
    if not amount_cents or amount_cents <= 0:
        raise PettyCashError("Enter the amount paid.")
    paid_to = " ".join((paid_to or "").split())[:120]
    description = " ".join((description or "").split())[:300]
    if len(paid_to) < 2:
        raise PettyCashError("Say who was paid.")
    if len(description) < 3:
        raise PettyCashError("Say what it was for.")
    kinds = {c.account: c.kind for c in _expense_choices()}
    if account not in kinds:
        raise PettyCashError("Choose an expense account from the list.")
    _refuse_date(spent_on)
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock("ledger_pettycashreceipt", 1)
        if amount_cents > expected_cash_cents():
            raise PettyCashError(
                f"The box should hold only {format_cents(expected_cash_cents())}: replenish it "
                "first, or check the amount."
            )
        try:
            receipt = PettyCashReceipt.objects.create(
                spent_on=spent_on,
                amount_cents=amount_cents,
                account=account,
                account_kind=kinds[account],
                paid_to=paid_to,
                description=description,
                recorded_by=actor,
            )
        except IntegrityError as exc:  # the closed-month trigger
            raise PettyCashError("That date is in a closed month.") from exc
    record_event(
        "petty_cash.receipt",
        actor=actor,
        request=request,
        target=receipt,
        metadata={"receipt_id": receipt.pk, "amount_cents": amount_cents, "reverses_id": None},
    )
    return receipt


def _expense_choices():
    from ledger.books import adjustments

    return [c for c in adjustments.account_choices() if c.kind == "expense"]


def reverse_receipt(
    receipt: PettyCashReceipt, *, reason: str, actor, request=None
) -> PettyCashReceipt:
    """A wrong receipt is reversed by a negative one, dated today."""
    require(actor, "petty_cash.record")
    setup = current_setup()
    if setup is None or not _may_record(actor, setup):
        raise PettyCashError("Only the custodian or a board member reverses a receipt.")
    reason = " ".join((reason or "").split())
    if len(reason) < 3:
        raise PettyCashError("Say why the receipt is reversed.")
    if receipt.reverses_id:
        raise PettyCashError("A reversal is not reversed again: record a new receipt.")
    today = timezone.localdate()
    _refuse_date(today)
    with transaction.atomic():
        lock("ledger_pettycashreceipt", 1)
        if PettyCashReceipt.objects.filter(reverses=receipt).exists():
            raise PettyCashError("This receipt is already reversed.")
        reversal = PettyCashReceipt.objects.create(
            spent_on=today,
            amount_cents=-receipt.amount_cents,
            account=receipt.account,
            account_kind=receipt.account_kind,
            paid_to=receipt.paid_to,
            description=f"{receipt.description} ({reason})"[:300],
            reverses=receipt,
            recorded_by=actor,
        )
    record_event(
        "petty_cash.receipt",
        actor=actor,
        request=request,
        target=reversal,
        metadata={
            "receipt_id": reversal.pk,
            "amount_cents": reversal.amount_cents,
            "reverses_id": receipt.pk,
        },
    )
    return reversal


def replenish(
    *, on: datetime.date, check_number: str, actor, request=None
) -> PettyCashReplenishment:
    """A board member records the check that brings the box back to its
    float: the total of the receipts since the last replenishment."""
    require(actor, "petty_cash.manage")
    check_number = "".join((check_number or "").split())[:20]
    if not check_number:
        raise PettyCashError("Give the check number.")
    if on is None or on > timezone.localdate():
        raise PettyCashError("Give the check's date (not in the future).")
    with transaction.atomic():
        lock("ledger_pettycashreceipt", 1)
        receipts = outstanding_receipts()
        total = receipts.aggregate(s=Sum("amount_cents"))["s"] or 0
        if total <= 0:
            raise PettyCashError("No receipts are waiting to be replenished.")
        through = receipts.aggregate(m=Max("id"))["m"]
        row = PettyCashReplenishment.objects.create(
            on=on,
            check_number=check_number,
            amount_cents=total,
            through_receipt_id=through,
            receipt_count=receipts.count(),
            recorded_by=actor,
        )
    record_event(
        "petty_cash.replenished",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "replenishment_id": row.pk,
            "amount_cents": total,
            "receipts": row.receipt_count,
        },
    )
    return row


def count(
    *, counted_on: datetime.date, cash_cents: int, note: str = "", actor, request=None
) -> PettyCashCount:
    """Someone other than the custodian counts the box."""
    require(actor, "petty_cash.record")
    setup = current_setup()
    if setup is None:
        raise PettyCashError("Set up the petty cash fund first.")
    from core import approval_rules

    by_rule = ""
    if setup.custodian_id == actor.pk and approval_rules.needs_second(COUNT_RULE):
        # Its fallbacks (setup mode D112, the sole board member D177; owner
        # 2026-12-16): the custodian counts alone, recorded.
        by_rule = approval_rules.fallback(COUNT_RULE, actor, request)
        if not by_rule:
            raise PettyCashError(
                approval_rules.refusal(
                    COUNT_RULE, "Someone other than the custodian counts the box."
                )
            )
    # The row set to one person: the custodian counts alone, with a fresh
    # check, recorded by name and emailed to the board (B4).
    by_rule = by_rule or approval_rules.starter_alone(
        COUNT_RULE,
        actor,
        request,
        is_starter=setup.custodian_id == actor.pk,
        error=PettyCashError,
        words="Someone other than the custodian counts the box.",
    )
    if cash_cents is None or cash_cents < 0:
        raise PettyCashError("Enter the cash counted.")
    if counted_on is None or counted_on > timezone.localdate():
        raise PettyCashError("Give the day of the count (not in the future).")
    note = " ".join((note or "").split())[:300]
    expected = expected_cash_cents()
    difference = cash_cents - expected
    if difference and len(note) < 3:
        raise PettyCashError(
            f"The box is {'over' if difference > 0 else 'short'} by "
            f"{format_cents(abs(difference))}: say what was found."
        )
    row = PettyCashCount.objects.create(
        counted_on=counted_on,
        cash_cents=cash_cents,
        expected_cents=expected,
        difference_cents=difference,
        note=note,
        counted_by=actor,
    )
    if by_rule:
        approval_rules.record_alone(
            COUNT_RULE, actor, request, "petty_cash.count", row, basis=by_rule
        )
    record_event(
        "petty_cash.counted",
        actor=actor,
        request=request,
        target=row,
        metadata={"count_id": row.pk, "cash_cents": cash_cents, "difference_cents": difference},
    )
    return row


# --- My items ------------------------------------------------------------------------------------


def board_items(user) -> list:
    from django.urls import reverse

    from core.my_items import Item

    if not features.enabled(FEATURE) or not can(user, "petty_cash.manage"):
        return []
    setup = current_setup()
    if setup is None:
        return []
    out = []
    today = timezone.localdate()
    link = reverse("petty_cash")
    if setup.custodian_id != user.pk and counted_this_month(today) is None:
        out.append(
            Item(
                "Finance overview",
                f"Count the petty cash for {today:%B %Y}",
                f"Count the box against what it should hold "
                f"({format_cents(expected_cash_cents())}).",
                link + "#count",
                "info",
            )
        )
    waiting = outstanding_cents()
    if waiting * 2 > setup.float_cents:
        out.append(
            Item(
                "Finance overview",
                f"Replenish petty cash ({format_cents(waiting)} of receipts)",
                "More than half the float is spent: write the replenishment check.",
                link + "#replenish",
                "warning",
            )
        )
    return out
