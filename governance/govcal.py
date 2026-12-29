"""The governance calendar (D124): recurring governance topics put on the
board agenda ahead of their due dates.

A registry of topics (``TOPICS``): each names its due dates (from the
governing rules, the fiscal year and the portal's own records: budgets,
meetings, board terms, elections, the reserve plan, renewals, tax
deadlines) and the page it is about. How far ahead is the governing rule
``govcal.<key>_days`` (community/rules.py ``GOVCAL_TOPICS``; 0 switches a
topic off; the setup wizard lists them). ``sync`` adds each topic's cycle
once (``GovernanceTopicCycle``), to the last board meeting scheduled before
the due date or else the agenda inbox, as an item that needs no decision
(the board adds a motion when one is needed).
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import GOVCAL_TOPICS, rule
from core.scoping import system_access


@dataclass(frozen=True)
class Due:
    cycle: int  # unique per topic: a fiscal year, a year, a record and year
    due_on: datetime.date
    title: str
    url: str = ""


@dataclass(frozen=True)
class GovTopic:
    key: str
    kind: str  # agenda kind (community.rules.BOARD_ITEM_KINDS)
    citation: str
    due: Callable[[datetime.date], list[Due]]


TOPICS: dict[str, GovTopic] = {}


def register(topic: GovTopic) -> GovTopic:
    TOPICS[topic.key] = topic
    return topic


def _fy_bounds(fy: int):
    from ledger.books import periods

    return periods.year_bounds(fy)


def _next_fy(today) -> int:
    from ledger.books import periods

    return periods.fiscal_year_of(today) + 1


def _url(name, *args) -> str:
    try:
        return reverse(name, args=args)
    except Exception:  # an optional page not installed
        return ""


def _budget_preparation(today):
    fy = _next_fy(today)
    start, _end = _fy_bounds(fy)
    return [
        Due(fy, start - datetime.timedelta(days=60), f"Prepare the FY{fy} budget", _url("budgets"))
    ]


def _budget_adoption(today):
    fy = _next_fy(today)
    start, _end = _fy_bounds(fy)
    return [
        Due(
            fy,
            start - datetime.timedelta(days=30),
            f"Adopt the FY{fy} budget and send owners the notice",
            _url("budgets"),
        )
    ]


def _annual_meeting(today):
    from governance.models import Meeting, MeetingKind, MeetingStatus

    last = (
        Meeting.objects.filter(kind=MeetingKind.ANNUAL)
        .exclude(status=MeetingStatus.CANCELLED)
        .order_by("-starts_at")
        .first()
    )
    if last is not None and timezone.localtime(last.starts_at).date() >= today:
        return []  # already scheduled
    if last is not None:
        held = timezone.localtime(last.starts_at).date()
        due = (
            held.replace(year=held.year + 1)
            if not (held.month == 2 and held.day == 29)
            else (held.replace(year=held.year + 1, day=28))
        )
    else:
        due = datetime.date(today.year, 12, 31)
    return [
        Due(
            due.year,
            due,
            "Schedule the annual owners' meeting and send its notice",
            _url("calendar"),
        )
    ]


def _board_terms(today):
    from community.models import BoardSeat

    with system_access("governance calendar: board terms"):
        ends = sorted(
            BoardSeat.objects.active(today)
            .filter(term_end__isnull=False, term_end__gte=today)
            .values_list("term_end", flat=True)
        )
    if not ends:
        return []
    return [Due(ends[0].year, ends[0], "Board terms end: plan the election", _url("voting"))]


def _officer_appointments(today):
    from governance.models import Election, ElectionState

    out = []
    for e in Election.objects.filter(
        state=ElectionState.CERTIFIED,
        certified_at__gte=timezone.now() - datetime.timedelta(days=90),
    ):
        due = timezone.localtime(e.certified_at).date() + datetime.timedelta(days=30)
        out.append(
            Due(
                e.pk,
                due,
                "Appoint the officers after the election. Each new officer's page lists what to "
                "change outside the portal",
                _url("people"),
            )
        )
    return out


def _reserve_review(today):
    from core import features

    if not features.enabled("reserves"):
        return []
    from ledger import reserve_plan

    latest = reserve_plan.latest_snapshot()
    due = (
        latest.adopted_on.replace(year=latest.adopted_on.year + 1)
        if latest and not (latest.adopted_on.month == 2 and latest.adopted_on.day == 29)
        else (latest.adopted_on + datetime.timedelta(days=365) if latest else today)
    )
    return [
        Due(due.year, due, "Review the reserve plan and the reserve target", _url("reserve_plan"))
    ]


def _year_end_reserve(today):
    """The November sweep (0.109.0, D-NOVEMBER): in the sweep month the board
    decides the sweep to reserve and the owner credit, and sets the coming
    year's reserve target and operating minimum, on the Reserve page."""
    from core import features
    from ledger import year_end

    if not features.enabled("reserves"):
        return []
    fy = year_end.current_year(today)
    when = year_end.sweep_date(fy)
    return [
        Due(
            fy,
            when + datetime.timedelta(days=29),
            f"November sweep for FY{fy}: the sweep to reserve, the owner credit and the coming "
            "year's reserve target and operating minimum (board resolutions)",
            (_url("reserve_plan") + "#year-end") if _url("reserve_plan") else "",
        )
    ]


def _renewals(kind):
    def due(today):
        from documents import renewals

        out = []
        for r in renewals.tracked(today):
            if r.kind != kind or r.decision is not None:
                continue
            out.append(
                Due(r.obj.pk * 10000 + r.deadline.year, r.deadline, f"Renewal: {r.title}", r.url)
            )
        return out

    return due


def _financial_review(today):
    from ledger.books import periods

    fy = periods.fiscal_year_of(today) - 1
    _start, end = _fy_bounds(fy)
    return [
        Due(
            fy,
            end + datetime.timedelta(days=120),
            f"FY{fy} financial review or audit",
            _url("reports"),
        )
    ]


def _tax_return(today):
    from ledger.books import periods, tax

    fy = periods.fiscal_year_of(today) - 1
    return [
        Due(
            fy,
            tax.filing_due(fy),
            f"File the FY{fy} federal tax return ({tax.chosen_form()})",
            _url("tax_worksheet"),
        )
    ]


def _investment_maturities(today):
    """Each held CD or Treasury maturing (0.54.0, ledger/investments.py): the
    board decides to redeem or roll it over."""
    from ledger import investments

    return [Due(c, d, t, u) for c, d, t, u in investments.govcal_due(today)]


def _yearly(month, day, title, url_name=""):
    def due(today):
        when = datetime.date(today.year, month, day)
        if when < today:
            when = datetime.date(today.year + 1, month, day)
        return [Due(when.year, when, title, _url(url_name) if url_name else "")]

    return due


for _key, _kind, _citation, _due in (
    (
        "budget_preparation",
        "budget",
        "68 Pa.C.S. § 5302(a)(2); Bylaws (budget)",
        _budget_preparation,
    ),
    (
        "budget_adoption",
        "budget",
        "68 Pa.C.S. § 5302(a)(2), § 5308; Bylaws (budget)",
        _budget_adoption,
    ),
    ("annual_meeting", "other", "68 Pa.C.S. § 5308; Bylaws (annual meeting)", _annual_meeting),
    ("board_terms", "other", "Bylaws (board terms and elections)", _board_terms),
    (
        "officer_appointments",
        "other",
        "15 Pa.C.S. § 5732; Bylaws (officers)",
        _officer_appointments,
    ),
    ("reserve_review", "reserve_plan", "Board reserve policy; 68 Pa.C.S. § 5407", _reserve_review),
    (
        "year_end_reserve",
        "reserve_plan",
        "Board reserve policy; 68 Pa.C.S. § 5302(a)",
        _year_end_reserve,
    ),
    (
        "insurance_renewals",
        "other",
        "68 Pa.C.S. § 5312; Declaration (insurance)",
        _renewals("policy"),
    ),
    ("contract_renewals", "contract", "The contract's own terms", _renewals("contract")),
    ("financial_review", "other", "68 Pa.C.S. § 5316; Bylaws (annual review)", _financial_review),
    ("tax_return", "other", "IRC § 528, § 6072(a)", _tax_return),
    (
        "investment_maturities",
        "other",
        "Board investment policy; 68 Pa.C.S. § 5302(a)",
        _investment_maturities,
    ),
    (
        # The IRS says the code can take 45 days: on the agenda in November,
        # in time for January 31 (D-1099-PA).
        "iris_access",
        "other",
        "IRS Publication 5718 (IRIS)",
        _yearly(
            12,
            1,
            "Check that the association has its IRS online filing (IRIS) access code, or apply now",
            "tax_worksheet",
        ),
    ),
    (
        "tax_1099",
        "other",
        "IRC § 6041, § 6071(c); PA Personal Income Tax Bulletin 2023-01",
        _yearly(1, 31, "Send Forms 1099 to vendors, the IRS and Pennsylvania", "tax_worksheet"),
    ),
    (
        "pa_annual_report",
        "other",
        "15 Pa.C.S. § 146",
        _yearly(6, 30, "File the PA Department of State annual report"),
    ),
    (
        "conflict_of_interest",
        "other",
        "Board conflict-of-interest policy",
        _yearly(1, 31, "Board conflict-of-interest acknowledgments"),
    ),
    (
        "records_retention",
        "other",
        "68 Pa.C.S. § 5316; Board records retention policy",
        _yearly(12, 31, "Review records past their retention period"),
    ),
    (
        # Before next year's budget and bills: a sale without a resale certificate reaches
        # the board only when the seller or the buyer says so.
        "county_sales",
        "other",
        "Board practice; 68 Pa.C.S. § 5407(a) (a seller asks for a resale certificate)",
        _yearly(
            10,
            31,
            "Compare the owners on record with the county's deed records, for sales nobody "
            "reported",
            "people",
        ),
    ),
):
    register(GovTopic(_key, _kind, _citation, _due))

if set(TOPICS) != {k for k, _label, _days in GOVCAL_TOPICS}:
    raise RuntimeError("governance calendar topics and their rules differ")


def lead_days(key: str) -> int:
    value = rule(f"govcal.{key}_days")
    return int(value or 0)


def _meeting_before(due_on):
    from governance.models import Meeting, MeetingKind, MeetingStatus

    return (
        Meeting.objects.filter(
            kind=MeetingKind.BOARD,
            status=MeetingStatus.SCHEDULED,
            starts_at__gt=timezone.now(),
            starts_at__date__lte=due_on,
        )
        .order_by("-starts_at")
        .first()
    )


def sync(today: datetime.date | None = None) -> int:
    """Add each topic's due cycles that are within their lead time, once."""
    from governance import agenda
    from governance.models import AgendaItem, GovernanceTopicCycle

    today = today or timezone.localdate()
    added = 0
    for topic in TOPICS.values():
        days = lead_days(topic.key)
        if days <= 0:
            continue
        for due in topic.due(today):
            if due.due_on < today or (due.due_on - today).days > days:
                continue
            if GovernanceTopicCycle.objects.filter(topic=topic.key, cycle=due.cycle).exists():
                continue
            meeting = _meeting_before(due.due_on)
            try:
                with transaction.atomic():
                    item = AgendaItem.objects.create(
                        kind=topic.kind,
                        title=due.title[:200],
                        description=f"Due by {due.due_on:%B} {due.due_on.day}, {due.due_on.year} "
                        f"({topic.citation}).",
                        source_key=f"govcal:{topic.key}",
                        source_id=due.cycle,
                        needs_decision=False,
                        due_on=due.due_on,
                        link_url=due.url[:300],
                        meeting=meeting,
                        position=agenda._next_position(meeting),
                    )
                    GovernanceTopicCycle.objects.create(
                        topic=topic.key, cycle=due.cycle, due_on=due.due_on, item=item
                    )
                    record_event(
                        "agenda.item_added",
                        target=item,
                        metadata={
                            "item_id": item.pk,
                            "private": False,
                            "source": True,
                            "at_meeting": False,
                        },
                    )
            except IntegrityError:
                continue  # another sync added this cycle at the same moment
            if topic.key == "conflict_of_interest":
                _open_coi_envelope(item, due)
            added += 1
    return added


def _open_coi_envelope(item, due: Due) -> None:
    """The conflict-of-interest topic opens an e-signature envelope to every
    serving board member (0.48.0, D121): the item then links it. Without a
    conflict-of-interest document on the standing list, the item says how."""
    from documents import esign
    from governance.models import AgendaItem

    envelope = esign.send_conflict_of_interest(year=due.due_on.year, due_on=due.due_on)
    if envelope is not None:
        missing = esign.coi_not_sent()
        if missing:
            note = (
                " Sent to the board members with a portal login to sign electronically. "
                f"Not sent to: {', '.join(f'{name} (no login)' for name in missing)}."
            )
        else:
            note = " Sent to every board member to sign electronically."
        link = reverse("signature_detail", args=[envelope.pk])
    else:
        note = (
            " No conflict-of-interest policy is on the standing acknowledgments list "
            "(E-signatures): add it there to send it for signature."
        )
        link = reverse("signature_standing")
    AgendaItem.objects.unscoped("governance calendar: conflict of interest").filter(
        pk=item.pk
    ).update(description=(item.description + note)[:2000], link_url=link[:300])
