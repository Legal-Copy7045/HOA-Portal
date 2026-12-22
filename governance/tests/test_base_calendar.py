"""The base operational calendar (0.94.0, owner 2026-12-11): the board's
timing once; the portal proposes a year of required meetings and owner
publications grounded in 68 Pa.C.S. § 5303(b), § 5308, § 5314(a) and
§ 5316(b); nothing is created and no notice is sent until a board member
confirms; running it again adds only what is missing."""

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from governance import opcal
from governance import services as gov
from governance.models import BaseCalendarEntry, Meeting, MeetingKind
from operations.models import ComplianceItem

FIXED_DAY = datetime.date(2026, 10, 5)  # FY2027 (January to December) is the default year
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

FY = 2027


def _rule(key, value, citation=""):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
        "manager": make_member(roles=[Role.MANAGER]),
    }


@pytest.fixture
def configured():
    _rule("opcal.board_meetings", "monthly", "Bylaws §3.6")
    _rule("opcal.annual_meeting_month", "4", "Bylaws §2.2")


def _lines(p):
    return {ln.key: ln for ln in p.lines}


def test_the_plan_proposes_the_required_meetings_and_publications(configured):
    p = opcal.plan(FY)
    lines = _lines(p)
    # Twelve regular board meetings on the second Tuesday at 7 PM.
    board = [k for k in lines if k.startswith("board-")]
    assert len(board) == 12
    assert lines["board-2027-01"].on == datetime.date(2027, 1, 12)
    assert lines["board-2027-01"].starts == datetime.time(19, 0)
    # The budget meeting is the last board meeting at least 30 days before FY2028.
    budget = lines["board-2027-11"]
    assert budget.on == datetime.date(2027, 11, 9)
    assert budget.title == "Board meeting: adopt the FY2028 budget"
    assert "§ 5314(a)" in budget.citation
    assert "budget" not in lines  # no separate meeting
    # Publications around it (owner decision: the proposal 30 days before).
    assert lines["proposed-budget"].on == datetime.date(2027, 10, 10)
    assert lines["proposed-budget"].kind == "publication"
    assert lines["adopted-budget"].on == datetime.date(2027, 11, 19)
    assert "§ 5303(b)" in lines["adopted-budget"].citation
    assert lines["budget-rejection"].on == datetime.date(2027, 12, 9)
    # The annual owners' meeting in April and its § 5308 notice window.
    annual = lines["annual"]
    assert annual.on == datetime.date(2027, 4, 13)
    assert annual.meeting_kind == MeetingKind.ANNUAL
    assert "§ 5308" in annual.citation and "Bylaws §2.2" in annual.citation
    notice = lines["annual-notice"]
    assert notice.on == datetime.date(2027, 4, 3)  # 10 days (statutory minimum)
    assert notice.window_from == datetime.date(2027, 2, 12)  # 60 days
    # The FY2026 financial statements, 180 days after the year (§ 5316(b)).
    assert lines["financial-statements"].on == datetime.date(2027, 6, 29)
    assert all(ln.status == "new" for ln in p.lines)


def test_bylaws_matters_without_a_citation_say_confirm_with_the_documents(configured):
    lines = _lines(opcal.plan(FY))
    assert not lines["board-2027-01"].confirm_with_documents  # recorded with Bylaws §3.6
    # The 30-day defaults have no citation yet.
    assert lines["proposed-budget"].confirm_with_documents
    assert lines["board-2027-11"].confirm_with_documents
    _rule("opcal.proposed_budget_days", "45", "Bylaws §5.1")
    _rule("opcal.budget_meeting_days", "30", "Bylaws §5.1")
    lines = _lines(opcal.plan(FY))
    assert not lines["proposed-budget"].confirm_with_documents
    assert lines["proposed-budget"].on == datetime.date(2027, 9, 25)
    assert not lines["board-2027-11"].confirm_with_documents
    _rule("opcal.proposed_budget_days", "0", "Bylaws §5.1")
    assert "proposed-budget" not in _lines(opcal.plan(FY))


def test_unset_timing_proposes_only_what_the_act_requires_and_says_what_to_set():
    p = opcal.plan(FY)
    lines = _lines(p)
    assert not [k for k in lines if k.startswith("board-")]
    assert "annual" not in lines
    assert len(p.notes) == 2
    # The budget meeting is added on its own: the last Tuesday on or before Dec 2.
    assert lines["budget"].on == datetime.date(2027, 11, 30)
    assert lines["budget"].meeting_kind == MeetingKind.BOARD


def test_the_annual_month_falls_back_to_the_last_annual_meeting(w):
    gov.create_meeting(
        title="Annual meeting",
        kind=MeetingKind.ANNUAL,
        starts_at=timezone.make_aware(datetime.datetime(2026, 5, 12, 19)),
        location="Clubhouse",
        actor=w["board"],
    )
    annual = _lines(opcal.plan(FY))["annual"]
    assert annual.on.month == 5
    assert annual.confirm_with_documents


def test_confirming_creates_meetings_and_deadlines_once_and_sends_nothing(w, configured):
    mail.outbox.clear()
    keys = [ln.key for ln in opcal.plan(FY).open_lines]
    made = opcal.confirm(FY, keys, actor=w["board"], location="Clubhouse")
    # Six deadlines: the 9+3 itemized accounting (G-03, opcal.accounting_days) joined in 0.103.
    # Seven with the November sweep (0.111.0) when the reserves feature is on.
    from core import features

    expected = 7 if features.enabled("reserves") else 6
    assert made == {"meetings": 13, "deadlines": expected, "linked": 0}
    assert Meeting.objects.filter(kind=MeetingKind.BOARD).count() == 12
    annual = Meeting.objects.get(kind=MeetingKind.ANNUAL)
    assert annual.calendar_event is not None  # on the community calendar
    assert timezone.localtime(annual.starts_at) == timezone.make_aware(
        datetime.datetime(2027, 4, 13, 19)
    )
    assert annual.notice_sent_at is None
    item = ComplianceItem.objects.unscoped("test").get(
        title__startswith="Send every owner the adopted"
    )
    assert item.due_on == datetime.date(2027, 11, 19) and item.recurrence == "once"
    assert "§ 5303(b)" in item.citation
    assert BaseCalendarEntry.objects.filter(fiscal_year=FY).count() == 13 + expected
    assert mail.outbox == []  # no notice to owners
    event = AuditEvent.objects.get(action="base_calendar.confirmed")
    assert event.metadata["meetings"] == 13 and event.metadata["fiscal_year"] == FY
    # Again: every line is already added; nothing is made twice.
    again = opcal.plan(FY)
    assert {ln.status for ln in again.lines} == {"added"}
    with pytest.raises(opcal.PlanError):
        opcal.confirm(FY, keys, actor=w["board"], location="Clubhouse")
    assert Meeting.objects.count() == 13


def test_a_meeting_already_on_the_calendar_is_linked_not_duplicated(w, configured):
    existing = gov.create_meeting(
        title="January board meeting",
        kind=MeetingKind.BOARD,
        starts_at=timezone.make_aware(datetime.datetime(2027, 1, 12, 18, 30)),
        location="Library",
        actor=w["board"],
    )
    line = _lines(opcal.plan(FY))["board-2027-01"]
    assert line.status == "exists" and line.existing == existing
    made = opcal.confirm(FY, ["board-2027-01", "board-2027-02"], actor=w["board"], location="Hall")
    assert made == {"meetings": 1, "deadlines": 0, "linked": 1}
    entry = BaseCalendarEntry.objects.get(key="board-2027-01")
    assert entry.matched and entry.meeting == existing
    assert Meeting.objects.filter(starts_at__date=datetime.date(2027, 1, 12)).count() == 1


def test_lines_already_past_are_not_offered(w, configured):
    lines = _lines(opcal.plan(2026))
    assert lines["board-2026-01"].status == "past"
    assert lines["board-2026-11"].status == "new"
    with pytest.raises(opcal.PlanError):
        opcal.confirm(2026, ["board-2026-01"], actor=w["board"], location="Clubhouse")


def test_moved_meetings_keep_the_acts_timing(w, configured):
    late = {"annual": datetime.datetime(2026, 10, 9, 19)}  # 4 days: under § 5308's 10
    with pytest.raises(opcal.PlanError, match="5308"):
        opcal.confirm(2026, ["annual"], actor=w["board"], overrides=late, location="Hall")
    after = {"budget": datetime.datetime(2027, 12, 20, 19)}
    with pytest.raises(opcal.PlanError, match="at least 30 days"):
        opcal.confirm(FY, ["budget"], actor=w["board"], overrides=after, location="Hall")
    moved = {"annual": datetime.datetime(2027, 4, 24, 10)}
    opcal.confirm(
        FY, ["annual", "annual-notice"], actor=w["board"], overrides=moved, location="Hall"
    )
    annual = Meeting.objects.get(kind=MeetingKind.ANNUAL)
    assert timezone.localtime(annual.starts_at).date() == datetime.date(2027, 4, 24)
    notice = ComplianceItem.objects.unscoped("test").get(
        title__startswith="Send every owner the notice"
    )
    assert notice.due_on == datetime.date(2027, 4, 14)  # follows the moved meeting


def test_meetings_need_a_place_or_link(w, configured):
    with pytest.raises(opcal.PlanError, match="place"):
        opcal.confirm(FY, ["annual"], actor=w["board"])
    assert not Meeting.objects.exists()


def test_only_the_board_confirms(w, configured):
    for who in ("manager", "owner"):
        with pytest.raises(PermissionDenied):
            opcal.confirm(FY, ["annual"], actor=w[who], location="Hall")
    assert not BaseCalendarEntry.objects.exists()


def test_the_entries_are_append_only(w, configured):
    opcal.confirm(FY, ["annual"], actor=w["board"], location="Hall")
    entry = BaseCalendarEntry.objects.get()
    entry.title = "Changed"
    with pytest.raises(AppendOnlyError):
        entry.save()
    with pytest.raises(AppendOnlyError):
        entry.delete()


# --- The page ------------------------------------------------------------------------------


def test_the_page_is_for_the_board_and_manager_only(client, w, configured):
    url = reverse("base_calendar")
    client.force_login(w["owner"])
    assert client.get(url).status_code == 404
    assert client.post(url, {"year": FY, "line": ["annual"]}).status_code == 404
    client.force_login(w["manager"])
    page = client.get(url).content.decode()
    assert "A board member reviews and confirms the plan." in page
    assert 'data-testid="confirm-plan"' not in page
    assert client.post(url, {"year": FY, "line": ["annual"], "location": "Hall"}).status_code == 403
    assert not Meeting.objects.exists()


def test_the_board_reviews_and_confirms_on_the_page(client, w, configured):
    client.force_login(w["board"])
    url = reverse("base_calendar")
    page = client.get(f"{url}?year={FY}").content.decode()
    assert "Board meeting: adopt the FY2028 budget" in page
    assert "Send owners the proposed FY2028 budget" in page
    assert "68 Pa.C.S. § 5308" in page
    assert "Confirm with your governing documents" in page
    assert 'data-testid="confirm-plan"' in page
    response = client.post(
        url,
        {
            "year": FY,
            "line": ["annual", "annual-notice"],
            "date_annual": "2027-04-20",
            "time_annual": "18:30",
            "location": "Clubhouse",
        },
    )
    assert response.status_code == 302
    annual = Meeting.objects.get(kind=MeetingKind.ANNUAL)
    assert timezone.localtime(annual.starts_at) == timezone.make_aware(
        datetime.datetime(2027, 4, 20, 18, 30)
    )
    page = client.get(f"{url}?year={FY}").content.decode()
    assert page.count('data-testid="line-added"') == 2
    # A refused line shows the reason and creates nothing.
    response = client.post(url, {"year": FY, "line": ["board-2027-01"]})
    assert response.status_code == 400
    assert "place" in response.content.decode()
    assert Meeting.objects.count() == 1


def test_the_calendar_links_to_the_base_calendar_for_those_who_schedule(client, w):
    client.force_login(w["board"])
    assert 'data-testid="base-calendar-link"' in client.get(reverse("calendar")).content.decode()
    client.force_login(w["owner"])
    assert (
        'data-testid="base-calendar-link"' not in client.get(reverse("calendar")).content.decode()
    )


def test_the_timing_is_on_the_setup_wizards_calendar_step(client, w):
    from community import setup

    keys = {s.key for s in setup.rules_for("governance_calendar")}
    assert {
        "opcal.board_meetings",
        "opcal.annual_meeting_month",
        "opcal.budget_meeting_days",
        "opcal.proposed_budget_days",
        "opcal.adopted_budget_days",
        "opcal.meeting_week",
        "opcal.meeting_weekday",
        "opcal.meeting_time",
    } <= keys
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["governance_calendar"])).content.decode()
    assert reverse("base_calendar") in page
    assert "How often the board meets" in page


def test_the_budget_meeting_stays_before_the_deadline_when_moved(w, configured):
    """0.94.0 review BUG-001: the regular meeting that adopts the budget is held
    to the deadline, and moving it never hands the budget to another meeting."""
    late = {"board-2027-11": datetime.datetime(2027, 12, 14, 19)}
    with pytest.raises(opcal.PlanError, match="at least 30 days"):
        opcal.confirm(FY, ["board-2027-11"], actor=w["board"], overrides=late, location="Hall")
    earlier = {"board-2027-11": datetime.datetime(2027, 11, 2, 19)}
    p = opcal.plan(FY, overrides=earlier)
    lines = _lines(p)
    assert p.budget_key == "board-2027-11"
    assert lines["board-2027-11"].title == "Board meeting: adopt the FY2028 budget"
    assert lines["adopted-budget"].on == datetime.date(2027, 11, 12)


def test_moved_meetings_stay_in_the_year_and_take_local_times(w, configured):
    """0.94.0 review EXP-001: a moved meeting stays inside the fiscal year
    planned, two can't share a day, and a time zone offset is refused."""
    far = {"board-2027-03": datetime.datetime(2031, 3, 9, 19)}
    with pytest.raises(opcal.PlanError, match="inside the fiscal year"):
        opcal.confirm(FY, ["board-2027-03"], actor=w["board"], overrides=far, location="Hall")
    same = {
        "board-2027-03": datetime.datetime(2027, 3, 16, 19),
        "board-2027-04": datetime.datetime(2027, 3, 16, 19),
    }
    with pytest.raises(opcal.PlanError, match="same day"):
        opcal.confirm(FY, list(same), actor=w["board"], overrides=same, location="Hall")
    offset = datetime.timezone(datetime.timedelta(hours=5))
    zoned = {"board-2027-03": datetime.datetime(2027, 3, 16, 19, tzinfo=offset)}
    with pytest.raises(opcal.PlanError, match="time zone"):
        opcal.confirm(FY, ["board-2027-03"], actor=w["board"], overrides=zoned, location="Hall")


def test_publications_follow_an_annual_meeting_already_scheduled(w, configured):
    """0.94.0 review BUG-002: the notice follows the annual meeting that is
    actually scheduled, not the rule's month."""
    gov.create_meeting(
        title="Annual meeting",
        kind=MeetingKind.ANNUAL,
        starts_at=timezone.make_aware(datetime.datetime(2027, 3, 9, 19)),
        location="Hall",
        actor=w["board"],
    )
    lines = _lines(opcal.plan(FY))
    assert lines["annual"].on == datetime.date(2027, 3, 9)
    assert lines["annual"].status == "exists"
    assert lines["annual-notice"].on == datetime.date(2027, 2, 27)


def test_the_notice_window_is_held_to_sixty_days(w, configured):
    """0.94.0 review BUG-003: § 5308(a) allows 10 to 60 days' notice."""
    _rule("meeting.owner_notice_days", "75", "Bylaws (test)")
    lines = _lines(opcal.plan(FY))
    notice = lines["annual-notice"]
    assert notice.on == lines["annual"].on - datetime.timedelta(days=60)
    assert notice.window_from <= notice.on


def test_a_required_meeting_whose_day_has_passed_is_offered_on_a_later_day(w, configured):
    """0.94.0 review BUG-004 (catch-up #301): a board starting mid-year can still put the annual
    and budget meetings on the calendar from here, on the first meeting day that still gives
    owners their notice; past the latest day it stays past and says why."""
    notice = opcal.notice_days()
    lines = _lines(opcal.plan(2026))  # today is 2026-10-05; the April annual meeting has passed
    annual = lines["annual"]
    first = FIXED_DAY + datetime.timedelta(days=notice)
    assert annual.status == "new" and annual.selectable
    assert (
        annual.on >= first
        and annual.on.weekday() == 1
        and annual.on - first < datetime.timedelta(7)
    )
    assert "has passed" in annual.note and f"{notice} days' notice" in annual.note
    assert lines["annual-notice"].on == annual.on - datetime.timedelta(days=notice)
    assert annual.title == "Annual owners' meeting 2026"
    # The budget host (November's meeting) passed too: moved while it can still be before
    # the deadline (Dec 2, 30 days before FY2027), with the publications after it.
    late = datetime.date(2026, 11, 20)
    p = opcal.plan(2026, today=late)
    budget = _lines(p)[p.budget_key]
    assert budget.status == "new" and budget.on == datetime.date(2026, 12, 1)
    assert _lines(p)["adopted-budget"].on > budget.on
    made = opcal.confirm(2026, [p.budget_key], actor=w["board"], location="Hall", today=late)
    assert made["meetings"] == 1
    assert _lines(opcal.plan(2026, today=late))[p.budget_key].status == "added"


def test_a_budget_meeting_too_late_for_its_notice_stays_past_saying_why(configured):
    p = opcal.plan(2026, today=datetime.date(2026, 11, 25))
    budget = _lines(p)[p.budget_key]
    assert budget.status == "past" and not budget.selectable
    assert "can no longer be held" in budget.note and "Meetings page" in budget.note


def test_a_confirmed_budget_meeting_stays_the_host_when_the_rules_change(w, configured):
    """0.94.0 review BUG-005 (catch-up #302): changing the budget-days rule or the cadence
    after confirming never offers a second budget meeting."""
    title = "Board meeting: adopt the FY2028 budget"
    p = opcal.plan(FY)
    assert p.budget_key == "board-2027-11"
    opcal.confirm(FY, ["board-2027-11"], actor=w["board"], location="Hall")
    _rule("opcal.budget_meeting_days", "60", "Bylaws §5.1")  # would make October the host
    p = opcal.plan(FY)
    assert p.budget_key == "board-2027-11"
    assert [ln.key for ln in p.lines if ln.title == title] == ["board-2027-11"]
    assert _lines(p)["board-2027-10"].title.startswith("Board meeting (")
    _rule("opcal.board_meetings", "quarterly", "Bylaws §3.6")  # November is no longer one
    p = opcal.plan(FY)
    lines = _lines(p)
    assert p.budget_key == "board-2027-11" and lines["board-2027-11"].status == "added"
    assert [ln.key for ln in p.lines if ln.title == title] == ["board-2027-11"]
    assert "budget" not in lines


def test_a_confirmed_budget_line_of_its_own_stays_when_a_cadence_is_set(w):
    p = opcal.plan(FY)  # no cadence: the budget meeting is a line of its own
    assert p.budget_key == "budget"
    opcal.confirm(FY, ["budget"], actor=w["board"], location="Hall")
    _rule("opcal.board_meetings", "monthly", "Bylaws §3.6")
    p = opcal.plan(FY)
    lines = _lines(p)
    assert p.budget_key == "budget" and lines["budget"].status == "added"
    assert lines["board-2027-11"].title.startswith("Board meeting (")


def test_a_budget_meeting_held_on_its_day_is_not_offered_again(w, configured):
    """Review SIR-011: a budget meeting made on the Meetings page on its proposed day stays
    that meeting once the day has passed, never a second one."""
    late = datetime.date(2026, 11, 20)
    host = _lines(opcal.plan(2026))["board-2026-11"]
    gov.create_meeting(
        title="Budget meeting",
        kind=MeetingKind.BOARD,
        starts_at=timezone.make_aware(datetime.datetime.combine(host.on, datetime.time(19))),
        location="Hall",
        actor=w["board"],
    )
    line = _lines(opcal.plan(2026, today=late))["board-2026-11"]
    assert line.on == host.on and "has passed" not in line.note


def test_a_kept_budget_meeting_after_a_new_deadline_says_to_move_it(w, configured):
    opcal.confirm(FY, ["board-2027-11"], actor=w["board"], location="Hall")
    _rule("opcal.budget_meeting_days", "60", "Bylaws §5.1")
    line = _lines(opcal.plan(FY))["board-2027-11"]
    assert "now later than the 60 days" in line.note and "Meetings page" in line.note


def test_a_confirmed_standalone_budget_line_keeps_its_day_and_start_time(w):
    """Catch-up #325 (CodeRabbit on 0.145): the confirmed "budget" line of its own keeps
    its confirmed day (with the deadline warning) when a cadence and a longer budget-days
    rule are set, and a kept line shows its meeting's own start time."""
    from governance.models import BaseCalendarEntry, Meeting

    p = opcal.plan(FY)
    assert p.budget_key == "budget"
    opcal.confirm(FY, ["budget"], actor=w["board"], location="Hall")
    entry = BaseCalendarEntry.objects.get(fiscal_year=FY, key="budget")
    confirmed_on = entry.due_on
    start = timezone.make_aware(datetime.datetime.combine(confirmed_on, datetime.time(18, 30)))
    Meeting.objects.filter(pk=entry.meeting_id).update(starts_at=start)
    _rule("opcal.board_meetings", "monthly", "Bylaws §3.6")
    _rule("opcal.budget_meeting_days", "60", "Bylaws §5.1")
    line = _lines(opcal.plan(FY))["budget"]
    assert line.on == confirmed_on and line.status == "added"
    assert line.starts == datetime.time(18, 30)
    assert "now later than the 60 days" in line.note


def test_a_kept_budget_meeting_moved_on_the_meetings_page_shows_its_new_day(w):
    """Stand-in SIR-516: the kept line follows the meeting's real day and time, and its
    "move the meeting" warning clears once it is moved before the deadline."""
    from governance.models import BaseCalendarEntry, Meeting

    opcal.confirm(FY, ["budget"], actor=w["board"], location="Hall")
    entry = BaseCalendarEntry.objects.get(fiscal_year=FY, key="budget")
    _rule("opcal.board_meetings", "monthly", "Bylaws §3.6")
    _rule("opcal.budget_meeting_days", "60", "Bylaws §5.1")
    assert "now later than the 60 days" in _lines(opcal.plan(FY))["budget"].note
    earlier = entry.due_on - datetime.timedelta(days=45)
    start = timezone.make_aware(datetime.datetime.combine(earlier, datetime.time(18, 30)))
    Meeting.objects.filter(pk=entry.meeting_id).update(starts_at=start)
    line = _lines(opcal.plan(FY))["budget"]
    assert line.on == earlier and line.starts == datetime.time(18, 30)
    assert "now later than" not in line.note


def test_a_regular_budget_line_moved_on_the_meetings_page_shows_its_new_day(w, configured):
    """Stand-in SIR-505: still a line of the cadence, shown on its meeting's real day."""
    from governance.models import BaseCalendarEntry, Meeting

    key = opcal.plan(FY).budget_key
    opcal.confirm(FY, [key], actor=w["board"], location="Hall")
    entry = BaseCalendarEntry.objects.get(fiscal_year=FY, key=key)
    earlier = entry.due_on - datetime.timedelta(days=3)
    start = timezone.make_aware(datetime.datetime.combine(earlier, datetime.time(18, 15)))
    Meeting.objects.filter(pk=entry.meeting_id).update(starts_at=start)
    p = opcal.plan(FY)
    line = _lines(p)[key]
    assert p.budget_key == key
    assert line.on == earlier and line.starts == datetime.time(18, 15)
