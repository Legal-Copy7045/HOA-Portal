"""Statement pay codes (D-PAY-CODE, owner 2026-12-19: "1 but nudges them to an
account"; "a page to enter the payment code"; "just as unguessable"; emailed
statements too, owner 2026-12-22).

Every statement mailed or emailed to a home where nobody has signed up while
the feature ``statement_pay_codes`` is on carries a NEW 16-character code (the
printed invitation's alphabet, about 79 bits; only its SHA-256 is kept) and a
QR code (or a link) to ``pay_code_open``. Whoever holds
the statement may pay THAT home's amount due online without signing in, and
nothing else:

- the page shows the home's street address and the amount due, never a name,
  an account number, the activity or another home;
- the amount is fixed (every open charge of today's account), so no credit can
  be pushed onto the account and no amount typed;
- no autopay, no saved bank (``checkout_payer_or_pay_code`` in the database);
- a code works for ``statements.pay_code_days`` and only while the account it
  was printed for is still the home's account (a sale ends it), until an
  owner signs up, someone leaves the account, or the board cancels it;
- entry is rate limited per client and per code; the code leaves the address
  bar at once (a session marker, 30 minutes);
- the receipt goes to the home's owners who chose email.

The page offers to make an account: the home is known, so it leads to "Which
owner are you?" with the owners on record who have no login and an email on
file, and sends the usual emailed invitation to that address. A code holder
never chooses an address (release 0.146 review): an owner with no email on
file asks the board for an invitation letter.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import hashlib
import secrets
import time

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts, policy
from core.locks import one_snapshot
from core.money import format_cents
from core.scoping import internal, system_access
from payments.models import CheckoutState, Method, PendingCheckout, StatementPayCode

FEATURE = "statement_pay_codes"
DAYS_RULE = "statements.pay_code_days"
SESSION_KEY = "pay_code"
# Set once when an owner's sign-up ended the code while the page was open (owner 2026-12-24).
SIGNED_UP_KEY = "pay_code_signed_up"
SESSION_SECONDS = 30 * 60
# The checkouts this session started, each until it can no longer be paid: its return page
# shows the result without the pay-code marker, which never comes back from it (catch-up
# #331: an expired marker cleared in another tab took the return page with it).
RETURN_KEY = "pay_code_returns"
RETURNS_KEPT = 5
MAX_STARTS_PER_HOUR = 5
# On a code's link: straight to "Which owner are you?", not the amount due.
SIGNUP_LINK = "?next=account"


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


def signed_up(user_ids) -> set[int]:
    """Those of these switched-on logins with a way in: a passkey or an
    authenticator app, or working codes by phone."""
    from accounts import phone_signin
    from accounts.rollout import _strong_counts

    ids = set(user_ids)
    if not ids:
        return set()
    return set(_strong_counts(ids)) | (set(phone_signin.working_user_ids(ids)) & ids)


def home_has_login(lot_id: int) -> bool:
    """An owner of the home on record has signed up (owner 2026-12-20: "it
    should only appear on statements for people that don't have an account"):
    a switched-on login with a passkey or authenticator app, or working codes
    by phone (``accounts.rollout``'s "signed up"). Such a household signs in to
    pay, so its statement carries the usual "Pay online" QR code and no pay
    code. A login that accepted its invitation but has no way in yet still
    gets the code (release 0.149 review SIR-501)."""
    from community.models import Ownership

    with system_access("pay code: does the home have a login"):
        user_ids = set(
            Ownership.objects.active()
            .filter(lot_id=lot_id, person__user__isnull=False, person__user__is_active=True)
            .values_list("person__user_id", flat=True)
        )
        return bool(signed_up(user_ids))


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def normalize(code: str) -> str:
    """The code as typed (any case, spaces or dashes), or "" if it can't be one."""
    from accounts.rollout import CODE_ALPHABET, CODE_LENGTH

    raw = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    if len(raw) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in raw):
        return ""
    return raw


_ISSUING = contextvars.ContextVar("pay_code_issuing_for", default=None)


@contextlib.contextmanager
def issuing_for(mailing):
    """Codes made while printing ``mailing``'s copy for the mail record which
    mailing it is and who is printing it (catch-up #329, SIR-512)."""
    token = _ISSUING.set(mailing)
    try:
        yield
    finally:
        _ISSUING.reset(token)


def issue(lot, *, account=None, actor=None) -> str:
    """A new code for one printed statement of ``lot`` (the plain code is
    returned once, printed, and never stored). ``account``: the statement's
    account; "" when it is not the account open today (a sale since), or the
    home has no open account (release 0.146 review SIR-501, SIR-004)."""
    from accounts.rollout import new_code
    from community.models import Account
    from community.rules import rule
    from ledger import go_live
    from ledger.accounts import current_account_id

    days = int(rule(DAYS_RULE) or 60)
    # Before the first portal charge the days count from it: the statement says to
    # pay from then (0.161 review SIR-3504).
    first = go_live.before_first_charge()
    wait = (first - timezone.localdate()).days if first else 0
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
            expires_at=timezone.now() + datetime.timedelta(days=wait + days),
        )
    metadata = {"lot_id": lot.pk, "days": days}
    mailing = _ISSUING.get()
    if mailing is not None:
        metadata["mailing_id"] = mailing.pk
        if actor is None:
            # Whoever is printing, never the mailing's maker in their place; none in the
            # worker's send, whose own record names the sender (0.159 review SEC-003).
            from core.sole_board import current_request

            user = getattr(current_request(), "user", None)
            actor = user if getattr(user, "is_authenticated", False) else None
    record_event("pay_code.issued", actor=actor, target=row, metadata=metadata)
    return raw


def open_url(raw: str) -> str:
    return settings.PORTAL_BASE_URL + reverse("pay_code_open", args=[raw])


def entry_url() -> str:
    return settings.PORTAL_BASE_URL + reverse("pay_code")


def email_lines(lot, account_id) -> list[str]:
    """How to pay without signing in, for an emailed statement of a home
    where no owner has signed up (catch-up #419 BUG-003, owner 2026-12-22:
    the email carries the same kind of code a mailed statement prints, as a
    /pay link holding it and the code to type). One new code for each send
    (the caller issues it once for every address of the send, never per click
    or preview), for the account open today only (SIR-501: a former owner's
    statement never pays the buyer's account). Empty while the feature or
    online payments are off, when an owner has a sign-in, or when no code
    could be issued."""
    from accounts.rollout import format_code
    from ledger import go_live
    from ledger.accounts import current_account_id

    if not enabled() or home_has_login(lot.pk):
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
        "",
        *_signup_lines(lot, raw),
    ]


def _signup_lines(lot, raw: str) -> list[str]:
    """Owner 2026-12-22: "Make sure the email encourages the portal sign up".
    The link goes to "Which owner are you?", or, when no owner can start
    there (no email on file), to asking for an invitation."""
    from payments.services import autopay_on

    autopay = "turn on automatic payments, " if autopay_on() else ""
    why = (
        f"Once your account is active you can {autopay}see your statements and payments at "
        "any time and send requests to the board."
    )
    if not signup_owners(lot.pk):
        return [f"{why} Ask the association for your invitation."]
    return [
        "Activate your portal account, it takes about two minutes:",
        open_url(raw) + SIGNUP_LINK,
        f"{why} If your name isn't on that page, ask the association for an invitation.",
    ]


def email_buttons(lines) -> dict[str, str]:
    """The words on the email's buttons for ``email_lines``' links."""
    start = settings.PORTAL_BASE_URL + reverse("pay_code") + "code/"
    links = [line for line in lines if line.startswith(start)]
    return {
        url: "Activate my account" if url.endswith(SIGNUP_LINK) else "Pay online" for url in links
    }


def _usable(row: StatementPayCode | None) -> StatementPayCode | None:
    if not _good_but_for_a_sign_up(row):
        return None
    # Once an owner has signed up, the household signs in to pay: codes
    # printed before that stop working too (catch-up #345).
    return None if _signed_up_since(row) else row


def ended_by_sign_up(row: StatementPayCode | None) -> bool:
    """Whether an owner's sign-up is the only reason this code stopped (owner
    2026-12-24): only then does the page say so and offer to sign in. A wrong,
    expired or canceled code, or one from before a sale, keeps the neutral
    answer, so a guess never tells whether a home has an account."""
    return _good_but_for_a_sign_up(row) and _signed_up_since(row)


def _good_but_for_a_sign_up(row: StatementPayCode | None) -> bool:
    if row is None or row.revoked_at is not None or row.expires_at <= timezone.now():
        return False
    from ledger.accounts import current_account_id

    # A sale ends the code: it was printed for the seller's account. A code
    # with no account pays nothing (SIR-004).
    if row.account_id is None or current_account_id(row.lot_id) != row.account_id:
        return False
    return not _someone_left_since(row)


@internal("pay code: someone left the account since")
def _someone_left_since(row: StatementPayCode) -> bool:
    """An owner or contact whose last day was planned ahead has left the
    account since the code was made; one who leaves at once has the codes
    canceled then (``revoke``)."""
    from community.models import AccountContact, Ownership

    left = {
        "account_id": row.account_id,
        "end_date__gt": timezone.localdate(row.created_at),
        "end_date__lte": timezone.localdate(),
    }
    gone: set[tuple[int, datetime.date]] = set()
    for model in (Ownership, AccountContact):
        gone |= set(
            model.objects.filter(**left)
            .exclude(end_date=F("start_date"))
            # A duplicate record merged into another counts as the one kept: it
            # left only when that one did (SIR-2001, SIR-2051).
            .values_list(Coalesce("person__merged_into_id", "person_id"), "end_date")
        )
    # Someone recorded again on the same account (a spouse added) did not leave, however
    # often; one who came back on a later day did (#474). So each last day needs another
    # record that goes on past it.
    spells: dict[int, list] = {}
    for model in (Ownership, AccountContact):
        for person_id, start, end in model.objects.filter(account_id=row.account_id).values_list(
            Coalesce("person__merged_into_id", "person_id"), "start_date", "end_date"
        ):
            spells.setdefault(person_id, []).append((start, end or datetime.date.max))
    return any(
        not any(start <= last < end for start, end in spells.get(person_id, ()))
        for person_id, last in gone
    )


def _live(account_id):
    return StatementPayCode.objects.filter(
        account_id=account_id, revoked_at__isnull=True, expires_at__gt=timezone.now()
    )


def revoke(account_id, *, reason: str, actor=None, request=None) -> int:
    """Cancel every working code of an account now (#457 EXP-001): someone
    who had its statements left it (``contact_ended``, ``owner_left``), or the
    board canceled them (``board``). Audited once, with how many."""
    if account_id is None:
        return 0
    with transaction.atomic(), system_access("cancel statement pay codes"):
        # Never ``start``'s lock: a sale holds the home's row here, which ``start``
        # takes after it (SIR-2053). A payment started at this very moment only
        # pays the home's own amount due.
        rows = list(_live(account_id).values_list("pk", "lot_id"))
        if not rows:
            return 0
        StatementPayCode.objects.filter(pk__in=[pk for pk, _lot in rows]).update(
            revoked_at=timezone.now()
        )
        record_event(
            "pay_code.revoked",
            actor=actor,
            request=request,
            metadata={
                "lot_id": rows[0][1],
                "account_id": account_id,
                "count": len(rows),
                "reason": reason,
            },
        )
    return len(rows)


def working_count(user, lot) -> int:
    """How many codes of the home still open the pay page, for the board's
    page of the home's account."""
    from ledger.accounts import current_account_id

    if not policy.can(user, "payments.manage") or not enabled():
        return 0
    with system_access("statement pay codes: how many work"):
        return sum(1 for row in _live(current_account_id(lot.pk)) if _usable(row))


def cancel_all(user, lot, *, request=None) -> int:
    """The board cancels the home's codes: a statement went astray, or an
    email was passed on. The next statement brings a new one."""
    from ledger.accounts import current_account_id

    policy.require(user, "payments.manage")
    conflicts.refuse(user, lot, area="ledger", action="cancel_pay_codes", request=request)
    return revoke(current_account_id(lot.pk), reason="board", actor=user, request=request)


@internal("pay code: an owner signed up since")
def _signed_up_since(row: StatementPayCode) -> bool:
    """A code is only printed for a home with no working login (``issue``'s
    callers), so one now means an owner signed up after it was printed. A
    sign-in reset later doesn't bring the code back (0.161 review SEC-001)."""
    from audit.models import AuditEvent
    from community.models import Ownership

    if home_has_login(row.lot_id):
        return True
    owners = (
        Ownership.objects.active()
        .filter(lot_id=row.lot_id, person__user__isnull=False)
        .values_list("person__user_id", flat=True)
    )
    return AuditEvent.objects.filter(
        action__in=("mfa.authenticator_added", "phone_signin.number_set"),
        actor__in=list(owners),
        occurred_at__gte=row.created_at,
    ).exists()


def _row(raw: str) -> StatementPayCode | None:
    raw = normalize(raw)
    if not raw:
        return None
    with system_access("statement pay code"):
        return StatementPayCode.objects.select_related("lot").filter(token_hash=_hash(raw)).first()


def find(raw: str) -> StatementPayCode | None:
    return _usable(_row(raw))


def signed_up_instead(raw: str) -> bool:
    """A real code, typed or scanned, that only an owner's sign-up ended."""
    return ended_by_sign_up(_row(raw))


def remember(request, row: StatementPayCode) -> None:
    request.session.cycle_key()
    request.session.pop(SIGNED_UP_KEY, None)  # said of another code
    request.session[SESSION_KEY] = {"id": row.pk, "hash": row.token_hash, "at": int(time.time())}


def from_session(request, *, tell: bool = True) -> StatementPayCode | None:
    """``tell``: the pay page follows, and says so when the code ended meanwhile."""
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
    usable = _usable(row)
    if usable is None:
        request.session.pop(SESSION_KEY, None)
        if tell and ended_by_sign_up(row):  # while the page was open: the pay page says so once
            request.session[SIGNED_UP_KEY] = True
    return usable


def signed_up_meanwhile(request) -> bool:
    """Once: an owner signed up while this browser had the pay page open."""
    return bool(request.session.pop(SIGNED_UP_KEY, False))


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
    # The balance, processing payments and open charges are read as one
    # snapshot, so a payment settling between reads can't make it over-ask
    # (catch-up #331).
    with one_snapshot():
        # Bank payments still processing (one-time and autopay) are on their
        # way: never asked for again (release 0.146 review SIR-502).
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


STILL_OPEN = (
    "A payment for this home was started a moment ago and may have gone through. "
    "Wait a few minutes, then open this page again."
)


NEWER_STARTED = (
    "Another payment for this home was started just now. Use that page, or open this one "
    "again in a few minutes."
)


def _expire_at_stripe(checkout: PendingCheckout) -> str:
    """Expire one hosted checkout: "expired" (now or already), "complete" (it was paid or is
    being paid) or "unknown" (Stripe can't say)."""
    from payments import stripe_api
    from payments.providers import config

    try:
        stripe_api.expire_checkout_session(
            checkout.session_id, idempotency_key=f"expire-{checkout.pk}-{checkout.nonce[:24]}"
        )
        return "expired"
    except stripe_api.StripeError:
        pass
    if config().held:
        return "unknown"  # live payments are off: nothing is read from Stripe
    try:
        status = stripe_api.retrieve_checkout_session(checkout.session_id).get("status")
    except stripe_api.StripeError as exc:
        return "gone" if exc.status == 404 else "unknown"
    return {"expired": "expired", "complete": "complete"}.get(str(status), "unknown")


def _only_the_newest(mine: PendingCheckout, *, livemode: bool, request=None) -> None:
    """Once the new checkout's page exists, the home keeps one payable pay-code page: the
    newest (catch-up #331; stand-in SIR-526/SIR-521). Under the home's lock, so starts close
    together take turns: a start that finds a newer page closes its own (one still being
    made, or that failed, closes nothing; catch-up #464); otherwise it
    expires the home's older unpaid pages at Stripe. An older page that was paid (or Stripe
    can't say, while it can still be paid) closes the new one instead: that payment is
    recorded first. Nothing is expired before the new page exists (SIR-527); a page made
    under other keys is left to the usual checks (SIR-522)."""
    from core.locks import lock
    from payments import checkout as flow

    refusal, closed = "", []
    with transaction.atomic(), system_access("pay code checkout"):
        lock("pay_code_home", int(mine.lot_id))
        others = PendingCheckout.objects.filter(lot_id=mine.lot_id, pay_code__isnull=False)
        others = others.exclude(pk=mine.pk)
        older = []
        ended = [CheckoutState.FAILED, CheckoutState.EXPIRED]
        newer = others.filter(pk__gt=mine.pk).exclude(state__in=ended)
        if newer.exclude(session_id="").exclude(session_id__isnull=True).exists():
            refusal = NEWER_STARTED
        else:
            older = list(
                # Only older ones: a newer start may have got its page since (#510).
                others.filter(pk__lt=mine.pk, state=CheckoutState.OPEN, livemode=livemode)
                .exclude(session_id="")
                .exclude(session_id__isnull=True)
            )
        for checkout in older:
            outcome = _expire_at_stripe(checkout)
            # A page the provider no longer knows, past its time, can't be paid any more, so
            # it doesn't hold up the new one. It is left open for the poller, which tells the
            # board (the keys or the account may have changed; SIR-508). No answer at all is
            # different: it may have been paid just before the end, so the new page is
            # refused (SIR-502).
            if outcome == "gone" and checkout.expires_at <= timezone.now():
                continue
            if outcome != "expired":
                refusal = STILL_OPEN
                break
            flow._set_state(checkout, CheckoutState.EXPIRED)
            closed.append(checkout.pk)
        if not refusal:
            # A payment recorded while this page was being made changed what is due: the
            # page never stays payable at the old amount (stand-in SIR-951).
            now_due = _settled_due(mine.pay_code)
            if now_due != mine.base_cents:
                refusal = _changed_words(now_due)
        if refusal:
            # Closed while the home's lock is held, so a start waiting on it sees it.
            _close_mine(mine)
            closed.append(mine.pk)
    # Which pages were closed, and whether this start was refused (catch-up #462 EXP-002).
    if closed:
        record_event(
            "payments.pay_code_pages_closed",
            actor=None,
            request=request,
            target=mine,
            metadata={
                "lot_id": mine.lot_id,
                "checkout_id": mine.pk,
                "closed_ids": " ".join(str(pk) for pk in closed),
                "refused": bool(refusal),
            },
        )
    if refusal:
        raise PayCodeError(refusal)


def _settled_due(row: StatementPayCode) -> int:
    """What is due, read under the home's lock. The balance and the payments on
    their way are separate reads inside that transaction, so a bank payment settling
    between them gives one wrong amount: it is read until two reads agree, three
    times at most after the first (catch-up #462 SIR-985)."""
    due, _ids = amount_due(row)
    for _again in range(3):
        again, _ids = amount_due(row)
        if again == due:
            break
        due = again
    return due


def _changed_words(base: int) -> str:
    if base <= 0:
        return "Nothing is due on this home's account right now."
    return f"The amount due changed to {format_cents(base)}. Check it, then choose how to pay."


def _close_mine(mine: PendingCheckout) -> None:
    from payments import checkout as flow

    _expire_at_stripe(mine)
    flow._set_state(mine, CheckoutState.EXPIRED)


def start(row: StatementPayCode, method: str, *, shown=None, request=None) -> str:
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
    flow.refuse_if_too_many(
        PendingCheckout.objects.unscoped("pay code rate limit").filter(pay_code=row),
        MAX_STARTS_PER_HOUR,
        failed=CheckoutState.FAILED,
        error=PayCodeError,
    )
    base, charge_ids = amount_due(row)
    if base <= 0:
        raise PayCodeError("Nothing is due on this home's account right now.")
    if base < flow.MIN_CENTS:
        raise PayCodeError("This amount is too small to pay online. Please ask the board.")
    # The amount the page showed, checked again: a charge or payment since
    # then changes what is due, and the payer sees the new amount before
    # paying it (catch-up #328, SIR-506).
    if shown is not None and str(shown) != str(base):
        raise PayCodeError(_changed_words(base))
    from community.models import Account

    surcharge = fees.surcharge(base, method)
    now = timezone.now()
    with transaction.atomic(), system_access("pay code checkout"):
        from core.locks import lock

        # The hourly count and the new checkout under the code's lock, so
        # parallel starts can't pass the limit (catch-up #328, SIR-007); and the
        # code checked again, so a sale that took effect a moment ago refuses
        # it rather than paying another account (catch-up #331).
        lock(StatementPayCode, row.pk)
        flow.refuse_if_too_many(
            PendingCheckout.objects.filter(pay_code=row),
            MAX_STARTS_PER_HOUR,
            failed=CheckoutState.FAILED,
            error=PayCodeError,
        )
        now_row = StatementPayCode.objects.filter(pk=row.pk).first()
        if _usable(now_row) is None:
            if ended_by_sign_up(now_row):
                raise PayCodeError("This code has ended. Nothing was charged.")
            raise PayCodeError("This code has ended. Use the code on your latest statement.")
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
    checkout.session_id = session_id
    _only_the_newest(checkout, livemode=cfg.livemode, request=request)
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
    if request is not None:
        returns = {
            k: v
            for k, v in (request.session.get(RETURN_KEY) or {}).items()
            if isinstance(v, int | float) and v > time.time()
        }
        returns[str(checkout.pk)] = int(checkout.expires_at.timestamp()) + 3600
        request.session[RETURN_KEY] = dict(
            sorted(returns.items(), key=lambda kv: kv[1])[-RETURNS_KEPT:]
        )
    return url


def own_checkout(request, pk: int) -> PendingCheckout | None:
    """A checkout this session started from a pay code, while it can still be paid (and an
    hour after), or None. Separate from the pay-code marker: it shows the result only and
    never lets the session start another payment or a sign-up (catch-up #331)."""
    until = (request.session.get(RETURN_KEY) or {}).get(str(pk))
    if not isinstance(until, int | float) or until <= time.time():
        return None
    with system_access("pay code checkout"):
        checkout = PendingCheckout.objects.filter(pk=pk, pay_code__isnull=False).first()
    return checkout


_SUFFIXES = {"jr": "Jr.", "sr": "Sr.", "ii": "II", "iii": "III", "iv": "IV"}


def _split_name(display_name: str) -> tuple[str, str]:
    """("Casey M.", "Jr.") from "Casey Mills Jr."."""
    words = (display_name or "").split()
    suffix = ""
    while len(words) > 2 and words[-1].strip(".,").lower() in _SUFFIXES:
        suffix = _SUFFIXES[words.pop().strip(".,").lower()]
    if len(words) < 2:
        return (words[0] if words else "Owner"), suffix
    return f"{words[0]} {words[-1][0].upper()}.", suffix


def short_name(display_name: str) -> str:
    """First name and last initial ("Casey M."): enough for an owner to pick
    themselves on "Activate my account", less for anyone else holding the
    statement (catch-up #329, BUG-004)."""
    return _split_name(display_name)[0]


def short_names(people) -> dict[int, str]:
    """``short_name`` for each of a home's owners. Those that read the same add
    just enough to tell them apart, so nobody picks the other one (SIR-004): Jr.
    or Sr., then the masked email, then two more letters of it, then a number."""
    from accounts.home_signup import mask_email

    def longer(email: str) -> str:
        # Never the whole of a short name: a number tells those apart (0.159 review SEC-002).
        local, _, domain = (email or "").partition("@")
        if len(local) < 6:
            return mask_email(email)
        return f"{local[:2]}\u2022\u2022\u2022{local[-1:]}@{domain}"

    people = list(people)
    names = {p.pk: short_name(p.display_name) for p in people}
    steps = (
        lambda p: " ".join(_split_name(p.display_name)).strip(),
        lambda p: f"{names[p.pk]} ({mask_email(p.email)})",
        lambda p: f"{names[p.pk]} ({longer(p.email)})",
    )
    for step in steps:
        taken = list(names.values())
        same = [p for p in people if taken.count(names[p.pk]) > 1]
        if not same:
            break
        base = {p.pk: short_name(p.display_name) for p in same}
        if step is not steps[0]:
            names.update(base)
        names.update({p.pk: step(p) for p in same})
    taken = list(names.values())
    for number, p in enumerate(people, start=1):
        if taken.count(names[p.pk]) > 1:
            names[p.pk] = f"{names[p.pk]} {number}"
    return names


def signup_owners(lot_id: int) -> list:
    """The owners on record of the home who have no login yet and an email on
    file (for "Activate my account"; release 0.146 review SIR-001: never a no-email
    sign-up from a code), oldest ownership first."""
    from community.models import Ownership

    with system_access("pay code: owners without a login"):
        rows = (
            Ownership.objects.active()
            .filter(lot_id=lot_id, person__user__isnull=True)
            .exclude(person__email__isnull=True)
            .exclude(person__email="")
            .select_related("person")
            .order_by("start_date", "pk")
        )
        people = [o.person for o in rows]
    from accounts.home_signup import holds_a_seat_office_or_role
    from comms.bounces import bouncing

    # A seat, office or role holder is invited by the board itself (CLM-009): never
    # offered here, where every press would be refused (stand-in SIR-004/SIR-528).
    # An address that bounces gets no invitation either (catch-up #329 SIR-515).
    def bounces(person) -> bool:
        address = person.email.strip().lower()
        return any(b["address"].strip().lower() == address for b in bouncing(person))

    return [p for p in people if not holds_a_seat_office_or_role(p.pk) and not bounces(p)]
