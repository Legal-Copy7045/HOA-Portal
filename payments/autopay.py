"""Automatic payment of the monthly assessment through Stripe (decision
D46; builds on D32-payments).

Enrolment. A payer (an owner on the deed or a household member, after a
fresh password or passkey check) chooses a bank account (no fee) or a card
(credit cards carry the configured surcharge, debit cards none). The portal
starts a Stripe Checkout Session in *setup* mode for the account's Stripe
Customer: Stripe's hosted page collects the card or bank details and, for a
bank account, the ACH debit authorization (mandate). The portal never sees a
card or account number. As with payments, the return to the portal is only a
hint: the server reads the session and its SetupIntent from Stripe (pull,
never push: no webhook) and accepts them only when they match the
``AutopaySetup`` row this person started (ids, nonce, customer, mode,
payment method type). Only Stripe ids and the display details Stripe returns
(brand or bank name and the last four digits) are kept, on append-only
``AutopayEvent`` rows; the current state (on, paused, off) is derived from
them.

Charging. On the due day (rule ``dues.due_day``, site time; an hourly task,
so a server that was down catches up within a week) each account with
automatic payments on is charged the open amount of *that month's assessment
charge only*: not late fees, other charges or older months, which the owner
chose nothing about (they pay those by hand). Credit already on the account
is used first; when it covers the assessment, nothing is charged. A card
charge adds the credit card surcharge exactly as Pay online does (credit
cards only, ``payments.services.surcharge``). Each charge is a
``PendingCheckout`` (method bank, credit or debit) plus an append-only
``AutopayAttempt``, unique per account, month and try, sent with an
idempotency key of the same three, so re-runs never charge twice. The
payment is recorded only when Stripe says the PaymentIntent succeeded, by the
same verification and recording code as Pay online (``checkout.
_from_payment_intent``); a bank payment stays "processing" and is asked
about until it settles.

A month posted to the account after its week (the board posted it late) is
charged too, but the payers are told first (D-AUTOPAY-LATE): an email names
the amount and a day ``NOTICE_DAYS`` ahead, and nothing is charged unless
that email went out.

Once a year (D47). A payer may choose the annual schedule instead: on the
due day of the month they choose, the next twelve monthly assessments are
charged in one payment, less any credit already on the account. Nothing is
charged monthly then. The payment is recorded like any other (applied to
that month's assessment when it is already posted); the rest is credit that
open-item allocation applies to each month's assessment as it posts, exactly
as a prepayment (D30). One annual charge per account and year (period
"YYYY", idempotency key ``autopay-<account>-annual-<year>-<try>``).

Review (D47, replacing D46's percent ceiling). Any automatic charge whose
total (surcharge included) is above rule ``payments.autopay_review_cents``
is not charged: an ``AutopayReview`` waits for a board member who does not
pay for that home (``payments.autopay_review``). Approved, it is charged on
the next run; declined or not decided within 14 days, nothing is charged
and the payers are told.

Failures. A decline, a payment needing the cardholder's authentication or a
failed bank debit is recorded (append-only), emailed to the payers and shown
as a to-do. A soft decline (such as insufficient funds) is retried once,
three days later; a hard decline, a returned bank payment or a second
failure pauses automatic payments for the account until a payer sets up a
payment method again.
"""

from __future__ import annotations

import datetime
import logging
import secrets
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.scoping import internal, system_access
from core.site_name import short_name
from payments import checkout as flow
from payments import services as fees
from payments import stripe_api
from payments.models import (
    AlertKind,
    AutopayAttempt,
    AutopayEvent,
    AutopayEventKind,
    AutopayReview,
    AutopaySchedule,
    AutopaySetup,
    AutopayType,
    CheckoutState,
    Method,
    PaymentAlert,
    PendingCheckout,
    ReviewOutcome,
    SetupState,
    StripeCustomer,
)
from payments.providers import config

logger = logging.getLogger("payments")

SETUP_HOURS = 24
MAX_SETUPS_PER_HOUR = 5
RETRY_DAYS = 3
CHARGE_WINDOW_DAYS = 7  # a run missed on the due day still charges within a week
NOTICE_DAYS = 3  # a month posted late is charged this long after the payers are told
POSTED_LATE_DAYS = 30  # and only one posted this recently is asked for by itself
POSTED_LATE_ABOUT = "autopay_late"
LATE_TRIES = 7  # days the email about it is tried; 3 when a co-owner got each of them
LATE_TRIES_REACHED = 3
RECHECK_HOURS = 6  # a bank payment still processing is asked about this often
AMBIGUOUS_MINUTES = 10  # Stripe did not answer: ask again after this long
REPOST_HOURS = 20  # Stripe keeps idempotency keys at least 24 hours
REVIEW_RULE = "payments.autopay_review_cents"
REVIEW_APPROVAL_RULE = "autopay.review"  # its approval rule (D181, core.approval_rules)
MONTHLY, ANNUAL = AutopaySchedule.MONTHLY.value, AutopaySchedule.ANNUAL.value
ANNUAL_MONTHS = 12

# Declines worth one more try a few days later. Anything else (expired, lost
# or stolen card, closed or unauthorized bank account, a payment needing the
# cardholder's authentication) waits for the payer.
SOFT_DECLINES = frozenset(
    {
        "insufficient_funds",
        "generic_decline",
        "card_declined",
        "try_again_later",
        "processing_error",
        "issuer_not_available",
        "card_velocity_exceeded",
        "withdrawal_count_limit_exceeded",
        "approve_with_id",
        "reenter_transaction",
        "do_not_honor",
        "call_issuer",
        # Never reached the provider, and the payer has a new method since.
        "not_sent",
    }
)

ON, PAUSED, OFF = "on", "paused", "off"


# What the payer reads when the set-up cannot start (never the provider's name, owner 2026-12-15).
SETUP_FAILED = "Automatic payments could not be set up right now. Please try again later."


def _today() -> datetime.date:
    """Today, site time (one place, so tests can move the calendar)."""
    return timezone.localdate()


class AutopayError(ValueError):
    pass


def _refuse_if_locked(user) -> None:
    """D58: no automatic-payment changes for a while after a recovery."""
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(user, "automatic payments", AutopayError)


def autopay_enabled(request=None) -> bool:
    """The board switched on both features and Stripe is set up here."""
    from core import features

    return features.enabled("autopay", request) and fees.online_payments_enabled(request)


# --- State ---------------------------------------------------------------------------------


@dataclass
class State:
    status: str  # on, paused, off
    method: AutopayEvent | None = None  # the enrolled/replaced row in use
    since: datetime.datetime | None = None  # when this enrolment began
    last_failure: AutopayEvent | None = None  # a failure since the method was set
    earlier_failure: AutopayEvent | None = None  # one before it: tried again on the new method
    schedule: str = MONTHLY  # D47: monthly or annual
    annual_month: int | None = None  # annual: the month of the charge (1-12)
    schedule_since: datetime.datetime | None = None  # when this schedule took effect
    # Owner 2026-12-10: the payer included special assessment installments.
    installments: bool = False

    @property
    def pays_installments(self) -> bool:
        """Whether the monthly charge also pays special assessment
        installments: the payer included them and the schedule is monthly
        (yearly payments pay the {term}s only)."""
        return self.status != OFF and self.installments and self.schedule == MONTHLY

    @property
    def label(self) -> str:
        return method_label(self.method) if self.method else ""

    @property
    def schedule_text(self) -> str:
        return schedule_text(self.schedule, self.annual_month)


def month_name(month: int | None) -> str:
    return datetime.date(2000, month, 1).strftime("%B") if month else ""


def schedule_text(schedule: str, annual_month: int | None) -> str:
    """ "monthly" or "once a year in January"."""
    if schedule == ANNUAL:
        return f"once a year in {month_name(annual_month)}"
    return "monthly"


def _apply_schedule(current: State, event: AutopayEvent) -> None:
    """A row that sets the schedule (rows from before D47 carry none: monthly)."""
    if not event.schedule:
        return
    month = event.annual_month if event.schedule == ANNUAL else None
    if (event.schedule, month) != (current.schedule, current.annual_month):
        current.schedule, current.annual_month = event.schedule, month
        current.schedule_since = event.created_at


def method_label(event: AutopayEvent) -> str:
    """ "Visa ending 4242", "debit card ending 4242", "STRIPE TEST BANK
    account ending 6789"."""
    tail = f" ending {event.last4}" if event.last4 else ""
    if event.method_type == AutopayType.BANK:
        name = f"{event.bank_name} account" if event.bank_name else "bank account"
        return name + tail
    brand = (event.brand or "").replace("_", " ").title() or "Card"
    if brand.lower() in ("amex", "american express"):
        brand = "American Express"
    if event.funding in ("debit", "prepaid"):
        return f"{brand} {event.funding} card{tail}"
    return brand + tail


@internal("autopay state")
def state(account_id) -> State:
    """The account's automatic payments, from its events in order."""
    if account_id is None:
        return State(OFF)
    current = State(OFF)
    for event in AutopayEvent.objects.filter(account_id=account_id).order_by("created_at", "id"):
        if event.kind == AutopayEventKind.ENROLLED:
            current = State(ON, event, event.created_at, schedule_since=event.created_at)
            _apply_schedule(current, event)
            current.schedule_since = event.created_at
        elif event.kind == AutopayEventKind.REPLACED:
            previous = current
            current = State(
                ON,
                event,
                previous.since or event.created_at,
                schedule=previous.schedule if previous.status != OFF else MONTHLY,
                annual_month=previous.annual_month if previous.status != OFF else None,
                schedule_since=previous.schedule_since or event.created_at,
                # A new payment method is a new authorization: its text names
                # the monthly charge only, so installments are asked again
                # (0.92.0 review M1).
                installments=False,
                earlier_failure=previous.last_failure or previous.earlier_failure,
            )
            _apply_schedule(current, event)
        elif event.kind == AutopayEventKind.SCHEDULE and current.status != OFF:
            _apply_schedule(current, event)
        elif event.kind == AutopayEventKind.SPECIAL and current.status != OFF:
            current.installments = bool(event.installments)
        elif event.kind == AutopayEventKind.CANCELLED:
            current = State(OFF)
        elif event.kind == AutopayEventKind.PAUSED and current.status != OFF:
            current.status = PAUSED
        elif event.kind == AutopayEventKind.FAILED and current.status != OFF:
            current.last_failure = event
        if current.schedule == ANNUAL:
            # Once a year never pays installments; switching back to monthly
            # asks again (D207; 0.92.0 review L1).
            current.installments = False
    return current


def _current_account(lot_id):
    from community.models import Account
    from ledger.accounts import current_account_id

    # The account open today, never a future-dated sale's next one (catch-up #331, SIR-523).
    with system_access("autopay account"):
        return Account.objects.filter(pk=current_account_id(lot_id)).first()


def _surcharge_method(event: AutopayEvent) -> str:
    if event.method_type == AutopayType.BANK:
        return Method.BANK
    return Method.CREDIT if event.funding == "credit" else Method.DEBIT


# --- Enrolment -----------------------------------------------------------------------------


def _metadata(setup: AutopaySetup) -> dict:
    values = {
        "autopay_setup": str(setup.pk),
        "nonce": setup.nonce,
        "lot_id": str(setup.lot_id),
        "account_id": str(setup.account_id),
        "person_id": str(setup.person_id),
    }
    return {k: v for k, v in values.items() if v}


@internal("autopay customer")
def _customer(account, livemode: bool) -> str:
    """The account's Stripe Customer, created on first use. Only internal ids
    go to Stripe: Stripe's hosted page asks the payer for the email address
    it needs (for the bank debit authorization and its receipts)."""
    existing = StripeCustomer.objects.filter(account=account, livemode=livemode).first()
    if existing is not None:
        return existing.customer_id
    customer = stripe_api.create_customer(
        {"metadata": {"account_id": str(account.pk), "lot_id": str(account.lot_id)}},
        idempotency_key=f"customer-{account.pk}-{'live' if livemode else 'test'}",
    )
    customer_id = str(customer.get("id") or "")
    if not customer_id.startswith("cus_") or bool(customer.get("livemode")) != livemode:
        raise AutopayError(SETUP_FAILED)
    try:
        with transaction.atomic():
            StripeCustomer.objects.create(
                account=account, customer_id=customer_id[:255], livemode=livemode
            )
    except IntegrityError:
        return StripeCustomer.objects.get(account=account, livemode=livemode).customer_id
    return customer_id


def _monthly_cents(period: str = "") -> int:
    """The monthly assessment in effect for ``period`` ("YYYY-MM"; this
    month when blank), from the effective-dated schedule (D149)."""
    from ledger.services import dues_amount_for_period

    return dues_amount_for_period(period or _period(_today()))


def yearly_cents(first: str = "") -> int:
    """A year of dues as annual automatic payments name it: the next twelve
    months' assessments from ``first`` (this month when blank), each at the
    amount in effect for its month (before any credit). The one-time
    payment's limit uses the same figure (owner, 2026-11-29)."""
    first = first or _period(_today())
    return sum(_monthly_cents(p) for p in periods_between(first, _add(first, ANNUAL_MONTHS - 1)))


def _day_text(day: int) -> str:
    suffix = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def annual_first(annual_month: int | None) -> str:
    """The first period an annual charge in ``annual_month`` covers: this
    year's month when it has not passed, else next year's (this month when
    blank)."""
    if not annual_month:
        return ""
    today = _today()
    year = today.year if annual_month >= today.month else today.year + 1
    return f"{year:04d}-{annual_month:02d}"


def annual_cents(annual_month: int | None) -> int:
    """The yearly amount an annual charge in ``annual_month`` takes, as the
    authorization names it (PR 172 review: the set-up cards show this, not
    the year from this month)."""
    return yearly_cents(annual_first(annual_month))


def authorization_text(schedule: str, annual_month: int | None, method_type: str = "") -> str:
    """What the payer authorizes, in one or two sentences, for the set-up
    options, the schedule form and Stripe's page (D47): which schedule and
    the exact amount before credit, with the credit card surcharge in
    dollars (owner, 2026-11-29: never "about")."""
    from community.terms import term_text

    if schedule == ANNUAL:
        amount = annual_cents(annual_month)
        text = term_text(
            f"{format_cents(amount)} once a year in "
            f"{month_name(annual_month)} (on the {_day_text(_due_day())}), for the next "
            f"{ANNUAL_MONTHS} months' {{terms}}, less any credit on the account, plus what is "
            "left of an earlier month when the amount rose after it was paid ahead"
        )
    else:
        amount = _monthly_cents()
        text = term_text(
            f"{format_cents(amount)} each month on the {_day_text(_due_day())}, for "
            "that month's {term}, less any credit on the account"
        )
        # A change the board already scheduled is named with its month (D149).
        from ledger.services import dues_next_change

        change = dues_next_change()
        if change:
            text += f" ({format_cents(change['amount_cents'])} from {change['month']:%B %Y})"
    if method_type != AutopayType.BANK and fees.surcharge_applies():
        extra = fees.surcharge(amount, fees.CREDIT)
        text += (
            f"; credit cards add a surcharge of {fees.surcharge_words()} on the whole amount, "
            f"never more than our cost of accepting the card ({format_cents(extra)} on "
            f"{format_cents(amount)})"
        )
    return text + "."


def session_params(setup: AutopaySetup, lot_number: str) -> dict:
    """The setup-mode Checkout Session: Stripe's hosted page collects the
    payment method (and, for a bank account, the debit authorization). The
    schedule and the rough amount are named in the set-up's description and
    in the message Stripe shows by the button (D47)."""
    from community.terms import term_text

    base = settings.PORTAL_BASE_URL
    what = authorization_text(setup.schedule, setup.annual_month, setup.method_type)
    plan = (
        f"once a year in {month_name(setup.annual_month)}"
        if setup.schedule == ANNUAL
        else "monthly"
    )
    back = base + reverse("autopay_return", args=[setup.pk])
    params: dict = {
        "mode": "setup",
        "currency": "usd",
        "customer": setup.customer_id,
        "client_reference_id": setup.client_reference,
        "metadata": _metadata(setup),
        "setup_intent_data": {
            "metadata": _metadata(setup),
            "description": term_text(
                f"Automatic HOA {{term}} payments ({plan}), {lot_number}: {what}"
            )[:500],
        },
        "custom_text": {
            "submit": {
                "message": (
                    f"Automatic payments for {lot_number}, {plan}. {what} You can turn them "
                    "off any time on My account."
                )[:1200]
            }
        },
        "payment_method_types": [setup.method_type],
        "success_url": back + "?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": back + "?cancelled=1",
        "expires_at": int(setup.expires_at.timestamp()),
    }
    if setup.method_type == AutopayType.BANK:
        params["payment_method_options"] = {
            "us_bank_account": {
                "verification_method": "automatic",
                "financial_connections": {"permissions": ["payment_method"]},
            }
        }
    else:
        params["wallet_options"] = {"link": {"display": "never"}}
    return params


def clean_schedule(schedule: str, annual_month) -> tuple[str, int | None]:
    """The schedule and month from a form, or AutopayError."""
    schedule = schedule or MONTHLY
    if schedule not in AutopaySchedule.values:
        raise AutopayError("Choose monthly or once a year.")
    if schedule == MONTHLY:
        return MONTHLY, None
    try:
        month = int(annual_month)
    except (TypeError, ValueError):
        month = 0
    if not 1 <= month <= 12:
        raise AutopayError("Choose the month of the yearly payment.")
    return ANNUAL, month


def _refuse_yearly_before_sale(account, schedule: str) -> None:
    """Until a sale on record the seller pays month by month (#457 BUG-009)."""
    if schedule == ANNUAL and account.closed_on is not None:
        raise AutopayError(
            "A sale of this home is on record, so a yearly payment can't be set up. "
            "Choose monthly: it ends by itself on the day of the sale."
        )


def start_setup(
    user,
    lot,
    *,
    method_type: str,
    schedule: str = MONTHLY,
    annual_month=None,
    request=None,
) -> str:
    """Create the AutopaySetup and the Stripe session; returns the hosted
    page to send the payer to."""
    url, _setup_id = start_setup_with_id(
        user,
        lot,
        method_type=method_type,
        schedule=schedule,
        annual_month=annual_month,
        request=request,
    )
    return url


def start_setup_with_id(
    user,
    lot,
    *,
    method_type: str,
    schedule: str = MONTHLY,
    annual_month=None,
    request=None,
) -> tuple[str, int]:
    """``start_setup``, also giving the new set-up's id (the owner setup
    wizard binds its return to it; catch-up #298)."""
    from community.services import _refuse_read_only

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    _refuse_if_locked(user)
    if not autopay_enabled():
        raise AutopayError("Automatic payments are not available right now.")
    if method_type not in AutopayType.values:
        raise AutopayError("Choose a bank account or a card.")
    schedule, annual_month = clean_schedule(schedule, annual_month)
    flow.refuse_if_too_many(
        AutopaySetup.objects.unscoped("rate limit").filter(user=user),
        MAX_SETUPS_PER_HOUR,
        failed=SetupState.FAILED,
        error=AutopayError,
    )
    person, account = flow._person_and_account(user, lot)
    if account is None:
        raise AutopayError("This home has no account yet. Ask the board.")
    _refuse_yearly_before_sale(account, schedule)  # before any bank or card details
    cfg = config()
    try:
        customer_id = _customer(account, cfg.livemode)
    except stripe_api.StripeError as exc:
        raise AutopayError(SETUP_FAILED) from exc
    setup = AutopaySetup.objects.create(
        nonce=secrets.token_hex(32),
        lot=lot,
        account=account,
        person=person,
        user=user,
        method_type=method_type,
        schedule=schedule,
        annual_month=annual_month,
        customer_id=customer_id,
        livemode=cfg.livemode,
        expires_at=timezone.now()
        + datetime.timedelta(hours=SETUP_HOURS)
        - datetime.timedelta(minutes=5),
    )
    try:
        session = stripe_api.create_checkout_session(
            session_params(setup, lot.label),
            idempotency_key=f"autopay-setup-{setup.pk}-{setup.nonce[:24]}",
        )
    except stripe_api.StripeError as exc:
        _set_setup_state(setup, SetupState.FAILED)
        raise AutopayError(SETUP_FAILED) from exc
    url = str(session.get("url") or "")
    session_id = str(session.get("id") or "")
    if (
        not url.startswith("https://checkout.stripe.com/")
        or not session_id.startswith("cs_")
        or bool(session.get("livemode")) != cfg.livemode
    ):
        _set_setup_state(setup, SetupState.FAILED)
        raise AutopayError(SETUP_FAILED)
    AutopaySetup.objects.unscoped("setup session").filter(pk=setup.pk).update(session_id=session_id)
    record_event(
        "payments.autopay_setup_started",
        actor=user,
        request=request,
        target=setup,
        metadata={
            "lot_id": lot.pk,
            "account_id": account.pk,
            "setup_id": setup.pk,
            "method": method_type,
            "schedule": schedule,
        },
    )
    return url, setup.pk


def _set_setup_state(setup: AutopaySetup, state_: str, **extra) -> None:
    AutopaySetup.objects.unscoped("setup state").filter(pk=setup.pk).update(
        state=state_, state_changed_at=timezone.now(), **extra
    )
    setup.state = state_


def _id_of(value) -> str:
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) else ""


def _setup_mismatch(setup: AutopaySetup, code: str) -> None:
    _set_setup_state(setup, SetupState.MISMATCH)
    record_event(
        "payments.autopay_setup_mismatch",
        actor=None,
        target=setup,
        metadata={"setup_id": setup.pk, "code": code},
    )


def _verify_setup_session(setup: AutopaySetup, session: dict) -> None:
    if session.get("id") != setup.session_id:
        raise flow.Mismatch("session_id")
    if session.get("client_reference_id") != setup.client_reference:
        raise flow.Mismatch("client_reference")
    returned = {
        k: v
        for k, v in (session.get("metadata") or {}).items()
        if v not in ("", None) and isinstance(k, str)
    }
    if returned != _metadata(setup):
        raise flow.Mismatch("metadata")
    if session.get("mode") != "setup":
        raise flow.Mismatch("mode")
    if bool(session.get("livemode")) != setup.livemode or setup.livemode != config().livemode:
        raise flow.Mismatch("livemode")
    if _id_of(session.get("customer")) != setup.customer_id:
        raise flow.Mismatch("customer")


@internal("autopay setup check")
def check_setup(setup: AutopaySetup, now=None) -> str:
    """Ask Stripe about this set-up now; enrol when the payment method is
    saved and everything matches. Idempotent. Returns the set-up's state."""
    if setup.state not in (SetupState.OPEN, SetupState.WAITING) or not setup.session_id:
        return setup.state
    AutopaySetup.objects.filter(pk=setup.pk).update(last_checked_at=timezone.now())
    try:
        if setup.state == SetupState.WAITING and setup.setup_intent_id:
            return _from_setup_intent(
                setup, stripe_api.retrieve_setup_intent(setup.setup_intent_id)
            )
        session = stripe_api.retrieve_setup_session(setup.session_id)
    except stripe_api.StripeError:
        setup.not_answered = True
        return setup.state  # ask again later
    try:
        _verify_setup_session(setup, session)
    except flow.Mismatch as exc:
        _setup_mismatch(setup, exc.code)
        return setup.state
    if session.get("status") == "expired":
        _set_setup_state(setup, SetupState.EXPIRED)
        return setup.state
    if session.get("status") != "complete":
        if (now or timezone.now()) > setup.expires_at:
            _set_setup_state(setup, SetupState.EXPIRED)
        return setup.state
    seti = session.get("setup_intent")
    seti_id = _id_of(seti)
    if not seti_id.startswith("seti_"):
        _setup_mismatch(setup, "no_setup_intent")
        return setup.state
    if not setup.setup_intent_id:
        try:
            with transaction.atomic():
                AutopaySetup.objects.filter(pk=setup.pk).update(setup_intent_id=seti_id)
        except IntegrityError:
            _setup_mismatch(setup, "setup_intent_reused")
            return setup.state
        setup.setup_intent_id = seti_id
    if not isinstance(seti, dict):
        try:
            seti = stripe_api.retrieve_setup_intent(seti_id)
        except stripe_api.StripeError:
            return setup.state
    return _from_setup_intent(setup, seti)


def _from_setup_intent(setup: AutopaySetup, seti: dict) -> str:
    try:
        if seti.get("id") != setup.setup_intent_id:
            raise flow.Mismatch("setup_intent_id")
        if bool(seti.get("livemode")) != setup.livemode:
            raise flow.Mismatch("livemode")
        meta = seti.get("metadata") or {}
        if meta.get("autopay_setup") != str(setup.pk) or meta.get("nonce") != setup.nonce:
            raise flow.Mismatch("metadata")
        if _id_of(seti.get("customer")) != setup.customer_id:
            raise flow.Mismatch("customer")
    except flow.Mismatch as exc:
        _setup_mismatch(setup, exc.code)
        return setup.state
    status = seti.get("status")
    if status in ("requires_action", "processing"):
        # A bank account waiting for micro-deposit verification.
        if setup.state != SetupState.WAITING:
            _set_setup_state(setup, SetupState.WAITING)
        return setup.state
    if status in ("requires_payment_method", "canceled"):
        _set_setup_state(setup, SetupState.FAILED)
        record_event(
            "payments.autopay_setup_failed",
            actor=None,
            target=setup,
            metadata={"setup_id": setup.pk, "code": str(status)},
        )
        return setup.state
    if status != "succeeded":
        return setup.state
    pm = seti.get("payment_method")
    if not isinstance(pm, dict):
        _setup_mismatch(setup, "payment_method")
        return setup.state
    try:
        details = _method_details(setup, seti, pm)
    except flow.Mismatch as exc:
        _setup_mismatch(setup, exc.code)
        return setup.state
    _enrol(setup, details)
    return setup.state


def _clean(value, length: int) -> str:
    text = value if isinstance(value, str) else ""
    return "".join(ch for ch in text if ch.isprintable())[:length]


def _method_details(setup: AutopaySetup, seti: dict, pm: dict) -> dict:
    """The saved payment method as Stripe describes it: its id, type, and for
    display the brand or bank name and the last four digits (never a number)."""
    pm_id = _id_of(pm)
    if not pm_id.startswith("pm_"):
        raise flow.Mismatch("payment_method")
    if pm.get("type") != setup.method_type:
        raise flow.Mismatch("payment_method_type")
    if _id_of(pm.get("customer")) != setup.customer_id:
        raise flow.Mismatch("payment_method_customer")
    if bool(pm.get("livemode", setup.livemode)) != setup.livemode:
        raise flow.Mismatch("livemode")
    mandate = _id_of(seti.get("mandate"))
    if setup.method_type == AutopayType.BANK and not mandate.startswith("mandate_"):
        raise flow.Mismatch("mandate")
    inner = pm.get(setup.method_type) if isinstance(pm.get(setup.method_type), dict) else {}
    last4 = inner.get("last4") if isinstance(inner.get("last4"), str) else ""
    funding = inner.get("funding") if setup.method_type == AutopayType.CARD else ""
    return {
        "payment_method_id": pm_id[:255],
        "method_type": setup.method_type,
        "funding": funding if funding in ("credit", "debit", "prepaid") else "",
        "brand": _clean(inner.get("brand"), 40) if setup.method_type == AutopayType.CARD else "",
        "bank_name": _clean(inner.get("bank_name"), 80)
        if setup.method_type == AutopayType.BANK
        else "",
        "last4": last4 if len(last4) == 4 and last4.isdigit() else "",
        "mandate_id": mandate[:255],
    }


def _email_yearly_refused(setup: AutopaySetup) -> None:
    """A bank verified days later finishes with nobody on the page: the
    person who set it up is told why nothing started (SIR-1707)."""
    from comms.notify import send_now

    with system_access("autopay emails"):
        lot, email = setup.lot, setup.user.email
    send_now(
        {email},
        subject=f"[{short_name()}] Your yearly automatic payments were not set up",
        body="\n".join(
            [
                f"A sale of {lot.label} is on record, so automatic payments once a year "
                "can't be set up. Nothing was saved and nothing was charged.",
                "",
                "You can set up monthly automatic payments until the sale, or pay from My account:",
                settings.PORTAL_BASE_URL + reverse("my_account"),
                "",
                f"-- \n{settings.SITE_NAME}",
            ]
        ),
    )


@internal("autopay enrol")
def _enrol(setup: AutopaySetup, details: dict) -> AutopayEvent | None:
    from community.models import Account

    with transaction.atomic():
        locked = AutopaySetup.objects.select_for_update().get(pk=setup.pk)
        if locked.state not in (SetupState.OPEN, SetupState.WAITING):
            setup.state = locked.state
            return None
        account = Account.objects.get(pk=locked.account_id)
        if not account.is_active or (locked.schedule == ANNUAL and account.closed_on):
            # Sold while the payer was on Stripe's page: nothing carries over.
            _setup_mismatch(setup, "account_closed")
            transaction.on_commit(lambda: _detach(details["payment_method_id"]))
            if (
                account.is_active
                and locked.user is not None
                and locked.user.is_active
                and account.lot_id in flow.payable_lot_ids(locked.user)
            ):
                _email_yearly_refused(locked)
            return None
        if locked.user is None or account.lot_id not in flow.payable_lot_ids(locked.user):
            # The payer lost access to this home while on Stripe's page
            # (CodeRabbit sweep): the home's autopay stays as it was.
            _setup_mismatch(setup, "payer_left")
            transaction.on_commit(lambda: _detach(details["payment_method_id"]))
            return None
        before = state(account.pk)
        replaced = before.status != OFF
        event = AutopayEvent.objects.create(
            lot_id=locked.lot_id,
            account=account,
            kind=AutopayEventKind.REPLACED if replaced else AutopayEventKind.ENROLLED,
            setup=locked,
            person_id=locked.person_id,
            user_id=locked.user_id,
            customer_id=locked.customer_id,
            schedule=locked.schedule or MONTHLY,
            annual_month=locked.annual_month if locked.schedule == ANNUAL else None,
            **details,
        )
        _set_setup_state(setup, SetupState.DONE)
        if before.schedule != (locked.schedule or MONTHLY) or (
            before.annual_month != (locked.annual_month if locked.schedule == ANNUAL else None)
        ):
            _close_reviews_for_schedule(account, code="schedule_changed")
        record_event(
            "payments.autopay_enrolled",
            actor=locked.user,
            target=locked,
            metadata={
                "lot_id": locked.lot_id,
                "account_id": account.pk,
                "setup_id": locked.pk,
                "method": locked.method_type,
                "replaced": replaced,
                "schedule": locked.schedule or MONTHLY,
            },
        )
        old = before.method.payment_method_id if before.method else ""
        if old and old != details["payment_method_id"]:
            transaction.on_commit(lambda: _detach(old))
        if replaced and locked.user_id:
            # D164: owners who sign in with codes by phone hear of it.
            from accounts.services import notify_contact_change

            notify_contact_change(locked.user, "payment")
            _tell_payer(
                before,
                account,
                locked.user,
                "set up automatic payments with their own card or bank account, in place of "
                "yours. Nothing more is charged to yours.",
            )
    return event


# --- Cancelling ----------------------------------------------------------------------------


def _detach(pm_id: str) -> None:
    """Remove the payment method from the Stripe Customer (needs the key's
    PaymentMethods write permission). Best effort: a failure is logged by
    code and audited, also when no key can be used; nothing is charged to a
    cancelled enrolment anyway."""
    if not pm_id:
        return
    cfg = config()
    if not (cfg.available or cfg.held):
        record_event("payments.autopay_detach_failed", actor=None, metadata={"code": "no_key"})
        return
    try:
        stripe_api.detach_payment_method(pm_id)
    except stripe_api.StripeError as exc:
        if exc.status == 404 or exc.code in ("resource_missing", "payment_method_unexpected_state"):
            return  # already gone
        record_event(
            "payments.autopay_detach_failed",
            actor=None,
            metadata={"code": exc.code or str(exc.status)},
        )


@internal("autopay cancel")
def _cancel(account, *, code: str, user=None, request=None, only=None) -> AutopayEvent | None:
    """End the account's automatic payments. ``only``: the enrolment a check
    was made on; one set up since is left alone (catch-up #399)."""
    if only is not None:
        _lock_account(account)
    before = state(account.pk)
    if before.status == OFF:
        return None
    if only is not None and (before.method is None or before.method.pk != only.pk):
        return None
    person_id = None
    if user is not None:
        from community.models import Person

        person_id = Person.objects.filter(user=user).values_list("pk", flat=True).first()
    event = AutopayEvent.objects.create(
        lot_id=account.lot_id,
        account=account,
        kind=AutopayEventKind.CANCELLED,
        person_id=person_id,
        user=user,
        customer_id=before.method.customer_id if before.method else "",
        payment_method_id=before.method.payment_method_id if before.method else "",
        code=code[:60],
    )
    record_event(
        "payments.autopay_cancelled",
        actor=user,
        request=request,
        target=account,
        metadata={"lot_id": account.lot_id, "account_id": account.pk, "code": code},
    )
    if before.method:
        pm_id = before.method.payment_method_id
        transaction.on_commit(lambda: _detach(pm_id))
    return event


def cancel(user, lot, *, request=None) -> None:
    """A payer turns automatic payments off (any time; audited)."""
    from community.services import _refuse_read_only

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    _refuse_if_locked(user)
    account = _current_account(lot.pk)
    if account is None or state(account.pk).status == OFF:
        raise AutopayError("Automatic payments are not set up for this home.")
    with transaction.atomic(), system_access("autopay turned off"):
        before = state(account.pk)
        if _cancel(account, code="owner", user=user, request=request) is not None:
            _tell_payer(
                before,
                account,
                user,
                "turned your automatic payment off. Nothing more is charged to your card or "
                "bank account.",
            )


def _refuse_other_payer(before: State, user) -> None:
    """How often, and so how much at once, a card or bank account is charged is
    for the person who set it up."""
    if before.method is not None and before.method.user_id != user.pk:
        raise AutopayError(
            "Only the person whose card or bank account it is can change when it is charged. "
            "You can turn automatic payments off, or set them up with your own."
        )


def _tell_payer(before: State, account, by, what: str) -> None:
    """Someone else of the home ended or changed the automatic payment of this person's
    card or bank account: they hear of it (#650), as long as their login works."""
    payer = before.method.user if before.method else None
    if payer is None or by is None or payer.pk == by.pk or not payer.is_active or not payer.email:
        return
    from comms.notify import send_now

    lot = account.lot
    transaction.on_commit(
        lambda: send_now(
            {payer.email},
            subject=f"[{short_name()}] Your automatic payment was changed",
            body="\n".join(
                [
                    f"Someone else who can pay for {lot.label} {what}",
                    "",
                    "My account shows what is set up now:",
                    settings.PORTAL_BASE_URL + reverse("my_account"),
                    "",
                    f"-- \n{settings.SITE_NAME}",
                ]
            ),
        )
    )


def change_schedule(user, lot, *, schedule: str, annual_month=None, request=None) -> AutopayEvent:
    """The person whose card or bank account pays switches between monthly and
    once a year (or the month of the yearly payment); no other payer of the
    home (#650). Audited; takes effect from the next charge: a charge already
    made this month or year stands, and a review waiting for the
    board under the old schedule is closed."""
    from community.models import Person
    from community.services import _refuse_read_only

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    _refuse_if_locked(user)  # Aikido #11: moving charges is like a partial cancel
    if not autopay_enabled():
        raise AutopayError("Automatic payments are not available right now.")
    schedule, annual_month = clean_schedule(schedule, annual_month)
    account = _current_account(lot.pk)
    if account is None:
        raise AutopayError("Automatic payments are not set up for this home.")
    _refuse_yearly_before_sale(account, schedule)
    with transaction.atomic(), system_access("autopay schedule"):
        _lock_account(account)
        before = state(account.pk)
        if before.status == OFF:
            raise AutopayError("Automatic payments are not set up for this home.")
        _refuse_other_payer(before, user)
        if (before.schedule, before.annual_month) == (schedule, annual_month):
            raise AutopayError("That is already the schedule.")
        event = AutopayEvent.objects.create(
            lot_id=account.lot_id,
            account=account,
            kind=AutopayEventKind.SCHEDULE,
            person_id=Person.objects.filter(user=user).values_list("pk", flat=True).first(),
            user=user,
            customer_id=before.method.customer_id if before.method else "",
            payment_method_id=before.method.payment_method_id if before.method else "",
            schedule=schedule,
            annual_month=annual_month,
        )
        record_event(
            "payments.autopay_schedule_changed",
            actor=user,
            request=request,
            target=account,
            metadata={
                "lot_id": account.lot_id,
                "account_id": account.pk,
                "schedule": schedule,
                "month": annual_month or 0,
            },
        )
        if schedule == ANNUAL and before.installments:
            # Yearly payments pay the {term}s only: the installments stop
            # being included (recorded, so switching back asks again).
            _record_installments(account, before, user, False, request=request, code="schedule")
        _close_reviews_for_schedule(account, code="schedule_changed")
    return event


def installments_authorization_text(method_type: str = "") -> str:
    """What the payer authorizes when they include special assessment
    installments in the monthly automatic payment (owner 2026-12-10)."""
    text = (
        f"Each monthly automatic payment on the {_day_text(_due_day())} also pays every "
        "special assessment installment due by the end of that month: any still unpaid, "
        "and those due later in the month, which are paid early with it. Any credit on the "
        f"account is used first. A payment above {format_cents(review_cents())} waits for a "
        "board member's approval before it is charged"
    )
    if method_type != AutopayType.BANK and fees.surcharge_applies():
        text += (
            f"; credit cards add a surcharge of {fees.surcharge_words()} on the whole amount, "
            "never more than our cost of accepting the card"
        )
    return text + ". You can stop including them any time on My account."


def _record_installments(account, before: State, user, include: bool, *, request=None, code=""):
    from community.models import Person

    event = AutopayEvent.objects.create(
        lot_id=account.lot_id,
        account=account,
        kind=AutopayEventKind.SPECIAL,
        person_id=Person.objects.filter(user=user).values_list("pk", flat=True).first(),
        user=user,
        customer_id=before.method.customer_id if before.method else "",
        payment_method_id=before.method.payment_method_id if before.method else "",
        installments=include,
        code=code,
    )
    record_event(
        "payments.autopay_installments_changed",
        actor=user,
        request=request,
        target=account,
        metadata={
            "lot_id": account.lot_id,
            "account_id": account.pk,
            "included": include,
        },
    )
    return event


def set_installments(user, lot, *, include: bool, request=None) -> AutopayEvent:
    """A payer includes special assessment installments in the monthly
    automatic payment, or takes them out (owner 2026-12-10: "include in
    monthly payment"; changing the standing authorization is accepted).
    Monthly schedule only; audited; takes effect from the next charge (a
    charge already made or waiting for the board's review stands)."""
    from community.services import _refuse_read_only

    _refuse_read_only(user)
    flow.require_can_pay(user, lot)
    # Both ways (Aikido #11, owner 2026-12-16): taking installments out stops
    # their charges, like a partial cancel.
    _refuse_if_locked(user)
    if not autopay_enabled():
        raise AutopayError("Automatic payments are not available right now.")
    account = _current_account(lot.pk)
    if account is None:
        raise AutopayError("Automatic payments are not set up for this home.")
    with transaction.atomic(), system_access("autopay installments"):
        _lock_account(account)
        before = state(account.pk)
        if before.status == OFF:
            raise AutopayError("Automatic payments are not set up for this home.")
        if include and before.method is not None and before.method.user_id != user.pk:
            # Only the person whose card or bank the automatic payment uses may
            # add installments to it (0.92.0 review M2); any payer may take them out.
            raise AutopayError(
                "Only the person who set up this automatic payment can include special "
                "assessments in it. You can pay them with Pay now."
            )
        if include and before.schedule != MONTHLY:
            raise AutopayError(
                "Only monthly automatic payments can include special assessments. Switch to "
                "monthly first, or pay them with Pay now."
            )
        from payments import autopay_review

        if autopay_review.waiting_for(account.pk) is not None:
            # The waiting amount was worked out without (or with) them; a
            # change now would stop the approved charge (0.92.0 review BUG-002).
            raise AutopayError(
                "A charge for this home is waiting for a board member's review. You can change "
                "this once it has been decided."
            )
        if bool(before.installments) == bool(include):
            raise AutopayError(
                "Special assessments are already included."
                if include
                else "Special assessments are not included."
            )
        event = _record_installments(account, before, user, include, request=request)
        if not include:
            _tell_payer(
                before,
                account,
                user,
                "took the special assessments out of your automatic payment. The "
                "monthly charge goes on.",
            )
        return event


def _lock_account(account) -> None:
    from community.models import Account

    Account.objects.select_for_update().filter(pk=account.pk).first()


def _close_reviews_for_schedule(account, *, code: str) -> None:
    from payments import autopay_review

    autopay_review.close_waiting(account, code=code)


@internal("autopay ownership ended")
def ownership_changed(lot_id: int) -> int:
    """Called when a lot's account periods change (a sale, an ownership
    ended), and daily: automatic payments of every account that is now closed
    are cancelled. Accounts are per ownership period, so a buyer never inherits
    the seller's. A sale recorded ahead cancels nothing until its day: the
    seller's months go on being paid (#457 BUG-009)."""
    from community.models import Account
    from payments import autopay_review

    count = 0
    for account in Account.objects.filter(lot_id=lot_id, closed_on__isnull=False):
        # A yearly payment waiting for the board, or approved and not made yet,
        # is not made once a sale is on record: its payer is told, before the
        # enrolment that names them ends (SIR-1503, SIR-1601, SIR-1603).
        autopay_review.close_for_sale(account)
    for account in Account.objects.filter(lot_id=lot_id, closed_on__lte=timezone.localdate()):
        if _cancel(account, code="ownership_ended") is not None:
            count += 1
    # The account goes on, but the person whose card or bank account it charged
    # left the deed: said now, not on the next due day (D-PAYER-LEFT-TOLD).
    for account in Account.objects.filter(lot_id=lot_id, closed_on__isnull=True):
        st = state(account.pk)
        if st.status != OFF and st.method is not None and _end_if_payer_left(account, st):
            count += 1
    return count


PAYER_LEFT_ABOUT = "autopay_payer_left"


def _end_if_payer_left(account, st: State) -> bool:
    """The person who set the automatic payment up can no longer pay for this
    home (left the deed, contact ended, login locked): it ends, and the owners
    still on the account and the board are told (D-PAYER-LEFT-TOLD), so nobody
    learns of it from a late fee."""
    enroller = st.method.user
    if enroller is not None and account.lot_id in flow.payable_lot_ids(enroller):
        return False
    with transaction.atomic():
        event = _cancel(account, code="payer_left", only=st.method)
        if event is None:
            return True
        lot = account.lot
        alert = flow._alert(
            AlertKind.AUTOPAY,
            f"{PAYER_LEFT_ABOUT}:{event.pk}",
            lot_id=account.lot_id,
            detail=f"Automatic payments for {lot.label} ended: the person whose card or bank "
            "account they charged can no longer pay for this home. The owners were emailed "
            "to pay this month themselves or set them up again.",
        )
        emails = payer_emails(account.pk, still_pays=True)
        if alert is not None and emails:
            transaction.on_commit(lambda: _email_payer_left(lot, alert, emails))
    return True


def _email_payer_left(lot, alert, emails) -> None:
    from comms.notify import send_now

    send_now(
        emails,
        about=(PAYER_LEFT_ABOUT, alert.pk),
        subject=f"[{short_name()}] Automatic payments for your home have ended",
        body="\n".join(
            [
                f"Automatic payments for {lot.label} have ended, because the person whose card "
                "or bank account they charged can no longer pay for this home.",
                "",
                "Nothing more is paid automatically. Please pay what is due on My account, "
                "where you can also set automatic payments up again with your own card or "
                "bank account.",
                "",
                settings.PORTAL_BASE_URL + reverse("my_account"),
                "",
                f"-- \n{settings.SITE_NAME}",
            ]
        ),
    )


# --- Charging ------------------------------------------------------------------------------


def _due_day(at=None) -> int:
    """The day of the month dues are due: now, or as it stood at the moment ``at``."""
    from community.rules import rule, rule_at

    day = rule("dues.due_day") if at is None else rule_at("dues.due_day", at)
    return min(day or 1, 28)


def _period(day: datetime.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def review_cents() -> int:
    """Automatic charges above this (surcharge included) wait for the board
    (rule payments.autopay_review_cents, D47)."""
    from core import approval_rules

    value = approval_rules.threshold(REVIEW_APPROVAL_RULE)  # the same governing rule (D181)
    return 50_000 if value is None else value


def _shift(year: int, month: int, months: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + months
    return index // 12, index % 12 + 1


def _add(period: str, months: int) -> str:
    year, month = (int(x) for x in period.split("-"))
    return "{:04d}-{:02d}".format(*_shift(year, month, months))


def periods_between(first: str, last: str) -> list[str]:
    """ "YYYY-MM" periods from ``first`` to ``last``, both included."""
    out = []
    current = first
    while current <= last:
        out.append(current)
        current = _add(current, 1)
    return out


def annual_periods(first: str) -> list[str]:
    """The twelve "YYYY-MM" periods an annual charge starting at ``first`` pays."""
    return periods_between(first, _add(first, ANNUAL_MONTHS - 1))


_FAILED_STATES = (CheckoutState.FAILED, CheckoutState.MISMATCH, CheckoutState.EXPIRED)


def _returned(account_id):
    """Attempts whose bank payment came back after it was recorded: the money
    was taken off the account again, so they pay for no month (0.161 review
    BUG-002). Their checkout still says paid. Counted from the return itself,
    also before the next poll writes the failure (SIR-6251)."""
    from payments.models import EventKind, StripeEvent

    told = AutopayEvent.objects.filter(
        account_id=account_id, kind=AutopayEventKind.FAILED, code="returned"
    )
    returned = StripeEvent.objects.filter(
        kind=EventKind.RETURNED, payment__checkout__account_id=account_id
    )
    return (
        AutopayAttempt.objects.filter(account_id=account_id)
        .filter(
            Q(pk__in=told.values("attempt_id"))
            | Q(checkout_id__in=returned.values("payment__checkout_id"))
        )
        .values("pk")
    )


def _annual_attempts(account_id, *, since=None, on_since=None):
    """Annual attempts that hold their months (D47): not failed, or failed
    with the payment method in use now (a retry is pending, or automatic
    payments paused: either way nothing else is charged for those months).
    ``since``: when that method was set; ``on_since``: when automatic payments
    were turned on."""
    q = ~Q(checkout__state__in=_FAILED_STATES)
    if since is not None:
        # One closed without being sent (``_not_sent``) holds nothing, nor does
        # the failed first try it was to make good (SIR-1652): its months are
        # charged monthly until the next yearly payment.
        closed = AutopayAttempt.objects.filter(
            account_id=account_id, schedule=ANNUAL, checkout__state=CheckoutState.EXPIRED
        )
        # A first try declined for now, or closed because the payer changed the
        # method first ("not_sent"): the year is tried again on the new one within
        # days (#457 BUG-002, #468 SIR-651), unless that try was made already or
        # automatic payments were turned off and on again since.
        retried = AutopayEvent.objects.filter(
            account_id=account_id,
            kind=AutopayEventKind.FAILED,
            code__in=SOFT_DECLINES,
            attempt__try_number=1,
            created_at__gte=timezone.now()
            - datetime.timedelta(days=RETRY_DAYS + CHARGE_WINDOW_DAYS),
        ).exclude(
            attempt__period__in=AutopayAttempt.objects.filter(
                account_id=account_id, schedule=ANNUAL, try_number=2
            ).values("period")
        )
        if on_since is not None:
            retried = retried.filter(attempt__created_at__gte=on_since)
        q |= (Q(created_at__gte=since) | Q(pk__in=retried.values("attempt_id"))) & ~Q(
            period__in=closed.values("period")
        )
    held = (
        AutopayAttempt.objects.filter(account_id=account_id, schedule=ANNUAL)
        .filter(q)
        .exclude(checkout__state=CheckoutState.EXPIRED)
        # Whatever method it was made with, money the bank took back pays no month.
        .exclude(pk__in=_returned(account_id))
    )
    if since is not None:
        held = held.exclude(checkout__state__in=_FAILED_STATES, period__in=_lapsed(account_id))
    return held


def _second_try_open(failure: AutopayEvent, now=None) -> bool:
    """Whether the second try of this first soft decline can still be made: for a week
    from three days after it, or for a week after the board approved that amount
    (#468 SIR-5302)."""
    now = now or timezone.now()
    if failure.created_at >= now - datetime.timedelta(days=RETRY_DAYS + CHARGE_WINDOW_DAYS):
        return True
    review = (
        AutopayReview.objects.filter(
            account_id=failure.account_id,
            period=failure.attempt.period,
            created_at__gt=failure.created_at,
        )
        .select_related("decision")
        .first()
    )
    if review is None:
        return False
    decision = getattr(review, "decision", None)
    return decision is None or (
        decision.outcome == ReviewOutcome.APPROVED
        and decision.created_at >= now - datetime.timedelta(days=CHARGE_WINDOW_DAYS)
    )


def _lapsed_failures(account_id=None, now=None, since=None) -> list[AutopayEvent]:
    """First soft declines of a yearly payment whose second try was never made and can't
    be any more (the board's pause outlasted it, or it cost more than the board had
    approved): the year holds none of its months (#468 SIR-5302, SIR-5303).
    ``since``: only those declined after it."""
    now = now or timezone.now()
    found = AutopayEvent.objects.filter(
        kind=AutopayEventKind.FAILED,
        code__in=SOFT_DECLINES,
        attempt__schedule=ANNUAL,
        attempt__try_number=1,
        created_at__lt=now - datetime.timedelta(days=RETRY_DAYS + CHARGE_WINDOW_DAYS),
    ).select_related("attempt__checkout", "attempt__lot", "attempt__account", "account__lot")
    if account_id is not None:
        found = found.filter(account_id=account_id)
    if since is not None:
        found = found.filter(created_at__gte=since)
    return [f for f in found if not _tried_twice(f) and not _second_try_open(f, now)]


def _lapsed(account_id) -> list[str]:
    return [f.attempt.period for f in _lapsed_failures(account_id)]


def _tried_twice(failure: AutopayEvent) -> bool:
    return AutopayAttempt.objects.filter(
        account_id=failure.account_id, period=failure.attempt.period, try_number=2
    ).exists()


def _approval_holds(review: AutopayReview, now=None) -> bool:
    """Whether a yearly payment the board approved still holds its months by itself:
    while it can be charged, for the first time (``approved_uncharged``) or again after
    a soft decline. Once sent, the attempt holds them; one closed unsent, declined for
    good or never charged in time leaves them to the monthly charges (#468 SIR-5303,
    SIR-5401, SIR-5452)."""
    from payments import autopay_review

    now = now or timezone.now()
    attempts = AutopayAttempt.objects.filter(
        account_id=review.account_id, schedule=ANNUAL, period=review.period
    )
    if not attempts.exists():
        return review.decision.created_at >= now - datetime.timedelta(
            days=autopay_review.APPROVED_CHARGE_DAYS
        )
    failure = (
        AutopayEvent.objects.filter(
            kind=AutopayEventKind.FAILED,
            code__in=SOFT_DECLINES,
            attempt__in=attempts,
            attempt__try_number=1,
        )
        .exclude(attempt__checkout__state=CheckoutState.EXPIRED)
        .select_related("attempt")
        .first()
    )
    return failure is not None and not _tried_twice(failure) and _second_try_open(failure, now)


def _still_owed(lot_id: int, account_id: int, first: str, through: str) -> bool:
    return annual_amount(lot_id, account_id, first, through)[1] >= flow.MIN_CENTS


@internal("autopay year not made")
def _tell_lapsed(now) -> None:
    """The payers and the board hear once that a yearly payment is not made any more:
    not tried again after a decline, or approved but never charged. Up to a year back,
    so a long pause of every automatic payment hides none (SIR-5404)."""
    from payments import autopay_review

    recent = now - datetime.timedelta(days=365)
    told = set(
        PaymentAlert.objects.filter(
            kind=AlertKind.AUTOPAY, key__startswith="year-not-", created_at__gte=recent
        ).values_list("key", flat=True)
    )
    for failure in _lapsed_failures(now=now, since=recent):
        attempt = failure.attempt
        key = f"year-not-retried-{attempt.pk}"
        if not _tried_again(attempt, state(failure.account_id)):
            continue
        declined = AutopayReview.objects.filter(
            account_id=failure.account_id,
            period=attempt.period,
            decision__outcome__in=[ReviewOutcome.DECLINED, ReviewOutcome.EXPIRED],
        )
        if declined.exists():
            continue  # they were told by the review, and the year stays with them
        if key in told:
            _owners_again(key, attempt, RETRIED_WHY)
        else:
            _year_not_made(attempt, key, attempt.checkout.base_cents, RETRIED_WHY)
    for review in AutopayReview.objects.filter(
        schedule=ANNUAL,
        decision__outcome=ReviewOutcome.APPROVED,
        decision__created_at__gte=recent,
        decision__created_at__lt=now - datetime.timedelta(days=autopay_review.APPROVED_CHARGE_DAYS),
    ).select_related("decision", "lot"):
        key = f"year-not-charged-{review.pk}"
        st = state(review.account_id)
        if (
            st.status != ON
            or st.method is None
            or st.schedule != ANNUAL
            # Approved for the month chosen before: it still pays the year when
            # the new month comes, as ``charge_approved`` has it (SIR-6252).
            or (st.schedule_since is not None and review.created_at < st.schedule_since)
            or not _still_owns(st, review)
            or _sale_ahead(review.account_id)
            or review.pk in autopay_review.stopped_by_sale(review.account_id)
            or AutopayAttempt.objects.filter(
                account_id=review.account_id, period=review.period
            ).exists()
        ):
            continue
        if key in told:
            _owners_again(key, review, CHARGED_WHY)
        else:
            _year_not_made(review, key, review.base_cents, CHARGED_WHY)


RETRIED_WHY = "was declined and could not be tried again"
CHARGED_WHY = "was approved by the board but could not be charged"
LAPSED_ABOUT, LAPSED_EMAIL_DAYS = "autopay_lapsed", 7


def _year_not_made(row, key: str, base: int, why: str) -> None:
    """``row``: the attempt or the board review of the year."""
    if not _still_owed(row.lot_id, row.account_id, row.covers_from, row.covers_through):
        return  # paid by hand since (SIR-5402)
    with transaction.atomic():
        alert = flow._alert(
            AlertKind.AUTOPAY,
            key,
            lot_id=row.lot_id,
            amount=base,
            detail=f"The yearly automatic payment for {row.lot.label} ({row.period}) {why} in "
            "time. Each month is charged on its own from now on: check for months already past "
            "due.",
        )
        if alert is not None:
            _email_lapsed(row, why, alert, payer_emails(row.account_id, still_pays=True))


def _owners_again(key: str, row, why: str) -> None:
    """The board's alert is no proof that the owners were emailed: an address whose email
    failed, and that got none since, is tried again a day later, for a week (#510). So is
    a payer whose email was never even tried: the server stopped first (#535)."""
    from comms import bounces
    from comms.models import EmailSendFailure, OutgoingEmail
    from community.models import Ownership, Person

    now = timezone.now()
    alert = PaymentAlert.objects.filter(
        kind=AlertKind.AUTOPAY,
        key=key,
        created_at__gte=now - datetime.timedelta(days=LAPSED_EMAIL_DAYS),
    ).first()
    if alert is None or not _still_owed(
        row.lot_id, row.account_id, row.covers_from, row.covers_through
    ):
        return
    about = f"{LAPSED_ABOUT}:{alert.pk}"
    sent = list(
        OutgoingEmail.objects.filter(about=about).values_list("address_hashes", "person_id")
    )
    went, told = " ".join(hashes for hashes, _person in sent), {person for _hashes, person in sent}
    failed, whose = {}, {}
    for hashes, at, person_id in (
        EmailSendFailure.objects.filter(about=about)
        .order_by("failed_at")
        .values_list("address_hashes", "failed_at", "person_id")
    ):
        for hashed in hashes.split():
            failed[hashed], whose[hashed] = at, person_id
    payers = {
        bounces.address_hash(email): email
        for email in payer_emails(row.account_id, still_pays=True)
    }
    # An address corrected since then takes the failed one's place: the same person's, so a
    # co-owner who joined later gets no notice that was never theirs (#535).
    people = dict(
        Person.objects.filter(user__email__in=payers.values()).values_list("user__email", "pk")
    )
    gone = [(at, whose[hashed]) for hashed, at in failed.items() if hashed not in payers]
    # Nothing says that a payer's email was sent, refused or held: the server stopped before
    # it. Only for those who were payers with a login when the board was told.
    held = _held_for(about, alert.created_at)
    before = set(
        Ownership.objects.filter(
            account_id=row.account_id,
            created_at__lte=alert.created_at,
            # A sale recorded ahead: not an owner before the day it starts (#547).
            start_date__lte=timezone.localdate(alert.created_at),
            person__user__date_joined__lte=alert.created_at,
        ).values_list("person_id", flat=True)
    )
    method = state(row.account_id).method
    if method is not None and method.created_at <= alert.created_at:
        before |= set(Person.objects.filter(user=method.user).values_list("pk", flat=True))
    again = set()
    for hashed, email in payers.items():
        person = people.get(email)
        theirs = [at for at, whom in gone if whom is None or whom == person]
        last = failed.get(hashed) or max(theirs, default=None)
        if last is None and person in before - told and not (held is None or person in held):
            last = alert.created_at
        if last and hashed not in went and last <= now - datetime.timedelta(days=1):
            again.add(email)
    _email_lapsed(row, why, alert, again)


def _held_for(about: str, since) -> set | None:
    """Who the message hold kept this notice back for, or None when a held one no longer
    says whose it was (the board has decided on it): then nobody is tried again (#547)."""
    from comms.models import HeldMessage, HeldPayload

    held = HeldMessage.objects.filter(area=LAPSED_ABOUT, held_at__gte=since)
    people = set(
        HeldPayload.objects.filter(held__in=held, source=about).values_list("person_id", flat=True)
    )
    if None in people or held.filter(payload__isnull=True).exists():
        return None
    return people


def _email_lapsed(row, why: str, alert, emails) -> None:
    from comms.notify import send_now

    send_now(
        emails,
        about=(LAPSED_ABOUT, alert.pk),
        subject=f"[{short_name()}] Your yearly automatic payment was not made",
        body="\n".join(
            [
                f"Your yearly automatic payment for {row.lot.label} {why} in time.",
                "",
                "Each month is now charged on its own instead. Please check My account for any "
                "month that is already past due and pay it there.",
                "",
                settings.PORTAL_BASE_URL + reverse("my_account"),
                "",
                f"-- \n{settings.SITE_NAME}",
            ]
        ),
    )


@internal("autopay coverage")
def covered_by_annual(account_id, period: str, st: State | None = None) -> bool:
    """Whether ``period`` belongs to an annual charge (made, in flight, or
    for an annual payer also held for, declined or expired at review), so
    it is never charged monthly as well (D47)."""
    return bool(_annual_holding(account_id, period, st))


@internal("autopay will pay a month")
def will_pay(account_id, period: str) -> bool:
    """Whether automatic payments, on now, take care of ``period``: charged
    monthly, or part of a yearly payment made or still to come. Not a month of
    a yearly payment the board declined or let expire, or approved too long ago
    to be charged: its owner pays that by hand (0.162 review BUG-001, SIR-508).
    The month of the next yearly payment is paid by that one (SIR-509)."""
    from community.models import Account
    from payments import autopay_review

    st = state(account_id)
    if not autopay_enabled() or st.status != ON:
        return False
    held = _annual_holding(account_id, period, st)
    if held in ("", PAID_YEARLY):
        return True
    if autopay_review.may_be_charged(held) and not _still_grown(account_id, held, st):
        return True  # not one held because it grew past what the board approved (#475)
    due = _next_annual_due(Account.objects.get(pk=account_id), st)
    return due is not None and _period(due) == period and held.period != f"{due.year:04d}"


PAID_YEARLY = "paid yearly"


def _still_grown(account_id, review, st: State) -> bool:
    """A yearly charge was held because it grew past what the board approved, and it is
    still more than that and than today's limit (#583): not for an older alert alone."""
    if not PaymentAlert.objects.filter(key=_grown_key(review)).exists():
        return False
    _views, base = annual_amount(
        review.lot_id, account_id, review.covers_from, review.covers_through
    )
    total = base + fees.surcharge(base, _surcharge_method(st.method))
    return total > max(review.total_cents, review_cents())


def _annual_holding(account_id, period: str, st: State | None = None):
    """What holds ``period`` as part of a yearly payment: ``PAID_YEARLY`` (made
    or in flight), the board's review of one, or "" (charged monthly)."""
    from payments import autopay_review

    st = st or state(account_id)
    leaving = st.schedule == ANNUAL and _sale_ahead(account_id)
    # Only a yearly payer's failed try is tried again. After a switch to monthly,
    # or with a sale ahead, only one that went through holds its months (SIR-1602).
    again = st.schedule == ANNUAL and not leaving
    since = st.method.created_at if st.method and again else None
    held = _annual_attempts(account_id, since=since, on_since=st.since)
    for a in held.values_list("covers_from", "covers_through"):
        if a[0] and a[0] <= period <= (a[1] or _add(a[0], ANNUAL_MONTHS - 1)):
            return PAID_YEARLY
    if st.schedule != ANNUAL or leaving:
        return ""
    for r in (
        AutopayReview.objects.filter(account_id=account_id, schedule=ANNUAL)
        .exclude(decision__outcome=ReviewOutcome.CLOSED)
        # Approved, but its payer was told a sale stopped it (SIR-1703).
        .exclude(pk__in=autopay_review.stopped_by_sale(account_id))
        .select_related("decision")
    ):
        if not _still_owns(st, r):
            continue  # from a set-up since cancelled: never charged, so holds nothing (SIR-1254)
        if st.schedule_since is not None and r.created_at < st.schedule_since:
            continue  # asked for the yearly month chosen before: until the new one, monthly
        # One waiting, declined or expired at the board holds its months, whatever
        # became of the first try (#468 SIR-652).
        decision = getattr(r, "decision", None)
        approved = decision is not None and decision.outcome == ReviewOutcome.APPROVED
        if approved and not _approval_holds(r):
            continue
        through = r.covers_through or (r.covers_from and _add(r.covers_from, ANNUAL_MONTHS - 1))
        if r.covers_from and r.covers_from <= period <= through:
            return r
    return ""


def _sale_ahead(account_id) -> bool:
    """A sale is on record for the account: its owner pays month by month
    until then, never a year ahead (#457 BUG-009)."""
    from community.models import Account

    return Account.objects.filter(pk=account_id, closed_on__isnull=False).exists()


@internal("autopay coverage")
def annual_coverage_end(account_id) -> str:
    """The last month paid for by annual charges that went through or are
    in flight ("" when none)."""
    ends = [
        t or _add(f, ANNUAL_MONTHS - 1)
        for f, t in _annual_attempts(account_id).values_list("covers_from", "covers_through")
        if f
    ]
    return max(ends) if ends else ""


def annual_window(account_id, charge_period: str) -> tuple[str, str]:
    """(from, through) of an annual charge made in ``charge_period``: twelve
    months from that month, or, when earlier prepaid months run past it,
    twelve months from the month after they end (D47)."""
    end = annual_coverage_end(account_id)
    start = max(charge_period, _add(end, 1)) if end else charge_period
    return charge_period, _add(start, ANNUAL_MONTHS - 1)


@internal("autopay monthly in flight")
def _monthly_held(account_id) -> set[str]:
    """Months a monthly automatic charge is paying (made or in flight)."""
    return set(
        AutopayAttempt.objects.filter(account_id=account_id, schedule=MONTHLY)
        .exclude(checkout__state__in=_FAILED_STATES)
        .exclude(pk__in=_returned(account_id))
        .values_list("period", flat=True)
    )


def annual_amount(
    lot_id: int, account_id: int, first: str, through: str = "", *, spent: int = 0
) -> tuple[list, int]:
    """(open assessment charges among the months, what an annual charge for
    ``first``..``through`` costs; twelve months by default): each month's
    assessment at its open amount when posted (0 once paid, or while a
    monthly automatic charge pays it) or the monthly amount when not posted
    yet, less any credit not yet applied (D47). ``spent``: how much of that
    credit the months before ``first`` use up first. What a raise left open of
    those months is collected with them (``prepaid_gap.left_by_a_rise``, #674)."""
    from ledger import allocation, prepaid_gap

    periods = periods_between(first, through or _add(first, ANNUAL_MONTHS - 1))
    held = _monthly_held(account_id)
    posted: dict[str, int] = {}
    all_views = allocation.charges(lot_id, open_only=False, account=account_id)
    earlier = [
        v
        for v in prepaid_gap.left_by_a_rise(account_id, all_views, first)
        if v.entry.period not in held
    ]
    views = list(earlier)
    for view in all_views:
        entry = view.entry
        if entry.kind != "assessment" or entry.period not in periods or entry.reverses_id:
            continue
        if view.reversed:  # charged again only by hand: nothing is coming for it (#708)
            posted.setdefault(entry.period, 0)
            continue
        open_ = 0 if entry.period in held else view.open_cents
        posted[entry.period] = posted.get(entry.period, 0) + open_
        if open_ > 0:
            views.append(view)
    need = sum(0 if p in held else posted.get(p, _monthly_cents(p)) for p in periods)
    need += sum(v.open_cents for v in earlier)
    credit = _credit_and_on_the_way(lot_id, account_id, views)
    views.sort(key=lambda v: (v.entry.period, v.entry.pk))
    return views, max(need - max(credit - spent, 0), 0)


def _dues_before(account, first: str) -> int:
    """The monthly charges still to come before the month ``first``: they use up
    today's credit before a yearly payment does (#674)."""
    this = _period(_from_day())
    if first <= this:
        return 0
    before = [p for p in periods_between(this, first) if p < first]
    return sum(_monthly_cents(p) for p in before if not _posted(account, p))


def _rise_to_come(account, st, first: str) -> int:
    """What a raise will leave open of the months before the yearly payment that aren't
    charged yet: that payment collects it (``annual_amount``, once they are charged)."""
    from ledger import prepaid_gap

    return sum(prepaid_gap.left_to_come(account, first, st).values())


def yearly_refused(account, due_on: datetime.date) -> bool:
    """The yearly payment before the next one (``due_on``) was declined, expired or closed:
    what a raise left is asked for until then, not left waiting for a year more."""
    from payments import autopay_review

    year = f"{due_on.year - 1:04d}"
    return year in autopay_review.stopped_years(account.pk) or autopay_review.status(
        autopay_review.standing(account, year)
    ) in (autopay_review.DECLINED, autopay_review.EXPIRED)


@internal("autopay: what a raise left that the yearly payment collects")
def yearly_collects(lot_id: int, account_id: int | None = None) -> set[int]:
    """The charges still open only because the amount rose, which the home's next yearly
    automatic payment takes with its own months: their owner may leave them for it, so
    nothing the portal does by itself (reminder, collection step, interest) counts them. None
    of them while that payment may not come: a failed or declined one, automatic payments off or on
    hold, a sale ahead."""
    from ledger import allocation, prepaid_gap

    account = _current_account(lot_id) if autopay_enabled() else None
    if account is None or (account_id is not None and account_id != account.pk):
        return set()
    st = state(account.pk)
    if st.status != ON or st.schedule != ANNUAL or st.method is None:
        return set()
    if _failure_open(lot_id, account.pk, st) or on_hold(lot_id):
        return set()
    due_on = _next_annual_due(account, st)
    if due_on is None:
        return set()
    if yearly_refused(account, due_on):
        return set()
    views = allocation.open_charges(lot_id, account=account.pk)
    left = prepaid_gap.left_by_a_rise(account.pk, views, _period(due_on))
    return {v.entry.pk for v in left}


def _is_current(lot_id: int, account_id: int) -> bool:
    """Bank payments on their way are the current account's: after a sale
    they are the buyer's, never the seller's."""
    from ledger import accounts

    return accounts.current_account_id(lot_id) == account_id


def _credit_and_on_the_way(lot_id: int, account_id: int, targets=()) -> int:
    """Credit not yet applied plus what one-time bank payments still
    processing will pay of the charges ``targets`` (the ones this charge
    collects) or leave as credit (0.92.0 review BUG-005, in 0.96.0): money on
    its way to them is not charged a second time. A payment the owner chose
    for a fine, an older month or an installment not in ``targets`` does not
    count (0.96.0 review BUG-001)."""
    from ledger import allocation
    from payments import bank_status

    credit = allocation.free_credit(lot_id, account=account_id)
    pending = bank_status.one_time_processing(lot_id) if _is_current(lot_id, account_id) else []
    if not pending:
        return credit
    on_the_way = allocation.on_the_way_to(
        lot_id, pending, [v.entry.pk for v in targets], account=account_id
    )
    return credit + max(on_the_way, 0)


def _assessment(lot_id: int, account_id: int, period: str):
    """This month's assessment charge on the account, as an open-charge view
    (None when not posted yet, reversed, or paid)."""
    from ledger import allocation

    for view in allocation.open_charges(lot_id, account=account_id):
        if view.entry.kind == "assessment" and view.entry.period == period and not view.reversed:
            return view
    return None


def amount_for(lot_id: int, account_id: int, period: str) -> tuple[object, int]:
    """(the assessment's open-charge view or None, what autopay charges for
    it): its open amount less any credit not yet applied."""

    view = _assessment(lot_id, account_id, period)
    if view is None:
        return None, 0
    return view, max(view.open_cents - _credit_and_on_the_way(lot_id, account_id, [view]), 0)


def _month_end(period: str) -> datetime.date:
    year, month = (int(x) for x in period.split("-"))
    nxt_year, nxt_month = _shift(year, month, 1)
    return datetime.date(nxt_year, nxt_month, 1) - datetime.timedelta(days=1)


@internal("autopay installments: the account's closing day")
def installment_amount(lot_id: int, account_id: int, period: str) -> tuple[list, int]:
    """Special assessment installments a monthly charge for ``period`` pays
    when the payer included them (owner 2026-12-10): (the open installment
    charges on the account posted by the end of the month, as open-charge
    views; the cents of installments not posted yet that fall due by then,
    paid early and drawn down as a credit when they post)."""
    from community.models import Account
    from ledger import allocation
    from ledger.services import special_installments_not_posted

    end = ahead_end = _month_end(period)
    today = _today()
    # With a sale ahead, one due from its day on is the buyers' (0.161 review BUG-001).
    closes = Account.objects.filter(pk=account_id).values_list("closed_on", flat=True).first()
    if closes is not None:
        ahead_end = min(end, closes - datetime.timedelta(days=1))
    views = [
        v
        for v in allocation.open_charges(lot_id, account=account_id)
        if v.entry.kind == "special_assess" and not v.reversed and v.entry.posted_on <= end
    ]
    if ahead_end < today:
        return views, 0
    return views, special_installments_not_posted(lot_id, account_id, ahead_end, since=today)


def includes_installments(lot_id: int, account_id: int, period: str) -> bool:
    """Whether a monthly charge for ``period`` on an account that includes
    installments pays any (for the statement description and the board's
    review wording; 0.92.0 review BUG-003, BUG-004)."""
    if _late_notice(account_id, period) is not None:
        return False
    views, ahead = installment_amount(lot_id, account_id, period)
    return bool(ahead or any(v.open_cents for v in views))


def month_amount(
    lot_id: int, account_id: int, period: str, *, installments: bool = False
) -> tuple[list, int]:
    """(the open charges a monthly automatic charge for ``period`` pays, as
    open-charge views, and the amount): the month's assessment at its open
    amount and, when the payer included them, the special assessment
    installments (``installment_amount``), less any credit not yet applied.
    Without installments this is ``amount_for``."""

    view = _assessment(lot_id, account_id, period)
    views = [view] if view is not None else []
    need = view.open_cents if view is not None else 0
    if installments:
        more, ahead = installment_amount(lot_id, account_id, period)
        views += more
        need += sum(v.open_cents for v in more) + ahead
    return views, max(need - _credit_and_on_the_way(lot_id, account_id, views), 0)


def _grown_key(review) -> str:
    return f"autopay-review-{review.pk}"


def _grown(account, review, total: int) -> None:
    """An approved amount grew before it was charged (the assessment amount
    changed): nothing is charged, the board checks."""
    alert = flow._alert(
        AlertKind.AUTOPAY,
        _grown_key(review),
        lot_id=account.lot_id,
        amount=total,
        detail=f"Automatic payment for {account.lot.label} was not charged: it is now "
        f"{format_cents(total)}, more than the {format_cents(review.total_cents)} the board "
        "approved. Check the account and the monthly amount in Community settings.",
    )
    if alert is not None:
        record_event(
            "payments.autopay_held",
            actor=None,
            target=account,
            metadata={
                "lot_id": account.lot_id,
                "account_id": account.pk,
                "amount_cents": total,
                "period": review.period,
            },
        )


def _no_real_money() -> bool:
    """Initial setup mode holds owners' real payments (D112)."""
    from core import setup_mode

    return setup_mode.holds_owner_payments() and setup_mode.moves_real_money(config().livemode)


@internal("autopay charge")
def _charge(
    account,
    st: State,
    period: str,
    *,
    try_number: int,
    schedule: str = MONTHLY,
    covers_from: str = "",
    covers_through: str = "",
) -> AutopayAttempt | None:
    """Charge once for this try: this month's assessment (monthly, period
    "YYYY-MM") or the next twelve months' (annual, period "YYYY", starting
    at ``covers_from``). Returns the attempt (or None when there was nothing
    to do, or the amount waits for the board's review)."""
    from community.models import Lot
    from payments import autopay_pause, autopay_review

    if AutopayAttempt.objects.filter(
        account=account, period=period, try_number=try_number
    ).exists():
        return None
    if not account.is_active:
        with transaction.atomic():
            _cancel(account, code="ownership_ended")
        return None
    if schedule == ANNUAL and account.closed_on is not None:
        return None  # a sale is on record: month by month until then
    from payments import opening_hold

    # Before any amount is worked out or sent for review.
    if account.lot_id in opening_hold.waiting_lot_ids():
        return None  # a board member's own home, its balance still to load (#652)
    if _end_if_payer_left(account, st):
        return None
    enroller = st.method.user
    if schedule == ANNUAL:
        views, base = annual_amount(account.lot_id, account.pk, covers_from, covers_through)
        # The first of its own months, never an earlier one a raise left a little open.
        charge = next((v.entry for v in views if v.entry.period >= covers_from), None)
        charge_ids = [v.entry.pk for v in views]
        if base < flow.MIN_CENTS:
            return None  # credit already covers the year
    elif st.pays_installments and _late_notice(account, period) is None:
        # Owner 2026-12-10: the month's assessment and the special assessment
        # installments due by the end of the month. Waits for the month's
        # assessment to post, so the two go in one charge.
        if _monthly_cents(period) > 0 and not _posted(account, period):
            return None
        views, base = month_amount(account.lot_id, account.pk, period, installments=True)
        if base < flow.MIN_CENTS:
            return None  # already paid, or covered by credit
        charge = views[0].entry if views else None
        charge_ids = [v.entry.pk for v in views]
    else:
        view, base = amount_for(account.lot_id, account.pk, period)
        if view is None or base < flow.MIN_CENTS:
            return None  # not posted yet, already paid, or covered by credit
        charge, charge_ids = view.entry, [view.entry.pk]
    if schedule == ANNUAL and period in autopay_review.stopped_years(account.pk):
        # The payer was told a sale stopped it, or moved the month while the board
        # looked: not made, whatever it costs now (SIR-1754, SIR-6253).
        return None
    method = _surcharge_method(st.method)
    surcharge = fees.surcharge(base, method)
    total = base + surcharge
    limit = review_cents()
    # A review already asked for stands, also when a part payment or a new limit
    # brings the amount under it: the board said, or has yet to say, whether to charge.
    asked = autopay_review.standing(account, period)
    if total > limit or asked is not None:
        review = asked or autopay_review.hold(
            account,
            schedule=schedule,
            period=period,
            covers_from=covers_from,
            covers_through=covers_through,
            method=method,
            base=base,
            surcharge=surcharge,
            limit=limit,
        )
        if autopay_review.status(review) != autopay_review.APPROVED:
            return None  # waiting for the board, declined or expired
        # The board looks at amounts over its limit: one it approved is refused
        # only when it grew past that amount and the limit of today (SIR-6254).
        if total > max(review.total_cents, limit):
            _grown(account, review, total)
            return None
    cfg = config()
    from core import setup_mode

    if _no_real_money():
        # Initial setup mode (D112): no real money moves while one person can
        # approve everything. Nothing is recorded, so the charge runs once
        # setup mode has ended. Not when two board members reopened it
        # (owner 2026-12-13: owners' payments keep working).
        try:
            setup_mode.refuse_real_money("autopay_charge", livemode=cfg.livemode)
        except setup_mode.SetupModeError:
            return None
    if autopay_pause.paused_now():
        return None  # paused while this run was under way: nothing is recorded
    lot = Lot.objects.get(pk=account.lot_id)
    if schedule == ANNUAL:
        key = f"autopay-{account.pk}-annual-{period}-{try_number}"
    else:
        key = f"autopay-{account.pk}-{period}-{try_number}"
    try:
        with transaction.atomic():
            checkout = PendingCheckout.objects.create(
                nonce=secrets.token_hex(32),
                lot=lot,
                account=account,
                person_id=st.method.person_id,
                user=enroller,
                method=method,
                charge_ids=charge_ids,
                base_cents=base,
                surcharge_cents=surcharge,
                surcharge_bp=fees.surcharge_bp() if method == Method.CREDIT else 0,
                total_cents=total,
                livemode=cfg.livemode,
                expires_at=timezone.now() + datetime.timedelta(days=30),
            )
            attempt = AutopayAttempt.objects.create(
                lot=lot,
                account=account,
                charge=charge,
                schedule=schedule,
                period=period,
                covers_from=covers_from if schedule == ANNUAL else "",
                covers_through=covers_through if schedule == ANNUAL else "",
                try_number=try_number,
                checkout=checkout,
                payment_method_id=st.method.payment_method_id,
                idempotency_key=key,
            )
    except IntegrityError:
        return None  # another run got there first
    record_event(
        "payments.autopay_charge_started",
        actor=None,
        target=checkout,
        metadata={
            "lot_id": lot.pk,
            "account_id": account.pk,
            "checkout_id": checkout.pk,
            "period": period,
            "try": try_number,
            "method": method,
            "amount_cents": checkout.total_cents,
            "schedule": schedule,
        },
    )
    _submit(attempt)
    return attempt


def _method_event(attempt: AutopayAttempt) -> AutopayEvent | None:
    return (
        AutopayEvent.objects.filter(
            account_id=attempt.account_id,
            payment_method_id=attempt.payment_method_id,
            kind__in=[AutopayEventKind.ENROLLED, AutopayEventKind.REPLACED],
        )
        .order_by("-created_at", "-id")
        .first()
    )


def intent_params(attempt: AutopayAttempt, event: AutopayEvent, lot_number: str) -> dict:
    checkout = attempt.checkout
    metadata = flow._metadata(checkout)
    metadata["autopay_attempt"] = str(attempt.pk)
    if attempt.schedule == ANNUAL:
        what = f"HOA assessments, {attempt.period_text}"
    else:
        what = f"HOA assessment {attempt.period}"
        if state(event.account_id).pays_installments and includes_installments(
            attempt.lot_id, attempt.account_id, attempt.period
        ):
            what += " and special assessment installments"
    params: dict = {
        "amount": checkout.total_cents,
        "currency": "usd",
        "customer": event.customer_id,
        "payment_method": event.payment_method_id,
        "payment_method_types": [event.method_type],
        "off_session": True,
        "confirm": True,
        "metadata": metadata,
        "description": f"{what}, {lot_number} (automatic payment)",
    }
    if event.mandate_id:
        params["mandate"] = event.mandate_id
    return params


@internal("autopay submit")
def _submit(attempt: AutopayAttempt, *, late: bool = False) -> None:
    """Send the off-session PaymentIntent (same idempotency key on every
    resend), then read it back from Stripe and act on what it says. Nothing
    is sent while the board has paused every automatic payment (G6): the
    attempt stays open and is sent on a later run."""
    from payments import autopay_pause

    event = _method_event(attempt)
    checkout = attempt.checkout
    if event is None:
        _failed(attempt, "no_payment_method")
        return
    key = attempt.idempotency_key + ("-late" if late else "")
    try:
        with autopay_pause.sending() as allowed:
            if not allowed:
                return
            created = stripe_api.create_payment_intent(
                intent_params(attempt, event, attempt.lot.label), idempotency_key=key
            )
    except stripe_api.StripeError as exc:
        if exc.status == 0 or exc.status >= 500 or exc.status == 429:
            return  # no answer: asked again on the next run (same key)
        if exc.object_id and _bind(checkout, exc.object_id):
            _read_back(attempt, fallback=exc.decline_code or exc.code)
            return
        if exc.status in (401, 403, 409) or exc.code == "idempotency_error":
            # The key's rights or Stripe's own state, not the payer's bank or card
            # (as saved_bank.submit): automatic payments stay on and the payer is not
            # told it failed. The next run looks for the payment, then sends it again.
            flow._alert(
                AlertKind.MISMATCH,
                f"refused-{checkout.pk}",
                lot_id=checkout.lot_id,
                amount=checkout.total_cents,
                detail=f"Stripe refused automatic payment #{checkout.pk} ({attempt.period}): "
                f"{exc.code or 'http_' + str(exc.status)}. It is tried again by itself. If it "
                "keeps failing, check that the portal's Stripe key still works.",
            )
            return
        _failed(attempt, exc.decline_code or exc.code or f"http_{exc.status}")
        return
    pi_id = _id_of(created)
    if not pi_id.startswith("pi_") or not _bind(checkout, pi_id):
        flow._mismatch(checkout, "payment_intent_id")
        return
    _read_back(attempt)


def _bind(checkout: PendingCheckout, pi_id: str) -> bool:
    if checkout.payment_intent_id:
        return checkout.payment_intent_id == pi_id
    try:
        with transaction.atomic():
            PendingCheckout.objects.unscoped("autopay bind").filter(pk=checkout.pk).update(
                payment_intent_id=pi_id
            )
    except IntegrityError:
        return False
    checkout.payment_intent_id = pi_id
    return True


def _read_back(attempt: AutopayAttempt, *, fallback: str = "") -> None:
    checkout = attempt.checkout
    PendingCheckout.objects.unscoped("autopay check").filter(pk=checkout.pk).update(
        last_checked_at=timezone.now()
    )
    try:
        pi = stripe_api.retrieve_payment_intent(checkout.payment_intent_id)
    except stripe_api.StripeError:
        return  # asked again on the next run
    handle(attempt, pi, fallback=fallback)


@internal("autopay outcome")
def handle(attempt: AutopayAttempt, pi: dict, *, fallback: str = "") -> str:
    """Act on the PaymentIntent Stripe reports for an automatic payment. A
    payment is recorded only when Stripe says it succeeded, through the same
    checks and recording as Pay online."""
    checkout = PendingCheckout.objects.get(pk=attempt.checkout_id)
    if checkout.state in (CheckoutState.PAID, CheckoutState.MISMATCH, CheckoutState.FAILED):
        return checkout.state
    meta = pi.get("metadata") or {}
    if (
        pi.get("id") != checkout.payment_intent_id
        or meta.get("pending_checkout") != str(checkout.pk)
        or meta.get("nonce") != checkout.nonce
        or bool(pi.get("livemode")) != checkout.livemode
        or pi.get("amount") != checkout.total_cents
        or pi.get("currency") != "usd"
    ):
        flow._mismatch(checkout, "autopay_intent")
        return checkout.state
    status = pi.get("status")
    if status == "succeeded":
        state_ = flow._from_payment_intent(checkout, pi)
        attempt.checkout.state = state_
        return state_
    if status == "processing":
        if checkout.state != CheckoutState.PROCESSING:
            flow._set_state(checkout, CheckoutState.PROCESSING)
        return checkout.state
    if status in (
        "requires_payment_method",
        "requires_action",
        "requires_confirmation",
        "canceled",
    ):
        error = pi.get("last_payment_error") or {}
        code = (
            (error.get("decline_code") if isinstance(error, dict) else "")
            or (error.get("code") if isinstance(error, dict) else "")
            or fallback
            or str(status)
        )
        _failed(attempt, str(code))
        return CheckoutState.FAILED
    return checkout.state


def _year_goes_on(attempt: AutopayAttempt, st: State) -> bool:
    """False for a yearly payment whose payer now pays monthly, or whose home
    has a sale on record: that year is never tried again (SIR-1102)."""
    return attempt.schedule != ANNUAL or (
        st.schedule == ANNUAL and not _sale_ahead(attempt.account_id)
    )


def _tried_again(attempt: AutopayAttempt, st: State) -> bool:
    """Whether a first soft decline gets its second try (as ``retry_due``): not a month
    a yearly payment has by now either (SIR-502, SIR-511)."""
    return (
        st.status == ON
        and _still_owns(st, attempt)
        and _year_goes_on(attempt, st)
        and not (
            attempt.schedule == MONTHLY
            and covered_by_annual(attempt.account_id, attempt.period, st)
        )
    )


def _is_soft(code: str) -> bool:
    return code in SOFT_DECLINES


@internal("autopay failed")
def _failed(attempt: AutopayAttempt, code: str) -> None:
    """Record a failed automatic payment once; pause after a hard decline or
    the second failure; tell the payers."""
    code = (code or "failed")[:60]
    with transaction.atomic():
        checkout = PendingCheckout.objects.select_for_update().get(pk=attempt.checkout_id)
        if AutopayEvent.objects.filter(attempt=attempt, kind=AutopayEventKind.FAILED).exists():
            return
        if checkout.state not in (CheckoutState.PAID, CheckoutState.FAILED):
            flow._set_state(checkout, CheckoutState.FAILED)
        st = state(attempt.account_id)
        AutopayEvent.objects.create(
            lot_id=attempt.lot_id,
            account_id=attempt.account_id,
            kind=AutopayEventKind.FAILED,
            attempt=attempt,
            payment_method_id=attempt.payment_method_id,
            code=code,
        )
        record_event(
            "payments.autopay_failed",
            actor=None,
            target=checkout,
            metadata={
                "lot_id": attempt.lot_id,
                "account_id": attempt.account_id,
                "checkout_id": checkout.pk,
                "period": attempt.period,
                "try": attempt.try_number,
                "code": code,
            },
        )
        soft = _is_soft(code) and attempt.try_number == 1 and code != "returned"
        # Nothing is promised that ``retry_due`` won't do: not after automatic
        # payments ended (a sale, turned off), nor a year after a switch to
        # monthly or with a sale on record (SIR-1706, SIR-1751).
        retry = soft and _tried_again(attempt, st)
        paused = False
        # "not_sent": the method on file now was never tried, so it stays on.
        if not soft and code != "not_sent" and st.status == ON:
            AutopayEvent.objects.create(
                lot_id=attempt.lot_id,
                account_id=attempt.account_id,
                kind=AutopayEventKind.PAUSED,
                attempt=attempt,
                payment_method_id=attempt.payment_method_id,
                code=code,
            )
            record_event(
                "payments.autopay_paused",
                actor=None,
                target=checkout,
                metadata={
                    "lot_id": attempt.lot_id,
                    "account_id": attempt.account_id,
                    "code": code,
                },
            )
            paused = True
        _email_failure(attempt, checkout, retry=retry, paused=paused)


def payer_emails(
    account_id, user=None, *, still_pays: bool = False, logins: bool = False
) -> set[str] | set[int]:
    """The emails (``logins``: the login ids, for texts) of the owners of one
    ownership account with a sign-in, plus ``user`` (or the person who set up
    its automatic payments). After a sale these are the
    sellers, never the buyers of the home (SIR-1601, SIR-1704); a co-owner who
    left the deed earlier is not one of them (SIR-1702). ``still_pays``: that
    person only while they may pay for the home, or could until its sale."""
    from community.models import Account, AccountContact, ContactKind, Ownership

    with system_access("autopay emails"):
        found = dict(
            Ownership.objects.filter(
                Q(end_date__isnull=True)
                | Q(end_date__gt=timezone.localdate())
                | Q(end_date__gte=F("account__closed_on")),
                account_id=account_id,
                start_date__lte=timezone.localdate(),
                person__user__is_active=True,
            )
            .exclude(end_date=F("start_date"))
            .values_list("person__user_id", "person__user__email")
        )
        if user is None:
            st = state(account_id)
            user = st.method.user if st.method else None
        if user is not None and user.is_active and still_pays:
            lot_id = Account.objects.values_list("lot_id", flat=True).get(pk=account_id)
            until_the_sale = AccountContact.objects.filter(
                account_id=account_id,
                person__user=user,
                kind=ContactKind.AUTHORIZED,
                end_date__gte=F("account__closed_on"),
            )
            if lot_id not in flow.payable_lot_ids(user) and not until_the_sale.exists():
                user = None
        if user is not None and user.is_active:
            found[user.pk] = user.email
    return set(found) if logins else set(found.values())


def _payer_emails(attempt: AutopayAttempt) -> set[str]:
    with system_access("autopay emails"):
        return payer_emails(attempt.account_id, attempt.checkout.user)


def _email_failure(attempt, checkout, *, retry: bool, paused: bool) -> None:
    from comms.notify import send_now

    lot = attempt.lot
    when = _today() + datetime.timedelta(days=RETRY_DAYS)
    if retry:
        next_step = (
            f"We will try once more on {_date_text(when)}. To avoid that, pay now from My "
            "account. If you update your payment method before then, the new one is used "
            "(a higher total may need the board's approval first)."
        )
    elif paused:
        next_step = (
            "Automatic payments are paused for your home until you set up a payment method "
            "again. Please pay now from My account."
        )
    elif not attempt.account.is_active:
        next_step = "The home has been sold since. Please ask the board how to pay what you owe."
        flow._alert(
            AlertKind.AUTOPAY,
            f"failed-after-sale-{attempt.pk}",
            lot_id=attempt.lot_id,
            amount=checkout.base_cents,
            detail=f"An automatic payment for {lot.label} ({attempt.period}) failed after the "
            "home was sold and is not tried again: ask the former owner for what is owed.",
        )
    elif (st := state(attempt.account_id)).status == ON and not _year_goes_on(attempt, st):
        # The year itself is no longer asked for: its months are (SIR-1753). Only
        # while automatic payments are on: turned off, nothing is paid (BUG-004).
        next_step = (
            "This yearly payment is not tried again: each month is paid on its own instead. "
            "Please check My account for any month that is already past due."
        )
    else:
        next_step = "Please pay now from My account, or update your payment method."
    body = "\n".join(
        [
            f"Your automatic payment for {lot.label} didn't go through.",
            "",
            f"  {_attempt_what(attempt)}: {format_cents(checkout.base_cents)}"
            + (
                f" (plus {format_cents(checkout.surcharge_cents)} credit card surcharge)"
                if checkout.surcharge_cents
                else ""
            ),
            "",
            next_step,
            "",
            settings.PORTAL_BASE_URL + reverse("my_account"),
            "",
            f"-- \n{settings.SITE_NAME}",
        ]
    )
    text_payers(attempt.account_id, attempt.checkout.user, key=f"attempt:{attempt.pk}:failed")
    send_now(
        _payer_emails(attempt),
        subject=f"[{short_name()}] Your automatic payment didn't go through",
        body=body,
    )


def text_payers(
    account_id, user=None, *, key: str, about: str = "autopay_failed", still_pays: bool = False
) -> None:
    """The same people as ``payer_emails``, and the home's household members,
    by text, if they chose payment texts (D-TEXT-CHOICES)."""
    from comms import texts

    to = payer_emails(account_id, user, still_pays=still_pays, logins=True)
    to |= texts.household_logins(account_id)
    texts.payment_event(about, user_ids=to, key=key, account_id=account_id)


def _attempt_what(attempt: AutopayAttempt) -> str:
    from community.terms import term_text

    if attempt.schedule == ANNUAL:
        return term_text(f"{{Terms}} for {attempt.period_text} (annual payment)")
    return term_text(f"{{Term}} {attempt.period_text}")


def _date_text(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


# --- The runs --------------------------------------------------------------------------------


@internal("autopay accounts")
def _enrolled_accounts():
    from community.models import Account

    ids = set(AutopayEvent.objects.values_list("account_id", flat=True))
    return list(Account.objects.filter(pk__in=ids).select_related("lot"))


@internal("autopay run")
def charge_due(today: datetime.date | None = None) -> int:
    """On the due day (or within a week after, if a run was missed):

    * once a year, in the payer's month: the annual charge (D47);
    * every month, for everyone: this month's assessment, unless an annual
      charge holds the month. For an annual payer that is a "bridge" month
      before the first yearly payment, or between the end of earlier prepaid
      months and the next yearly payment; credit is used first, so a month
      the credit covers costs nothing. Each month is charged once, whatever
      the schedule (monthly attempts per "YYYY-MM", annual per "YYYY")."""
    today = today or _today()
    from ledger import go_live

    if go_live.before_first_charge(today):
        return 0  # G3 (owner 2026-12-21): nothing is charged before the first portal charge
    dues_days = _open_due_days(today)
    count = 0
    for account in _enrolled_accounts():
        st = state(account.pk)
        if st.status != ON or st.method is None:
            continue
        if st.schedule == ANNUAL and st.annual_month and account.closed_on is None:
            since = st.schedule_since or st.since
            for due_on in [d for d in dues_days if d.month == st.annual_month]:
                # SIR-601: the first month's window opens on the first charge day.
                if since and timezone.localdate(since) > _window_opens(due_on):
                    continue
                if go_live.awaiting_first_charge_date(due_on.replace(day=1)):
                    continue  # D-FIRST-CHARGE-WAITS: nor twelve months nobody posted
                first, through = annual_window(account.pk, _period(due_on))
                if (
                    _charge(
                        account,
                        st,
                        f"{due_on.year:04d}",
                        try_number=1,
                        schedule=ANNUAL,
                        covers_from=first,
                        covers_through=through,
                    )
                    is not None
                ):
                    count += 1
            st = state(account.pk)
            if st.status != ON or st.method is None:
                continue
        # 0.96.0 review BUG-002: a one-time bank payment autopay counted for
        # a month failed after the month's window; charge that month within
        # a week of the failure instead of leaving it unpaid.
        if _late_bank_failure(account, st, today) is not None:
            count += 1
            # The late charge may have paused or cancelled autopay (0.99.0
            # review BUG-001), as the annual charge above may.
            st = state(account.pk)
            if st.status != ON or st.method is None:
                continue
        if _charge_posted_late(account, st, today):
            count += 1
            st = state(account.pk)
        for due_on in dues_days:
            if st.status != ON or st.method is None:
                break  # the month before's charge paused or canceled it
            # Set up after this month's due date: it starts next month (the
            # payer pays what is already due themselves).
            if st.since and timezone.localdate(st.since) > _window_opens(due_on):
                continue
            period = _period(due_on)
            if covered_by_annual(account.pk, period, st):
                continue
            if _charge(account, st, period, try_number=1) is not None:
                count += 1
                st = state(account.pk)
    return count


def _window_closes(due_on: datetime.date) -> datetime.date:
    """The last day the month due on ``due_on`` is charged automatically."""
    return _window_opens(due_on) + datetime.timedelta(days=CHARGE_WINDOW_DAYS)


def _open_due_days(today: datetime.date) -> list[datetime.date]:
    """The due days whose charge window is open on ``today``, oldest first:
    this month's, and last month's when its window runs past the month's end
    (a first charge day or a due day late in the month; #452)."""
    from ledger import go_live

    out = []
    for months_back in (1, 0):
        year, month = _shift(today.year, today.month, -months_back)
        if go_live.period_before_first_charge(year, month):
            continue  # paid as before the portal, never here
        due_on = datetime.date(year, month, _due_day())
        if due_on <= today <= _window_closes(due_on):
            out.append(due_on)
    return out


def _failed_after_window(
    account, due_on: datetime.date, today: datetime.date, charge_ids: set[int]
) -> bool:
    """Whether a one-time bank payment on the account was still on its way
    when the month's charge window closed (so autopay left the month to it)
    and failed after that, within the last week (0.96.0 review BUG-002).
    Only a payment for the month's own charges (``charge_ids``), or a typed
    amount with none chosen, counts: one the owner chose for a fine or
    another month never left this month to it (0.99.0 review BUG-002)."""
    window_end = _window_opens(due_on) + datetime.timedelta(days=CHARGE_WINDOW_DAYS)
    rows = PendingCheckout.objects.unscoped("autopay late bank failure").filter(
        account=account, method="bank", state=CheckoutState.FAILED
    )
    automatic = AutopayAttempt.objects.filter(checkout_id__in=rows.values("pk")).values(
        "checkout_id"
    )
    since = today - datetime.timedelta(days=CHARGE_WINDOW_DAYS)
    for created, failed, chosen in rows.exclude(pk__in=automatic).values_list(
        "created_at", "state_changed_at", "charge_ids"
    ):
        if chosen and not set(chosen) & charge_ids:
            continue
        failed_on = timezone.localdate(failed)
        if timezone.localdate(created) <= window_end < failed_on and failed_on >= since:
            return True
    return False


def _late_bank_failure(account, st: State, today: datetime.date) -> AutopayAttempt | None:
    """This month's (or last month's) charge when its window has passed with
    no automatic charge because a one-time bank payment was on its way, and
    that payment then failed (0.96.0 review BUG-002). One try per month, as
    on the due day; nothing when the month was paid or credit covers it."""
    due_day = _due_day()
    for months_back in (0, 1):
        year, month = _shift(today.year, today.month, -months_back)
        due_on = datetime.date(year, month, due_day)
        # The first portal charge month's window opens on its first charge
        # day (G3; #426 SIR-702), as in the normal run.
        opens = _window_opens(due_on)
        if today <= opens + datetime.timedelta(days=CHARGE_WINDOW_DAYS):
            continue  # still in the window (or not due yet): the normal run
        if st.since and timezone.localdate(st.since) > opens:
            continue  # set up after that month's due date
        period = _period(due_on)
        if covered_by_annual(account.pk, period, st):
            continue
        if AutopayAttempt.objects.filter(account=account, period=period).exists():
            continue
        views, _ = month_amount(
            account.lot_id, account.pk, period, installments=st.pays_installments
        )
        if not _failed_after_window(account, due_on, today, {v.entry.pk for v in views}):
            continue
        attempt = _charge(account, st, period, try_number=1)
        if attempt is not None:
            return attempt
    return None


def _posted_late(account, st: State, today: datetime.date) -> list[tuple[str, datetime.date]]:
    """(period, due day) of the months automatic payments should have charged, whose
    {term} was posted only once their week was over, oldest first. Not one already
    tried, or with the board."""
    from ledger import go_live
    from ledger.models import EntryKind, LedgerEntry
    from payments import autopay_review

    out = {}
    since = timezone.make_aware(
        datetime.datetime.combine(
            today - datetime.timedelta(days=POSTED_LATE_DAYS), datetime.time.min
        )
    )
    # One the payers were told about stays until it is charged or paid.
    told = AutopayEvent.objects.filter(account=account, kind=AutopayEventKind.LATE)
    for entry in LedgerEntry.objects.filter(
        Q(created_at__gte=since) | Q(period__in=told.values("code")),
        account=account,
        kind=EntryKind.ASSESSMENT,
        amount_cents__gt=0,
    ).order_by("period", "pk"):
        if not entry.period:
            continue
        year, month = (int(x) for x in entry.period.split("-"))
        due_on = datetime.date(year, month, _due_day())
        # Posted on the week's last day counts: that day's last run may have been over.
        if not timezone.localdate(entry.created_at) >= _window_closes(due_on) < today:
            continue
        if (
            go_live.period_before_first_charge(year, month)
            or (st.since and timezone.localdate(st.since) > _window_opens(due_on))
            or covered_by_annual(account.pk, entry.period, st)
            or AutopayAttempt.objects.filter(account=account, period=entry.period).exists()
            or autopay_review.standing(account, entry.period) is not None
            or PaymentAlert.objects.filter(key=_late_key(account, st, entry.period)).exists()
        ):
            continue
        out[entry.period] = due_on
    return list(out.items())


@internal("autopay late notice")
def _late_notice(account, period: str) -> AutopayEvent | None:
    """The last notice about this month posted late. Such a month is charged without
    installments, which the next month's charge collects: the two may be sent close
    together, and one still on its way does not lower the other."""
    return (
        AutopayEvent.objects.filter(account=account, kind=AutopayEventKind.LATE, code=period)
        .order_by("-created_at", "-id")
        .first()
    )


def _was_told(notice: AutopayEvent, payer=None) -> bool:
    """An email about it went out (not one refused, held back or never sent); with
    ``payer``, one to the person whose account or card pays (#744)."""
    from comms import bounces
    from comms.models import OutgoingEmail

    sent = OutgoingEmail.objects.filter(about=f"{POSTED_LATE_ABOUT}:{notice.pk}")
    hashes = list(sent.exclude(provider="held").values_list("address_hashes", flat=True))
    email = (getattr(payer, "email", "") or "").strip()
    if not hashes or not email:
        return bool(hashes)
    theirs = bounces.address_hash(email)
    return any(not row or theirs in row.split() for row in hashes)


def _paying(account, st: State):
    """Whoever's card or bank account pays, while they may still pay for the home."""
    user = st.method.user if st.method else None
    if user is None or user.email not in payer_emails(account.pk, still_pays=True):
        return None
    return user


def _late_key(account, st: State, period: str) -> str:
    """The board's item once the payers of this month could not be told; another card or
    bank account set up since starts afresh."""
    return f"late-not-told-{account.pk}-{period}-{st.method.pk if st.method else 0}"


def _late_given_up(account, st: State, period: str) -> bool:
    """Whether the mail service refused the email about this month so often that the board
    is told instead, once (#744). One the message hold keeps is not refused."""
    from comms.models import OutgoingEmail

    notices = AutopayEvent.objects.filter(
        account=account,
        kind=AutopayEventKind.LATE,
        code=period,
        created_at__gte=st.method.created_at,
    )
    refused = reached = 0
    for notice in notices.order_by("-created_at", "-id"):
        about = f"{POSTED_LATE_ABOUT}:{notice.pk}"
        if (
            _was_told(notice, _paying(account, st))
            or OutgoingEmail.objects.filter(about=about, provider="held").exists()
        ):
            break
        refused += 1
        reached += _was_told(notice)
    if refused < LATE_TRIES and reached < LATE_TRIES_REACHED:
        return False
    flow._alert(
        AlertKind.AUTOPAY,
        _late_key(account, st, period),
        lot_id=account.lot_id,
        amount=sum(_late_cost(account, st, period)),
        detail=f"The automatic payment of {account.lot.label} for {_month_text(period)} is not "
        "made: the month was posted late, and the email that must go to the payer first was "
        f"refused {refused} times. Check their email address and ask them to pay this month "
        "themselves.",
    )
    return True


def _late_cost(account, st: State, period: str) -> tuple[int, int]:
    """(amount, surcharge) of the charge for a month posted late, as ``_charge``."""
    base = amount_for(account.lot_id, account.pk, period)[1]
    return base, fees.surcharge(base, _surcharge_method(st.method))


def _charge_posted_late(account, st: State, today: datetime.date) -> bool:
    """Tell the payers about a month posted after its week, and charge it from the day
    they were told, for a week. Told again, with a new day, when that email did not go
    out, the week passed (automatic payments were paused, say) or the amount grew."""
    from payments import opening_hold

    if not account.is_active or _no_real_money():
        return False
    if account.lot_id in opening_hold.waiting_lot_ids():
        return False  # nothing is charged yet, so no day is promised (#652)
    for period, _due_on in _posted_late(account, st, today):
        base, surcharge = _late_cost(account, st, period)
        if base < flow.MIN_CENTS:
            continue  # paid since, or credit or a payment on its way covers it
        notice = _late_notice(account, period)
        if notice is not None and today <= notice.charge_on - datetime.timedelta(days=NOTICE_DAYS):
            continue  # told today
        stands = (
            notice is not None
            and _was_told(notice, _paying(account, st))
            and notice.created_at >= st.method.created_at  # a card set up since: told again
            and today <= notice.charge_on + datetime.timedelta(days=CHARGE_WINDOW_DAYS)
            and base + surcharge <= notice.amount_cents
        )
        if not stands:
            if not _late_given_up(account, st, period):
                _tell_posted_late(account, st, period, today, base, surcharge)
        elif today >= notice.charge_on and _charge(account, st, period, try_number=1) is not None:
            return True  # one a run: it may have paused or canceled them
    return False


def _approved_may_go(account, st: State, review, today: datetime.date) -> bool:
    """A month posted late that the board approved: whether the payers' email still stands.
    Another card or bank account set up since, or an email that never reached its owner:
    they are told again first (#744), unless nothing would be charged on that day."""
    from payments import opening_hold

    period = review.period
    notice = _late_notice(account, period)
    if notice is None:
        return True
    if notice.created_at >= st.method.created_at and _was_told(notice, _paying(account, st)):
        return today >= notice.charge_on
    if today > timezone.localdate(notice.created_at) or notice.created_at < st.method.created_at:
        if (
            not account.is_active
            or _no_real_money()
            or account.lot_id in opening_hold.waiting_lot_ids()
        ):
            return False
        base, surcharge = _late_cost(account, st, period)
        if base < flow.MIN_CENTS:
            return False
        if base + surcharge > max(review.total_cents, review_cents()):
            _grown(account, review, base + surcharge)  # the board looks again, as in ``_charge``
        elif not _late_given_up(account, st, period):
            _tell_posted_late(account, st, period, today, base, surcharge, approved=True)
    return False


def _tell_posted_late(
    account,
    st: State,
    period: str,
    today: datetime.date,
    base: int,
    surcharge: int,
    *,
    approved: bool = False,
) -> None:
    from comms.notify import send_now
    from community.terms import term_text

    charge_on = today + datetime.timedelta(days=NOTICE_DAYS)
    month = _month_text(period)
    lines = [
        term_text(f"The {{term}} for {account.lot.label} for {month} was added to the account ")
        + "after its usual automatic payment day, so it has not been paid yet.",
        "",
        f"  {month}: {charge_text(st.method, base, surcharge)}",
        "",
        f"It will be charged automatically on {_date_text(charge_on)}. Nothing is charged for "
        "it if you pay it on My account, or turn automatic payments off there, before then.",
    ]
    if base + surcharge > review_cents() and not approved:
        lines += ["", "The board approves an amount this large first, so it may be charged later."]
    lines += ["", settings.PORTAL_BASE_URL + reverse("my_account"), ""]
    with transaction.atomic():
        notice = AutopayEvent.objects.create(
            lot_id=account.lot_id,
            account=account,
            kind=AutopayEventKind.LATE,
            code=period,
            charge_on=charge_on,
            amount_cents=base + surcharge,
        )
        record_event(
            "payments.autopay_late_notice",
            actor=None,
            target=account,
            metadata={
                "lot_id": account.lot_id,
                "account_id": account.pk,
                "period": period,
                "amount_cents": base + surcharge,
            },
        )
        send_now(
            payer_emails(account.pk, still_pays=True),
            about=(POSTED_LATE_ABOUT, notice.pk),
            subject=f"[{short_name()}] An automatic payment for {month} is coming up",
            body="\n".join([*lines, f"-- \n{settings.SITE_NAME}"]),
        )


def _still_owns(st: State, row) -> bool:
    """Whether the enrolment on now is the one ``row`` (an attempt or a board
    review) was made under. Set up again after the month's due date, automatic
    payments start with the next one, as ``charge_due`` has it (stand-in
    SIR-516, SIR-519). What counts is the moment the row was made, never
    today's due day or the payer's month now: moving either later or earlier
    never drops a row they were told about, nor hands one to a set-up made
    since (SIR-520, catch-up #461)."""
    if not st.since or st.since <= row.created_at:
        return True
    if row.schedule == ANNUAL:
        return False
    # Cancelled and set up again on the same day, by the month's due day: the
    # new set-up pays this month too, so the row is its own (SIR-519).
    since = timezone.localdate(st.since)
    year, month = (int(x) for x in row.period.split("-"))
    # The first portal charge month opens on its first charge day (SIR-523).
    # The due day of that moment, not today's: moving it earlier since then dropped
    # the second try (catch-up #468 SIR-3507).
    opens = _window_opens(datetime.date(year, month, _due_day(row.created_at)))
    return since == timezone.localdate(row.created_at) and since <= opens


def _before_first_charge(now) -> bool:
    """G3: no automatic payment is sent before the first portal charge, not a
    retry, an approved one or a resend either."""
    from ledger import go_live

    return go_live.before_first_charge(timezone.localdate(now)) is not None


@internal("autopay retries")
def retry_due(now=None) -> int:
    """One more try, three days after a soft decline, while automatic
    payments are still on (on the same schedule) and something is still
    owed."""
    from payments import autopay_review

    now = now or timezone.now()
    if _before_first_charge(now):
        return 0
    count = 0
    for failure in AutopayEvent.objects.filter(
        kind=AutopayEventKind.FAILED,
        attempt__try_number=1,
        created_at__lte=now - datetime.timedelta(days=RETRY_DAYS),
        # Or longer ago, when the board took its time over the amount (SIR-5302).
        created_at__gte=now
        - datetime.timedelta(days=RETRY_DAYS + CHARGE_WINDOW_DAYS * 2 + autopay_review.REVIEW_DAYS),
    ).select_related("attempt", "account__lot"):
        if not _is_soft(failure.code) or not _second_try_open(failure, now):
            continue
        attempt = failure.attempt
        st = state(failure.account_id)
        if st.status != ON or st.method is None:
            continue
        if not _still_owns(st, attempt):
            continue
        if attempt.schedule == ANNUAL and (st.schedule != ANNUAL or _year_waits(attempt)):
            continue
        if attempt.schedule == MONTHLY and covered_by_annual(
            attempt.account_id, attempt.period, st
        ):
            continue
        if (
            _charge(
                failure.account,
                st,
                attempt.period,
                try_number=2,
                schedule=attempt.schedule,
                covers_from=attempt.covers_from,
                covers_through=attempt.covers_through,
            )
            is not None
        ):
            count += 1
    return count


def _year_waits(charge) -> bool:
    """A yearly charge (an attempt or a review) waits while no month posts by itself
    (D-FIRST-CHARGE-WAITS), also its second try and one sent again (#822)."""
    from ledger import go_live

    return charge.schedule == ANNUAL and go_live.awaiting_first_charge_date(
        datetime.date.fromisoformat(f"{charge.covers_from}-01")
    )


@internal("autopay approved")
def charge_approved(now=None) -> int:
    """Charges the board approved (D47): charged on the next run, once (the
    same attempt rows and idempotency keys as on the due day), while
    automatic payments are still on with the same schedule."""
    from payments import autopay_review

    now = now or timezone.now()
    if _before_first_charge(now):
        return 0
    count = 0
    for review in autopay_review.approved_uncharged(now):
        account = review.account
        st = state(account.pk)
        if st.status != ON or st.method is None:
            continue
        if not _still_owns(st, review):
            continue  # approved for an enrolment since cancelled (SIR-521)
        if review.schedule == ANNUAL and (
            st.schedule != ANNUAL
            # Approved for the month chosen before: nothing is charged now. The
            # approval of the year's amount still stands when the new month comes.
            or (st.schedule_since is not None and review.created_at < st.schedule_since)
        ):
            continue
        if _year_waits(review):
            continue  # approved, but no month is charged by itself yet
        if review.schedule == MONTHLY and (
            covered_by_annual(account.pk, review.period, st)
            or not _approved_may_go(account, st, review, _today())
        ):
            continue
        if (
            _charge(
                account,
                st,
                review.period,
                try_number=1,
                schedule=review.schedule,
                covers_from=review.covers_from,
                covers_through=review.covers_through,
            )
            is not None
        ):
            count += 1
    return count


@internal("autopay poll")
def poll_attempts(now=None) -> int:
    """Automatic payments Stripe has not finished with: bank payments still
    processing (asked every few hours), and charges Stripe did not answer
    about (asked again with the same idempotency key, after looking for the
    PaymentIntent first, so nothing is ever charged twice). Also: a bank
    payment returned after it was recorded pauses automatic payments.
    However old: one that could not be looked at for a month (a refused key) still gets its
    end once that works again, and the board is told meanwhile (#516 BUG-003)."""
    now = now or timezone.now()
    count = 0
    for attempt in AutopayAttempt.objects.filter(
        checkout__state__in=[CheckoutState.OPEN, CheckoutState.PROCESSING],
    ).select_related("checkout", "lot"):
        checkout = attempt.checkout
        last = checkout.last_checked_at
        try:
            if checkout.state == CheckoutState.PROCESSING:
                if last and now - last < datetime.timedelta(hours=RECHECK_HOURS):
                    continue
                _read_back(attempt)
            elif checkout.created_at < now - datetime.timedelta(minutes=AMBIGUOUS_MINUTES):
                if checkout.payment_intent_id:
                    _read_back(attempt)
                else:
                    _resolve_unanswered(attempt, now)
            else:
                continue
        except Exception as exc:  # one account's problem never stops the others
            logger.warning(
                "payments.autopay_poll_failed",
                extra={"attempt": attempt.pk, "error": type(exc).__name__},
            )
        else:
            count += 1
        _stuck(attempt, now)
    _returned_payments()
    return count


def _stuck(attempt: AutopayAttempt, now) -> None:
    """Stripe has not settled an automatic payment for weeks (or never
    answered): the board checks it in the Stripe dashboard, as for Pay
    online (sync.poll_processing)."""
    from payments.sync import PROCESSING_DAYS

    checkout = PendingCheckout.objects.get(pk=attempt.checkout_id)
    if checkout.state not in (CheckoutState.OPEN, CheckoutState.PROCESSING):
        return
    if checkout.created_at >= now - datetime.timedelta(days=PROCESSING_DAYS):
        return
    flow._alert(
        AlertKind.MISMATCH,
        f"stuck-{checkout.pk}",
        lot_id=checkout.lot_id,
        amount=checkout.total_cents,
        ref=checkout.payment_intent_id or "",
        detail=f"Automatic payment #{checkout.pk} ({attempt.period}) has not been settled by "
        f"Stripe for over {PROCESSING_DAYS} days. Check it in the Stripe dashboard.",
    )


SEARCH_PAGES = 20  # pages of 100 payments read when looking for an unanswered charge


def _resolve_unanswered(attempt: AutopayAttempt, now) -> None:
    """Stripe did not answer when the charge was sent. Look for the
    PaymentIntent it may have made; if there is none, send it again (the
    same idempotency key while Stripe still keeps it)."""
    from payments import autopay_pause, opening_hold

    checkout = attempt.checkout
    event = _method_event(attempt)
    if event is None:
        _failed(attempt, "no_payment_method")
        return
    since = int(checkout.created_at.timestamp()) - 300
    params = {"customer": event.customer_id, "created": {"gte": since}, "limit": 100}
    for _ in range(SEARCH_PAGES):
        page = stripe_api.list_payment_intents(params)
        found = [pi for pi in page.get("data") or [] if isinstance(pi, dict)]
        for pi in found:
            meta = pi.get("metadata") or {}
            if (
                meta.get("pending_checkout") == str(checkout.pk)
                and meta.get("nonce") == checkout.nonce
            ):
                if _bind(checkout, _id_of(pi)):
                    _read_back(attempt)
                return
        if not page.get("has_more"):
            break
        if not found:
            return  # an answer that can't be followed: nothing is sent again on it
        params = {**params, "starting_after": _id_of(found[-1])}
    else:
        return  # not every payment was read: never sent twice on half a search
    still_due, owed = _still_due(attempt, now)
    if not still_due:
        _not_sent(attempt, owed, timezone.localdate(now))
        return
    if _before_first_charge(now) or _year_waits(attempt):
        return  # G3: looked for above, but nothing new is sent before the day
    if autopay_pause.paused_now():
        return  # nor while the board paused them; no retry is promised either (#457 BUG-003)
    if opening_hold.holds(attempt.lot_id):
        return  # nor while the opening balance waits (#652)
    if state(attempt.account_id).method.payment_method_id != attempt.payment_method_id:
        # The payer changed the method since. The month is still owed: a failed
        # try, so they are told and the retry charges the new method (stand-in
        # SIR-501).
        _failed(attempt, "not_sent")
        return
    late = checkout.created_at < now - datetime.timedelta(hours=REPOST_HOURS)
    _submit(attempt, late=late)


def _still_due(attempt: AutopayAttempt, now) -> tuple[bool, int]:
    """(whether a charge Stripe never received may still be sent, what its
    months still owe). A pause or
    the first charge day can hold it for days, and by then the owner may have
    paid it themselves, stopped automatic payments (set up again since counts
    as stopped, ``_still_owns``) or sold; after the charge window they are
    told to pay it (stand-in SIR-1401). A changed method is still due: the
    caller charges the new one."""
    st = state(attempt.account_id)
    account = attempt.account
    if attempt.schedule == ANNUAL:
        _views, owed = annual_amount(
            attempt.lot_id, attempt.account_id, attempt.covers_from, attempt.covers_through
        )
    else:
        _views, owed = month_amount(
            attempt.lot_id,
            attempt.account_id,
            attempt.period,
            installments=st.pays_installments
            and _late_notice(attempt.account_id, attempt.period) is None,
        )
    due = (
        _may_still_send(attempt, now)
        and st.status == ON
        and st.method is not None
        and _still_owns(st, attempt)
        and not (attempt.schedule == ANNUAL and st.schedule != ANNUAL)
        and st.method.user is not None
        and attempt.lot_id in flow.payable_lot_ids(st.method.user)
        and (account.closed_on is None or (account.is_active and attempt.schedule != ANNUAL))
        and owed >= attempt.checkout.base_cents
    )
    return due, owed


def _may_still_send(attempt: AutopayAttempt, now) -> bool:
    """A week from the due day, as owners are told, for a charge made in that
    week (SIR-1555); a week from its own day for a later one (a second try,
    one the board approved, a bank payment that failed after the week)."""
    first = attempt.covers_from if attempt.schedule == ANNUAL else attempt.period
    year, month = (int(x) for x in first.split("-"))
    closes = _window_closes(datetime.date(year, month, _due_day()))
    if attempt.created_at < now - datetime.timedelta(days=CHARGE_WINDOW_DAYS):
        return False
    in_its_week = attempt.try_number == 1 and timezone.localdate(attempt.created_at) <= closes
    return not in_its_week or timezone.localdate(now) <= closes


def _on_its_way(attempt: AutopayAttempt) -> int:
    """What one-time bank payments still processing will pay of the months of
    an automatic payment closed unsent (SIR-1654)."""
    from ledger import allocation, prepaid_gap
    from payments import bank_status

    if not _is_current(attempt.lot_id, attempt.account_id):
        return 0
    pending = bank_status.one_time_processing(attempt.lot_id)
    if not pending:
        return 0
    months = {attempt.period}
    if attempt.schedule == ANNUAL:
        months = set(
            periods_between(
                attempt.covers_from,
                attempt.covers_through or _add(attempt.covers_from, ANNUAL_MONTHS - 1),
            )
        )
    open_now = allocation.open_charges(attempt.lot_id, account=attempt.account_id)
    if attempt.schedule == ANNUAL:  # and what a raise left of the months before
        earlier = prepaid_gap.left_by_a_rise(attempt.account_id, open_now, attempt.covers_from)
        months |= {v.entry.period for v in earlier}
    views = [
        v
        for v in open_now
        if v.entry.kind == "assessment" and v.entry.period in months and not v.reversed
    ]
    on_the_way = allocation.on_the_way_to(
        attempt.lot_id, pending, [v.entry.pk for v in views], account=attempt.account_id
    )
    return min(max(on_the_way, 0), sum(v.open_cents for v in views))


def _owed_now(attempt: AutopayAttempt, owed: int, today: datetime.date) -> int:
    """What the owner has to pay themselves after an automatic payment was
    closed unsent: the month, or of a yearly one only its months due so far
    (SIR-1651). Its later months, and one whose week is still open, are
    charged monthly again while automatic payments are on."""
    if attempt.schedule != ANNUAL:
        return owed
    through = min(
        attempt.covers_through or _add(attempt.covers_from, ANNUAL_MONTHS - 1), _period(today)
    )
    st = state(attempt.account_id)
    if st.status == ON and st.method is not None:
        for due_on in _open_due_days(today):
            if not (st.since and timezone.localdate(st.since) > _window_opens(due_on)):
                through = min(through, _add(_period(due_on), -1))
    if today < datetime.date(today.year, today.month, _due_day()):
        through = min(through, _add(_period(today), -1))  # this month isn't due yet
    if through < attempt.covers_from:
        return 0
    return annual_amount(attempt.lot_id, attempt.account_id, attempt.covers_from, through)[1]


def _not_sent_words(attempt: AutopayAttempt, owed: int, on_its_way: int) -> str:
    """The board's alert. After a sale it is the seller who owes it, not the
    owner now (SIR-1653)."""
    from community.models import Account

    account = Account.objects.get(pk=attempt.account_id)
    yearly = attempt.schedule == ANNUAL
    words = (
        f"{'A yearly' if yearly else 'An'} automatic payment for {attempt.lot.label} "
        f"({attempt.period}) never reached Stripe and is no longer sent."
    )
    if account.is_active:
        who, how = "the owner", "on My account"
        if yearly and state(attempt.account_id).status == ON:
            words += " Its coming months are charged monthly instead."
    else:
        who, how = "the former owner", "(the home has been sold since)"
    if owed >= flow.MIN_CENTS:
        due = " for its months due so far" if yearly else ""
        words += f" {format_cents(owed)} is still owed{due}: ask {who} to pay it {how}."
    if on_its_way:
        words += (
            f" A bank payment of {format_cents(on_its_way)} for it is still processing: if that "
            f"fails, ask {who} to pay it {how}."
        )
    return words


def _not_sent(attempt: AutopayAttempt, owed: int, today: datetime.date | None = None) -> None:
    """Close a charge Stripe never received and that is no longer sent: not a
    decline, so no failure email and the home's automatic payments go on. Its
    month gets no second automatic try, so the board is told when some of it
    is still owed."""
    checkout = attempt.checkout
    flow._set_state(checkout, CheckoutState.EXPIRED)
    owed = _owed_now(attempt, owed, today or _today())
    on_its_way = _on_its_way(attempt)
    if owed >= flow.MIN_CENTS or on_its_way:
        flow._alert(
            AlertKind.AUTOPAY,
            f"not-sent-{checkout.pk}",
            lot_id=attempt.lot_id,
            amount=owed or on_its_way,
            detail=_not_sent_words(attempt, owed, on_its_way),
        )
    record_event(
        "payments.autopay_not_sent",
        actor=None,
        target=checkout,
        metadata={
            "lot_id": attempt.lot_id,
            "account_id": attempt.account_id,
            "checkout_id": checkout.pk,
            "period": attempt.period,
            "amount_cents": checkout.total_cents,
        },
    )


def _returned_payments() -> None:
    from payments.models import EventKind, StripeEvent

    for ev in StripeEvent.objects.filter(
        kind=EventKind.RETURNED, payment__checkout__autopay_attempt__isnull=False
    ).select_related("payment__checkout__autopay_attempt"):
        attempt = ev.payment.checkout.autopay_attempt
        if not AutopayEvent.objects.filter(attempt=attempt, kind=AutopayEventKind.FAILED).exists():
            _failed(attempt, "returned")


@internal("autopay setups poll")
def poll_setups(now=None) -> int:
    """Set-ups the payer did not come back from, and bank accounts waiting
    for verification."""
    now = now or timezone.now()
    count = 0
    for setup in AutopaySetup.objects.filter(
        state__in=[SetupState.OPEN, SetupState.WAITING],
        session_id__isnull=False,
        created_at__gte=now - datetime.timedelta(days=14),
    ):
        check_setup(setup, now=now)
        count += 1
    return count


def run(now=None) -> int:
    """The hourly task: nothing unless the "autopay" feature is on, online
    payments are on and Stripe is set up on this server."""
    if not autopay_enabled():
        return 0
    today = timezone.localdate(now) if now else _today()
    now = now or timezone.now()
    from payments import autopay_pause as pause
    from payments import autopay_review

    count = poll_attempts(now)
    autopay_review.expire_due(now)
    if pause.paused():
        # G6: the board paused every automatic payment; payments already
        # sent are still followed (poll_attempts), nothing new is charged.
        return count
    from payments import opening_hold

    if opening_hold.held(today):
        return count  # #652: until the opening balances are loaded, a credit isn't known
    count += charge_due(today)
    count += charge_approved(now)
    count += retry_due(now)
    _tell_lapsed(now)
    return count


# --- What payers and the board see ---------------------------------------------------------


@internal("autopay next date")
def next_charge(account) -> tuple[datetime.date, int, int] | None:
    """(date, amount, surcharge) of the next automatic charge, or None when
    automatic payments are not on. The amount is 0 when credit covers it.
    Annual: the next yearly charge, or a monthly "bridge" charge before it."""
    nxt = next_charge_kind(account)
    return nxt[1:] if nxt else None


@internal("autopay next date")
def next_charge_kind(account) -> tuple[str, datetime.date, int, int] | None:
    """(MONTHLY or ANNUAL, date, amount, surcharge) of the next charge."""
    nxt = _next_with_due_day(account)
    return nxt[:4] if nxt else None


def _next_with_due_day(account) -> tuple[str, datetime.date, int, int, datetime.date] | None:
    """``next_charge_kind`` and the due day it is for: a charge of last month
    whose week is still open is made today, for last month (SIR-1605)."""
    st = state(account.pk)
    if st.status != ON or st.method is None:
        return None
    monthly = _next_monthly(account, st)
    if monthly and account.closed_on is not None and monthly[0] >= account.closed_on:
        monthly = None  # sold by then: automatic payments end with the sale
    if st.schedule != ANNUAL:
        return (MONTHLY, *monthly) if monthly else None
    annual = _next_annual(account, st)
    if monthly and (
        annual is None or (_period(monthly[3]) < _period(annual[3]) and monthly[1] > 0)
    ):
        return (MONTHLY, *monthly)
    return (ANNUAL, *annual) if annual else None


def _next_monthly(account, st: State) -> tuple[datetime.date, int, int, datetime.date] | None:
    """``_next_usual``, or a month posted late when that is charged first."""
    usual = _next_usual(account, st)
    today = _from_day()
    late = []
    for period, due_on in _posted_late(account, st, today):
        base, surcharge = _late_cost(account, st, period)
        if base < flow.MIN_CENTS:
            continue
        notice = _late_notice(account, period)
        when = today + datetime.timedelta(days=NOTICE_DAYS)
        if notice is not None and today <= notice.charge_on + datetime.timedelta(
            days=CHARGE_WINDOW_DAYS
        ):
            when = max(notice.charge_on, today)
        late.append((when, base, surcharge, due_on))
    first = min(late, default=None, key=lambda row: row[0])  # not always the older month
    if first is not None and (usual is None or first[0] <= usual[0]):
        return first
    return usual


def _next_usual(account, st: State) -> tuple[datetime.date, int, int, datetime.date] | None:
    """(date, amount, surcharge, due day) of the next month's assessment that
    is charged monthly (not held by an annual charge): this month's while it
    can still be charged and the board did not decline it, else the first such
    month after."""
    from payments import autopay_review

    today = _from_day()
    due_day = _due_day()
    due_on = datetime.date(today.year, today.month, due_day)
    # Last month's first while its week is still open (SIR-1508).
    for due in [d for d in _open_due_days(today) if d < due_on.replace(day=1)] + [due_on]:
        opens = _window_opens(due)
        period = _period(due)
        chargeable = (
            today <= opens + datetime.timedelta(days=CHARGE_WINDOW_DAYS)
            and not (st.since and timezone.localdate(st.since) > opens)
            and not AutopayAttempt.objects.filter(account=account, period=period).exists()
            and not covered_by_annual(account.pk, period, st)
            and autopay_review.status(autopay_review.standing(account, period))
            not in (autopay_review.DECLINED, autopay_review.EXPIRED)
        )
        if not chargeable:
            continue
        view, base = amount_for(account.lot_id, account.pk, period)
        posted = (
            view is not None or _posted(account, period)  # posted and already paid or covered
        )
        if not posted:
            base = _monthly_after_credit(account, _monthly_cents(period))
        if st.pays_installments:
            base = _with_installments(account, period, 0 if posted else _monthly_cents(period))
        if view is not None or not posted or (st.pays_installments and base > 0):
            if due < due_on and base <= 0:
                continue  # already paid: the next one is this month's
            when = max(due, today)
            return when, base, fees.surcharge(base, _surcharge_method(st.method)), due
    for months in range(1, 25):
        year, month = _shift(due_on.year, due_on.month, months)
        when = datetime.date(year, month, due_day)
        if covered_by_annual(account.pk, _period(when), st):
            continue
        if st.pays_installments:
            base = _with_installments(account, _period(when), _monthly_cents(_period(when)))
        else:
            base = _monthly_after_credit(account, _monthly_cents(_period(when)))
        return when, base, fees.surcharge(base, _surcharge_method(st.method)), when
    return None


def _with_installments(account, period: str, unposted_dues: int) -> int:
    """The monthly charge for ``period`` with installments included: the
    month's {term} (open, or ``unposted_dues`` when not posted yet) and the
    installments ``installment_amount`` names, less credit."""

    view = _assessment(account.lot_id, account.pk, period)
    dues = view.open_cents if view is not None else unposted_dues
    views, ahead = installment_amount(account.lot_id, account.pk, period)
    targets = views + ([view] if view is not None else [])
    credit = _credit_and_on_the_way(account.lot_id, account.pk, targets)
    return max(dues + sum(v.open_cents for v in views) + ahead - credit, 0)


def _window_opens(due_on: datetime.date) -> datetime.date:
    """When the month's charge window opens: its due day, or the portal's
    first charge day when that falls later in the same month (G3; release
    stand-in SIR-502: otherwise the first month's window could close before
    the portal took any money, and it would never be charged)."""
    from ledger import go_live

    first = go_live.first_charge_on()
    if first is not None and (first.year, first.month) == (due_on.year, due_on.month):
        return max(due_on, first)
    return due_on


def _from_day() -> datetime.date:
    """Today, or the portal's first charge day while it is still ahead (G3):
    the next automatic payment is never shown before it."""
    from ledger import go_live

    return go_live.before_first_charge(_today()) or _today()


def next_annual_date(account, st: State) -> datetime.date | None:
    """The day of the next yearly payment: its due day, or today while the
    week after it is open."""
    due_on = _next_annual_due(account, st)
    return max(due_on, _from_day()) if due_on else None


def _next_annual_due(account, st: State) -> datetime.date | None:
    """The due day of the payer's month: this year's while it can still be
    charged (not charged yet, schedule chosen before it, not declined, expired
    or closed at the board's review), else next year's. The board's answer is for
    the year's payment: another month chosen afterwards does not ask again, and
    the months until next year's payment are charged monthly."""
    if not st.annual_month or account.closed_on is not None:
        return None  # none is made once a sale is on record
    from payments import autopay_review

    today = _from_day()
    due_day = _due_day()
    since = st.schedule_since or st.since
    stopped = autopay_review.stopped_years(account.pk)
    # Last December's while its week is still open in January (SIR-1508).
    last = [d for d in _open_due_days(today) if d.year < today.year and d.month == st.annual_month]
    for due_on in [*last, datetime.date(today.year, st.annual_month, due_day)]:
        opens = _window_opens(due_on)
        usable = (
            today <= opens + datetime.timedelta(days=CHARGE_WINDOW_DAYS)
            and not (since and timezone.localdate(since) > opens)
            and f"{due_on.year:04d}" not in stopped
            and not AutopayAttempt.objects.filter(
                account=account, period=f"{due_on.year:04d}"
            ).exists()
            and autopay_review.status(autopay_review.standing(account, f"{due_on.year:04d}"))
            not in (autopay_review.DECLINED, autopay_review.EXPIRED)
        )
        if usable:
            return due_on
    return datetime.date(today.year + 1, st.annual_month, due_day)


def _next_annual(account, st: State) -> tuple[datetime.date, int, int, datetime.date] | None:
    due_on = _next_annual_due(account, st)
    if due_on is None:
        return None
    when = max(due_on, _from_day())
    first, through = annual_window(account.pk, _period(due_on))
    spent = _dues_before(account, _period(due_on))
    _views, base = annual_amount(account.lot_id, account.pk, first, through, spent=spent)
    base += _rise_to_come(account, st, _period(due_on))
    return when, base, fees.surcharge(base, _surcharge_method(st.method)), due_on


@internal("autopay prepaid")
def prepaid_through(account) -> datetime.date | None:
    """The last month the account's money already pays for (posted
    assessments all paid, then whole months of credit at today's amount),
    or None when this month's assessment is not paid."""
    from ledger import allocation

    latest = None
    for view in allocation.charges(account.lot_id, open_only=False, account=account.pk):
        entry = view.entry
        if entry.kind != "assessment" or view.reversed or entry.reverses_id or not entry.period:
            continue
        if view.open_cents > 0:
            return None
        if latest is None or entry.period > latest:
            latest = entry.period
    today = _today()
    if latest is None:
        year, month = _shift(today.year, today.month, -1)
    else:
        year, month = (int(x) for x in latest.split("-"))
    credit = allocation.free_credit(account.lot_id, account=account.pk)
    # Whole months of credit, each at the amount in effect for it (D149).
    for _ in range(120):
        nxt = _shift(year, month, 1)
        monthly = _monthly_cents("{:04d}-{:02d}".format(*nxt))
        if monthly <= 0 or credit < monthly:
            break
        credit -= monthly
        year, month = nxt
    last = datetime.date(year, month, 1)
    if last < today.replace(day=1):
        return None
    return last


def _posted(account, period: str) -> bool:
    from ledger.models import LedgerEntry

    return LedgerEntry.objects.filter(
        account_id=account.pk, kind="assessment", period=period
    ).exists()


def _monthly_after_credit(account, monthly: int) -> int:

    from ledger import allocation

    left = allocation.left_of_next(account.lot_id, account.pk, monthly)
    free = allocation.free_credit(account.lot_id, account=account.pk)
    on_the_way = _credit_and_on_the_way(account.lot_id, account.pk) - free
    return max(left - on_the_way, 0)


def _still_to_pay(attempt: AutopayAttempt, st: State) -> int:
    """What a second try of this attempt would charge, before any fee (as ``_charge``)."""
    lot_id, account_id = attempt.lot_id, attempt.account_id
    if attempt.schedule == ANNUAL:
        return annual_amount(lot_id, account_id, attempt.covers_from, attempt.covers_through)[1]
    if st.pays_installments and _late_notice(account_id, attempt.period) is None:
        return month_amount(lot_id, account_id, attempt.period, installments=True)[1]
    return amount_for(lot_id, account_id, attempt.period)[1]


def _retry_on(st: State) -> datetime.date | None:
    failure = st.last_failure or st.earlier_failure
    if failure is None or failure.attempt is None or failure.attempt.try_number != 1:
        return None
    if not _is_soft(failure.code):
        return None
    if not _tried_again(failure.attempt, st):
        return None
    if not _second_try_open(failure):
        return None  # past the retry window (retry_due's)
    if AutopayAttempt.objects.filter(
        account_id=failure.account_id, period=failure.attempt.period, try_number=2
    ).exists():
        return None
    base = _still_to_pay(failure.attempt, st)
    if base < flow.MIN_CENTS:
        return None  # paid by hand since: nothing is tried again (SIR-5953)
    from payments import autopay_review

    review = AutopayReview.objects.filter(
        account_id=failure.account_id, period=failure.attempt.period
    ).first()
    since = review is not None and review.created_at > failure.created_at
    if since and autopay_review.status(review) != autopay_review.APPROVED:
        return None  # the board's review says what happens next (SIR-5403)
    # As ``_charge``: more than the board approved, or than needs no review, goes to it
    # first, so no day is promised (SIR-5954, SIR-503). A review declined, closed or
    # still waiting approves nothing (SIR-512).
    approved = autopay_review.status(review) == autopay_review.APPROVED
    most = max(review_cents(), review.total_cents if approved else 0)
    if st.method and base + fees.surcharge(base, _surcharge_method(st.method)) > most:
        return None
    due = timezone.localdate(failure.created_at) + datetime.timedelta(days=RETRY_DAYS)
    return max(due, _today())


def _account(account):
    from community.models import Account

    if isinstance(account, Account):
        return account
    with system_access("autopay account"):
        return Account.objects.filter(pk=account).first()


ON_HOLD_LINE = (
    "Automatic payments are on hold right now, so this is not being paid automatically. If you "
    "pay it yourself, it is not charged again."
)


@internal("autopay: nothing is charged now")
def on_hold(lot_id: int) -> bool:
    """Whether nothing is charged for this home whatever its set-up: the board paused every
    automatic payment, a restore holds them, the opening balances are still to load, or
    setup mode holds real money."""
    from payments import autopay_pause, opening_hold

    return autopay_pause.paused() or opening_hold.holds(lot_id) or _no_real_money()


@internal("autopay statement")
def describe_for_statement(account) -> str | None:
    """One sentence for the monthly statement email (an Account or its id):
    when and how the next assessment is paid automatically, or that
    automatic payments are paused; None when they are not set up (or the
    feature is off)."""
    account = _account(account)
    if account is None or not autopay_enabled():
        return None
    st = state(account.pk)
    if st.status == OFF or st.method is None:
        return None
    if st.status == PAUSED:
        return (
            "Automatic payments are paused because a payment didn't go through. Please pay "
            "from My account and set up your payment method again to restart them."
        )
    if on_hold(account.lot_id):
        return ON_HOLD_LINE
    retry_on = _retry_on(st)
    if retry_on is not None:
        return (
            f"Your last automatic payment didn't go through; we will try again on "
            f"{_date_text(retry_on)} from your {st.label}."
        )
    review = _waiting_review(account)
    if review is not None:
        if review.schedule == ANNUAL:
            return (
                f"Your annual automatic payment of {format_cents(review.total_cents)} is "
                "waiting for the board's review."
            )
        return (
            f"Your automatic payment of {format_cents(review.total_cents)} is waiting for "
            "the board's review."
        )
    nxt = next_charge_kind(account)
    if nxt is None:
        return None
    kind, when, base, surcharge = nxt
    if st.schedule == ANNUAL:
        annual = _describe_annual(account, kind, when, base, surcharge)
        if annual:
            return annual
    if base <= 0:
        return (
            f"Your credit on account covers the assessment due {_date_text(when)}, so nothing "
            "will be charged automatically then."
        )
    text = f"This will be paid automatically on {_date_text(when)} from your {st.label}"
    if surcharge:
        return text + f" (card surcharge {format_cents(surcharge)} included)."
    return text + "."


@internal("autopay statement")
def statement_line(account) -> tuple[str, int] | None:
    """(``describe_for_statement``, what of the amount due now the owner still has to pay):
    0 when automatic payments cover it; -1 when they can't be counted on now (paused, on
    hold, a payment tried again, a review waiting), so everything due is asked for as before. None
    when they are not set up."""
    account = _account(account)
    text = describe_for_statement(account)
    if text is None:
        return None
    st = state(account.pk)
    if text == ON_HOLD_LINE or st.status == PAUSED or _retry_on(st) is not None:
        return text, -1
    if _waiting_review(account) is not None:
        return text, -1
    short = shortfall(account.lot_id)
    if short is None:
        return text, 0
    left = short["left_cents"]
    if short["next_cents"] <= 0 or short["annual"] or st.schedule == ANNUAL:
        return text, left
    return (
        f"{format_cents(short['next_cents'])} will be paid automatically on "
        f"{_date_text(short['when'])} from your {st.label}.",
        left,
    )


@internal("autopay retry")
def retry_cents(lot_id: int) -> int:
    """What the second try of a failed automatic payment will pay in a few days (before
    any fee); 0 when none is planned or nothing is charged now."""
    account = _current_account(lot_id) if autopay_enabled() else None
    if account is None:
        return 0
    st = state(account.pk)
    if st.status != ON or _retry_on(st) is None or on_hold(lot_id):
        return 0
    return _still_to_pay((st.last_failure or st.earlier_failure).attempt, st)


@internal("autopay retry: the charges it pays")
def retry_pays(lot_id: int, open_cents: dict[int, int]) -> int:
    """How much of ``open_cents`` (charge id -> what is open) the second try will pay: never
    a fee or an older month it leaves out, nor months not charged yet."""
    total = retry_cents(lot_id)
    if not total:
        return 0
    account = _current_account(lot_id)
    st = state(account.pk)
    attempt = (st.last_failure or st.earlier_failure).attempt
    if attempt.schedule == ANNUAL:
        views, _cents = annual_amount(
            lot_id, account.pk, attempt.covers_from, attempt.covers_through
        )
    else:  # as ``_still_to_pay``: a month posted late is charged without installments
        alone = _late_notice(account, attempt.period) is not None
        views, _cents = month_amount(
            lot_id, account.pk, attempt.period, installments=st.pays_installments and not alone
        )
    from ledger import allocation
    from payments import bank_status

    targets = [v.entry.pk for v in views if open_cents.get(v.entry.pk)]
    left = sum(open_cents[pk] for pk in targets)
    pending = bank_status.all_on_the_way(lot_id) if targets else []
    if pending:  # what a payment on its way pays of them, the second try does not
        credit = allocation.on_the_way_to(lot_id, pending, [], account=account.pk)
        paid = allocation.on_the_way_to(lot_id, pending, targets, account=account.pk) - credit
        left = max(left - max(paid, 0), 0)
    return min(total, left)


@internal("autopay: the months posted late that it is about to charge")
def posted_late_cents(lot_id: int) -> dict[str, int]:
    """{period: cents} of the months posted after their week, which automatic payments
    charge a few days after telling the payers. What they would charge, as
    ``_charge_posted_late`` has it: less credit and bank payments on their way, and
    nothing while they are on hold."""
    account = _current_account(lot_id) if autopay_enabled() else None
    if account is None:
        return {}
    st = state(account.pk)
    if st.status != ON or st.method is None:
        return {}
    late = _posted_late(account, st, _today())
    if not late or on_hold(lot_id):
        return {}
    costs = {period: _late_cost(account, st, period)[0] for period, _due_on in late}
    return {period: cents for period, cents in costs.items() if cents >= flow.MIN_CENTS}


@internal("autopay: the charges of a month posted late that it is about to pay")
def posted_late_pays(lot_id: int, open_cents: dict[int, int]) -> int:
    """How much of ``open_cents`` (charge id -> what is open) those months' charges are."""
    from ledger.models import EntryKind, LedgerEntry

    costs = posted_late_cents(lot_id) if open_cents else {}
    if not costs:
        return 0
    entries = LedgerEntry.objects.filter(
        pk__in=list(open_cents), kind=EntryKind.ASSESSMENT, period__in=list(costs)
    ).values_list("pk", "period")
    return sum(min(open_cents[pk], costs[period]) for pk, period in entries)


def _waiting_review(account):
    from payments import autopay_review

    return autopay_review.waiting_for(account.pk)


def _describe_annual(account, kind: str, when: datetime.date, base: int, surcharge: int):
    """The annual sentences; None for a monthly bridge charge (the monthly
    sentence then)."""
    from community.terms import term_text

    through = prepaid_through(account)
    paid_annually = AutopayAttempt.objects.filter(
        account=account, schedule=ANNUAL, checkout__state=CheckoutState.PAID
    ).exists()
    if through is not None and paid_annually and through >= _today().replace(day=1):
        return term_text(
            f"Your {{terms}} are prepaid through {through:%B %Y} by your annual automatic payment."
        )
    if kind == MONTHLY:
        return None
    if base <= 0:
        return term_text(
            "Your credit on account covers the next 12 months' {terms}, so nothing will be "
            f"charged automatically on {_date_text(when)}."
        )
    text = (
        f"Your annual automatic payment of {format_cents(base + surcharge)} is due on "
        f"{_date_text(when)}"
    )
    if surcharge:
        return text + f" (card surcharge {format_cents(surcharge)} included)."
    return text + "."


def _short_date(day: datetime.date) -> str:
    text = f"{day:%b} {day.day}"
    return text if day.year == _today().year else f"{text}, {day.year}"


def _from_text(event: AutopayEvent | None) -> str:
    """ "bank account ending in 4242" or "card": only the last four digits
    Stripe reported and the portal already keeps (never a full number)."""
    if event is None:
        return ""
    kind = "bank account" if event.method_type == AutopayType.BANK else "card"
    return f"{kind} ending in {event.last4}" if event.last4 else kind


def charge_text(method: AutopayEvent | None, base: int, surcharge: int) -> str:
    """The exact amount of the next automatic charge, from what
    ``next_charge`` works out the way ``charge_due`` charges it (the
    assessment less credit applied first, plus the surcharge for a credit
    card): "$40.00", "$41.20 ($40.00 + credit card surcharge $1.20)",
    "$0.00 (paid from your account credit)". A card Stripe did not say is
    credit or debit is charged without the surcharge; the line says what a
    credit card would add."""
    if base <= 0:
        return f"{format_cents(0)} (paid from your account credit)"
    if surcharge:
        return (
            f"{format_cents(base + surcharge)} ({format_cents(base)} + credit card "
            f"surcharge {format_cents(surcharge)})"
        )
    if (
        method is not None
        and method.method_type == AutopayType.CARD
        and method.funding not in ("credit", "debit", "prepaid")
        and fees.surcharge_applies()
    ):
        would = base + fees.surcharge(base, fees.CREDIT)
        return (
            f"{format_cents(base)}, or {format_cents(would)} if it is a credit card "
            "(with the surcharge)"
        )
    return format_cents(base)


def schedule_chip(schedule: str | None) -> str:
    """The status chip for automatic payments that are on (owner,
    2026-12-05: "Autopay: Monthly" or "Autopay: Yearly", not "On" for both)."""
    return "Autopay: Yearly" if schedule == ANNUAL else "Autopay: Monthly"


@internal("autopay upcoming charges")
def paying(lot_id: int) -> bool:
    """Automatic payments are on (not paused or off) for the home's current
    account, with the feature on."""
    if not autopay_enabled():
        return False
    account = _current_account(lot_id)
    return account is not None and state(account.pk).status == ON


def mark_upcoming(lot_id: int, rows: list, *, on: bool | None = None) -> list:
    """Mark ``ledger.services.upcoming_charges`` rows with whether automatic
    payments will pay them (owner 2026-12-07, B082). Autopay charges only
    the month's assessment (D46, D47): the monthly dues are paid by it, and
    special assessment installments only when the payer included them in the
    monthly payment (owner 2026-12-10); payment plan installments never are,
    so the owner pays those. Nothing is marked (None) while autopay is not on. ``on``
    passes ``paying(lot_id)`` when the caller has it already. Display only:
    nothing here changes what is charged."""
    if on is None:
        on = paying(lot_id)
    specials = on and pays_installments(lot_id)
    for row in rows:
        row.autopay = (row.kind == "dues" or (specials and row.kind == "special")) if on else None
    return rows


@internal("autopay upcoming charges")
def pays_installments(lot_id: int) -> bool:
    """Whether the home's monthly automatic payments also pay special
    assessment installments (owner 2026-12-10)."""
    if not autopay_enabled():
        return False
    account = _current_account(lot_id)
    return account is not None and state(account.pk).pays_installments


@internal("autopay status line")
def status_line(lot_id: int) -> dict | None:
    """The one line My account shows about automatic payments for a home's
    current account, without opening anything (owner, 2026-11-29), from the
    existing state: on (monthly or once a year, with the next charge), being
    set up, paused (with the reason), or off. Shown to everyone who sees the
    account (owners, authorized and view-only contacts); None while the
    feature is off. ``tone`` is the status chip's tone; the chip reads
    "Autopay: Monthly" or "Autopay: Yearly" (green) or "Autopay: Off" (red)
    (owner, 2026-12-05), and ``text`` follows it (empty when the chip says
    it all)."""
    if not autopay_enabled():
        return None
    account = _current_account(lot_id)
    st = state(account.pk) if account is not None else State(OFF)
    if st.status == PAUSED:
        reason = (
            f"A payment from your {_from_text(st.method) or 'payment method'} didn't go "
            "through, so nothing is charged automatically until the payment method is set "
            "up again."
        )
        return {"tone": "warning", "chip": "Autopay: Paused", "text": reason, "fix": True}
    if st.status == ON:
        chip = schedule_chip(st.schedule)
        text = f"Paying {st.schedule_text} from your {_from_text(st.method)}"
        retry_on = _retry_on(st)
        if retry_on is not None:
            # Still on, but a payment failed: the chip stays a warning.
            return {
                "tone": "warning",
                "chip": chip,
                "text": text + f". The last payment didn't go through; it is tried again on "
                f"{_short_date(retry_on)}.",
                "fix": True,
            }
        nxt = next_charge(account)
        if nxt is not None:
            when, base, surcharge = nxt
            text += f", next on {_short_date(when)}: " + charge_text(st.method, base, surcharge)
        return {"tone": "success", "chip": chip, "text": text + ".", "fix": False}
    if (
        account is not None
        and AutopaySetup.objects.filter(account=account, state=SetupState.WAITING).exists()
    ):
        return {"tone": "warning", "chip": "Autopay: Being set up", "text": "", "fix": False}
    return {"tone": "danger", "chip": "Autopay: Off", "text": "", "fix": False}


@internal("autopay shortfall")
def shortfall(lot_id: int) -> dict | None:
    """What the home's current account owes now that the next automatic
    payment will not pay (owner 2026-12-18, D-AUTOPAY-SHORT): autopay pays
    each month's {term}, and special assessment installments only when the
    payer included them; never an open balance (back {terms}, fees, fines).
    None when autopay is not on, nothing is owed, or the next payment pays
    all of it. ``left_cents`` is what stays owed; ``installments_cents`` the
    part of it that is installments autopay would pay if included."""
    if not autopay_enabled():
        return None
    from ledger import allocation
    from payments import checkout

    account = _current_account(lot_id)
    if account is None:
        return None
    st = state(account.pk)
    nxt = _next_with_due_day(account) if st.status == ON else None
    if nxt is None:
        return None
    from payments import bank_status

    # Bank payments on their way, automatic ones too, already pay part of it
    # (Aikido PR 264).
    owed = checkout.payable_cents(lot_id) - bank_status.all_processing_cents(lot_id)
    if owed <= 0:
        return None
    kind, when, base, surcharge, due_on = nxt
    open_now = [v for v in allocation.open_charges(lot_id, account=account.pk) if not v.reversed]
    installments = [v for v in open_now if v.entry.kind == "special_assess"]
    pending = bank_status.all_on_the_way(lot_id)  # as in ``owed``, automatic ones too

    def still_open(views) -> int:
        """Open on ``views`` once the bank payments on their way are applied: what one of
        them pays, the next automatic payment does not (catch-up #321)."""
        total = sum(v.open_cents for v in views)
        if not pending or not total:
            return total
        entries = [v.entry.pk for v in views]
        # "or stay as credit" is in on_the_way_to: with no targets it is that credit alone.
        credit = allocation.on_the_way_to(lot_id, pending, [], account=account.pk)
        paid = allocation.on_the_way_to(lot_id, pending, entries, account=account.pk) - credit
        return max(total - max(paid, 0), 0)

    with_usual: list = []
    others: list = []  # other months automatic payments pay about then
    if kind == ANNUAL:
        first, through = annual_window(account.pk, _period(due_on))
        views, _cost = annual_amount(lot_id, account.pk, first, through)
        collected = list(views)
    else:
        period = _period(due_on)
        view = _assessment(lot_id, account.pk, period)
        collected = [view] if view is not None else []
        # A month posted late is charged too, or first, on a day of its own.
        for late, _due in _posted_late(account, st, _today()):
            if late != period and (more := _assessment(lot_id, account.pk, late)) is not None:
                owed -= still_open([more])
                others.append(more)
        # The usual month comes after a late one, on its own due day, when it is posted already.
        usual = _next_usual(account, st)
        after = _period(usual[3]) if usual is not None else period
        if after != period:
            if (more := _assessment(lot_id, account.pk, after)) is not None:
                owed -= still_open([more])
                others.append(more)
            if st.pays_installments:
                # A late month is charged alone: the usual one takes the installments too.
                with_usual = [v for v in installments if v.entry.posted_on <= _month_end(after)]
                owed -= still_open(with_usual)
        elif st.pays_installments and _late_notice(account, period) is None:
            end = _month_end(period)
            collected += [v for v in installments if v.entry.posted_on <= end]
    # Credit or a bank payment on its way already lowers the next charge
    # (Aikido PR 264): it pays only what it charges.
    covered = min(still_open(collected), base)
    left = owed - covered
    if left <= 0:
        return None
    pays_them = st.pays_installments and kind != ANNUAL
    return {
        "when": when,
        "next_cents": base + surcharge,
        "left_cents": left,
        "installments_cents": (0 if pays_them else min(still_open(installments), left)),
        # Whether any of what stays is late already: this month's charge, which the next
        # payment collects, never makes the rest "past due" (catch-up #321).
        "late": any(
            v.due_on < _today() and still_open([v]) > 0
            for v in open_now
            if v.entry.pk not in {c.entry.pk for c in [*collected, *with_usual]}
        ),
        "annual": kind == ANNUAL,
        "with_installments": pays_them,
        # {charge id: cents} of what automatic payments pay.
        "pays": {v.entry.pk: still_open([v]) for v in [*collected, *others, *with_usual]},
    }


@internal("autopay owner view")
def for_payer(user, lot) -> dict | None:
    """What My account shows a payer about automatic payments."""
    if lot.pk not in flow.payable_lot_ids(user) or not autopay_enabled():
        return None
    account = _current_account(lot.pk)
    if account is None:
        return None
    st = state(account.pk)
    waiting = (
        AutopaySetup.objects.filter(account=account, state=SetupState.WAITING)
        .order_by("-created_at")
        .first()
    )
    review = _waiting_review(account) if st.status != OFF else None
    nxt = next_charge(account) if st.status == ON else None
    return {
        "status": st.status,
        "label": st.label,
        "since": st.since,
        "schedule": st.schedule,
        "annual_month": st.annual_month,
        "schedule_text": st.schedule_text,
        # Only the person whose card or bank account it is changes the schedule (#650).
        "mine": st.method is None or st.method.user_id == user.pk,
        "description": describe_for_statement(account),
        "waiting": waiting,
        "retry_on": _retry_on(st) if st.status == ON else None,
        "failed": st.last_failure,
        "review": review,
        "review_text": _review_text(review),
        "next": nxt,
        "prepaid_through": prepaid_through(account) if st.schedule == ANNUAL else None,
        "bridge_text": bridge_text(account, st) if st.status != OFF else [],
        # Owner 2026-12-10: special assessment installments in the monthly payment.
        "installments": st.pays_installments,
        "installments_owed": installments_owed(account) if st.status != OFF else False,
        "installments_authorization": (
            installments_authorization_text(st.method.method_type if st.method else "")
            if st.status != OFF
            else ""
        ),
    }


def installments_owed(account) -> bool:
    """Whether the account has a special assessment installment still to pay
    (open, or not posted yet)."""
    from ledger import allocation
    from ledger.services import special_installments_not_posted

    if any(
        v.entry.kind == "special_assess" and not v.reversed
        for v in allocation.open_charges(account.lot_id, account=account.pk)
    ):
        return True
    return special_installments_not_posted(account.lot_id, account.pk, datetime.date.max) > 0


@internal("autopay bridge text")
def bridge_text(account, st: State) -> list[str]:
    """For an annual payer: how the months before the next yearly payment
    are paid, and what the next yearly payment covers (D47)."""
    if st.schedule != ANNUAL:
        return []
    when = _next_annual_due(account, st)
    if when is None:
        return []
    charge_period = _period(when)
    end = annual_coverage_end(account.pk)
    if not end:
        return [
            f"Until your first yearly payment in {when:%B %Y}, each month is paid "
            "automatically as usual."
        ]
    out = []
    if _add(end, 1) < charge_period:
        out.append(
            f"Your prepaid months end in {_month_text(end)}. Until your next yearly payment "
            f"in {when:%B %Y}, each month is paid automatically as usual."
        )
    _first, through = annual_window(account.pk, charge_period)
    start = _add(through, -(ANNUAL_MONTHS - 1))
    if start > charge_period:
        out.append(
            f"Your next yearly payment, in {when:%B %Y}, pays for the 12 months from "
            f"{_month_text(start)}, the month after your prepaid months end."
        )
    return out


def _month_text(period: str) -> str:
    year, month = (int(x) for x in period.split("-"))
    return f"{datetime.date(year, month, 1):%B %Y}"


def _review_text(review) -> str:
    if review is None:
        return ""
    if review.schedule == ANNUAL:
        return (
            f"Your annual payment of {format_cents(review.total_cents)} is waiting for the "
            "board's review."
        )
    from payments import autopay_review

    return (
        f"Your automatic payment of {format_cents(review.total_cents)} for "
        f"{autopay_review.what_text(review)} is waiting for the board's review."
    )


@internal("autopay to-dos")
def payer_items(user) -> list:
    """My items: an automatic payment that didn't go through (until the
    charge is paid or a payment method is set up again), or paused."""
    from community.models import Lot
    from core.my_items import Item
    from ledger import allocation

    if not autopay_enabled():
        return []
    out = []
    payable = flow.payable_lot_ids(user)
    for lot in Lot.objects.filter(pk__in=payable).order_by("number"):
        account = _current_account(lot.pk)
        if account is None:
            continue
        st = state(account.pk)
        failure = st.last_failure
        if st.status == OFF or failure is None:
            continue
        attempt = failure.attempt
        if attempt is not None and attempt.charge_id is None:
            # Annual, before any of the twelve months was posted: open while
            # the account has an open assessment.
            charge_open = any(
                v.entry.kind == "assessment"
                for v in allocation.open_charges(lot.pk, account=account.pk)
            )
        else:
            charge_open = bool(
                attempt and allocation.charge_status(attempt.charge) in ("open", "partial")
            )
        if st.status == ON and not charge_open:
            continue
        retry_on = _retry_on(st) if st.status == ON else None
        detail = "Pay now or update the payment method"
        if st.status == PAUSED:
            detail += " · automatic payments are paused"
        elif retry_on:
            detail += f" · we try again on {_date_text(retry_on)}"
        out.append(
            Item(
                "My home",
                f"Your automatic payment didn't go through ({lot.label})",
                detail,
                reverse("autopay", args=[lot.pk]),
                "warning",
                timezone.localdate(failure.created_at),
                nav="my_account",
                icon="wallet",
                action_label="Pay now" if charge_open else "",
                action_url=reverse("pay_online", args=[lot.pk]) + "?all=1" if charge_open else "",
            )
        )
    return out


# How long a failed automatic payment stays on the board's My items while it
# is still unresolved (D74).
BOARD_FAILURE_DAYS = 30


def _failure_open(lot_id, account, st: State) -> bool:
    """The account's last failure still matters: paused, or its charge open."""
    from ledger import allocation

    if st.status == PAUSED:
        return True
    failure = st.last_failure
    attempt = failure.attempt if failure else None
    if attempt is None:
        return False
    if attempt.charge_id is None:
        return any(
            v.entry.kind == "assessment" for v in allocation.open_charges(lot_id, account=account)
        )
    return allocation.charge_status(attempt.charge) in ("open", "partial")


def board_failure_items(user) -> list:
    """My items for the board (D74): an automatic payment that didn't go
    through, one per home, while it is unresolved (paused, or the charge is
    still open) and at most BOARD_FAILURE_DAYS old. The payers were emailed;
    the board sees it so a paused home is followed up. Never one's own home
    (D65). Online payments lists the failures."""
    from core import conflicts
    from core.my_items import Item

    if not autopay_enabled():
        return []
    since = timezone.now() - datetime.timedelta(days=BOARD_FAILURE_DAYS)
    with system_access("autopay failures for the board"):
        events = list(
            AutopayEvent.objects.filter(kind=AutopayEventKind.FAILED, created_at__gte=since)
            .select_related("lot", "attempt")
            .order_by("-created_at", "-id")
        )
        out, seen = [], set()
        for event in events:
            if event.account_id in seen:
                continue
            seen.add(event.account_id)
            st = state(event.account_id)
            if st.status == OFF or st.last_failure is None or st.last_failure.pk != event.pk:
                continue
            current = _current_account(event.lot_id)
            if current is None or current.pk != event.account_id:
                continue
            if not _failure_open(event.lot_id, event.account_id, st):
                continue
            if conflicts.own_matter(user, event):
                continue
            detail = "The payers were emailed"
            detail += (
                " · automatic payments are paused until a payment method is set up again"
                if st.status == PAUSED
                else " · the charge is still open"
            )
            out.append(
                Item(
                    "Finance overview",
                    f"Automatic payment didn't go through for {event.lot.label}",
                    detail,
                    reverse("online_payments") + "#autopay-failures",
                    "warning",
                    timezone.localdate(event.created_at),
                    nav="online_payments",
                    side="board",
                )
            )
    return out


@internal("autopay board")
def board_summary(limit: int = 30) -> dict:
    """For the board's Online payments page: every account with automatic
    payments set up (status, kind of method, since, failures in 90 days) and
    the recent failures. No card or bank details."""
    since = timezone.now() - datetime.timedelta(days=90)
    rows = []
    for account in _enrolled_accounts():
        st = state(account.pk)
        if st.status == OFF:
            continue
        rows.append(
            {
                "lot": account.lot,
                "account": account,
                "status": st.status,
                "method_type": st.method.get_method_type_display() if st.method else "",
                "schedule": st.schedule_text,
                "since": st.since,
                "failures": AutopayEvent.objects.filter(
                    account=account, kind=AutopayEventKind.FAILED, created_at__gte=since
                ).count(),
            }
        )
    rows.sort(key=lambda r: r["lot"].number)
    failures = list(
        AutopayEvent.objects.filter(kind=AutopayEventKind.FAILED)
        .select_related("lot", "attempt")
        .order_by("-created_at", "-id")[:limit]
    )
    return {"enrolments": rows, "failures": failures}


def require_payer(user, lot) -> None:
    if lot.pk not in flow.payable_lot_ids(user):
        raise PermissionDenied("payments.pay")
