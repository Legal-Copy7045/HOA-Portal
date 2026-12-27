"""Refund requests for online payments (owner 2026-12-17, D-REFUND-REQUEST).

The owner's question: "is there any ability for the board to process a
refund to a homeowner that perhaps paid 400 instead of 40?" The portal's
Stripe key stays restricted: it cannot refund (pull only, no webhook,
D32-payments, CLM-028). So the portal holds the approval trail and the
bookkeeping, and a person makes the refund itself in the Stripe Dashboard:

* **Ask.** On the home's account page a board member (``payments.manage``)
  picks "Refund this payment" on an online payment, with the amount off the
  account and the reason. The amount is at most what is left of the
  payment and at most the account's credit (as a disbursement refund,
  less other refund requests still open on the account). Payments older
  than ``MAX_DAYS`` are refused (bank refunds must go within 180 days at
  Stripe): refund those by check (Disbursements). One open request per
  payment.
* **Approve.** A different board member approves or refuses
  (``payments.refund_approve``), by the approval rule
  ``payments.refund_request`` (D181: "one board member who did not start
  it" by default, the setup-mode and sole board member fallbacks, the
  escalation the board may set). Nobody acts on their own home or an
  account they are or were on the deed of (D65, D87). The proposer may
  withdraw a request still waiting.
* **Refund at Stripe.** Once approved, the request's page gives the steps
  for that exact payment: its Stripe reference, a link to it in the
  Dashboard, the amount to type (the account part plus its pro-rata share
  of any card surcharge, which card rules require to go back too) and the
  reason to pick. Board pages name Stripe; owners' pages and emails never
  name the payment supplier.
* **Recorded by itself.** Every 15 minutes the poller lists the refunds
  made at Stripe in the last two hours (``payments.sync.poll_recent_refunds``,
  one call); a refund of exactly the
  approved Stripe amount is recorded on the account with the same entry as
  "Record on the account" (``ledger.record_online_refund``), the request
  closes, the "Refund to record" item is created already done, and the
  owners are told by email (``tell_owners``). A refund of another amount
  is flagged on the request and keeps today's manual path.
* **Never made.** An approved request not made within ``REMIND_DAYS`` is
  emailed to the board once and shows to every board member in My items;
  any board member may cancel an approved request with a reason.

Records are append-only (``RefundRequest``, ``RefundStep``: model, database
trigger, runtime-role grants); owners never see a request. Audit events
carry ids and amounts only.
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from payments.models import (
    REFUND_FINAL,
    AlertKind,
    EventKind,
    PaymentAlert,
    RefundRequest,
    RefundStep,
    RefundStepKind,
    StripeEvent,
    StripePayment,
)

BY_HAND = "Record it by hand, then cancel the request."
PROPOSE = "payments.manage"
APPROVE = "payments.refund_approve"
RULE = "payments.refund_request"  # its approval rule (D181, core.approval_rules)
logger = logging.getLogger(__name__)

MAX_DAYS = 170  # Stripe takes bank refunds within 180 days of the payment
REMIND_DAYS = 3
REASON_MIN, REASON_MAX = 3, 300
NOTE_MAX = 500


class RefundRequestError(ValueError):
    """A refusal; the message is safe to show."""


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


# --- What a payment allows ------------------------------------------------------------------


def refunded_so_far(payment) -> tuple[int, int]:
    """(total refunded at Stripe, of which surcharge) for this payment."""
    from payments.services import refund_portions

    with system_access("refund request: refunds seen"):
        parts = refund_portions(payment)
    total = sum(ev.amount_cents for ev, _s, _b in parts)
    surcharge = sum(s for _ev, s, _b in parts)
    return total, surcharge


def stripe_amount(payment, account_cents: int) -> int:
    """What to refund at Stripe so that ``account_cents`` comes off the
    account: the smallest amount whose payment part (``surcharge_share``,
    the rule ``refund_portions`` records with) is ``account_cents``. Without
    a surcharge the two are the same."""
    from payments.models import AlertKind, PaymentAlert
    from payments.services import surcharge_share

    if not payment.surcharge_cents:
        return account_cents
    refunded, surcharge_refunded = refunded_so_far(payment)
    left = payment.base_cents + payment.surcharge_cents - refunded
    # A refund of exactly a surcharge that is owed back is read as that surcharge
    # (``refund_portions``), so nothing would come off the account.
    surcharge_only = not surcharge_refunded and (
        PaymentAlert.objects.unscoped("refund request: surcharge owed back")
        .filter(kind=AlertKind.SURCHARGE_REFUND, key=payment.payment_intent_id)
        .exists()
    )
    for amount in range(account_cents, min(left, account_cents + payment.surcharge_cents) + 1):
        part = surcharge_share(payment, refunded, surcharge_refunded, amount)
        if amount - part == account_cents:
            if surcharge_only and amount == payment.surcharge_cents:
                raise RefundRequestError(
                    f"A refund of {format_cents(amount)} is the same as the card surcharge "
                    "still to be given back on this payment, so it would be recorded as the "
                    "surcharge. Refund the surcharge first, or refund a slightly different "
                    "amount."
                )
            return amount
        if amount - part > account_cents:
            break
    # Rounding skips this exact amount: the nearest above (the account part
    # then follows the refund made, as any refund recorded by hand).
    return min(left, amount)


def _account_now(payment) -> int | None:
    """The account the payment is on today: the one it moved to after a sale
    recorded with an earlier date, or the board's reassign (catch-up #462
    SIR-954). A reversed payment's is the one it was paid on."""
    from ledger import services as ledger

    return (ledger.live_copy(payment.entry) or payment.entry).account_id


def _account_credit(lot_id, account_id) -> int:
    from ledger import services as ledger

    if account_id is None:
        return 0
    with system_access("refund request: account credit"):
        balance = ledger.balance(lot_id, account=account_id)
    return max(0, -balance)


def _open_on_account(account_id, *, exclude=None) -> int:
    """Account amounts of requests still open on this account."""
    total = 0
    with system_access("refund request: open on account"):
        rows = RefundRequest.objects.filter(account_id=account_id).exclude(
            steps__kind__in=REFUND_FINAL
        )
        if exclude is not None:
            rows = rows.exclude(pk=exclude.pk)
        for req in rows:
            total += req.account_cents
    return total


def held_by_account(lot_id) -> dict[int, int]:
    """Account -> cents of the home's approved requests whose refund is still to come:
    on the account the payment is on now. Where a refund of another amount was seen, that
    amount until the board recorded it (#744): the money has left the association."""
    held: dict[int, int] = {}
    for req in _approved_open(lot_id=lot_id):
        account_id = _account_now(req.payment)
        if account_id is None or _taken_back(req.payment):
            continue
        cents = req.account_cents
        if any(s.kind == RefundStepKind.MISMATCH for s in steps(req)) and _made(req):
            cents = _seen_not_recorded(req)
        elif _made_by_hand(req):
            continue
        if cents > 0:
            held[account_id] = held.get(account_id, 0) + cents
    return held


def _seen_not_recorded(req) -> int:
    """Cents off the account of the refunds Stripe shows since the request was made that
    the board has not recorded (or closed with a note) yet."""
    from payments.services import refund_portions

    with system_access("refund request: seen, not recorded"):
        parts = {
            event.stripe_id: base
            for event, _surcharge, base in refund_portions(req.payment)
            if base and event.seen_at >= req.proposed_at
        }
        done = PaymentAlert.objects.filter(
            kind=AlertKind.REFUND, key__in=parts, resolved_at__isnull=False
        ).values_list("key", flat=True)
        for key in done:
            parts.pop(key, None)
    return sum(parts.values())


def _made_by_hand(req) -> bool:
    """The refund was made and the board dealt with it by hand, because it could not be
    recorded by itself: no credit is kept for it any more, also before the request is
    canceled."""
    made = _made(req)
    if not made:
        return False
    with system_access("refund request: recorded by hand"):
        return PaymentAlert.objects.filter(
            kind=AlertKind.REFUND, key__in=made, resolved_at__isnull=False
        ).exists()


def _made(req) -> list[str]:
    """Stripe's refunds of this payment since the request was made: one that failed gave
    nothing back, and one of the card surcharge alone is not this refund. While the request
    is still open, none of them could be recorded by itself."""
    from payments.services import refund_portions

    with system_access("refund request: made at Stripe"):
        return [
            event.stripe_id
            for event, _surcharge, base in refund_portions(req.payment)
            if base and event.seen_at >= req.proposed_at
        ]


def _taken_back(payment) -> bool:
    """Nothing is left to refund: the payment was reversed on the account, or its bank took
    it back (also when that waits for the board, ``sync._returned``)."""
    with system_access("refund request: payment returned"):
        returned = StripeEvent.objects.filter(payment=payment, kind=EventKind.RETURNED).exists()
    return returned or _reversed(payment)


def _check_refunds_reserved(account_id) -> int:
    """Check refunds (Disbursements) proposed or approved on this account and
    not yet issued: the same credit cannot go back twice (release 0.137.0
    review BUG-001)."""
    from ledger import disbursements

    if account_id is None:
        return 0
    with system_access("refund request: check refunds reserved"):
        return disbursements.reserved_cents(account_id, include_online=False)


def _lock_account_credit(lot_id) -> None:
    """The lot's allocation lock, the one Disbursements takes when it checks a
    refund against the credit: no entry posts, and no other refund request or
    check refund reserves the credit, while this one checks it (Aikido 0.137)."""
    from ledger import allocation

    allocation._lock(allocation._LOCK_NAMESPACE, lot_id)


def limits(payment) -> dict:
    """What a refund of this payment may be now: the payment's part still
    not refunded, the account's credit less open requests, and why none
    may be asked ("" when one may)."""
    from payments.services import refund_portions

    with system_access("refund request: limits"):
        base_refunded = sum(b for _ev, _s, b in refund_portions(payment))
    left = max(0, payment.base_cents - base_refunded)
    account_id = _account_now(payment)
    credit = max(
        0,
        _account_credit(payment.lot_id, account_id)
        - _open_on_account(account_id)
        - _check_refunds_reserved(account_id),
    )
    why = ""
    age = timezone.now() - payment.recorded_at
    if age > datetime.timedelta(days=MAX_DAYS):
        why = (
            f"This payment is more than {MAX_DAYS} days old, too late to refund it online. "
            "Refund the credit by check instead (Finance, Disbursements)."
        )
    elif _taken_back(payment):
        why = "This payment was reversed on the account."
    elif open_for_payment(payment) is not None:
        why = "A refund request for this payment is already open."
    elif not left:
        why = "This payment has already been refunded in full."
    elif not credit:
        why = (
            "The account has no credit to refund. A refund is for money paid beyond what "
            "the home owes; correct any charges first."
        )
    return {
        "left_cents": left,
        "credit_cents": credit,
        "max_cents": min(left, credit),
        "base_refunded_cents": base_refunded,
        "why": why,
    }


def _reversed(payment) -> bool:
    """No copy of the payment stands. One moved to another account is reversed
    only where it was: its copy still stands (catch-up #462 SIR-954)."""
    from ledger import services as ledger

    return ledger.live_copy(payment.entry) is None


# --- State ----------------------------------------------------------------------------------

WAITING, APPROVED = "waiting", "approved"
STATUS_WORDS = {
    WAITING: "Waiting for a second board member",
    APPROVED: "Approved: make the refund at Stripe",
    RefundStepKind.REFUSED: "Refused",
    RefundStepKind.WITHDRAWN: "Withdrawn",
    RefundStepKind.CANCELED: "Canceled",
    RefundStepKind.RECORDED: "Refunded and recorded",
}
STATUS_TONES = {
    WAITING: "warning",
    APPROVED: "warning",
    RefundStepKind.REFUSED: "neutral",
    RefundStepKind.WITHDRAWN: "neutral",
    RefundStepKind.CANCELED: "neutral",
    RefundStepKind.RECORDED: "success",
}


def steps(req) -> list[RefundStep]:
    with system_access("refund request: steps"):
        return list(RefundStep.objects.filter(request=req).select_related("by", "entry"))


def status(req, rows=None) -> str:
    rows = steps(req) if rows is None else rows
    kinds = [s.kind for s in rows]
    for kind in REFUND_FINAL:
        if kind in kinds:
            return str(kind)
    return APPROVED if RefundStepKind.APPROVED in kinds else WAITING


def approved_at(req, rows=None):
    rows = steps(req) if rows is None else rows
    return next((s.created_at for s in rows if s.kind == RefundStepKind.APPROVED), None)


def on_its_way(req, rows=None) -> RefundStep | None:
    """The refund somebody made at Stripe that the bank has not confirmed yet: it must
    not be made again (#744). It is recorded on the account once it succeeds. Once Stripe
    says it went through it is no longer on its way, whatever it was for (a card surcharge
    alone is not this refund)."""
    rows = steps(req) if rows is None else rows
    seen = [s for s in rows if s.kind in (RefundStepKind.ON_ITS_WAY, RefundStepKind.NOT_SENT)]
    if not seen or seen[-1].kind != RefundStepKind.ON_ITS_WAY:
        return None
    with system_access("refund request: on its way"):
        arrived = StripeEvent.objects.filter(
            kind=EventKind.REFUND_SEEN, stripe_id=seen[-1].stripe_id
        ).exists()
    return None if arrived else seen[-1]


def waits_for_bank(req, rows=None) -> bool:
    """On its way, and neither seen to go through nor overtaken by the payment's return."""
    return on_its_way(req, rows) is not None and not _taken_back(req.payment) and not _made(req)


ON_ITS_WAY_WORDS = (
    "The refund was made at Stripe and is on its way to the owner, so the request can't be "
    "canceled. If the bank refuses it, the board is asked again."
)


def note_pending(payment, refunds: list[tuple[str, int, str, int]]) -> None:
    """The poller, for each payment with an approved request: ``refunds`` as (Stripe's id,
    amount, status, when it was made in seconds). Notes one that is on its way, and one
    noted before that failed. One made before the board was asked is another refund."""
    for req in _approved_open(payment):
        with transaction.atomic():
            lock(RefundRequest, req.pk)
            rows = steps(req)
            if status(req, rows) != APPROVED:
                continue
            noted = on_its_way(req, rows)
            if noted is not None:
                now = {refund_id: state for refund_id, _amount, state, _made in refunds}
                if now.get(noted.stripe_id) not in ("failed", "canceled"):
                    continue
                RefundStep.objects.create(
                    request=req,
                    kind=RefundStepKind.NOT_SENT,
                    stripe_id=noted.stripe_id,
                    amount_cents=noted.amount_cents,
                )
                _audit("payments.refund_request_not_sent", req)
            asked = req.proposed_at.timestamp()
            before = {s.stripe_id for s in rows if s.kind == RefundStepKind.ON_ITS_WAY}
            pending = [
                r
                for r in refunds
                if r[0]
                and r[0][:255] not in before  # noted once, however long the bank takes (#796)
                and r[2] == "pending"
                and (not r[3] or r[3] >= asked)
            ]
            if pending:
                refund_id, amount, _state, _made = pending[-1]
                RefundStep.objects.create(
                    request=req,
                    kind=RefundStepKind.ON_ITS_WAY,
                    stripe_id=refund_id[:255],
                    amount_cents=amount,
                )
                _audit("payments.refund_request_on_its_way", req, amount_cents=amount)


def open_for_payment(payment):
    with system_access("refund request: open for payment"):
        return (
            RefundRequest.objects.filter(payment=payment)
            .exclude(steps__kind__in=REFUND_FINAL)
            .first()
        )


def _approved_open(payment=None, *, lot_id=None):
    with system_access("refund request: approved"):
        rows = (
            RefundRequest.objects.filter(steps__kind=RefundStepKind.APPROVED)
            .exclude(steps__kind__in=REFUND_FINAL)
            .select_related("payment__entry", "lot")
        )
        if lot_id is not None:
            rows = rows.filter(lot_id=lot_id)
        if payment is not None:
            rows = rows.filter(payment=payment)
        return list(rows.distinct())


def _audit(action, req, actor=None, request=None, **metadata):
    record_event(
        action,
        actor=actor if actor is not SYSTEM else None,
        request=request,
        target=req,
        metadata={
            "refund_request_id": req.pk,
            "payment_id": req.payment_id,
            "lot_id": req.lot_id,
            **metadata,
        },
    )


def _matters(payment: StripePayment) -> list:
    """What makes a payment's refund someone's own matter (D65, D87): the payment
    itself (whoever paid it: the money goes back to their card or bank, SIR-4601), its
    home, and every account it is or was on (a seller's dormant one, and one it only
    passed through, included; release 0.166 review SEC-003)."""
    from community.models import Account

    with system_access("refund request: own matter"):
        accounts = list(Account.objects.filter(pk__in=payment.every_account_id()))
    return [payment, payment.lot, *accounts]


def own_payment(user, payment: StripePayment) -> bool:
    """Whether refunding it is ``user``'s own matter (the page says so, with no form)."""
    return any(conflicts.own_matter(user, thing) for thing in _matters(payment))


def _own_or_passed(user, req) -> bool:
    """As ``_approve`` reads it: also an account the payment only passed through."""
    return _own(user, req) or own_payment(user, req.payment)


def _refuse_own(actor, req_or_payment, action, request):
    """Own matters: ``_matters`` of a payment, or the request itself."""
    obj = req_or_payment
    for thing in _matters(obj) if isinstance(obj, StripePayment) else (obj,):
        conflicts.refuse(
            actor,
            thing,
            area="payments",
            action=action,
            request=request,
            error=RefundRequestError,
        )


class _OwnNow(Exception):
    """Inside the step's transaction it turned out to be the actor's own matter: the step is
    undone first, so that the audit entry of the refusal stays (#511)."""


def _refuse_own_now(actor, req_or_payment, action, request):
    """After an ``_OwnNow``: refused, whatever the matter is by now."""
    _refuse_own(actor, req_or_payment, action, request)
    raise RefundRequestError(
        "The payment was moved while you did this. Another board member must do it."
    )


def _own(user, req) -> bool:
    return conflicts.own_matter(user, req)


# --- Asking -----------------------------------------------------------------------------------


def propose(payment, *, account_cents: int, reason: str, actor, request=None) -> RefundRequest:
    """Ask to refund ``account_cents`` of ``payment`` (off the account), with
    the reason. Approved at once when one board member may complete it (the
    rule set to one board member, setup mode, the sole board member)."""
    require(actor, PROPOSE)
    _refuse_own(actor, payment, "refund_request", request)
    reason = _clean(reason, REASON_MAX)
    try:
        account_cents = int(account_cents or 0)
    except (TypeError, ValueError):
        account_cents = 0
    if account_cents <= 0:
        raise RefundRequestError("Enter the amount to refund.")
    if len(reason) < REASON_MIN:
        raise RefundRequestError("Give the reason for the refund.")
    try:
        return _propose(payment, account_cents, reason, actor, request)
    except _OwnNow:
        _refuse_own_now(actor, payment, "refund_request", request)


def _propose(payment, account_cents: int, reason: str, actor, request) -> RefundRequest:
    from core import approval_rules

    with transaction.atomic():
        # Append-only: an advisory lock on the payment, never a row lock.
        lock(StripePayment, payment.pk)
        _lock_account_credit(payment.lot_id)
        # The payment may have moved to the actor's own account since the first check (#511).
        if own_payment(actor, payment):
            raise _OwnNow
        room = limits(payment)
        if room["why"]:
            raise RefundRequestError(room["why"])
        account_id = _account_now(payment)
        if account_cents > room["left_cents"]:
            raise RefundRequestError(
                f"That is more than is left of the payment ({format_cents(room['left_cents'])})."
            )
        if account_cents > room["credit_cents"]:
            raise RefundRequestError(
                f"That is more than the account's credit ({format_cents(room['credit_cents'])}). "
                "Only money paid beyond what the home owes is refunded."
            )
        req = RefundRequest.objects.create(
            payment=payment,
            lot_id=payment.lot_id,
            account_id=account_id,
            account_cents=account_cents,
            stripe_cents=stripe_amount(payment, account_cents),
            reason=reason,
            proposed_by=actor,
        )
        _audit(
            "payments.refund_requested",
            req,
            actor,
            request,
            amount_cents=account_cents,
            stripe_cents=req.stripe_cents,
        )
        alone = ""
        if can(actor, APPROVE):
            alone = approval_rules.alone(RULE, actor, request, started_at=req.proposed_at)
        if alone:
            _approve(req, actor, request, note="", alone=alone)
    return req


# --- Deciding -------------------------------------------------------------------------------


def _decision_step(req, kind, *, actor, note="", alone="", **fields):
    try:
        with transaction.atomic():
            return RefundStep.objects.create(
                request=req,
                kind=kind,
                note=_clean(note, NOTE_MAX),
                alone=bool(alone),
                by=actor if actor is not SYSTEM else None,
                **fields,
            )
    except IntegrityError as exc:
        raise RefundRequestError("This request is already decided.") from exc


def _approve(req, actor, request, *, note, alone=""):
    from core import approval_rules

    with transaction.atomic():
        lock(RefundRequest, req.pk)
        if status(req) != WAITING:
            raise RefundRequestError("This request is already decided.")
        _lock_account_credit(req.lot_id)
        # Every account the payment was on, read now: also one it only passed through (#511).
        if own_payment(actor, req.payment):
            raise _OwnNow
        # Still refundable online (release 0.137.0 review BUG-006): not past
        # the online window, not reversed meanwhile.
        if timezone.now() - req.payment.recorded_at > datetime.timedelta(days=MAX_DAYS):
            raise RefundRequestError(
                f"This payment is now more than {MAX_DAYS} days old, too late to refund it "
                "online. Refuse this request and refund the credit by check (Finance, "
                "Disbursements)."
            )
        if _taken_back(req.payment):
            raise RefundRequestError(
                "This payment was reversed on the account. Refuse this request."
            )
        if _made(req):
            raise RefundRequestError(
                "Stripe already shows a refund of this payment since this one was asked for. "
                "Record that one on Online payments, and refuse this request."
            )
        if _account_now(req.payment) != req.account_id:
            raise RefundRequestError(
                "This payment moved to another account of the home after the refund was asked "
                "for. Refuse this request, and ask again."
            )
        room = limits_for(req)
        if req.account_cents > room["credit_cents"]:
            raise RefundRequestError(
                f"The account's credit is now {format_cents(room['credit_cents'])}, less than "
                "this refund. Refuse it, and ask again for the right amount."
            )
        step = _decision_step(req, RefundStepKind.APPROVED, actor=actor, note=note, alone=alone)
        if alone:
            approval_rules.record_alone(RULE, actor, request, APPROVE, req, basis=alone)
        _audit(
            "payments.refund_request_decided",
            req,
            actor,
            request,
            outcome="approved",
            how="alone" if alone else "second",
        )
    return step


def limits_for(req) -> dict:
    """``limits`` for an open request: its own amount left out of the open
    requests on the account."""
    credit = max(
        0,
        _account_credit(req.lot_id, req.account_id)
        - _open_on_account(req.account_id, exclude=req)
        - _check_refunds_reserved(req.account_id),
    )
    return {"credit_cents": credit}


def approve(req: RefundRequest, *, actor, request=None, note: str = "") -> RefundStep:
    """A board member other than the one who asked (by the approval rule),
    never on their own home."""
    from core import approval_rules

    require(actor, APPROVE, matter=req, since=req.proposed_at, request=request)
    # Before any check is asked for: a decided request has nothing to confirm (#589).
    if status(req) != WAITING:
        raise RefundRequestError("This request is already decided.")
    _refuse_own(actor, req, "refund_approve", request)
    alone = ""
    if req.proposed_by_id == actor.pk:
        alone = approval_rules.alone(RULE, actor, request, started_at=req.proposed_at)
        if not alone:
            raise RefundRequestError(
                approval_rules.refusal(
                    RULE,
                    "You asked for this refund; a different board member approves it.",
                    request=request,
                    started_at=req.proposed_at,
                )
            )
    try:
        return _approve(req, actor, request, note=note, alone=alone)
    except _OwnNow:
        _refuse_own_now(actor, req.payment, "refund_approve", request)


def refuse(req: RefundRequest, *, note: str, actor, request=None) -> RefundStep:
    """A board member refuses with a reason; the one who asked withdraws."""
    note = _clean(note, NOTE_MAX)
    if req.proposed_by_id == getattr(actor, "pk", None):
        require(actor, PROPOSE)
        kind = RefundStepKind.WITHDRAWN
    else:
        require(actor, APPROVE, matter=req, since=req.proposed_at, request=request)
        if len(note) < 3:
            raise RefundRequestError("Say why the refund is refused.")
        if status(req) != WAITING:
            raise RefundRequestError("This request is already decided.")
        _refuse_own(actor, req, "refund_refuse", request)
        kind = RefundStepKind.REFUSED
    with transaction.atomic():
        lock(RefundRequest, req.pk)
        if status(req) != WAITING:
            raise RefundRequestError("This request is already decided.")
        step = _decision_step(req, kind, actor=actor, note=note)
        _audit("payments.refund_request_decided", req, actor, request, outcome=str(kind))
    return step


def cancel(req: RefundRequest, *, note: str, actor, request=None) -> RefundStep:
    """An approved refund that will not be made (the owner was paid another
    way, the amount was wrong): any board member with a reason, never on
    their own home. A refund made at Stripe afterwards is recorded by hand,
    as any other."""
    from ledger import allocation

    require(actor, PROPOSE)
    note = _clean(note, NOTE_MAX)
    if len(note) < 3:
        raise RefundRequestError("Say why the refund is canceled.")
    if status(req) != APPROVED:
        raise RefundRequestError("Only an approved refund not yet made can be canceled.")
    _refuse_own(actor, req, "refund_cancel", request)
    with transaction.atomic():
        lock(RefundRequest, req.pk)
        if status(req) != APPROVED:
            raise RefundRequestError("Only an approved refund not yet made can be canceled.")
        if waits_for_bank(req):  # its credit is still kept for the money going back
            raise RefundRequestError(ON_ITS_WAY_WORDS)
        step = _decision_step(req, RefundStepKind.CANCELED, actor=actor, note=note)
        allocation.release_held(req.lot_id)  # the credit pays what is open again
        _audit("payments.refund_request_canceled", req, actor, request)
    return step


# --- When Stripe shows the refund (payments.sync._watch) ----------------------------------------


def on_refund_seen(payment, refund_id: str, amount: int) -> dict:
    """Called by the poller for each new refund Stripe reports on a payment
    (its ``REFUND_SEEN`` event already stored). Returns ``{"recorded":
    words}`` when it matched an approved request and was recorded on the
    account, ``{"note": words}`` to add to the board's "Refund to record"
    item, or ``{}``."""
    from ledger import allocation
    from payments.services import refund_portions

    approved = _approved_open(payment)
    if not approved:
        if open_for_payment(payment) is not None:
            return {
                "note": " A refund request for this payment is still waiting for approval.",
            }
        return {}
    req = approved[0]
    if _taken_back(payment):  # nothing left to record, whatever the amount (#744)
        return {"note": " Cancel its approved refund request too."}
    with system_access("refund request: what the refund was for"):
        off_account = next(
            (base for ev, _s, base in refund_portions(payment) if ev.stripe_id == refund_id), None
        )
    if off_account == 0:
        # The card surcharge alone, its item closed by hand before: the approved refund is
        # still to come and is recorded by itself (#796).
        return {
            "recorded": "The refund was only the card surcharge; nothing to record on the account."
        }
    earlier_mismatch = any(s.kind == RefundStepKind.MISMATCH for s in steps(req))
    if amount != req.stripe_cents or earlier_mismatch:
        with transaction.atomic():
            lock(RefundRequest, req.pk)
            RefundStep.objects.create(
                request=req,
                kind=RefundStepKind.MISMATCH,
                stripe_id=refund_id[:255],
                amount_cents=amount,
            )
            allocation.release_held(req.lot_id)  # only this amount is kept from now on
            _audit("payments.refund_request_mismatch", req, amount_cents=amount)
        # Once a refund of another amount is seen, nothing more on this request
        # is recorded by itself (release 0.137.0 review BUG-005, Aikido): the
        # board records each refund by hand and closes the request.
        return {
            "note": f" The approved refund request was for {format_cents(req.stripe_cents)}: "
            "record this one by hand, then cancel the request.",
        }
    try:
        entry = _record(req, payment, refund_id, amount)
    except Exception as exc:  # the board records it by hand, as before
        # Whatever failed, the refund is already marked seen, so the board's
        # "Refund to record" item must still be made (release 0.137.0 review
        # BUG-003); only the reason shown differs.
        from ledger.services import LedgerError

        if isinstance(exc, (LedgerError, RefundRequestError)):
            made = _made(req)
            then = BY_HAND if made else "Make it again, or cancel the request."
            why = str(exc).rstrip(".")
            return {"note": f" It matched an approved request but was not recorded: {why}. {then}"}
        logger.warning(
            "payments.refund_request_record_failed",
            extra={"refund_request": req.pk, "error": type(exc).__name__},
        )
        return {
            "note": " It matched an approved request but could not be recorded by itself. "
            + BY_HAND
        }
    words = (
        f"Recorded automatically: approved refund request #{req.pk}, "
        f"{format_cents(entry.amount_cents if entry else 0)} on the account."
    )
    return {"recorded": words}


def _record(req, payment, refund_id: str, amount: int):
    """Record the matched refund on the account as the system, close the
    request and tell the owners, all or nothing."""
    from ledger import services as ledger
    from payments.services import refund_portions

    with transaction.atomic():
        lock(RefundRequest, req.pk)
        if status(req) != APPROVED:
            raise RefundRequestError("The request is no longer approved.")
        with system_access("refund request: record"):
            event = StripeEvent.objects.get(kind=EventKind.REFUND_SEEN, stripe_id=refund_id)
            # As ``note_status``: a failure stored meanwhile is seen below, and
            # one stored later finds the entry (catch-up #399).
            lock(StripeEvent, event.pk)
            base = next((b for ev, _s, b in refund_portions(payment) if ev.pk == event.pk), None)
        if base is None:
            raise RefundRequestError("Stripe reports this refund did not go through")
        if base != req.account_cents:
            # The approved account amount, never a recomputed one (Aikido 0.137).
            raise RefundRequestError(
                f"its account part ({format_cents(base)}) is not the approved "
                f"{format_cents(req.account_cents)}"
            )
        entry = None
        live = ledger.live_copy(payment.entry)
        if base and live is not None and live.account_id != req.account_id:
            # The payment moved to another account since the request was approved there
            # (stand-in SIR-515, catch-up #326): the board records it by hand.
            raise RefundRequestError(
                "the payment has moved to another account since the request was approved"
            )
        if base:
            entry = ledger.record_online_refund(
                payment=payment.entry,
                amount_cents=base,
                refund_id=refund_id,
                actor=SYSTEM,
                approved_account_id=req.account_id,
            )
        RefundStep.objects.create(
            request=req,
            kind=RefundStepKind.RECORDED,
            stripe_id=refund_id[:255],
            amount_cents=amount,
            entry=entry,
        )
        _audit("payments.refund_request_recorded", req, amount_cents=amount)
        # 0.137.0 review: told once the refund is recorded for good, never from inside a
        # transaction that a later step could still roll back.
        transaction.on_commit(lambda: _tell_owners_safely(req, payment, refund_cents=amount))
    return entry


def _tell_owners_safely(req, payment, *, refund_cents: int) -> None:
    """After the refund is recorded for good (0.138.0 Aikido): a failure while telling the
    owners never reads as a failed recording. It is logged and audited (no personal data),
    and the board's Recent activity shows the refund was recorded but the owners not told."""
    try:
        tell_owners(req, payment, refund_cents=refund_cents)
    except Exception as exc:
        logger.warning("refund request %s: owners not told (%s)", req.pk, type(exc).__name__)
        try:
            _audit("payments.refund_owners_not_told", req, error=type(exc).__name__)
        except Exception:
            logger.exception("refund request %s: audit of the failed notice failed", req.pk)


def tell_owners(req, payment, *, refund_cents: int) -> int:
    """The owners are told by email: the payer (they paid online with their
    login) and the owners on the deed who chose email for notices, at the
    address on file whether or not they have a login. Nothing is posted (the
    refund shows on their next statement, which those who chose paper get
    by mail). Never names the payment supplier, a card or bank number."""
    from comms.notify import send_now
    from community.models import Account
    from core.site_name import short_name
    from ledger.notice_email import account_recipients, recipients

    with system_access("refund request: who to tell"):
        payer = payment.checkout.user
        lot = payment.lot
        account = Account.objects.filter(pk=req.account_id).first() if req.account_id else None
        # The owners of the account refunded, never a later owner's (release
        # 0.137.0 review BUG-002/EXP-001): after a sale, the seller's account.
        if account is not None and not account.is_active:
            to = set(account_recipients(account.pk))
        else:
            to = set(recipients(lot.pk))
    if payer is not None and payer.email:
        to.add(payer.email.strip().lower())
    if not to:
        return 0
    home = lot.street_address or lot.label
    paid = timezone.localtime(payment.recorded_at)
    refunded = format_cents(refund_cents)
    whole = (
        f"The association refunded {refunded} of the online payment of "
        f"{format_cents(payment.total_cents)} made on {paid:%B %-d, %Y} for {home} "
        f"(receipt {payment.receipt_number})."
    )
    back = (
        "The money goes back to the card or bank account the payment was made with. "
        "Most banks show it within 5 to 10 business days."
    )
    shows = "Your account in the portal shows the refund, and so will your next statement."
    if req.account_id == payment.entry.account_id:
        letters = [(to, [whole, "", back, "", shows])]
    else:
        # The payment moved to another account (stand-in SIR-4004, SIR-4506): its people
        # hear of the refund on their account, never the payer's payment or receipt; the
        # payer isn't promised a line on an account that isn't theirs. The amount is the
        # one on their account, without the payer's card surcharge (SIR-513).
        mine = {payer.email.strip().lower()} if payer is not None and payer.email else set()
        moved = (
            f"The association refunded {format_cents(req.account_cents)} of an online payment "
            f"on the account of {home}. "
            "It goes back to the card or bank account that payment was made with."
        )
        letters = [(mine, [whole, "", back]), (to - mine, [moved, "", shows])]
    for people, lines in letters:
        if people:
            send_now(
                sorted(people),
                subject=f"[{short_name()}] {'Refund' if lines[0] != whole else 'Your refund'} "
                f"for {home}"[:200],
                body="\n".join([*lines, "", f"-- \n{settings.SITE_NAME}"]),
            )
    _audit("payments.refund_owners_told", req, emailed=len(to))
    return len(to)


def has_approved(payment) -> bool:
    """An approved request on this payment is still waiting for its refund."""
    return bool(_approved_open(payment))


def watched_payment_ids() -> set[int]:
    """Payments the daily check asks about beyond its 120 days: those with
    an approved refund not yet made."""
    return {r.payment_id for r in _approved_open()}


# --- Not made: the reminder -------------------------------------------------------------------


def reminder_needed(args, user=None) -> bool:
    """Whether the approved refund is still to be made (``core.reminders``)."""
    with system_access("refund reminder still needed"):
        req = RefundRequest.objects.select_related("payment").filter(pk=args[0]).first()
    if req is None:
        return False
    rows = steps(req)
    return (
        status(req, rows) == APPROVED
        and not _taken_back(req.payment)
        and not _made(req)
        and on_its_way(req, rows) is None
    )


def remind(now=None) -> int:
    """Daily: an approved refund not made within ``REMIND_DAYS`` is emailed
    to the board once (a ``reminded`` step)."""
    from core import delayed, reminders

    now = now or timezone.now()
    count = 0
    for req in _approved_open():
        rows = steps(req)
        at = approved_at(req, rows)
        if at is None or now - at < datetime.timedelta(days=REMIND_DAYS):
            continue
        if any(s.kind == RefundStepKind.REMINDED for s in rows):
            continue
        if _taken_back(req.payment):
            continue  # never ask for a refund of a payment that no longer stands
        if _made(req):
            continue  # nor for one already made: My items says to cancel the request
        if on_its_way(req, rows) is not None:
            continue  # nor while the bank still has it
        with transaction.atomic():
            lock(RefundRequest, req.pk)
            # Made, canceled or reminded about while this waited.
            now_rows = steps(req)
            if status(req, now_rows) != APPROVED or on_its_way(req, now_rows) is not None:
                continue
            if any(s.kind == RefundStepKind.REMINDED for s in now_rows):
                continue
            RefundStep.objects.create(request=req, kind=RefundStepKind.REMINDED)
            _audit("payments.refund_request_reminded", req)
            delayed.tell_board(
                f"Refund approved but not made: {req.lot.label}",
                f"A refund of {format_cents(req.stripe_cents)} for {req.lot.label} was approved "
                f"{timezone.localtime(at):%B %-d} and has not been made in the Stripe Dashboard "
                "yet. Make it (the steps are on the request's page), or cancel the request with "
                "a reason.",
                reverse("refund_request", args=[req.pk]),
                reminder=reminders.ref("refund", req.pk),
            )
        count += 1
    return count


# --- Pages and My items -----------------------------------------------------------------------


def dashboard_url(payment) -> str:
    base = "https://dashboard.stripe.com/"
    if not payment.livemode:
        base += "test/"
    return f"{base}payments/{payment.payment_intent_id}"


def stripe_steps(req) -> list[str]:
    """What the approver does in the Stripe Dashboard for this exact payment
    (Stripe's own help, docs.stripe.com/refunds, 2026-12)."""
    p = req.payment
    if _taken_back(p):  # the bank took it back since (sync._returned)
        return [
            "Don't make this refund: the payment was taken back or reversed, so there "
            "is nothing left to give back. Cancel the refund below."
        ]
    if _made(req):
        return [
            "Don't make this refund again: Stripe already shows a refund of this payment since "
            "it was asked for. Record that one on Online payments if it isn't on the home's "
            "account yet, then cancel the refund below."
        ]
    sent = on_its_way(req)
    if sent is not None:
        then = (
            "The portal records it on the home's account and emails the owners once the bank "
            "confirms it."
            if sent.amount_cents == req.stripe_cents
            else f"It is not the approved {format_cents(req.stripe_cents)}: once the bank "
            "confirms it, record it by hand from Online payments and cancel the refund below."
        )
        return [
            f"Don't make it again: a refund of {format_cents(sent.amount_cents)} was made at "
            f"Stripe and is on its way (seen {timezone.localtime(sent.created_at):%B %-d}).",
            then,
        ]
    full = req.stripe_cents >= p.total_cents
    amount = format_cents(req.stripe_cents)
    surcharge = ""
    if p.surcharge_cents and req.stripe_cents != req.account_cents:
        surcharge = (
            f" That is {format_cents(req.account_cents)} off the account plus "
            f"{format_cents(req.stripe_cents - req.account_cents)} of the card surcharge, "
            "which card rules require to go back in proportion."
        )
    mode = "" if p.livemode else " Stripe is in test mode: use the test Dashboard."
    return [
        "Sign in to the Stripe Dashboard (dashboard.stripe.com) with a login that may make "
        f"refunds.{mode}",
        f"Open the payment: use the link below, or search Payments for {p.payment_intent_id} "
        f"({format_cents(p.total_cents)}, {timezone.localtime(p.recorded_at):%B %-d, %Y}).",
        "Choose Refund (on the payment's page, or Refund payment in the ⋯ menu beside it).",
        (
            f"Leave the amount at the full {amount}."
            if full
            else f"Change the amount to {amount} (it starts at the full payment).{surcharge}"
        ),
        "Pick the reason Requested by customer (or Duplicate), and add the note "
        f'"HOA refund request #{req.pk}". Then click Refund.',
        "That's all here: the portal sees the refund within about 15 minutes, records it on "
        "the home's account and emails the owners.",
    ]


def describe(req, user=None) -> dict:
    rows = steps(req)
    state = status(req, rows)
    approved = approved_at(req, rows)
    stop = state == APPROVED and (_taken_back(req.payment) or bool(_made(req)))
    sent = state == APPROVED and not stop and on_its_way(req, rows) is not None
    own = user is not None and _own_or_passed(user, req)
    mine = user is not None and req.proposed_by_id == user.pk
    return {
        "req": req,
        "steps": rows,
        "status": state,
        "status_words": (
            "Approved: don't make it, cancel it"
            if stop
            else ("Made, waiting for the bank" if sent else STATUS_WORDS[state])
        ),
        "stop": stop,
        "on_its_way": sent,
        "tone": STATUS_TONES[state],
        "approved_at": approved,
        "mismatch": [s for s in rows if s.kind == RefundStepKind.MISMATCH],
        "own": own,
        "can_approve": bool(
            user is not None
            and state == WAITING
            and not own
            and can(user, APPROVE, matter=req, since=req.proposed_at)
            and (not mine or _starter_could(user, req))
        ),
        "can_refuse": bool(
            user is not None
            and state == WAITING
            and not own
            and not mine
            and can(user, APPROVE, matter=req, since=req.proposed_at)
        ),
        "can_withdraw": bool(state == WAITING and mine),
        "can_cancel": bool(
            user is not None and state == APPROVED and not sent and not own and can(user, PROPOSE)
        ),
        "show_steps": state == APPROVED and not own,
        "dashboard_url": dashboard_url(req.payment),
        "stripe_steps": stripe_steps(req) if state == APPROVED else [],
    }


def _starter_could(user, req) -> bool:
    from core import approval_rules

    return approval_rules.starter_could_finish(RULE, user, started_at=req.proposed_at)


def for_lot(user, lot_id: int, limit: int = 10) -> list[dict]:
    """Refund requests on a home, newest first, for its account page
    (board side; owners see none)."""
    rows = (
        RefundRequest.objects.for_user(user)
        .filter(lot_id=lot_id)
        .select_related("payment", "proposed_by")[:limit]
    )
    return [describe(r, user) for r in rows]


def refundable_entry_ids(lot_id: int) -> dict[int, int]:
    """Online payments on this home that may still be refunded online:
    ledger entry id -> payment id (the page offers "Refund this payment")."""
    from ledger.models import LedgerEntry

    since = timezone.now() - datetime.timedelta(days=MAX_DAYS)
    with system_access("refund request: refundable payments"):
        found = dict(
            StripePayment.objects.filter(lot_id=lot_id, recorded_at__gte=since).values_list(
                "entry_id", "pk"
            )
        )
        # A payment moved to another account is offered on the copy it is now, copies of
        # copies too (stand-in SIR-4003): the page offers it on standing entries only.
        new = dict(found)
        while new:
            copies = LedgerEntry.objects.filter(lot_id=lot_id, moved_from_id__in=new)
            new = {
                pk: new[first]
                for pk, first in copies.values_list("pk", "moved_from_id")
                if pk not in found
            }
            found.update(new)
        return found


def board_items(user) -> list:
    """My items: a request this board member may approve; an approved
    refund to make at Stripe (the approver's, and every board member's
    once ``REMIND_DAYS`` have passed). One query when nothing is open (every
    board page draws My items); the steps of open ones in one more."""
    from core.my_items import Item

    may_approve, may_ask = can(user, APPROVE), can(user, PROPOSE)
    if not (may_approve or may_ask):
        return []
    with system_access("refund request: My items"):
        rows = list(
            RefundRequest.objects.exclude(steps__kind__in=REFUND_FINAL)
            .select_related("lot", "payment__lot")
            .distinct()
        )
        if not rows:
            return []
        by_request: dict[int, list] = {}
        for step in RefundStep.objects.filter(request__in=rows):
            by_request.setdefault(step.request_id, []).append(step)
    out = []
    now = timezone.now()
    for req in rows:
        rows_ = by_request.get(req.pk, [])
        state = status(req, rows_)
        link = reverse("refund_request", args=[req.pk])
        if state == WAITING:
            if not may_approve or req.proposed_by_id == user.pk or _own_or_passed(user, req):
                continue
            if not can(user, APPROVE, matter=req, since=req.proposed_at):
                continue
            out.append(
                Item(
                    "Finance overview",
                    f"Approve a {format_cents(req.account_cents)} refund for {req.lot.label}",
                    "A refund of an online payment asked by another board member; a second "
                    "board member approves it before anyone refunds it at Stripe.",
                    link,
                    "warning",
                    action_label="Review",
                    action_url=link,
                )
            )
        elif state == APPROVED and may_ask:
            at = approved_at(req, rows_)
            decided_by = next((s.by_id for s in rows_ if s.kind == RefundStepKind.APPROVED), None)
            late = at is not None and now - at >= datetime.timedelta(days=REMIND_DAYS)
            if not (decided_by == user.pk or late) or _own(user, req):
                continue
            stop = ""
            if _taken_back(req.payment):
                stop = (
                    "The payment was taken back since the refund was approved. Don't make "
                    "the refund at Stripe: cancel the request."
                )
            elif _made(req):
                stop = (
                    "Stripe already shows a refund of this payment. Don't make it again: record "
                    "that one if it isn't on the account yet, then cancel the request."
                )
            if not stop and on_its_way(req, rows_) is not None:
                continue  # made: the bank has it (#744)
            if stop:
                out.append(
                    Item(
                        "Finance overview",
                        f"Cancel the refund for {req.lot.label}",
                        stop,
                        link,
                        "danger",
                        action_label="Open the request",
                        action_url=link,
                    )
                )
                continue
            out.append(
                Item(
                    "Finance overview",
                    f"Refund {format_cents(req.stripe_cents)} at Stripe for {req.lot.label}",
                    "Approved: make the refund in the Stripe Dashboard (the steps are on the "
                    "request); the portal records it when it shows up."
                    + (f" Approved over {REMIND_DAYS} days ago." if late else ""),
                    link,
                    "danger" if late else "warning",
                    action_label="See the steps",
                    action_url=link,
                )
            )
    return out
