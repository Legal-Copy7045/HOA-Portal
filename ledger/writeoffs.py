"""Bad-debt write-offs (owner-approved, 0.55.0).

When an owner's balance is judged uncollectible (a bankruptcy discharge, a
foreclosure or sheriff's sale, the statute of limitations, a balance too
small to pursue), the board writes off specific open charges:

* **Propose** (``propose``, board or manager, ``writeoff.propose``): open
  charges of one ownership account, a reason category and a citation (the
  collection policy section or the board resolution), and what happens to
  any lien. Never on one's own home or an account one is or was on the deed
  of (D65, D87). A charge sits in one pending proposal at a time.
* **Approve** (``approve``, ``writeoff.approve``: board only, never the
  manager): a board member other than the proposer (two people; in initial
  setup mode one board member with a fresh second factor, recorded as
  approved alone, D112), never on their own home. Approval posts one
  ``write_off`` ledger entry per charge for what is still open on it then,
  applied to that charge: the charge is closed but stays on the record (it
  is not reversed). The journal books each against ``6800 Bad debt`` in the
  fund of the charge's income (a special assessment's levy fund, else
  operating). Collections stop because nothing is open: no late fees,
  interest or letters; an open collection case with nothing left past due on
  its account is closed by the approver with a note.
* **Decline** (``decline``): a board member, with a note.
* **Lien**: a write-off never releases a lien. The proposal says whether no
  lien is recorded, one stays, or the board also releases it (recorded on the
  case's legal timeline). While a lien stays on a written-off debt, the lien
  release reminder stays quiet (``lien_stays``).
* **Recovery** (``recover``): money later received for written-off charges
  is applied as a recovery, not as a credit. Accrual method (D138): the
  receivable is reinstated by a ``wo_recovery`` entry (posted on the account,
  oldest write-off first) and the money pays it at once. If the charge was
  written off in the same fiscal year, the reinstatement takes the bad debt
  expense back; if in an earlier year (its books reported or closed), the
  reinstatement is income of this year, ``4960 Recovered bad debt``, so a
  closed year is never touched and this year's expense never goes negative.
  Money recorded with the recovery (board or manager, ``writeoff.recover``)
  is posted with it; credit already on the account is applied only by a
  board member (``writeoff.apply_credit``): it decides that an owner's
  credit goes to an old debt (never automatic: a bankruptcy discharge bars
  collecting the debt, and a prepayment must not vanish into it).

Owners never see a proposal or a reason; their statement shows each charge
"Written off" and, later, any recovery. Every row is append-only.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from ledger import writeoff_audit  # noqa: F401  (registers the audit actions)
from ledger.models import (
    CollectionCase,
    EntryKind,
    LedgerEntry,
    RecoveryMethod,
    WriteOff,
    WriteOffCharge,
    WriteOffDecision,
    WriteOffDecisionKind,
    WriteOffFund,
    WriteOffLien,
    WriteOffPosting,
    WriteOffReason,
    WriteOffRecovery,
)

PROPOSED, APPROVED, DECLINED = "proposed", "approved", "declined"
STATUS_LABELS = {
    PROPOSED: "Waiting for board approval",
    APPROVED: "Written off",
    DECLINED: "Declined",
}
_LOT_LOCK = "ledger_writeoff_lot"

RULE = "ledger.writeoff"  # its approval rule (D181, core.approval_rules)


class WriteOffError(ValueError):
    """A step the service refuses (the page shows it)."""


def _user(actor):
    return None if actor is SYSTEM else actor


def _refuse_own(actor, obj, action: str, request=None) -> None:
    conflicts.refuse(
        actor, obj, area="write_off", action=action, request=request, error=WriteOffError
    )


def _refuse_own_account(actor, account_id, action: str, request=None) -> None:
    from community.models import Account

    if actor is SYSTEM or account_id is None:
        return
    with system_access("write-off: own account"):
        account = Account.objects.filter(pk=account_id).first()
    if account is not None:
        _refuse_own(actor, account, action, request)


# --- Reading ------------------------------------------------------------------------------


def status(wo: WriteOff) -> str:
    with system_access("write-off decision"):
        decision = WriteOffDecision.objects.filter(write_off_id=wo.pk).first()
    if decision is None:
        return PROPOSED
    return APPROVED if decision.kind == WriteOffDecisionKind.APPROVED else DECLINED


@internal("write-off fund")
def charge_fund(charge: LedgerEntry) -> str:
    """The fund a charge's income belongs to: a special assessment
    installment's levy fund (D75), every other owner charge operating."""
    from ledger.models import SpecialAssessmentCharge

    ids = [i for i in (charge.pk, charge.moved_from_id) if i]
    fund = (
        SpecialAssessmentCharge.objects.filter(entry_id__in=ids)
        .values_list("installment__assessment__fund", flat=True)
        .first()
    )
    return fund if fund == WriteOffFund.RESERVE else WriteOffFund.OPERATING


@internal("write-off: pending charges")
def pending_charge_ids(lot_id: int) -> set[int]:
    """Charges in a proposal still waiting for the board."""
    decided = WriteOffDecision.objects.values_list("write_off_id", flat=True)
    return set(
        WriteOffCharge.objects.filter(write_off__lot_id=lot_id)
        .exclude(write_off_id__in=decided)
        .values_list("charge_id", flat=True)
    )


@internal("write-off candidates")
def candidates(lot_id: int, account_id: int | None) -> list:
    """Open charges of the account that may be proposed for write-off."""
    from ledger import allocation

    if account_id is None:
        return []
    pending = pending_charge_ids(lot_id)
    return [
        c
        for c in allocation.open_charges(lot_id, account=account_id)
        if c.entry.pk not in pending and c.entry.kind != EntryKind.WRITE_OFF_RECOVERY
    ]


@internal("write-off: recovered")
def recovered_cents(posting: WriteOffPosting) -> int:
    return (
        WriteOffRecovery.objects.filter(posting=posting).aggregate(s=Sum("amount_cents"))["s"] or 0
    )


@internal("write-off: recovered per charge")
def recovered_on() -> dict[int, int]:
    """Charge id -> what an owner paid later of the part written off on it, also under the
    id of the copy a sale recorded late moved the charge to."""
    rows = WriteOffRecovery.objects.values_list("posting__charge").annotate(s=Sum("amount_cents"))
    out = dict(rows)
    new = dict(out)
    for _move in range(20):  # a charge may have moved more than once
        copies = LedgerEntry.objects.filter(moved_from__in=new).values_list("pk", "moved_from")
        new = {copy: new[charge] for copy, charge in copies if copy not in out}
        if not new:
            break
        out.update(new)
    return out


@internal("write-off: unrecovered")
def unrecovered_cents(wo: WriteOff) -> int:
    posted = WriteOffPosting.objects.filter(write_off=wo).aggregate(s=Sum("amount_cents"))["s"] or 0
    back = WriteOffRecovery.objects.filter(write_off=wo).aggregate(s=Sum("amount_cents"))["s"] or 0
    return posted - back


def _account_now(wo: WriteOff) -> int:
    """The account the write-off's entries sit on now (they follow a move to
    another ownership account after a backdated sale, D34-fixmoney-1)."""
    with system_access("write-off: account now"):
        posting = WriteOffPosting.objects.filter(write_off=wo).select_related("entry").first()
        if posting is None:
            return wo.account_id
        entry = posting.entry
        seen = 0
        while seen < 20:
            copy = LedgerEntry.objects.filter(moved_from=entry).first()
            if copy is None:
                break
            entry, seen = copy, seen + 1
        return entry.account_id or wo.account_id


@internal("write-off: credit available")
def credit_available(wo: WriteOff) -> int:
    from ledger import allocation

    return allocation.unapplied_credit(wo.lot_id, account=_account_now(wo))


def overview(wo: WriteOff) -> dict:
    with system_access("write-off overview"):
        charges = list(WriteOffCharge.objects.filter(write_off=wo).select_related("charge"))
        postings = list(WriteOffPosting.objects.filter(write_off=wo).select_related("entry"))
        recoveries = list(
            WriteOffRecovery.objects.filter(write_off=wo).select_related("entry", "payment")
        )
        decision = WriteOffDecision.objects.filter(write_off=wo).select_related("by").first()
    from ledger.allocation import charge_title

    st = status(wo)
    posted = {p.charge_id: p for p in postings}
    rows = [
        {
            "charge": c.charge,
            "title": charge_title(c.charge),
            "proposed_cents": c.amount_cents,
            "fund": c.get_fund_display(),
            "posting": posted.get(c.charge_id),
        }
        for c in charges
    ]
    return {
        "write_off": wo,
        "status": st,
        "status_label": STATUS_LABELS[st],
        "rows": rows,
        "decision": decision,
        "postings": postings,
        "recoveries": recoveries,
        "written_off_cents": sum(p.amount_cents for p in postings),
        "recovered_cents": sum(r.amount_cents for r in recoveries),
        "unrecovered_cents": unrecovered_cents(wo) if st == APPROVED else 0,
        "credit_cents": credit_available(wo) if st == APPROVED else 0,
        "lien_open": _lien_open(wo.lot_id),
    }


def _lien_open(lot_id: int) -> bool:
    """A filed lien not yet released on the home's collection cases (D82)."""
    from ledger import legal

    with system_access("write-off: lien"):
        cases = list(CollectionCase.objects.filter(lot_id=lot_id))
    return any(legal.summary(case)["open_lien"] for case in cases)


@internal("write-off: lien stays")
def lien_stays(lot_id: int) -> bool:
    """An approved write-off on the home keeps its lien and is not fully
    recovered: the lien still secures that debt, so no release is due."""
    approved = WriteOffDecision.objects.filter(
        kind=WriteOffDecisionKind.APPROVED, write_off__lot_id=lot_id
    ).values_list("write_off_id", flat=True)
    return any(
        unrecovered_cents(wo) > 0
        for wo in WriteOff.objects.filter(pk__in=list(approved), lien=WriteOffLien.KEPT)
    )


def rows(statuses=None) -> list[dict]:
    """Every write-off, newest first, with status and amounts (board list)."""
    with system_access("write-off list"):
        items = list(WriteOff.objects.select_related("lot", "proposed_by"))
    out = []
    for wo in items:
        st = status(wo)
        if statuses and st not in statuses:
            continue
        out.append(
            {
                "write_off": wo,
                "status": st,
                "status_label": STATUS_LABELS[st],
                "unrecovered_cents": unrecovered_cents(wo) if st == APPROVED else 0,
            }
        )
    return out


@internal("write-offs by year")
def year_rows(fiscal_year: int) -> list[dict]:
    """Write-offs posted and recoveries received in a fiscal year (reports)."""
    from ledger.allocation import charge_title
    from ledger.books import periods

    start, end = periods.year_bounds(fiscal_year)
    out = []
    for p in WriteOffPosting.objects.filter(entry__posted_on__range=(start, end)).select_related(
        "entry", "charge", "write_off", "write_off__lot"
    ):
        out.append(
            {
                "on": p.entry.posted_on,
                "lot": p.write_off.lot,
                "what": "Written off",
                "charge": charge_title(p.charge),
                "reason": p.write_off.get_reason_display(),
                "citation": p.write_off.citation,
                "fund": p.get_fund_display(),
                "cents": p.amount_cents,
                "write_off_id": p.write_off_id,
            }
        )
    for r in WriteOffRecovery.objects.filter(entry__posted_on__range=(start, end)).select_related(
        "entry", "posting__charge", "write_off", "write_off__lot"
    ):
        out.append(
            {
                "on": r.entry.posted_on,
                "lot": r.write_off.lot,
                "what": "Recovered (" + r.get_method_display().split(" (")[0].lower() + ")",
                "charge": charge_title(r.posting.charge),
                "reason": r.write_off.get_reason_display(),
                "citation": r.write_off.citation,
                "fund": r.get_fund_display(),
                "cents": -r.amount_cents,
                "write_off_id": r.write_off_id,
            }
        )
    return sorted(out, key=lambda r: (r["on"], r["write_off_id"]))


@dataclass
class YearTotals:
    written_off_cents: int
    recovered_cents: int


def year_totals(fiscal_year: int) -> YearTotals:
    items = year_rows(fiscal_year)
    return YearTotals(
        sum(r["cents"] for r in items if r["cents"] > 0),
        -sum(r["cents"] for r in items if r["cents"] < 0),
    )


class JournalRoles:
    """What the journal needs about write-off and recovery entries: the fund
    and, for a recovery, the method. Entries moved to another ownership
    account and reversals find their original's row."""

    def __init__(self, entries):
        ids = set()
        for e in entries:
            if e.kind in (EntryKind.WRITE_OFF, EntryKind.WRITE_OFF_RECOVERY) or (
                e.kind == EntryKind.REVERSAL
            ):
                ids.update(i for i in (e.pk, e.reverses_id, e.moved_from_id) if i)
        with system_access("journal: write-offs"):
            # A moved copy's original (and that one's) holds the row.
            for _ in range(3):
                more = set(
                    LedgerEntry.objects.filter(pk__in=ids, moved_from__isnull=False).values_list(
                        "moved_from_id", flat=True
                    )
                )
                if more <= ids:
                    break
                ids |= more
            self.funds = dict(
                WriteOffPosting.objects.filter(entry_id__in=ids).values_list("entry_id", "fund")
            )
            self.recoveries = {
                e: (f, m)
                for e, f, m in WriteOffRecovery.objects.filter(entry_id__in=ids).values_list(
                    "entry_id", "fund", "method"
                )
            }
            self.origin = dict(
                LedgerEntry.objects.filter(pk__in=ids, moved_from__isnull=False).values_list(
                    "pk", "moved_from_id"
                )
            )

    def _find(self, e, table):
        for start in (e.pk, e.reverses_id):
            key, hops = start, 0
            while key and hops < 5:
                if key in table:
                    return table[key]
                key, hops = self.origin.get(key), hops + 1
        return None

    def fund_of(self, e) -> str:
        return self._find(e, self.funds) or WriteOffFund.OPERATING

    def recovery_of(self, e) -> tuple[str, str]:
        return self._find(e, self.recoveries) or (WriteOffFund.OPERATING, RecoveryMethod.INCOME)


# --- Waiting on the board (My items, the board agenda) -------------------------------------


def waiting() -> list[WriteOff]:
    """Proposals still waiting for a board member's decision, oldest first
    (the board agenda's record source, ``governance.record_sources``)."""
    with system_access("write-offs waiting for the board"):
        decided = WriteOffDecision.objects.values_list("write_off_id", flat=True)
        return list(
            WriteOff.objects.exclude(pk__in=decided)
            .select_related("lot", "proposed_by")
            .order_by("created_at", "pk")[:100]
        )


def may_decide(user, wo: WriteOff) -> bool:
    """Whether ``user`` is asked to decide this proposal: a board member
    (``writeoff.approve``) other than the proposer, never on their own home
    or an account they are or were on the deed of (D65, D87)."""
    return (
        can(user, "writeoff.approve")
        and wo.proposed_by_id != user.pk
        and not conflicts.is_own(user, wo)  # its home and its account (D65, D87)
    )


def board_items(user) -> list:
    """My items (and so the dashboard): write-offs waiting for this board
    member's decision. Owner report 2026-12-12: a proposal reached nobody."""
    from django.urls import reverse

    from core.money import format_cents
    from core.my_items import Item
    from core.people import display_name

    if not can(user, "writeoff.approve"):
        return []
    out = []
    for wo in waiting():
        if not may_decide(user, wo):
            continue
        link = reverse("writeoff_detail", args=[wo.pk])
        out.append(
            Item(
                "Collections",
                f"Approve or decline a {format_cents(wo.total_cents)} write-off on {wo.lot.label}",
                f"{wo.get_reason_display()}. Proposed by {display_name(wo.proposed_by)}; a board "
                "member other than the proposer decides.",
                link,
                "warning",
                # Decisions waiting for you (D134): listed with its own page,
                # never decided in a batch.
                decision=("write_off", wo.pk),
                action_label="Review",
                action_url=link,
            )
        )
    return out


# --- Propose, approve, decline ------------------------------------------------------------


def propose(
    *,
    lot,
    charge_ids,
    reason: str,
    citation: str,
    lien: str,
    note: str = "",
    account_id: int | None = None,
    actor,
    request=None,
) -> WriteOff:
    """Propose writing off chosen open charges of one ownership account
    (today's, by default)."""
    from ledger import accounts

    require(actor, "writeoff.propose")
    _refuse_own(actor, lot, "propose", request)
    with system_access("write-off account"):
        account_id = accounts.check_account(lot.pk, account_id)
        if account_id is None:
            account_id = accounts.current_account_id(lot.pk)
    if account_id is None:
        raise WriteOffError("This home has no ownership account to write charges off.")
    _refuse_own_account(actor, account_id, "propose", request)
    if reason not in WriteOffReason.values:
        raise WriteOffError("Choose why the charges cannot be collected.")
    citation = " ".join((citation or "").split())[:300]
    if not citation:
        raise WriteOffError(
            "Cite the collection policy section or the board resolution that allows the write-off."
        )
    note = (note or "").strip()[:2000]
    if reason == WriteOffReason.UNCOLLECTIBLE and not note:
        raise WriteOffError("Say why the charges cannot be collected.")
    if lien not in WriteOffLien.values:
        raise WriteOffError("Say what happens to any lien.")
    try:
        wanted = [int(c) for c in charge_ids or []]
    except (TypeError, ValueError) as exc:
        raise WriteOffError("Choose charges from this account's open charges.") from exc
    if not wanted:
        raise WriteOffError("Choose at least one open charge to write off.")
    with transaction.atomic():
        lock(_LOT_LOCK, lot.pk)
        open_ = {c.entry.pk: c for c in candidates(lot.pk, account_id)}
        if any(c not in open_ for c in wanted):
            raise WriteOffError(
                "Choose charges from this account's open charges (a charge already in a "
                "proposal waiting for the board cannot be chosen again)."
            )
        chosen = [open_[c] for c in dict.fromkeys(wanted)]
        total = sum(c.open_cents for c in chosen)
        wo = WriteOff.objects.create(
            lot=lot,
            account_id=account_id,
            reason=reason,
            citation=citation,
            note=note,
            lien=lien,
            total_cents=total,
            proposed_by=actor,
        )
        WriteOffCharge.objects.bulk_create(
            [
                WriteOffCharge(
                    write_off=wo,
                    charge=c.entry,
                    amount_cents=c.open_cents,
                    fund=charge_fund(c.entry),
                )
                for c in chosen
            ]
        )
        record_event(
            "writeoff.proposed",
            actor=actor,
            request=request,
            target=wo,
            metadata={
                "write_off_id": wo.pk,
                "lot_id": lot.pk,
                "amount_cents": total,
                "charges": len(chosen),
                "reason": reason,
            },
        )
    from core import approval_rules

    # Under "one board member + notice" the board is told (nothing by default:
    # another board member approves, asked in their My items).
    approval_rules.announce_notice(
        RULE,
        _user(actor),
        what=f"write off an owner's charges (write-off #{wo.pk})",
        started_at=wo.created_at,
    )
    return wo


def _fresh(wo: WriteOff) -> WriteOff:
    with system_access("write-off"):
        return WriteOff.objects.select_related("lot").get(pk=wo.pk)


def approve(wo: WriteOff, *, note: str = "", actor, request=None) -> list[WriteOffPosting]:
    """A board member other than the proposer approves: each charge's open
    amount is closed by a ``write_off`` entry; collections on them stop."""
    from core import approval_rules
    from ledger import allocation
    from ledger.books.periods import open_date

    require(actor, "writeoff.approve")
    wo = _fresh(wo)
    waiting_only = "Only a write-off waiting for approval can be approved."
    if status(wo) != PROPOSED:  # before any check that couldn't help (#556)
        raise WriteOffError(waiting_only)
    _refuse_own(actor, wo, "approve", request)
    _refuse_own_account(actor, wo.account_id, "approve", request)
    alone = ""
    if wo.proposed_by_id == actor.pk:
        alone = approval_rules.alone(RULE, actor, request, started_at=wo.created_at)
        if not alone:
            raise WriteOffError(
                approval_rules.refusal(
                    RULE,
                    "You proposed this write-off; another board member approves it (two people).",
                )
            )
    today = open_date(timezone.localdate())
    with transaction.atomic():
        lock(WriteOff, wo.pk)
        # The lot's allocation lock first: no payment lands between reading
        # what is open and posting the write-off against it.
        allocation.lock_lot(wo.lot_id)
        if status(wo) != PROPOSED:
            raise WriteOffError(waiting_only)
        if alone:
            approval_rules.record_alone(RULE, actor, request, "writeoff.approve", wo, basis=alone)
        with system_access("write-off approval"):
            book = allocation.load_book(wo.lot_id)
            lines = list(WriteOffCharge.objects.filter(write_off=wo).select_related("charge"))
        postings = []
        for line in lines:
            cents = min(line.amount_cents, book.remaining(line.charge_id))
            if cents <= 0:
                continue  # paid (or reversed) since it was proposed
            entry = LedgerEntry(
                lot_id=wo.lot_id,
                account_id=line.charge.account_id,
                posted_on=today,
                kind=EntryKind.WRITE_OFF,
                amount_cents=-cents,
                description=(
                    f"Written off: {allocation.charge_title(line.charge, official=True)}"[:200]
                ),
                reference=f"Write-off {wo.pk}"[:40],
                posted_by=actor,
            )
            entry._apply_to = [line.charge_id]  # read by ledger.allocation
            entry.save()
            postings.append(
                WriteOffPosting.objects.create(
                    write_off=wo,
                    charge=line.charge,
                    entry=entry,
                    amount_cents=cents,
                    fund=line.fund,
                )
            )
            book.load_application(entry.pk, line.charge_id, cents)
        if not postings:
            raise WriteOffError(
                "Nothing is open on these charges any more: decline the write-off instead."
            )
        try:
            WriteOffDecision.objects.create(
                write_off=wo, kind=WriteOffDecisionKind.APPROVED, note=note[:500], by=actor
            )
        except IntegrityError as exc:
            raise WriteOffError("This write-off was already decided.") from exc
        closed = _close_case(wo, actor, request)
        record_event(
            "writeoff.approved",
            actor=actor,
            request=request,
            target=wo,
            metadata={
                "write_off_id": wo.pk,
                "lot_id": wo.lot_id,
                "amount_cents": sum(p.amount_cents for p in postings),
                "charges": len(postings),
                "case_closed": closed,
            },
        )
    return postings


def _close_case(wo: WriteOff, actor, request) -> bool:
    """Close the home's open collection case when nothing is left past due
    on the case's account (the approver closes it, with a note)."""
    from core.workflow import WorkflowError
    from ledger import services
    from ledger.accounts import case_account_id

    with system_access("write-off: open case"):
        case = CollectionCase.objects.filter(lot_id=wo.lot_id).exclude(state="closed").first()
    if case is None or case_account_id(case) != wo.account_id:
        return False
    if services.past_due(wo.lot_id, account=wo.account_id) > 0:
        return False
    try:
        with transaction.atomic():
            services.COLLECTION.apply(
                case,
                "close",
                actor=actor,
                request=request,
                note=f"Charges written off by the board (write-off #{wo.pk}).",
            )
    except (WorkflowError, PermissionDenied):
        return False
    return True


def decline(wo: WriteOff, *, note: str, actor, request=None) -> WriteOffDecision:
    require(actor, "writeoff.approve")
    wo = _fresh(wo)
    waiting_only = "Only a write-off waiting for approval can be declined."
    if not (note or "").strip():
        raise WriteOffError("Say why the write-off is declined.")
    if status(wo) != PROPOSED:  # before any check that couldn't help (#556)
        raise WriteOffError(waiting_only)
    _refuse_own(actor, wo, "decline", request)
    with transaction.atomic():
        lock(WriteOff, wo.pk)
        if status(wo) != PROPOSED:
            raise WriteOffError(waiting_only)
        decision = WriteOffDecision.objects.create(
            write_off=wo, kind=WriteOffDecisionKind.DECLINED, note=note.strip()[:500], by=actor
        )
        record_event(
            "writeoff.declined",
            actor=actor,
            request=request,
            target=wo,
            metadata={"write_off_id": wo.pk, "lot_id": wo.lot_id},
        )
    return decision


# --- Recovery -----------------------------------------------------------------------------


def _method(posting: WriteOffPosting, on: datetime.date) -> str:
    from ledger.books.periods import fiscal_year_of

    same_year = fiscal_year_of(posting.entry.posted_on) == fiscal_year_of(on)
    return RecoveryMethod.EXPENSE if same_year else RecoveryMethod.INCOME


def recover(
    wo: WriteOff,
    *,
    amount_cents: int,
    from_credit: bool = False,
    received_on: datetime.date | None = None,
    method: str = "check",
    reference: str = "",
    actor,
    request=None,
) -> list[WriteOffRecovery]:
    """Apply money received for the written-off charges as a recovery: the
    receivable is reinstated (oldest write-off first) and paid at once, by a
    payment recorded here or (``from_credit``, board only) by credit
    already on the account."""
    from ledger import allocation, services
    from ledger.books.periods import refuse_closed

    require(actor, "writeoff.apply_credit" if from_credit else "writeoff.recover")
    wo = _fresh(wo)
    _refuse_own(actor, wo, "recover", request)
    account_id = _account_now(wo)
    _refuse_own_account(actor, account_id, "recover", request)
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        raise WriteOffError("Enter the amount received, above $0.00.")
    on = timezone.localdate() if from_credit else (received_on or timezone.localdate())
    if on > timezone.localdate():
        raise WriteOffError("The date received cannot be in the future.")
    refuse_closed(on, error=WriteOffError, what="The date received")
    reference = (reference or "").strip()[:40]
    method = (method or "check").strip().lower()[:20]
    if not from_credit:
        if method in services.ONLINE_METHODS:
            raise WriteOffError("Online payments are recorded automatically from Stripe.")
        if services._ACCOUNT_NUMBER.search(reference.replace(" ", "").replace("-", "")):
            raise WriteOffError("Enter a check number or short reference, never an account number.")
    with transaction.atomic():
        lock(WriteOff, wo.pk)
        allocation.lock_lot(wo.lot_id)
        if status(wo) != APPROVED:
            raise WriteOffError("Only an approved write-off can be recovered.")
        if not from_credit:
            # Under the home's lock, as every payment entry path checks it.
            with system_access("write-off: duplicate reference"):
                if services._duplicate_reference(wo.lot, reference):
                    raise WriteOffError(f"Payment {reference} for this home is already recorded.")
        left = unrecovered_cents(wo)
        if amount_cents > left:
            raise WriteOffError(
                f"Only {_money(left)} of these charges is still written off; record the rest "
                "as a normal payment on the account."
            )
        if from_credit and amount_cents > credit_available(wo):
            raise WriteOffError(
                f"The account has {_money(credit_available(wo))} of credit to apply."
            )
        with system_access("write-off postings"):
            postings = list(
                WriteOffPosting.objects.filter(write_off=wo).select_related("entry", "charge")
            )
        posted = max((p.entry.posted_on for p in postings), default=None)
        if posted is not None and on < posted:
            # BUG-008 (0.55.0 full check): a recovery never comes before the
            # write-off it recovers (nor lands in an earlier fiscal year).
            raise WriteOffError(
                f"The date received is before the write-off was posted ({posted:%B %-d, %Y})."
            )
        plan, todo = [], amount_cents
        for p in postings:
            part = min(todo, p.amount_cents - recovered_cents(p))
            if part > 0:
                plan.append((p, part))
                todo -= part
        entries = []
        for p, part in plan:
            entry = LedgerEntry(
                lot_id=wo.lot_id,
                account_id=account_id,
                posted_on=on,
                kind=EntryKind.WRITE_OFF_RECOVERY,
                amount_cents=part,
                description=f"Recovered: {allocation.charge_title(p.charge, official=True)}"[:200],
                reference=f"Write-off {wo.pk}"[:40],
                posted_by=actor,
            )
            if not from_credit:
                entry._defer_allocation = True  # paid by the payment below
            entry.save()
            entries.append(entry)
        payment = None
        if not from_credit:
            payment = LedgerEntry(
                lot_id=wo.lot_id,
                account_id=account_id,
                posted_on=on,
                kind=EntryKind.PAYMENT,
                amount_cents=-amount_cents,
                description=f"Payment ({method}): recovery of written-off charges"[:200],
                reference=reference,
                posted_by=actor,
            )
            payment._defer_allocation = True
            payment.save()
            # Number and apply them together: the payment pays the
            # reinstated amounts first (as a payment moved with its charges).
            allocation.post_moved(
                wo.lot_id,
                [(e, []) for e in entries] + [(payment, [e.pk for e in entries])],
            )
        rows = [
            WriteOffRecovery.objects.create(
                write_off=wo,
                posting=p,
                entry=entry,
                payment=payment,
                amount_cents=part,
                fund=p.fund,
                method=_method(p, on),
                recorded_by=actor,
            )
            for (p, part), entry in zip(plan, entries, strict=True)
        ]
        if payment is not None:
            record_event(
                "ledger.payment_recorded",
                actor=actor,
                request=request,
                target=payment,
                metadata={"lot_id": wo.lot_id, "amount_cents": amount_cents},
            )
        record_event(
            "writeoff.recovered",
            actor=actor,
            request=request,
            target=wo,
            metadata={
                "write_off_id": wo.pk,
                "lot_id": wo.lot_id,
                "amount_cents": amount_cents,
                "from_credit": from_credit,
            },
        )
    return rows


def _money(cents: int) -> str:
    from core.money import format_cents

    return format_cents(cents)


def written_off_by_charge(lot_id: int) -> dict[int, int]:
    """Charge id -> cents written off on it (approved postings)."""
    with system_access("written off by charge"):
        out: dict[int, int] = defaultdict(int)
        for charge_id, cents in WriteOffPosting.objects.filter(
            write_off__lot_id=lot_id
        ).values_list("charge_id", "amount_cents"):
            out[charge_id] += cents
    return dict(out)


def refuse_reversal(entry: LedgerEntry, error=WriteOffError) -> None:
    """A write-off is the board's two-person decision, and a recovery pays a
    reinstated debt: neither entry, nor a charge written off, is reversed by
    hand (the generic Reverse action). Money back is a recovery."""
    if entry.kind in (EntryKind.WRITE_OFF, EntryKind.WRITE_OFF_RECOVERY):
        raise error(
            "Write-offs and recoveries are not reversed by hand: they come from the "
            "board's write-off page."
        )
    with system_access("write-off: reversal check"):
        written = WriteOffPosting.objects.filter(charge_id=entry.pk).exists()
    if written:
        raise error(
            "This charge was written off by the board: it stays on the record, and money "
            "received for it is recorded as a recovery on the write-off page."
        )
