"""The guided work hub (0.57.0, owner decision 2026-12-01, mockup approved):
Board Mode's Your next steps, This week, Money at a glance and Finish setting
up; Homeowner Mode's What you need to do, Your home and Coming up; the phone
heading; one definition of "waiting"; scoping and who sees the money."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import dashboard_zones as zones
from core import my_items
from core.my_items import Item
from core.scoping import system_access
from core.tests.test_modes import switch, zone

pytestmark = pytest.mark.django_db

CSS = Path("static/css/site.css").read_text()


def _items(monkeypatch, items):
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    return items


def _page(client, user, mode=None) -> str:
    client.force_login(user)
    if mode:
        switch(client, mode)
    response = client.get(reverse("home"))
    assert response.status_code == 200
    return response.content.decode()


def _count(html: str, testid: str) -> int | None:
    m = re.search(rf'data-testid="{testid}">(?:<span class="sr-only">[^<]*</span>)?(\d+)', html)
    return int(m.group(1)) if m else None


def _card(html: str, testid: str) -> str:
    return html.split(f'data-testid="{testid}"', 1)[1].split("</section>", 1)[0]


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Hub Lane")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="153 Pretend Hollow Court")])


def _today():
    return timezone.localdate()


def _board_items():
    today = _today()
    return [
        Item(
            "Invoices",
            "Approve invoice GL-60",
            "Greenway Lawn · $1,240",
            "/finance/invoices/60/",
            due=today - datetime.timedelta(days=2),
            decision=("invoice", 60),
        ),
        Item("Owner requests", "Reply to request", "12 Example Lane", "/requests/3/"),
        Item(
            "Signatures",
            "Sign written consent",
            "Reserve minimum",
            "/board/consents/4/",
            due=today + datetime.timedelta(days=1),
        ),
        Item("Tasks", "Task 4", "x", "/t/4/"),
        Item("Tasks", "Task 5", "x", "/t/5/"),
        Item("Tasks", "Task 6", "x", "/t/6/"),
        Item("My account", "Home thing", "x", "/my-account/", side="home"),
    ]


# --- Board Mode -------------------------------------------------------------------------------


def test_board_mode_reads_next_steps_this_week_money_in_that_order(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    html = _page(client, board, mode="board")
    order = [html.index(f'data-testid="{t}"') for t in ("next-steps", "money-glance", "this-week")]
    assert order == sorted(order)
    # Plain-language dashboards (owner, 2026-12-02): welcomed by first name.
    assert re.search(r"<h1>Welcome( back)?, ", html)
    steps = _card(html, "next-steps")
    # Overdue first, then due soon; five at most; each with its one button.
    titles = re.findall(r'<h3 class="step-title">([^<]+)</h3>', steps)
    assert titles[:3] == ["Approve invoice GL-60", "Sign written consent", "Reply to request"]
    assert len(titles) == zones.WEEK_LIMIT
    assert "Overdue 2 days" in steps and "Due tomorrow" in steps
    assert 'href="/finance/invoices/60/" aria-label="Approve: Approve invoice GL-60"' in steps
    assert ">Reply</a>" in steps and ">Sign</a>" in steps
    # "All N in My items" opens My items; N is the board side's count (6), not the home item.
    assert 'data-testid="next-steps-all"' in steps and "All 6 in My items" in steps
    # Each Needs you card has one solid button straight to its action
    # (plain-language dashboards, owner 2026-12-02, superseding one per list).
    assert steps.count("data-primary") == len(titles)
    assert _count(html, "next-steps-count") == 6
    # The rest is under a closed More, never above the hub.
    assert html.index('data-testid="this-week"') < html.index('data-testid="more-board"')
    more_tag = html.split('data-testid="more-board"')[0].rsplit("<details", 1)[1]
    assert " open" not in more_tag
    assert "Home thing" not in steps


def test_a_batch_decision_can_be_ticked_and_goes_to_decisions_waiting(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    html = _page(client, board, mode="board")
    steps = _card(html, "next-steps")
    assert f'action="{reverse("decisions")}"' in steps
    assert 'name="action" value="review"' in steps and "csrfmiddlewaretoken" in steps
    # The field Decisions waiting for you reads, approve when ticked, skip otherwise.
    assert 'name="choice_invoice_60" value="approve"' in steps
    assert steps.count("data-batch-tick") == 1  # only the decision has a box
    assert "Check several approvals and confirm once with your passkey" in steps
    assert 'data-testid="approve-ticked"' in steps


def test_tick_fields_follow_the_decisions_page():
    kinds = frozenset({"invoice", "board_consent"})
    assert zones.tick_field(Item("I", "t", "d", "/", decision=("invoice", 7)), kinds) == (
        "choice_invoice_7"
    )
    assert zones.tick_field(Item("S", "t", "d", "/", decision=("board_consent", 3)), kinds) == (
        "choice_3"
    )
    # Decided on its own page (sign-in resets), or no decision at all: no box.
    assert zones.tick_field(Item("S", "t", "d", "/", decision=("mfa_reset", 1)), kinds) == ""
    assert zones.tick_field(Item("S", "t", "d", "/"), kinds) == ""


def test_who_may_not_open_decisions_gets_no_tick_boxes(client, monkeypatch):
    manager = make_member(roles=[Role.MANAGER])
    _items(monkeypatch, _board_items())
    html = _page(client, manager)
    assert "data-batch-tick" not in html and 'data-testid="approve-ticked"' not in html
    assert zones._tick_fields(manager) == frozenset()


def test_empty_board_hub_says_all_caught_up_and_what_is_next(client, board, monkeypatch):
    _items(monkeypatch, [])
    html = _page(client, board, mode="board")
    assert "You're all caught up" in _card(html, "next-steps")
    assert 'data-testid="next-steps-count"' not in html and "next-steps-all" not in html
    assert "Nothing is scheduled in the next 30 days." in _card(html, "this-week")
    # Plain-language dashboards (owner, 2026-12-02): the Need you tile says so.
    assert _count(html, "tile-needs-count") == 0 and "Nothing right now" in html


def test_this_week_has_meetings_votes_closing_deadlines_and_arc_clocks(board):
    from governance.models import Meeting, Vote, VoteStatus

    now = timezone.now()
    with system_access("test"):
        Meeting.objects.create(
            title="Board meeting",
            kind="board",
            starts_at=now + datetime.timedelta(days=2),
            location="Clubhouse",
            created_by=board,
        )
        Meeting.objects.create(
            title="Far meeting",
            kind="board",
            starts_at=now + datetime.timedelta(days=20),
            location="Clubhouse",
            created_by=board,
        )
        Vote.objects.create(
            title="Paving",
            kind="formal",
            status=VoteStatus.OPEN,
            closes_at=now + datetime.timedelta(days=3),
            created_by=board,
        )
    deadline = Item("Recurring deadlines", "Month close", "x", "/d/", due=_today())
    ahead = zones.week_ahead(board, [deadline])
    titles = [r["title"] for r in ahead["rows"]]
    assert "Board meeting" in titles and "Vote closes · Paving" in titles
    assert "Month close" in titles and "Far meeting" not in titles
    assert ahead["rows"][0]["when"].startswith("Today")
    meeting = next(r for r in ahead["rows"] if r["title"] == "Board meeting")
    assert meeting["when"].endswith(("am", "pm"))


def test_money_at_a_glance_reads_the_one_money_source(board, monkeypatch):
    from ledger import finance_overview, money

    pos = money.Position(
        as_of=_today(),
        source=money.TYPED,
        closed=False,
        funds={
            "operating": money.FundMoney("operating", 3000000, 0, _today()),
            "reserve": money.FundMoney("reserve", 1200000, 0, _today()),
        },
    )
    monkeypatch.setattr(money, "position", lambda *a, **k: pos)
    monkeypatch.setattr(finance_overview, "bills_to_pay", lambda: (156400, 2))
    glance = zones.money_glance(board)
    assert glance["bank"] == 4200000 and glance["bills"] == 156400
    assert glance["source"] == pos.label and glance["url"] == reverse("finance_overview")


def test_money_only_for_those_who_may_see_finance(client, owner, monkeypatch):
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    manager = make_member(roles=[Role.MANAGER])
    assert zones.money_glance(owner) is None and zones.money_glance(reviewer) is None
    assert zones.money_glance(manager) is not None
    _items(monkeypatch, [])
    assert 'data-testid="money-glance"' not in _page(client, reviewer)
    assert 'data-testid="money-glance"' not in _page(client, owner)
    assert 'data-testid="money-glance"' in _page(client, manager)


# --- Homeowner Mode ---------------------------------------------------------------------------


def _owe(lot_label="153 Pretend Hollow Court", days=-5):
    return Item(
        "My home",
        f"$46.00 due for {lot_label}",
        "See your account and how to pay",
        "/finance/my-account/",
        "warning",
        _today() + datetime.timedelta(days=days),
        kind="owe",
        pay_url="/finance/my-account/?pay=1",
    )


def test_homeowner_hub_says_hello_with_the_home_and_what_to_do(client, owner, monkeypatch):
    changes = Item("My home", "Your ARC request needs changes", "Patio", "/arc/9/")
    _items(monkeypatch, [changes, _owe()])
    html = _page(client, owner)
    assert "<h1>Hello, " in html
    assert "Your home: 153 Pretend Hollow Court" in html
    # Owner 2026-12-03 (mockup approved): For you to do above the task
    # buttons; money owed is always the top step (owner 2026-12-03), the
    # other steps follow as rows.
    assert "to do)" not in html and 'data-testid="owner-more"' not in html
    order = [
        html.index(f'data-testid="{t}"')
        for t in ("owner-balance", "what-you-need", "owner-tasks", "home-coming")
    ]
    assert order == sorted(order)
    todo = _card(html, "what-you-need")
    assert todo.index("Pay $46.00") < todo.index("Your ARC request needs changes")
    assert "It was due " in todo  # the top step says when it was due
    assert 'href="/finance/my-account/?pay=1"' in todo
    assert 'data-testid="owner-banner-action" data-primary>Pay now</a>' in todo
    assert _count(html, "what-you-need-count") == 2
    # The Your home card is gone; the balance card carries the balance.
    assert 'data-testid="home-balances"' not in html and 'data-testid="owner-balance"' in html
    # Owners never get the board's parts.
    assert 'data-testid="next-steps"' not in html and 'data-testid="money-glance"' not in html


def test_homeowner_with_nothing_to_do_gets_no_to_do_card(client, owner, monkeypatch):
    # Owner 2026-12-03: What you need to do only when something waits; no "all caught up".
    _items(monkeypatch, [])
    html = _page(client, owner)
    assert 'data-testid="what-you-need"' not in html and "caught up" not in html
    assert 'data-testid="what-you-need-count"' not in html
    assert "things to do" not in html
    assert "$0.00: nothing due." in _card(html, "owner-balance")


def test_your_home_shows_the_balance_next_charge_and_open_requests(client, owner):
    from community.models import Lot
    from core.policy import SYSTEM
    from ledger import services as ledger
    from operations import services as ops

    with system_access("test"):
        lot = Lot.objects.get(street_address="153 Pretend Hollow Court")
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=4600, description="Late fee", actor=SYSTEM
    )
    ops.submit_request(
        lot=lot, request_type="general", subject="Gutter", description="?", actor=owner
    )
    html = _page(client, owner)
    # Owner 2026-12-03: the Your home card is gone; its lines are on the balance card.
    home = _card(html, "owner-balance")
    assert "You owe $46.00." in home
    assert "1 open request (Gutter, submitted)." in home
    assert f'href="{reverse("requests")}?mine=1"' in home


def test_owner_a_never_sees_owner_bs_home_or_items(client, owner):
    from community.models import Lot
    from core.policy import SYSTEM
    from ledger import services as ledger
    from operations import services as ops

    other = make_member(lots=[LotFactory(street_address="9 Other Owner Row")])
    with system_access("test"):
        lot_b = Lot.objects.get(street_address="9 Other Owner Row")
    ledger.post_charge(
        lot=lot_b, kind="other_charge", amount_cents=98700, description="Fine", actor=SYSTEM
    )
    ops.submit_request(
        lot=lot_b, request_type="general", subject="Secret fence", description="?", actor=other
    )
    html = _page(client, owner)
    assert "9 Other Owner Row" not in html and "$987.00" not in html
    assert "Secret fence" not in html
    homes = zones.your_homes(owner, [])
    assert homes == []
    # And B sees their own.
    html_b = _page(client, other)
    assert "9 Other Owner Row" in html_b and "Secret fence" in html_b


def test_a_board_member_in_homeowner_mode_sees_only_their_own_requests(client, board):
    from community.models import Lot
    from operations import services as ops

    other = make_member(lots=[LotFactory(street_address="7 Neighbor Way")])
    with system_access("test"):
        lot = Lot.objects.get(street_address="7 Neighbor Way")
    ops.submit_request(
        lot=lot, request_type="general", subject="Neighbor gutter", description="?", actor=other
    )
    html = _page(client, board, mode="home")
    assert "Neighbor gutter" not in html and "7 Neighbor Way" not in html
    assert "open request" not in _card(html, "owner-balance")


# --- One definition of waiting (D116) -------------------------------------------------------


def test_every_hub_count_equals_my_items_and_the_switch(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    board_n, home_n = 6, 1
    # One dashboard per mode (0.69.0): the first one opens on Board Mode only.
    html = _page(client, board)
    assert 'id="zone-home"' not in html
    assert _count(html, "mode-count-board") == board_n
    assert _count(html, "mode-count-home") == home_n
    assert _count(zone(html, "board"), "next-steps-count") == board_n
    # Plain-language dashboards (owner, 2026-12-02): the Need you tile.
    assert _count(zone(html, "board"), "tile-needs-count") == board_n
    assert _count(zone(html, "board"), "tile-needs-overdue") == 1
    assert "Need you in Board Mode" in html  # the count is labelled with its mode
    html = _page(client, board, mode="board")
    assert _count(html, "tile-needs-count") == board_n
    assert _count(html, "next-steps-count") == board_n
    html = _page(client, board, mode="home")
    assert _count(html, "what-you-need-count") == home_n


# --- Phone layout ------------------------------------------------------------------------------


def test_phone_heading_is_the_count_and_the_page_folds_per_the_mockup(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    html = _page(client, board, mode="board")
    # Plain-language dashboards (owner, 2026-12-02): the count is the first tile.
    assert _count(html, "tile-needs-count") == 6
    assert '<span class="show-narrow">Money</span>' in html
    phone = CSS.split("/* The guided work hub (0.57.0", 1)[1]
    phone = phone.split("@media (max-width: 640px) {", 1)[1].split("\n}\n", 1)[0]
    assert ".hello-wide, .hide-narrow { display: none; }" in phone
    assert '[data-testid="next-steps"] .hub-list > li:nth-child(n+4) { display: none; }' in phone
    assert ".hub-money .fig-owed { display: none; }" in phone
    assert ".hub-grid { grid-template-columns: minmax(0, 1fr); }" in phone
    # Owners' steps are never cut on a phone (folding never drops an item).
    assert "what-you-need" not in phone


# --- Finish setting up --------------------------------------------------------------------


def test_finish_setting_up_shows_until_the_checklist_is_done(client, board, monkeypatch):
    from community import checklist
    from community.checklist import Checklist, Step

    def step(n, done=False):
        return Step(key=f"s{n}", title=f"Step {n}", detail="", done=done, url="/", link_label="Go")

    _items(monkeypatch, [])
    found = Checklist(steps=[step(1, True), step(2), step(3)])
    monkeypatch.setattr(checklist, "for_dashboard", lambda user, request=None: found)
    html = _page(client, board, mode="board")
    card = html.split('id="getting-started"', 1)[1].split("</section>", 1)[0]
    assert "Finish setting up" in card and "1 of 3" in card and "Next: Step 2" in card
    assert 'data-testid="dash-flow"' in card and ">Continue</a>" in card
    assert html.index('data-testid="money-glance"') < html.index('id="getting-started"')
    # Done (for_dashboard gives None once complete or dismissed): no card.
    monkeypatch.setattr(checklist, "for_dashboard", lambda user, request=None: None)
    assert 'id="getting-started"' not in _page(client, board, mode="board")


# --- Small pieces ----------------------------------------------------------------------------


def test_due_words():
    today = datetime.date(2026, 12, 1)  # a Tuesday
    d = lambda n: today + datetime.timedelta(days=n)  # noqa: E731
    assert zones.due_words(d(-2), today) == "Overdue 2 days"
    assert zones.due_words(d(-1), today) == "Overdue 1 day"
    assert zones.due_words(today, today) == "Due today"
    assert zones.due_words(d(1), today) == "Due tomorrow"
    assert zones.due_words(d(2), today) == "Due Thu"
    assert zones.due_words(d(13), today) == "Due Dec 14"
    assert zones.due_words(None, today) == ""
    assert zones.due_words(d(-5), today, owe=True) == "Past due since Nov 26, 2026"
    assert zones.due_words(d(5), today, owe=True) == "Due by Dec 6"


def test_step_actions_use_the_items_own_shortcut_first():
    own = Item("My home", "x", "d", "/a/", action_label="Pay $150.00", action_url="/pay/")
    assert zones.step_action(own) == ("Pay $150.00", "/pay/")
    assert zones.step_action(Item("Owner requests", "x", "d", "/r/")) == ("Reply", "/r/")
    assert zones.step_action(Item("Nowhere", "x", "d", "/n/")) == ("Open", "/n/")


def test_the_variant_follows_the_mode_and_never_grants_anything():
    from core.views import hub_variant

    parts = [{"key": "board"}, {"key": "home"}]
    assert hub_variant({"parts": parts[:1]}, "board") == "board"
    assert hub_variant({"parts": parts[1:]}, "home") == "home"
    assert hub_variant({"week": zones.Week()}, "board") == "board"
    assert hub_variant({"home": {"steps": None}}, "") == "home"
    assert hub_variant({}, "") == ""
    # The auditor's read-only start (0.69.0); a resident auditor's Homeowner
    # Mode is still their home.
    assert hub_variant({"auditor_start": {}, "week": None}, "") == "auditor"
    assert hub_variant({"auditor_start": {}, "parts": parts}, "board") == "auditor"
    assert hub_variant({"auditor_start": {}, "parts": parts}, "home") == "home"


def test_a_sysadmin_only_login_keeps_system_status(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    html = _page(client, sysadmin)
    assert 'id="system-summary"' in html and 'data-testid="next-steps"' not in html
