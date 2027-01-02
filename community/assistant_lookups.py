"""More of the help assistant's live answers (D-ASSISTANT-LOOKUPS, owner 2026-12-29: "Both"):
the person's own violations, payments and to-dos, and what the community has on: events,
votes, announcements, decisions, the money and the budget.

The same rules as ``assistant_mine``: the AI only names the kind of question; every figure,
date and title is read here through the page's own scoping, permission and feature switch, and
never goes to the AI. An answer is None when the page itself would be closed to this person.
The board's own lists are in ``assistant_board``.
"""

from __future__ import annotations

import datetime
import itertools
import re

from django.db.models import Q
from django.utils import timezone

from community.assistant_mine import (
    MAX_LINES,
    Line,
    Mine,
    _account_lots,
    _current_roles,
    _day,
    _link,
    _money,
    _time,
    _url,
)
from core import features, policy

MINUTES = 3  # approved minutes listed in an answer
NO_HOME_YET = "I don't see a home in your name today."


def on(page: str, request) -> bool:
    return features.url_name_enabled(page, request)


def more(out: Mine, total: int, shown: int, where: str) -> None:
    if total > shown:
        out.lines.append(Line(f"{total - shown} more {where}.", more=True))


# --- Which days a question is about -----------------------------------------------------------


def _month(day: datetime.date, back: int = 0) -> tuple[datetime.date, datetime.date]:
    first = day.replace(day=1)
    for _ in range(back):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    after = (first + datetime.timedelta(days=32)).replace(day=1)
    return first, after - datetime.timedelta(days=1)


def coming_days(question: str, today: datetime.date):
    """(first day, last day, words) of the days a question about what's on names, or None."""
    q = question.lower()
    week_end = today + datetime.timedelta(days=6 - today.weekday())  # Sunday
    if re.search(r"\b(?:today|tonight)\b", q):
        return today, today, "today"
    if re.search(r"\btomorrow\b", q):
        day = today + datetime.timedelta(days=1)
        return day, day, "tomorrow"
    if re.search(r"\bnext week\b", q):
        first = week_end + datetime.timedelta(days=1)
        return first, first + datetime.timedelta(days=6), "next week"
    if re.search(r"\bnext weekend\b", q):
        return (
            week_end + datetime.timedelta(days=6),
            week_end + datetime.timedelta(days=7),
            "next weekend",
        )
    if re.search(r"\bweekend\b", q):
        return max(today, week_end - datetime.timedelta(days=1)), week_end, "this weekend"
    if re.search(r"\bthis week\b", q):
        return today, week_end, "this week"
    if re.search(r"\bnext month\b", q):
        first = _month(today)[1] + datetime.timedelta(days=1)
        return first, _month(first)[1], "next month"
    if re.search(r"\bthis month\b", q):
        return today, _month(today)[1], "this month"
    return None


def past_days(question: str, today: datetime.date):
    """The same for a question about what was decided."""
    q = question.lower()
    if re.search(r"\blast month\b", q):
        return (*_month(today, 1), "last month")
    if re.search(r"\bthis month\b", q):
        return _month(today)[0], today, "this month"
    if re.search(r"\blast year\b", q):
        year = today.year - 1
        return datetime.date(year, 1, 1), datetime.date(year, 12, 31), "last year"
    if re.search(r"\bthis year\b", q):
        return datetime.date(today.year, 1, 1), today, "this year"
    return None


# --- The person's own records -----------------------------------------------------------------


def my_violations(user, request, question: str = "") -> Mine | None:
    """The notices of the person's own homes from their own time, as the Violations page's
    "mine" shows them: never one the board hasn't sent yet, never an earlier owner's."""
    from compliance import services
    from compliance.models import Violation
    from compliance.views import OPEN_STATES

    if not policy.can(user, "lot.view_own") or not on("violations", request):
        return None
    roles = _current_roles(user)
    out = Mine("my_violations", "Your violation notices")
    out.link = _link("Open Violations", "violations", request)
    if not roles.account_lot_ids:
        out.lines.append(Line(NO_HOME_YET))
        return out
    rows = Violation.scope_for_owner(Violation.objects.for_user(user), roles).filter(
        lot_id__in=roles.account_lot_ids
    )
    rows = services.rows_as_read(user, rows.select_related("lot").order_by("-created_at"))
    open_ones = [v for v in rows if v.state in OPEN_STATES]
    for v in open_ones[:MAX_LINES]:
        where = f"{v.lot.street_address}: " if len(roles.account_lot_ids) > 1 else ""
        words = f"{where}{v.get_category_display()}: {v.get_state_display()}"
        if v.cure_by:
            words += f", to fix by {_day(v.cure_by)}"
        out.lines.append(Line(words, _url("violation_detail", v.pk, request=request)))
    if not open_ones:
        homes = "homes" if len(roles.account_lot_ids) > 1 else "home"
        out.lines.append(Line(f"There's no open violation notice for your {homes}."))
    more(out, len(open_ones), MAX_LINES, "on the Violations page")
    closed = len(rows) - len(open_ones)
    if closed:
        out.lines.append(Line(f"{closed} earlier notice{'s' if closed != 1 else ''}, closed."))
    return out


def my_payments(user, request, question: str = "") -> Mine | None:
    """The newest payments on the person's own account, one taken back said so, and the bank
    payments still on their way."""
    from ledger import accounts, services
    from ledger.models import EntryKind
    from payments import bank_status
    from payments import services as payments

    if not policy.can(user, "ledger.view_own"):
        return None
    lots = _account_lots(user)
    out = Mine("my_payments", "Your latest payments")
    for lot in lots:
        since = accounts.household_since(lot.pk)
        if since is None:
            continue
        where = f"{lot.street_address}: " if len(lots) > 1 else ""
        coming = list(bank_status.processing(user, lot.pk, since))
        for p in coming:
            out.lines.append(
                Line(
                    f"{where}{_money(p['base_cents'])} started {_day(p['started'])}: still on its "
                    "way from the bank."
                )
            )
        entries = services.owner_statement(lot.pk, since).entries
        undone = {e.reverses_id for e in entries if e.reverses_id}
        paid = [e for e in entries if e.kind in (EntryKind.PAYMENT, EntryKind.REFUND)]
        told = False  # a text stops at the last payment that counts
        for e in reversed(paid[-MAX_LINES:]):
            amount = _money(abs(e.amount_cents))
            if e.kind == EntryKind.REFUND and e.pk in undone:
                words = f"The {amount} refund of {_day(e.posted_on)} was canceled"
            elif e.kind == EntryKind.REFUND:
                words = f"{amount} was refunded on {_day(e.posted_on)}"
            elif e.pk in undone:
                words = f"{amount} on {_day(e.posted_on)} was taken back, so it doesn't count"
            else:
                words = f"{amount} was received on {_day(e.posted_on)}"
            out.lines.append(Line(f"{where}{words}.", by_text="" if told else None))
            told = told or (e.kind == EntryKind.PAYMENT and e.pk not in undone)
        if not paid and not coming:
            out.lines.append(Line(f"{where}I don't see a payment on your account yet."))
        info = payments.payment_method_summary(user, lot)
        if info and info["autopay"] == "paused":
            paused = f"{where}Autopay is paused: the last payment didn't go through."
            out.lines.append(Line(paused))
    if not out.lines:
        out.lines.append(Line("I don't see an account in your name today."))
    out.link = _link("Open My account", "my_account", request)
    return out


def to_do(user, request) -> Mine | None:
    """My items' homeowner side: what still waits for the person themselves."""
    from core import my_items

    if request is None:
        return None
    items = my_items.on_side(my_items.items_for_request(request), my_items.HOME)
    out = Mine("waiting", "Waiting for you")
    for i in items[:MAX_LINES]:
        out.lines.append(Line(f"{i.title}: {i.detail}" if i.detail else i.title, i.url))
    if not items:
        out.lines.append(Line("Nothing is waiting for you. You're all caught up."))
    more(out, len(items), MAX_LINES, "in My items")
    out.link = _link("Open My items", "my_items", request)
    return out


# --- What the community has on ----------------------------------------------------------------


def events(
    user, request, question: str = "", *, board: bool = False, owners_only: bool = False
) -> Mine | None:
    from comms import services
    from comms.models import Audience
    from governance.models import MeetingKind, MeetingStatus
    from governance.services import upcoming_meetings_off_calendar

    if not policy.can(user, "calendar.view") or not on("calendar", request):
        return None
    now = timezone.now()
    span = coming_days(question, timezone.localdate())
    found = services.upcoming(user).filter(cancelled=False)
    if owners_only:
        found = found.filter(audience=Audience.MEMBERS)
    rows = [
        (e.starts_at, e.title, e.location, _url("event_detail", e.pk, request=request))
        for e in found
    ]
    if policy.can(user, "meeting.view") and on("meetings", request):
        meetings = upcoming_meetings_off_calendar(user, now).filter(status=MeetingStatus.SCHEDULED)
        if not board:
            meetings = meetings.exclude(kind=MeetingKind.EXECUTIVE)
        rows += [
            (m.starts_at, m.title, m.location, _url("meeting_detail", m.pk, request=request))
            for m in meetings
        ]
    if span:
        rows = [r for r in rows if span[0] <= timezone.localdate(r[0]) <= span[1]]
    rows.sort(key=lambda r: (r[0], r[1]))
    out = Mine("events", f"What's on {span[2]}" if span else "Coming up")
    for at, title, place, url in rows[:MAX_LINES]:
        at = timezone.localtime(at)
        words = f"{title}: {_day(at)} at {_time(at)}"
        out.lines.append(Line(f"{words}, {place}" if place else words, url))
    if not rows:
        out.lines.append(Line(f"Nothing is on the calendar {span[2] if span else 'yet'}."))
    more(out, len(rows), MAX_LINES, "on the Calendar")
    out.link = _link("Open the Calendar", "calendar", request)
    return out


def open_votes(user, request, question: str = "", *, owners_only: bool = False) -> Mine | None:
    """Open votes, elections and surveys as the Voting page lists them, with when each closes:
    never a draft, a count or how anyone voted. ``owners_only`` (a text, which has no request):
    never a committee's own survey."""
    from governance import voting_views

    if (request is None and not owners_only) or not on("voting", request):
        return None
    shown = voting_views._shown(user, request)
    if not any(shown.values()):
        return None
    rows = [r for r in voting_views._rows(user, shown, False) if r["bucket"] == "open"]
    if owners_only:
        rows = [r for r in rows if not getattr(r["target"], "committee_id", None)]
    rows.sort(key=lambda r: not r["waiting"])
    out = Mine("open_votes", "Open votes and surveys")
    for r in rows[:MAX_LINES]:
        # A text says nothing of whether this person voted or answered: others may read it.
        facts = [m for m in r["meta"].split(" · ") if not m.startswith(("You", "Waiting for your"))]
        words = f"{r['title']}: {', '.join(facts)}"
        out.lines.append(Line(f"{r['title']}: {r['meta']}", r["url"], by_text=words))
    if not rows:
        out.lines.append(Line("No vote, election or survey is open right now."))
    more(out, len(rows), MAX_LINES, "on the voting page")
    out.link = _link("Open Votes and surveys", "voting", request)
    return out


def announcements(user, request, question: str = "", *, owners_only: bool = False) -> Mine | None:
    from comms.models import Announcement, Audience

    if not policy.can(user, "announcement.view") or not on("announcements", request):
        return None
    rows = Announcement.objects.for_user(user).filter(taken_down=False, corrected_by=None)
    rows = rows.filter(Q(expires_at=None) | Q(expires_at__gt=timezone.now()))
    if owners_only:
        rows = rows.filter(audience=Audience.MEMBERS)
    out = Mine("announcements", "The latest announcements")
    found = list(rows.order_by("-published_at", "-pk")[: MAX_LINES + 1])
    for a in found[:MAX_LINES]:
        out.lines.append(
            Line(
                f"{a.title} ({_day(a.published_at)})",
                _url("announcement_detail", a.pk, request=request),
            )
        )
    if not out.lines:
        out.lines.append(Line("No announcement is current right now."))
    if len(found) > MAX_LINES:
        out.lines.append(Line("Older ones are on Announcements.", more=True))
    out.link = _link("Open Announcements", "announcements", request)
    return out


def decisions(
    user, request, question: str = "", *, board: bool = False, owners_only: bool = False
) -> Mine | None:
    """What the board decided: the adopted resolutions and policies in force, and the minutes
    the board has approved. The board's own view adds its last meeting's motions."""
    from community import assistant_board
    from documents.models import Document, Visibility
    from governance import services
    from governance.models import Meeting, MeetingKind

    today = timezone.localdate()
    span = past_days(question, today)
    out = Mine("decisions", f"What the board decided {span[2]}" if span else "Board decisions")
    may_read = False
    if policy.can(user, "resolution.view") and on("resolutions", request):
        may_read = True
        rows = services.in_force(services.visible_resolutions(user))
        if span:
            rows = rows.filter(adopted_on__gte=span[0], adopted_on__lte=span[1])
        total = rows.count()
        for r in rows.order_by("-adopted_on", "-number")[:MAX_LINES]:
            url = _url("resolutions", request=request) + f"#res-{r.pk}"
            words = f"Resolution {r.number}, {r.title} (adopted {_day(r.adopted_on)})"
            out.lines.append(Line(words, url))
        more(out, total, MAX_LINES, "on Resolutions and policies")
        out.link = _link("Open Resolutions and policies", "resolutions", request)
    if policy.can(user, "meeting.view") and on("meetings", request):
        may_read = True
        held = Meeting.objects.for_user(user).filter(starts_at__lt=timezone.now())
        held = held.exclude(kind=MeetingKind.EXECUTIVE).exclude(minutes_document=None)
        if span:
            held = held.filter(starts_at__date__gte=span[0], starts_at__date__lte=span[1])
        if owners_only:
            held = held.filter(minutes_document__visibility=Visibility.OWNERS)
        done = (m for m in held.order_by("-starts_at") if services.minutes_approval(m) is not None)
        approved = list(itertools.islice(done, MINUTES + 1))
        readable = set(
            Document.objects.for_user(user)
            .filter(pk__in=[m.minutes_document_id for m in approved])
            .values_list("pk", flat=True)
        )
        for m in approved[:MINUTES]:
            if m.minutes_document_id in readable:
                out.lines.append(
                    Line(
                        f"Minutes: {m.title}, {_day(m.starts_at)}",
                        _url("document_detail", m.minutes_document_id, request=request),
                    )
                )
        if len(approved) > MINUTES:
            out.lines.append(Line("Older minutes are on Meetings.", more=True))
        out.link = out.link or _link("Open Meetings", "meetings", request)
    if not may_read:
        return None
    if board:
        out.lines += assistant_board.last_motions(user, request, span)
    if not out.lines:
        when = f" {span[2]}" if span else " yet"
        out.lines.append(Line(f"I don't see a resolution or approved minutes{when}."))
    return out


# --- The association's money -------------------------------------------------------------------


def funds(user, request, question: str = "", *, board: bool = False) -> Mine | None:
    """What is in the operating and reserve funds: the parts this person's own page shows
    (Budget and money for owners, the Finance overview for the board)."""
    from ledger import owner_finance, reserve_minimum, reserve_plan

    if board and policy.can(user, "finance.view"):
        operating = reserve = True
        link = _link("Open Reserve plan", "reserve_plan", request)
        link = link or _link("Open Budget and money", "owner_budget", request)
    else:
        board = False
        if not policy.can(user, "budget.view_owner") or not on("owner_budget", request):
            return None
        summary = features.enabled(owner_finance.FEATURE, request)
        operating = summary or (
            features.enabled("finance_insights", request)
            and policy.can(user, "insights.view_owner")
        )
        reserve = operating or (
            features.enabled("reserves", request)
            and policy.can(user, "reserves.view_summary")
            and reserve_plan.latest_snapshot() is not None
        )
        if not reserve:
            return None
        link = _link("Open Budget and money", "owner_budget", request)
    f = owner_finance.fund_balances()
    out = Mine("funds", "The association's money", link=link)
    words = f"Reserve fund: {_money(f.reserve)}"
    if f.percent_funded is not None:
        words += f", {f.percent_funded}% of what the reserve plan calls fully funded"
    out.lines.append(Line(words + "."))
    if operating:
        out.lines.append(Line(f"Operating fund: {_money(f.operating)}."))
    if board and (target := reserve_minimum.status()) is not None:
        minimum = _money(target["minimum"].amount_cents)
        under = target["under_cents"]
        out.lines.append(
            Line(
                f"The reserve is {_money(under)} under the board's target of {minimum}."
                if under
                else f"The reserve meets the board's target of {minimum}."
            )
        )
    out.lines.append(Line(f"{f.source_label}."))
    return out


def budget(user, request, question: str = "", *, board: bool = False) -> Mine | None:
    """The budget against what came in and went out so far this year, and the lines over it."""
    from ledger import insights, owner_finance, services
    from ledger.models import BudgetStatus

    year = insights.current_year()
    if board and policy.can(user, "finance.view") and on("budgets", request):
        link = _link("Open Budgets", "budgets", request)
    else:
        if not policy.can(user, "budget.view_owner"):
            return None
        if not features.enabled(owner_finance.FEATURE, request):
            if not features.enabled("owner_budget", request):
                return None
            seen = services.owner_visible_budget()
            if seen is not None and seen.status == BudgetStatus.ADOPTED:
                year = seen.fiscal_year
        link = _link("Open Budget and money", "owner_budget", request)
    out = Mine("budget_status", f"The {year} budget so far", link=link)
    progress = insights.budget_progress(year)
    if progress["source"] is None:
        out.lines.append(Line("No budget is adopted for this year, so there's nothing to compare."))
        return out
    if not progress["months_done"]:
        out.lines.append(
            Line("No month of this year has ended yet, so there's nothing to compare.")
        )
        return out
    through = progress["through"]
    for g in progress["groups"]:
        t = g["total"]
        out.lines.append(
            Line(
                f"{g['title']}: {_money(t['actual'])}, against {_money(t['budget_ytd'])} planned "
                f"through {through:%B} and {_money(t['annual'])} for the year."
            )
        )
    over = [r for r in progress["expense"] if r["over"] and r["in_budget"]]
    for r in over[:MAX_LINES]:
        out.lines.append(
            Line(
                f"Over the budget for the time of year: {r['label']}, {_money(r['actual'])} "
                f"against {_money(r['budget_ytd'])}."
            )
        )
    if not over:
        out.lines.append(
            Line("No spending line is more than 5% over its budget for the time of year.")
        )
    more(out, len(over), MAX_LINES, "over, on the budget's page")
    unplanned = sum(
        r["actual"] for r in progress["expense"] if not r["in_budget"] or not r["annual"]
    )
    if unplanned > 0:
        out.lines.append(Line(f"Spent where the budget plans nothing: {_money(unplanned)}."))
    for c in progress["counted_from"]:
        out.lines.append(
            Line(
                f"The portal's own figures for {c['what']} begin in {c['day']:%B %Y}; the months "
                "before it are left out of the budget so far too."
                if c["day"]
                else f"The portal's own figures for {c['what']} haven't begun yet, so nothing is "
                "compared with the budget so far."
            )
        )
    if progress["basis_line"]:
        out.lines.append(Line(progress["basis_line"]))
    return out


ANSWERS = {
    "my_violations": my_violations,
    "my_payments": my_payments,
    "open_votes": open_votes,
    "announcements": announcements,
}
# These differ between the board's view and a homeowner's.
TWO_VIEWS = {
    "events": events,
    "decisions": decisions,
    "funds": funds,
    "budget_status": budget,
}
