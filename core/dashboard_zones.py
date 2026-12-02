"""The helpful dashboard (D133, owner: "make the dashboard as helpful as
possible and not just a bunch of panels"), the guided work hub since 0.57.0
(owner decision 2026-12-01: the board works from the dashboard; owners see
what to do).

Board Mode reads **Your next steps** (My items on the board side, most urgent
first, each with its due words and one button to the page where it is done;
batch decisions can be ticked and approved together on Decisions waiting for
you), **This week** (meetings, votes closing, deadlines, ARC clocks), **Money
at a glance** (finance viewers only, from the one money source) and **Finish
setting up**. Homeowner Mode reads **What you need to do**, **Your home** and
**Coming up**. The earlier panels (Since you were last here, the groups, the
finance tiles, the news) sit under "More". A part with nothing to say is not
drawn at all.

Authorization is unchanged: the to-dos are ``core.my_items`` (the same list as
My items and the sidebar counts), and every other figure comes from the
scoped managers and permission checks of the pages it links to.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils import timezone

from core import policy
from core.dates import short_date

WEEK_LIMIT = 5  # "the N things" in This week
SOON_DAYS = 7  # "due soon" in This week
HORIZON_DAYS = 30  # Coming up
VISIT_GAP = datetime.timedelta(minutes=30)  # a longer gap starts a new visit

# Simple per-kind estimates, in minutes (by My items group). A decision that
# "Decisions waiting for you" records in one go takes about two.
MINUTES = {
    "Resolutions and policies": 10,
    "Board agenda": 10,
    "Invoices": 4,
    "Second approvals": 3,
    "Owner requests": 8,
    "Architectural review": 15,
    "Violations": 10,
    "Collections": 10,
    "Work orders": 6,
    "Vendors": 5,
    "Renewals": 5,
    "Records requests": 15,
    "Records retention": 5,
    "Recurring deadlines": 10,
    "Tasks": 10,
    "People": 5,
    "Paper mail": 5,
    "Signatures": 3,
    "Incidents": 15,
    "Keys and connections": 5,
    "Security": 5,
    "Setup": 10,
    "Voting": 3,
    "Common area bookings": 3,
    "Homes and owners": 5,
    "Finance overview": 10,
}
DEFAULT_MINUTES = 5
DECISION_MINUTES = 2

# Why it matters, one line, by group (the item's own detail is the fallback).
WHY = {
    "Owner requests": "An owner is waiting for an answer.",
    "Second approvals": "Another board member's action is on hold until you approve or decline.",
    "Invoices": "A vendor invoice waits for approval before it can be paid.",
    "Architectural review": "A neighbor is waiting on a decision about their plans.",
    "Records requests": "The Act sets a deadline for answering an owner's records request.",
    "Recurring deadlines": "A deadline the association must meet.",
    "Board agenda": "The board's agenda cannot move on until this is settled.",
    "Resolutions and policies": "A resolution waits for the board's vote.",
    "Violations": "A notice or hearing step is waiting on the board.",
    "Collections": "An owner's overdue account needs the next step.",
    "Vendors": "A vendor cannot be paid or used until this is done.",
    "Renewals": "A contract, license or policy is coming up for renewal.",
    "Paper mail": "An official notice must still reach an owner by mail.",
    "Signatures": "A document waits for your signature.",
    "Voting": "A vote is open and your ballot is not in yet.",
    "Setup": "Something in the association's setup needs a decision.",
    "Incidents": "An incident is open.",
}
# Groups where others are waiting on the board: ahead of items with no one waiting.
BLOCKING = frozenset(
    {
        "Owner requests",
        "Second approvals",
        "Invoices",
        "Architectural review",
        "Records requests",
        "Vendors",
        "Signatures",
        "Paper mail",
        "Violations",
        "Collections",
    }
)


@dataclass
class WeekRow:
    item: object
    why: str
    when: str
    minutes: int
    tone: str
    rank: int
    # The guided hub's step (0.57.0): what it says, its due words ("Overdue
    # 2 days", "Due Thu"), its one button and, for a decision that Decisions
    # waiting for you records in a batch, the tick box's field name there.
    title: str = ""
    detail: str = ""
    words: str = ""
    overdue: bool = False
    label: str = "Open"
    url: str = ""
    tick: str = ""
    # The approved dashboard (owner, 2026-12-02): a small tag before the
    # title (its due words, else its kind: "Decision", "Approve", "ARC",
    # "Setup 8 of 14") and whether its button is the list's one solid
    # (primary) button: the most urgent row only.
    tag: str = ""
    tag_tone: str = "info"
    primary: bool = False
    # How many My items this row stands for: 1, or every open vote,
    # election and survey in the grouped "Votes and surveys" row (D-MENUS).
    stands_for: int = 1


@dataclass
class Week:
    rows: list[WeekRow] = field(default_factory=list)
    total: int = 0  # everything waiting, shown or not
    shown: int = 0  # the My items the rows stand for (a grouped row counts its items)
    more: list[WeekRow] = field(default_factory=list)  # rows behind "See all N"
    minutes: int = 0
    minutes_text: str = ""
    start_url: str = ""
    start_batch: bool = False
    empty_text: str = ""

    @property
    def ticks(self) -> bool:
        """Any step that can be ticked and approved with the others."""
        return any(r.tick for r in self.rows)


# --- This week ---------------------------------------------------------------


def minutes_text(minutes: int) -> str:
    """ "about 10 minutes": rounded up to five, whole hours past an hour."""
    minutes = max(5, -(-minutes // 5) * 5)
    if minutes < 60:
        return f"about {minutes} minutes"
    hours, rest = divmod(minutes, 60)
    word = f"{hours} hour{'s' if hours != 1 else ''}"
    return f"about {word}" + (f" {rest} minutes" if rest else "")


def estimate(item) -> int:
    if item.decision:
        return DECISION_MINUTES
    return MINUTES.get(item.area, DEFAULT_MINUTES)


def urgency(item, today: datetime.date) -> tuple:
    """Overdue, then due within a week, then someone else is waiting on it,
    then by value (the group's place in the My items order); dates soonest
    first inside each step."""
    from core.my_items import AREAS

    if item.due and item.due < today:
        step = 0
    elif item.due and item.due <= today + datetime.timedelta(days=SOON_DAYS):
        step = 1
    elif item.area in BLOCKING:
        step = 2
    else:
        step = 3
    value = AREAS.index(item.area) if item.area in AREAS else len(AREAS)
    return (step, item.due or datetime.date.max, value)


def due_text(item, today: datetime.date) -> str:
    if item.due is None:
        return ""
    if item.due < today:
        return f"Overdue: was due {short_date(item.due, today)}"
    if item.due == today:
        return "Due today"
    return f"Due {short_date(item.due, today)}"


def this_week(
    user,
    items,
    *,
    today: datetime.date | None = None,
    total: int = 0,
    side: str | None = "board",
    limit: int | None = WEEK_LIMIT,
    group_ballots: bool = False,
) -> Week:
    """The things that need this person, most urgent first: the board side
    by default ("Your next steps" in Board Mode), ``side="home"`` for "What
    you need to do", ``side=None`` for everything (a login with one side
    only). ``limit=None`` lists them all. ``group_ballots`` draws every open
    vote, election and survey waiting for the person as one row ("Votes and
    surveys: N open", D-MENUS); the totals still count each of them."""
    from core import batch_decisions

    today = today or timezone.localdate()
    mine = [i for i in items if side is None or i.side == side]
    listed, grouped = list(mine), 0
    if group_ballots:
        ballots = [i for i in mine if i.kind == BALLOT]
        if len(ballots) > 1:
            listed = [i for i in mine if i.kind != BALLOT] + [ballot_group(ballots)]
            grouped = len(ballots)
    # Overdue first (D-MENUS: "overdue first"), then money owed on one's own
    # home (its Pay button is the list's solid one), then by urgency.
    ranked = sorted(
        listed,
        key=lambda i: (not (i.due and i.due < today), i.kind != "owe", urgency(i, today)),
    )
    # "Waiting" is the side's count from my_items.side_stats when the page has one
    # (the same number as the mode switch, the phone chip and My items, WD-003).
    week = Week(total=max(len(mine), total))
    ticks = _tick_fields(user)
    for item in ranked if limit is None else ranked[:limit]:
        step = urgency(item, today)[0]
        row = WeekRow(
            item=item,
            why=WHY.get(item.area) or item.detail,
            when=due_text(item, today),
            minutes=estimate(item),
            tone="danger" if step == 0 else "warning" if step == 1 else "info",
            rank=step,
        )
        if item.kind == BALLOT_GROUP:
            row.stands_for = grouped
        _as_step(row, today, ticks)
        week.rows.append(row)
    week.shown = sum(r.stands_for for r in week.rows)
    # One solid button per list (the approved dashboard): the most urgent
    # row's (overdue or soonest due; money owed ranks first); the rest outlined.
    if week.rows:
        week.rows[0].primary = True
    week.minutes = sum(r.minutes for r in week.rows)
    week.minutes_text = minutes_text(week.minutes) if week.rows else ""
    if week.rows:
        first = week.rows[0].item
        decidable = bool(first.decision) and policy.can(user, "agenda.decide")
        if decidable and batch_decisions.waiting(user, items=mine):
            week.start_url, week.start_batch = reverse("decisions"), True
        else:
            week.start_url = first.url
    return week


BALLOT = "ballot"  # core.my_items.BALLOT
BALLOT_GROUP = "ballot_group"


def ballot_group(ballots):
    """One step for every open vote, election and survey waiting for the
    person (D-MENUS, owner 2026-12-02): "Votes and surveys: N open", to the
    Votes and surveys page, due when the soonest of them closes."""
    from core.my_items import Item

    dues = [i.due for i in ballots if i.due]
    return Item(
        "Voting",
        f"Votes and surveys: {len(ballots)} open",
        "Your ballot or answer is waiting in each",
        reverse("voting"),
        "info",
        min(dues) if dues else None,
        nav="voting",
        icon="vote",
        side=ballots[0].side,
        action_label="Vote",
        action_url=reverse("voting"),
        kind=BALLOT_GROUP,
    )


# --- Since you were last here ------------------------------------------------


def touch_visit(user, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """Remember this load and return when the person's previous visit ended
    (None the first time, and while this visit is still the same one)."""
    from core import preview
    from core.models import DashboardVisit

    if preview.current_for(user) is not None:
        return None  # a preview leaves the viewer's own visit as it was
    now = now or timezone.now()
    row, created = DashboardVisit.objects.get_or_create(user=user, defaults={"seen_at": now})
    if created:
        return None
    if now - row.seen_at > VISIT_GAP:
        row.anchor = row.seen_at
    row.seen_at = now
    row.save(update_fields=["seen_at", "anchor"])
    return row.anchor


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def since_lines(user, since: datetime.datetime | None) -> list[dict]:
    """A few lines of what changed since ``since``: each one only for what
    this person may open, from the same scoped managers as those pages."""
    if since is None:
        return []
    from core.money import format_cents

    lines: list[dict] = []

    def add(text, url_name):
        lines.append({"text": text, "url": reverse(url_name)})

    if policy.can(user, "finance.view"):
        from django.db.models import Count, Sum

        from ledger.models import EntryKind, LedgerEntry

        paid = (
            LedgerEntry.objects.for_user(user)
            .filter(kind=EntryKind.PAYMENT, created_at__gt=since, reverses__isnull=True)
            .aggregate(n=Count("pk"), total=Sum("amount_cents"))
        )
        if paid["n"]:
            # Payments are stored as credits (negative); show the money in.
            add(
                f"{_plural(paid['n'], 'payment', 'payments')} received, "
                f"{format_cents(abs(paid['total'] or 0))} in all",
                "ledger_home",
            )
    if policy.can(user, "request.manage"):
        from operations.models import OwnerRequest

        n = OwnerRequest.objects.for_user(user).filter(created_at__gt=since).count()
        if n:
            add(f"{_plural(n, 'new owner request', 'new owner requests')}", "requests")
    if policy.can(user, "arc.view_all"):
        from arc.models import ArcRequest

        n = ArcRequest.objects.for_user(user).filter(submitted_at__gt=since).count()
        if n:
            add(f"{_plural(n, 'new ARC submission', 'new ARC submissions')}", "arc_list")
    if policy.can(user, "vote.view"):
        from governance.models import Vote, VoteKind, VoteStatus
        from governance.services import results

        passed = 0
        for vote in Vote.objects.filter(
            status=VoteStatus.CLOSED, kind=VoteKind.FORMAL, closed_at__gt=since
        ):
            outcome = results(vote)["outcome"]
            passed += bool(outcome and outcome["meets_threshold"])
        if passed:
            add(f"{_plural(passed, 'vote', 'votes')} passed", "voting")
    imports = 0
    if policy.can(user, "ownership.manage"):
        from community.models import RegisterImport

        imports += RegisterImport.objects.filter(imported_at__gt=since).count()
    if policy.can(user, "bank_feed.import"):
        from ledger.bankfeeds.models import ImportStatus, StatementImport

        imports += StatementImport.objects.filter(
            status=ImportStatus.COMMITTED, committed_at__gt=since
        ).count()
    if imports:
        add(f"{_plural(imports, 'import', 'imports')} done", "ledger_home")
    return lines


# --- Coming up ---------------------------------------------------------------


def calendar_rows(user) -> list[dict]:
    """The Calendar page's rows this person may see (meetings and events),
    read once per page: This week, Coming up and the home side all ask."""
    if not policy.can(user, "calendar.view"):
        return []
    from comms.views import _calendar_rows
    from core import request_cache

    return request_cache.remember(
        f"dashboard.calendar.{getattr(user, 'pk', None)}", lambda: _calendar_rows(user, "all")
    )


def coming_up(
    user,
    items,
    *,
    today: datetime.date | None = None,
    limit: int = 6,
    days: int = HORIZON_DAYS,
) -> list[dict]:
    """The next 30 days (or ``days``): meetings and events from the
    calendar, and the deadlines in My items (governance calendar, agenda,
    filings), soonest first."""
    today = today or timezone.localdate()
    end = today + datetime.timedelta(days=days)
    rows: list[dict] = []
    if policy.can(user, "calendar.view"):
        for r in calendar_rows(user):
            day = timezone.localtime(r["starts_at"]).date()
            if r["cancelled"] or not today <= day <= end:
                continue
            rows.append(
                {
                    "day": day,
                    "at": r["starts_at"],
                    "title": r["title"],
                    "url": r["url"],
                    "icon": "calendar",
                    "kind": "Meeting" if r["kind"] == "meeting" else "Event",
                }
            )
    seen = set()
    for item in items:
        if item.due and today <= item.due <= end and item.side != "home" and item.url not in seen:
            seen.add(item.url)
            rows.append(
                {
                    "day": item.due,
                    "title": item.title,
                    "url": item.url,
                    "icon": "clock",
                    "kind": "Deadline",
                }
            )
    rows.sort(key=lambda r: (r["day"], r["title"]))
    for r in rows:
        r["when"] = short_date(r["day"], today)
    return rows[:limit]


# --- The guided work hub (0.57.0) ----------------------------------------------
#
# Owner decision (2026-12-01): the dashboard is the place the board works
# from and where owners see what to do. Board Mode: "Your next steps" (My
# items, most urgent first, one button each), "This week" (meetings, votes
# closing, deadlines, ARC clocks), "Money at a glance" (finance viewers only)
# and "Finish setting up". Homeowner Mode: "What you need to do", "Your home"
# and "Coming up". Everything is read from the same sources as before: My
# items (core.my_items), the calendar, the one money source (ledger.money,
# D147) and the person's own accounts (scoped querysets).

WEEK_AHEAD_DAYS = 7  # This week
HOME_AHEAD_DAYS = 60  # the homeowner's Coming up
AHEAD_LIMIT = 5

# Each step's one button, by My items group (a decision by its kind). The
# item's own shortcut comes first (``Item.action_label``/``action_url``).
VERBS = {
    "Invoices": "Approve",
    "Second approvals": "Approve",
    "Owner requests": "Reply",
    "Signatures": "Sign",
    "Architectural review": "Review",
    "Resolutions and policies": "Vote",
    "Board agenda": "Decide",
    "Voting": "Vote",
    "Violations": "Review",
    "Collections": "Review",
    "Records requests": "Answer",
    "Work orders": "Update",
    "Vendors": "Review",
    "Renewals": "Review",
    "Paper mail": "Print",
    "Sign-in and security": "Fix",
    "Setup": "Fix",
}
DECISION_VERBS = {
    "board_consent": "Sign",
    "resolution_consent": "Sign",
    "invoice": "Approve",
    "disbursement": "Approve",
    "reimbursement": "Approve",
    "payment_plan": "Approve",
    "delayed_agree": "Agree",
    "delayed_agree_sensitive": "Agree",
    "agenda_reply": "Reply",
}
DEFAULT_VERB = "Open"


def due_words(due: datetime.date | None, today: datetime.date, *, owe: bool = False) -> str:
    """ "Overdue 2 days", "Due today", "Due tomorrow", "Due Thu", "Due Dec 14";
    money owed reads "Past due since Nov 1" or "Due by Dec 1"."""
    if due is None:
        return ""
    days = (due - today).days
    if owe:
        return (
            f"Past due since {short_date(due, today)}"
            if days < 0
            else f"Due by {short_date(due, today)}"
        )
    if days < 0:
        return f"Overdue {-days} day{'s' if days != -1 else ''}"
    if days == 0:
        return "Due today"
    if days == 1:
        return "Due tomorrow"
    if days < 7:
        return f"Due {due:%a}"
    return f"Due {short_date(due, today)}"


def step_action(item) -> tuple[str, str]:
    """The step's one button: (label, URL of the page where it is done)."""
    if item.action_label and item.action_url:
        return item.action_label, item.action_url
    if item.decision:
        return DECISION_VERBS.get(item.decision[0], "Decide"), item.url
    return VERBS.get(item.area, DEFAULT_VERB), item.url


def _tick_fields(user) -> frozenset[str]:
    """The decision kinds this person may tick and approve together on
    Decisions waiting for you (batch kinds only; none without the page)."""
    from core import batch_decisions, decisions

    if not decisions.may_open(user):
        return frozenset()
    batch_decisions._load()
    return frozenset(k for k, spec in batch_decisions.KINDS.items() if spec.batch)


def tick_field(item, kinds) -> str:
    """The field Decisions waiting for you reads for this item's choice."""
    if not item.decision or item.decision[0] not in kinds:
        return ""
    kind, target = item.decision[0], item.decision[1]
    return f"choice_{target}" if kind == "board_consent" else f"choice_{kind}_{target}"


# The tag of a step without a due date, by its My items group (the
# approved dashboard): one short word for what kind of step it is.
TAGS = {
    "Setup": "Setup",
    "Architectural review": "ARC",
    "Second approvals": "Approve",
    "Invoices": "Approve",
    "Signatures": "Sign",
    "Owner requests": "Request",
    "Records requests": "Request",
    "Voting": "Vote",
    "Renewals": "Renewal",
    "Vendors": "Renewal",
    "Sign-in and security": "Sign-in",
    "My home": "Home",
    "My account": "Account",
    "Notices": "Notices",
}
# Every step has a tag (owner, 2026-12-02: the titles line up in a column).
DEFAULT_TAG = "To do"


def _tag(row: WeekRow) -> None:
    item = row.item
    if row.words:
        row.tag = row.words
        row.tag_tone = "danger" if row.overdue else "warning" if row.rank <= 1 else "info"
    elif item.decision:
        row.tag = "Decision"
    else:
        row.tag = TAGS.get(item.area, "")
        if not row.tag:
            from core.my_items_views import kind_of

            kind = kind_of(item)
            row.tag = {
                "Decisions": "Decision",
                "Approvals": "Approve",
                "Requests": "Request",
                "Renewals": "Renewal",
                "Votes": "Vote",
                "Setup": "Setup",
            }.get(kind, DEFAULT_TAG)


def _as_step(row: WeekRow, today: datetime.date, ticks) -> None:
    item = row.item
    row.overdue = bool(item.due and item.due < today)
    if item.kind == "owe":
        amount, _sep, home = item.title.partition(" due for ")
        row.title, row.detail = f"Pay {amount}", home
        row.words = due_words(item.due, today, owe=True)
        # WP-014: straight to the Make a payment panel when it can be paid online.
        url = item.pay_url or item.action_url
        # "Pay" straight to the payment panel when it can be paid online
        # (owner, 2026-12-02); "See account" only when it cannot.
        row.label, row.url = ("Pay", url) if url else ("See account", item.url)
        _tag(row)
        return
    row.title, row.detail = item.title, item.detail
    row.words = due_words(item.due, today)
    row.label, row.url = step_action(item)
    row.tick = tick_field(item, ticks)
    if item.kind == "checklist":
        row.title, row.detail = item.title.removeprefix("Next: "), "Getting started"
        row.tag, row.tag_tone = item.detail, "success"
        return
    _tag(row)


def _time_words(at: datetime.datetime) -> str:
    """ "7 pm", "6:30 pm"."""
    at = timezone.localtime(at)
    minutes = f":{at:%M}" if at.minute else ""
    return f"{at.hour % 12 or 12}{minutes} {'am' if at.hour < 12 else 'pm'}"


def _day_words(day: datetime.date, today: datetime.date) -> str:
    if day == today:
        return "Today"
    if day == today + datetime.timedelta(days=1):
        return "Tomorrow"
    if 0 < (day - today).days < 7:
        return f"{day:%a}"
    return short_date(day, today)


def _open_votes(user, today: datetime.date, days: int) -> list[dict]:
    """Open votes closing within ``days``, for those who may see votes."""
    if not policy.can(user, "vote.view"):
        return []
    from core import request_cache
    from governance.models import Vote, VoteStatus

    end = today + datetime.timedelta(days=days)
    votes = request_cache.remember(
        "dashboard.open_votes",
        lambda: list(
            Vote.objects.filter(status=VoteStatus.OPEN, closes_at__isnull=False).order_by(
                "closes_at"
            )[:20]
        ),
    )
    rows = []
    for v in votes:
        day = timezone.localtime(v.closes_at).date()
        if today <= day <= end:
            rows.append(
                {
                    "day": day,
                    "at": v.closes_at,
                    "title": f"Vote closes · {v.title}",
                    "url": reverse("vote_detail", args=[v.pk]),
                    "kind": "Vote",
                }
            )
    return rows


def week_ahead(user, items, *, today: datetime.date | None = None) -> dict:
    """This week (Board Mode): the next seven days of meetings and events,
    votes closing, My items deadlines and ARC review clocks, soonest first;
    when nothing is on, the next thing in the coming 30 days."""
    today = today or timezone.localdate()
    end = today + datetime.timedelta(days=WEEK_AHEAD_DAYS)
    rows = coming_up(user, items, today=today, limit=50, days=WEEK_AHEAD_DAYS)
    rows += _open_votes(user, today, WEEK_AHEAD_DAYS)
    if policy.can(user, "arc.view_all"):
        from arc.models import ArcRequest

        for r in (
            ArcRequest.objects.for_user(user)
            .filter(state="in_review", review_due_on__gte=today, review_due_on__lte=end)
            .select_related("lot")
            .order_by("review_due_on")[:AHEAD_LIMIT]
        ):
            rows.append(
                {
                    "day": r.review_due_on,
                    "title": f"ARC decision due · {r.lot.label} · {r.title}",
                    "url": reverse("arc_detail", args=[r.pk]),
                    "kind": "ARC clock",
                }
            )
    seen: set[str] = set()
    out = []
    for r in sorted(rows, key=lambda r: (r["day"], r["title"])):
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        r["when"] = _day_words(r["day"], today) + (
            f" {_time_words(r['at'])}" if r.get("at") else ""
        )
        _chip(r)
        out.append(r)
    empty = ""
    if not out:
        later = coming_up(user, items, today=today, limit=1)
        empty = (
            f"Next: {later[0]['title']}, {later[0]['when']}."
            if later
            else "Nothing is scheduled in the next 30 days."
        )
    return {"rows": out[:AHEAD_LIMIT], "more": max(0, len(out) - AHEAD_LIMIT), "empty": empty}


def money_glance(user) -> dict | None:
    """Money at a glance (finance viewers only): the money in the bank from
    the one money source (``ledger.money.position``, D147, with its source
    named), what owners owe and the approved bills not yet paid (the Finance
    overview's own figures)."""
    if not policy.can(user, "finance.view"):
        return None
    from ledger import insights, money
    from ledger.books import basis as books_basis
    from ledger.finance_overview import bills_to_pay
    from ledger.services import balances

    pos = money.position()
    owed = [v for v in balances().values() if v > 0]
    bills, bills_n = bills_to_pay()
    return {
        "bank": pos.cash,
        "source": pos.label,
        # The approved dashboard (owner, 2026-12-02): each fund's money, the
        # basis and as-of line once above the cards, and this year's
        # operating result worked out (insights.ytd_surplus).
        "operating": pos.operating,
        "reserve": pos.reserve,
        "as_of": pos.as_of,
        "basis": books_basis.LABELS.get(insights.portal_basis(), ""),
        "owed": sum(owed),
        "behind": len(owed),
        "bills": bills,
        "bills_n": bills_n,
        "surplus": insights.ytd_surplus(),
        "url": reverse("finance_overview"),
    }


def your_homes(user, accounts, *, today: datetime.date | None = None) -> list[dict]:
    """Your home: each of the person's accounts (``dashboard.owner_panel``,
    scoped) with its balance, the next charge and its open requests."""
    if not accounts:
        return []
    from core.my_items import _pay_panel_url, _payable_online
    from core.scoping import own_records
    from ledger.services import upcoming_charges
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest, RequestState

    today = today or timezone.localdate()
    ids = [a["lot"].pk for a in accounts]
    open_requests: dict[int, list] = {}
    for lot_id, subject, state in (
        own_records(OwnerRequest.objects.for_user(user), user)
        .filter(lot_id__in=ids, state__in=OPEN_REQUEST_STATES)
        .order_by("-created_at")
        .values_list("lot_id", "subject", "state")
    ):
        open_requests.setdefault(lot_id, []).append((subject, state))
    from community.terms import charge_term

    payable = _payable_online(user)
    labels = dict(RequestState.choices)
    term = charge_term().variants()["term"]
    homes = []
    for a in accounts:
        lot, balance = a["lot"], a["balance"]
        # The next month's charge only: My account lists the installments too.
        dues = next(iter(upcoming_charges(balance, lot_id=lot.pk, months=1, on=today)), None)
        mine = open_requests.get(lot.pk, [])
        homes.append(
            {
                "lot": lot,
                "balance": balance,
                "next": dues,
                "next_when": short_date(dues.due_on, today) if dues else "",
                "next_label": f"Next {term}",
                "pay_ahead": _pay_panel_url(lot) if lot.pk in payable and balance <= 0 else "",
                # The approved dashboard: "Pay $X" when a balance is due and
                # this person may pay it online.
                "pay_now": _pay_panel_url(lot) if lot.pk in payable and balance > 0 else "",
                "requests": len(mine),
                "request_text": (
                    f"{mine[0][0]}, {labels.get(mine[0][1], mine[0][1]).lower()}"
                    if len(mine) == 1
                    else ""
                ),
            }
        )
    return homes


def home_coming(user, *, today: datetime.date | None = None) -> list[dict]:
    """Coming up (Homeowner Mode): the person's meetings and events and the
    votes closing, soonest first (the next charge is on Your home)."""
    today = today or timezone.localdate()
    end = today + datetime.timedelta(days=HOME_AHEAD_DAYS)
    rows: list[dict] = []
    for r in calendar_rows(user):
        day = timezone.localtime(r["starts_at"]).date()
        if r["cancelled"] or not today <= day <= end:
            continue
        rows.append(
            {
                "day": day,
                "at": r["starts_at"],
                "title": r["title"],
                "url": r["url"],
                "kind": "Meeting" if r["kind"] == "meeting" else "Event",
            }
        )
    rows += _open_votes(user, today, HOME_AHEAD_DAYS)
    rows.sort(key=lambda r: (r["day"], r["title"]))
    for r in rows:
        r["when"] = short_date(r["day"], today)
        _chip(r)
    return rows[:4]


def _chip(row: dict) -> None:
    """The date chip ("DEC 9") and one detail line of a Coming up row (the
    approved dashboard, owner 2026-12-02): a vote's title without its prefix
    and "Voting closes"; a meeting or event's time."""
    day = row["day"]
    row["chip"] = f"{day:%b} {day.day}".upper()
    title = row["title"]
    if title.startswith("Vote closes · "):
        row["name"], row["detail"] = title.removeprefix("Vote closes · "), "Voting closes"
    else:
        row["name"] = title
        row["detail"] = " · ".join(
            x for x in (row.get("kind", ""), _time_words(row["at"]) if row.get("at") else "") if x
        )


def need_counts(request, items) -> dict[str, dict[str, int]]:
    """How many things wait on the person, per side and in all, with how many
    are overdue: My items' own counts (``my_items.side_stats``, the same as
    the Board/Owner switch and the menu, D116), so the dashboard's numbers
    never disagree with them."""
    from core import my_items

    if request is not None:
        stats = my_items.side_stats(request)
    else:
        stats = {}
        for side in (my_items.HOME, my_items.BOARD_SIDE):
            mine = [i for i in items if i.side == side]
            stats[side] = {"n": len(mine), "overdue": sum(i.overdue for i in mine)}
    home, board = stats[my_items.HOME], stats[my_items.BOARD_SIDE]
    return {
        "home": {"n": home["n"], "overdue": home["overdue"]},
        "board": {"n": board["n"], "overdue": board["overdue"]},
        "all": {"n": home["n"] + board["n"], "overdue": home["overdue"] + board["overdue"]},
    }
