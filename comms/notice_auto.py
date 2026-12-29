"""The standard budget and board meeting notices go out by themselves (D-NOTICE-AUTO,
owner 2026-12-24: "adopting the budget or calling the meeting approves its standard
notice. Email and paper go out together, with the estimated cost shown at the decision").

Off until a board member proposed it with its limits and another approved it
(``operations.standing``). On working days the portal then sends, in the standard words
and under that approval:

* the adopted budget's notice, from the working day after the adoption;
* a board meeting's notice, ``days_ahead`` before the meeting, when a board member put
  the meeting on the calendar. Never less notice than ``meeting.owner_notice_days``.

It stays a person's: the proposed budget, an annual or special owners' meeting (68 Pa.C.S.
§ 5308 sets what that notice says), and every notice somebody drafted, also one they
canceled: that is how a person changes the wording. What can't go shows on My items, and
the whole notice waits, email and paper alike.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import transaction
from django.db.models import Min
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms import auto_mail, owner_comms, print_mail, service_send
from comms.models import CommunicationKind, NoticeAutoRun
from core import request_cache
from core.dates import short_date
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can
from core.scoping import system_access
from operations import standing
from operations.standing_models import StandingApprovalStep, StandingStepKind
from operations.standing_specs import NOTICES

JOB = "owner_notices"
BUDGET, MEETING = str(CommunicationKind.BUDGET_ADOPTED), str(CommunicationKind.MEETING)
BUDGET_WITHIN = datetime.timedelta(days=30)  # an older adoption is somebody's to look at
LEFT_OVER_DAYS = 365
GONE = "it was turned off, or could not send it, before the notice went"
URLS = {BUDGET: "budget_detail", MEETING: "meeting_detail"}


def on() -> bool:
    return standing.in_force(NOTICES) is not None


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    from community.rules import rule

    if rule("meeting.owner_notice_days") is None:
        return "Record how many days' notice owners must get of a meeting first."
    return auto_mail.not_ready()


def check_limits(limits: dict) -> None:
    from community.rules import rule

    least = int(rule("meeting.owner_notice_days") or 0)
    if limits["days_ahead"] < least:
        raise standing.StandingError(
            f"Owners must get at least {least} days' notice of a meeting: enter {least} or more."
        )


# --- What is due ----------------------------------------------------------------------------


def _drafted(kind: str, ids) -> set[int]:
    from comms.models import OwnerCommunication

    with system_access("automatic notices: notices drafted"):
        return set(
            OwnerCommunication.objects.filter(kind=kind, source_id__in=ids).values_list(
                "source_id", flat=True
            )
        )


def _budgets(today: datetime.date, since: datetime.date) -> list:
    from ledger.models import Budget, BudgetStatus

    rows = list(
        Budget.objects.filter(
            status=BudgetStatus.ADOPTED,
            adopted_notice_sent_at__isnull=True,
            adopted_on__gte=max(since, today - BUDGET_WITHIN),
            adopted_on__lt=today,
        )
    )
    done = _drafted(BUDGET, [b.pk for b in rows])
    return [b for b in rows if b.pk not in done]


def _send_day(meeting, days_ahead: int) -> datetime.date:
    """The working day its notice goes: ``days_ahead`` before it, or the Friday before a
    weekend; never fewer days than the notice rule asks for now."""
    from community.rules import rule

    least = int(rule("meeting.owner_notice_days") or 0)
    day = timezone.localdate(meeting.starts_at) - datetime.timedelta(days=max(days_ahead, least))
    return day - datetime.timedelta(days=max(0, day.weekday() - 4))


def _meetings(today: datetime.date, days_ahead: int) -> list:
    """The board meetings whose notice is due, that a board member called."""
    from governance.models import Meeting, MeetingKind, MeetingStatus

    with system_access("automatic notices: board meetings"):
        rows = [
            m
            for m in Meeting.objects.filter(
                kind=MeetingKind.BOARD,
                status=MeetingStatus.SCHEDULED,
                notice_sent_at__isnull=True,
                starts_at__gt=timezone.now(),
            )
            if _send_day(m, days_ahead) <= today and called_by_board(m)
        ]
    done = _drafted(MEETING, [m.pk for m in rows])
    return [m for m in rows if m.pk not in done]


def called_by_board(meeting) -> bool:
    """Somebody on the board that day put it on the calendar, whether or not they left
    the board since; any other meeting's notice is a person's."""
    from community.models import BoardSeat

    def read() -> bool:
        with system_access("automatic notices: who called the meeting"):
            seats = BoardSeat.objects.active(timezone.localdate(meeting.created_at))
            return seats.filter(person__user_id=meeting.created_by_id).exists()

    return request_cache.remember(f"notice_auto.called_by_board:{meeting.pk}", read)


def _problem(kind: str, source) -> str:
    """Why this notice needs a person, or ""."""
    if kind == MEETING:
        from governance.services import notice_shortfall_days

        if not (source.location or source.is_online):
            return "the meeting has no place yet"
        if notice_shortfall_days(source):
            return "fewer days are left than owners must get as notice"
        return ""
    from ledger.services import budget_notice_wording

    _subject, _body, facts = budget_notice_wording(source, "adopted")
    if not facts["monthly amount"]:
        return "the monthly amount isn't set for the budget's first month"
    return ""


# --- The run ------------------------------------------------------------------------------


def run(today: datetime.date | None = None) -> int:
    """Send the standard notices due; how many."""
    state = standing.in_force(NOTICES)
    if state is None:
        return 0
    today = today or timezone.localdate()
    since = timezone.localdate(standing.on_since(NOTICES))
    due = [(BUDGET, b) for b in _budgets(today, since)]
    due += [(MEETING, m) for m in _meetings(today, state.limits["days_ahead"])]
    return sum(_send(kind, source, state) for kind, source in due)


def _send(kind: str, source, state) -> bool:
    row = state.approval
    why = _problem(kind, source)
    if not why and not row.category.active:
        why = "its expense line is no longer used"
    if not why:
        try:
            with transaction.atomic():
                return _go(kind, source, row, state.limits["batch_cents"])
        except auto_mail.Refused as exc:
            why = str(exc)
        except (ValueError, print_mail.PrintMailError):
            why = "the portal's checks refused it; draft it on its own page to see why"
    if owner_comms.latest(kind, source.pk) is None:  # else a person drafted it meanwhile
        _hold(kind, source, row, why)
    return False


def _go(kind: str, source, row, most: int) -> bool:
    """Draft it, release it and hand its letters to PostGrid: all of it or none. False
    when its meeting was canceled meanwhile, which leaves nothing for anybody to do."""
    lock(NoticeAutoRun, f"{kind}:{source.pk}")
    if owner_comms.latest(kind, source.pk) is not None:
        raise auto_mail.Refused("somebody drafted it already")
    if kind == MEETING:
        from governance.models import Meeting, MeetingStatus
        from governance.services import draft_notice

        # As it stands now: somebody may have canceled or moved it since the list was made.
        source = Meeting.objects.select_for_update(of=("self",)).get(pk=source.pk)
        if source.status != MeetingStatus.SCHEDULED:
            return False
        if problem := _problem(kind, source):
            raise auto_mail.Refused(problem)
        comm = draft_notice(source, actor=SYSTEM)
    else:
        from ledger.services import draft_budget_notice

        comm = draft_budget_notice(source, stage="adopted", actor=SYSTEM)
    release = owner_comms.release_standing(comm, standing=row)
    cents = 0
    if release.mailing is not None:
        if problem := auto_mail.problem(standing.state(row)):
            raise auto_mail.Refused(problem)
        cents = auto_mail.cost(release.mailing, most)
        service_send.queue(release.mailing, actor=SYSTEM, category=row.category, standing=row)
    _record(kind, source, row, NoticeAutoRun.SENT, communication=comm, estimated_cents=cents)
    return True


def _record(kind: str, source, row, outcome: str, **fields) -> None:
    made = NoticeAutoRun.objects.create(
        standing=row, kind=kind, source_id=source.pk, outcome=outcome, **fields
    )
    record_event(
        "owner_comm.auto",
        actor=None,
        target=made,
        metadata={
            "kind": kind,
            "source_id": source.pk,
            "outcome": outcome,
            "estimated_cents": made.estimated_cents,
            "standing_id": row.pk,
        },
    )


def _last(kind: str, source_id: int) -> NoticeAutoRun | None:
    with system_access("automatic notices"):
        return NoticeAutoRun.objects.filter(kind=kind, source_id=source_id).first()


def _hold(kind: str, source, row, why: str) -> None:
    last = _last(kind, source.pk)
    if last is not None and (last.reason, last.standing_id) == (why[:300], row.pk):
        return
    _record(kind, source, row, NoticeAutoRun.HELD, reason=why[:300])
    _tell_board(
        f"The notice of {_name(kind, source)} was not sent",
        f"The portal did not send the notice of {_name(kind, source)}: {why}.\n\n"
        "What to do: put it right and the portal tries again on the next working day, or draft "
        f"the notice yourself:\n{settings.PORTAL_BASE_URL}{_url(kind, source.pk)}\n",
    )


def _name(kind: str, source) -> str:
    if kind == BUDGET:
        return f"the {source}"
    return f"the board meeting on {short_date(timezone.localdate(source.starts_at))}"


def _url(kind: str, source_id: int) -> str:
    return reverse(URLS[kind], args=[source_id])


def _tell_board(subject: str, body: str) -> None:
    from comms.notify import send_now
    from community.services import board_emails

    send_now(board_emails(), subject=subject, body=body, board=True, area="Paper mail")


def failed(send) -> None:
    """The emails went, PostGrid didn't take the letters: people mail them."""
    url = reverse("paper_mail_detail", args=[send.mailing_id])
    unsure = service_send.to_check_words(send.mailing)
    first = f"First: {unsure}\n\n" if unsure else ""  # some may be on their way
    _tell_board(
        "The paper letters of a notice were not mailed",
        "The portal emailed a notice to owners, but its paper letters did not all go through "
        f"PostGrid.\n\n{first}What to do: open the mailing, then send it again or print and mail "
        "the letters. "
        "Owners must get the same notice on paper as by email, on time:\n"
        f"{settings.PORTAL_BASE_URL}{url}\n",
    )


# --- What people see ----------------------------------------------------------------------


def _first_on() -> datetime.datetime | None:
    """When the board first turned this on; None while it never did."""
    return StandingApprovalStep.objects.filter(
        approval__kind=NOTICES, step=StandingStepKind.APPROVED
    ).aggregate(at=Min("at"))["at"]


def _left_over(today: datetime.date, first: datetime.datetime) -> list:
    """Adopted budgets nobody drafted a notice for that the portal won't send any more:
    it was turned off before their day, or couldn't send them. Adopting a budget drafts
    the notice only while this is off."""
    from ledger.models import Budget, BudgetStatus

    rows = list(
        Budget.objects.filter(
            status=BudgetStatus.ADOPTED,
            adopted_notice_sent_at__isnull=True,
            adopted_on__gte=max(
                timezone.localdate(first), today - datetime.timedelta(days=LEFT_OVER_DAYS)
            ),
        )
    )
    done = _drafted(BUDGET, [b.pk for b in rows])
    going = set()
    if standing.shown(NOTICES) is not None:
        since = timezone.localdate(standing.on_since(NOTICES))
        going = {b.pk for b in _budgets(today + datetime.timedelta(days=1), since)}
    return [b for b in rows if b.pk not in done | going]


def waiting(today: datetime.date | None = None) -> list[tuple[str, object, str]]:
    """The notices left to a person and still not drafted or sent: (kind, source, why)."""
    today = today or timezone.localdate()
    first = _first_on()
    if first is None:
        return []
    out = [(BUDGET, b, GONE) for b in _left_over(today, first)]
    state = standing.shown(NOTICES)
    if state is None:
        return out
    since = timezone.localdate(standing.on_since(NOTICES))
    due = [(BUDGET, b) for b in _budgets(today, since)]
    due += [(MEETING, m) for m in _meetings(today, state.limits["days_ahead"])]
    for kind, source in due:
        last = _last(kind, source.pk)
        if last is not None and last.outcome == NoticeAutoRun.HELD:
            out.append((kind, source, last.reason))
    return out


def my_items(user) -> list:
    from core.my_items import Item

    if not can(user, owner_comms.DRAFT):
        return []
    return [
        Item(
            "Paper mail",
            f"Send the notice of {_name(kind, source)}",
            f"The portal left it to you because {why}",
            _url(kind, source.pk),
            "danger",
        )
        for kind, source, why in waiting()
    ]


def _estimate() -> str:
    """Who would get a notice sent now, and what its letters would cost."""
    plan, _one, _citation = owner_comms._release_plan(False)
    emails = sum(1 for r in plan if r["channel"] == "email")
    letters = len(owner_comms._paper_groups(plan, False))
    cents = print_mail.price_of(
        letters, 1, "regular", receipt=False, address_page=print_mail.adds_page()
    )
    return (
        f"about {emails} email{'' if emails == 1 else 's'} and {letters} "
        f"letter{'' if letters == 1 else 's'}, about {format_cents(cents)} to mail"
    )


def budget_words(budget) -> str:
    """On a draft budget and its agenda item: what adopting it also sends."""
    if standing.shown(NOTICES) is None:
        return ""
    if budget.status == "adopted":
        last = _last(BUDGET, budget.pk)
        if last is not None and last.outcome == NoticeAutoRun.HELD:
            still = owner_comms.latest(BUDGET, budget.pk) is None
            return f"The portal has not sent the notice: {last.reason}." if still else ""
        since = timezone.localdate(standing.on_since(NOTICES))
        soon = [b.pk for b in _budgets(timezone.localdate() + datetime.timedelta(days=1), since)]
        if budget.pk not in soon:
            return ""
        return (
            f"The portal sends its standard notice on the next working day: {_estimate()}. Draft "
            "it yourself to have the board look at it first."
        )
    if budget.status != "draft":
        return ""
    return (
        "Adopting it also approves its standard notice to owners. The portal sends it on the "
        f"next working day: {_estimate()}."
    )


def meeting_words(meeting) -> str:
    """On a board meeting whose notice the portal will send: when, and the cost."""
    state = standing.shown(NOTICES)
    if (
        state is None
        or meeting.kind != "board"
        or meeting.status != "scheduled"
        or meeting.notice_sent_at
        or meeting.starts_at <= timezone.now()
        or not called_by_board(meeting)
        or owner_comms.latest(MEETING, meeting.pk) is not None
    ):
        return ""
    last = _last(MEETING, meeting.pk)
    if last is not None and last.outcome == NoticeAutoRun.HELD:
        return f"The portal has not sent the notice: {last.reason}."
    if why := _problem(MEETING, meeting):
        return f"The portal will leave the notice to you: {why}."
    day = _send_day(meeting, state.limits["days_ahead"])
    when = "on the next working day" if day <= timezone.localdate() else f"on {short_date(day)}"
    return (
        f"The portal sends the standard notice {when}: {_estimate()}. Draft it yourself to have "
        "the board look at it first."
    )


def recent() -> list[tuple]:
    """What it did lately, for the page of automations."""
    with system_access("automatic notices"):
        rows = list(NoticeAutoRun.objects.select_related("communication")[:6])
    out = []
    for r in rows:
        label = r.get_kind_display()
        if r.outcome == NoticeAutoRun.HELD:
            out.append((r.at, f"{label} left to a person: {r.reason}", _url(r.kind, r.source_id)))
            continue
        cost = f", {format_cents(r.estimated_cents)} to mail" if r.estimated_cents else ""
        url = reverse("owner_communication", args=[r.communication_id])
        out.append((r.at, f"{label} sent{cost}", url))
    return out
