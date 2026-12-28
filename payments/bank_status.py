"""Bank (ACH) payments, as the people of the account see them (owner,
2026-11-30: "owners must see what is happening with their bank payments").

A bank payment is on its way for a few business days before Stripe says it
cleared. While it is, My account shows it to everyone who may see the
account's balance (owners on the deed, authorized and view-only contacts;
the existing scoping: never another owner, a tenant or a former owner), and
the one-time payment form warns that a payment is already on its way, so
nobody pays twice by mistake (paying is never blocked).

When a bank payment fails before it clears, or a cleared one is returned by
the bank, the person who paid is emailed once (the failure: the checkout's
first move to "failed", ``checkout._from_payment_intent``; the return: the
"returned" ``StripeEvent`` recorded once, ``sync._returned``). Automatic
payments already tell their payers (``autopay._email_failure``) and are left
to it. These are account emails about a payment the person made, sent like
the receipt (``comms.notify.send_now``): no notices consent applies (that is
for official notices, D44). Nothing here logs or audits personal data.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db.models import Q

from core.money import format_cents
from core.scoping import internal
from core.site_name import short_name
from payments.models import AutopayAttempt, CheckoutState, Method, PendingCheckout


def _on_current_account(rows, lot_id: int, account_id: int | None = None):
    """Bank payments still processing on this home's current account (the
    one selection for My account and the year-ahead limit), or on ``account_id``
    (a former owner's)."""
    from ledger.accounts import current_account_id

    account_id = account_id or current_account_id(lot_id)
    rows = rows.filter(lot_id=lot_id, state=CheckoutState.PROCESSING)
    return rows.filter(account_id=account_id) if account_id else rows.filter(account__isnull=True)


def one_time_processing_cents(lot_id: int) -> int:
    """What the account's one-time bank payments still processing will pay
    (their base, never the fee): money already on its way, which the
    year-ahead limit counts like credit (0.53.0 full check). Automatic
    payments are left out. A sum for the limit only, never shown per payer."""
    rows = _on_current_account(PendingCheckout.objects.unscoped("year-ahead limit"), lot_id)
    automatic = AutopayAttempt.objects.filter(checkout_id__in=rows.values("pk")).values(
        "checkout_id"
    )
    return sum(rows.exclude(pk__in=automatic).values_list("base_cents", flat=True))


def all_processing_cents(lot_id: int, *, account_id: int | None = None) -> int:
    """Every bank payment still processing on the account, automatic ones
    included (their base): money on its way that autopay's shortfall note
    must not ask for again (Aikido PR 264). A sum only, never per payer."""
    rows = _on_current_account(
        PendingCheckout.objects.unscoped("autopay shortfall"), lot_id, account_id
    )
    return sum(rows.values_list("base_cents", flat=True))


def one_time_processing(lot_id: int) -> list[tuple[int, list]]:
    """The account's one-time bank payments still processing, oldest first,
    as (base cents, the charge ids chosen): for autopay to see which charges
    each will pay (0.96.0 review BUG-001). Never shown per payer."""
    rows = _on_current_account(PendingCheckout.objects.unscoped("autopay on the way"), lot_id)
    automatic = AutopayAttempt.objects.filter(checkout_id__in=rows.values("pk")).values(
        "checkout_id"
    )
    return list(
        rows.exclude(pk__in=automatic)
        .order_by("created_at", "id")
        .values_list("base_cents", "charge_ids")
    )


def all_on_the_way(lot_id: int) -> list[tuple[int, list]]:
    """The same with the automatic ones: what each payment on its way pays, for what is
    late once they arrive (catch-up #321). Never shown per payer."""
    rows = _on_current_account(PendingCheckout.objects.unscoped("autopay shortfall"), lot_id)
    return list(rows.order_by("created_at", "id").values_list("base_cents", "charge_ids"))


HEARD_WITHIN = datetime.timedelta(hours=1)  # open payment pages are asked about every 15 min


def _sent_before(checkout, day) -> bool:
    """Whether a bank payment was sent before ``day``. The payment page stays open for a
    day, so one still on its way counts from when the portal heard it was sent, with an
    hour for hearing late; once it cleared or failed, that moment is no longer kept. One
    without a page (automatic, or from a saved bank) was sent when it was made."""
    from django.utils import timezone

    if timezone.localdate(checkout.created_at) >= day:
        return False
    if checkout.state != CheckoutState.PROCESSING or not checkout.session_id:
        return True
    return timezone.localdate(checkout.state_changed_at - HEARD_WITHIN) < day


def sent_by(lot_id: int, account_id: int | None, *, before, on) -> list[tuple[int, list]]:
    """The account's bank payments sent before ``before`` (``_sent_before``) that
    weren't posted by ``on``, oldest first, as (cents, the charges chosen): still on their
    way, or posted since. An owner pays on the day they send it; the bank takes a few days (#650).
    Never shown per payer. One that failed or came back isn't here."""
    from payments.models import StripePayment

    started = PendingCheckout.objects.unscoped("late charges: started in time").filter(
        lot_id=lot_id, account_id=account_id, created_at__date__lt=before
    )
    # Posted since and not sent back.
    cleared = StripePayment.objects.unscoped("late charges: cleared since").filter(
        checkout__in=started,
        method=Method.BANK,
        entry__posted_on__gt=on,
        entry__reversed_by__isnull=True,
    )
    rows = started.filter(
        Q(state=CheckoutState.PROCESSING) | Q(pk__in=cleared.values("checkout_id"))
    )
    return [
        (c.base_cents, c.charge_ids)
        for c in rows.order_by("created_at", "id")
        if _sent_before(c, before)
    ]


def paid_but_for_fees(entry, late_from, on, unposted=()) -> bool:
    """Whether the owners paid this month's dues (or installment) in full before
    ``late_from``, although the law put some of the money on interest, a late fee,
    collection costs or an older month (68 Pa.C.S. § 5315(i)): that brings no new late fee
    (owner 2026-12-25, ``allocation.month_paid``). A bank payment counts on the day it was
    sent (``_sent_before``). ``unposted``: see ``allocation.month_paid``."""
    from ledger import allocation
    from payments.models import StripePayment

    started = PendingCheckout.objects.unscoped("late charges: started in time").filter(
        lot_id=entry.lot_id, account_id=entry.account_id
    )
    sent = started.filter(method=Method.BANK, created_at__date__lt=late_from)
    in_time = [c for c in sent.order_by("created_at", "id") if _sent_before(c, late_from)]
    cleared = StripePayment.objects.unscoped("late charges: cleared since")
    # Still on their way on that day: also those posted since and not sent back.
    later = set(
        cleared.filter(
            checkout__in=in_time, entry__posted_on__gt=on, entry__reversed_by__isnull=True
        ).values_list("checkout_id", flat=True)
    )
    return allocation.month_paid(
        entry,
        before=late_from,
        on=on,
        in_time=set(cleared.filter(checkout__in=in_time).values_list("entry_id", flat=True)),
        coming=[
            (c.base_cents, c.charge_ids)
            for c in in_time
            if c.state == CheckoutState.PROCESSING or c.pk in later
        ],
        chosen={
            pk: ids or []
            for pk, ids in cleared.filter(checkout__in=started).values_list(
                "entry_id", "checkout__charge_ids"
            )
        },
        unposted=unposted,
    )


def paid_in_time(entry, open_cents: int, late_from, on) -> bool:
    """Whether bank payments the owners sent before ``late_from`` pay all of
    ``open_cents`` of this charge, although they had not cleared by ``on``: an owner
    pays on the day they send it (owner's rule for late fees, 2026-12-25). A payment
    that fails or comes back pays nothing, so the fee follows then. What was paid after
    ``on`` by other means counts neither for nor against them."""
    from ledger import allocation

    if open_cents <= 0:
        return True
    rows = sent_by(entry.lot_id, entry.account_id, before=late_from, on=on)
    account = entry.account_id or allocation.ALL
    return bool(rows) and allocation.covered_by(entry, on, rows, account=account)


def refused_since(day) -> bool:
    """Whether any owner's bank payment failed, or cleared and came back, since ``day``."""
    import datetime

    from django.utils import timezone

    from payments.models import EventKind, StripeEvent

    since = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    return (
        PendingCheckout.objects.unscoped("late fees: failed lately")
        .filter(method=Method.BANK, state=CheckoutState.FAILED, state_changed_at__gte=since)
        .exists()
        or StripeEvent.objects.unscoped("late fees: came back lately")
        .filter(kind=EventKind.RETURNED, seen_at__gte=since)
        .exists()
    )


def fell_through(entry, late_from, *, since=None) -> bool:
    """Whether bank payments sent before ``late_from`` held this charge's late fee, because
    they would have paid all of it, and one then failed, or cleared and came back (on or
    after ``since``, when given)."""
    from django.utils import timezone

    from payments.models import EventKind, StripeEvent

    rows = PendingCheckout.objects.unscoped("late fees: failed since").filter(
        lot_id=entry.lot_id, account_id=entry.account_id, method=Method.BANK
    )
    sent = [c for c in rows.order_by("created_at", "id") if _sent_before(c, late_from)]
    news = max(late_from, since or late_from)
    lost = {
        c.pk
        for c in sent
        if c.state == CheckoutState.FAILED and timezone.localdate(c.state_changed_at) >= news
    }
    returned = StripeEvent.objects.unscoped("late fees: came back since").filter(
        kind=EventKind.RETURNED, payment__checkout__in=[c.pk for c in sent]
    )
    lost |= {
        e.payment.checkout_id
        for e in returned.select_related("payment")
        if timezone.localdate(e.seen_at) >= news
    }
    if not lost:
        return False
    from ledger import allocation
    from payments.models import StripePayment

    if allocation.load_book(entry.lot_id).remaining(entry.pk) <= 0:
        return False
    # Against the account of the last day in time: a month posted since took nothing of a
    # payment sent before it, and the bank paid nothing twice (#759).
    day = max(late_from - datetime.timedelta(days=1), timezone.localdate(entry.created_at))
    posted = set(
        StripePayment.objects.unscoped("late fees: posted by then")
        .filter(
            checkout__in=[c.pk for c in sent],
            entry__posted_on__lte=day,
            entry__created_at__date__lte=day,  # as ``covered_by`` reads the books of that day
        )
        .values_list("checkout_id", flat=True)
    )
    # One sent in time that cleared after that day held the fee too, as in ``sent_by``.
    cleared = set(
        StripePayment.objects.unscoped("late fees: cleared since")
        .filter(
            checkout__in=[c.pk for c in sent],
            entry__reversed_by__isnull=True,
        )
        .values_list("checkout_id", flat=True)
    )
    waiting = [
        (c.base_cents, c.charge_ids)
        for c in sent
        if c.pk not in posted
        and (c.pk in lost or c.pk in cleared or c.state == CheckoutState.PROCESSING)
    ]
    account = entry.account_id or allocation.ALL
    return allocation.covered_by(entry, day, waiting, account=account, known=True)


def processing(user, lot_id: int, since=None) -> list[dict]:
    """Bank payments still processing on this home's current account, for a
    person who sees the account (the caller checks that, as My account does:
    ``roles.account_lot_ids``). Only payments started on today's ownership
    account, in the viewer's own time, like the receipts beside them
    (SEC-001): a buyer never sees the seller's payment, nor the seller the
    buyer's. All of them: ``covers_balance`` adds them up. Automatic bank payments are included."""
    rows = _on_current_account(PendingCheckout.objects.for_user(user), lot_id)
    if since:
        rows = rows.filter(created_at__date__gte=since)
    rows = list(rows.order_by("created_at", "id"))
    automatic = set(
        AutopayAttempt.objects.for_user(user)
        .filter(checkout_id__in=[r.pk for r in rows])
        .values_list("checkout_id", flat=True)
    )
    return [
        {
            "amount_cents": r.total_cents,
            # What reaches the account (never the surcharge): 0.106.0 review BUG-004.
            "base_cents": r.base_cents,
            "started": r.created_at,
            "automatic": r.pk in automatic,
        }
        for r in rows
    ]


def covers_balance(rows: list[dict], balance_cents: int) -> bool:
    """Whether the bank payments on their way (``processing``) already cover
    the whole amount due (owner 2026-12-13): then My account and the
    dashboard say "Payment processing" instead of "Past due" and do not urge
    paying again. Part of it only: still due (paying is never blocked)."""
    paid = sum(r.get("base_cents", r["amount_cents"]) for r in rows)
    return balance_cents > 0 and paid >= balance_cents


def _pay_url(lot_id: int) -> str:
    from payments import hub

    return settings.PORTAL_BASE_URL + hub.option_url(lot_id, hub.PAY, all=1)


def _date_text(moment) -> str:
    from django.utils import timezone

    day = timezone.localdate(moment)
    return f"{day:%B} {day.day}, {day.year}"


def _payer(checkout: PendingCheckout):
    user = checkout.user
    return user if user is not None and user.is_active and user.email else None


def _to(checkout: PendingCheckout) -> list[str]:
    """Who hears about a bank payment that failed or came back: the payer, or
    for a statement pay-code payment (nobody signed in, D-PAY-CODE) the home's
    owners who chose email, as the receipt does, and only while the payment's
    account is still the home's (catch-up #328, SIR-503)."""
    user = _payer(checkout)
    if user is not None:
        return [user.email]
    if not checkout.pay_code_id:
        return []
    from ledger.accounts import current_account_id
    from ledger.notice_email import current_owner_recipients

    if checkout.account_id != current_account_id(checkout.lot_id):
        return []
    return current_owner_recipients(checkout.lot_id, checkout.account_id)


def _text(checkout: PendingCheckout, about: str, *, key: str) -> None:
    """The same news as a text, to whoever chose payment messages: the payer,
    or for a pay-code payment the home's owners while the account is theirs."""
    from comms import texts
    from ledger.accounts import current_account_id

    user_ids = set()
    if checkout.user_id is not None:
        user_ids = {checkout.user_id}
    elif checkout.pay_code_id and checkout.account_id == current_account_id(checkout.lot_id):
        user_ids = texts.owner_logins(checkout.lot_id, checkout.account_id)
    texts.payment_event(about, user_ids=user_ids, key=key, account_id=checkout.account_id)


@internal("bank payment emails")
def email_failed(checkout: PendingCheckout) -> bool:
    """The bank payment did not go through (before it cleared): nothing was
    taken. Called once, on the checkout's first move to failed. One-time
    payments only. Returns whether an email was queued."""
    if checkout.method != "bank":
        return False
    if AutopayAttempt.objects.filter(checkout_id=checkout.pk).exists():
        return False  # automatic payments email their payers themselves
    _text(checkout, "bank_failed", key=f"checkout:{checkout.pk}:failed")
    to = _to(checkout)
    if not to:
        return False
    from comms.notify import send_now

    lot = checkout.lot
    if _by_code(checkout):
        # Sent to the home's owners, who may not be the one who paid (stand-in SIR-530).
        lines = [
            f"A bank payment of {format_cents(checkout.total_cents)} for {lot.label}, "
            f"started {_date_text(checkout.created_at)} with the pay code on a statement, "
            "didn't go through.",
            "",
            "The bank did not send the money, so nothing was taken and nothing changed on "
            "the home's account. The amount is still due.",
            "",
            *_code_pay_lines(lot.pk),
        ]
        subject = f"[{short_name()}] A bank payment for your home didn't go through"
    else:
        lines = [
            f"Your bank payment of {format_cents(checkout.total_cents)} for {lot.label}, "
            f"started {_date_text(checkout.created_at)}, didn't go through.",
            "",
            "Your bank did not send the money, so nothing was taken and nothing changed on "
            "your account. What you meant to pay is still due.",
            "",
            *_saved_bank_lines(checkout),
            _another_way(),
            _pay_url(lot.pk),
        ]
        subject = f"[{short_name()}] Your bank payment didn't go through"
    body = "\n".join([*lines, "", f"-- \n{settings.SITE_NAME}"])
    send_now(to, subject=subject, body=body)
    return True


def _by_code(checkout: PendingCheckout) -> bool:
    return checkout.user_id is None and bool(checkout.pay_code_id)


def _code_pay_lines(lot_id: int) -> list[str]:
    """How to pay again after a pay-code payment: with the code on a statement, or signed in."""
    from payments import pay_codes

    if not pay_codes.enabled():  # the pay page is gone while switched off (SIR-506)
        return [
            "To pay, sign in to your account:",
            _pay_url(lot_id),
            "No sign-in yet? Ask the board how to pay.",
        ]
    return [
        "To pay, scan or type the pay code on your latest statement:",
        pay_codes.entry_url(),
        "Signed in, you can also pay from your account:",
        _pay_url(lot_id),
    ]


def _saved_bank_lines(checkout: PendingCheckout) -> list[str]:
    """D-SAVED-BANK: the saved bank this payment used or saved can no longer
    be used (made unusable just before this email)."""
    from payments.models import SavedBankEvent, SavedBankKind
    from payments.saved_bank import label

    event = SavedBankEvent.objects.filter(
        checkout_id=checkout.pk, kind=SavedBankKind.UNUSABLE
    ).first()
    if event is None:
        return []
    return [
        f"Your saved bank account ({label(event)}) can no longer be used to pay in the "
        "portal, and nothing will be taken from it again. You can save a bank account again "
        "the next time you pay by bank.",
        "",
    ]


def _another_way() -> str:
    """Online first (owner 2026-12-04): a card or another bank account; a
    check only while checks are accepted (it was named whatever the setting)."""
    from payments.services import checks_accepted

    if checks_accepted():
        return (
            "Please pay another way: by card or from another bank account (or, if you prefer, "
            "by check: My account says where to send it). Make a payment:"
        )
    return "Please pay another way: by card or from another bank account. Make a payment:"


@internal("bank payment emails")
def email_returned(payment, *, reversed_: bool) -> bool:
    """A cleared bank payment came back from the bank. Called once, with the
    "returned" event recorded in the same transaction (the email goes after
    it commits). One-time payments only. Returns whether an email was
    queued."""
    checkout = payment.checkout
    if AutopayAttempt.objects.filter(checkout_id=checkout.pk).exists():
        return False  # autopay._returned_payments tells its payers
    _text(checkout, "bank_returned", key=f"payment:{payment.pk}:returned")
    to = _to(checkout)
    if not to:
        return False
    from comms.notify import send_now

    lot = payment.lot
    if _by_code(checkout):
        what = (
            "The payment was reversed on the home's account, so the amount it paid is due again."
            if reversed_
            else "The board will correct the home's account and let you know what is due."
        )
        lines = [
            f"The bank returned a payment of {format_cents(payment.base_cents)} for "
            f"{lot.label}, made {_date_text(checkout.created_at)} with the pay code on a "
            "statement. The money went back to the bank account it came from.",
            "",
            what,
            "",
            *_code_pay_lines(lot.pk),
        ]
        subject = f"[{short_name()}] A bank payment for your home was returned"
    else:
        what = (
            "The payment was reversed on your account, so the amount it paid is due again."
            if reversed_
            else "The board will correct your account and let you know what is due."
        )
        lines = [
            f"Your bank returned your payment of {format_cents(payment.base_cents)} for "
            f"{lot.label}, made {_date_text(checkout.created_at)}. The money went back to "
            "your bank account.",
            "",
            what,
            "",
            *_saved_bank_lines(checkout),
            _another_way(),
            _pay_url(lot.pk),
        ]
        subject = f"[{short_name()}] Your bank payment was returned"
    body = "\n".join([*lines, "", f"-- \n{settings.SITE_NAME}"])
    send_now(to, subject=subject, body=body)
    return True
