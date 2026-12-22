"""Statement pay codes (D-PAY-CODE, owner 2026-12-19: "1 but nudges them to an
account"; "a page to enter the payment code"; "just as unguessable").

Every paper statement printed while the feature ``statement_pay_codes`` is on
carries a NEW 16-character code (the printed invitation's alphabet, about 79
bits; only its SHA-256 is kept) and a QR code to ``pay_code_open``. Whoever holds
the statement may pay THAT home's amount due online without signing in, and
nothing else:

- the page shows the home's street address and the amount due, never a name,
  an account number, the activity or another home;
- the amount is fixed (every open charge of today's account), so no credit can
  be pushed onto the account and no amount typed;
- no autopay, no saved bank (``checkout_payer_or_pay_code`` in the database);
- a code works for ``statements.pay_code_days`` and only while the account it
  was printed for is still the home's account (a sale ends it);
- entry is rate limited per client and per code; the code leaves the address
  bar at once (a session marker, 30 minutes);
- the receipt goes to the home's owners who chose email.

The page offers to make an account: the home is known, so it leads to "Which
owner are you?" with the owners on record who have no login and an email on
file, and sends the usual emailed invitation to that address. A code holder
never chooses an address (release 0.146 review): an owner with no email on
file asks the board for a sign-up letter.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
import time

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core.scoping import system_access
from payments.models import CheckoutState, Method, PendingCheckout, StatementPayCode

FEATURE = "statement_pay_codes"
# Codes in emailed statements wait for the owner's answer (release 0.158.0,
# #419 BUG-003): paper statements only until this is True.
EMAIL_CODES = False
DAYS_RULE = "statements.pay_code_days"
SESSION_KEY = "pay_code"
SESSION_SECONDS = 30 * 60
MAX_STARTS_PER_HOUR = 5


class PayCodeError(ValueError):
    pass


def enabled(request=None) -> bool:
    """The feature is on and online payments can take money now (the board's
    Online payments switch too: release 0.146 CodeRabbit)."""
    from core import features
    from payments.services import online_payments_enabled

    try:
        return features.enabled(FEATURE, request) and online_payments_enabled(request)
    except Exception:  # never break a statement or the sign-in page on a switch
        return False


def home_has_login(lot_id: int) -> bool:
    """An owner of the home on record has signed up (owner 2026-12-20: "it
    should only appear on statements for people that don't have an account"):
    a switched-on login with a passkey or authenticator app, or working codes
    by phone (``accounts.rollout``'s "signed up"). Such a household signs in to
    pay, so its statement carries the usual "Pay online" QR code and no pay
    code. A login that accepted its invitation but has no way in yet still
    gets the code (release 0.149 review SIR-501)."""
    from accounts import phone_signin
    from accounts.rollout import _strong_counts
    from community.models import Ownership

    with system_access("pay code: does the home have a login"):
        user_ids = set(
            Ownership.objects.active()
            .filter(lot_id=lot_id, person__user__isnull=False, person__user__is_active=True)
            .values_list("person__user_id", flat=True)
        )
        if not user_ids:
            return False
        if _strong_counts(user_ids):
            return True
        return bool(phone_signin.working_user_ids(user_ids))


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def normalize(code: str) -> str:
    """The code as typed (any case, spaces or dashes), or "" if it can't be one."""
    from accounts.rollout import CODE_ALPHABET, CODE_LENGTH

    raw = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    if len(raw) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in raw):
        return ""
    return raw


def issue(lot, *, account=None, actor=None) -> str:
    """A new code for one printed statement of ``lot`` (the plain code is
    returned once, printed, and never stored). ``account``: the statement's
    account; "" when it is not the account open today (a sale since), or the
    home has no open account (release 0.146 review SIR-501, SIR-004)."""
    from accounts.rollout import new_code
    from community.models import Account
    from community.rules import rule
    from ledger.accounts import current_account_id

    days = int(rule(DAYS_RULE) or 60)
    with system_access("statement pay code"):
        # The account open today, also once a later sale is on record (SIR-502).
        open_account = Account.objects.filter(pk=current_account_id(lot.pk)).first()
        if open_account is None or (account is not None and int(account) != open_account.pk):
            return ""
        account = open_account
        while True:
            raw = new_code()
            if not StatementPayCode.objects.filter(token_hash=_hash(raw)).exists():
                break
        row = StatementPayCode.objects.create(
            lot=lot,
            account=account,
            token_hash=_hash(raw),
            expires_at=timezone.now() + datetime.timedelta(days=days),
        )
    record_event(
        "pay_code.issued",
        actor=actor,
        target=row,
        metadata={"lot_id": lot.pk, "days": days},
    )
    return raw


def open_url(raw: str) -> str:
    return settings.PORTAL_BASE_URL + reverse("pay_code_open", args=[raw])


def entry_url() -> str:
    return settings.PORTAL_BASE_URL + reverse("pay_code")


def email_lines(lot, account_id) -> list[str]:
    """How to pay without signing in, for an emailed statement of a home
    where no owner has signed up (catch-up #419 BUG-003, built on
    our recommendation: the email carries the same kind of code a
    mailed statement prints, as a /pay link holding it and the code to
    type). One new code for each send (the caller issues it once for every
    address of the send, never per click or preview), for the account open
    today only (SIR-501: a former owner's statement never pays the buyer's
    account). Empty while the feature or online payments are off, when an
    owner has a sign-in, when no code could be issued, or while
    ``EMAIL_CODES`` is off."""
    from accounts.rollout import format_code
    from ledger import go_live
    from ledger.accounts import current_account_id

    if not EMAIL_CODES or not enabled() or home_has_login(lot.pk):
        return []
    if go_live.before_first_charge():  # the pay page takes nothing yet (SIR-526)
        return []
    if account_id is None or int(account_id) != current_account_id(lot.pk):
        return []
    raw = issue(lot, account=account_id)
    if not raw:
        return []
    return [
        "Pay online, no sign-in needed:",
        open_url(raw),
        f"Or go to {entry_url()} and type {format_code(raw)}.",
        "Keep this email private: the code pays this home's amount due.",
    ]


def _usable(row: StatementPayCode | None) -> StatementPayCode | None:
    if row is None or row.revoked_at is not None or row.expires_at <= timezone.now():
        return None
    from ledger.accounts import current_account_id

    # A sale ends the code: it was printed for the seller's account. A code
    # with no account pays nothing (SIR-004).
    if row.account_id is None or current_account_id(row.lot_id) != row.account_id:
        return None
    return row


def find(raw: str) -> StatementPayCode | None:
    raw = normalize(raw)
    if not raw:
        return None
    with system_access("statement pay code"):
        row = StatementPayCode.objects.select_related("lot").filter(token_hash=_hash(raw)).first()
    return _usable(row)


def remember(request, row: StatementPayCode) -> None:
    request.session.cycle_key()
    request.session[SESSION_KEY] = {"id": row.pk, "hash": row.token_hash, "at": int(time.time())}


def from_session(request) -> StatementPayCode | None:
    state = request.session.get(SESSION_KEY) or {}
    if not state or int(time.time()) - int(state.get("at", 0)) > SESSION_SECONDS:
        request.session.pop(SESSION_KEY, None)
        return None
    with system_access("statement pay code"):
        row = (
            StatementPayCode.objects.select_related("lot")
            .filter(pk=state.get("id"), token_hash=state.get("hash", ""))
            .first()
        )
    row = _usable(row)
    if row is None:
        request.session.pop(SESSION_KEY, None)
    return row


def forget(request) -> None:
    request.session.pop(SESSION_KEY, None)


def home_words(row: StatementPayCode) -> str:
    lot = row.lot
    return lot.street_address or lot.label


def amount_due(row: StatementPayCode) -> tuple[int, list[int]]:
    """Every open charge of the home's account today, as one payment (no
    typed amount: a pay code can't put credit on the account)."""
    from ledger import allocation, go_live
    from ledger.accounts import CURRENT
    from payments import bank_status
    from payments import checkout as flow

    # Nothing is taken before the portal's first charge (G3; release
    # stand-in SIR-002).
    if go_live.before_first_charge():
        return 0, []
    # Bank payments still processing (one-time and autopay) are on their way:
    # never asked for again (release 0.146 review SIR-502).
    due = flow.payable_cents(row.lot_id) - bank_status.all_processing_cents(row.lot_id)
    if due <= 0:
        return 0, []
    with system_access("statement pay code"):
        charges = allocation.open_charges(row.lot_id, account=CURRENT)
    ids = [c.entry.pk for c in charges]
    base = min(sum(c.open_cents for c in charges), due)
    return base, ids


def options(row: StatementPayCode) -> list[dict]:
    from payments import services as fees

    base, _ids = amount_due(row)
    return fees.payment_options(base) if base > 0 else []


def start(row: StatementPayCode, method: str, *, request=None) -> str:
    """A hosted checkout for the home's amount due. Returns the page to send
    the payer to. Same checks as a signed-in payment, minus the person."""
    from core import setup_mode
    from payments import checkout as flow
    from payments import services as fees
    from payments import stripe_api
    from payments.providers import config

    cfg = config()
    if not cfg.available:
        raise PayCodeError("Online payments are not available right now.")
    if method not in Method.values:
        raise PayCodeError("Choose how to pay.")
    try:
        setup_mode.refuse_real_money("one_time_checkout", livemode=cfg.livemode)
    except setup_mode.SetupModeError as exc:
        raise PayCodeError(str(exc)) from exc
    base, charge_ids = amount_due(row)
    if base <= 0:
        raise PayCodeError("Nothing is due on this home's account right now.")
    if base < flow.MIN_CENTS:
        raise PayCodeError("This amount is too small to pay online. Please ask the board.")
    flow.refuse_if_too_many(
        PendingCheckout.objects.unscoped("pay code rate limit").filter(pay_code=row),
        MAX_STARTS_PER_HOUR,
        failed=CheckoutState.FAILED,
        error=PayCodeError,
    )
    from community.models import Account

    surcharge = fees.surcharge(base, method)
    now = timezone.now()
    with transaction.atomic(), system_access("pay code checkout"):
        # The account the code was printed for, which ``_usable`` checked is
        # still the home's account today; never a sale's next account (release
        # 0.146 review SIR-520).
        account = Account.objects.filter(pk=row.account_id).first()
        checkout = PendingCheckout.objects.create(
            nonce=secrets.token_hex(32),
            lot_id=row.lot_id,
            account=account,
            person=None,
            user=None,
            pay_code=row,
            method=method,
            charge_ids=charge_ids,
            base_cents=base,
            surcharge_cents=surcharge,
            surcharge_bp=fees.surcharge_bp() if method == Method.CREDIT else 0,
            total_cents=base + surcharge,
            livemode=cfg.livemode,
            expires_at=now
            + datetime.timedelta(hours=flow.CHECKOUT_HOURS)
            - datetime.timedelta(minutes=5),
        )
    params = flow.session_params(checkout, row.lot.label)
    back = settings.PORTAL_BASE_URL + reverse("pay_guest_return", args=[checkout.pk])
    params["success_url"] = back + "?session_id={CHECKOUT_SESSION_ID}"
    params["cancel_url"] = back + "?cancelled=1"
    try:
        session = stripe_api.create_checkout_session(
            params, idempotency_key=f"checkout-{checkout.pk}-{checkout.nonce[:24]}"
        )
    except stripe_api.StripeError as exc:
        flow._set_state(checkout, CheckoutState.FAILED)
        raise PayCodeError(flow.START_FAILED) from exc
    url = str(session.get("url") or "")
    session_id = str(session.get("id") or "")
    if (
        not url.startswith("https://checkout.stripe.com/")
        or not session_id.startswith("cs_")
        or bool(session.get("livemode")) != cfg.livemode
    ):
        flow._set_state(checkout, CheckoutState.FAILED)
        raise PayCodeError(flow.START_FAILED)
    with system_access("pay code checkout"):
        PendingCheckout.objects.filter(pk=checkout.pk).update(session_id=session_id)
        StatementPayCode.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=now)
    record_event(
        "payments.checkout_started",
        actor=None,
        request=request,
        target=checkout,
        metadata={
            "lot_id": row.lot_id,
            "checkout_id": checkout.pk,
            "method": method,
            "amount_cents": checkout.total_cents,
            "save_bank": False,
            "pay_code": True,
        },
    )
    return url


def own_checkout(request, pk: int) -> PendingCheckout | None:
    """The checkout started from the pay code held in this session, or None."""
    state = request.session.get(SESSION_KEY) or {}
    with system_access("pay code checkout"):
        checkout = PendingCheckout.objects.filter(
            pk=pk, pay_code_id=state.get("id"), pay_code__token_hash=state.get("hash", "")
        ).first()
    return checkout


def signup_owners(row: StatementPayCode) -> list:
    """The owners on record of the home who have no login yet and an email on
    file (for "Make my account"; release 0.146 review SIR-001: never a no-email
    sign-up from a code), oldest ownership first."""
    from community.models import Ownership

    with system_access("pay code: owners without a login"):
        rows = (
            Ownership.objects.active()
            .filter(lot_id=row.lot_id, person__user__isnull=True)
            .exclude(person__email__isnull=True)
            .exclude(person__email="")
            .select_related("person")
            .order_by("start_date", "pk")
        )
        return [o.person for o in rows]
