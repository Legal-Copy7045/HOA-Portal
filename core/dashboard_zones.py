"""The helpful dashboard (D133, owner: "make the dashboard as helpful as
possible and not just a bunch of panels").

The board zone reads, in order: **This week** (the few things that need this
person, most urgent first, each with why it matters and when, an estimated
time and one Start button), **Since you were last here**, **Coming up** (30
days), and **Money in one line**; every other panel sits under "More". The
home zone says what you owe, what needs you and what is happening in the
community. A part with nothing to say is not drawn at all.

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
    "Paper mail": "An official notice must still reach an owner by post.",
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


@dataclass
class Week:
    rows: list[WeekRow] = field(default_factory=list)
    total: int = 0  # everything waiting, shown or not
    minutes: int = 0
    minutes_text: str = ""
    start_url: str = ""
    start_batch: bool = False
    empty_text: str = ""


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


def this_week(user, items, *, today: datetime.date | None = None, total: int = 0) -> Week:
    """The things that need this person on the board side, most urgent first."""
    from core import batch_decisions
    from core.my_items import BOARD_SIDE

    today = today or timezone.localdate()
    mine = [i for i in items if i.side == BOARD_SIDE]
    ranked = sorted(mine, key=lambda i: urgency(i, today))
    # "Waiting" is the side's count from my_items.side_stats when the page has one
    # (the same number as the mode switch, the phone chip and My items, WD-003).
    week = Week(total=max(len(mine), total))
    for item in ranked[:WEEK_LIMIT]:
        step = urgency(item, today)[0]
        week.rows.append(
            WeekRow(
                item=item,
                why=WHY.get(item.area) or item.detail,
                when=due_text(item, today),
                minutes=estimate(item),
                tone="danger" if step == 0 else "warning" if step == 1 else "info",
                rank=step,
            )
        )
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


def coming_up(user, items, *, today: datetime.date | None = None, limit: int = 6) -> list[dict]:
    """The next 30 days: meetings and events from the calendar, and the
    deadlines in My items (governance calendar, agenda, filings), soonest
    first."""
    today = today or timezone.localdate()
    end = today + datetime.timedelta(days=HORIZON_DAYS)
    rows: list[dict] = []
    if policy.can(user, "calendar.view"):
        from comms.views import _calendar_rows

        for r in _calendar_rows(user, "all"):
            day = timezone.localtime(r["starts_at"]).date()
            if r["cancelled"] or not today <= day <= end:
                continue
            rows.append(
                {
                    "day": day,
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


# --- Money in one line -------------------------------------------------------


def money_line(user) -> dict | None:
    """ "Operating $X · Reserve $Y (above/below minimum) · N homes behind",
    linking to Finance. Only for those who may see finance; the parts that
    need books or a reserve minimum appear only when those exist."""
    if not policy.can(user, "finance.view"):
        return None
    from core import features
    from core.money import format_cents
    from ledger.services import balances

    parts: list[str] = []
    operating = reserve = None
    if features.enabled("books") and policy.can(user, "books.view"):
        from ledger import money
        from ledger.books import close

        # D147: the one money source (the books' last closed month, else today);
        # this line shows the books' figures only.
        if close.books_in_use():
            pos = money.position()
            operating, reserve = pos.operating, pos.reserve
    if operating is not None:
        parts.append(f"Operating {format_cents(operating)}")
    status = None
    if features.enabled("reserves") and policy.can(user, "reserves.view"):
        from ledger import reserve_minimum

        status = reserve_minimum.status()
    if status is not None:
        side = "below" if status["below"] else "above"
        parts.append(f"Reserve {format_cents(status['balance_cents'])} ({side} minimum)")
    elif reserve is not None:
        parts.append(f"Reserve {format_cents(reserve)}")
    behind = sum(1 for v in balances().values() if v > 0)
    parts.append(f"{_plural(behind, 'home', 'homes')} behind")
    return {
        "text": " · ".join(parts),
        "url": reverse("finance_overview"),
        "below": bool(status and status["below"]),
        "behind": behind,
    }


# --- Your home -----------------------------------------------------------------


def _pay_now(owe) -> str:
    urls = [i.pay_url for i in owe if i.pay_url]
    if not urls:
        return ""
    return urls[0] if len(urls) == 1 else reverse("my_account")


def home_zone(user, roles, items, news, next_meeting=None, letter=None) -> dict:
    """What you owe, what needs you and what is happening: only the parts
    that have something in them. ``letter``: the published President's letter
    (D128, ``presidents_letter.dashboard_letter``), shown in What's happening
    only while one is published for the dashboard."""
    from core.my_items import HOME

    mine = [i for i in items if i.side == HOME]
    owe = [i for i in mine if i.kind == "owe"]
    needs = [i for i in mine if i.kind != "owe"]
    happening: list[dict] = []
    if policy.can(user, "calendar.view") and next_meeting is None:
        from comms.views import _calendar_rows

        for r in _calendar_rows(user, "meetings"):
            if not r["cancelled"]:
                next_meeting = r
                break
    if next_meeting:
        happening.append(
            {
                "icon": "calendar",
                "label": "Next meeting",
                "text": f"{next_meeting['title']}, "
                f"{timezone.localtime(next_meeting['starts_at']):%a %b %-d}",
                "url": next_meeting["url"],
            }
        )
    if policy.can(user, "vote.view"):
        from governance.models import Vote, VoteStatus

        n = Vote.objects.filter(status=VoteStatus.OPEN).count()
        if n:
            happening.append(
                {
                    "icon": "vote",
                    "label": "Open votes",
                    "text": _plural(n, "vote is open", "votes are open"),
                    "url": reverse("voting"),
                }
            )
    if news:
        latest = news[0][0]
        happening.append(
            {
                "icon": "megaphone",
                "label": "Latest announcement",
                "text": latest.title,
                "url": reverse("announcement_detail", args=[latest.pk]),
            }
        )
    return {
        "any": bool(owe or needs or happening or letter),
        "owe": [
            {
                "item": i,
                "amount": i.title.split(" due for ")[0],
                "home": i.title.split(" due for ")[-1],
                "when": due_text(i, timezone.localdate()),
            }
            for i in owe
        ],
        # WP-014: one primary "Pay now" on the card, straight to My account's
        # Make a payment panel (one home payable online: that home's panel;
        # several: My account, which has a panel per home).
        "pay_now": _pay_now(owe),
        "needs": needs[:3],
        "needs_more": max(0, len(needs) - 3),
        "needs_total": len(needs),
        "happening": happening,
        "letter": letter,
    }
