"""What an owner pays online (decision D32-payments, replacing the fee part
of D21): a surcharge on CREDIT cards only. Bank payments (ACH) and debit or
prepaid cards carry no fee: the HOA absorbs their cost (card-network rules
forbid surcharging debit and prepaid cards, and cap credit surcharges at 3%).
Integer cents throughout."""

from __future__ import annotations

import datetime

from django.utils import timezone

from community.rules import rule, rule_with_citation
from core.money import format_cents
from core.scoping import internal

BANK, DEBIT, CREDIT = "bank", "debit", "credit"
SURCHARGE_RULE = "payments.credit_card_surcharge_bp"
MAX_SURCHARGE_BP = 300  # 3%: hard cap in code, whatever the rule says


def surcharge_bp() -> int:
    """The credit card surcharge in hundredths of a percent, capped at 3%."""
    value = rule(SURCHARGE_RULE)
    return max(0, min(int(value or 0), MAX_SURCHARGE_BP))


def surcharge(amount_cents: int, method: str) -> int:
    """The surcharge added to a payment of ``amount_cents``: credit cards
    only; zero for bank and debit. Every surcharge in the portal (Pay online,
    automatic payments, quotes, statements) comes from here.

    Capped at the association's real cost of accepting the card for that
    payment (owner 2026-12-04, D-B076-COSTS, PC-1: "Cap surcharge at cost",
    then "Real cost (Recommended)"): the largest whole-cent ``s`` with
    ``s <= `` the surcharge rule (at most 3%, rounded up to the next cent)
    and ``s <= costs.cost(amount_cents + s, credit)``, the same figure the
    "HOA costs" line shows for the amount charged. At the defaults (3%;
    2.9% + $0.30) that is the full 3% up to about $2,307.69 and slightly
    less above. A credit card cost of 0 means no surcharge."""
    if method not in (BANK, DEBIT, CREDIT):
        raise ValueError("Unknown payment method.")
    if amount_cents <= 0 or method != CREDIT:
        return 0
    flat = -(-amount_cents * surcharge_bp() // 10_000)  # ceiling division
    return _capped_at_cost(amount_cents, flat)


def _capped_at_cost(amount_cents: int, flat: int) -> int:
    """The largest ``s`` in ``0..flat`` with ``s <= cost(amount + s)``.

    ``cost(amount + s) - s`` never grows as ``s`` grows (the percent is at
    most 10%, so one more cent of surcharge adds at most one cent of cost),
    so the cents that qualify run from 0 up to the answer: a binary search
    finds it in at most about 40 steps, whatever the amount."""
    from payments import costs

    bp, fixed, cap = costs.schedule(costs.CREDIT)  # read once: the same rules as cost()

    def fits(s: int) -> bool:
        return s <= costs.calculate(amount_cents + s, bp=bp, fixed_cents=fixed, cap_cents=cap)

    if flat <= 0:
        return 0
    if fits(flat):
        return flat
    low, high = 0, flat  # fits(low) always (cost is never negative); not fits(high)
    while high - low > 1:
        mid = (low + high) // 2
        if fits(mid):
            low = mid
        else:
            high = mid
    return low


def surcharge_applies() -> bool:
    """A credit card payment can carry a surcharge: the rule is above zero
    and the configured credit card cost is not zero."""
    from payments import costs

    if not surcharge_bp():
        return False
    bp, fixed, _cap = costs.schedule(costs.CREDIT)
    return bool(bp or fixed)


def surcharge_words() -> str:
    """How the surcharge is described in general: "up to 3%"."""
    return f"up to {percent_text(surcharge_bp())}"


def percent_text(bp: int) -> str:
    whole, rest = divmod(bp, 100)
    return f"{whole}%" if not rest else f"{whole}.{rest:02d}".rstrip("0") + "%"


def disclosure() -> str:
    """The surcharge notice shown before an owner pays (counsel to confirm the
    wording before live payments; runbook go-live checklist)."""
    if not surcharge_applies():
        return "No surcharge applies to any online payment."
    return (
        f"A surcharge of {surcharge_words()} applies to credit card payments; no surcharge on "
        "debit cards or bank payments. The surcharge is not greater than our cost of "
        "accepting credit cards."
    )


def payment_options(amount_cents: int) -> list[dict]:
    """Each way to pay with its fee and total, shown before the redirect;
    with what it costs the association to process the amount charged
    (``hoa_cost_cents``) and exactly one marked ``cheapest`` for the payer
    (D-B076-COSTS). The credit card surcharge is ``surcharge`` (capped at
    the credit card cost)."""
    from payments import costs

    citation = rule_with_citation(SURCHARGE_RULE)[1]
    credit_label = (
        f"Credit card (surcharge {surcharge_words()})" if surcharge_applies() else "Credit card"
    )
    out = []
    for method, label in (
        (BANK, "Bank account (no fee)"),
        (DEBIT, "Debit card (no fee)"),
        (CREDIT, credit_label),
    ):
        fee = surcharge(amount_cents, method)
        out.append(
            {
                "method": method,
                "label": label,
                "fee_cents": fee,
                "total_cents": amount_cents + fee,
                "total_text": format_cents(amount_cents + fee),
                "citation": citation if method == CREDIT else "",
                "hoa_cost_cents": costs.cost(amount_cents + fee, method),
            }
        )
    best = costs.cheapest(out) if out else ""
    for o in out:
        o["cheapest"] = o["method"] == best
    return out


def online_payments_enabled(request=None) -> bool:
    """True only when the board switched the feature on AND a provider is
    set up with a key this server may use, so pages never offer a button
    that cannot work."""
    from core import features
    from payments.providers import config

    return features.enabled("online_payments", request) and config().available


ACCEPT_CHECKS_RULE = "payments.accept_checks"


def checks_accepted(request=None) -> bool:
    """Whether owners are told how to pay by check (owner, 2026-12-01).
    Rule ``payments.accept_checks``: "yes" always, "no" never, "auto" (the
    default) only while online payments are not usable. Presentation only:
    a check that arrives anyway is still recorded by the treasurer."""
    value = str(rule(ACCEPT_CHECKS_RULE) or "auto").strip().lower()
    if value == "yes":
        return True
    if value == "no":
        return False
    return not online_payments_enabled(request)


def former_owner_checks() -> bool:
    """Whether a former owner is told how to pay by check: they can't pay online, so
    also with online payments on, unless the board said no checks."""
    return str(rule(ACCEPT_CHECKS_RULE) or "auto").strip().lower() != "no"


CHECK_FEE_RULE = "payments.check_fee_cents"


def check_fee() -> tuple[int, str]:
    """The board's convenience fee for a check payment (D-FEES, owner
    2026-12-17) and its citation: (0, "") when none is set, cited, or while
    checks are not accepted."""
    cents, citation = rule_with_citation(CHECK_FEE_RULE)
    if not cents or not (citation or "").strip() or not checks_accepted():
        return 0, ""
    return int(cents), citation.strip()


def check_fee_words() -> str:
    """One sentence for owners, or "" with no fee."""
    cents, _citation = check_fee()
    if not cents:
        return ""
    return f"A {format_cents(cents)} convenience fee is added to your account for each check. "


def fee_summary() -> str:
    """The fee rule in one line for printed statements (D43): bank and
    debit free, credit cards at the configured surcharge."""
    if not surcharge_applies():
        return "No fee for any online payment."
    return (
        f"Bank transfer or debit card: no fee. Credit card: surcharge {surcharge_words()}, "
        "never more than the cost of accepting the card."
    )


def fees_short() -> str:
    """The ways to pay and the same rule, in as few words as a printed
    statement needs (owner 2026-12-23); the page where the owner pays states
    the rest and each total before paying."""
    if not surcharge_applies():
        return "Bank transfer, debit card or credit card. No fee for any online payment."
    return f"Bank transfer or debit card: no fee. Credit card: surcharge {surcharge_words()}."


# --- How to pay, in one place (owner 2026-12-04) ----------------------------------------
# "I want to push people towards online payments": every statement, slip,
# letter, email and page leads with paying online (the portal and the QR
# code), then autopay; a check is a short last line, and only while checks
# are accepted (rule payments.accept_checks). Plain sentences, no markup:
# callers add their own (PDF bold, HTML).

ONLINE_METHODS = "from your bank account or with a debit or credit card"
# Only what autopay really pays (#722): the regular charge, and special assessment
# installments an owner includes; never late fees or fines.
AUTOPAY_LINE = (
    "Set up autopay on My account to pay your regular charge automatically when due "
    "(not late fees or fines)."
)


def pay_online_line(portal: str) -> str:
    """The first way to pay: online."""
    return (
        f"Pay online: go to {portal}, sign in and open My account. You can pay "
        f"{ONLINE_METHODS}. {fee_summary()}"
    )


def check_lead(online: bool | None = None) -> str:
    """How a check line starts: "Paying by check? " as an aside beside online
    payment; "To pay, mail a check. " when online payments are off and a check
    is the only way (owner 2026-12-08, as My account does)."""
    if online is None:
        online = online_payments_enabled()
    lead = "Paying by check? " if online else "To pay, mail a check. "
    return lead + check_fee_words()


def check_line(
    *,
    payable_to: str,
    remit: str,
    account_number: str = "",
    slip: bool = False,
    online: bool | None = None,
) -> str:
    """The short last line for a check (only while checks are accepted)."""
    number = f" Write account {account_number} on it." if account_number else ""
    with_slip = " with the slip below" if slip else ""
    return (
        f"{check_lead(online)}Make it payable to {payable_to} and mail it{with_slip} to "
        f"{remit}.{number}"
    )


def how_to_pay_lines(
    *,
    portal: str,
    payable_to: str = "",
    remit_lines=(),
    account_number: str = "",
    contact: str = "",
    request=None,
) -> list[str]:
    """How to pay, online first: the portal, then autopay, then a check only
    while checks are accepted and a mailing address is set; with neither,
    whom to contact. For emails and plain-text letters."""
    online = online_payments_enabled(request)
    lines = []
    if online:
        lines.append(pay_online_line(portal))
        if autopay_on(request):
            lines.append(AUTOPAY_LINE)
    remit = ", ".join(line.strip() for line in remit_lines if line.strip())
    if checks_accepted(request) and remit and payable_to:
        lines.append(check_line(payable_to=payable_to, remit=remit, account_number=account_number))
    if not lines:
        lines.append(
            f"Please contact {contact} to arrange payment."
            if contact
            else "Please contact the board to arrange payment."
        )
    return lines


def email_pay_lines(
    *,
    pay_link: str,
    check_where: str = "Your statement says who to make it out to and where to send it.",
    online: bool | None = None,
    request=None,
    has_autopay: bool = False,
) -> list[str]:
    """How to pay in a plain-text email, online first (owner 2026-12-04): the
    link on its own line (the HTML part makes it a button), the ways to pay,
    autopay; then "Paying by check?" only while checks are accepted. Empty
    when neither applies (the email then says nothing about paying)."""
    from ledger import go_live

    if online is None:
        online = online_payments_enabled(request)
    lines: list[str] = []
    first = go_live.before_first_charge() if online else None
    if first is not None:
        # The portal takes nothing yet (G3; 0.161 review SIR-3501).
        lines += [f"You can pay online from {first:%B} {first.day}, {first.year}:", pay_link]
        online = False
    if online:
        lines += [
            "The quickest way to pay is online:",
            pay_link,
            f"You can pay {ONLINE_METHODS}.",
        ]
        # Only to a home without autopay (owner 2026-12-21: fewer nudges).
        if autopay_on(request) and not has_autopay:
            lines.append(AUTOPAY_LINE)
    if checks_accepted(request):
        lines.append(f"{check_lead(online)}{check_where}")
    return lines


def autopay_on(request=None) -> bool:
    """Owners can set up autopay (the feature on and online payments usable)."""
    from payments.autopay import autopay_enabled

    return autopay_enabled(request)


def statement_pay_url(lot) -> str:
    """The address behind a printed statement's "Pay online" QR code (D43),
    or "" when online payments are not usable or the site address is unknown.

    A plain address of a signed-in page: no token, account number or
    personal data. ``home`` only picks which of the reader's own homes to
    open (``views.pay_start``): anyone else who scans it signs in and then
    sees their own account, never this one."""
    from django.conf import settings
    from django.urls import reverse

    base = (getattr(settings, "PORTAL_BASE_URL", "") or "").rstrip("/")
    if not base.startswith(("https://", "http://")) or not online_payments_enabled():
        return ""
    return f"{base}{reverse('pay_start')}?home={int(lot.pk)}"


# --- Owner-facing words for online payments (statements, My account) ---------------------

OWNER_METHOD_WORDS = {CREDIT: "credit card", DEBIT: "debit card", BANK: "bank account"}


def owner_payment_text(entries) -> dict[int, str]:
    """Plain words for the online (Stripe) payments among ledger ``entries``,
    by entry id: "Online payment (credit card)", "(debit card)" or "(bank
    account)", never Stripe's code. A refund of one reads "Refund of online
    payment (credit card)". One query. A payment moved to another account
    (a copy carrying the same reference) is matched by its reference.
    Presentation only: the stored description and reference are unchanged."""
    from django.db.models import Q

    from payments.models import StripePayment

    entries = [e for e in entries if e.kind in ("payment", "refund")]
    if not entries:
        return {}
    ids = [e.pk for e in entries if e.kind == "payment"]
    refs = {e.reference for e in entries if e.reference}
    rows = StripePayment.objects.unscoped("owner payment words").filter(
        Q(entry_id__in=ids) | Q(payment_intent_id__in=refs)
    )
    by_entry, by_ref = {}, {}
    for entry_id, ref, method in rows.values_list("entry_id", "payment_intent_id", "method"):
        words = OWNER_METHOD_WORDS.get(method, "")
        by_entry[entry_id] = by_ref[ref] = words
    out = {}
    for e in entries:
        if e.kind == "payment":
            words = by_entry.get(e.pk, by_ref.get(e.reference))
            if words is not None:
                out[e.pk] = f"Online payment ({words})" if words else "Online payment"
        elif e.reference in by_ref:
            words = by_ref[e.reference]
            out[e.pk] = (
                f"Refund of online payment ({words})" if words else "Refund of online payment"
            )
    return out


# --- For the accounting export and deposits (ledger.accounting) ----------------------------


def online_entry_ids() -> set[int]:
    """Ledger payment entries that came from Stripe (they reach the bank in
    Stripe payouts, not in deposit batches), and the copies of those moved to
    another account: a refund or return of the copy leaves Stripe too, so the
    copy is never cash to deposit (release 0.159 review BUG-001)."""
    from ledger.services import with_moved_copies
    from payments.models import StripePayment

    return with_moved_copies(
        StripePayment.objects.unscoped("accounting").values_list("entry_id", flat=True)
    )


def journal_items(start, end) -> dict[str, list[tuple]]:
    """Stripe-side journal lines for the period, so the books balance:
    surcharges (income), the surcharge part of every refund (refund_portions),
    Stripe's processing fees (expense) and payouts (Stripe clearing to the
    bank). The payment part of a refund is booked from the owner's account,
    when the board records the refund or reverses the payment."""
    from django.utils import timezone

    from payments.models import StripeBalanceTransaction, StripePayment, StripePayout

    out: dict[str, list[tuple]] = {
        "surcharges": [],
        "surcharge_refunds": [],
        "fees": [],
        "payouts": [],
    }
    for p in StripePayment.objects.unscoped("accounting").select_related("lot"):
        day = timezone.localdate(p.recorded_at)
        if p.surcharge_cents and start <= day <= end:
            out["surcharges"].append((day, f"S{p.pk}", p.surcharge_cents, p.lot))
    for ev, surcharge_part, _base, failed in _all_portions():
        if not surcharge_part:
            continue
        day = timezone.localdate(ev.seen_at)
        if start <= day <= end:
            out["surcharge_refunds"].append((day, f"E{ev.pk}", surcharge_part, ev.payment.lot))
        if failed is not None:
            # The money never went back: put back the day Stripe said so, never by
            # changing the day it was first seen (its month may be closed).
            day = timezone.localdate(failed.seen_at)
            if start <= day <= end:
                out["surcharge_refunds"].append(
                    (day, f"E{ev.pk}F", -surcharge_part, ev.payment.lot)
                )
    for bt in StripeBalanceTransaction.objects.exclude(fee_cents=0):
        day = timezone.localdate(bt.created)
        if start <= day <= end:
            out["fees"].append((day, f"B{bt.pk}", bt.fee_cents, bt.type))
    for po in StripePayout.objects.filter(arrival_date__range=(start, end)):
        out["payouts"].append((po.arrival_date, f"O{po.pk}", po.amount_cents, po.payout_id))
    return out


# --- Refunds (D33-acctfix-5) -----------------------------------------------------------------


def _round_half_up(numerator: int, denominator: int) -> int:
    return (2 * numerator + denominator) // (2 * denominator)


def refund_portions(payment=None) -> list[tuple]:
    """Every refund Stripe reported, split into (event, surcharge part,
    payment part), oldest first per payment.

    The surcharge is refunded in proportion (card-network rules require a
    partial refund to return the surcharge pro rata): after refunds totalling
    R of a payment of T (base B + surcharge S), round(R x S / T) of the
    surcharge has been refunded, and all of it once R reaches T. Each refund
    takes the difference, so the parts always add up and never exceed S. The
    one exception is the debit-card safety net: a refund of exactly the
    surcharge, owed because a non-credit card paid one, is all surcharge.

    A refund that failed or was canceled is left out: nothing went back. A
    pending one counts."""
    return [(ev, part, base) for ev, part, base, failed in _all_portions(payment) if not failed]


def _all_portions(payment=None) -> list[tuple]:
    """``refund_portions`` with the refunds that failed: (event, surcharge
    part, payment part, the status row that says it failed or None)."""
    from payments.models import (
        AlertKind,
        EventKind,
        PaymentAlert,
        StripeEvent,
        StripeRefundStatus,
    )
    from payments.refund_receipts import NOT_SENT

    surcharge_due = set(
        PaymentAlert.objects.unscoped("refunds")
        .filter(kind=AlertKind.SURCHARGE_REFUND)
        .values_list("key", flat=True)
    )
    events = (
        StripeEvent.objects.unscoped("refunds")
        .filter(kind=EventKind.REFUND_SEEN)
        .select_related("payment__lot")
        .order_by("payment_id", "seen_at", "id")
    )
    if payment is not None:
        events = events.filter(payment=payment)
    # The row that first said a refund failed (failed and canceled are final).
    failures: dict = {}
    for row in (
        StripeRefundStatus.objects.unscoped("refunds")
        .filter(event__in=events.order_by(), status__in=NOT_SENT)
        .order_by("seen_at", "id")
    ):
        failures.setdefault(row.event_id, row)
    out = []
    earlier: dict[int, list[tuple]] = {}
    for ev in events:
        p = ev.payment
        before = earlier.setdefault(p.pk, [])
        # Split once and for all: a refund counts for the ones after it unless it
        # had already failed when they were made. A later failure never changes
        # a part that is in the books.
        stood = [
            (amount, part)
            for amount, part, failure in before
            if failure is None or failure.seen_at > ev.seen_at
        ]
        refunded = sum(amount for amount, _part in stood)
        surcharge_refunded = sum(part for _amount, part in stood)
        amount = ev.amount_cents
        if (
            p.payment_intent_id in surcharge_due
            and amount == p.surcharge_cents
            and not surcharge_refunded
        ):
            part = amount
        else:
            part = surcharge_share(p, refunded, surcharge_refunded, amount)
        failed = failures.get(ev.pk)
        before.append((amount, part, failed))
        out.append((ev, part, amount - part, failed))
    return out


def surcharge_share(payment, refunded: int, surcharge_refunded: int, amount: int) -> int:
    """The surcharge part of a refund of ``amount`` after refunds totalling
    ``refunded`` (of which ``surcharge_refunded`` was surcharge), pro rata
    (``refund_portions``). Also used to work out what to refund at Stripe
    for a given amount off the account (``payments.refund_requests``)."""
    total = payment.base_cents + payment.surcharge_cents
    if not total or not payment.surcharge_cents:
        part = 0
    elif refunded + amount >= total:
        part = payment.surcharge_cents - surcharge_refunded
    else:
        cumulative = _round_half_up((refunded + amount) * payment.surcharge_cents, total)
        part = max(0, min(cumulative, payment.surcharge_cents) - surcharge_refunded)
    return min(part, amount)


def record_refund(alert, *, actor, request=None):
    """The board records a refund Stripe reported (a "Refund to record" item)
    on the owner's account: the payment's share of it becomes a refund entry
    (the surcharge share is booked in the journal by itself), and the item
    closes. Returns the ledger entry, or None when the refund was all
    surcharge."""
    from django.db import transaction
    from django.utils import timezone

    from audit.services import record_event
    from core import conflicts
    from core.money import format_cents
    from core.policy import require
    from ledger import services as ledger
    from payments.models import AlertKind, EventKind, PaymentAlert, StripeEvent

    require(actor, "payments.manage")
    conflicts.refuse(
        actor,
        alert,
        area="payments",
        action="record_refund",
        request=request,
        error=ledger.LedgerError,
    )
    with transaction.atomic():
        alert = PaymentAlert.objects.unscoped("record refund").select_for_update().get(pk=alert.pk)
        if alert.kind != AlertKind.REFUND or alert.resolved_at is not None:
            raise ledger.LedgerError("This item is not a refund waiting to be recorded.")
        event = (
            StripeEvent.objects.unscoped("record refund")
            .filter(kind=EventKind.REFUND_SEEN, stripe_id=alert.key)
            .select_related("payment__entry")
            .first()
        )
        if event is None:
            raise ledger.LedgerError("Stripe's record of this refund was not found.")
        from core.locks import lock
        from payments.refund_receipts import NOT_SENT, latest

        # The poller appends a status under the same lock (note_status): either it
        # sees this refund entry and tells the board of a failure, or this sees the
        # failure and records nothing (CodeRabbit, PR 293).
        lock(StripeEvent, event.pk)
        last = latest(event)
        if last is not None and last.status in NOT_SENT:
            # D-REFUND-RECEIPT: the money never went back, so nothing goes on the account.
            raise ledger.LedgerError(
                "Stripe reports this refund did not go through; there is nothing to record. "
                "Close the item with a note."
            )
        base = next(b for ev, _s, b in refund_portions(event.payment) if ev.pk == event.pk)
        entry = None
        if base:
            entry = ledger.record_online_refund(
                payment=event.payment.entry,
                amount_cents=base,
                refund_id=event.stripe_id,
                actor=actor,
                request=request,
            )
        PaymentAlert.objects.unscoped("record refund").filter(pk=alert.pk).update(
            resolved_at=timezone.now(),
            resolved_by=actor,
            resolution=(
                f"Recorded on the account: {format_cents(base)} of the payment refunded"
                f" ({format_cents(event.amount_cents - base)} surcharge)."
                if base
                else "The refund was all surcharge; nothing to record on the account."
            ),
        )
    record_event(
        "payments.refund_recorded",
        actor=actor,
        request=request,
        target=alert,
        metadata={"alert_id": alert.pk, "amount_cents": base},
    )
    return entry


# --- Refund requests (payments.refund_requests, D-REFUND-REQUEST) -----------------------


def refundable_entry_ids(lot_id: int) -> dict[int, int]:
    """For the home's account page: ledger entry id -> online payment id of
    the payments that may still be refunded online."""
    from payments.refund_requests import refundable_entry_ids as ids

    return ids(lot_id)


def refund_requests_for_lot(user, lot_id: int) -> list[dict]:
    """The home's refund requests, for its account page (board side)."""
    from core.policy import can
    from payments.refund_requests import APPROVE, PROPOSE, for_lot

    if not (can(user, PROPOSE) or can(user, APPROVE)):
        return []
    return for_lot(user, lot_id)


# --- Automatic payments (payments.autopay, D46) ----------------------------------------


def ownership_changed(lot_id: int) -> int:
    """For ledger.services.account_periods_change: a sale or ended ownership
    cancels automatic payments and ends the saved bank of every account of
    the lot that is now closed (the new owners never inherit them)."""
    from payments.autopay import ownership_changed as cancel_closed
    from payments.saved_bank import ownership_changed as end_saved_banks

    # D-SAVED-BANK: saved banks of closed accounts end too (detached).
    return cancel_closed(lot_id) + end_saved_banks(lot_id)


def revoke_pay_codes(account_id, *, reason: str, actor=None, request=None) -> int:
    """Someone left the account: the statement pay codes they may have seen
    stop working (``payments.pay_codes.revoke``)."""
    from payments import pay_codes

    return pay_codes.revoke(account_id, reason=reason, actor=actor, request=request)


@internal("payments daily")
def end_sold_accounts() -> int:
    """Daily: a sale recorded ahead whose day has come ends the seller's
    automatic payments and saved bank (#457 BUG-009)."""
    from community.models import Account

    today = timezone.localdate()
    lots = Account.objects.filter(
        closed_on__lte=today, closed_on__gte=today - datetime.timedelta(days=60)
    ).values_list("lot_id", flat=True)
    return sum(ownership_changed(lot_id) for lot_id in sorted(set(lots)))


# --- The help assistant's "how do I pay" answer (D-ASSISTANT-CONTEXT, owner 2026-12-18) --------


def _kind_and_last4(method_type: str, brand: str, funding: str, last4: str) -> str:
    """ "Visa card ending 4242", "bank account ending 6789": the kind of method and its last
    four digits only, never a bank's or the payment supplier's name."""
    tail = f" ending {last4}" if last4 else ""
    if method_type in ("bank", "us_bank_account"):  # one-time and automatic payments
        return "bank account" + tail
    name = (brand or "").replace("_", " ").title()
    if name.lower() in ("amex", "american express"):
        name = "American Express"
    kind = f"{funding} card" if funding in ("debit", "prepaid") else "card"
    return (f"{name} {kind}" if name else kind) + tail


def payment_method_summary(user, lot) -> dict | None:
    """How ``user`` pays for ``lot`` today, for the help assistant: automatic payments
    (on, paused or off, with the schedule and the method) and the bank saved for one-time
    payments. None when online payments are off or they may not pay for this home. Reads
    the same records as My account's autopay and Pay panels."""
    from payments import autopay, saved_bank

    if not online_payments_enabled():
        return None
    auto = autopay.for_payer(user, lot) if autopay.autopay_enabled() else None
    saved = saved_bank.for_payer(user, lot)
    if auto is None and saved is None:
        return None
    out = {
        "autopay": "",
        "autopay_method": "",
        "schedule": "",
        "saved": "",
        "saved_whose": "",
        "next_on": None,
        "next_cents": 0,
    }
    if auto is not None:
        account = autopay._current_account(lot.pk)
        st = autopay.state(account.pk) if account is not None else None
        out["autopay"] = auto["status"]
        out["schedule"] = auto["schedule_text"] if auto["status"] != autopay.OFF else ""
        if auto.get("next"):
            # The next automatic charge (date, amount, surcharge), as My account shows it.
            when, base, surcharge = auto["next"]
            out["next_on"], out["next_cents"] = when, base + surcharge
        if st is not None and st.method is not None and auto["status"] != autopay.OFF:
            m = st.method
            out["autopay_method"] = _kind_and_last4(m.method_type, m.brand, m.funding, m.last4)
    if saved is not None and saved.get("saved") is not None:
        out["saved"] = _kind_and_last4("bank", "", "", saved["saved"].last4)
        # Whose it is, as the Pay panel says it (release 0.136 review BUG-001): the account's
        # saved bank may belong to another payer of the home, and only they can pay from it.
        if saved.get("usable"):
            out["saved_whose"] = "mine"
        elif saved.get("mine"):
            out["saved_whose"] = "mine_unusable"
        else:
            out["saved_whose"] = "other"
    return out


def approved_refunds_by_account(lot_id: int) -> dict[int, int]:
    """Account -> cents of the home's approved online refunds not made yet: the ledger
    keeps that credit for them (D-REFUND-HOLD)."""
    from payments.refund_requests import held_by_account

    return held_by_account(lot_id)


def open_refund_requests_cents(account_id: int) -> int:
    """Account amounts of online refund requests still open on this account
    (D-REFUND-REQUEST): Disbursements counts them as reserved credit."""
    from payments.refund_requests import _open_on_account

    return _open_on_account(account_id)
