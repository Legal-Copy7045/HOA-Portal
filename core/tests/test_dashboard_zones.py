"""D133: the helpful dashboard (This week, Since you were last here, Coming
up, More), as the guided work hub of 0.57.0 (D162) draws it; the hub itself
is core/tests/test_dashboard_hub.py."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import dashboard, my_items
from core import dashboard_zones as zones
from core.my_items import Item
from core.scoping import system_access

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2027, 3, 10)


def day(n):
    return TODAY + datetime.timedelta(days=n)


@pytest.fixture
def w():
    return {
        "board": make_member(board=True, lots=[LotFactory(street_address="1 Zone Way")]),
        "owner": make_member(lots=[LotFactory(street_address="2 Zone Way")]),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _items(monkeypatch, items):
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    return items


def _page(client, user, mode=None):
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    r = client.get(reverse("home"))
    assert r.status_code == 200
    return r.content.decode()


# --- This week --------------------------------------------------------------------------


def test_this_week_orders_overdue_then_due_soon_then_blocking_then_value(w):
    items = [
        Item("Setup", "Quiet setup", "x", "/s/"),
        Item("Owner requests", "Owner waits", "x", "/r/"),
        Item("Tasks", "Due in 5 days", "x", "/t5/", due=day(5)),
        Item("Tasks", "Due in 2 days", "x", "/t2/", due=day(2)),
        Item("Invoices", "Late 1 day", "x", "/i1/", due=day(-1)),
        Item("Invoices", "Late 6 days", "x", "/i6/", due=day(-6)),
        Item("Tasks", "Due in 20 days", "x", "/t20/", due=day(20)),
        Item("Voting", "Home ballot", "x", "/v/", side="home"),
    ]
    week = zones.this_week(w["board"], items, today=TODAY)
    assert [r.item.title for r in week.rows] == [
        "Late 6 days",
        "Late 1 day",
        "Due in 2 days",
        "Due in 5 days",
        "Owner waits",
    ]
    assert week.total == 7  # the home ballot is the other zone's
    assert [r.tone for r in week.rows][:3] == ["danger", "danger", "warning"]
    assert [r.rank for r in week.rows] == [0, 0, 1, 1, 2]
    assert week.rows[0].when.startswith("Overdue") and week.rows[2].when == "Due Mar 12"
    assert all(r.why for r in week.rows)


def test_each_row_says_why_it_matters_and_blocking_beats_value(w):
    items = [
        Item("Resolutions and policies", "A", "detail A", "/a/"),
        Item("Owner requests", "B", "detail B", "/b/"),
    ]
    rows = zones.this_week(w["board"], items, today=TODAY).rows
    assert [r.item.title for r in rows] == ["B", "A"]
    assert rows[0].why == zones.WHY["Owner requests"]
    unknown = zones.this_week(w["board"], [Item("Tasks", "T", "own detail", "/t/")], today=TODAY)
    assert unknown.rows[0].why == zones.WHY.get("Tasks") or "own detail"


def test_only_the_top_five_are_listed_and_the_total_is_kept(w):
    items = [Item("Invoices", f"Inv {n}", "x", f"/i/{n}/") for n in range(9)]
    week = zones.this_week(w["board"], items, today=TODAY)
    assert len(week.rows) == zones.WEEK_LIMIT == 5 and week.total == 9


def test_estimates_come_from_simple_per_kind_numbers():
    assert zones.minutes_text(1) == "about 5 minutes"
    assert zones.minutes_text(10) == "about 10 minutes"
    assert zones.minutes_text(11) == "about 15 minutes"
    assert zones.minutes_text(60) == "about 1 hour"
    assert zones.minutes_text(95) == "about 1 hour 35 minutes"
    assert zones.estimate(Item("Architectural review", "x", "x", "/")) == 15
    assert zones.estimate(Item("Nowhere", "x", "x", "/")) == zones.DEFAULT_MINUTES
    assert zones.estimate(Item("Invoices", "x", "x", "/", decision=("invoice", 1))) == 2


def test_week_total_is_the_sum_of_the_listed_rows(w):
    items = [
        Item("Owner requests", "R", "x", "/r/"),  # 8
        Item("Invoices", "I", "x", "/i/"),  # 4
    ]
    week = zones.this_week(w["board"], items, today=TODAY)
    assert week.minutes == 12 and week.minutes_text == "about 15 minutes"


def test_start_opens_decisions_waiting_for_the_decidable_first_item(w, monkeypatch):
    from core import batch_decisions

    first = Item("Invoices", "Approve", "x", "/i/1/", due=day(-1), decision=("invoice", 1))
    other = Item("Owner requests", "Reply", "x", "/r/")
    monkeypatch.setattr(batch_decisions, "waiting", lambda user, items=None: [object()])
    week = zones.this_week(w["board"], [other, first], today=TODAY)
    assert week.start_batch and week.start_url == reverse("decisions")
    # First item not decidable: it opens that item.
    undec = Item("Owner requests", "Reply", "x", "/r/", due=day(-3))
    week = zones.this_week(w["board"], [first, undec], today=TODAY)
    assert not week.start_batch and week.start_url == "/r/"


def test_board_dashboard_page_has_next_steps_first_and_more_collapsed(client, w, monkeypatch):
    # 0.57.0 (D162): the guided hub's Your next steps replaces This week's list.
    _items(
        monkeypatch,
        [
            Item("Invoices", "Pay the roofer", "x", "/i/1/", due=timezone.localdate()),
            Item("Owner requests", "Reply to Sam", "x", "/r/1/"),
        ],
    )
    html = _page(client, w["board"], mode="board")
    assert html.index('data-testid="next-steps"') < html.index('data-testid="more-board"')
    steps = html.split('data-testid="next-steps"')[1].split("</section>")[0]
    assert "Pay the roofer" in steps and "Reply to Sam" in steps
    assert "Due today" in steps and ">Approve</a>" in steps and ">Reply</a>" in steps
    # The existing panels are under "More", closed.
    more_tag = html.split('data-testid="more-board"')[0].rsplit("<details", 1)[1]
    assert " open" not in more_tag
    assert 'id="finance-glance"' in html.split('data-testid="more-board"')[1]


def test_empty_hub_says_so_and_what_is_coming(client, w, monkeypatch):
    _items(monkeypatch, [])
    html = _page(client, w["board"], mode="board")
    assert "You're all caught up" in html
    assert 'data-testid="next-step"' not in html
    assert "Nothing is scheduled in the next 30 days." in html


# --- Since you were last here ---------------------------------------------------------


def test_the_first_visit_has_nothing_to_compare_with_and_a_gap_starts_a_new_visit(w):
    user = w["board"]
    t0 = timezone.now()
    assert zones.touch_visit(user, t0) is None
    assert zones.touch_visit(user, t0 + datetime.timedelta(minutes=10)) is None  # same visit
    anchor = zones.touch_visit(user, t0 + datetime.timedelta(hours=5))
    assert anchor == t0 + datetime.timedelta(minutes=10)  # the previous visit's last load
    again = zones.touch_visit(user, t0 + datetime.timedelta(hours=5, minutes=5))
    assert again == anchor  # still the new visit
    from core.models import DashboardVisit

    assert DashboardVisit.objects.filter(user=user).count() == 1


def test_since_lines_count_what_changed_for_those_who_may_see_it(w):
    from ledger import services as ledger
    from operations import services as ops

    lot = (
        w["owner"].person.ownership_set.first().lot
        if hasattr(w["owner"].person, "ownership_set")
        else None
    )
    before = timezone.now() - datetime.timedelta(hours=2)
    from community.models import Lot

    with system_access("test"):
        lot = Lot.objects.get(street_address="2 Zone Way")
    ops.submit_request(
        lot=lot, request_type="general", subject="Q", description="?", actor=w["owner"]
    )
    from core.policy import SYSTEM

    ledger.record_payment(
        lot=lot, amount_cents=15000, received_on=timezone.localdate(), actor=SYSTEM
    )
    ledger.record_payment(
        lot=lot, amount_cents=5000, received_on=timezone.localdate(), actor=SYSTEM
    )
    texts = [line["text"] for line in zones.since_lines(w["manager"], before)]
    assert "2 payments received, $200.00 in all" in texts
    assert "1 new owner request" in texts
    # An owner may not see the association's payments or requests queue.
    assert zones.since_lines(w["owner"], before) == []
    # Nothing since a later time; nothing without an anchor.
    assert zones.since_lines(w["manager"], timezone.now() + datetime.timedelta(hours=1)) == []
    assert zones.since_lines(w["manager"], None) == []


def test_since_panel_says_so_when_nothing_changed(client, w, monkeypatch):
    # Plain-language dashboards (owner, 2026-12-02): New since is one of the
    # three tiles, so its part is always drawn and says when nothing is new.
    _items(monkeypatch, [])
    html = _page(client, w["board"], mode="board")
    assert (
        'data-testid="since-empty"' in html
        and "<li>" not in html.split('data-testid="since-last-visit"')[1].split("</section>")[0]
    )


def test_since_panel_shows_changes_on_a_later_visit(client, w, monkeypatch):
    from core.models import DashboardVisit
    from operations import services as ops

    _items(monkeypatch, [])
    _page(client, w["manager"], mode="board")  # first visit
    DashboardVisit.objects.filter(user=w["manager"]).update(
        seen_at=timezone.now() - datetime.timedelta(hours=3)
    )
    from community.models import Lot

    with system_access("test"):
        lot = Lot.objects.get(street_address="2 Zone Way")
    ops.submit_request(
        lot=lot, request_type="general", subject="Q", description="?", actor=w["owner"]
    )
    DashboardVisit.objects.filter(user=w["manager"]).update(
        seen_at=timezone.now() - datetime.timedelta(hours=3),
        anchor=timezone.now() - datetime.timedelta(hours=4),
    )
    html = _page(client, w["manager"])
    assert 'data-testid="since-last-visit"' in html and "1 new owner request" in html


# --- Coming up ---------------------------------------------------------------------------


def test_coming_up_lists_the_next_30_days_soonest_first(w, monkeypatch):
    items = [
        Item("Recurring deadlines", "File the annual report", "x", "/d/1/", due=day(20)),
        Item("Recurring deadlines", "Too far", "x", "/d/2/", due=day(45)),
        Item("Recurring deadlines", "Past", "x", "/d/3/", due=day(-2)),
        Item("Tasks", "Renew insurance", "x", "/d/4/", due=day(3)),
        Item("My home", "Home thing", "x", "/h/", due=day(1), side="home"),
    ]
    rows = zones.coming_up(w["board"], items, today=TODAY)
    assert [r["title"] for r in rows] == ["Renew insurance", "File the annual report"]
    assert rows[0]["when"] == "Mar 13"


def test_coming_up_includes_meetings_from_the_calendar(w):
    from governance.models import Meeting

    with system_access("test"):
        Meeting.objects.create(
            title="Board meeting",
            kind="board",
            starts_at=timezone.now() + datetime.timedelta(days=4),
            location="Clubhouse",
            created_by=w["board"],
        )
    rows = zones.coming_up(w["board"], [])
    assert [r["title"] for r in rows] == ["Board meeting"] and rows[0]["kind"] == "Meeting"


# --- Money in one line -----------------------------------------------------------------


def test_money_at_a_glance_on_the_page_before_more(client, w, monkeypatch):
    # 0.57.0 (D162): Money at a glance replaces the one-line money summary.
    _items(monkeypatch, [])
    html = _page(client, w["manager"])
    assert 'data-testid="money-glance"' in html
    assert html.index('data-testid="money-glance"') < html.index('data-testid="more-board"')


# --- Your home ---------------------------------------------------------------------------


def test_owner_page_puts_money_owed_first_and_draws_no_empty_panels(client, w, monkeypatch):
    owe = Item(
        "My home",
        "$150.00 due for Lot 2",
        "See your account",
        "/account/",
        "warning",
        timezone.localdate() - datetime.timedelta(days=3),
        kind="owe",
        action_label="Pay $150.00",
        action_url="/pay/",
    )
    need = Item("Voting", "Cast your ballot", "x", "/v/", side="home")
    _items(monkeypatch, [need, owe])
    html = _page(client, w["owner"])
    todo = html.split('data-testid="what-you-need"')[1].split("</section>")[0]
    # Owner 2026-12-03: money owed is always the top step; the ballot
    # follows as a row.
    assert todo.index("Pay $150.00") < todo.index("Cast your ballot")
    assert 'data-testid="owner-banner-action"' in todo and 'href="/pay/"' in todo
    # Nothing at all: no Pay now and no to-do card (owner 2026-12-03).
    _items(monkeypatch, [])
    html = _page(client, w["owner"])
    assert 'data-testid="pay-now"' not in html and 'data-testid="what-you-need"' not in html


def test_getting_started_comes_after_what_needs_the_owner(client, w, monkeypatch):
    owe = Item("My home", "$20.00 due for Lot 2", "x", "/account/", kind="owe")
    _items(monkeypatch, [owe])
    html = _page(client, w["owner"])
    if 'id="getting-started"' in html:
        assert html.index('data-testid="what-you-need"') < html.index('id="getting-started"')


def test_coming_up_shows_meetings_and_votes_closing_news_under_more(client, w):
    # 0.57.0 (D162): the home hub's Coming up (date chips since 2026-12-02).
    from comms.models import Announcement
    from governance.models import Meeting, Vote, VoteStatus

    with system_access("test"):
        Meeting.objects.create(
            title="Annual meeting",
            kind="annual",
            starts_at=timezone.now() + datetime.timedelta(days=9),
            location="Clubhouse",
            created_by=w["board"],
        )
        Vote.objects.create(
            title="Paving",
            kind="formal",
            status=VoteStatus.OPEN,
            closes_at=timezone.now() + datetime.timedelta(days=5),
            created_by=w["board"],
        )
    Announcement.objects.create(title="Pool opens", body="x", published_by=w["board"])
    html = _page(client, w["owner"])
    block = html.split('data-testid="home-coming"')[1].split("</section>")[0]
    assert "Annual meeting" in block and "Paving" in block and "Voting closes" in block
    # The approved dashboard (2026-12-02): Latest news is a card of its own.
    assert "Pool opens" in html.split('data-testid="dash-news"')[1]


# --- Authorization is unchanged ---------------------------------------------------------


def test_owners_never_get_board_zone_data(w):
    data = dashboard.build(w["owner"])
    assert "week" not in data and "money" not in data and "coming" not in data
    assert "home" in data


def test_week_counts_come_from_my_items(w, monkeypatch):
    items = _items(monkeypatch, [Item("Invoices", f"I{n}", "x", f"/i/{n}/") for n in range(3)])
    data = dashboard.build(w["manager"])
    assert data["week"].total == len(items)


# --- Zone layout: one heading, one inset (owner, 2026-11-29) ------------------------------


def test_owner_home_zone_has_one_your_home_heading(client, w):
    # One mode chosen: its hub without the zone band (0.57.0, D162). The
    # hub's own "Your home" card is gone too (owner 2026-12-03: it repeated
    # the balance card), so no heading of that name is drawn twice.
    html = _page(client, w["board"], mode="home")
    zone = html.split('class="dash-zone dash-zone-home zone-plain"')[1]
    assert "zone-band" not in zone
    assert zone.count(">Your home</h2>") == 0
    assert "dash-part-title" not in zone and 'id="part-home-h"' not in zone
    assert 'class="zone-body zone-stack"' in zone


def test_zone_css_has_one_inset_and_gap_and_band_weight():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert "font-weight: 650" in css.split(".zone-band {")[1].split("}")[0]
    assert ".zone-body { padding: 0 .9rem .9rem; }" in css
    assert "gap: .8rem" in css.split(".zone-stack {")[1].split("}")[0]
    assert ".dash-zone > .card" not in css


def test_news_and_coming_up_use_the_equal_two_column_row(client, w):
    from pathlib import Path

    html = _page(client, w["board"], mode="home")
    assert 'class="split dash split-even"' in html
    css = Path("static/css/site.css").read_text()
    assert ".split.split-even { grid-template-columns: repeat(2, minmax(0, 1fr));" in css


def test_since_counts_only_requests_needing_action(w):
    # Owner report 2026-12-04: a request already resolved, closed, withdrawn
    # or waiting on the owner is not "new" work on the dashboard.
    from community.models import Lot
    from operations import services as ops
    from operations.models import OwnerRequest, RequestState

    before = timezone.now() - datetime.timedelta(hours=2)
    with system_access("test"):
        lot = Lot.objects.get(street_address="2 Zone Way")
    for subject in ("Open", "In hand", "Done", "Closed", "Gone", "Asked owner"):
        ops.submit_request(
            lot=lot, request_type="general", subject=subject, description="?", actor=w["owner"]
        )
    with system_access("test"):
        rows = OwnerRequest.objects.all()
        rows.filter(subject="In hand").update(state=RequestState.IN_PROGRESS)
        rows.filter(subject="Done").update(state=RequestState.RESOLVED)
        rows.filter(subject="Closed").update(state=RequestState.CLOSED)
        rows.filter(subject="Gone").update(state=RequestState.WITHDRAWN)
        rows.filter(subject="Asked owner").update(state=RequestState.WAITING)
    texts = [line["text"] for line in zones.since_lines(w["manager"], before)]
    assert "2 new owner requests" in texts
