"""A bank account saved for one-time payments (D-SAVED-BANK; owner,
2026-12-04: "Pay from saved bank").

Why. Every one-time bank payment on Stripe's page verifies the bank again
(Financial Connections), and Stripe charges for each verification. Stripe's
hosted Checkout offers saved cards again but not saved bank accounts, so a
bank is saved once and later payments are debited from the portal, the way
automatic payments already are (``autopay._submit``): no Stripe page, no new
verification.

Saving. Only when the payer ticks "Save this bank for future payments" on
the one-time payment by bank, before going to Stripe: that session is made
for the account's Stripe Customer (``autopay._customer``, one per account
and mode) with ``setup_future_usage=off_session``, so Stripe's page shows
its standing debit authorization and makes a multi-use mandate. The bank is
kept only after that payment is recorded as paid (a bank whose first debit
fails is never saved), and only once the PaymentMethod and its mandate are
read back from Stripe and match: the account's customer, type
``us_bank_account``, the mode, and an active multi-use mandate for that
PaymentMethod. Only Stripe ids, the bank name and the last four digits are
kept, on append-only ``SavedBankEvent`` rows; never an account or routing
number.

Paying. "Pay $X from <bank> ••1234" is offered on the one-time payment to
the person who saved it, while they may pay for the home, on the account it
was saved on (so never another account and never a buyer after a sale). The
amount is the same quote as Pay online (``checkout.quote``); a confirm step
shows the debit authorization. The debit is a ``PendingCheckout`` (method
bank, ``saved_bank`` set) and an off-session PaymentIntent with the saved
PaymentMethod and mandate, sent with an idempotency key bound to that row;
it is read back and recorded by the same verification code as Pay online
(``checkout._from_payment_intent``), and stays "processing" until Stripe
says it settled (asked every 15 minutes, ``sync.poll_processing``).

Failures. A debit that fails (insufficient funds, account closed, mandate
revoked...) or a payment from it that is later returned makes the saved
bank unusable at once ("unusable" row, detached at Stripe), the payer is
told (the bank payment emails, ``bank_status``), and nothing is retried.

Ending. Remove (any payer of the account), a newer save, and a sale or
ended ownership (``ownership_changed``) end it and detach it from the
Stripe Customer, as automatic payments do. Audited by ids only.
"""

from __future__ import annotations

import datetime
import secrets

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.scoping import internal, system_access
from payments import checkout as flow
from payments import stripe_api
from payments.models import (
    CheckoutState,
    Method,
    PendingCheckout,
    SavedBankEvent,
    SavedBankKind,
)
from payments.providers import config

DEBIT_DAYS = 30  # a saved-bank debit is asked about for this long, like autopay's
REPOST_HOURS = 20  # Stripe keeps idempotency keys at least 24 hours
TYPE = "us_bank_account"


class SavedBankError(ValueError):
    pass


def _refuse_if_locked(user) -> None:
    """D58: no payment-method changes for a while after an account recovery
    (as automatic payments)."""
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(user, "payment method changes", SavedBankError)


def _id_of(value) -> str:
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) else ""


def _clean(value, length: int) -> str:
    text = value if isinstance(value, str) else ""
    return "".join(ch for ch in text if ch.isprintable())[:length]


# --- State ---------------------------------------------------------------------------------


@internal("saved bank state")
def latest(account_id) -> SavedBankEvent | None:
    if not account_id:
        return None
    return (
        SavedBankEvent.objects.filter(account_id=account_id).order_by("-created_at", "-id").first()
    )


def current(account_id) -> SavedBankEvent | None:
    """The account's saved bank in use, or None."""
    event = latest(account_id)
    return event if event is not None and event.kind == SavedBankKind.SAVED else None


def label(event: SavedBankEvent) -> str:
    name = event.bank_name or "Bank account"
    return f"{name} ••{event.last4}" if event.last4 else name


def _usable_by(event: SavedBankEvent | None, user, lot) -> bool:
    """The saved bank may be debited by this person now: they saved it, they
    may still pay for this home, and it is in this server's Stripe mode."""
    return (
        event is not None
        and event.user_id == getattr(user, "pk", None)
        and lot.pk in flow.payable_lot_ids(user)
        and event.lot_id == lot.pk
        and event.livemode == config().livemode
    )


def for_payer(user, lot) -> dict | None:
    """What the one-time payment shows a payer about the account's saved
    bank (None when online payments are off or they may not pay here)."""
    from payments import autopay
    from payments import services as fees

    if lot.pk not in flow.payable_lot_ids(user) or not fees.online_payments_enabled():
        return None
    account = autopay._current_account(lot.pk)
    if account is None:
        return None
    from accounts.recovery import lock_message, locked_until

    event = latest(account.pk)
    out = {"saved": None, "label": "", "usable": False, "mine": False, "failed": None}
    # D58: while a recovery lock lasts the (pre-ticked) "save" box is not
    # offered, so a bank payment never fails on it (0.76.1 review R-1).
    until = locked_until(user)
    out["save_locked"] = lock_message(until) if until is not None else ""
    # A sale already recorded for a later day: a bank saved now would be let go
    # when its payment clears, so saving is not offered (catch-up #462 SIR-958).
    may_save = until is None and account.closed_on is None
    if event is None:
        out["can_save"] = may_save
        return out
    out["can_save"] = event.kind != SavedBankKind.SAVED and may_save
    if event.kind == SavedBankKind.SAVED:
        out.update(
            saved=event,
            label=label(event),
            mine=event.user_id == user.pk,
            usable=_usable_by(event, user, lot),
        )
    elif event.kind == SavedBankKind.UNUSABLE:
        out["failed"] = {"label": label(event), "on": event.created_at}
    return out


# --- Saving on a one-time payment ---------------------------------------------------------


def customer_for(account, livemode: bool) -> str:
    """The account's Stripe Customer (the one automatic payments use)."""
    from payments import autopay

    try:
        return autopay._customer(account, livemode)
    except (stripe_api.StripeError, autopay.AutopayError) as exc:
        raise flow.PaymentError(
            "The bank account could not be set up right now. Try again later, or pay by card."
        ) from exc


def _not_saved(checkout: PendingCheckout, code: str) -> None:
    record_event(
        "payments.saved_bank_not_saved",
        actor=None,
        target=checkout,
        metadata={"lot_id": checkout.lot_id, "checkout_id": checkout.pk, "code": code},
    )


def _details(checkout: PendingCheckout, pi: dict, charge: dict) -> dict:
    """The PaymentMethod and mandate the payment saved, as Stripe describes
    them, checked against what this checkout asked for. Raises Mismatch."""
    if _id_of(pi.get("customer")) != checkout.customer_id or not checkout.customer_id:
        raise flow.Mismatch("customer")
    pm_id = _id_of(pi.get("payment_method"))
    if not pm_id.startswith("pm_"):
        raise flow.Mismatch("payment_method")
    pm = stripe_api.retrieve_payment_method(pm_id)
    if pm.get("id") != pm_id:
        raise flow.Mismatch("payment_method")
    if pm.get("type") != TYPE:
        raise flow.Mismatch("payment_method_type")
    if _id_of(pm.get("customer")) != checkout.customer_id:
        raise flow.Mismatch("payment_method_customer")
    if bool(pm.get("livemode")) != checkout.livemode:
        raise flow.Mismatch("livemode")
    details = flow._obj(charge.get("payment_method_details"))
    bank_details = flow._obj(details.get(TYPE))
    mandate_id = _id_of(bank_details.get("mandate"))
    if not mandate_id.startswith("mandate_"):
        raise flow.Mismatch("mandate")
    mandate = stripe_api.retrieve_mandate(mandate_id)
    if (
        mandate.get("id") != mandate_id
        or _id_of(mandate.get("payment_method")) != pm_id
        or mandate.get("type") != "multi_use"
        or mandate.get("status") != "active"
        or bool(mandate.get("livemode")) != checkout.livemode
    ):
        raise flow.Mismatch("mandate")
    inner = flow._obj(pm.get(TYPE))
    last4 = inner.get("last4") if isinstance(inner.get("last4"), str) else ""
    return {
        "payment_method_id": pm_id[:255],
        "bank_name": _clean(inner.get("bank_name"), 80),
        "last4": last4 if len(last4) == 4 and last4.isdigit() else "",
        "mandate_id": mandate_id[:255],
    }


@internal("saved bank save")
def save_from_payment(checkout: PendingCheckout, pi: dict, charge: dict) -> SavedBankEvent | None:
    """After a one-time bank payment with "save" ticked is recorded as paid:
    keep the bank, once Stripe's PaymentMethod and mandate match. Anything
    else keeps nothing and is audited by code."""
    if not checkout.save_bank or checkout.method != Method.BANK or checkout.saved_bank_id:
        return None
    if SavedBankEvent.objects.filter(checkout=checkout, kind=SavedBankKind.SAVED).exists():
        return None
    try:
        details = _details(checkout, pi, charge)
    except flow.Mismatch as exc:
        _not_saved(checkout, exc.code)
        discard_unkept(checkout, pi)
        return None
    except stripe_api.StripeError as exc:
        _not_saved(checkout, exc.code or f"http_{exc.status}")
        discard_unkept(checkout, pi)
        return None
    return _keep(checkout, details)


def discard_unkept(checkout: PendingCheckout, pi: dict) -> None:
    """Security review SB-4: a bank Stripe attached to the account's customer
    for a "save" payment that the portal did not keep (no match, an error,
    or its first payment failed) is detached, so no mandate is left at Stripe
    that nothing here tracks. Only for this checkout's own customer, and
    never the account's current saved bank or auto-pay method."""
    if not checkout.save_bank or not checkout.customer_id or checkout.account_id is None:
        return
    pm_id = _id_of(pi.get("payment_method"))
    if not pm_id.startswith("pm_") or _id_of(pi.get("customer")) != checkout.customer_id:
        return
    kept = current(checkout.account_id)
    if kept is not None and kept.payment_method_id == pm_id:
        return
    account_id = checkout.account_id
    transaction.on_commit(lambda: _detach(pm_id, account_id=account_id))


def _keep(checkout: PendingCheckout, details: dict) -> SavedBankEvent | None:
    from community.models import Account

    pm_id = details["payment_method_id"]
    with transaction.atomic():
        account = Account.objects.select_for_update().filter(pk=checkout.account_id).first()
        if account is None or not account.is_active:
            # Sold while the payment was on its way: nothing carries over.
            _not_saved(checkout, "account_closed")
            transaction.on_commit(lambda: _detach(pm_id, account_id=checkout.account_id))
            return None
        if checkout.lot_id not in flow.payable_lot_ids(checkout.user):
            _not_saved(checkout, "payer_left")
            transaction.on_commit(lambda: _detach(pm_id, account_id=account.pk))
            return None
        before = current(account.pk)
        if before is not None and before.payment_method_id == pm_id:
            return before
        if before is not None:
            _end(before, kind=SavedBankKind.REMOVED, code="replaced", user=checkout.user)
        event = SavedBankEvent.objects.create(
            lot_id=checkout.lot_id,
            account=account,
            kind=SavedBankKind.SAVED,
            checkout=checkout,
            person_id=checkout.person_id,
            user_id=checkout.user_id,
            customer_id=checkout.customer_id,
            livemode=checkout.livemode,
            **details,
        )
        record_event(
            "payments.saved_bank_saved",
            actor=checkout.user,
            target=checkout,
            metadata={
                "lot_id": checkout.lot_id,
                "account_id": account.pk,
                "checkout_id": checkout.pk,
                "saved_bank_id": event.pk,
                "replaced": before is not None,
            },
        )
        # D164: owners who sign in with codes by phone hear of it.
        from accounts.services import notify_contact_change

        user = checkout.user
        transaction.on_commit(lambda: notify_contact_change(user, "payment"), robust=True)
        # Owner, 2026-12-05: the payer is told the bank is saved (it is kept
        # only once its first payment clears, days after Stripe's page).
        replaced = before is not None
        transaction.on_commit(lambda: email_saved(event, replaced=replaced), robust=True)
    return event


def save_status(checkout: PendingCheckout) -> tuple[str, str]:
    """What the Payment status page says about "Save this bank" (owner,
    2026-12-05), with the saved bank's label: "" (not asked), "saved",
    "was_saved" (removed since), "pending" (kept once the payment clears)
    or "not_saved". The caller has
    already checked the checkout is the signed-in payer's own."""
    if not checkout.save_bank:
        return "", ""
    with system_access("payment status: saved bank of the payer's own checkout"):
        event = SavedBankEvent.objects.filter(checkout=checkout, kind=SavedBankKind.SAVED).first()
        now = current(checkout.account_id) if checkout.account_id else None
    if event is not None:
        # Removed or unusable since: it was saved, it is no longer (review R-3).
        return ("saved" if now is not None and now.pk == event.pk else "was_saved"), label(event)
    if checkout.state in (CheckoutState.OPEN, CheckoutState.PROCESSING):
        return "pending", ""
    if (
        checkout.state == CheckoutState.PAID
        and now is not None
        and now.user_id == checkout.user_id
        and now.created_at >= checkout.created_at
    ):
        # Two "save" payments on their way at once with the same bank: the
        # first kept it, the second found it already saved (review R-2).
        return "saved", label(now)
    return "not_saved", ""


def email_saved(event: SavedBankEvent, *, replaced: bool) -> None:
    """An account email to the person who saved the bank, sent like the
    receipt (no notices consent; no personal data logged)."""
    from django.conf import settings
    from django.urls import reverse

    from comms.notify import send_now
    from core.site_name import short_name

    user = event.user
    if user is None or not user.is_active or not user.email:
        return
    body = [
        f"Your bank account {label(event)} is saved for future one-time payments "
        f"for {event.lot.label}.",
    ]
    if replaced:
        body.append("It replaces the bank account saved before, which can no longer be used.")
    body += [
        "",
        "Only you can pay from it. Each payment still asks you to confirm.",
        "",
        "You do not need to do anything. To remove it, open My account and choose Remove "
        "next to the saved bank.",
        "",
        settings.PORTAL_BASE_URL + reverse("my_account"),
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    send_now(
        [user.email],
        subject=f"[{short_name()}] Bank account saved for future payments"[:200],
        body="\n".join(body),
    )


# --- Ending: Remove, a newer save, a sale, a failed debit ---------------------------------


def _detach(pm_id: str, *, account_id=None) -> None:
    """Remove the PaymentMethod from the Stripe Customer, as automatic
    payments do (``autopay._detach``), unless the account's automatic
    payments use that same method."""
    from payments import autopay

    if account_id:
        st = autopay.state(account_id)
        if st.status != autopay.OFF and st.method and st.method.payment_method_id == pm_id:
            return
    autopay._detach(pm_id)


@internal("saved bank end")
def _end(
    event: SavedBankEvent, *, kind: str, code: str, user=None, checkout=None, request=None
) -> SavedBankEvent:
    person_id = None
    if user is not None:
        from community.models import Person

        person_id = Person.objects.filter(user=user).values_list("pk", flat=True).first()
    ended = SavedBankEvent.objects.create(
        lot_id=event.lot_id,
        account_id=event.account_id,
        kind=kind,
        checkout=checkout,
        person_id=person_id,
        user=user,
        customer_id=event.customer_id,
        payment_method_id=event.payment_method_id,
        bank_name=event.bank_name,
        last4=event.last4,
        mandate_id=event.mandate_id,
        livemode=event.livemode,
        code=code[:60],
    )
    record_event(
        "payments.saved_bank_unusable"
        if kind == SavedBankKind.UNUSABLE
        else "payments.saved_bank_removed",
        actor=user,
        request=request,
        target=ended,
        metadata={
            "lot_id": event.lot_id,
            "account_id": event.account_id,
            "saved_bank_id": event.pk,
            "code": code[:60],
        },
    )
    pm_id, account_id = event.payment_method_id, event.account_id
    transaction.on_commit(lambda: _detach(pm_id, account_id=account_id))
    return ended


def remove(user, lot, *, request=None) -> None:
    """A payer of the account removes its saved bank (any time; audited)."""
    from community.services import _refuse_read_only
    from payments import autopay

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    _refuse_if_locked(user)
    account = autopay._current_account(lot.pk)
    with transaction.atomic(), system_access("saved bank remove"):
        if account is not None:
            autopay._lock_account(account)
        event = current(account.pk) if account is not None else None
        if event is None:
            raise SavedBankError("There is no saved bank account for this home.")
        _end(event, kind=SavedBankKind.REMOVED, code="owner", user=user, request=request)


@internal("saved bank ownership ended")
def ownership_changed(lot_id: int) -> int:
    """A sale or ended ownership: every closed account's saved bank ends and
    is detached at Stripe, on the day of the sale. Accounts are per ownership period, so a buyer
    never sees or uses the seller's."""
    from community.models import Account

    count = 0
    for account in Account.objects.filter(lot_id=lot_id, closed_on__lte=timezone.localdate()):
        with transaction.atomic():
            event = current(account.pk)
            if event is not None:
                _end(event, kind=SavedBankKind.REMOVED, code="ownership_ended")
                count += 1
    return count


@internal("saved bank debit failed")
def debit_failed(checkout: PendingCheckout, code: str) -> SavedBankEvent | None:
    """A debit from the saved bank failed, or a payment that used or saved
    it was returned: the saved bank cannot be used again (never retried)."""
    from community.models import Account

    with transaction.atomic():
        # The lock ``_keep`` takes: a bank saved meanwhile is never the one ended.
        Account.objects.select_for_update().filter(pk=checkout.account_id).first()
        event = current(checkout.account_id)
        if event is None:
            return None
        if checkout.saved_bank_id != event.pk and event.checkout_id != checkout.pk:
            return None  # another bank, saved since
        return _end(event, kind=SavedBankKind.UNUSABLE, code=code or "failed", checkout=checkout)


# --- Paying from the saved bank -----------------------------------------------------------


def authorization_text(event: SavedBankEvent, total_cents: int, lot_label: str) -> str:
    from core.site_name import short_name

    return (
        f"I authorize {short_name()} to debit {format_cents(total_cents)} once from my "
        f"{label(event)} account for {lot_label}, under the bank debit authorization I "
        "agreed to on the payment page when I saved it. Bank payments take a few business "
        "days to clear. I can remove the saved bank on My account at any time."
    )


def prepare(user, lot, *, charge_ids=None, amount_cents=None):
    """What the confirm step shows: (saved bank, quote). Refuses as start()
    would, so the confirm page never offers what cannot be paid."""
    from payments import autopay

    flow.require_can_pay(user, lot)
    cfg = config()
    if not cfg.available:
        raise flow.PaymentError("Online payments are not available right now.")
    q = flow.quote(user, lot, charge_ids=charge_ids, amount_cents=amount_cents)
    account = autopay._current_account(lot.pk)
    event = current(account.pk) if account is not None else None
    if not _usable_by(event, user, lot):
        raise SavedBankError("There is no saved bank account you can pay from for this home.")
    return event, q


def start(user, lot, *, charge_ids=None, amount_cents=None, request=None) -> PendingCheckout:
    """Debit the saved bank for the same amount Pay online would take.
    Returns the checkout (its state: processing, paid or failed)."""
    from community.services import _refuse_read_only
    from core import setup_mode
    from payments import autopay

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    _refuse_if_locked(user)
    cfg = config()
    if not cfg.available:
        raise flow.PaymentError("Online payments are not available right now.")
    try:
        # Initial setup mode (D112): no real money moves (as Pay online).
        setup_mode.refuse_real_money("one_time_checkout", livemode=cfg.livemode)
    except setup_mode.SetupModeError as exc:
        raise flow.PaymentError(str(exc)) from exc
    q = flow.quote(user, lot, charge_ids=charge_ids, amount_cents=amount_cents)
    flow.refuse_if_too_many(
        PendingCheckout.objects.unscoped("rate limit").filter(user=user),
        flow.MAX_STARTS_PER_HOUR,
        failed=CheckoutState.FAILED,
        error=flow.PaymentError,
    )
    person, account = flow._person_and_account(user, lot)
    if account is None:
        raise SavedBankError("There is no saved bank account you can pay from for this home.")
    with transaction.atomic(), system_access("saved bank debit"):
        autopay._lock_account(account)
        event = current(account.pk)
        if not _usable_by(event, user, lot) or event.account_id != account.pk:
            raise SavedBankError("There is no saved bank account you can pay from for this home.")
        # Security review SB-1: pressing Pay twice (or Back and again) must
        # not debit the bank twice. A debit from the saved bank for the same
        # charges (or the same typed amount) still on its way is refused.
        on_its_way = PendingCheckout.objects.filter(
            account=account,
            saved_bank__isnull=False,
            state__in=[CheckoutState.OPEN, CheckoutState.PROCESSING],
        )
        on_its_way = (
            on_its_way.filter(charge_ids=q.charge_ids)
            if q.charge_ids
            else on_its_way.filter(charge_ids=[], base_cents=q.base_cents)
        )
        if on_its_way.exists():
            raise SavedBankError(
                "A payment from your saved bank for this is already on its way. It shows on "
                "your account once the bank sends it."
            )
        checkout = PendingCheckout.objects.create(
            nonce=secrets.token_hex(32),
            lot=lot,
            account=account,
            person=person,
            user=user,
            method=Method.BANK,
            charge_ids=q.charge_ids,
            base_cents=q.base_cents,
            surcharge_cents=0,
            surcharge_bp=0,
            total_cents=q.base_cents,
            livemode=cfg.livemode,
            customer_id=event.customer_id,
            saved_bank=event,
            expires_at=timezone.now() + datetime.timedelta(days=DEBIT_DAYS),
        )
    record_event(
        "payments.saved_bank_debit_started",
        actor=user,
        request=request,
        target=checkout,
        metadata={
            "lot_id": lot.pk,
            "checkout_id": checkout.pk,
            "saved_bank_id": event.pk,
            "amount_cents": checkout.total_cents,
        },
    )
    submit(checkout)
    checkout.refresh_from_db()
    return checkout


def idempotency_key(checkout: PendingCheckout) -> str:
    return f"saved-bank-{checkout.pk}-{checkout.nonce[:24]}"


def intent_params(checkout: PendingCheckout, event: SavedBankEvent) -> dict:
    metadata = flow._metadata(checkout)
    metadata["saved_bank"] = str(event.pk)
    params: dict = {
        "amount": checkout.total_cents,
        "currency": "usd",
        "customer": event.customer_id,
        "payment_method": event.payment_method_id,
        "payment_method_types": [TYPE],
        "off_session": True,
        "confirm": True,
        "metadata": metadata,
        # Fixed for the checkout (security review SB-5): a resend with the
        # same idempotency key must send the same parameters.
        "description": f"HOA payment #{checkout.pk} (saved bank)",
    }
    if event.mandate_id:
        params["mandate"] = event.mandate_id
    return params


@internal("saved bank submit")
def submit(checkout: PendingCheckout) -> None:
    """Send the PaymentIntent (the same idempotency key on every resend),
    then read it back from Stripe and act on what it says."""
    from payments import autopay

    event = checkout.saved_bank
    if event is None:
        return
    try:
        created = stripe_api.create_payment_intent(
            intent_params(checkout, event), idempotency_key=idempotency_key(checkout)
        )
    except stripe_api.StripeError as exc:
        if exc.status == 0 or exc.status >= 500 or exc.status == 429:
            return  # no answer: sent again on the next poll (same key)
        if exc.object_id and autopay._bind(checkout, exc.object_id):
            _read_back(checkout, fallback=exc.decline_code or exc.code)
            return
        if exc.status in (401, 403, 409) or exc.code == "idempotency_error":
            # Security review SB-5: the key's rights or Stripe's own state,
            # not the payer's bank. The debit may exist at Stripe: the board
            # checks; the bank stays saved and the payer is not told it failed.
            _unreachable(
                checkout,
                f"Stripe refused saved-bank payment #{checkout.pk} "
                f"({exc.code or 'http_' + str(exc.status)}).",
            )
            return
        _failed(checkout, exc.decline_code or exc.code or f"http_{exc.status}")
        return
    pi_id = _id_of(created)
    if not pi_id.startswith("pi_") or not autopay._bind(checkout, pi_id):
        flow._mismatch(checkout, "payment_intent_id")
        return
    _read_back(checkout)


def _read_back(checkout: PendingCheckout, *, fallback: str = "") -> None:
    PendingCheckout.objects.unscoped("saved bank check").filter(pk=checkout.pk).update(
        last_checked_at=timezone.now()
    )
    try:
        pi = stripe_api.retrieve_payment_intent(checkout.payment_intent_id)
    except stripe_api.StripeError:
        return  # asked again on the next poll
    handle(checkout, pi, fallback=fallback)


@internal("saved bank outcome")
def handle(checkout: PendingCheckout, pi: dict, *, fallback: str = "") -> str:
    """Act on the PaymentIntent Stripe reports for a saved-bank debit: it
    must be this checkout's, for this amount, from the saved bank's
    PaymentMethod and customer, in this mode; then the same recording as Pay
    online."""
    checkout = PendingCheckout.objects.select_related("saved_bank").get(pk=checkout.pk)
    if checkout.state in (CheckoutState.PAID, CheckoutState.MISMATCH, CheckoutState.FAILED):
        return checkout.state
    event = checkout.saved_bank
    meta = flow._obj(pi.get("metadata"))
    if (
        pi.get("id") != checkout.payment_intent_id
        or meta.get("pending_checkout") != str(checkout.pk)
        or meta.get("nonce") != checkout.nonce
        or bool(pi.get("livemode")) != checkout.livemode
        or pi.get("amount") != checkout.total_cents
        or pi.get("currency") != "usd"
        or event is None
        or _id_of(pi.get("payment_method")) != event.payment_method_id
        or _id_of(pi.get("customer")) != event.customer_id
    ):
        flow._mismatch(checkout, "saved_bank_intent")
        return CheckoutState.MISMATCH
    status = pi.get("status")
    if status in ("succeeded", "processing", "requires_payment_method", "canceled"):
        # The one path Pay online uses: records a success, keeps a bank
        # payment processing, marks a failure once and emails the payer
        # (and, for a saved bank, makes it unusable: _from_payment_intent).
        return flow._from_payment_intent(checkout, pi)
    if status in ("requires_action", "requires_confirmation"):
        error = flow._obj(pi.get("last_payment_error"))
        _failed(checkout, str(error.get("code") or fallback or status))
        return CheckoutState.FAILED
    return checkout.state


@internal("saved bank failed")
def _failed(checkout: PendingCheckout, code: str) -> None:
    """A debit Stripe refused at once: failed once, audited, the saved bank
    made unusable and the payer emailed (as a failed bank payment)."""
    first = (
        PendingCheckout.objects.unscoped("checkout state")
        .filter(pk=checkout.pk)
        .exclude(state__in=[CheckoutState.FAILED, CheckoutState.PAID])
        .update(state=CheckoutState.FAILED, state_changed_at=timezone.now())
    )
    checkout.state = CheckoutState.FAILED
    if not first:
        return
    record_event(
        "payments.failed",
        actor=None,
        target=checkout,
        metadata={"checkout_id": checkout.pk, "code": (code or "failed")[:60]},
    )
    debit_failed(checkout, code)
    from payments.bank_status import email_failed

    email_failed(checkout)


@internal("saved bank poll")
def poll(now=None) -> int:
    """Every 15 minutes (with the open checkouts): saved-bank debits Stripe
    has not answered yet are sent again with the same key while Stripe still
    keeps it; after that the board is told and it is no longer asked about.
    (Those processing are asked about by ``sync.poll_processing``.)"""
    if not config().available:
        return 0
    now = now or timezone.now()
    count = 0
    for checkout in PendingCheckout.objects.filter(
        state=CheckoutState.OPEN, saved_bank__isnull=False
    ).select_related("saved_bank", "lot"):
        count += 1
        if checkout.payment_intent_id:
            _read_back(checkout)
            continue
        # Security review SB-3: removed, made unusable or the home sold since:
        # never sent again. The first send may have reached Stripe, so the
        # board checks, as after 20 hours.
        recent = checkout.created_at >= now - datetime.timedelta(hours=REPOST_HOURS)
        if recent and _still_current(checkout):
            submit(checkout)
            continue
        _unreachable(checkout, f"Stripe did not answer about saved-bank payment #{checkout.pk}.")
    return count


def _still_current(checkout: PendingCheckout) -> bool:
    """The checkout's saved bank is still the account's current one and the
    account is still open (security review SB-3)."""
    from community.models import Account

    account = Account.objects.filter(pk=checkout.account_id).first()
    open_account = account is not None and account.is_active
    kept = current(checkout.account_id) if checkout.account_id else None
    return open_account and kept is not None and kept.pk == checkout.saved_bank_id


def _unreachable(checkout: PendingCheckout, words: str) -> None:
    """Not sent again and no longer asked about; the board checks Stripe."""
    flow._alert(
        flow.AlertKind.MISMATCH,
        f"unanswered-{checkout.pk}",
        lot_id=checkout.lot_id,
        amount=checkout.total_cents,
        detail=f"{words} Check the Stripe dashboard for a payment from the account's "
        "customer before the payer pays again.",
    )
    flow._set_state(checkout, CheckoutState.UNREACHABLE)
    record_event(
        "payments.unreachable",
        actor=None,
        target=checkout,
        metadata={"lot_id": checkout.lot_id, "checkout_id": checkout.pk},
    )


def check(checkout: PendingCheckout) -> str:
    """``checkout.check`` for a saved-bank debit (it has no Stripe session)."""
    if checkout.state in (CheckoutState.PAID, CheckoutState.MISMATCH, CheckoutState.FAILED):
        return checkout.state
    if not checkout.payment_intent_id:
        return checkout.state
    _read_back(checkout)
    checkout.refresh_from_db()
    return checkout.state
