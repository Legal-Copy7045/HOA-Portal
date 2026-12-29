"""The base operational calendar (0.94.0, owner 2026-12-11).

The board sets its timing once, as governing rules (``opcal.*``, the setup
wizard's Calendar step). For a fiscal year, ``plan`` proposes:

- the regular board meetings (``opcal.board_meetings``: Bylaws);
- the budget adoption meeting for the next fiscal year: the last board
  meeting on or before ``opcal.budget_meeting_days`` before it starts (a
  budget is adopted at least annually, 68 Pa.C.S. § 5314(a));
- the annual owners' meeting (§ 5308(a): at least once each year), in
  ``opcal.annual_meeting_month``;
- the publications and deadlines around them: the proposed budget to owners
  (``opcal.proposed_budget_days``, owner 2026-12-11: on by default, 30 days;
  not required by the Act), the adopted budget to every owner promptly
  (§ 5303(b), ``opcal.adopted_budget_days``), the end of the owners' 30-day
  window to reject it (§ 5303(b)), the annual meeting notice (§ 5308(a), 10 to
  60 days ahead, ``meeting.owner_notice_days``) and the annual financial
  statements (§ 5316(b), 180 days after the fiscal year).

Nothing is created and no notice is sent until a board member confirms
(``confirm``, ``calendar.plan``). Meetings are made through
``governance.services.create_meeting`` (so they go on the community calendar);
publications and deadlines become one-time items on Tasks and deadlines
(``operations.services.save_compliance_item``), which remind the board. Each
line is recorded once per fiscal year (``BaseCalendarEntry``); a meeting or
deadline already there is linked, not made again, so the plan can be run
again each year and again within a year.
"""

from __future__ import annotations

import calendar as _calendar
import datetime
from dataclasses import dataclass, field

from django.db import IntegrityError, models, transaction
from django.utils import timezone

from audit.services import record_event
from community.rules import WEEKDAYS, rule, rule_with_citation
from core.policy import require
from governance.statute_rules import NOTICE_MAX_DAYS, NOTICE_MIN_DAYS, REJECTION_DAYS

ACT = "68 Pa.C.S."
CONFIRM = "Confirm with your governing documents."
STATEMENT_DAYS = 180  # § 5316(b): annual financial statements within 180 days

CADENCE_MONTHS = {"monthly": 1, "every_other_month": 2, "quarterly": 3}


class PlanError(Exception):
    pass


@dataclass
class Line:
    """One proposed line of the plan."""

    key: str
    kind: str  # BaseCalendarLineKind
    title: str
    on: datetime.date
    citation: str
    # "law" (the Act fixes it), "recorded" (the board recorded the rule with a
    # citation) or "documents" (a Bylaws matter with no citation yet: confirm
    # with your governing documents).
    source: str
    note: str = ""
    meeting_kind: str = ""  # MeetingKind for a meeting line
    starts: datetime.time | None = None
    # Filled by ``plan``: "new", "added" (confirmed before), "exists" (already
    # on the calendar or the deadlines list), "past" (the date has passed).
    status: str = "new"
    entry: object = None
    existing: object = None
    window_from: datetime.date | None = None  # a notice's first allowed day

    @property
    def selectable(self) -> bool:
        return self.status in ("new", "exists")

    @property
    def confirm_with_documents(self) -> bool:
        return self.source == "documents"


@dataclass
class Plan:
    fiscal_year: int
    starts: datetime.date
    ends: datetime.date
    lines: list[Line] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    budget_key: str = ""  # the line that adopts the next year's budget

    @property
    def open_lines(self) -> list[Line]:
        return [ln for ln in self.lines if ln.selectable]

    @property
    def meetings(self) -> list[Line]:
        return [ln for ln in self.lines if ln.kind == "meeting"]

    @property
    def others(self) -> list[Line]:
        return [ln for ln in self.lines if ln.kind != "meeting"]


# --- Timing --------------------------------------------------------------------------------


def fy_bounds(fy: int) -> tuple[datetime.date, datetime.date]:
    from ledger.books import periods

    return periods.year_bounds(fy)


def default_year(today: datetime.date | None = None) -> int:
    """The fiscal year a board most likely plans: the next one from the last
    quarter of the current year on, else the current one."""
    from ledger.books import periods

    today = today or timezone.localdate()
    fy = periods.fiscal_year_of(today)
    _start, end = fy_bounds(fy)
    return fy + 1 if (end - today).days < 92 else fy


def choosable_years(today: datetime.date | None = None) -> list[int]:
    from ledger.books import periods

    fy = periods.fiscal_year_of(today or timezone.localdate())
    return [fy, fy + 1]


def _weekday() -> int:
    keys = [k for k, _label in WEEKDAYS]
    value = rule("opcal.meeting_weekday") or "tue"
    return keys.index(value) if value in keys else 1


def _week() -> str:
    return str(rule("opcal.meeting_week") or "2")


def meeting_time() -> datetime.time:
    raw = str(rule("opcal.meeting_time") or "19:00")
    try:
        return datetime.time.fromisoformat(raw)
    except ValueError:
        return datetime.time(19, 0)


def nth_weekday(year: int, month: int, week: str, weekday: int) -> datetime.date:
    """The first/second/third/fourth or last ``weekday`` of a month."""
    days = [
        datetime.date(year, month, d)
        for d in range(1, _calendar.monthrange(year, month)[1] + 1)
        if datetime.date(year, month, d).weekday() == weekday
    ]
    if week == "last":
        return days[-1]
    return days[min(int(week), len(days)) - 1]


def _month_add(day: datetime.date, months: int) -> tuple[int, int]:
    m = day.month - 1 + months
    return day.year + m // 12, m % 12 + 1


def _last_weekday_on_or_before(day: datetime.date, weekday: int) -> datetime.date:
    return day - datetime.timedelta(days=(day.weekday() - weekday) % 7)


def _cited(key: str, fallback: str) -> tuple[object, str, bool]:
    """(value, citation, from documents): a rule's value with its recorded
    citation, or the fallback words and "confirm with your documents"."""
    value, citation = rule_with_citation(key)
    return value, (citation or fallback), not citation


def notice_days() -> int:
    """The owners' notice before a meeting, held to § 5308(a)'s 10 to 60 days."""
    return min(
        max(int(rule("meeting.owner_notice_days") or NOTICE_MIN_DAYS), NOTICE_MIN_DAYS),
        NOTICE_MAX_DAYS,
    )


def _held(fiscal_year: int, key: str, kind: str, p_start, p_end):
    """When a meeting already stands for this line: the meeting a confirmed
    entry made or linked, else (the annual meeting) one already scheduled in
    the fiscal year. The publications follow its real date (0.94.0 review
    BUG-002), never the rule's."""
    from governance.models import BaseCalendarEntry, Meeting, MeetingKind, MeetingStatus

    entry = (
        BaseCalendarEntry.objects.filter(fiscal_year=fiscal_year, key=key)
        .select_related("meeting")
        .first()
    )
    meeting = entry.meeting if entry is not None else None
    if meeting is None and kind == MeetingKind.ANNUAL:
        meeting = (
            Meeting.objects.filter(
                kind=kind, starts_at__date__gte=p_start, starts_at__date__lte=p_end
            )
            .exclude(status=MeetingStatus.CANCELLED)
            .order_by("starts_at")
            .first()
        )
    if meeting is None or meeting.status == MeetingStatus.CANCELLED:
        return None
    local = timezone.localtime(meeting.starts_at)
    return local.date(), local.time().replace(second=0, microsecond=0)


def _later_if_passed(
    ln: Line,
    plan: Plan,
    fiscal_year: int,
    today: datetime.date,
    weekday: int,
    *,
    latest: datetime.date,
    latest_why: str,
    needs_notice: bool = False,
) -> None:
    """A required meeting (the budget or annual meeting) whose proposed day has passed with no
    meeting yet (or, for the annual meeting, ``needs_notice``, comes too soon to notice) moves
    to the first meeting weekday that still gives owners their notice
    (0.94.0 review BUG-004, catch-up #301), so a board starting mid-year can still put it on
    the calendar here; past ``latest`` it stays past, saying why. A confirmed line is left."""
    from governance.models import BaseCalendarEntry

    first = today + datetime.timedelta(days=notice_days())
    if ln.on >= (first if needs_notice else today):
        return
    if BaseCalendarEntry.objects.filter(fiscal_year=fiscal_year, key=ln.key).exists():
        return
    if _existing(ln, plan) is not None:
        return  # held on its day from the Meetings page (review SIR-011)
    passed = "has passed" if ln.on < today else "is too soon to give owners their notice"
    later = first + datetime.timedelta(days=(weekday - first.weekday()) % 7)
    if later > latest:
        ln.note = (
            f"{ln.note} Its day ({_when(ln.on)}) {passed} and it can no longer be held "
            f"with {notice_days()} days' notice by {_when(latest)}: {latest_why}"
        ).strip()
        return
    ln.note = (
        f"{ln.note} Its proposed day ({_when(ln.on)}) {passed}: this is the first "
        f"meeting day that still gives owners {notice_days()} days' notice."
    ).strip()
    ln.on = later


def _confirmed_budget(fiscal_year: int, title: str):
    """The year's confirmed budget meeting line (the "budget" line, or the regular meeting
    that hosted it, known by its title), if any."""
    from governance.models import BaseCalendarEntry

    return (
        BaseCalendarEntry.objects.filter(fiscal_year=fiscal_year, kind="meeting")
        .filter(models.Q(key="budget") | models.Q(title=title[:200]))
        .order_by("pk")
        .first()
    )


def _when(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


# --- The plan ------------------------------------------------------------------------------


def plan(
    fiscal_year: int,
    *,
    overrides: dict[str, datetime.datetime] | None = None,
    today: datetime.date | None = None,
) -> Plan:
    """The proposed base calendar for a fiscal year, each line with its
    status. ``overrides`` moves a meeting (key -> local start); the
    publications follow the budget and annual meetings' dates."""
    from governance.models import MeetingKind

    today = today or timezone.localdate()
    overrides = overrides or {}
    start, end = fy_bounds(fiscal_year)
    next_start, _next_end = fy_bounds(fiscal_year + 1)
    out = Plan(fiscal_year, start, end)
    weekday, week, at = _weekday(), _week(), meeting_time()

    def moved(key, day, starts):
        when = overrides.get(key)
        if when is None:
            return day, starts
        return when.date(), when.time()

    # Regular board meetings (Bylaws).
    cadence, cadence_cite, cadence_doc = _cited("opcal.board_meetings", "Bylaws (regular meetings)")
    regular: list[Line] = []
    proposed_on: dict[str, datetime.date] = {}
    step = CADENCE_MONTHS.get(str(cadence or ""))
    if cadence in (None, ""):
        out.notes.append(
            "How often the board meets is not set yet, so no regular board meetings are "
            "proposed. Set it on the Calendar step of the Setup guide."
        )
    elif step:
        for i in range(0, 12, step):
            y, m = _month_add(start, i)
            day = nth_weekday(y, m, week, weekday)
            key = f"board-{y:04d}-{m:02d}"
            proposed_on[key] = day
            day, starts = moved(key, day, at)
            regular.append(
                Line(
                    key=key,
                    kind="meeting",
                    title=f"Board meeting ({day:%B} {day.year})",
                    on=day,
                    citation=cadence_cite,
                    source="documents" if cadence_doc else "recorded",
                    meeting_kind=MeetingKind.BOARD,
                    starts=starts,
                )
            )

    # The budget adoption meeting for the next fiscal year (§ 5314(a)).
    days, budget_cite, budget_doc = _cited("opcal.budget_meeting_days", "Bylaws (annual budget)")
    deadline = next_start - datetime.timedelta(days=int(days or 30))
    budget_title = f"Board meeting: adopt the FY{fiscal_year + 1} budget"
    budget_note = (
        f"A budget is adopted at least annually ({ACT} § 5314(a)); this meeting is at least "
        f"{int(days or 30)} days before the fiscal year starts on {_when(next_start)}."
    )
    host = None
    # Once a budget meeting is confirmed for the year it stays the host, whatever the rules say
    # later (0.94.0 review BUG-005, catch-up #302): a changed budget-days rule or cadence would
    # otherwise hand the budget to another line and offer a second budget meeting.
    confirmed = _confirmed_budget(fiscal_year, budget_title)
    kept_on = None
    if confirmed is not None:
        # The meeting's real day and time when it stands (moved on the Meetings page since,
        # stand-in SIR-516), else the confirmed day.
        kept = _held(fiscal_year, confirmed.key, MeetingKind.BOARD, start, end)
        kept_on, kept_at = kept if kept else (confirmed.due_on, at)
        host = next((ln for ln in regular if ln.key == confirmed.key), None)
        if host is None:
            # Its regular line is gone from the cadence, or it is the standalone budget line
            # that changed rules would now put on another day: keep it as it was confirmed,
            # at its meeting's own day and start time (catch-up #325, CodeRabbit on 0.145).
            host = Line(
                key=confirmed.key,
                kind="meeting",
                title=budget_title,
                on=kept_on,
                citation="",
                source="recorded",
                meeting_kind=MeetingKind.BOARD,
                starts=kept_at,
            )
            regular.append(host)
        elif kept:
            # Still a regular line: shown on its meeting's real day (stand-in SIR-505).
            host.on, host.starts = kept
        regular.sort(key=lambda ln: ln.on)
    elif "budget" not in overrides:
        host = next(
            # By the proposed day, so moving a meeting never hands the budget to
            # another one (0.94.0 review BUG-001; a moved host is held to the
            # deadline by check_overrides).
            (
                ln
                for ln in sorted(regular, key=lambda ln: proposed_on[ln.key], reverse=True)
                if proposed_on[ln.key] <= deadline
            ),
            None,
        )
    if host is not None:
        host.title = budget_title
        host.note = budget_note
        if kept_on is not None and kept_on > deadline:
            # Kept as confirmed (#302), but the rule now asks for an earlier day (SIR-017).
            host.note = (
                f"Confirmed for {_when(kept_on)}, which is now later than the "
                f"{int(days or 30)} days before the fiscal year starts on {_when(next_start)} "
                "that the rule asks for: move the meeting from the Meetings page."
            )
        host.citation = f"{ACT} § 5314(a); {budget_cite}"
        host.source = "documents" if (budget_doc or cadence_doc) else "recorded"
        budget_line = host
    else:
        day = _last_weekday_on_or_before(deadline, weekday)
        day, starts = moved("budget", day, at)
        budget_line = Line(
            key="budget",
            kind="meeting",
            title=budget_title,
            on=day,
            citation=f"{ACT} § 5314(a); {budget_cite}",
            source="documents" if budget_doc else "recorded",
            note=budget_note,
            meeting_kind=MeetingKind.BOARD,
            starts=starts,
        )
        regular.append(budget_line)
    out.lines.extend(regular)
    out.budget_key = budget_line.key
    held = (
        None
        if budget_line.key in overrides
        else _held(fiscal_year, budget_line.key, MeetingKind.BOARD, start, end)
    )
    if held is None and budget_line.key not in overrides:
        _later_if_passed(
            budget_line,
            out,
            fiscal_year,
            today,
            weekday,
            latest=deadline,
            latest_why="hold it from the Meetings page as soon as you can.",
        )
    budget_day = held[0] if held else budget_line.on

    # Publications around the budget meeting.
    proposed, proposed_cite, proposed_doc = _cited(
        "opcal.proposed_budget_days", "Bylaws (proposed budget to owners)"
    )
    if proposed:
        out.lines.append(
            Line(
                key="proposed-budget",
                kind="publication",
                title=f"Send owners the proposed FY{fiscal_year + 1} budget",
                on=budget_day - datetime.timedelta(days=int(proposed)),
                citation=proposed_cite,
                source="documents" if proposed_doc else "recorded",
                note=(
                    f"{int(proposed)} days before the budget meeting. The Act does not require "
                    f"this ({ACT} § 5303(b) covers the adopted budget)."
                ),
            )
        )
    # Once the board adopted it, what follows counts from that day, as on Tasks and
    # deadlines (``budget_adopted``), whatever day the meeting was planned for (#765).
    from ledger.models import Budget, BudgetStatus

    adopted_on = (
        Budget.objects.filter(fiscal_year=fiscal_year + 1, status=BudgetStatus.ADOPTED)
        .values_list("adopted_on", flat=True)
        .first()
        or budget_day
    )
    adopted, adopted_cite, _doc = _cited("opcal.adopted_budget_days", "Board choice")
    out.lines.append(
        Line(
            key="adopted-budget",
            kind="publication",
            title=f"Send every owner the adopted FY{fiscal_year + 1} budget",
            on=adopted_on + datetime.timedelta(days=int(adopted or 10)),
            citation=f"{ACT} § 5303(b); {adopted_cite}",
            source="law",
            note=(
                "The Act says promptly after approval; this is the board's own deadline "
                f"({int(adopted or 10)} days)."
            ),
        )
    )
    out.lines.append(
        Line(
            key="budget-rejection",
            kind="deadline",
            title=f"Owners' 30-day window to reject the FY{fiscal_year + 1} budget ends",
            on=adopted_on + datetime.timedelta(days=REJECTION_DAYS),
            citation=f"{ACT} § 5303(b)",
            source="law",
            note=(
                "Owners may reject a budget within 30 days after approval, by a majority or "
                "any larger vote the Declaration sets."
            ),
        )
    )

    # The annual owners' meeting (§ 5308(a)).
    month, month_cite, month_doc = _cited("opcal.annual_meeting_month", "Bylaws (annual meeting)")
    if not month:
        month = _last_annual_month()
        month_cite = "the month of the last annual meeting"
    if not month:
        out.notes.append(
            "The annual meeting's month is not set and no annual meeting is on record, so it "
            "is not proposed. Set the month on the Calendar step of the Setup guide."
        )
    else:
        year = fiscal_year if int(month) >= start.month else fiscal_year + 1
        day = nth_weekday(year, int(month), week, weekday)
        day, starts = moved("annual", day, at)
        held = (
            None
            if "annual" in overrides
            else _held(fiscal_year, "annual", MeetingKind.ANNUAL, start, end)
        )
        if held:
            day, starts = held
        _notice, notice_cite = rule_with_citation("meeting.owner_notice_days")
        notice = notice_days()
        annual = Line(
            key="annual",
            kind="meeting",
            title=f"Annual owners' meeting {day.year}",
            on=day,
            citation=f"{ACT} § 5308(a); {month_cite}",
            source="documents" if month_doc else "recorded",
            note="The association meets at least once each year.",
            meeting_kind=MeetingKind.ANNUAL,
            starts=starts,
        )
        if not held and "annual" not in overrides:
            _later_if_passed(
                annual,
                out,
                fiscal_year,
                today,
                weekday,
                latest=end,
                latest_why="hold it from the Meetings page as soon as you can.",
                needs_notice=True,
            )
            day = annual.on
            annual.title = f"Annual owners' meeting {day.year}"
        out.lines.append(annual)
        out.lines.append(
            Line(
                key="annual-notice",
                kind="publication",
                title=f"Send every owner the notice of the annual meeting ({_when(day)})",
                on=day - datetime.timedelta(days=notice),
                citation=f"{ACT} § 5308(a)"
                + (f"; {notice_cite}" if notice_cite and "5308" not in notice_cite else ""),
                source="law",
                note=(
                    f"Not less than {notice} nor more than {NOTICE_MAX_DAYS} days before the "
                    "meeting: the time, the place and the agenda, including any budget or "
                    "assessment changes; by mail, or electronically to owners who agreed in "
                    "writing or where the Bylaws allow it. Send it from the meeting's Notice step."
                ),
                window_from=day - datetime.timedelta(days=NOTICE_MAX_DAYS),
            )
        )

    # G-03 (owner 2026-12-12): the itemized accounting, nine months actual and
    # three from the budget, before the next fiscal year (Oak Creek Declaration § 8.8).
    acc_days, acc_cite, acc_doc = _cited("opcal.accounting_days", "Declaration (annual accounting)")
    if acc_days:
        out.lines.append(
            Line(
                key="itemized-accounting",
                kind="publication",
                title=(
                    f"Give owners the FY{fiscal_year} itemized accounting "
                    "(9 months actual, 3 estimated)"
                ),
                on=next_start - datetime.timedelta(days=int(acc_days)),
                citation=acc_cite,
                source="documents" if acc_doc else "recorded",
                note=(
                    f"{int(acc_days)} days before the fiscal year starts on {_when(next_start)}. "
                    "Publish it from Financial statements: Itemized accounting (9 + 3)."
                ),
            )
        )

    # The November sweep (D-NOVEMBER, owner 2026-12-15): once the month before
    # the sweep month is closed, the portal proposes the sweep resolution; the
    # board decides it within the month (and may restate it at any time).
    from core import features

    if features.enabled("reserves"):
        from ledger import year_end

        when = year_end.sweep_date(fiscal_year)
        before = when - datetime.timedelta(days=1)
        out.lines.append(
            Line(
                key="november-sweep",
                kind="deadline",
                title=f"Decide the FY{fiscal_year} November sweep",
                on=when.replace(day=_calendar.monthrange(when.year, when.month)[1]),
                citation="Declaration § 8.10 (owner credit); board resolution",
                source="recorded",
                note=(
                    f"Once {before:%B %Y} is closed in the books the portal proposes the sweep "
                    "on the board agenda: the reserve contribution held in operating and the "
                    "money above the operating minimum move to the reserve up to the target, "
                    "the rest is credited to owners; with it, next year's reserve target and "
                    "operating minimum. The board may restate it at any time of year from the "
                    "Reserve page."
                ),
            )
        )

    # The annual financial statements for the year before (§ 5316(b)).
    _prev_start, prev_end = fy_bounds(fiscal_year - 1)
    out.lines.append(
        Line(
            key="financial-statements",
            kind="deadline",
            title=f"Prepare the FY{fiscal_year - 1} annual financial statements",
            on=prev_end + datetime.timedelta(days=STATEMENT_DAYS),
            citation=f"{ACT} § 5316(b)",
            source="law",
            note=(
                "A balance sheet and a statement of revenues and expenses, within 180 days "
                "after the fiscal year (communities of more than 12 units); an owner may ask "
                "for a copy."
            ),
        )
    )

    out.lines.sort(key=lambda ln: (ln.on, ln.kind != "meeting", ln.key))
    _mark(out, today)
    return out


def _last_annual_month() -> int | None:
    from governance.models import Meeting, MeetingKind, MeetingStatus

    last = (
        Meeting.objects.filter(kind=MeetingKind.ANNUAL)
        .exclude(status=MeetingStatus.CANCELLED)
        .order_by("-starts_at")
        .first()
    )
    return timezone.localtime(last.starts_at).month if last else None


def _mark(p: Plan, today: datetime.date) -> None:
    from governance.models import BaseCalendarEntry

    entries = {e.key: e for e in BaseCalendarEntry.objects.filter(fiscal_year=p.fiscal_year)}
    for ln in p.lines:
        ln.entry = entries.get(ln.key)
        if ln.entry is not None:
            ln.status = "added"
            continue
        ln.existing = _existing(ln, p)
        if ln.on < today:
            ln.status = "past"
        elif ln.existing is not None:
            ln.status = "exists"


def _existing(ln: Line, p: Plan):
    """A meeting already scheduled for this line (the same kind that day; for
    the annual meeting, any in the fiscal year) or the same deadline already
    on Tasks and deadlines."""
    from governance.models import Meeting, MeetingKind, MeetingStatus

    if ln.kind == "meeting":
        qs = Meeting.objects.filter(kind=ln.meeting_kind).exclude(status=MeetingStatus.CANCELLED)
        if ln.meeting_kind == MeetingKind.ANNUAL:
            qs = qs.filter(starts_at__date__gte=p.starts, starts_at__date__lte=p.ends)
        else:
            qs = qs.filter(starts_at__date=ln.on)
        return qs.order_by("starts_at").first()
    from operations.models import ComplianceItem

    return (
        ComplianceItem.objects.unscoped("existing: compliance items")
        .filter(active=True, title=ln.title[:200], due_on=ln.on)
        .order_by("pk")
        .first()
    )


# --- Confirming ----------------------------------------------------------------------------


def _local(day: datetime.date, at: datetime.time) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, at))


def check_overrides(
    fiscal_year: int, overrides: dict[str, datetime.datetime], today: datetime.date
) -> None:
    """Moved meetings must keep the Act's timing: the annual meeting late
    enough to give the § 5308(a) notice, the budget meeting before the year."""
    from governance.models import MeetingKind

    next_start, _end = fy_bounds(fiscal_year + 1)
    start, end = fy_bounds(fiscal_year)
    # The line that adopts the budget: "budget", or the regular meeting hosting it.
    budget_key = plan(fiscal_year, today=today).budget_key if overrides else ""
    days_on = {}
    for key, when in overrides.items():
        day = when.date()
        if when.tzinfo is not None:
            raise PlanError("Enter the meeting's local time without a time zone.")
        if day < today:
            raise PlanError("A meeting can't be moved to a day that has passed.")
        if not start <= day <= end:
            # 0.94.0 review EXP-001: every moved meeting stays in the year planned.
            raise PlanError(
                f"Keep each meeting inside the fiscal year you are planning ({_when(start)} to "
                f"{_when(end)})."
            )
        if day in days_on:
            raise PlanError("Two meetings can't be moved to the same day.")
        days_on[day] = key
        if key == "annual":
            standing = _held(fiscal_year, "annual", MeetingKind.ANNUAL, start, end)
            if standing is not None and standing[0] != day:
                raise PlanError(
                    f"The annual meeting is already on the calendar for {_when(standing[0])}. "
                    "Move it on its own page, then come back for its notice."
                )
            notice = notice_days()
            if day - datetime.timedelta(days=notice) < today:
                raise PlanError(
                    f"The annual meeting needs at least {notice} days' notice to every owner "
                    f"({ACT} § 5308(a)): choose a later day."
                )
            if not start <= day <= end:
                raise PlanError("Keep the annual meeting inside the fiscal year you are planning.")
        days = int(rule("opcal.budget_meeting_days") or 30)
        if key in ("budget", budget_key) and day > next_start - datetime.timedelta(days=days):
            raise PlanError(
                f"The budget meeting must be at least {days} days before the fiscal year starts "
                f"on {_when(next_start)}."
            )


def budget_adopted(fiscal_year: int, adopted_on: datetime.date, *, actor, request=None) -> None:
    """The board adopted the FY``fiscal_year`` budget: the deadlines that count from that
    day (send it to every owner, the owners' 30 days to reject it) follow it when the
    budget meeting was held on another day than planned (#683)."""
    from audit.services import record_event as audit
    from governance.models import BaseCalendarEntry
    from operations.models import ComplianceItem

    days = {
        "adopted-budget": int(rule("opcal.adopted_budget_days") or 10),
        "budget-rejection": REJECTION_DAYS,
    }
    entries = BaseCalendarEntry.objects.filter(
        fiscal_year=fiscal_year - 1, key__in=days, compliance_item__isnull=False
    )
    items = ComplianceItem.objects.unscoped("base calendar: the adopted budget's deadlines")
    for entry in entries:
        due_on = adopted_on + datetime.timedelta(days=days[entry.key])
        moved = (
            items.filter(pk=entry.compliance_item_id, active=True)
            .exclude(due_on=due_on)
            .update(due_on=due_on, reminded_for=None)
        )
        if moved:
            audit("compliance.saved", actor=actor, request=request, target=entry.compliance_item)


def confirm(
    fiscal_year: int,
    keys: list[str],
    *,
    actor,
    overrides: dict[str, datetime.datetime] | None = None,
    location: str = "",
    join_url: str = "",
    request=None,
    today: datetime.date | None = None,
) -> dict:
    """Create the chosen lines: meetings on the calendar, publications and
    deadlines on Tasks and deadlines. Lines already confirmed are left
    alone; a line already on the calendar or the deadlines list is linked.
    Sends nothing to owners."""
    from governance import services as governance
    from governance.models import BaseCalendarEntry
    from operations import services as operations
    from operations.models import ComplianceCategory

    require(actor, "calendar.plan")
    today = today or timezone.localdate()
    if fiscal_year not in choosable_years(today):
        raise PlanError("Choose this fiscal year or the next.")
    # A date changed on a meeting that is not being added changes nothing, so no deadline
    # is saved from it either.
    overrides = {key: when for key, when in (overrides or {}).items() if key in set(keys)}
    check_overrides(fiscal_year, overrides, today)
    proposed = plan(fiscal_year, overrides=overrides, today=today)
    chosen = [ln for ln in proposed.open_lines if ln.key in set(keys)]
    if not chosen:
        raise PlanError("Check at least one line that is not on the calendar yet.")
    for ln in chosen:
        if (
            ln.key == "annual"
            and ln.existing is None
            and ln.on - datetime.timedelta(days=notice_days()) < today
        ):
            raise PlanError(
                f"The annual meeting on {_when(ln.on)} leaves less than {notice_days()} days' "
                f"notice to every owner ({ACT} § 5308(a)): choose a later day."
            )
    needs_place = any(ln.kind == "meeting" and ln.existing is None for ln in chosen)
    if needs_place and not (location.strip() or join_url.strip()):
        raise PlanError("Give the meetings a place, a link to join online, or both.")
    made = {"meetings": 0, "deadlines": 0, "linked": 0}
    with transaction.atomic():
        for ln in chosen:
            meeting = item = None
            if ln.existing is not None:
                if ln.kind == "meeting":
                    meeting = ln.existing
                else:
                    item = ln.existing
            elif ln.kind == "meeting":
                meeting = governance.create_meeting(
                    title=ln.title,
                    kind=ln.meeting_kind,
                    starts_at=_local(ln.on, ln.starts or meeting_time()),
                    location=location,
                    join_url=join_url,
                    agenda="",
                    actor=actor,
                    request=request,
                )
            else:
                item = operations.save_compliance_item(
                    actor=actor,
                    request=request,
                    title=ln.title,
                    category=ComplianceCategory.GOVERNANCE,
                    due_on=ln.on,
                    recurrence="once",
                    remind_days=14,
                    citation=ln.citation[:200],
                    notes=f"From the FY{fiscal_year} base operational calendar. {ln.note}"[:2000],
                )
            try:
                with transaction.atomic():
                    BaseCalendarEntry.objects.create(
                        fiscal_year=fiscal_year,
                        key=ln.key,
                        kind=ln.kind,
                        title=ln.title[:200],
                        due_on=ln.on,
                        citation=ln.citation[:300],
                        meeting=meeting,
                        compliance_item=item,
                        matched=ln.existing is not None,
                        confirmed_by=actor,
                    )
            except IntegrityError as exc:
                # Another board member confirmed this line at the same moment.
                raise PlanError(
                    "Someone confirmed part of this plan at the same time. Open it again."
                ) from exc
            if ln.existing is not None:
                made["linked"] += 1
            elif ln.kind == "meeting":
                made["meetings"] += 1
            else:
                made["deadlines"] += 1
        record_event(
            "base_calendar.confirmed",
            actor=actor,
            request=request,
            metadata={"fiscal_year": fiscal_year, **made},
        )
    return made
