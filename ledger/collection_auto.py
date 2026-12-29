"""The reminder and the first two collection notices go out by themselves
(D-COLLECT-AUTO, owner 2026-12-24).

Off until a board member proposed it with its limits and another approved it
(``operations.standing``). The board's adopted, cited collection policy decides when
a step is due (``ledger.collection_policy``); on working days the portal then takes
the reminder email, the first and the second notice under that approval, the notices
by paper through PostGrid (certified as Letters says) with the usual email copy. The
final notice, a payment plan, the attorney and the court stay with people.

Everything that is a person's to judge waits and shows on My items:

* a home on hold (hardship, dispute, bankruptcy, payment on its way, other), on a
  payment plan or with one waiting, or with the attorney;
* one with an open billing question, a payment under way or a bank deposit that may
  be theirs, one that owes more than the limit, and a board member's own home;
* a letter that can't be made, addressed or paid for within the limit;
* the whole day: old bank information, a mail service that can't be used, or more
  notices than the board allows in one day (``run``).
"""

from __future__ import annotations

import datetime
import re
from itertools import accumulate

from django.conf import settings
from django.db import transaction
from django.db.models import Max, Q
from django.urls import reverse
from django.utils import timezone

from core import conflicts
from core.money import format_cents
from core.policy import SYSTEM, can
from core.scoping import system_access
from ledger import bank_news, go_live
from ledger import collection_policy as cp
from ledger.models_auto import CollectionAutoStep as Auto
from operations import standing
from operations.standing_specs import COLLECTION

JOB = "collection_notices"
STEPS = (cp.REMINDER, cp.FIRST, cp.SECOND)
AFTER_REMINDER = 7  # days between the portal's reminder and the first notice
SAY_AGAIN = 21  # days until the same stop, or the same home left to a person, is said again
PATIENCE = 4  # days past due before people are asked about a step the portal didn't take

NOT_MAILED = "the first notice isn't marked as mailed"
HAS_PLAN = "a payment plan waits for the board's decision"
QUESTION = "a billing question from this home is still open"
ON_ITS_WAY = "a bank payment is on its way"
RETRY = "a failed automatic payment is about to be tried again"
POSTED_LATE = "an automatic payment is about to charge a month that was posted late"
DEPOSIT = "a bank deposit that may be this owner's payment isn't on the account yet"
SAME_AMOUNT = "a bank deposit that names nobody is exactly what this home owes"
CREDIT = "an expense claim credit that would pay what this home owes isn't on the account yet"
MAIL_DOWN = "the mail service did not take the reminder, so it is tried again"
TURN = "more notices are due than go out in one day, so it follows on a next working day"
# Time settles these, so nobody is asked: the page shows them and the portal goes on by itself.
ONLY_WAITS = (ON_ITS_WAY, RETRY, POSTED_LATE, SAME_AMOUNT, CREDIT, TURN, MAIL_DOWN)
BOARD_HOME = "it is a board member's own home"
REFUSED = "the portal's checks refused it; the home's collection page says why"
OVER = "it owes more than the {most} the portal may write about"


class _Waits(Exception):
    """This step waits for a person; the message says why (no names, no homes)."""


# --- When it may run --------------------------------------------------------------------


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    from comms import auto_mail

    if not cp.active():
        return "Record the board's collection policy first."
    if any(not s["citation"] for s in cp.steps() if s["key"] in STEPS and s["days"] is not None):
        return "Add the citation of the board's resolution to each step of the collection policy."
    if go_live.first_charge_on() is None:
        return "Record the first charge date first."
    if problem := auto_mail.not_ready():
        return problem
    if bank_news.seen_until() is None:
        return "Connect the bank account that takes owners' payments, or import its statement."
    if not _sent_by_hand():
        return (
            "Send one collection notice through PostGrid yourselves first and look at what "
            "arrives. Then the portal can take over."
        )
    return ""


def _sent_by_hand() -> bool:
    from comms import auto_mail, print_mail
    from comms.models import CaseLetterCopy, ProviderMailing

    with system_access("automatic collection notices"):
        rows = ProviderMailing.objects.filter(
            Q(mailing_id__in=CaseLetterCopy.objects.values("mailing_id"))
            | Q(mailing__shared_values__document__kind="collection_notice"),
            provider=print_mail.POSTGRID,
            sent_by__isnull=False,
            pieces_count__gt=0,
        )
        return (rows.filter(live=True) if auto_mail.live_wanted() else rows).exists()


# --- What a person looks at -----------------------------------------------------------------


def board_homes() -> set[int]:
    """The homes of today's board members, with or without a login."""
    from community.models import BoardSeat, Lot, Ownership
    from community.services import board_user_ids

    with system_access("automatic collection: board members' homes"):
        people = BoardSeat.objects.active().values("person_id")
        out = set(
            Ownership.objects.active().filter(person_id__in=people).values_list("lot_id", flat=True)
        )
        from django.contrib.auth import get_user_model

        for user in get_user_model().objects.filter(pk__in=board_user_ids()):
            for lot in Lot.objects.exclude(pk__in=out):
                if conflicts.is_own(user, lot):
                    out.add(lot.pk)
    return out


def payment_concerns(lot_ids) -> dict[int, str]:
    """{lot id: why} of the homes that may have paid already."""
    from ledger import statement_checks
    from ledger.accounts import current_account_id
    from operations import claim_credit
    from payments.autopay import posted_late_cents, retry_cents
    from payments.bank_status import all_processing_cents

    if not lot_ids:
        return {}
    today = timezone.localdate()
    deposits = statement_checks._deposits(today, today)  # the last weeks' lines
    unnamed = _unnamed_deposits(today)
    credits = claim_credit.waiting_accounts()
    out = {}
    for lot_id in lot_ids:
        account_id = current_account_id(lot_id)
        if all_processing_cents(lot_id) > 0:
            out[lot_id] = ON_ITS_WAY
        elif retry_cents(lot_id) > 0:
            out[lot_id] = RETRY
        elif posted_late_cents(lot_id):
            out[lot_id] = POSTED_LATE
        elif account_id in deposits:
            out[lot_id] = DEPOSIT
        elif account_id in credits and credits[account_id] >= _open_cents(lot_id, account_id):
            out[lot_id] = CREDIT
        elif unnamed and unnamed & _amounts_owed(lot_id, account_id):
            out[lot_id] = SAME_AMOUNT
    return out


def _unnamed_deposits(today: datetime.date) -> set[int]:
    """The amounts of recent bank deposits not in the books whose words name no owner:
    a payment from a spouse's or a business's account looks like that."""
    from ledger.bankfeeds import matching, owner_hints
    from ledger.books import coding
    from ledger.statement_checks import DEPOSIT_DAYS

    since = today - datetime.timedelta(days=DEPOSIT_DAYS)
    handled = coding.handled_line_ids()  # the books say already what these are
    lines = [
        x
        for x in matching.unmatched_lines(limit=1000)
        if x.posted_on >= since and x.pk not in handled
    ]
    named = {s["line"].pk for s in owner_hints.suggestions(lines)}
    return {x.amount_cents for x in matching.unrecorded(lines) if x.pk not in named}


def _amounts_owed(lot_id: int, account_id: int | None) -> set[int]:
    """What an owner would pay in one payment: one of the open charges, or the oldest
    ones together (what a notice asked for) up to all of them."""
    from ledger import allocation

    rows = [
        v
        for v in allocation.open_charges(lot_id, account=account_id or allocation.ALL)
        if not v.reversed
    ]
    oldest = accumulate(v.open_cents for v in sorted(rows, key=lambda v: (v.due_on, v.entry.pk)))
    return {*oldest, *(v.open_cents for v in rows), *(v.entry.amount_cents for v in rows)}


def _open_cents(lot_id: int, account_id: int | None) -> int:
    from ledger import allocation

    return sum(
        v.open_cents
        for v in allocation.open_charges(lot_id, account=account_id or allocation.ALL)
        if not v.reversed
    )


def _asked(lot_ids) -> set[int]:
    """Homes with a billing question nobody has answered yet."""
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest, RequestType

    with system_access("automatic collection: open billing questions"):
        return set(
            OwnerRequest.objects.filter(
                lot_id__in=lot_ids,
                request_type=RequestType.BILLING,
                state__in=OPEN_REQUEST_STATES,
            ).values_list("lot_id", flat=True)
        )


def _plan_waits(lot_ids) -> set[int]:
    from ledger import payment_plans
    from ledger.models import PaymentPlan

    with system_access("automatic collection: payment plans waiting"):
        plans = PaymentPlan.objects.filter(lot_id__in=lot_ids)
        return {p.lot_id for p in plans if payment_plans.status(p) == "proposed"}


def _first_mailed_on(case_id: int) -> datetime.date | None:
    """The day the case's first notice went on paper, whether through Paper mail's copy
    or Send on the case; None: PostGrid didn't take it, or nobody mailed it."""
    from comms import auto_mail
    from comms.models import (
        CaseLetterCopy,
        Mailing,
        MailingEvent,
        MailingEventKind,
        ProviderMailing,
    )
    from ledger.models import LetterKind

    with system_access("automatic collection: first notices mailed"):
        copies = CaseLetterCopy.objects.filter(
            letter__case_id=case_id, letter__kind=LetterKind.FIRST
        ).values_list("mailing_id", flat=True)
        sent = Mailing.objects.filter(
            shared_values__document__kind="collection_notice",
            shared_values__document__key=f"{case_id}-{LetterKind.FIRST.value}",
        ).values_list("pk", flat=True)
        ids = {*copies, *sent}
        days = list(
            MailingEvent.objects.filter(
                mailing_id__in=ids, kind=MailingEventKind.MAILED
            ).values_list("mailed_on", flat=True)
        )
        if not auto_mail.live_wanted():  # the test site: PostGrid took it, nothing is mailed
            rows = ProviderMailing.objects.filter(mailing_id__in=ids)
            days += [timezone.localdate(at) for at in rows.values_list("sent_at", flat=True)]
    return min(days, default=None)


def _first_days(lines) -> dict[int, datetime.date | None]:
    """{lot id: the day its first notice was mailed} of the homes due a second one. A
    stage carried over from the manager before has no letter here, and none to look for."""
    from ledger.models import CollectionLetter, LetterKind

    cases = {t.case.pk: t.lot.pk for t in lines if t.next_key == cp.SECOND and t.case}
    with system_access("automatic collection: first notices mailed"):
        have = CollectionLetter.objects.filter(case_id__in=cases, kind=LetterKind.FIRST)
        return {cases[pk]: _first_mailed_on(pk) for pk in have.values_list("case_id", flat=True)}


def concerns(lines: list[cp.Timeline], most_cents: int) -> dict[int, str]:
    """{lot id: why its step waits for a person}."""
    ids = [t.lot.pk for t in lines]
    if not ids:
        return {}
    out = payment_concerns(ids)
    out |= dict.fromkeys(_asked(ids), QUESTION)
    out |= dict.fromkeys(_plan_waits(ids), HAS_PLAN)
    out |= {k: NOT_MAILED for k, day in _first_days(lines).items() if day is None}
    over = OVER.format(most=format_cents(most_cents))
    out |= {t.lot.pk: over for t in lines if t.past_due_cents > most_cents}
    out |= dict.fromkeys(board_homes() & set(ids), BOARD_HOME)
    return out


def _week_after_reminder(lot_ids) -> dict[int, datetime.date]:
    """{lot id: a week after its last reminder email}: the first notice waits until then."""
    from ledger.models import CourtesyReminder

    with system_access("automatic collection: reminders sent"):
        rows = CourtesyReminder.objects.filter(lot_id__in=lot_ids).values("lot_id")
        return {
            r["lot_id"]: timezone.localdate(r["last"]) + datetime.timedelta(days=AFTER_REMINDER)
            for r in rows.annotate(last=Max("sent_at"))
        }


def _next_reminder(lot_ids) -> dict[int, datetime.date]:
    """{lot id: the first of next month} of the homes reminded this month already."""
    from ledger.models import CourtesyReminder

    today = timezone.localdate()
    day = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    with system_access("automatic collection: reminders sent this month"):
        rows = CourtesyReminder.objects.filter(lot_id__in=lot_ids, period=f"{today:%Y-%m}")
        return dict.fromkeys(rows.values_list("lot_id", flat=True), day)


def _due(today: datetime.date) -> list[cp.Timeline]:
    """The homes with a step the portal may take today."""
    lines = [t for t in cp.timelines(today=today).values() if t.due and t.next_key in STEPS]
    days = _from(lines)
    return [t for t in lines if days.get(t.lot.pk, today) <= today]


def _from(lines) -> dict[int, datetime.date]:
    """{lot id: the day the portal takes its step} where that is later than the policy's
    own day: one reminder a month, a first notice a week after the
    reminder, a second one the policy's notice days after the first was mailed."""
    from community.rules import rule

    days = datetime.timedelta(days=int(rule("collections.notice_days") or 10))
    first = [t.lot.pk for t in lines if t.next_key == cp.FIRST]
    again = [t.lot.pk for t in lines if t.next_key == cp.REMINDER]
    return (
        (_next_reminder(again) if again else {})
        | _week_after_reminder(first)
        | {k: day + days for k, day in _first_days(lines).items() if day is not None}
    )


# --- The run ------------------------------------------------------------------------------


def _same_reason(before: str, now: str) -> bool:
    """The same stop, whatever number it counts today: 3 homes, then 4, is not news (#702)."""
    return re.sub(r"[0-9]+", "#", before) == re.sub(r"[0-9]+", "#", now)


def record(row, outcome: str, *, lot=None, step: str = "", reason: str = "", **fields) -> bool:
    """Keep what happened; False when it only repeats what was said last."""
    from audit.services import record_event

    if outcome != Auto.SENT:
        with system_access("automatic collection steps"):
            last = Auto.objects.filter(lot=lot, step=step).first()
            since = Auto.objects.filter(outcome=Auto.SENT, pk__gt=last.pk if last else 0)
            if lot is not None:
                since = since.filter(lot=lot)
            elif step:
                since = since.filter(step=step)
            else:
                since = since.exclude(step=Auto.LATE_FEE)
            sent_since = since.exists()
        if (
            last is not None
            and not sent_since
            and (last.outcome, last.standing_id) == (outcome, row.pk)
            and _same_reason(last.reason, reason[:300])
            and timezone.localdate(last.at)
            > timezone.localdate() - datetime.timedelta(days=SAY_AGAIN)
        ):
            return False
    made = Auto.objects.create(
        standing=row, lot=lot, step=step, outcome=outcome, reason=reason[:300], **fields
    )
    record_event(
        "collections.auto_step",
        actor=None,
        target=made,
        metadata={
            "lot_id": lot.pk if lot is not None else None,
            "step": step,
            "outcome": outcome,
            "standing_id": row.pk,
        },
    )
    return True


def _day_problem(row, limits: dict, notices: int) -> str:
    from comms import auto_mail

    if problem := bank_news.problem(limits["bank_days"]):
        return problem
    if not notices:
        return ""  # a reminder email needs no mail service
    if problem := auto_mail.problem(standing.state(row)):
        return problem
    if not row.category.active:
        return "its expense line is no longer used"
    return ""


def _room(limits: dict) -> int:
    """How many more notices may go today."""
    with system_access("automatic collection: notices sent today"):
        sent = Auto.objects.filter(
            outcome=Auto.SENT, step__in=(cp.FIRST, cp.SECOND), at__date=timezone.localdate()
        ).count()
    return max(limits["day_notices"] - sent, 0)


def run(today: datetime.date | None = None) -> str:
    """Take today's reminders and first and second notices; what it did."""
    on = standing.in_force(COLLECTION)
    if on is None:
        return "off"
    today = today or timezone.localdate()
    row, limits = on.approval, on.limits
    if go_live.first_charge_on() is None or go_live.before_first_charge(today):
        return "nothing"
    lines = _due(today)
    waits = concerns(lines, limits["owed_cents"])
    go = [t for t in lines if t.lot.pk not in waits]
    if go and (problem := _day_problem(row, limits, sum(t.next_key != cp.REMINDER for t in go))):
        if record(row, Auto.STOPPED, reason=problem):
            _tell_board(problem)
        return Auto.STOPPED
    for t in lines:
        if t.lot.pk in waits:
            record(row, Auto.HELD, lot=t.lot, step=t.next_key, reason=waits[t.lot.pk])
    sent = sum(_take(t, on) for t in go if t.next_key == cp.REMINDER)
    # Never more notices in a day than the board allows, the longest due first. One that
    # can't go takes nobody's place.
    room, later = _room(limits), []
    for t in sorted(go, key=lambda t: (t.due_on, t.lot.pk)):
        if t.next_key == cp.REMINDER:
            continue
        if room <= 0:
            later.append(t)
        elif _take(t, on):
            sent, room = sent + 1, room - 1
    if later and not _said_spread(today):
        _tell_spread(len(later), limits["day_notices"])
    for t in later:
        record(row, Auto.HELD, lot=t.lot, step=t.next_key, reason=TURN)
    if not sent and stopped() is not None:
        record(row, Auto.CLEARED)  # people sent them, the owners paid, or each home waits
    return f"{sent} sent"


def _take(t: cp.Timeline, st) -> bool:
    """One home's step under the approval ``st``: all of it or none of it."""
    from comms import auto_mail, papermail, print_mail

    row, limits = st.approval, st.limits
    # Again just before it goes: the homes before it took a while.
    if why := concerns([t], limits["owed_cents"]).get(t.lot.pk):
        record(row, Auto.HELD, lot=t.lot, step=t.next_key, reason=why)
        return False
    if t.next_key == cp.REMINDER:
        return _remind(t, st)
    try:
        with transaction.atomic():
            if not standing.hold(st):
                return False
            result = cp.take_step(t.lot, t.next_key, actor=SYSTEM)
            if result.mailing is None:
                raise _Waits("its paper letter can't be made; the home's address may be missing")
            fields = _mail(result, row, limits)
            record(row, Auto.SENT, lot=t.lot, step=t.next_key, **fields)
        return True
    except (_Waits, auto_mail.Refused) as exc:
        why = str(exc)
    except (cp.CollectionPolicyError, papermail.PaperMailError, print_mail.PrintMailError):
        why = REFUSED
    record(row, Auto.HELD, lot=t.lot, step=t.next_key, reason=why)
    return False


def _remind(t: cp.Timeline, st) -> bool:
    """The reminder email. Not in one transaction with the rest: what the mail service
    refused stays on record (SIR-6301)."""
    if not standing.same(st):
        return False
    row = st.approval
    try:
        cp.take_step(t.lot, t.next_key, actor=SYSTEM)
    except cp.MailNotTaken:
        why = MAIL_DOWN
    except cp.CollectionPolicyError:
        why = REFUSED
    else:
        return record(row, Auto.SENT, lot=t.lot, step=t.next_key)
    record(row, Auto.HELD, lot=t.lot, step=t.next_key, reason=why)
    return False


def _mail(result: cp.StepResult, row, limits: dict) -> dict:
    """Hand the notice to PostGrid; the worker mails it once this is committed."""
    from comms import auto_mail, service_send
    from ledger.models import CollectionLetter

    cents = auto_mail.cost(result.mailing, limits["batch_cents"])
    service_send.queue(result.mailing, actor=SYSTEM, category=row.category, standing=row)
    letter = CollectionLetter.objects.unscoped("automatic notice").get(
        case=result.case, kind=result.letter_kind
    )
    return {"letter": letter, "estimated_cents": cents}


def _said_spread(today: datetime.date) -> bool:
    since = today - datetime.timedelta(days=SAY_AGAIN)
    with system_access("automatic collection: notices spread over days"):
        return Auto.objects.filter(reason=TURN, at__date__gt=since).exists()


def _tell_spread(waiting: int, most: int) -> None:
    from comms.notify import send_now
    from community.services import board_emails

    send_now(
        board_emails(),
        subject="Collection notices go out over several days",
        body=(
            f"More collection notices are due than the {most} the board allows in one day. The "
            f"longest due go first; {waiting} follow on the next working days.\n\n"
            "What to do: nothing. To look at them, open Collections:\n"
            f"{settings.PORTAL_BASE_URL}{reverse('collections')}\n"
        ),
        board=True,
        area="Collections",
    )


def _tell_board(why: str) -> None:
    from comms.notify import send_now
    from community.services import board_emails

    send_now(
        board_emails(),
        subject="Collection notices were not sent",
        body=(
            f"The portal did not send today's collection notices: {why}.\n\n"
            "What to do: look into it. It tries again on the next working day, or send them "
            "yourself on Collections:\n"
            f"{settings.PORTAL_BASE_URL}{reverse('collections')}\n"
        ),
        board=True,
        area="Collections",
    )


def failed(send) -> None:
    """PostGrid didn't take a notice that is on the case already: people mail it."""
    from comms import print_mail
    from comms.models import ServiceSendStep
    from comms.notify import send_now
    from community.services import board_emails

    with system_access("automatic collection notices"):
        end = ServiceSendStep.objects.filter(send=send, kind=ServiceSendStep.FAILED).last()
    # Letters PostGrid may still print, whatever stopped the send.
    loose = end is not None and any(end.result.get(k) for k in ("left", "lost", "unresolved"))
    url = reverse("paper_mail_detail", args=[send.mailing_id])
    if print_mail.on_hold(send.mailing):
        send_now(
            board_emails(),
            subject="A collection notice was stopped by the hold",
            body=(
                "A home was put on hold before the portal finished sending its collection "
                "notice. "
                + (
                    "PostGrid may still have the letter and mail it. Its email copy may have "
                    "gone out already.\n\n"
                    "What to do: open the mailing, see what it says, and cancel the letter on "
                    f"PostGrid's dashboard:\n{settings.PORTAL_BASE_URL}{url}\n"
                    if loose
                    else "The letter was not mailed. Its email copy may have gone out already.\n\n"
                    "What to do: nothing while the hold stands. After it is lifted, look at the "
                    f"mailing:\n{settings.PORTAL_BASE_URL}{url}\n"
                )
            ),
            board=True,
            area="Collections",
        )
        return
    send_now(
        board_emails(),
        subject="A collection notice was not mailed",
        body=(
            "PostGrid did not take a collection notice the portal sent. Its email copy may "
            "have gone out already.\n\n"
            "What to do: open the mailing, then send it again or print and mail it:\n"
            f"{settings.PORTAL_BASE_URL}{url}\n"
        ),
        board=True,
        area="Collections",
    )


# --- What people see ----------------------------------------------------------------------


def _last_steps() -> dict[tuple[int, str], Auto]:
    with system_access("automatic collection steps"):
        rows = Auto.objects.filter(lot__isnull=False).order_by("lot_id", "step", "-id")
        return {(r.lot_id, r.step): r for r in rows.distinct("lot_id", "step")}


def stopped() -> Auto | None:
    """The stop nothing went out since, while it is on."""
    if standing.shown(COLLECTION) is None:
        return None
    with system_access("automatic collection steps"):
        last = Auto.objects.exclude(step=Auto.LATE_FEE).filter(lot__isnull=True).first()
        if last is None or last.outcome != Auto.STOPPED:
            return None
        sent = Auto.objects.filter(outcome=Auto.SENT, step__in=STEPS, pk__gt=last.pk)
        return None if sent.exists() else last


def notes(lines) -> dict[int, tuple[bool, str]]:
    """{lot id: (the portal takes the step without anybody, why it waits)} of the due
    steps it looks after; a home missing here is a person's as before."""
    on = standing.shown(COLLECTION)
    if on is None:
        return {}
    today = timezone.localdate()
    since = timezone.localdate(standing.on_since(COLLECTION))
    mine = [t for t in lines if t.due and t.next_key in STEPS]
    if not mine:
        return {}
    last = _last_steps()
    later = _from(mine)
    halted = stopped() is not None
    out = {}
    for t in mine:
        row = last.get((t.lot.pk, t.next_key))
        day = max(t.due_on, later.get(t.lot.pk, t.due_on))
        if day > today:
            out[t.lot.pk] = (True, "")
        elif row is not None and row.outcome == Auto.HELD and timezone.localdate(row.at) >= day:
            # An address that never takes the reminder is a person's after some days.
            since_then = (today - timezone.localdate(row.at)).days
            stuck = row.reason == MAIL_DOWN and since_then >= PATIENCE
            out[t.lot.pk] = (row.reason in ONLY_WAITS and not stuck, row.reason)
        elif not halted and (today - max(day, since)).days < PATIENCE:
            out[t.lot.pk] = (True, "")
    return out


def stopped_items(user) -> list:
    from core.my_items import Item

    row = stopped() if can(user, "collections.manage") else None
    if row is None:
        return []
    return [
        Item(
            "Collections",
            "The portal did not send the collection notices",
            f"{row.reason[:1].upper()}{row.reason[1:]}. Look into it, or send them yourself",
            reverse("collections") + "#overdue",
            "danger",
        )
    ]


STEP_WORDS = {
    Auto.REMINDER: "Reminder email",
    Auto.FIRST: "First notice",
    Auto.SECOND: "Second notice",
}


def recent() -> list[tuple]:
    """What it did lately, for the page of automations: no home named, the link opens it."""
    with system_access("automatic collection steps"):
        rows = list(
            Auto.objects.exclude(step=Auto.LATE_FEE)
            .exclude(outcome=Auto.CLEARED)
            .select_related("lot")[:8]
        )
    out = []
    for r in rows:
        if r.lot is None:
            out.append((r.at, f"Not sent: {r.reason}", reverse("collections")))
            continue
        words = STEP_WORDS[r.step]
        if r.outcome == Auto.HELD:
            waits = "waits" if r.reason in ONLY_WAITS else "left to a person"
            words += f" {waits}: {r.reason}"
        else:
            words += " sent" + (f", {format_cents(r.estimated_cents)}" if r.estimated_cents else "")
        out.append((r.at, words, reverse("lot_ledger", args=[r.lot_id])))
    return out


def panel() -> dict:
    """For Collections: whether it is on, and what stopped."""
    return {"on": standing.shown(COLLECTION), "stopped": stopped()}
