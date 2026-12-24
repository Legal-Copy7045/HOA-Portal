"""Explain and close a Stripe reconciliation difference (owner's decision
2026-12-04, D-STRIPE-CLOSE).

The daily check (``payments.sync.reconcile``) lists differences between the
ledger and Stripe as ``{"code", "id"}`` items. Some are understood and will
never go away by themselves, such as test-mode card payments left in Stripe
after the test database was wiped. Each one can be closed, one at a time, in
test mode and live mode alike; there is no blanket dismiss or mute.

* A board member or the manager proposes closing one difference with a
  required reason (plain text, 10 to 500 characters).
* A **different** board member confirms it (two people at every security
  level, by default; its approval rule, ``core.approval_rules``, D181), or refuses it
  with a note; the proposer may withdraw it. The manager never confirms. In
  initial setup mode one board member with a fresh second factor proposes
  and confirms alone, recorded as approved alone (D112).
* Nobody acts on their own matter (``core.conflicts``, D65): a difference
  about a payment for a home the person is a party to (or an account they are
  or were on the deed of) is another board member's.
* A confirmed closure covers exactly its (code, Stripe id) at the amounts
  seen when it was proposed (``fingerprint``). Any new difference, the same
  id under another code, or the same one whose amounts later change at
  Stripe counts again and alerts as before.

Records are append-only (``StripeDifferenceClosure`` and its decision; model,
database trigger and runtime-role grants); ``StripeReconciliation`` rows are
never touched. Every step is audited with ids and codes only.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Min, Sum
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.policy import can, require
from core.scoping import system_access
from payments.models import (
    ClosureOutcome,
    PendingCheckout,
    StripeBalanceTransaction,
    StripeDifferenceClosure,
    StripeDifferenceClosureDecision,
    StripePayment,
    StripePayout,
    StripeReconciliation,
)

PROPOSE = "payments.difference_propose"
CONFIRM = "payments.difference_confirm"
RULE = "stripe.difference_close"  # its approval rule (D181, core.approval_rules)
REASON_MIN, REASON_MAX = 10, 500
NOTE_MAX = 500
OWN_WORDS = "This difference is about a payment for your own home: another board member handles it."

CODE_WORDS = {
    "ledger_without_stripe": "In the portal, not at Stripe",
    "stripe_without_ledger": "At Stripe, not in the portal",
    "payout_does_not_add_up": "Payout does not add up",
    "payout_not_in_bank": "Payout not found in the bank",
}


class DifferenceError(ValueError):
    """A refusal; the message is safe to show."""


# --- What a difference is about ---------------------------------------------------------


def _payment_types():
    from payments.sync import PAYMENT_TYPES

    return PAYMENT_TYPES


def describe(code: str, stripe_id: str, livemode: bool) -> dict:
    """Amount and date where known, and the amounts' fingerprint: a closure
    covers the difference only while this fingerprint is unchanged."""
    amount = seen = created = None
    fingerprint = ""
    with system_access("stripe difference: amounts"):
        if code == "ledger_without_stripe":
            sp = StripePayment.objects.filter(
                payment_intent_id=stripe_id, livemode=livemode
            ).first()
            if sp is not None:
                amount = sp.total_cents
                seen = timezone.localdate(sp.recorded_at)
                created = sp.recorded_at
                fingerprint = f"{sp.base_cents}+{sp.surcharge_cents}"
        elif code == "stripe_without_ledger":
            row = StripeBalanceTransaction.objects.filter(
                source_id=stripe_id, type__in=_payment_types(), livemode=livemode
            ).aggregate(total=Sum("amount_cents"), first=Min("created"))
            if row["total"] is not None:
                count = StripeBalanceTransaction.objects.filter(
                    source_id=stripe_id, type__in=_payment_types(), livemode=livemode
                ).count()
                amount = int(row["total"])
                seen = timezone.localdate(row["first"])
                created = row["first"]
                fingerprint = f"{amount}x{count}"
        elif code in ("payout_does_not_add_up", "payout_not_in_bank"):
            po = StripePayout.objects.filter(payout_id=stripe_id, livemode=livemode).first()
            if po is not None:
                amount = po.amount_cents
                seen = po.arrival_date
                created = po.created  # unknown for payouts copied before 0.70
                fingerprint = (
                    f"{po.amount_cents}/{po.gross_cents}/{po.refunds_cents}/"
                    f"{po.fees_cents}/{po.other_cents}"
                )
    return {
        "code": code,
        "id": stripe_id,
        "words": CODE_WORDS.get(code, code),
        "amount_cents": amount,
        "seen_on": seen,
        "fingerprint": fingerprint,
        "livemode": livemode,
        "created": created,
    }


def _ties(stripe_id: str) -> tuple[set[int], set[int]]:
    """(lot ids, account ids) of the payment a Stripe id belongs to, if any."""
    lots: set[int] = set()
    accounts: set[int] = set()
    if not stripe_id:
        return lots, accounts
    from django.db.models import Q

    from ledger.models import LedgerEntry
    from ledger.services import with_moved_copies

    with system_access("stripe difference: own matter"):
        paid = set(
            StripePayment.objects.filter(
                Q(payment_intent_id=stripe_id) | Q(charge_id=stripe_id)
            ).values_list("entry_id", flat=True)
        )
        if paid:
            # The accounts the payment is or was on, moves included (stand-in SIR-961).
            for lot_id, account_id in LedgerEntry.objects.filter(
                pk__in=with_moved_copies(paid)
            ).values_list("lot_id", "account_id"):
                lots.add(lot_id)
                accounts.add(account_id)
        # A charge the ledger never recorded (``stripe_without_ledger`` names
        # the ch_/py_ id): its payment intent, kept from the balance line,
        # leads to the checkout that started it (Aikido #44).
        intents = {stripe_id} | {
            pi
            for pi in StripeBalanceTransaction.objects.filter(source_id=stripe_id).values_list(
                "payment_intent_id", flat=True
            )
            if pi
        }
        for lot_id, account_id in PendingCheckout.objects.filter(
            payment_intent_id__in=intents
        ).values_list("lot_id", "account_id"):
            lots.add(lot_id)
            accounts.add(account_id)
    accounts.discard(None)
    lots.discard(None)
    return lots, accounts


def tied_to_user(user, stripe_id: str) -> bool:
    """Whether the difference concerns a payment for ``user``'s own home
    (today, or an account they are or were on the deed of)."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    lots, accounts = _ties(stripe_id)
    if conflicts.party_to_lots(user, lots):
        return True
    return bool(accounts & conflicts.deed_account_ids(user))


# --- Which differences are closed ---------------------------------------------------------


def _confirmed():
    return StripeDifferenceClosure.objects.filter(
        decision__outcome=ClosureOutcome.CONFIRMED
    ).select_related("decision")


def closed_keys(livemode: bool) -> set[tuple[str, str, str]]:
    """(code, Stripe id, fingerprint) of every confirmed closure in this mode."""
    return set(_confirmed().filter(livemode=livemode).values_list("code", "stripe_id", "amounts"))


def split(problems: list[dict], livemode: bool) -> tuple[list[dict], list[dict]]:
    """``problems`` as (open, closed): closed when a confirmed closure covers
    the same code and Stripe id at the same amounts as now."""
    keys = closed_keys(livemode)
    if not keys:
        return list(problems), []
    ids = {(code, sid) for code, sid, _ in keys}
    still, closed = [], []
    for p in problems:
        code, sid = p.get("code", ""), p.get("id", "")
        if (code, sid) in ids and (
            code,
            sid,
            describe(code, sid, livemode)["fingerprint"],
        ) in keys:
            closed.append(p)
        else:
            still.append(p)
    return still, closed


def open_problems(run: StripeReconciliation | None = None) -> list[dict]:
    """The latest run's differences not closed (as of now)."""
    from payments.providers import config

    run = run if run is not None else StripeReconciliation.objects.first()
    if run is None:
        return []
    return split(list(run.problems or []), config().livemode)[0]


# --- A test data reset (owner, 2026-12-04) -----------------------------------------------

RESET_WORDS = "Closed automatically: test data reset"


def record_test_reset(*, dataset: str = ""):
    """After the test data is reset (a reseed), while Stripe is in test mode
    only: note when, so the daily check closes differences about Stripe
    objects made before it (``close_for_test_resets``). With live keys, or
    without Stripe, nothing is recorded. Returns the record or None."""
    from payments.models import StripeTestReset
    from payments.providers import config

    cfg = config()
    if not cfg.available or cfg.livemode:
        return None
    with transaction.atomic():
        row = StripeTestReset.objects.create(dataset=(dataset or "")[:40])
        record_event(
            "payments.test_reset_recorded",
            actor=None,
            target=row,
            metadata={"reset_id": row.pk},
        )
    return row


def close_for_test_resets(problems: list[dict], livemode: bool) -> int:
    """Test mode only: each open difference about a Stripe object made
    before the latest test data reset is closed by the system (a closure and
    its confirmation, both append-only and audited, reason "Test data reset
    on <date>"). Objects made after the reset are checked as normal; in live
    mode nothing is closed. Returns how many were closed."""
    from payments.models import StripeTestReset

    if livemode:
        return 0
    reset = StripeTestReset.objects.first()
    if reset is None:
        return 0
    still, _ = split(problems, livemode)
    count = 0
    for p in still:
        d = describe(p.get("code", ""), p.get("id", ""), livemode)
        if d["created"] is None or d["created"] >= reset.reset_at:
            continue
        with transaction.atomic():
            lock(StripeDifferenceClosure, f"{d['code']}:{d['id']}")
            closure = StripeDifferenceClosure.objects.create(
                code=d["code"][:40],
                stripe_id=d["id"][:255],
                livemode=False,
                amounts=d["fingerprint"],
                amount_cents=d["amount_cents"],
                seen_on=d["seen_on"],
                reason=f"Test data reset on {timezone.localdate(reset.reset_at):%b %-d, %Y}",
                proposed_by=None,
                automatic=True,
            )
            StripeDifferenceClosureDecision.objects.create(
                closure=closure, outcome=ClosureOutcome.CONFIRMED, decided_by=None
            )
            _audit(
                "payments.difference_closed_automatically",
                closure,
                None,
                None,
                reset_id=reset.pk,
            )
        count += 1
    return count


# --- The page ----------------------------------------------------------------------------


def _pending():
    return StripeDifferenceClosure.objects.filter(decision__isnull=True).select_related(
        "proposed_by"
    )


def page(user) -> dict:
    """What Finance -> Online payments shows: each open difference (mode,
    amount and date where known, a waiting proposal and what this person may
    do), and the closed ones with reason, who proposed and confirmed, when."""
    from payments.providers import config

    livemode = config().livemode
    run = StripeReconciliation.objects.first()
    waiting = {(c.code, c.stripe_id): c for c in _pending().filter(livemode=livemode)}
    may_propose = can(user, PROPOSE)
    from core import approval_rules, sole_board

    may_confirm = can(user, CONFIRM)
    rows = []
    still = [(p.get("code", ""), p.get("id", "")) for p in open_problems(run)]
    # A proposal whose difference the latest check no longer finds still waits for
    # an answer (My items links here), so it stays on the page (catch-up #399).
    gone = [key for key in waiting if key not in still]
    for code, stripe_id in [*still, *gone]:
        d = describe(code, stripe_id, livemode)
        d["gone"] = (code, stripe_id) in gone
        proposal = waiting.get((d["code"], d["id"]))
        own = tied_to_user(user, d["id"])
        d.update(
            proposal=proposal,
            own=own,
            can_propose=may_propose and proposal is None and not own,
            can_confirm=bool(
                proposal is not None
                and may_confirm
                # The sole board member's press asks for the check (#556).
                and (not own or sole_board.applies(user))
                and approval_rules.decide_offered(
                    RULE, user, proposal.proposed_by_id, started_at=proposal.created_at
                )
            ),
            can_withdraw=bool(proposal is not None and proposal.proposed_by_id == user.pk),
        )
        rows.append(d)
    return {
        "open": [d for d in rows if not d["gone"]],
        "gone": [d for d in rows if d["gone"]],
        "rows": rows,
        "closed": closed_list(),
        "reason_min": REASON_MIN,
        "reason_max": REASON_MAX,
    }


def closed_list(limit: int = 50) -> list[StripeDifferenceClosure]:
    return list(_confirmed().select_related("proposed_by", "decision__decided_by")[:limit])


def board_items(user) -> list:
    """My items: a proposal waiting for this board member's confirmation."""
    from core.my_items import Item as MyItem

    if not can(user, CONFIRM):
        return []
    out = []
    link = reverse("online_payments") + "#stripe-differences"
    for c in _pending():
        if c.proposed_by_id == user.pk or tied_to_user(user, c.stripe_id):
            continue
        out.append(
            MyItem(
                "Finance overview",
                f"Confirm closing a Stripe difference ({CODE_WORDS.get(c.code, c.code)})",
                f"{c.stripe_id}: a second board member confirms or refuses the reason given.",
                link,
                "warning",
                action_label="Review",
                action_url=link,
            )
        )
    return out


# --- Proposing and deciding ---------------------------------------------------------------


def _audit(action, closure, actor, request, **metadata):
    record_event(
        action,
        actor=actor,
        request=request,
        target=closure,
        metadata={
            "closure_id": closure.pk,
            "code": closure.code[:40],
            "livemode": closure.livemode,
            **metadata,
        },
    )


def _refuse_own_new(actor, stripe_id, request) -> None:
    if tied_to_user(actor, stripe_id):
        conflicts.audit_refusal(
            actor, None, area="payments", action="difference_propose", request=request
        )
        raise DifferenceError(OWN_WORDS)


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def propose(*, code: str, stripe_id: str, reason: str, actor, request=None):
    """Propose closing one open difference of the latest check, with the
    reason it is understood. In initial setup mode a board member with a
    fresh second factor completes it alone at once."""
    from payments.providers import config

    require(actor, PROPOSE)
    code, stripe_id = (code or "").strip()[:40], (stripe_id or "").strip()[:255]
    reason = _clean(reason, REASON_MAX + 1)
    if len(reason) < REASON_MIN:
        raise DifferenceError(
            f"Explain why this difference is understood (at least {REASON_MIN} characters)."
        )
    if len(reason) > REASON_MAX:
        raise DifferenceError(f"Keep the reason to {REASON_MAX} characters.")
    _refuse_own_new(actor, stripe_id, request)
    livemode = config().livemode
    if not any(p.get("code") == code and p.get("id") == stripe_id for p in open_problems()):
        raise DifferenceError("That difference is not open in the latest check.")
    d = describe(code, stripe_id, livemode)
    from core import approval_rules

    # Its approval rule (D181): confirmed at once when one board member may
    # complete it (the rule, setup mode or the sole board member).
    alone = can(actor, CONFIRM) and approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        # Append-only: an advisory lock on the difference, never a row lock.
        lock(StripeDifferenceClosure, f"{code}:{stripe_id}")
        if _pending().filter(code=code, stripe_id=stripe_id, livemode=livemode).exists():
            raise DifferenceError("Closing this difference is already waiting for a decision.")
        closure = StripeDifferenceClosure.objects.create(
            code=code,
            stripe_id=stripe_id,
            livemode=livemode,
            amounts=d["fingerprint"],
            amount_cents=d["amount_cents"],
            seen_on=d["seen_on"],
            reason=reason,
            proposed_by=actor,
        )
        _audit("payments.difference_close_proposed", closure, actor, request)
        if alone:
            _decide(closure, ClosureOutcome.CONFIRMED, "", actor, request, alone=alone)
    return closure


def _refuse_decided(closure) -> None:
    if StripeDifferenceClosureDecision.objects.filter(closure_id=closure.pk).exists():
        raise DifferenceError("This closure is already decided.")


def _decide(closure, outcome, note, actor, request, *, alone=""):
    from core import approval_rules

    with transaction.atomic():
        lock(StripeDifferenceClosure, closure.pk)
        _refuse_decided(closure)
        decision = StripeDifferenceClosureDecision.objects.create(
            closure=closure, outcome=outcome, note=note, alone=bool(alone), decided_by=actor
        )
        if alone:
            approval_rules.record_alone(RULE, actor, request, CONFIRM, closure, basis=alone)
        _audit(
            "payments.difference_close_decided",
            closure,
            actor,
            request,
            outcome=outcome,
            how="alone" if alone else ("proposer" if outcome == "withdrawn" else "second"),
        )
        if outcome == ClosureOutcome.CONFIRMED:
            _settle_alerts()
    return decision


def confirm(closure: StripeDifferenceClosure, *, actor, request=None, note: str = ""):
    """A board member other than the proposer, never on their own home."""
    require(actor, CONFIRM)
    from core import approval_rules

    _refuse_decided(closure)  # before any check that couldn't help (#556)
    alone = ""
    if closure.proposed_by_id == getattr(actor, "pk", None):
        # As when it was proposed: its approval rule may let one person finish it.
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words="A different board member must confirm closing a difference you proposed.",
            error=DifferenceError,
            started_at=closure.created_at,
        )
    conflicts.refuse(
        actor,
        closure,
        area="payments",
        action="difference_confirm",
        request=request,
        error=DifferenceError,
    )
    return _decide(
        closure, ClosureOutcome.CONFIRMED, _clean(note, NOTE_MAX), actor, request, alone=alone
    )


def refuse(closure: StripeDifferenceClosure, *, note: str, actor, request=None):
    """A board member refuses with a note; the proposer withdraws it."""
    note = _clean(note, NOTE_MAX)
    if closure.proposed_by_id == getattr(actor, "pk", None):
        require(actor, PROPOSE)
        outcome = ClosureOutcome.WITHDRAWN
    else:
        require(actor, CONFIRM)
        if len(note) < 3:  # before any check or record of its own (#556)
            raise DifferenceError("Say why closing this difference is refused.")
        _refuse_decided(closure)
        conflicts.refuse(
            actor,
            closure,
            area="payments",
            action="difference_refuse",
            request=request,
            error=DifferenceError,
        )
        outcome = ClosureOutcome.REFUSED
    return _decide(closure, outcome, note, actor, request)


def _settle_alerts(
    words: str = "Every difference explained and closed (see Online payments).",
) -> None:
    """Once nothing in the latest check is left open, the day's "records do
    not match" items have nothing left to say: close them with a note (the
    item stays, with who did what on Online payments)."""
    from payments.models import AlertKind, PaymentAlert

    run = StripeReconciliation.objects.first()
    if run is None or open_problems(run):
        return
    with system_access("stripe difference: settle the day's items"):
        PaymentAlert.objects.filter(kind=AlertKind.RECONCILIATION, resolved_at__isnull=True).update(
            resolved_at=timezone.now(),
            resolution=words,
        )
