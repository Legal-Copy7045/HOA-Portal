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

from core import item_guide, policy
from core.dates import short_date
from core.my_items import TEXTS_KIND

WEEK_LIMIT = 5  # "the N things" in This week
SOON_DAYS = 7  # "due soon" in This week
HORIZON_DAYS = 30  # Coming up
VISIT_GAP = datetime.timedelta(minutes=30)  # a longer gap starts a new visit

# Per-kind estimates and why lines live in one registry (core/item_guide.py,
# owner 2026-12-02); these names stay for the pages that read them.
MINUTES = {area: g.minutes for area, g in item_guide.AREAS.items()}
DEFAULT_MINUTES = item_guide.DEFAULT.minutes
DECISION_MINUTES = 2
WHY = {area: item_guide.why_you_text(g) for area, g in item_guide.AREAS.items()}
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
    # The version the row's words came from (``Item.seen``), sent back beside the tick, and
    # the field it goes in.
    seen: str = ""
    seen_field: str = ""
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
    # Plain-language dashboards (owner, 2026-12-02): "About 2 minutes" and
    # the Why you line, from the one registry (core/item_guide.py).
    minutes_words: str = ""
    why_you: str = ""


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
    """Minutes, from the one registry (core/item_guide.py)."""
    return item_guide.for_item(item).minutes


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
    surveys: N waiting for you", D-MENUS, b067); the totals still count each of them."""
    from core import batch_decisions, my_items

    today = today or timezone.localdate()
    mine = [i for i in items if side is None or i.side == side]
    listed, grouped = list(mine), 0
    if group_ballots:
        ballots = [i for i in mine if i.kind == BALLOT]
        if len(ballots) > 1:
            listed = [i for i in mine if i.kind != BALLOT] + [ballot_group(ballots)]
            grouped = len(ballots)
    # A decision due within a week first (issue 693: a consent closing in days was
    # hidden under old renewals), then overdue (D-MENUS), then money owed on one's own
    # home (its Pay button is the list's solid one), then by urgency.
    ranked = sorted(
        listed,
        key=lambda i: (
            i.kind == TEXTS_KIND,  # optional: after everything else
            not my_items.decide_now(i, today),
            not (i.due and i.due < today),
            i.kind != "owe",
            urgency(i, today),
        ),
    )
    # "Waiting" is the side's count from my_items.side_stats when the page has one
    # (the same number as the mode switch, the phone chip and My items, WD-003).
    week = Week(total=max(len(mine), total))
    ticks = _tick_fields(user)
    for item in ranked if limit is None else ranked[:limit]:
        step = urgency(item, today)[0]
        row = WeekRow(
            item=item,
            why=item_guide.why_you(item),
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
    person (D-MENUS, owner 2026-12-02): "Votes and surveys: N waiting for
    you" (b067: "open" is the Votes and surveys page's word for all of them), to the
    Votes and surveys page, due when the soonest of them closes."""
    from core.my_items import Item

    dues = [i.due for i in ballots if i.due]
    # Only surveys (a tenant's, b068 WD-HOME-013): answered, never voted.
    surveys_only = all(i.action_label == "Answer survey" for i in ballots)
    return Item(
        "Voting",
        f"Surveys: {len(ballots)} waiting for you"
        if surveys_only
        else f"Votes and surveys: {len(ballots)} waiting for you",
        "Your answer is waiting in each"
        if surveys_only
        else "Your ballot or answer is waiting in each",
        reverse("voting"),
        "info",
        min(dues) if dues else None,
        nav="voting",
        icon="vote",
        side=ballots[0].side,
        action_label="Answer surveys" if surveys_only else "Vote",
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

    # The same querysets as What happened (core.activity), so they never disagree.
    from django.db.models import Count, Sum

    from core import activity

    paid_qs = activity.payments(user, since)
    if paid_qs is not None:
        paid = paid_qs.aggregate(n=Count("pk"), total=Sum("amount_cents"))
        if paid["n"]:
            # Payments are stored as credits (negative); show the money in.
            add(
                f"{_plural(paid['n'], 'payment', 'payments')} received, "
                f"{format_cents(abs(paid['total'] or 0))} in all",
                "ledger_home",
            )
    qs = activity.new_requests(user, since)
    if qs is not None:
        # Owner report 2026-12-04: only requests that still need the
        # association to act (not resolved, closed, withdrawn or waiting on
        # the owner); the full history stays on "See everything that happened".
        from operations.models import RequestState

        qs = qs.filter(state__in=(RequestState.SUBMITTED, RequestState.IN_PROGRESS))
    if qs is not None and (n := qs.count()):
        # D179: owner questions are in the one Inbox.
        add(f"{_plural(n, 'new owner request', 'new owner requests')}", "inbox")
    qs = activity.arc_submissions(user, since)
    if qs is not None:
        # Owner 2026-12-04: as owner requests, only ARC submissions still
        # waiting on the committee or the board (not decided, completed,
        # withdrawn or back with the owner).
        from arc.models import ArcState

        qs = qs.filter(
            state__in=(
                ArcState.SUBMITTED,
                ArcState.IN_REVIEW,
                ArcState.PERMIT_REVIEW,
                ArcState.APPEAL,
            )
        )
    if qs is not None and (n := qs.count()):
        add(f"{_plural(n, 'new ARC submission', 'new ARC submissions')}", "arc_list")
    if policy.can(user, "vote.view"):
        from governance.models import Vote, VoteKind, VoteStatus
        from governance.services import results

        passed = 0
        for vote in Vote.objects.filter(
            status=VoteStatus.CLOSED,
            kind=VoteKind.FORMAL,
            closed_at__gt=since,
            # An amendment ballot's questions are counted by its teller, who
            # certifies them (D-AMEND card 4: turnout only until then).
            amendment__isnull=True,
        ):
            outcome = results(vote)["outcome"]
            passed += bool(outcome and outcome["meets_threshold"] and not outcome["voted_down"])
        if passed:
            add(f"{_plural(passed, 'vote', 'votes')} passed", "voting")
    imports = sum(
        qs.count()
        for qs in (activity.register_imports(user, since), activity.bank_imports(user, since))
        if qs is not None
    )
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
            if r["cancelled"] or r.get("held") or not today <= day <= end:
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
        # WP-014: "Pay" straight to the Make a payment panel when it can be
        # paid online (owner, 2026-12-02); else how to pay instead, "Pay by
        # check" (0.67.0, WD-HOME-001), never a promise it cannot keep.
        if item.pay_url:
            row.label, row.url = "Pay", item.pay_url
        else:
            row.label = item.action_label or "See account"
            row.url = item.action_url or item.url
        _tag(row)
        return
    row.title, row.detail = item.title, item.detail
    row.words = due_words(item.due, today)
    row.label, row.url = step_action(item)
    row.tick = tick_field(item, ticks)
    if row.tick and item.seen:
        row.seen, row.seen_field = item.seen, row.tick.replace("choice_", "seen_", 1)
    if item.kind == "checklist":
        # Owner 2026-12-21: "Finish setting up · N left" with what is left under it.
        row.tag, row.tag_tone = "Setup", "success"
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
        # The next payment (B082): the next month's charge or a special
        # assessment installment due before it, whichever comes first, with
        # the credit drawn down in date order; My account lists the rest.
        dues = next_payment(balance, lot.pk, today)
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


@dataclass
class NextPayment:
    """The dashboard's next payment: what is due on the first date ahead
    (the dues and any special assessment installment due that day)."""

    due_on: datetime.date
    amount_cents: int
    covered_by_credit: bool
    special: str = ""  # the installment's description, when one is in it
    # Autopay on: True when it pays all of it, False when not all (the
    # special assessment part); None when autopay is not on.
    autopay: bool | None = None
    autopay_cents: int = 0  # what autopay pays of it (the dues part)


def next_payment(balance: int, lot_id: int, today: datetime.date) -> NextPayment | None:
    """``ledger.services.upcoming_charges`` with installments: the rows of
    the first date that add to the balance (payment plan installments pay
    charges already in it), summed; covered only when the credit covers
    every one (B082)."""
    from ledger.services import upcoming_charges
    from payments.autopay import mark_upcoming

    rows = upcoming_charges(
        balance, lot_id=lot_id, months=1, on=today, installments=True, plans=False
    )
    if not rows:
        return None
    first = [r for r in rows if r.due_on == rows[0].due_on]
    mark_upcoming(lot_id, first)
    special = next((r.description for r in first if r.kind == "special"), "")
    on = first[0].autopay is not None
    return NextPayment(
        first[0].due_on,
        sum(r.amount_cents for r in first),
        all(r.covered_by_credit for r in first),
        special,
        all(r.autopay for r in first) if on else None,
        sum(r.amount_cents for r in first if r.autopay),
    )


def home_coming(user, *, today: datetime.date | None = None) -> list[dict]:
    """Coming up (Homeowner Mode): the person's meetings and events and the
    votes closing, soonest first (the next charge is on Your home)."""
    today = today or timezone.localdate()
    end = today + datetime.timedelta(days=HOME_AHEAD_DAYS)
    rows: list[dict] = []
    for r in calendar_rows(user):
        day = timezone.localtime(r["starts_at"]).date()
        if r["cancelled"] or r.get("held") or not today <= day <= end:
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


# --- Plain-language dashboards (owner, 2026-12-02) ---------------------------------
#
# Board Mode: "Welcome back, <first name>" with when the person last signed
# in, three tiles (Need you, Waiting on someone else, New since <date>), the
# Needs you cards (what, why you, about how long, one button) and, beside
# them, what waits on another role and what is new. Homeowner Mode: the
# balance in plain words with Pay now, at most one "thing for you" and five
# large task buttons.


def previous_sign_in(user) -> datetime.datetime | None:
    """When this login signed in before the current sign-in: the second
    newest of its own ``auth.login`` audit events (times only; the audit
    log records every sign-in, D7). None the first time, and in a preview."""
    from audit.models import AuditEvent
    from core import preview

    if preview.current_for(user) is not None or not getattr(user, "pk", None):
        return None
    times = list(
        AuditEvent.objects.filter(actor_id=user.pk, action="auth.login")
        .order_by("-occurred_at", "-id")
        .values_list("occurred_at", flat=True)[:2]
    )
    return times[1] if len(times) > 1 else None


def signin_line(previous: datetime.datetime | None, now: datetime.datetime | None = None) -> str:
    """ "You last signed in 16 days ago, on November 16. Here is what needs
    you and what changed."; shorter when it was today or yesterday."""
    if previous is None:
        return "Here is what needs you and what is waiting on others."
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    day = timezone.localtime(previous).date()
    days = (today - day).days
    if days <= 0:
        return "You last signed in earlier today."
    if days == 1:
        return "You last signed in yesterday. Here is what needs you and what changed."
    on = f"{day:%B} {day.day}" + (f", {day.year}" if day.year != today.year else "")
    return f"You last signed in {days} days ago, on {on}. Here is what needs you and what changed."


def since_words(at: datetime.datetime | None) -> str:
    """ "November 16" for the New since tile and heading."""
    if at is None:
        return ""
    day = timezone.localtime(at).date()
    return f"{day:%B} {day.day}"


LONG_MINUTES = 120  # "about 2 hours": above it the tile says where to start


@dataclass
class Needs:
    """The Needs you part: the cards shown (most urgent first), how many
    wait in all (My items' own count) and about how long they all take."""

    rows: list[WeekRow] = field(default_factory=list)
    total: int = 0
    minutes: int = 0
    minutes_text: str = ""
    overdue: int = 0
    # Over about two hours a total helps nobody (owner review, 2026-12-02):
    # "Start with the N overdue", else "Start with the top 5".
    start_text: str = ""


def needs_you(week: Week, items, side: str | None) -> Needs:
    """From This week's rows (already My items, scoped and permission-checked:
    an item is listed only for someone who may act on it, and recused
    matters are never there, D65): each card's estimate and why line from
    the one registry, and the total minutes of everything waiting."""
    mine = [i for i in items if side is None or i.side == side]
    minutes = sum(estimate(i) for i in mine)
    overdue = sum(1 for i in mine if i.overdue)
    top = min(WEEK_LIMIT, len(mine))
    for r in week.rows:
        r.minutes_words = item_guide.minutes_words(r.minutes)
        r.why_you = item_guide.why_you(r.item)
    return Needs(
        rows=week.rows,
        total=week.total,
        minutes=minutes,
        minutes_text=(minutes_text(minutes).capitalize() + " in all") if mine else "",
        overdue=overdue,
        start_text=(
            (f"Start with the {overdue} overdue" if overdue else f"Start with the top {top}")
            if minutes >= LONG_MINUTES
            else ""
        ),
    )


# Who holds a matter the board tracks (a role, never a person's name).
ROLE_TREASURER = "Treasurer"
ROLE_ARC = "Architectural Review Committee"
ROLE_BUDGET = "Treasurer and manager"
ROLE_OWNER = "A homeowner"
ROLE_VENDOR = "A vendor"
WAITING_LIMIT = 5


def _day_of(at) -> datetime.date:
    return timezone.localtime(at).date() if isinstance(at, datetime.datetime) else at


def waiting_on_others(user, items, *, today: datetime.date | None = None) -> list[dict]:
    """Open matters the board tracks that sit with another role: the books'
    close (treasurer), ARC reviews (the committee, "Day N of M"), a budget
    being drafted, owner requests waiting on the owner's reply and vendors
    asked for their papers. Each only for someone who may open its page
    (the same permission and scoped manager), never one already in this
    person's own Needs you, and in role words with counts: no names."""
    from django.db.models import Count, Min

    from core import features

    today = today or timezone.localdate()
    mine = {i.url.split("?", 1)[0] for i in items}
    out: list[dict] = []
    # WD-BOARD-016: nobody is shown as waiting on themselves (the treasurer
    # on the treasurer, the committee on the committee, the manager on the
    # treasurer and manager).
    roles = policy.roles_for(user)
    treasurer = "treasurer" in roles.offices
    reviewer = policy.ARC_REVIEWER in roles.groups
    drafter = treasurer or policy.MANAGER in roles.groups

    if policy.can(user, "books.view") and features.enabled("books") and not treasurer:
        from ledger.books import close

        for run_ in close.open_runs()[:2]:
            url = f"{reverse('books_close')}?period={run_.period}"
            if any(i.url == url for i in items):
                continue
            n = run_.blocking
            out.append(
                {
                    "role": ROLE_TREASURER,
                    "text": f"is closing the {close.run_label(run_)} books",
                    "detail": f"{n} exception{'s' if n != 1 else ''} left to resolve",
                    "url": url,
                }
            )

    if policy.can(user, "arc.view_all") and not reviewer:
        from arc.models import ArcRequest

        reviews = list(
            ArcRequest.objects.for_user(user)
            .filter(state="in_review")
            .exclude(review_due_on__isnull=True)
            .order_by("review_due_on")
            .values_list("pk", "submitted_at", "review_due_on")[:50]
        )
        reviews = [r for r in reviews if reverse("arc_detail", args=[r[0]]) not in mine]
        if reviews:
            _pk, submitted, due = reviews[0]
            start = _day_of(submitted) if submitted else today
            total = max(1, (due - start).days)
            day = max(1, (today - start).days + 1)
            clock = f"day {day} of {total}; " + ("past due" if today > due else "on time")
            many = len(reviews) != 1
            out.append(
                {
                    "role": ROLE_ARC,
                    "text": f"is reviewing {len(reviews)} request{'s' if many else ''}",
                    "detail": ("The soonest: " + clock) if many else clock.capitalize(),
                    "url": reverse("arc_list"),
                }
            )

    if policy.can(user, "finance.view") and not drafter:
        from ledger.models import Budget, BudgetStatus

        draft = Budget.objects.filter(status=BudgetStatus.DRAFT, fiscal_year__gte=today.year)
        draft = draft.order_by("fiscal_year").first()
        if draft is not None:
            out.append(
                {
                    "role": ROLE_BUDGET,
                    "text": f"are drafting the {draft.fiscal_year} budget",
                    "detail": "Not adopted yet",
                    "url": reverse("budget_detail", args=[draft.pk]),
                }
            )

    # "Homeowners have not yet replied to a question from the board" is gone
    # (owner 2026-12-08): the board no longer puts a request on the owner.

    if policy.can(user, "vendor.onboarding_review") and features.enabled("vendor_onboarding"):
        from operations.onboarding_models import OnboardingRound, RoundStatus

        found = OnboardingRound.objects.filter(
            status__in=[RoundStatus.DRAFT, RoundStatus.RETURNED]
        ).aggregate(n=Count("pk"), at=Min("status_changed_at"))
        n, oldest = found["n"], found["at"]
        if n:
            out.append(
                {
                    "role": ROLE_VENDOR if n == 1 else "Vendors",
                    "text": (
                        "has not yet sent their onboarding papers"
                        if n == 1
                        else f"have not yet sent their onboarding papers ({n})"
                    ),
                    "detail": f"Asked {short_date(_day_of(oldest), today)}" if oldest else "",
                    "url": reverse("vendors"),
                }
            )
    return out[:WAITING_LIMIT]


def _long_date(day: datetime.date, today: datetime.date) -> str:
    """ "January 1", with the year when it is not this year's."""
    return f"{day:%B} {day.day}" + (f", {day.year}" if day.year != today.year else "")


def _bank_payments(on_way) -> str:
    """ "A bank payment of $40.00", "2 bank payments of $80.00 together"."""
    from core.money import format_cents

    total = format_cents(sum(b["amount_cents"] for b in on_way))
    if len(on_way) == 1:
        return f"A bank payment of {total}"
    return f"{len(on_way)} bank payments of {total} together"


def owner_balances(user, homes, items, *, today: datetime.date | None = None) -> list[dict]:
    """The homeowner's balance in plain words, first on the page, always as
    an amount (owner, 2026-12-02: never "paid up"): "$0.00: nothing due.",
    "$40.00 credit" or "You owe $X. It was due <date>.", then "Your next
    payment is $185.00 on January 1.". Pay now only for someone who may pay
    online (never a view-only contact) and only while online payments are on;
    with nothing owed, Pay now only while the next payment is not covered by
    the account's credit, else "My account" (owner, 2026-12-05).
    ``homes`` are ``your_homes`` (scoped)."""
    from core.money import format_cents
    from core.my_items import payer_lot_ids
    from ledger.services import amount_due
    from payments import opening_hold
    from payments.autopay import shortfall as autopay_shortfall
    from payments.bank_status import covers_balance
    from payments.bank_status import processing as bank_processing

    today = today or timezone.localdate()
    owe = [i for i in items if i.kind == "owe"]
    payers = payer_lot_ids(user)
    # Account lots this person only looks at (view-only contacts).
    looks = policy.roles_for(user).account_lot_ids - payers
    out = []
    for h in homes:
        lot, balance = h["lot"], h["balance"]
        due = next((i for i in owe if i.lot_id == lot.pk), None)
        nxt = h.get("next")
        line = ""
        warn = ""
        processing = False
        # The step under the card ("For you to do") carries the one pay
        # button (0.67.0, WP-HOME-004: the amount owed has one route).
        step = due is not None
        if balance > 0 and lot.pk in looks:
            # A view-only contact (WD-HOME-012): the balance for information,
            # never "You owe" or a Pay button; the owners pay it.
            headline = f"Balance on this home (for your information): {format_cents(balance)}."
            when = amount_due(lot.pk).due_on
            if when:
                line = f"It {'was' if when < today else 'is'} due {_long_date(when, today)}."
            line += (" " if line else "") + "The owners pay it."
            tone, url = "info", ""
        elif balance > 0:
            headline = f"You owe {format_cents(balance)}."
            when = due.due if due and due.due else None
            if when and when < today:
                line = f"It was due {_long_date(when, today)}."
            elif when:
                line = f"It is due {_long_date(when, today)}."
            tone, url = "warning", h.get("pay_now")
            # A bank payment on its way that covers all of it (owner
            # 2026-12-13): say so instead of urging Pay now.
            on_way = bank_processing(user, lot.pk, None)
            if covers_balance(on_way, balance):
                processing = True
                started = min(b["started"] for b in on_way)
                # What happens to the money leads, never "You owe" (#671).
                headline = f"{format_cents(sum(b['amount_cents'] for b in on_way))} is on its way."
                line = (
                    f"{_bank_payments(on_way)} {'is' if len(on_way) == 1 else 'are'} "
                    f"processing (started {timezone.localtime(started):%b} "
                    f"{timezone.localtime(started).day}). It shows on your account once "
                    "your bank sends it."
                )
                tone, url, step = "info", "", False
            elif on_way:  # part of it: said before they pay the whole again (go-live 12-27)
                line += (" " if line else "") + (
                    f"{_bank_payments(on_way)} {'is' if len(on_way) == 1 else 'are'} on "
                    f"{'its' if len(on_way) == 1 else 'their'} way and not taken off yet."
                )
            if not url and due is not None and not processing:
                # Online payment not available (WD-HOME-001): say so plainly;
                # how to pay is on the step below.
                line += (" " if line else "") + (
                    "Online payment isn't available, so pay by check."
                    if due.action_label == "Pay by check"
                    else "Online payment isn't available."
                )
        else:
            headline = (
                f"{format_cents(-balance)} credit"
                if balance < 0
                else f"{format_cents(0)}: nothing due."
            )
            # Owner 2026-12-13 (replacing 2026-12-05's pay-ahead button): with
            # nothing owed the call to action is always "My account", which
            # still offers paying ahead.
            tone, url = "success", ""
            step = False
            if balance == 0 and opening_hold.balance_unknown(lot.pk):
                # Never that nothing is owed before the older balances are in (D-BALANCE-UNKNOWN).
                headline = f"{format_cents(0)} due through the portal."
                line += (" " if line else "") + "Older balances aren't loaded yet."
                tone = "info"
        if nxt is not None:
            line += (" " if line else "") + (
                f"Your next payment is {format_cents(nxt.amount_cents)}"
                f" on {_long_date(nxt.due_on, today)}"
                + (f" ({nxt.special})" if getattr(nxt, "special", "") else "")
                + "."
            )
            if getattr(nxt, "covered_by_credit", False):
                line += " Your credit covers it."
            elif getattr(nxt, "autopay", None) is True:
                line += " Autopay pays it."
            elif getattr(nxt, "autopay", None) is False and getattr(nxt, "special", ""):
                # B082: autopay pays only the monthly charge.
                paid = getattr(nxt, "autopay_cents", 0)
                # Owner 2026-12-10: say how (My account has Pay now, and
                # monthly autopay can include special assessments).
                line += (
                    f" Autopay pays {format_cents(paid)} of it (the monthly charge), not the "
                    "special assessment: pay that part with Pay now on My account, or include "
                    "special assessments in your monthly autopay there."
                    if paid
                    else " Autopay doesn't pay special assessments: pay it with Pay now on My "
                    "account, or include special assessments in your monthly autopay there."
                )
        # Owner 2026-12-18 (D-AUTOPAY-SHORT): autopay never pays an open
        # balance, so say plainly when it leaves money owed.
        short = (
            autopay_shortfall(lot.pk)
            if balance > 0 and not processing and lot.pk not in looks
            else None
        )
        if short:
            warn = (
                f"Autopay won't clear the {format_cents(short['left_cents'])} you owe now"
                + (" (it's past due)" if short["late"] else "")
                + ". Pay it with Pay now."
            )
        # The Your home card under More is gone (owner 2026-12-03); its open
        # requests line moved here, linked to My requests.
        n = h.get("requests") or 0
        requests = ""
        if n:
            requests = f"{n} open request{'' if n == 1 else 's'}"
            if h.get("request_text"):
                requests += f" ({h['request_text']})"
            requests += "."
        out.append(
            {
                "lot": lot,
                "headline": headline,
                "line": line,
                "warn": warn,
                "tone": tone,
                "pay_url": url or "",
                "pay_label": "Pay now",
                "processing": processing,
                # No second route to My account beside the step's button.
                "account_url": "" if step else reverse("my_account"),
                "account_label": "See the account" if lot.pk in looks else "My account",
                "requests": requests,
                "requests_url": reverse("requests") + "?mine=1" if requests else "",
            }
        )
    return out


def owed_line(balances: list[dict]) -> list[dict]:
    """A committee member's money owed as one line each, first on their
    reviews dashboard (owner 2026-12-03, WD-BOARD-011): "You owe $158.38." with
    Pay now, else How to pay (My account). Nothing for a balance that is
    paid, a credit or only for information."""
    out = []
    for b in balances:
        if b["tone"] != "warning":
            continue
        out.append(
            {
                "lot": b["lot"],
                "headline": b["headline"],
                "url": b["pay_url"] or reverse("my_account"),
                "label": "Pay now" if b["pay_url"] else "How to pay",
            }
        )
    return out


# The auditor's read-only start page (owner 2026-12-03): the pages an auditor
# reads most, each only if their role may already open it (the page's own
# permission) and its feature is on. No to-dos: they cannot act on any.
AUDITOR_PAGES = (
    (
        "audit_exports",
        "books.audit_export",
        "Audit export",
        "download",
        "The year's books, packaged for the audit.",
    ),
    ("reports", "reports.view", "Reports", "chart", "Financial and community reports."),
    (
        "general_ledger",
        "books.view",
        "General ledger",
        "book",
        "Every entry in the books, by account.",
    ),
    # 0.78.0: the log left the sidebar for the Association overview; the
    # auditor keeps a one-click way to it here.
    (
        "sysadmin_activity",
        "audit.view_sysadmin_activity",
        "Sysadmin activity log",
        "terminal",
        "What anyone holding the sysadmin role did.",
    ),
)


def auditor_start(user, items, request) -> dict:
    from core import features

    pages = []
    for name, permission, label, icon, sub in AUDITOR_PAGES:
        if not policy.can(user, permission):
            continue
        if not features.url_name_enabled(name, request):
            continue
        pages.append({"key": name, "label": label, "icon": icon, "sub": sub, "url": reverse(name)})
    # The login's own sign-in step (a backup method) is theirs to act on.
    signin = [i for i in items if i.area == "Sign-in and security"][:2]
    return {"pages": pages, "signin": signin}


def drop_pay_rows(steps: Week, balances: list[dict]) -> None:
    """The "You owe" card is the one route to paying (owner 2026-12-13): the
    money-owed step ("Pay $X ... Pay now") is not drawn again in "For you to
    do" when the card has Pay now, or says a payment is processing. Without
    an online route (pay by check) the step stays: it carries the check
    instructions. The count under the heading drops with the rows."""
    covered = {b["lot"].pk for b in balances if b["pay_url"] or b["processing"]}

    def kept(row) -> bool:
        item = row.item
        return not (item.kind == "owe" and item.lot_id in covered)

    gone = [r for r in list(steps.rows) + list(steps.more) if not kept(r)]
    steps.rows = [r for r in steps.rows if kept(r)]
    steps.more = [r for r in steps.more if kept(r)]
    steps.total = max(steps.total - sum(r.stands_for for r in gone), 0)
    steps.shown = sum(r.stands_for for r in steps.rows)


def owner_banner(steps: Week, *, today: datetime.date | None = None) -> dict | None:
    """The top of "For you to do" (owner 2026-12-03, mockup approved): money
    owed always comes first (owner 2026-12-03); otherwise the most urgent of
    the person's own items other than the Getting started row and the optional
    review of text settings, with about how long it takes and its one button;
    else the Getting started row, else simply the first step."""
    today = today or timezone.localdate()
    every = list(steps.rows) + list(steps.more)
    if not every:
        return None
    owed = [r for r in every if r.item.kind == "owe"]
    rows = [r for r in every if r.item.kind not in ("checklist", TEXTS_KIND)]
    setup = [r for r in every if r.item.kind == "checklist"]
    r = (owed or rows or setup or every)[0]
    item = r.item
    voting = item.area == "Voting" or item.kind in (BALLOT, BALLOT_GROUP)
    when = ""
    if item.due:
        if item.due < today:
            when = f"It was due {_long_date(item.due, today)}."
        else:
            word = "Voting closes" if voting else "Due"
            when = f"{word} {item.due:%A}, {_long_date(item.due, today)}."
    minutes = item_guide.minutes_words(estimate(item))
    label = {"Vote": "Vote now", "Pay": "Pay now"}.get(r.label, r.label)
    takes = f"It takes {minutes[0].lower()}{minutes[1:]}."
    offline = item.kind == "owe" and not item.pay_url
    if offline:
        # Not payable online here (0.67.0, WD-HOME-001): how to pay by check
        # instead of how long an online payment takes.
        takes = getattr(item, "pay_note", "") or ""
    return {
        "title": r.title,
        # Money owed names its home (an owner of two homes sees which).
        # Finish setting up names what is left (owner 2026-12-21).
        "detail": r.detail if item.kind in ("owe", "checklist") else "",
        "when": when,
        "takes": takes,
        "minutes": "" if offline else minutes,
        "slips_url": getattr(item, "slips_url", "") if offline else "",
        "label": label,
        "url": r.url,
        # The step it shows, so the rows under it list only the rest
        # (owner 2026-12-03: one card, never the same step twice).
        "row": r,
        "checklist": item.kind == "checklist",
        "texts": item.kind == TEXTS_KIND,
    }


def owner_tasks(user, *, request=None) -> list[dict]:
    """The five large buttons of the homeowner home (owner, 2026-12-02), each
    to the existing page that does it, only where the person's role may open
    it and its feature is on (core.features)."""
    from core import features

    def on(url_name: str) -> bool:
        return features.url_name_enabled(url_name, request)

    tasks: list[dict] = []
    if policy.can(user, "ledger.view_own") and on("my_account"):
        pays = policy.can(user, "payments.pay") and features.enabled("online_payments", request)
        tasks.append(
            {
                "key": "balance",
                "title": "See my balance and pay" if pays else "See my balance",
                "sub": "What you owe, what you paid, and pay online"
                if pays
                else "What you owe and what you paid",
                "sub_short": "What you owe and what you paid",
                "url": reverse("my_account"),
                "icon": "wallet",
            }
        )
    if policy.can(user, "arc.submit") and on("arc_list"):
        tasks.append(
            {
                "key": "arc",
                "title": "Start a home change request (ARC)",
                "sub": "A fence, shed, paint color, tree or other outside change, reviewed by"
                " the Architectural Review Committee",
                "sub_short": "Fence, shed, paint, trees",
                "url": reverse("arc_list") + "?mine=1&new=1#new-request",
                "icon": "home",
            }
        )
    if policy.can(user, "resolution.view") and on("resolutions"):
        tasks.append(
            {
                "key": "decisions",
                "title": "Read board decisions",
                "sub": "Resolutions the board has passed and the policies in force",
                "sub_short": "Resolutions and policies",
                "url": reverse("resolutions"),
                "icon": "file",
            }
        )
    if policy.can(user, "document.view_owner") and on("documents"):
        tasks.append(
            {
                "key": "documents",
                "title": "Find a document",
                "sub": "The Declaration, the rules, forms and meeting papers",
                "sub_short": "Rules, forms and papers",
                "url": reverse("documents"),
                "icon": "file",
            }
        )
    tasks.append(
        {
            "key": "contact",
            "title": "Update my phone and email",
            "sub": "How the association reaches you",
            "sub_short": "How we reach you",
            "url": reverse("my_profile") + "#contact",
            "icon": "user",
        }
    )
    # Our community (0.81.0, owner 2026-12-06): right after phone and email.
    if policy.can(user, "community.overview"):
        tasks.append(
            {
                "key": "community",
                "title": "Our community",
                "sub": "Neighbors, committees and what's going on",
                "sub_short": "What's going on",
                "url": reverse("our_community"),
                "icon": "heart",
            }
        )
    asks = policy.can(user, "request.submit")
    if on("help"):
        help_url = reverse("help")
        help_sub = "Short answers, or ask the board" if asks else "Short answers"
    else:
        # Help pages off (feature owner_help): Ask the board stays on.
        help_url, help_sub = reverse("ask_board"), "Ask the board"
    if asks or on("help"):
        tasks.append(
            {
                "key": "help",
                "title": "Get help",
                "sub": help_sub,
                "sub_short": ("Answers, or ask a person" if asks else "Short answers")
                if on("help")
                else "Ask the board",
                "url": help_url,
                "icon": "help",
                "wide": True,
            }
        )
    return tasks


def even_grid(tasks: list[dict]) -> list[dict]:
    """The task buttons sit two to a row (owner 2026-12-06): when the count
    of buttons that are not already full width is odd, the last of them
    spans the row, so no row is left half empty (a tenant without ARC or a
    balance, say). Returns the same list, marked."""
    narrow = [t for t in tasks if not t.get("wide")]
    if len(narrow) % 2:
        narrow[-1]["wide"] = True
    return tasks


def association_health(user) -> dict | None:
    """WD-BOARD-009 (0.68.0): conditions of the association, not tasks: shown
    once on the board dashboard's "Association health" card, never counted
    in My items. Today: actions fewer than two people with two-step sign-in
    can take (decision D4), for those who manage the rules (as My items'
    coverage note was). ``None`` when there is nothing to say."""
    from core import policy

    if not policy.can(user, "community.manage_rules"):
        return None
    thin = policy.thinly_covered_actions()
    if not thin:
        return None
    return {
        "thin": thin,
        "can_invite": policy.can(user, "person.manage"),
    }
