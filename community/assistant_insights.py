"""Helper insights (D-HELPER-INSIGHTS, owner 2026-12-18: "see what persona is
in use the most, what type of questions are getting asked and some general
analytics on the helper"). A sysadmin page inside System administration
(``system.helper_insights``; the owner chose it over the board's menu).

What is counted, when a question is asked (``record_question``), rated
(``record_feedback``) or sent to the board (``record_sent``): one
``AssistantTally`` row per day and value of one dimension at a time. No
text, no login, and no row joins two dimensions, so an hour is never tied
to a topic, nor a helper to a page; the question itself stays the day only
(claims review SEC-002). Counted even when the board keeps no questions
(``assistant.keep_days`` 0): a count holds nothing of the question. Kept
two years (``KEEP_DAYS``), deleted by the assistant's daily clean-up.

Topics come from a fixed word list (``TOPICS``), never from the AI. The
helper is the one the login has chosen (``helper_for``); people per helper
are counted from the logins' choices, never from questions, and a group of
one or two shows as "fewer than 3".
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone
from django.utils.html import format_html, format_html_join

PERMISSION = "system.helper_insights"
KEEP_DAYS = 731
PERIODS = (30, 90, 365)
SMALL = 3  # a group of people smaller than this shows as "fewer than 3"
UNANSWERED_SHOWN = 8  # groups of unanswered questions on the page; the rest on What people asked
LOOK_AT = 3  # this many gaps, "Not helpful" taps or sends on a topic make it worth a look

# (key, label, pattern). The first match wins, so the narrower topics come first.
TOPICS: tuple[tuple[str, str, str], ...] = (
    (
        "selling",
        "Selling or refinancing",
        r"\b(sell|selling|sold|sale|resale|refinanc\w*|closing|title company|"
        r"estoppel|certificate|buyer|realtor|listing)\b",
    ),
    (
        "renting",
        "Renting out a home",
        r"\b(rent|renting|rental|lease|leasing|tenant\w*|airbnb|short[- ]term)\b",
    ),
    (
        "stormwater",
        "Stormwater and common land",
        r"\b(storm\s?water|basin\w*|pond|drain\w*|flood\w*|common (land|area)|"
        r"open space|mow\w*|easement\w*|street ?lights?|monument)\b",
    ),
    (
        "meetings",
        "Meetings and voting",
        r"\b(meeting\w*|vote\w*|voting|ballot\w*|election\w*|elect|proxy|proxies|quorum|"
        r"minutes|agenda|board members?|who is on the board|amend\w*)\b",
    ),
    (
        "arc",
        "Fences, sheds and ARC requests",
        r"\b(fence\w*|shed\w*|arc|architectural|approval|permit\w*|deck\w*|patio\w*|"
        r"paint\w*|color|siding|roof\w*|solar|addition|pool|hot tub|landscap\w*|"
        r"tree\w*|mailbox\w*|change request)\b",
    ),
    (
        "pets",
        "Pets",
        r"\b(pet|pets|dog\w*|cat|cats|animal\w*|leash\w*|barking|chicken\w*)\b",
    ),
    (
        "parking",
        "Parking and vehicles",
        r"\b(park|parking|parked|car|cars|truck\w*|vehicle\w*|rv|boat\w*|trailer\w*|"
        r"driveway\w*|garage\w*|tow\w*)\b",
    ),
    (
        "trash",
        "Trash and recycling",
        r"\b(trash|garbage|recycl\w*|bulk pickup|pick-?up day|yard waste|bins?|dumpster)\b",
    ),
    (
        "money",
        "Dues and payments",
        r"\b(dues|assessment\w*|monthly charge|charge\w*|pay|paid|paying|payment\w*|"
        r"autopay|balance|owe|owed|late fee\w*|fee\w*|fines?|bill\w*|statement\w*|"
        r"invoice\w*|receipt\w*|refund\w*|budget|reserve\w*|special assessment)\b",
    ),
    (
        "portal",
        "Using the portal",
        r"\b(portal|log ?in|sign ?in|password|passkey|authenticator|account|profile|"
        r"email|notification\w*|app|website|upload\w*|download\w*|acorn|helper)\b",
    ),
)
OTHER = ("other", "Didn't fit a topic")
TOPIC_LABELS = {key: label for key, label, _ in TOPICS} | {OTHER[0]: OTHER[1]}
_TOPIC_RE = [(key, re.compile(pattern, re.I)) for key, _, pattern in TOPICS]

# The page open when the question was asked: the first part of its address.
PAGES: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("dashboard", "Dashboard", frozenset({""})),
    ("account", "My account", frozenset({"my-account"})),
    ("home", "My home", frozenset({"my-home", "my-lot", "my-history"})),
    ("arc", "Home change requests", frozenset({"arc", "signoffs"})),
    ("documents", "Documents", frozenset({"documents", "records", "signatures"})),
    (
        "meetings",
        "Meetings and votes",
        frozenset(
            {
                "meetings",
                "votes",
                "voting",
                "ballot",
                "elections",
                "proxies",
                "resolutions",
                "topics",
                "surveys",
            }
        ),
    ),
    ("fees", "Fees and fines", frozenset({"fees"})),
    ("help", "Help", frozenset({"help", "faq", "welcome"})),
    ("board", "Board pages", frozenset({"board", "finance", "budget", "reserves", "people"})),
)
PAGE_LABELS = {key: label for key, label, _ in PAGES} | {"other": "Everywhere else"}
_PAGE_BY_SEGMENT = {seg: key for key, _, segs in PAGES for seg in segs}

OUTCOMES = (
    ("mine", "From their own records"),
    ("answered", "From the documents and Help guide"),
    ("not_found", "Not in the documents"),
    ("failed", "Couldn't answer (service busy or an error)"),
)
# What ``assistant._audience`` records: the board and the manager together, since a kind with
# one person in it would name them (#333). ``board`` and ``manager`` are older counts.
AUDIENCES = (("resident", "Owners and residents"), ("staff", "Board and manager"))
STAFF = ("staff", "board", "manager")
DEVICES = (("phone", "On a phone"), ("computer", "On a computer"))
GAPS = ("not_found", "failed")
_PHONE = re.compile(r"Mobi|Android|iPhone|iPod", re.I)


def topic_of(text: str) -> str:
    """The question's topic key, from the word list (``other`` when none fits)."""
    for key, pattern in _TOPIC_RE:
        if pattern.search(text or ""):
            return key
    return OTHER[0]


def device_of(request) -> str:
    if request is None:
        return ""
    agent = request.META.get("HTTP_USER_AGENT", "")
    if not agent:
        return ""
    return "phone" if _PHONE.search(agent) else "computer"


def page_of(request) -> str:
    """Which part of the portal the person was on: the page that opened the
    helper (the panel's request carries it as its referrer), else the
    helper's own page. Only the first part of the address, from this site."""
    if request is None:
        return ""
    referrer = request.META.get("HTTP_REFERER", "")
    parts = urlsplit(referrer) if referrer else None
    if not parts or (parts.netloc and parts.netloc != request.get_host()):
        return "help"
    first = parts.path.strip("/").split("/", 1)[0]
    return _PAGE_BY_SEGMENT.get(first, "other")


def helper_kept(key: str) -> str:
    """The helper to keep on a stored question: none while only one or two people have it,
    since it would tell who asked (#333 BUG-002)."""
    if not key or _choices()["by_helper"].get(key, 0) < SMALL:
        return ""
    return key


def helper_for(user, request=None) -> str:
    """The helper this login talks to: its own choice or the community's
    default (D-PERSONAS, ``community.helpers``)."""
    from community import helpers

    return str(helpers.chosen(user).key)


def _add(day: datetime.date, counts: list[tuple[str, str]]) -> None:
    from community.models import AssistantTally

    with transaction.atomic():
        for dimension, value in counts:
            if not value:
                continue
            row, made = AssistantTally.objects.get_or_create(
                day=day, dimension=dimension, value=value[:40], defaults={"count": 1}
            )
            if not made:
                AssistantTally.objects.filter(pk=row.pk).update(count=F("count") + 1)


def _count_safely(day_and_counts) -> None:
    """Count, but never let a count cost someone their answer, their rating or
    their request to the board: any failure is logged (no text) and dropped."""
    try:
        _add(*day_and_counts())
    except Exception:  # a count must never cost what the person did
        import logging

        logging.getLogger(__name__).warning("helper insights: count not recorded")


def record_question(*, outcome: str, audience: str, topic: str, helper: str, request) -> None:
    """Count one question on today's date, one dimension at a time."""

    def counts():
        now = timezone.localtime()
        rows = [
            ("outcome", outcome),
            ("audience", audience),
            ("topic", topic),
            ("helper", helper),
            ("device", device_of(request)),
            ("page", page_of(request)),
            ("hour", f"{now.hour:02d}"),
        ]
        if outcome in GAPS:
            rows.append(("topic_gap", topic))
        return now.date(), rows

    _count_safely(counts)


def record_feedback(question, helpful: bool, *, helper: str = "") -> None:
    """A first "Helpful" or "Not helpful" tap, counted on the question's day. ``helper``:
    the asker's own now, where the question kept none (fewer than three people had it)."""
    word = "helpful" if helpful else "unhelpful"
    _count_safely(
        lambda: (
            timezone.localtime(question.asked_at).date(),
            [
                ("rated", word),
                (f"topic_{word}", question.topic or OTHER[0]),
                (f"helper_{word}", question.helper or helper),
            ],
        )
    )


def record_sent(question_text: str) -> None:
    """A question the person sent on to the board from the helper."""
    _count_safely(
        lambda: (
            timezone.localdate(),
            [("sent", "board"), ("topic_sent", topic_of(question_text))],
        )
    )


def purge(now=None) -> int:
    from community.models import AssistantTally

    today = timezone.localdate(now)
    gone, _ = AssistantTally.objects.filter(
        day__lt=today - datetime.timedelta(days=KEEP_DAYS)
    ).delete()
    return gone


# --- The page ---------------------------------------------------------------------------------


@dataclass
class Window:
    days: int
    first: datetime.date
    last: datetime.date

    @property
    def before(self) -> Window:
        last = self.first - datetime.timedelta(days=1)
        return Window(self.days, last - datetime.timedelta(days=self.days - 1), last)


def window(days: int, today: datetime.date | None = None) -> Window:
    days = days if days in PERIODS else PERIODS[0]
    today = today or timezone.localdate()
    return Window(days, today - datetime.timedelta(days=days - 1), today)


def _totals(w: Window) -> dict[str, dict[str, int]]:
    from community.models import AssistantTally

    out: dict[str, dict[str, int]] = {}
    rows = (
        AssistantTally.objects.filter(day__gte=w.first, day__lte=w.last)
        .values("dimension", "value")
        .annotate(n=Sum("count"))
    )
    for r in rows:
        out.setdefault(r["dimension"], {})[r["value"]] = r["n"] or 0
    return out


def _by_day(w: Window, dimension: str) -> dict[datetime.date, dict[str, int]]:
    from community.models import AssistantTally

    out: dict[datetime.date, dict[str, int]] = {}
    for r in AssistantTally.objects.filter(
        dimension=dimension, day__gte=w.first, day__lte=w.last
    ).values("day", "value", "count"):
        out.setdefault(r["day"], {})[r["value"]] = r["count"]
    return out


def _pct(part: int, whole: int) -> int | None:
    return round(100 * part / whole) if whole else None


def people_shown(n: int) -> str:
    return "fewer than 3" if 0 < n < SMALL else str(n)


def _helpers_known() -> list[tuple[str, str]]:
    """Every helper there is, as (key, name): the choosable helpers (D-PERSONAS)."""
    from community import helpers

    return [(str(h.key), str(h.name)) for h in helpers.HELPERS.values()]


def _choices() -> dict:
    """Logins by chosen helper (``accounts.User.helper``, "" = the community's
    default) and the first-use question's answers (``helper_asked``)."""
    from django.contrib.auth import get_user_model

    from community import helpers

    user_model = get_user_model()
    default = str(helpers.community_default().key)
    logins = user_model.objects.filter(is_active=True)
    by_helper: dict[str, int] = {}
    for row in logins.values("helper").annotate(n=Count("id")):
        key = row["helper"] or default
        by_helper[key] = by_helper.get(key, 0) + row["n"]
    asked = logins.filter(helper_asked=True)
    funnel = {
        "asked": people_shown(asked.count()),
        "picked": people_shown(asked.exclude(helper="").count()),
        "kept": people_shown(asked.filter(helper="").count()),
        "not_yet": people_shown(logins.filter(helper_asked=False).count()),
    }
    return {"by_helper": by_helper, "default": default, "funnel": funnel}


def _bars_svg(series: list[tuple[str, list[tuple[str, int]]]], colors: dict[str, str], labels):
    """Stacked bars, drawn on the server (no script). ``series`` is
    [(bucket label, [(key, count), ...]), ...]."""
    width, height = 560, 120
    top = max([sum(n for _, n in parts) for _, parts in series] + [1])
    step = width / max(len(series), 1)
    rects = []
    for i, (_, parts) in enumerate(series):
        y = float(height)
        for key, n in parts:
            if not n:
                continue
            h = n / top * (height - 6)
            y -= h
            rects.append(
                (
                    f"{i * step + 1:.1f}",
                    f"{y:.1f}",
                    f"{max(step - 2, 1):.1f}",
                    f"{h:.1f}",
                    colors.get(key, "hi-c1"),
                )
            )
    ticks = [
        (f"{i * step + step / 2:.1f}", str(height + 14), anchor, text)
        for i, anchor, text in labels(series)
    ]
    return format_html(
        '<svg class="hi-chart" viewBox="0 0 {} {}" role="img" aria-hidden="true">{}{}'
        '<line class="hi-base" x1="0" x2="{}" y1="{}" y2="{}"/></svg>',
        width,
        height + 18,
        format_html_join(
            "",
            '<rect x="{}" y="{}" width="{}" height="{}" rx="2" class="{}"/>',
            rects,
        ),
        format_html_join(
            "", '<text class="hi-axis" x="{}" y="{}" text-anchor="{}">{}</text>', ticks
        ),
        width,
        height,
        height,
    )


def _short(day: datetime.date, end: datetime.date, size: int) -> bool:
    return (end - day).days + 1 < size


def _day_series(w: Window):
    by_day = _by_day(w, "audience")
    buckets: list[tuple[str, list[tuple[str, int]]]] = []
    size = 1 if w.days <= 31 else 7 if w.days <= 120 else 30
    day = w.first
    while day <= w.last:
        end = min(day + datetime.timedelta(days=size - 1), w.last)
        sums = {"resident": 0}
        d = day
        while d <= end:
            for k, n in by_day.get(d, {}).items():
                sums[k] = sums.get(k, 0) + n
            d += datetime.timedelta(days=1)
        buckets.append(
            (
                # A last, shorter stretch says how far it goes, never a whole week or month.
                f"{day:%b} {day.day}"
                + (
                    f" ({(end - day).days + 1} days)" if size > 1 and _short(day, end, size) else ""
                ),
                [
                    ("resident", sums["resident"]),
                    ("board", sum(sums.get(k, 0) for k in STAFF)),
                ],
            )
        )
        day = end + datetime.timedelta(days=1)

    def labels(series):
        n = len(series)
        picks = sorted({0, n // 3, 2 * n // 3, n - 1}) if n else []
        return [
            (i, "start" if i == 0 else "end" if i == n - 1 else "middle", series[i][0])
            for i in picks
        ]

    return _bars_svg(buckets, {"resident": "hi-c1", "board": "hi-c5"}, labels), size


def _heat(w: Window) -> list[dict]:
    """Questions by weekday and hour (community time): the hour counts of
    each day, added up by weekday."""
    grid = [[0] * 24 for _ in range(7)]
    for day, hours in _by_day(w, "hour").items():
        for hour, n in hours.items():
            if hour.isdigit() and 0 <= int(hour) < 24:
                grid[day.weekday()][int(hour)] += n
    top = max([max(r) for r in grid] + [1])
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    return [
        {
            "day": names[i],
            "cells": [
                {"n": n, "level": 0 if not n else 1 + round(4 * n / top) if n < top else 5}
                for n in row
            ],
        }
        for i, row in enumerate(grid)
    ]


def _busiest(heat: list[dict]) -> str:
    best = max(
        ((row["day"], h, c["n"]) for row in heat for h, c in enumerate(row["cells"])),
        key=lambda t: t[2],
        default=None,
    )
    if not best or not best[2]:
        return ""
    hour = datetime.time(best[1]).strftime("%-I %p")
    return f"{best[0]}s around {hour}"


def _sparks(today: datetime.date) -> dict[str, list[int]]:
    """Each topic's questions per week for the last 8 weeks."""
    from community.models import AssistantTally

    first = today - datetime.timedelta(days=55)
    out: dict[str, list[int]] = {}
    for r in AssistantTally.objects.filter(dimension="topic", day__gte=first).values(
        "day", "value", "count"
    ):
        week = (r["day"] - first).days // 7
        out.setdefault(r["value"], [0] * 8)[min(week, 7)] += r["count"]
    return out


def _spark_points(weeks: list[int]) -> str:
    top = max([*weeks, 1])
    return " ".join(f"{i * 10},{20 - n / top * 18:.1f}" for i, n in enumerate(weeks))


def _examples(topics: list[str]) -> dict[str, str]:
    """The newest kept question in each topic (already without personal
    details; kept only ``assistant.keep_days`` days)."""
    from community.models import AssistantQuestion
    from community.rules import rule

    keep = int(rule("assistant.keep_days") or 0)
    if keep <= 0:
        return {}
    since = timezone.now() - datetime.timedelta(days=keep)
    out: dict[str, str] = {}
    for q in AssistantQuestion.objects.filter(asked_at__gte=since, topic__in=topics).only(
        "topic", "text"
    ):
        out.setdefault(q.topic, q.text)
    return out


def _models(w: Window) -> list[dict]:
    from core.models import AIUsage

    start = timezone.make_aware(datetime.datetime.combine(w.first, datetime.time.min))
    rows = (
        AIUsage.objects.filter(feature="assistant", at__gte=start)
        .values("model")
        .annotate(
            answers=Count("id", filter=Q(ok=True)),
            failed=Count("id", filter=Q(ok=False)),
            cost=Sum("cost_micros"),
        )
        .order_by("-answers")
    )
    return [
        {
            "model": r["model"] or "Unknown",
            "answers": r["answers"],
            "failed": r["failed"],
            "cost": (r["cost"] or 0) / 1_000_000,
        }
        for r in rows
    ]


def _months(today: datetime.date) -> dict:
    """The helper's AI cost for each of the last six months, against the
    portal's monthly AI limit."""
    from core import ai_usage
    from core.models import AIUsage

    firsts = []
    first = today.replace(day=1)
    for _ in range(6):
        firsts.append(first)
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    firsts.reverse()
    start = timezone.make_aware(datetime.datetime.combine(firsts[0], datetime.time.min))
    spent = dict.fromkeys(firsts, 0)
    # The nightly word learning is part of what the helper costs, though it answers nobody.
    for at, micros in AIUsage.objects.filter(
        feature__in=("assistant", "assistant_words"), at__gte=start
    ).values_list("at", "cost_micros"):
        month = timezone.localtime(at).date().replace(day=1)
        if month in spent:
            spent[month] += micros
    limit = ai_usage.limit_cents() / 100
    top = max([v / 1_000_000 for v in spent.values()] + [limit, 0.01])
    bars = []
    for i, m in enumerate(firsts):
        dollars = spent[m] / 1_000_000
        h = round(95 * dollars / top)
        bars.append(
            {
                "label": m.strftime("%b"),
                "dollars": dollars,
                "x": i * 50 + 8,
                "cx": i * 50 + 25,
                "h": h,
                "y": 110 - h,
                "ty": 110 - h - 3,
            }
        )
    return {
        "bars": bars,
        "limit": limit,
        "limit_y": round(110 - 95 * limit / top, 1) if limit else 0,
    }


def _outcome_strip(outcome: dict[str, int], questions: int) -> list[dict]:
    out, x = [], 0.0
    for k, label in OUTCOMES:
        n = outcome.get(k, 0)
        width = 100 * n / questions if questions else 0
        out.append({"key": k, "label": label, "count": n, "x": f"{x:.2f}", "pct": f"{width:.2f}"})
        x += width
    return out


def insights(user, days: int = 30, today: datetime.date | None = None) -> dict:
    """Everything the Helper insights page shows, for the last ``days`` days."""
    from community.rules import rule
    from core import ai_usage, policy

    w = window(days, today)
    now_totals = _totals(w)
    before = _totals(w.before)
    outcome = now_totals.get("outcome", {})
    questions = sum(outcome.values())
    questions_before = sum(before.get("outcome", {}).values())
    answered = outcome.get("answered", 0) + outcome.get("mine", 0)
    rated = now_totals.get("rated", {})
    helpful, unhelpful = rated.get("helpful", 0), rated.get("unhelpful", 0)
    sent = now_totals.get("sent", {}).get("board", 0)

    topic = now_totals.get("topic", {})
    topic_before = before.get("topic", {})
    gaps = now_totals.get("topic_gap", {})
    unhelpful_by_topic = now_totals.get("topic_unhelpful", {})
    sent_by_topic = now_totals.get("topic_sent", {})
    # Question types, the ones it couldn't answer first (owner 2026-12-20: "It's more
    # important I know what questions didn't get an answer than those that did").
    ranked = sorted(
        topic, key=lambda k: (-gaps.get(k, 0), -topic[k], k == OTHER[0], TOPIC_LABELS.get(k, k))
    )
    top_topic = max([*topic.values(), 1])
    sparks = _sparks(w.last)
    # The kept questions' words are the board's to read (assistant.review, What people
    # asked); a sysadmin who is not on the board sees counts only (D9, release review).
    can_review = policy.can(user, "assistant.review")
    examples = _examples(ranked) if can_review else {}
    topics = [
        {
            "key": k,
            "label": TOPIC_LABELS.get(k, k),
            "count": topic[k],
            "change": topic[k] - topic_before.get(k, 0),
            "answered": _pct(topic[k] - gaps.get(k, 0), topic[k]),
            "not_answered": min(gaps.get(k, 0), topic[k]),
            "answered_width": round(100 * (topic[k] - min(gaps.get(k, 0), topic[k])) / top_topic),
            "gap_width": round(100 * min(gaps.get(k, 0), topic[k]) / top_topic),
            "unhelpful": unhelpful_by_topic.get(k, 0),
            "example": examples.get(k, ""),
            "spark": _spark_points(sparks.get(k, [0] * 8)),
        }
        for k in ranked
    ]

    # Questions it couldn't answer have their own section at the top (``unanswered``).
    look = []
    for k, n in sorted(unhelpful_by_topic.items(), key=lambda kv: -kv[1]):
        if n >= LOOK_AT:
            look.append(
                {"kind": "unhelpful", "count": n, "topic": TOPIC_LABELS.get(k, k), "key": k}
            )
    for k, n in sorted(sent_by_topic.items(), key=lambda kv: -kv[1]):
        if n >= LOOK_AT:
            look.append({"kind": "sent", "count": n, "topic": TOPIC_LABELS.get(k, k), "key": k})

    known = _helpers_known()
    names = dict(known)
    asked_by = now_totals.get("helper", {})
    h_good = now_totals.get("helper_helpful", {})
    h_bad = now_totals.get("helper_unhelpful", {})
    choices = _choices()
    people = (choices or {}).get("by_helper", {})
    keys = [k for k, _ in known] + [k for k in asked_by if k not in names]
    top_people = max([*people.values(), 1])
    helper_rows = sorted(
        (
            {
                "key": k,
                "name": names.get(k, k.replace("_", " ").title()),
                "default": choices is not None and k == choices["default"],
                "people": people.get(k, 0),
                "people_shown": people_shown(people.get(k, 0)),
                # One width for one or two people: an exact bar would tell which.
                "people_width": min(100, round(100 * max(people[k], SMALL - 1) / top_people))
                if people.get(k)
                else 0,
                "questions": asked_by.get(k, 0),
                # One or two people's own number of questions is never shown (#333 BUG-002).
                "questions_shown": "not shown"
                if asked_by.get(k, 0) and people.get(k, 0) < SMALL
                else asked_by.get(k, 0),
                "helpful": None
                if people.get(k, 0) < SMALL
                else _pct(h_good.get(k, 0), h_good.get(k, 0) + h_bad.get(k, 0)),
            }
            for k in keys
        ),
        key=lambda r: (-r["people"], -r["questions"], r["name"]),
    )
    helper_rows = [r for r in helper_rows if r["people"] or r["questions"] or len(keys) == 1]
    hidden = [r for r in helper_rows if r["questions_shown"] == "not shown"]
    shown = [r for r in helper_rows if r["questions"] and r not in hidden]
    if len(hidden) == 1 and shown:
        # The page's total less the others would tell the one number not shown.
        least = min(shown, key=lambda r: r["questions"])
        least.update(questions_shown="not shown", helpful=None)

    chart, bucket = _day_series(w)
    heat = _heat(w)
    month = ai_usage.spent_micros() / 1_000_000
    limit = ai_usage.limit_cents() / 100

    def split(dim: str, pairs) -> list[dict]:
        got = dict(now_totals.get(dim, {}))
        if dim == "audience":
            got["staff"] = sum(got.pop(k, 0) for k in STAFF)
        total = sum(got.values())
        return [
            {"label": label, "count": got.get(k, 0), "pct": _pct(got.get(k, 0), total) or 0}
            for k, label in pairs
            if got.get(k, 0) or k in ("resident", "staff", "phone", "computer")
        ]

    page_pairs = sorted(
        PAGE_LABELS.items(), key=lambda kv: -now_totals.get("page", {}).get(kv[0], 0)
    )
    return {
        "window": w,
        "periods": PERIODS,
        "questions": questions,
        "change": _pct(questions - questions_before, questions_before),
        "answered": answered,
        "answered_pct": _pct(answered, questions),
        "helpful": helpful,
        "unhelpful": unhelpful,
        "unhelpful_pct": _pct(unhelpful, helpful + unhelpful),
        "sent": sent,
        "month_cost": month,
        "limit": limit,
        "chart": chart,
        "bucket": bucket,
        "owners_count": now_totals.get("audience", {}).get("resident", 0),
        "board_count": sum(n for k, n in now_totals.get("audience", {}).items() if k in STAFF),
        "outcomes": _outcome_strip(outcome, questions),
        "helpers": helper_rows,
        "choices": choices,
        "topics": topics,
        "look": look,
        "unanswered": _unanswered(user, outcome, gaps, can_review, w),
        "can_review": can_review,
        "keep_days": int(rule("assistant.keep_days") or 0),
        "heat": heat,
        "busiest": _busiest(heat),
        "who": split("audience", AUDIENCES),
        "devices": split("device", DEVICES),
        "pages": [p for p in split("page", page_pairs) if p["count"]][:6],
        "models": _models(w),
        "months": _months(w.last),
    }


def _unanswered(
    user, outcome: dict[str, int], gaps: dict[str, int], can_review: bool, w: Window
) -> dict:
    """The page's first section (owner 2026-12-20): what the helper couldn't answer. For
    who may read the questions (the board), the kept ones grouped by meaning, most asked
    first, each with the one step that teaches the helper (``groups``); for a sysadmin
    who may not, only the counts by topic (``by_topic``)."""
    from community import community_guide as cg
    from core import features, policy

    guide_on = features.enabled(cg.FEATURE)
    can_answer = guide_on and policy.can(user, cg.EDIT)
    groups = []
    if can_review and guide_on:
        try:
            # The period chosen, as the count above them (stand-in review SIR-002).
            since = timezone.make_aware(datetime.datetime.combine(w.first, datetime.time()))
            groups = cg.gaps(limit=UNANSWERED_SHOWN, since=since)
        except Exception:  # the guide can't be read: the counts still show
            groups = []
    by_topic = [
        {"key": k, "label": TOPIC_LABELS.get(k, k), "count": n}
        for k, n in sorted(gaps.items(), key=lambda kv: (-kv[1], TOPIC_LABELS.get(kv[0], kv[0])))
        if n
    ]
    return {
        "not_found": outcome.get("not_found", 0),
        "failed": outcome.get("failed", 0),
        "total": outcome.get("not_found", 0) + outcome.get("failed", 0),
        "groups": groups,
        "by_topic": by_topic,
        "can_answer": can_answer,
        "guide_on": guide_on,
    }


def card_word() -> tuple[str, str]:
    """System administration's card: the last 30 days' questions."""
    w = window(30)
    n = sum(_totals(w).get("outcome", {}).values())
    return (f"{n} question{'s' if n != 1 else ''} in 30 days", "neutral")
