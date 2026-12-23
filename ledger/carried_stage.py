"""The collection stage carried over from the previous manager (D169).

When the association moves to the portal, some owners are already part-way
through the old management company's collection process. The board records
each such account's stage there (none, reminder sent, first, second or final
notice, lien or attorney), the date of the last notice and a citation to the
old company's records: on the register import (optional columns
``collection_stage``, ``last_notice_on``, ``collection_citation``) or per
account on the Collections page (accounts with an opening balance).

Board only (``collections.carry_over``), never one's own home (D65), audited
with ids and the stage only. Append-only: the newest record of a home is in
force; a correction is a new record naming the one it replaces, with a reason.

What it changes (``collection_policy.timeline``, ``accounting.next_letter``,
``accounting.letter_due_on``, the reminder emails):

- the notices the old company sent count as sent: an owner already past the
  first notice is never sent a "first notice"; the next notice is due the
  notice period after the last notice's date;
- "lien or attorney": the home is flagged "With the attorney (carried
  over)": no reminder, no notice letter, no policy step from the portal;
- it holds while the account (today's owners' account when recorded) still
  has a charge open from on or before the stage's day (the books' start):
  once the old balance is paid, a new delinquency starts from the beginning;
- the go-live grace period (D161) still holds the old balance first: while
  it runs nothing is sent for it, whatever the stage.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.locks import lock
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from ledger.models import CarriedCollectionStage, CarriedStage, LetterKind

ORDER = [
    CarriedStage.NONE,
    CarriedStage.REMINDER,
    CarriedStage.FIRST,
    CarriedStage.SECOND,
    CarriedStage.FINAL,
    CarriedStage.ATTORNEY,
]
NEEDS_DATE = {CarriedStage.FIRST, CarriedStage.SECOND, CarriedStage.FINAL, CarriedStage.ATTORNEY}
LETTERS = {
    CarriedStage.FIRST: [LetterKind.FIRST],
    CarriedStage.SECOND: [LetterKind.FIRST, LetterKind.SECOND],
    CarriedStage.FINAL: [LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL],
    CarriedStage.ATTORNEY: [LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL],
}
# What people type in the import template's column (case and spaces ignored).
ALIASES = {
    "": None,
    "none": CarriedStage.NONE,
    "no": CarriedStage.NONE,
    "reminder": CarriedStage.REMINDER,
    "reminder sent": CarriedStage.REMINDER,
    "first": CarriedStage.FIRST,
    "first notice": CarriedStage.FIRST,
    "second": CarriedStage.SECOND,
    "second notice": CarriedStage.SECOND,
    "final": CarriedStage.FINAL,
    "final notice": CarriedStage.FINAL,
    "lien": CarriedStage.ATTORNEY,
    "attorney": CarriedStage.ATTORNEY,
    "lien/attorney": CarriedStage.ATTORNEY,
    "lien or attorney": CarriedStage.ATTORNEY,
    "with the attorney": CarriedStage.ATTORNEY,
}
ATTORNEY_STATUS = "With the attorney (carried over from the previous manager)"
ATTORNEY_REFUSAL = (
    "This account is with the attorney (carried over from the previous manager): "
    "the portal sends no reminder or notice."
)


class CarriedStageError(ValueError):
    """A refusal the page shows."""


def parse_stage(text: str) -> str | None:
    """The stage a cell names; None for an empty cell. Raises for an unknown one."""
    key = " ".join((text or "").strip().lower().replace("_", " ").split())
    if key in ALIASES:
        return ALIASES[key]
    raise CarriedStageError(
        "collection_stage must be one of: none, reminder, first, second, final, attorney"
    )


def day_zero() -> datetime.date:
    """The day a carried stage describes: the books' start, else today."""
    from ledger.books.funds import books_start

    return books_start() or timezone.localdate()


# --- Reading ----------------------------------------------------------------------------


def in_force(lot_id: int) -> CarriedCollectionStage | None:
    with system_access("carried collection stage"):
        return CarriedCollectionStage.objects.filter(lot_id=lot_id).order_by("-id").first()


def in_force_map(lot_ids=None) -> dict[int, CarriedCollectionStage]:
    """The record in force per home, in one query."""
    with system_access("carried collection stages"):
        qs = CarriedCollectionStage.objects.order_by("lot_id", "-id")
        if lot_ids is not None:
            qs = qs.filter(lot_id__in=list(lot_ids))
        out: dict[int, CarriedCollectionStage] = {}
        for rec in qs:
            out.setdefault(rec.lot_id, rec)
    return out


_UNSET = object()


def applying(
    lot_id: int, today: datetime.date | None = None, *, record=_UNSET
) -> CarriedCollectionStage | None:
    """The home's carried stage when it still holds today: a stage other
    than none, recorded for today's owners' account, and a charge from on or
    before its day still open on it."""
    from ledger import allocation
    from ledger.accounts import CURRENT, current_account_id

    rec = in_force(lot_id) if record is _UNSET else record
    if rec is None or rec.stage == CarriedStage.NONE:
        return None
    today = today or timezone.localdate()
    with system_access("carried collection stage"):
        if rec.account_id is not None and rec.account_id != current_account_id(lot_id):
            return None
        charges, _credit = allocation.open_items_as_of(lot_id, today, account=CURRENT)
    if not any(cents > 0 and on <= rec.as_of for on, cents in charges):
        return None
    return rec


def notice_day(rec: CarriedCollectionStage) -> datetime.date:
    return rec.last_notice_on or rec.as_of


def letters_sent(rec: CarriedCollectionStage | None) -> dict[str, datetime.date]:
    """The notices the previous manager sent, as {letter kind: date}."""
    if rec is None:
        return {}
    return dict.fromkeys(LETTERS.get(rec.stage, []), notice_day(rec))


def reminder_sent(rec: CarriedCollectionStage | None) -> bool:
    return rec is not None and ORDER.index(rec.stage) >= ORDER.index(CarriedStage.REMINDER)


def with_attorney(lot_id: int, today: datetime.date | None = None) -> bool:
    rec = applying(lot_id, today)
    return rec is not None and rec.stage == CarriedStage.ATTORNEY


def for_case(case) -> CarriedCollectionStage | None:
    """The carried stage that counts for a collection case: only on today's
    owners' account (a seller's case never borrows it)."""
    from comms import papermail

    if papermail.case_account_closed(case):
        return None
    return applying(case.lot_id)


# --- Recording --------------------------------------------------------------------------


def _clean_citation(text: str) -> str:
    return " ".join((text or "").split())[:200]


def record(
    lot,
    *,
    stage: str,
    last_notice_on: datetime.date | None,
    citation: str,
    actor,
    source: str = "page",
    reason: str = "",
    request=None,
) -> CarriedCollectionStage | None:
    """Record (or correct, as a new record) a home's carried stage. Returns
    None when the same stage, date and citation are already in force (a
    re-import changes nothing)."""
    from core import conflicts
    from ledger.accounts import current_account_id
    from ledger.books.funds import books_start

    require(actor, "collections.carry_over")
    conflicts.refuse(
        actor, lot, area="collection", action="carry_over", request=request, error=CarriedStageError
    )
    if stage not in CarriedStage.values:
        raise CarriedStageError("Choose the stage with the previous manager.")
    citation = _clean_citation(citation)
    if not citation:
        raise CarriedStageError(
            "Cite the previous manager's records (e.g. 'Old company ledger, notice log 2026-10')."
        )
    today = timezone.localdate()
    if last_notice_on is not None and last_notice_on > today:
        raise CarriedStageError("The last notice's date cannot be in the future.")
    if stage in NEEDS_DATE and last_notice_on is None:
        raise CarriedStageError("Enter the date of the last notice the previous manager sent.")
    reason = " ".join((reason or "").split())[:300]
    with transaction.atomic():
        # Append-only: an advisory lock per home, never a row lock (core.locks).
        lock(CarriedCollectionStage, lot.pk)
        with system_access("carried collection stage"):
            current = CarriedCollectionStage.objects.filter(lot_id=lot.pk).order_by("-id").first()
            account_id = current_account_id(lot.pk)
        if (
            current is not None
            and current.stage == stage
            and current.last_notice_on == last_notice_on
            and current.citation == citation
            # Recorded for owners who have since sold, or before the books' day
            # zero moved, it no longer applies (``applying``): recorded again. A
            # re-import never puts the sellers' stage on the buyers, but does move
            # a stage to the new day zero (SIR-6354).
            and (
                source == "import"
                if current.account_id != account_id
                else current.as_of == day_zero()
                or (source == "import" and books_start() is None)  # no day zero yet
            )
        ):
            return None
        if current is not None and not reason:
            if source == "import":
                reason = "Changed by a register import"
            else:
                raise CarriedStageError("Say why the recorded stage is corrected.")
        rec = CarriedCollectionStage.objects.create(
            lot=lot,
            account_id=account_id,
            stage=stage,
            last_notice_on=last_notice_on,
            as_of=day_zero(),
            citation=citation,
            source=source,
            replaces=current,
            reason=reason if current is not None else "",
            recorded_by=None if actor is SYSTEM else actor,
        )
    record_event(
        "collections.stage_carried_over",
        actor=actor,
        request=request,
        target=lot,
        metadata={
            "lot_id": lot.pk,
            "stage": stage,
            "correction": current is not None,
            "source": source,
        },
    )
    return rec


# --- The Collections page ---------------------------------------------------------------


def opening_rows(user) -> list[dict]:
    """Homes whose current account had a balance owing on day zero, with
    the stage in force, for the Collections page (``collections.carry_over``).
    One's own home is listed without a form."""
    from django.db.models import Sum

    from community.models import Account, Lot
    from core import conflicts
    from ledger.models import LedgerEntry

    if not can(user, "collections.carry_over"):
        return []
    day = day_zero()
    with system_access("opening balances"):
        accounts = {
            a.lot_id: a.pk
            for a in Account.objects.active().only("pk", "lot_id").order_by("lot_id", "-pk")
        }
        sums = dict(
            LedgerEntry.objects.filter(account_id__in=list(accounts.values()), posted_on__lte=day)
            .values_list("account_id")
            .annotate(s=Sum("amount_cents"))
            .values_list("account_id", "s")
        )
        owing = {lot_id: sums.get(acc, 0) or 0 for lot_id, acc in accounts.items()}
        owing = {k: v for k, v in owing.items() if v > 0}
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=list(owing))}
    records = in_force_map(owing)
    rows = []
    for lot_id, cents in owing.items():
        lot = lots.get(lot_id)
        if lot is None:
            continue
        rec = records.get(lot_id)
        rows.append(
            {
                "lot": lot,
                "opening_cents": cents,
                "record": rec,
                "own": conflicts.own_matter(user, lot),
            }
        )
    rows.sort(key=lambda r: r["lot"].sort_key)
    return rows


def history(lot_id: int) -> list[CarriedCollectionStage]:
    with system_access("carried collection stage history"):
        return list(CarriedCollectionStage.objects.filter(lot_id=lot_id).order_by("-id"))
