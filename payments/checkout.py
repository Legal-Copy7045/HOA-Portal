"""Starting a Stripe hosted Checkout and recording what Stripe confirms
(decision D32-payments).

Pull, never push: there is no webhook (no anonymous endpoint, D24). The
owner's return to the success page is only a hint to check now; the truth is
always a server-side GET to api.stripe.com with our key. The only thing read
from the browser is the opaque session id, which must be the one stored on a
PendingCheckout this signed-in person started.

A payment is recorded only when every check below holds on the objects
fetched from Stripe; any mismatch records nothing, is audited
("payments.mismatch", ids and codes only) and becomes a board My item.
"""

from __future__ import annotations

import datetime
import logging
import secrets
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import internal, system_access
from ledger.accounts import CURRENT
from payments import services as fees
from payments import stripe_api
from payments.models import (
    AlertKind,
    CheckoutState,
    Method,
    PaymentAlert,
    PendingCheckout,
    StripePayment,
)
from payments.providers import config

logger = logging.getLogger("payments")

CHECKOUT_HOURS = 24
MIN_CENTS = 100  # $1.00
MAX_STARTS_PER_HOUR = 10


class PaymentError(ValueError):
    pass


# --- Who may pay ---------------------------------------------------------------------------


# What the payer reads when a payment cannot start (never the provider's name, owner 2026-12-15).
START_FAILED = "The payment could not start right now. Please try again later."


def payable_lot_ids(user) -> frozenset[int]:
    """Lots this login may pay for: owners on the deed and authorized
    contacts. Not view-only contacts, tenants, former owners or managers, and
    never in the homeowner view (a board member looking as an owner)."""
    if not policy.can(user, "payments.pay"):
        return frozenset()
    roles = policy.roles_for(user)
    if roles.user_id is None or roles.user_id != getattr(user, "pk", None):
        return frozenset()
    return roles.owned_lot_ids | roles.authorized_lot_ids


def require_can_pay(user, lot) -> None:
    if lot.pk not in payable_lot_ids(user):
        raise PermissionDenied("payments.pay")


# --- Choosing what to pay ------------------------------------------------------------------


@dataclass
class Quote:
    base_cents: int
    charge_ids: list[int]
    options: list[dict]


def _own_open_charges(user, lot):
    from ledger import allocation

    # The household's whole account (D-OWN-ERA, owner 2026-12-15); a home
    # with no account today has nothing of anyone's to pay.
    from ledger.accounts import current_account_id

    if current_account_id(lot.pk) is None:
        return []
    return allocation.open_charges(lot.pk, account=CURRENT)


def payable_cents(lot_id: int) -> int:
    """What today's owners owe on their own account (a former owner's
    balance on the lot is never theirs to pay, D33-acctfix-1)."""
    from ledger.services import balance

    return max(balance(lot_id, account=CURRENT), 0)


def year_ahead_cents() -> int:
    """A year of dues: twelve times the monthly assessment, the same figure
    annual automatic payments name (``autopay.yearly_cents``)."""
    from payments import autopay

    return autopay.yearly_cents()


def credit_cents(lot_id: int) -> int:
    """Credit already on today's owners' account (a negative balance)."""
    from ledger.services import balance

    return max(-balance(lot_id, account=CURRENT), 0)


def processing_cents(lot_id: int) -> int:
    """The account's one-time bank payments still processing (their base):
    on its way, so counted like credit by the year-ahead limit."""
    from payments import bank_status

    return bank_status.one_time_processing_cents(lot_id)


def typed_limit_cents(lot_id: int) -> int:
    """The most a typed one-time payment may be (owner, 2026-11-29: pay up to a
    year ahead): the balance due, or a year of dues less the credit already
    on the account and less one-time bank payments still processing (0.53.0
    full check: a second year ahead cannot be paid while the first clears),
    whichever is more (BUG-005: prepaying cannot repeat without end). What
    is not needed for open charges stays as credit and pays future
    assessments as they are charged (the prepayment drawdown, D30). 0 or
    less: nothing more can be paid online."""
    return max(
        payable_cents(lot_id),
        year_ahead_cents() - credit_cents(lot_id) - processing_cents(lot_id),
    )


FULL_CREDIT_WORDS = (
    "Your account already has a year of credit; ask the board if you want to pay more."
)
ON_ITS_WAY_WORDS = (
    "A bank payment already on its way covers a year ahead; ask the board if you want to pay more."
)


def quote(user, lot, *, charge_ids=None, amount_cents=None) -> Quote:
    """What will be paid: the chosen open charges, or a typed amount up to
    the balance due or a year of dues, whichever is more (applied by the
    rule: open charges first, oldest first; the rest is credit)."""
    from community.terms import term_text

    require_can_pay(user, lot)
    due = payable_cents(lot.pk)
    # G3 (owner 2026-12-21): before the portal's first charge it takes no
    # money at all: owners keep paying the previous way until then (release
    # stand-in SIR-002: not even a charge that is open).
    from ledger import go_live

    if go_live.before_first_charge():
        raise PaymentError(go_live.nothing_due_words())
    if amount_cents:
        year = year_ahead_cents()
        credit = credit_cents(lot.pk)
        on_its_way = processing_cents(lot.pk)
        limit = max(due, year - credit - on_its_way)
        if limit <= 0:
            if credit > 0:
                raise PaymentError(FULL_CREDIT_WORDS)
            if on_its_way > 0:
                raise PaymentError(ON_ITS_WAY_WORDS)
            raise PaymentError("Nothing is due on this account.")
        if amount_cents < MIN_CENTS:
            raise PaymentError(f"The smallest online payment is {format_cents(MIN_CENTS)}.")
        if amount_cents > limit:
            if due >= year:
                raise PaymentError(f"You can pay up to the balance due, {format_cents(due)}.")
            raise PaymentError(
                term_text(
                    f"You can pay up to {format_cents(limit)} online: a year of {{terms}} "
                    "ahead. Ask the board before paying more."
                )
            )
        return Quote(amount_cents, [], fees.payment_options(amount_cents))
    if due <= 0:
        raise PaymentError("Nothing is due on this account.")
    open_ = {c.entry.pk: c for c in _own_open_charges(user, lot)}
    chosen = []
    for value in charge_ids or []:
        try:
            cid = int(value)
        except (TypeError, ValueError) as exc:
            raise PaymentError("Choose charges from your open charges.") from exc
        if cid not in open_:
            raise PaymentError("Choose charges from your open charges.")
        if cid not in chosen:
            chosen.append(cid)
    if not chosen:
        raise PaymentError("Choose at least one charge, or type an amount.")
    base = min(sum(open_[c].open_cents for c in chosen), due)
    if base < MIN_CENTS:
        raise PaymentError(f"The smallest online payment is {format_cents(MIN_CENTS)}.")
    return Quote(base, chosen, fees.payment_options(base))


def quote_all(user, lot) -> Quote:
    """Every open charge the payer can choose: what the payment page quotes
    when opened with ?all=1, and the amount on the dashboard's "Pay $X"
    button (one computation for both, BUG-008)."""
    return quote(user, lot, charge_ids=[c.entry.pk for c in _own_open_charges(user, lot)])


# --- Rate limit ------------------------------------------------------------------------------

RATE_WINDOW = datetime.timedelta(hours=1)


def clock_text(moment: datetime.datetime, now: datetime.datetime | None = None) -> str:
    """A moment as the community's clock reads it: "7:42 PM", with
    "tomorrow" when it falls on the next day there."""
    from community import site_time

    zone = site_time.zone()
    local = timezone.localtime(moment, zone)
    today = timezone.localtime(now or timezone.now(), zone).date()
    text = f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
    return text + (" tomorrow" if local.date() > today else "")


def refuse_if_too_many(attempts, limit: int, *, failed: str, error=None, now=None) -> None:
    """Refuse a new start when ``limit`` attempts were made in the last hour,
    saying when the next one is allowed (an hour after the oldest attempt in
    the window, community time). An attempt that never got a Stripe session
    (failed before a session id) is not counted, so a page that could not
    reach Stripe never locks anyone out."""
    from django.db.models import Q

    now = now or timezone.now()
    counted = attempts.filter(created_at__gte=now - RATE_WINDOW).exclude(
        Q(state=failed) & (Q(session_id__isnull=True) | Q(session_id=""))
    )
    if counted.count() < limit:
        return
    oldest = counted.order_by("created_at").values_list("created_at", flat=True)[
        counted.count() - limit
    ]
    raise (error or PaymentError)(
        f"Too many attempts. Please try again after {clock_text(oldest + RATE_WINDOW, now)}."
    )


# --- Starting a checkout ---------------------------------------------------------------------


def _person_and_account(user, lot):
    from community.models import Account, Person
    from ledger.accounts import current_account_id

    with system_access("checkout owner"):
        person = Person.objects.filter(user=user).first()
        # The account open today, never a future-dated sale's next one (catch-up #331,
        # stand-in SIR-523).
        account = Account.objects.filter(pk=current_account_id(lot.pk)).first()
    if person is None:
        raise PermissionDenied("payments.pay")
    return person, account


def _metadata(checkout: PendingCheckout) -> dict:
    """What we tag the session and payment with. Stripe drops a metadata key
    whose value is empty, so none is ever sent (BUG-009): a lot with no
    account yet sends no account_id."""
    values = {
        "pending_checkout": str(checkout.pk),
        "nonce": checkout.nonce,
        "lot_id": str(checkout.lot_id),
        "account_id": str(checkout.account_id or ""),
        "person_id": str(checkout.person_id or ""),
        "pay_code": str(checkout.pay_code_id or ""),
    }
    return {k: v for k, v in values.items() if v}


def session_params(checkout: PendingCheckout, home: str) -> dict:
    """The Checkout Session we ask Stripe for (hosted page; no card or bank
    numbers ever reach the portal)."""
    base = settings.PORTAL_BASE_URL
    line_items = [
        {
            "quantity": 1,
            "price_data": {
                "currency": "usd",
                "unit_amount": checkout.base_cents,
                "product_data": {"name": f"Payment on account, {home}"},
            },
        }
    ]
    if checkout.surcharge_cents:
        line_items.append(
            {
                "quantity": 1,
                "price_data": {
                    "currency": "usd",
                    "unit_amount": checkout.surcharge_cents,
                    "product_data": {
                        # No percent: it is capped at the cost (D-B076-COSTS).
                        "name": "Credit card surcharge"
                    },
                },
            }
        )
    params: dict = {
        "mode": "payment",
        "submit_type": "pay",
        # Always US dollars: with Adaptive Pricing on in the Stripe account, a
        # payer abroad is offered their own currency at a rate with Stripe's
        # 2 to 4% fee in it, which our pages never show (D-USD-ONLY).
        "adaptive_pricing": {"enabled": False},
        "client_reference_id": checkout.client_reference,
        "metadata": _metadata(checkout),
        "payment_intent_data": {
            "metadata": _metadata(checkout),
            "description": f"HOA payment, {home}",
        },
        "line_items": line_items,
        "success_url": base
        + reverse("pay_return", args=[checkout.pk])
        + "?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": base + reverse("pay_return", args=[checkout.pk]) + "?cancelled=1",
        "expires_at": int(checkout.expires_at.timestamp()),
    }
    if checkout.method == Method.BANK and checkout.save_bank:
        # D-SAVED-BANK: the payer ticked "Save this bank". The session is the
        # account's Stripe Customer's, and Stripe's page shows its standing
        # debit authorization and makes a multi-use mandate. Without the
        # tick nothing is saved.
        params["customer"] = checkout.customer_id
        params["payment_intent_data"]["setup_future_usage"] = "off_session"
    if checkout.method == Method.BANK:
        params["payment_method_types"] = ["us_bank_account"]
        params["payment_method_options"] = {
            "us_bank_account": {
                # Instant verification through Financial Connections where the
                # bank supports it, micro-deposits otherwise.
                "verification_method": "automatic",
                "financial_connections": {"permissions": ["payment_method"]},
            }
        }
    else:
        blocked = ["credit"] if checkout.method == Method.DEBIT else ["debit", "prepaid"]
        params["payment_method_types"] = ["card"]
        params["payment_method_options"] = {
            "card": {"restrictions": {"funding_types_blocked": blocked}}
        }
        # Link (Stripe's saved-payment wallet) can pay by bank or any card;
        # keep each session to the method the owner chose.
        params["wallet_options"] = {"link": {"display": "never"}}
    return params


def start(
    user,
    lot,
    *,
    method: str,
    charge_ids=None,
    amount_cents=None,
    save_bank: bool = False,
    request=None,
) -> str:
    """Create the PendingCheckout, then the Stripe session; returns the
    Stripe-hosted page to send the owner to. ``save_bank``: the payer ticked
    "Save this bank for future payments" (bank only, D-SAVED-BANK)."""
    from community.services import _refuse_read_only

    _refuse_read_only(user)
    require_can_pay(user, lot)
    cfg = config()
    if not cfg.available:
        raise PaymentError("Online payments are not available right now.")
    if method not in Method.values:
        raise PaymentError("Choose how to pay.")
    from core import setup_mode

    try:
        # Initial setup mode (D112): no real money moves while one person can
        # approve everything (as automatic payments, SEC-001).
        setup_mode.refuse_real_money("one_time_checkout", livemode=cfg.livemode)
    except setup_mode.SetupModeError as exc:
        raise PaymentError(str(exc)) from exc
    q = quote(user, lot, charge_ids=charge_ids, amount_cents=amount_cents)
    refuse_if_too_many(
        PendingCheckout.objects.unscoped("rate limit").filter(user=user),
        MAX_STARTS_PER_HOUR,
        failed=CheckoutState.FAILED,
        error=PaymentError,
    )
    person, account = _person_and_account(user, lot)
    surcharge = fees.surcharge(q.base_cents, method)
    now = timezone.now()
    customer_id = ""
    save_bank = bool(save_bank) and method == Method.BANK
    if save_bank and account is not None and account.closed_on is not None:
        # A sale is recorded for a later day: the payment goes ahead and the bank is not
        # kept (a page opened before the sale was recorded still asks; #462 SIR-958).
        save_bank = False
    if save_bank:
        from payments import saved_bank

        if account is None:
            raise PaymentError("This home has no account yet, so a bank cannot be saved.")
        # Security review SB-2: saving is a payment-method change (the D58
        # recovery lock, as Remove and auto-pay), and never replaces a bank
        # already saved for the account: it is removed first.
        try:
            saved_bank._refuse_if_locked(user)
        except saved_bank.SavedBankError as exc:
            raise PaymentError(str(exc)) from exc
        if saved_bank.current(account.pk) is not None:
            raise PaymentError(
                "A bank was saved for this home since this page opened. Reload the page to "
                "pay from it, or remove it on My account first."
            )
        customer_id = saved_bank.customer_for(account, cfg.livemode)
    checkout = PendingCheckout.objects.create(
        nonce=secrets.token_hex(32),
        lot=lot,
        account=account,
        person=person,
        user=user,
        method=method,
        charge_ids=q.charge_ids,
        base_cents=q.base_cents,
        surcharge_cents=surcharge,
        surcharge_bp=fees.surcharge_bp() if method == Method.CREDIT else 0,
        total_cents=q.base_cents + surcharge,
        livemode=cfg.livemode,
        save_bank=save_bank,
        customer_id=customer_id,
        expires_at=now + datetime.timedelta(hours=CHECKOUT_HOURS) - datetime.timedelta(minutes=5),
    )
    try:
        session = stripe_api.create_checkout_session(
            session_params(checkout, lot.label),
            idempotency_key=f"checkout-{checkout.pk}-{checkout.nonce[:24]}",
        )
    except stripe_api.StripeError as exc:
        _set_state(checkout, CheckoutState.FAILED)
        raise PaymentError(START_FAILED) from exc
    url = str(session.get("url") or "")
    session_id = str(session.get("id") or "")
    if (
        not url.startswith("https://checkout.stripe.com/")
        or not session_id.startswith("cs_")
        or bool(session.get("livemode")) != cfg.livemode
    ):
        _set_state(checkout, CheckoutState.FAILED)
        raise PaymentError(START_FAILED)
    PendingCheckout.objects.unscoped("checkout session").filter(pk=checkout.pk).update(
        session_id=session_id
    )
    record_event(
        "payments.checkout_started",
        actor=user,
        request=request,
        target=checkout,
        metadata={
            "lot_id": lot.pk,
            "checkout_id": checkout.pk,
            "method": method,
            "amount_cents": checkout.total_cents,
            "save_bank": save_bank,
        },
    )
    return url


def _set_state(checkout: PendingCheckout, state: str, **extra) -> None:
    """Never over a final state: another check may have recorded the payment
    since this one read it from Stripe (catch-up #399)."""
    rows = PendingCheckout.objects.unscoped("checkout state").filter(pk=checkout.pk)
    final = [CheckoutState.PAID, CheckoutState.MISMATCH, CheckoutState.FAILED]
    if state == CheckoutState.PROCESSING:
        rows = rows.exclude(state__in=final)
    elif state == CheckoutState.EXPIRED:
        # A bank payment under way was completed: nobody would ask about it again.
        rows = rows.exclude(state__in=[*final, CheckoutState.PROCESSING])
    if rows.update(state=state, state_changed_at=timezone.now(), **extra):
        checkout.state = state
    else:
        checkout.refresh_from_db(fields=["state"])


# --- Checking with Stripe -------------------------------------------------------------------


class Mismatch(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def _verify_session(checkout: PendingCheckout, session: dict) -> None:
    cfg = config()
    if session.get("id") != checkout.session_id:
        raise Mismatch("session_id")
    if session.get("client_reference_id") != checkout.client_reference:
        raise Mismatch("client_reference")
    # Compare what was sent; an empty value Stripe echoes or drops is no
    # difference (BUG-009).
    returned = {k: v for k, v in _obj(session.get("metadata")).items() if v not in ("", None)}
    if returned != _metadata(checkout):
        raise Mismatch("metadata")
    if bool(session.get("livemode")) != checkout.livemode or checkout.livemode != cfg.livemode:
        raise Mismatch("livemode")
    if session.get("currency") != "usd":
        raise Mismatch("currency")
    if session.get("amount_total") != checkout.total_cents:
        raise Mismatch("amount")
    if checkout.save_bank:
        customer = session.get("customer")
        customer = customer.get("id") if isinstance(customer, dict) else customer
        if not checkout.customer_id or customer != checkout.customer_id:
            raise Mismatch("customer")


def _verify_paid(checkout: PendingCheckout, pi: dict) -> dict:
    """The PaymentIntent and its charge, as succeeded and captured money for
    exactly what this checkout expected. Returns the charge."""
    if not pi.get("id") or (
        checkout.payment_intent_id and pi.get("id") != checkout.payment_intent_id
    ):
        raise Mismatch("payment_intent_id")
    if bool(pi.get("livemode")) != checkout.livemode:
        raise Mismatch("livemode")
    meta = _obj(pi.get("metadata"))
    if meta.get("pending_checkout") != str(checkout.pk) or meta.get("nonce") != checkout.nonce:
        raise Mismatch("metadata")
    if pi.get("currency") != "usd":
        raise Mismatch("currency")
    if pi.get("amount") != checkout.total_cents or pi.get("amount_received") != (
        checkout.total_cents
    ):
        raise Mismatch("amount")
    if pi.get("status") != "succeeded":
        raise Mismatch("not_succeeded")
    charge = _obj(pi.get("latest_charge"))
    if not charge:
        charge_id = pi.get("latest_charge")
        if not isinstance(charge_id, str):
            raise Mismatch("no_charge")
        charge = stripe_api.retrieve_charge(charge_id)
    if (
        charge.get("captured") is not True
        or charge.get("paid") is not True
        or charge.get("status") != "succeeded"
        or bool(charge.get("livemode")) != checkout.livemode
        or charge.get("amount") != checkout.total_cents
        or charge.get("currency") != "usd"
        or not str(charge.get("id") or "").startswith(("ch_", "py_"))
    ):
        raise Mismatch("charge")
    return charge


def _mismatch(checkout: PendingCheckout, code: str) -> None:
    _set_state(checkout, CheckoutState.MISMATCH)
    record_event(
        "payments.mismatch",
        actor=None,
        target=checkout,
        metadata={"checkout_id": checkout.pk, "code": code},
    )
    _alert(
        AlertKind.MISMATCH,
        f"checkout-{checkout.pk}",
        lot_id=checkout.lot_id,
        amount=checkout.total_cents,
        ref=checkout.session_id or "",
        detail=f"Online payment #{checkout.pk} was not recorded: Stripe's record did not "
        f"match ({code}). Check it in the Stripe dashboard.",
    )


def _alert(kind, key, *, lot_id=None, amount=0, ref="", detail="") -> PaymentAlert | None:
    try:
        with transaction.atomic():
            return PaymentAlert.objects.create(
                kind=kind,
                key=key[:255],
                lot_id=lot_id,
                amount_cents=amount,
                stripe_ref=ref[:255],
                detail=detail[:300],
            )
    except IntegrityError:
        return None


@internal("payments check")
def check(checkout: PendingCheckout, now=None) -> str:
    """Ask Stripe about this checkout now and record the payment if it is
    paid and everything matches. Idempotent. Returns the checkout's state."""
    if checkout.state in (CheckoutState.PAID, CheckoutState.MISMATCH, CheckoutState.FAILED):
        return checkout.state
    if checkout.saved_bank_id:
        # A debit from a saved bank (D-SAVED-BANK) has no Stripe session.
        from payments import saved_bank

        return saved_bank.check(checkout)
    if not checkout.session_id:
        return checkout.state
    PendingCheckout.objects.filter(pk=checkout.pk).update(last_checked_at=timezone.now())
    try:
        if checkout.state == CheckoutState.PROCESSING and checkout.payment_intent_id:
            pi = stripe_api.retrieve_payment_intent(checkout.payment_intent_id)
            return _from_payment_intent(checkout, pi)
        session = stripe_api.retrieve_checkout_session(checkout.session_id)
    except stripe_api.StripeError as exc:
        # Stripe says there is no such session (another key or account):
        # the poller stops asking after telling the board (fixres BUG-005).
        checkout.not_answered = True  # the state is as it was, not confirmed
        checkout.stripe_not_found = exc.status == 404 or exc.code == "bad_id"
        return checkout.state  # try again later
    try:
        _verify_session(checkout, session)
    except Mismatch as exc:
        _mismatch(checkout, exc.code)
        return checkout.state
    pi = _obj(session.get("payment_intent"))
    if session.get("status") == "expired":
        _set_state(checkout, CheckoutState.EXPIRED)
        return checkout.state
    if session.get("status") != "complete":
        if (now or timezone.now()) > checkout.expires_at:
            _set_state(checkout, CheckoutState.EXPIRED)
        return checkout.state
    if not pi:
        _mismatch(checkout, "no_payment_intent")
        return checkout.state
    if not checkout.payment_intent_id:
        try:
            with transaction.atomic():
                PendingCheckout.objects.filter(pk=checkout.pk).update(
                    payment_intent_id=pi.get("id")
                )
        except IntegrityError:
            _mismatch(checkout, "payment_intent_reused")
            return checkout.state
        checkout.payment_intent_id = pi.get("id")
    if session.get("payment_status") == "paid":
        return _from_payment_intent(checkout, pi)
    if pi.get("status") == "processing":
        _set_state(checkout, CheckoutState.PROCESSING)
        return checkout.state
    return _from_payment_intent(checkout, pi)


def _from_payment_intent(checkout: PendingCheckout, pi: dict) -> str:
    status = pi.get("status")
    if status == "processing":
        if checkout.state != CheckoutState.PROCESSING:
            _set_state(checkout, CheckoutState.PROCESSING)
        return checkout.state
    if status in ("requires_payment_method", "canceled"):
        # Only the first move to failed counts (a re-poll or the payer's
        # return page racing the poller changes nothing): it is audited once
        # and the payer of a bank payment is emailed once (owner, 2026-11-30).
        first = (
            PendingCheckout.objects.unscoped("checkout state")
            .filter(pk=checkout.pk)
            .exclude(state__in=[CheckoutState.FAILED, CheckoutState.PAID])
            .update(state=CheckoutState.FAILED, state_changed_at=timezone.now())
        )
        if not first:  # failed already, or paid since this was read
            checkout.refresh_from_db(fields=["state"])
            return checkout.state
        checkout.state = CheckoutState.FAILED
        if first:
            record_event(
                "payments.failed",
                actor=None,
                target=checkout,
                metadata={"checkout_id": checkout.pk, "code": str(status)},
            )
            if checkout.saved_bank_id:
                # D-SAVED-BANK: a failed debit makes the saved bank unusable
                # (never retried); the email below tells the payer.
                from payments import saved_bank

                error = _obj(pi.get("last_payment_error"))
                saved_bank.debit_failed(
                    checkout, str(error.get("decline_code") or error.get("code") or status)
                )
            elif checkout.save_bank:
                # D-SAVED-BANK: a bank whose first payment failed is never
                # kept; nor left on the customer at Stripe (review SB-4).
                from payments import saved_bank

                saved_bank.discard_unkept(checkout, pi)
            from payments.bank_status import email_failed

            email_failed(checkout)
        return checkout.state
    try:
        charge = _verify_paid(checkout, pi)
    except Mismatch as exc:
        _mismatch(checkout, exc.code)
        return checkout.state
    except stripe_api.StripeError:
        checkout.not_answered = True
        return checkout.state
    _record(checkout, pi, charge)
    if checkout.save_bank and checkout.state == CheckoutState.PAID:
        # D-SAVED-BANK: keep the bank only once its first payment is paid.
        from payments import saved_bank

        saved_bank.save_from_payment(checkout, pi, charge)
    return CheckoutState.PAID


def _succeeded_on(checkout: PendingCheckout, charge: dict) -> datetime.date:
    """The day Stripe says the money was paid: when its balance line was made
    (a bank payment gets one only once it has succeeded), else when the
    charge was made; never before the checkout started or after today. Not
    the day the poller happened to see it (BUG-003)."""
    today = timezone.localdate()
    bt = charge.get("balance_transaction")
    for stamp in (bt.get("created") if isinstance(bt, dict) else None, charge.get("created")):
        if isinstance(stamp, int) and not isinstance(stamp, bool) and stamp > 0:
            day = timezone.localdate(datetime.datetime.fromtimestamp(stamp, tz=datetime.UTC))
            return min(max(day, timezone.localdate(checkout.created_at)), today)
    return today


def _payer_account(locked: PendingCheckout) -> int | None:
    """The account of the person who paid, stored when they started (one of
    this lot's), whatever happened to the lot since (D34-fixmoney-1)."""
    from ledger.accounts import check_account
    from ledger.services import LedgerError

    try:
        with system_access("payer account"):
            return check_account(locked.lot_id, locked.account_id)
    except LedgerError:
        return None


def _funding(charge: dict) -> str:
    details = _obj(charge.get("payment_method_details"))
    if details.get("type") == "us_bank_account":
        return "bank"
    funding = _obj(details.get("card")).get("funding")
    return str(funding) if funding in ("credit", "debit", "prepaid") else "unknown"


@internal("payments record")
def _record(checkout: PendingCheckout, pi: dict, charge: dict) -> StripePayment | None:
    from community.models import Lot
    from ledger import services as ledger

    bt = charge.get("balance_transaction")
    bt_id = bt.get("id") if isinstance(bt, dict) else (bt if isinstance(bt, str) else "")
    fee = bt.get("fee") if isinstance(bt, dict) else None
    funding = _funding(charge)
    with transaction.atomic():
        locked = PendingCheckout.objects.select_for_update().get(pk=checkout.pk)
        existing = StripePayment.objects.filter(payment_intent_id=pi["id"]).first()
        if existing is not None or locked.state == CheckoutState.PAID:
            if (
                existing is not None
                and existing.checkout_id == locked.pk
                and locked.state != CheckoutState.PAID
            ):
                # Its payment is recorded: the checkout says so too (catch-up #399).
                PendingCheckout.objects.filter(pk=locked.pk).update(
                    state=CheckoutState.PAID, state_changed_at=timezone.now()
                )
                checkout.state = CheckoutState.PAID
            return existing
        if locked.state in (CheckoutState.MISMATCH, CheckoutState.FAILED):
            return None
        lot = Lot.objects.get(pk=locked.lot_id)
        entry = ledger.record_online_payment(
            lot=lot,
            amount_cents=locked.base_cents,
            received_on=_succeeded_on(locked, charge),
            payment_intent_id=pi["id"],
            apply_to=locked.charge_ids,
            account_id=_payer_account(locked),
            actor=SYSTEM,
        )
        payment = StripePayment.objects.create(
            checkout=locked,
            lot=lot,
            entry=entry,
            payment_intent_id=pi["id"],
            charge_id=charge["id"],
            balance_transaction_id=str(bt_id or "")[:255],
            method=locked.method,
            funding=funding,
            base_cents=locked.base_cents,
            surcharge_cents=locked.surcharge_cents,
            fee_cents=fee if isinstance(fee, int) else None,
            livemode=locked.livemode,
        )
        PendingCheckout.objects.filter(pk=locked.pk).update(
            state=CheckoutState.PAID, state_changed_at=timezone.now()
        )
        checkout.state = CheckoutState.PAID
        record_event(
            "payments.recorded",
            actor=None,
            target=locked,
            metadata={
                "lot_id": lot.pk,
                "checkout_id": locked.pk,
                "amount_cents": locked.base_cents,
                "surcharge_cents": locked.surcharge_cents,
                "method": locked.method,
            },
        )
        _safety_net(payment, lot)
        _former_owner_check(payment, lot)
        from payments.receipts import email_receipt

        transaction.on_commit(lambda: email_receipt(payment))
    return payment


def _former_owner_check(payment: StripePayment, lot) -> None:
    """The home was sold while the payment was on its way: it stays on the
    payer's account (now dormant, so it pays their charges or is credit
    owed to them), and the board is told (SEC-001)."""
    from ledger.accounts import current_account_id

    account_id = payment.entry.account_id
    if account_id is None or account_id == current_account_id(lot.pk):
        return
    _alert(
        AlertKind.FORMER_OWNER,
        f"former-{payment.payment_intent_id}",
        lot_id=lot.pk,
        amount=payment.base_cents,
        ref=payment.payment_intent_id,
        detail=f"Online payment of {format_cents(payment.base_cents)} for {lot.label} came "
        "from the former owners after the sale; it is on their account. Refund any credit "
        "left to them.",
    )


def _safety_net(payment: StripePayment, lot) -> None:
    """A surcharge may only be paid with a credit card. The portal cannot
    refund (its Stripe key has no refund rights): it asks the board to refund
    the surcharge, and the poller closes the item when the refund appears."""
    if payment.method == Method.CREDIT and payment.surcharge_cents and payment.funding != "credit":
        _alert(
            AlertKind.SURCHARGE_REFUND,
            payment.payment_intent_id,
            lot_id=lot.pk,
            amount=payment.surcharge_cents,
            ref=payment.payment_intent_id,
            detail=f"Refund {format_cents(payment.surcharge_cents)} surcharge for {lot.label} "
            f"({payment.funding} card) in the Stripe dashboard",
        )
        record_event(
            "payments.surcharge_refund_due",
            actor=None,
            target=payment.checkout,
            metadata={"checkout_id": payment.checkout_id, "amount_cents": payment.surcharge_cents},
        )
    elif payment.method in (Method.BANK, Method.DEBIT) and payment.funding == "credit":
        # The HOA absorbs the cost; counted, nothing about the card is logged.
        logger.info("payments.credit_card_on_no_fee_session", extra={"count": 1})
