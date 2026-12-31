"""Routine texts each person chooses one by one (D-TEXT-CHOICES, owner
2026-12-22: "an on/off switch for different types of reminders").

Three kinds, each its own switch on My profile and off until the person
turns it on (``community.services.TEXT_CHOICES``):

* ``urgent``: the board's urgent notices (``comms.sms``, sent at once);
* ``dues``: a reminder a few days before the monthly payment is due (rule
  ``texts.dues_reminder_days``), only while something will be owed and
  automatic payments won't pay it;
* ``payments``: a payment went through, didn't go through or came back.

Who may choose which (owner 2026-12-24): urgent notices for anyone with a home
here, the board and the manager; the other two only for owners and household
members, who can pay. ``community.services`` checks it again at every send.

This module queues and sends the last two. A text never carries an amount, a
home, a name or the payment service's name: it says what happened and links to
a page behind sign-in. Each is an extra: the email goes out as before.

A queued text is a ``TextMessage`` row (login, kind, what about; never the
number or the words). It is sent once: marked before the send and never
retried, so nobody gets it twice. Outside ``DAY_STARTS`` to ``DAY_ENDS``
(community time) it waits for the morning, unless it would be out of date by
then. Everything is checked again at the send: the switch, the number, the
login, and the pre-launch message hold (a held one is dropped, not kept: a
dues reminder released weeks later would be wrong).
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from comms import sms
from comms.models import HeldOutcome, TextMessage, TextState, UrgentNotice
from core.scoping import internal, system_access

logger = logging.getLogger(__name__)

DUES = "dues"
PAYMENTS = "payments"
HELPER = "helper"  # the board answered a question sent by text (D-SMS-HELPER)
DAYS_RULE = "texts.dues_reminder_days"
# Routine texts go out from 9 AM until 8 PM, community time. Federal law's
# quiet hours (before 8 AM, after 9 PM; 47 CFR 64.1200(c)(1)) cover sales
# calls and texts, not these; the hour's margin each side is courtesy.
DAY_STARTS = 9
DAY_ENDS = 20
# A payment text still waiting after this long is dropped: the email told them.
PAYMENT_LIFE = timedelta(hours=36)
BOARD_REPLY_LIFE = timedelta(days=3)
# Marked as being sent this long ago and never finished: the worker stopped
# in the middle. It may have gone out, so it is not sent again.
STUCK_AFTER = timedelta(hours=1)

SWITCHES = (
    (
        "urgent",
        "Urgent notices",
        "From the board, for things like a water main break or a road closure. Sent at any hour.",
    ),
    (
        "dues",
        "{Term} reminders",  # the board's word for the charge (D42)
        "A few days before a payment is due. Not sent if automatic payments or credit cover it.",
    ),
    (
        "payments",
        "Payment messages",
        "When an online payment goes through, and when one doesn't.",
    ),
)

WORDS = {
    "dues_due": "your monthly {term} payment is due {due}. Sign in to see it and pay:",
    "payment_received": "we received your payment, thank you. Sign in for your receipt:",
    "autopay_failed": "your automatic payment didn't go through. Sign in to see what to do:",
    "autopay_not_made": "your automatic payment was not made. Sign in to pay:",
    "autopay_year_off": "your yearly automatic payment won't be charged. Sign in for details:",
    "bank_failed": "a bank payment on your account didn't go through. Sign in to pay another way:",
    "board_replied": "the board replied to the question you texted. Sign in to read it:",
    "bank_returned": "a bank payment on your account was returned. Sign in to see what to do:",
}


def switches(chosen: dict[str, bool], kinds) -> list[dict]:
    """The switches for ``kinds`` (``community.services.text_kinds``)."""
    from community.terms import term_text

    return [
        {"kind": kind, "label": term_text(label), "help": words, "on": chosen.get(kind, False)}
        for kind, label, words in SWITCHES
        if kind in kinds
    ]


def _numbers(kind: str, user_ids) -> dict[int, str]:
    """{login id: number} of those who get this kind of text now."""
    from community.services import text_numbers

    if kind != HELPER:
        return text_numbers(kind, user_ids)
    from comms import sms_helper

    found = {pk: sms_helper.number_of(pk) for pk in user_ids}
    return {pk: number for pk, number in found.items() if number}


def _invitation(user_id: int) -> str:
    from accounts.models import User
    from comms import sms_helper
    from community import assistant
    from core import policy

    user = User.objects.filter(pk=user_id).first()
    if user is None or not policy.can(user, assistant.PERMISSION):
        return ""
    return sms_helper.invitation(user=user)


def compose(
    about: str, *, due: datetime.date | None = None, path: str = "", invitation: str = ""
) -> str:
    from community.terms import term_text

    words = term_text(WORDS[about]).replace("{due}", f"{due:%B} {due.day}" if due else "")
    # A charge the board itself calls "Monthly ..." (#475 SIR-701).
    words = re.sub(r"\bmonthly monthly\b", "monthly", words, flags=re.IGNORECASE)
    link = settings.PORTAL_BASE_URL + (path or reverse("my_account"))
    return f"{settings.SITE_NAME}: {words} {link} {invitation}{sms.STOP_NOTE}"


# --- Quiet hours ---------------------------------------------------------------------


def _local(now: datetime.datetime) -> datetime.datetime:
    from community import site_time

    return now.astimezone(site_time.zone())


def daytime(now: datetime.datetime | None = None) -> bool:
    return DAY_STARTS <= _local(now or timezone.now()).hour < DAY_ENDS


# --- Queueing ------------------------------------------------------------------------


def _queue(
    user_ids, *, kind: str, about: str, key: str, expires_at, due=None, account_id=None
) -> int:
    if not sms.available() or not sms.can_send():
        return 0
    made = 0
    for user_id in sorted(_numbers(kind, user_ids)):
        _row, created = TextMessage.objects.unscoped("texts: queue").get_or_create(
            user_id=user_id,
            key=key,
            defaults={
                "kind": kind,
                "about": about,
                "due_on": due,
                "expires_at": expires_at,
                "account_id": account_id,
            },
        )
        made += created
    if made:
        transaction.on_commit(_wake_worker, robust=True)
    return made


def _wake_worker() -> None:
    """Ask the worker to send what is waiting (one waiting job is enough)."""
    from procrastinate.exceptions import AlreadyEnqueued

    from comms.tasks import send_texts

    with contextlib.suppress(AlreadyEnqueued), transaction.atomic():
        send_texts.defer()


def payment_event(about: str, *, user_ids, key: str, account_id: int | None = None) -> int:
    """Queue a payment text to those of ``user_ids`` who chose them. Called
    beside the email, inside the payment's own transaction: a problem here is
    logged and never touches the payment. ``account_id``: the account the
    payment is on, checked again at the send."""
    try:
        with transaction.atomic():
            return _queue(
                [u for u in user_ids if u],
                kind=PAYMENTS,
                about=about,
                key=key,
                expires_at=timezone.now() + PAYMENT_LIFE,
                account_id=account_id,
            )
    except Exception as exc:  # the payment and its email stand
        logger.warning("texts.not_queued", extra={"exc_type": type(exc).__name__})
        return 0


def queue_board_reply(user_id: int, *, request_id: int, message_id: int) -> int:
    return _queue(
        [user_id],
        kind=HELPER,
        about="board_replied",
        key=f"{HELPER}:{request_id}:{message_id}",
        expires_at=timezone.now() + BOARD_REPLY_LIFE,
    )


def _request_path(row: TextMessage) -> str:
    """The page of the request a ``HELPER`` text is about."""
    return reverse("request_detail", args=[int(row.key.split(":")[1])])


def _still_theirs(row: TextMessage) -> bool:
    """The person may still open the request the board replied on."""
    from django.http import Http404

    from accounts.models import User
    from comms import threads

    try:
        threads.subject_for("request", int(row.key.split(":")[1]), User.objects.get(pk=row.user_id))
    except (Http404, User.DoesNotExist):
        return False
    return True


def owner_logins(lot_id: int, account_id: int) -> set[int]:
    """The logins of the home's owners on the deed today and its household
    members, on this ownership account: a sale recorded meanwhile never texts
    the buyers."""
    from community.models import Ownership

    with system_access("payment text recipients"):
        owners = set(
            Ownership.objects.active()
            .filter(lot_id=lot_id, account_id=account_id, person__user__isnull=False)
            .values_list("person__user_id", flat=True)
        )
    return owners | household_logins(account_id)


def _on_account(user_id: int, account_id: int) -> bool:
    """Whether this login is still a household member of the account, or an
    owner on it (to its sale, for the payment the seller made): a link to
    another home is not enough."""
    from django.db.models import F, Q

    from community.models import AccountContact, ContactKind, Ownership

    with system_access("payment text: still on the account"):
        # A household member who could pay until the sale, as its email goes (payer_emails).
        until_the_sale = AccountContact.objects.filter(
            account_id=account_id,
            person__user_id=user_id,
            kind=ContactKind.AUTHORIZED,
            end_date__gte=F("account__closed_on"),
        )
        owner = Ownership.objects.filter(account_id=account_id, person__user_id=user_id).filter(
            Q(end_date__isnull=True)
            | Q(end_date__gt=timezone.localdate())
            | Q(end_date__gte=F("account__closed_on"))
        )
        if owner.exists() or until_the_sale.exists():
            return True
    return user_id in household_logins(account_id)


def household_logins(account_id: int) -> set[int]:
    """The logins of an ownership account's household members, who can pay it
    (never a view-only contact or a tenant). None once the account is closed."""
    with system_access("household text recipients"):
        return set(
            _household_on(timezone.localdate())
            .filter(account_id=account_id, person__user__isnull=False)
            .values_list("person__user_id", flat=True)
        )


# --- Dues reminders ------------------------------------------------------------------


def _owners_on(due_on: datetime.date):
    """Owners now who still own on the due day: with a sale recorded ahead,
    what comes due after it is the buyers' (0.162 review SIR-504)."""
    from django.db.models import Q

    from community.models import Ownership

    return Ownership.objects.active().filter(Q(end_date__isnull=True) | Q(end_date__gt=due_on))


def _household_on(due_on: datetime.date):
    """Household members now whose link, and whose owners' account, still
    stands on the due day. View-only contacts and tenants can't pay."""
    from django.db.models import Q

    from community.models import AccountContact, ContactKind, open_account_q

    return (
        AccountContact.objects.active()
        .filter(kind=ContactKind.AUTHORIZED)
        .filter(open_account_q())
        .filter(Q(end_date__isnull=True) | Q(end_date__gt=due_on))
        .filter(Q(account__closed_on__isnull=True) | Q(account__closed_on__gt=due_on))
    )


def _payers_on(due_on: datetime.date, **person) -> set[tuple[int, int]]:
    """(login, home) of everyone who could pay what comes due that day."""
    who = {"person__user__isnull": False, **person}
    return set(_owners_on(due_on).filter(**who).values_list("person__user_id", "lot_id")) | set(
        _household_on(due_on).filter(**who).values_list("person__user_id", "account__lot_id")
    )


def next_due_on(today: datetime.date) -> datetime.date:
    from community.rules import rule

    day = min(int(rule("dues.due_day") or 1), 28)
    if today.day < day:
        return today.replace(day=day)
    first = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    return first.replace(day=day)


@internal("dues reminder texts")
def _will_owe(lot_id: int, due_on: datetime.date, today: datetime.date) -> bool:
    """Will the home's owners have something to pay by hand on ``due_on``?
    Not when credit covers it, automatic payments will pay it, or the account is
    with the attorney (D169: nothing from the portal)."""
    from ledger import allocation, carried_stage, collection_holds, services
    from ledger.accounts import current_account_id
    from ledger.models import EntryKind
    from payments import autopay, autopay_pause, bank_status, opening_hold

    if carried_stage.with_attorney(lot_id, today) or collection_holds.in_force(lot_id):
        return False
    account_id = current_account_id(lot_id)
    if not (autopay_pause.paused() or opening_hold.holds(lot_id)) and autopay.will_pay(
        account_id, f"{due_on:%Y-%m}"
    ):
        return False
    # A bank payment on its way counts as paid: never urge paying twice.
    on_the_way = bank_status.one_time_processing(lot_id)
    balance = services.balance(lot_id, account=account_id) - sum(c for c, _ids in on_the_way)
    for charge in services.upcoming_charges(balance, lot_id=lot_id, months=1, on=today):
        if charge.due_on == due_on:
            return not charge.covered_by_credit
    # Posted ahead of its due day: still open?
    period = f"{due_on:%Y-%m}"
    owed = [
        view
        for view in allocation.charges(lot_id, open_only=True, account=account_id)
        if view.entry.kind == EntryKind.ASSESSMENT and view.entry.period == period
    ]
    coming = allocation.on_the_way_to(
        lot_id, on_the_way, [view.entry.pk for view in owed], account=account_id
    )
    return sum(view.open_cents for view in owed) > coming


def queue_dues_reminders(today: datetime.date | None = None) -> int:
    """Once a day: from ``texts.dues_reminder_days`` days before the due day
    until the day before it, one text per person and month, however many homes
    they own. A missed day is made up while the due day is still ahead."""
    from audit.services import record_event
    from community.rules import rule
    from community.services import TEXT_CHOICES
    from ledger import go_live

    today = today or timezone.localdate()
    days = int(rule(DAYS_RULE) or 0)
    if days <= 0 or not sms.available() or not sms.can_send():
        return 0
    due_on = next_due_on(today)
    if today < due_on - timedelta(days=days):
        return 0
    # Before the portal's first charge it takes no money and nothing is due.
    if go_live.before_first_charge(today):
        return 0
    period = f"{due_on:%Y-%m}"
    with system_access("dues reminder texts"):
        homes = sorted(_payers_on(due_on, **{f"person__contact__{TEXT_CHOICES[DUES]}": True}))
        lots: dict[int, bool] = {}
        people: set[int] = set()
        for user_id, lot_id in homes:
            if lot_id not in lots:
                lots[lot_id] = _will_owe(lot_id, due_on, today)
            if lots[lot_id]:
                people.add(user_id)
        made = _queue(
            people,
            kind=DUES,
            about="dues_due",
            key=f"dues:{period}",
            due=due_on,
            expires_at=timezone.make_aware(
                datetime.datetime.combine(due_on, datetime.time.min),
                _local(timezone.now()).tzinfo,
            ),
        )
    if made:
        record_event("sms.dues_queued", actor=None, metadata={"period": period, "count": made})
    return made


# --- Sending -------------------------------------------------------------------------


def _finish(pk: int, state: str) -> None:
    TextMessage.objects.unscoped("texts: result").filter(pk=pk).update(
        state=state, finished_at=timezone.now()
    )


def _still_wanted(row: TextMessage) -> str:
    """The number to text now, or "" when this one should not go any more."""
    from comms import mailhold

    number = _numbers(row.kind, [row.user_id]).get(row.user_id, "")
    if not number:
        return ""
    if row.kind == PAYMENTS and row.account_id and not _on_account(row.user_id, row.account_id):
        return ""
    if row.kind == HELPER and not _still_theirs(row):
        return ""
    if row.kind == DUES:
        from community.rules import rule

        if int(rule(DAYS_RULE) or 0) <= 0:
            return ""  # the board switched reminders off meanwhile
        today = timezone.localdate()
        with system_access("dues reminder still due"):
            homes = _payers_on(row.due_on, person__user_id=row.user_id)
            if not any(_will_owe(lot_id, row.due_on, today) for _user, lot_id in homes):
                return ""
    if mailhold.active() and not mailhold.number_allowed(number):
        mailhold.note_held(mailhold.TEXT, kind="text", area=row.kind)
        return ""
    return number


def _number_had_it(row: TextMessage, number: str) -> bool:
    """Someone else's phone with this same number got the same text already
    (two people of a home on one phone, #687): it goes once per number."""
    others = (
        TextMessage.objects.unscoped("texts: shared number")
        .filter(key=row.key, state=TextState.SENT)
        .exclude(pk=row.pk)
        .values_list("user_id", flat=True)
    )
    return number in _numbers(row.kind, list(others)).values()


def send_queued(now: datetime.datetime | None = None) -> dict[str, int]:
    """Worker: send what is waiting, once each. Nothing in quiet hours."""
    from audit.services import record_event
    from community.services import stop_sms

    fixed, now = now, now or timezone.now()
    counts = {"sent": 0, "failed": 0, "skipped": 0}
    rows = TextMessage.objects.unscoped("texts: send")
    rows.filter(state=TextState.SENDING, started_at__lt=now - STUCK_AFTER).update(
        state=TextState.FAILED, finished_at=now
    )
    counts["skipped"] += rows.filter(state=TextState.QUEUED, expires_at__lte=now).update(
        state=TextState.SKIPPED, finished_at=now
    )
    if not daytime(now) or not sms.available() or not sms.can_send():
        return counts
    out = sms.provider()
    for pk in list(rows.filter(state=TextState.QUEUED).values_list("pk", flat=True)):
        if not daytime(fixed or timezone.now()):
            break  # the evening came during a long batch: the rest wait for morning
        # Taken by exactly one worker, and never sent a second time.
        if not rows.filter(pk=pk, state=TextState.QUEUED).update(
            state=TextState.SENDING, started_at=now
        ):
            continue
        row = rows.get(pk=pk)
        number = _still_wanted(row)
        if not number or _number_had_it(row, number):
            _finish(pk, TextState.SKIPPED)
            counts["skipped"] += 1
            continue
        try:
            path = _request_path(row) if row.kind == HELPER else ""
            body = compose(
                row.about, due=row.due_on, path=path, invitation=_invitation(row.user_id)
            )
            result = out.send(number, body)
        except sms.SmsError:
            result = sms.SendResult(ok=False)
        _finish(pk, TextState.SENT if result.ok else TextState.FAILED)
        counts["sent" if result.ok else "failed"] += 1
        if result.opted_out and stop_sms(number=number):  # they replied STOP: every kind goes off
            record_event("sms.opted_out", actor=None, metadata={"by": "phone company"})
    return counts


# --- For the board: how many went out -------------------------------------------------


def sent_this_month(now: datetime.datetime | None = None) -> dict[str, int]:
    """Texts sent since the 1st (community time), by kind: counts only."""
    from django.db.models import Sum
    from django.db.models.functions import Coalesce

    from audit.models import AuditEvent
    from comms import sms_helper

    start = _local(now or timezone.now()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    sent = TextMessage.objects.unscoped("texts: month count").filter(
        state=TextState.SENT, finished_at__gte=start
    )
    # An urgent text the pre-launch hold kept, on the day it was let go (#568).
    let_go = HeldOutcome.objects.filter(
        outcome=HeldOutcome.Outcome.RELEASED,
        held__channel="text",
        reason="urgent",
        at__gte=start,
    ).count()
    out = {
        "urgent": let_go
        + (
            UrgentNotice.objects.annotate(at=Coalesce("finished_at", "created_at"))
            .filter(at__gte=start)
            .aggregate(n=Sum("sent_count"))["n"]
            or 0
        ),
        "dues": sent.filter(kind=DUES).count(),
        "payments": sent.filter(kind=PAYMENTS).count(),
        "helper": sms_helper.sent_since(start) + sent.filter(kind=HELPER).count(),
        # The audit has one only for a code that went out; a held or refused
        # one is not counted.
        "codes": AuditEvent.objects.filter(action="sms.code_sent", occurred_at__gte=start).count(),
    }
    out["total"] = sum(out.values())
    return out
