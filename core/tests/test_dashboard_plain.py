"""Plain-language dashboards (owner, 2026-12-02, mockups approved): the
board's "Welcome back" with the last sign-in, the three tiles, the Needs you
cards (what, why you, about how long, one button), Waiting on someone else
and New since; the homeowner home (balance first, one thing for you, five
large task buttons, the association's contact); the one registry of time
estimates and why lines; scoping, recusal, feature toggles and role variants."""

from __future__ import annotations

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Lot
from community.tests.factories import LotFactory, make_member
from core import batch_decisions, item_guide, my_items
from core import dashboard_zones as zones
from core.my_items import Item
from core.scoping import system_access
from core.tests.test_decisions_page import w  # noqa: F401  (the decisions world fixture)
from core.tests.test_modes import switch, zone
from core.tests.test_nav_streamline import _contact, _former_owner

pytestmark = pytest.mark.django_db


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


def _part(html: str, testid: str) -> str:
    return html.split(f'data-testid="{testid}"', 1)[1].split("</section>", 1)[0]


def _count(html: str, testid: str) -> int | None:
    m = re.search(rf'data-testid="{testid}">(\d+)', html)
    return int(m.group(1)) if m else None


def _named(user, name):
    from community.models import Person

    with system_access("test"):
        Person.objects.filter(user=user).update(display_name=name)
    return user


@pytest.fixture
def board():
    return _named(make_member(board=True, lots=[LotFactory()]), "Jordan Example (demo)")


@pytest.fixture
def owner():
    user = make_member(lots=[LotFactory(street_address="42 Pretend Meadow Lane")])
    return _named(user, "Pat Sample (demo)")


def _today():
    return timezone.localdate()


def _board_items():
    today = _today()
    return [
        Item(
            "Invoices",
            "Approve 2 vendor bills",
            "Greenway Lawn (demo), $1,240",
            "/finance/invoices/60/",
            due=today + datetime.timedelta(days=3),
            decision=("invoice", 60),
        ),
        Item("Signatures", "Sign the November minutes", "Approved Nov 18", "/board/sign/4/"),
        Item("Owner requests", "Reply to a question", "About the pool", "/requests/3/"),
        Item("My account", "Home thing", "x", "/my-account/", side="home"),
    ]


# --- The one registry ---------


def test_every_my_items_group_and_decision_kind_has_an_estimate_and_a_why_line():
    batch_decisions._load()
    for area in my_items.AREAS:
        assert area in item_guide.AREAS, f"{area}: add it to core/item_guide.py"
    for kind in batch_decisions.KINDS:
        assert kind in item_guide.DECISIONS, f"{kind}: add it to core/item_guide.py"
    for kind in ("owe", my_items.BALLOT, zones.BALLOT_GROUP, "checklist"):
        assert kind in item_guide.KINDS
    for guide in [
        *item_guide.AREAS.values(),
        *item_guide.DECISIONS.values(),
        *item_guide.KINDS.values(),
    ]:
        assert 0 < guide.minutes <= 60 and guide.why.endswith(".")
        # Role or rule words only: no amounts, dates or numbers of anything.
        assert not re.search(r"\d|\$", guide.why), guide.why


def test_the_registry_reads_decision_kind_then_item_kind_then_group():
    bill = Item("Invoices", "x", "x", "/", decision=("invoice", 1))
    assert item_guide.for_item(bill) is item_guide.DECISIONS["invoice"]
    assert (
        item_guide.for_item(Item("Voting", "x", "x", "/", kind="ballot"))
        is item_guide.KINDS["ballot"]
    )
    assert item_guide.for_item(Item("Signatures", "x", "x", "/")) is item_guide.AREAS["Signatures"]
    assert item_guide.for_item(Item("Nowhere", "x", "x", "/")) is item_guide.DEFAULT
    assert item_guide.why_you(bill).startswith("Every bill needs board approval")
    assert zones.estimate(bill) == item_guide.DECISIONS["invoice"].minutes


def test_minutes_words():
    assert item_guide.minutes_words(1) == "About 1 minute"
    assert item_guide.minutes_words(12) == "About 12 minutes"
    assert item_guide.minutes_words(60) == "About 1 hour"
    assert item_guide.minutes_words(125) == "About 2 hours 5 minutes"


# --- "You last signed in" ----------------------------------------------------------------------


def test_signin_line_says_how_long_ago_and_is_short_when_recent():
    now = timezone.make_aware(datetime.datetime(2026, 12, 2, 15, 0))
    ago = lambda days: now - datetime.timedelta(days=days)  # noqa: E731
    assert zones.signin_line(ago(16), now) == (
        "You last signed in 16 days ago, on November 16. Here is what needs you and what changed."
    )
    assert zones.signin_line(ago(1), now).startswith("You last signed in yesterday.")
    assert (
        zones.signin_line(now - datetime.timedelta(hours=2), now)
        == "You last signed in earlier today."
    )
    assert "2025" in zones.signin_line(ago(400), now)
    assert zones.signin_line(None, now) == "Here is what needs you and what is waiting on others."


def test_previous_sign_in_is_the_one_before_this_one_and_only_ones_own(client, board, owner):
    assert zones.previous_sign_in(board) is None
    client.force_login(board)
    assert zones.previous_sign_in(board) is None  # the first sign-in
    client.force_login(owner)  # someone else's sign-in never counts
    client.force_login(board)
    from audit.models import AuditEvent

    first = (
        AuditEvent.objects.filter(actor=board, action="auth.login").order_by("occurred_at").first()
    )
    assert zones.previous_sign_in(board) == first.occurred_at


def test_board_heading_welcomes_back_by_first_name_with_the_last_sign_in(
    client, board, monkeypatch
):
    _items(monkeypatch, _board_items())
    back = timezone.now() - datetime.timedelta(days=16)
    monkeypatch.setattr(zones, "previous_sign_in", lambda user: back)
    html = _page(client, board, mode="board")
    head = html.split('data-testid="hub-head"')[1].split("</div>")[0]
    assert "<h1>Welcome back, Jordan</h1>" in head
    assert "You last signed in 16 days ago, on " in head
    day = timezone.localtime(back).date()
    assert f"New since {day:%B} {day.day}" in html


def test_a_first_sign_in_says_welcome_without_back(client, board, monkeypatch):
    _items(monkeypatch, [])
    html = _page(client, board, mode="board")
    assert "<h1>Welcome, Jordan</h1>" in html and "Welcome back" not in html


def test_first_name_filter():
    from core.templatetags.portal import first_name

    assert first_name("Jordan Reyes (demo)") == "Jordan"
    assert first_name("someone@example.test") == ""
    assert first_name("") == ""


# --- Tiles and Needs you ---------


def test_tiles_count_what_needs_you_with_the_time_in_all(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    html = _page(client, board, mode="board")
    tiles = html.split('data-testid="plain-tiles"')[1].split("</nav>")[0]
    # The board side only (3), My items' own count; the home item is the other side's.
    assert _count(tiles, "tile-needs-count") == 3
    minutes = sum(item_guide.for_item(i).minutes for i in _board_items()[:3])
    assert f"{zones.minutes_text(minutes).capitalize()} in all" in tiles
    assert 'href="#next-steps"' in tiles and 'href="#waiting"' in tiles
    assert 'href="#since-last-visit"' in tiles and "Waiting on someone else" in tiles


def test_each_needs_you_card_says_what_why_you_how_long_and_has_one_button(
    client, board, monkeypatch
):
    _items(monkeypatch, _board_items())
    html = _page(client, board, mode="board")
    needs = _part(html, "next-steps")
    cards = needs.split('data-testid="next-step"')[1:]
    assert len(cards) == 3
    first = cards[0]
    assert "Due " in first and "About 2 minutes" in first  # a decision: about two
    assert "<strong>What:</strong> Greenway Lawn (demo), $1,240" in first
    assert "<strong>Why you:</strong> Every bill needs board approval" in first
    assert first.count("data-primary") == 1 and 'href="/finance/invoices/60/"' in first
    # No due date: "No deadline".
    sign = next(c for c in cards if "Sign the November minutes" in c)
    assert "No deadline" in sign and "About 3 minutes" in sign
    assert "Home thing" not in needs


@pytest.mark.usefixtures("fixed_day")
def test_an_owner_never_gets_board_parts(client, owner, monkeypatch):
    _items(monkeypatch, [Item("My home", "Your ARC request needs changes", "Patio", "/arc/9/")])
    html = _page(client, owner)
    for testid in ("plain-tiles", "next-steps", "waiting-on-others", "since-last-visit"):
        assert f'data-testid="{testid}"' not in html
    assert zones.waiting_on_others(owner, []) == []


def test_needs_you_lists_only_what_this_board_member_may_act_on_never_a_recused_matter(
    client,
    w,  # noqa: F811
):
    """b3's own sysadmin nomination and sign-in reset are recused for b3
    (core/conflicts.py, D65): never in b3's Needs you, while b2 has them."""
    rows_b2 = zones.this_week(w["b2"], my_items.items_for(w["b2"]), side=None, limit=None).rows
    rows_b3 = zones.this_week(w["b3"], my_items.items_for(w["b3"]), side=None, limit=None).rows
    own = {("sysadmin_nomination", w["nomination"].pk), ("mfa_reset", w["own_reset"].pk)}
    assert own <= {tuple(r.item.decision) for r in rows_b2}
    assert not own & {tuple(r.item.decision) for r in rows_b3 if r.item.decision}
    # The page: the Need you tile is My items' count for b3, and the recused reset is not offered.
    client.force_login(w["b3"])
    switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    needs = _part(html, "next-steps")
    assert reverse("reset_decide", args=[w["own_reset"].pk, "approve"]) not in needs
    assert _count(html, "tile-needs-count") == _count(html, "mode-count-board")
    # The manager decides nothing (D134): no decision in their Needs you.
    manager_rows = zones.this_week(w["manager"], my_items.items_for(w["manager"]), side=None).rows
    assert not [r for r in manager_rows if r.item.decision]


# --- Waiting on someone else ---------


@pytest.mark.usefixtures("fixed_day")
def test_waiting_on_others_names_roles_never_people_and_follows_permissions(board, owner):
    from arc.models import ArcRequest
    from community.models import Person
    from operations import services as ops
    from operations.models import OwnerRequest, RequestState

    today = _today()
    with system_access("test"):
        lot = Lot.objects.get(street_address="42 Pretend Meadow Lane")
        person = Person.objects.get(user=owner)
        ArcRequest.objects.create(
            lot=lot,
            applicant=person,
            title="Fence",
            description="A fence",
            state="in_review",
            submitted_at=timezone.now() - datetime.timedelta(days=5),
            review_due_on=today + datetime.timedelta(days=40),
        )
    req = ops.submit_request(
        lot=lot, request_type="general", subject="Gate", description="?", actor=owner
    )
    with system_access("test"):
        OwnerRequest.objects.filter(pk=req.pk).update(state=RequestState.WAITING)
    rows = zones.waiting_on_others(board, [])
    by_role = {r["role"]: r for r in rows}
    arc = by_role[zones.ROLE_ARC]
    assert arc["text"] == "is reviewing 1 request" and arc["detail"] == "Day 6 of 45; on time"
    # Owner 2026-12-08: nothing waits on the owner any more ("waiting" reads
    # as In progress), so no "has not yet replied" line.
    assert zones.ROLE_OWNER not in by_role
    text = " ".join(f"{r['role']} {r['text']} {r['detail']}" for r in rows)
    assert "Pretend Meadow" not in text and "Pat" not in text and "Fence" not in text
    # Already in this person's own Needs you: not repeated here.
    with system_access("test"):
        arc_pk = ArcRequest.objects.get(title="Fence").pk
    mine = [Item("Architectural review", "Review", "x", reverse("arc_detail", args=[arc_pk]))]
    assert zones.ROLE_ARC not in {r["role"] for r in zones.waiting_on_others(board, mine)}
    # Owners see none of it; the page shows the role words.
    assert zones.waiting_on_others(owner, []) == []


def test_waiting_on_others_on_the_page(client, board, monkeypatch):
    _items(monkeypatch, [])
    monkeypatch.setattr(
        zones,
        "waiting_on_others",
        lambda user, items: [
            {
                "role": "Treasurer",
                "text": "is closing the November 2026 books",
                "detail": "3 exceptions left to resolve",
                "url": "/finance/close/",
            }
        ],
    )
    html = _page(client, board, mode="board")
    part = _part(html, "waiting-on-others")
    assert "<strong>Treasurer</strong>" in part and "3 exceptions left to resolve" in part
    assert _count(html, "tile-waiting-count") == 1


# --- The homeowner home ---------


def _owe(amount="$46.00", lot_label="42 Pretend Meadow Lane", days=5, lot_id=None):
    return Item(
        "My home",
        f"{amount} due for {lot_label}",
        "",
        reverse("my_account"),
        due=_today() + datetime.timedelta(days=days),
        kind="owe",
        pay_url="/finance/my-account/?pay=1",
        lot_id=lot_id,
    )


def test_owner_home_reads_balance_then_what_you_need_then_five_tasks(client, owner, monkeypatch):
    """Owner 2026-12-03 (mockup approved): one For you to do card above the
    task buttons, the most urgent step on top, the rest as lighter rows."""
    vote = Item(
        "Voting",
        "Vote on the 2027 budget",
        "x",
        "/voting/1/",
        side="home",
        kind="ballot",
        due=_today() + datetime.timedelta(days=10),
        action_label="Vote",
        action_url="/voting/1/",
    )
    other = Item("My home", "Your ARC request needs changes", "Patio", "/arc/9/")
    _items(monkeypatch, [other, vote])
    html = _page(client, owner)
    assert "<h1>Hello, Pat</h1>" in html and "Your home: 42 Pretend Meadow Lane" in html
    order = [
        html.index(f'data-testid="{t}"')
        for t in ("owner-balance", "what-you-need", "owner-banner", "home-step", "owner-tasks")
    ]
    assert order == sorted(order)
    card = _part(html, "what-you-need")
    assert "For you to do" in card and _count(html, "what-you-need-count") == 2
    banner = card.split('data-testid="owner-banner"', 1)[1].split('<ol class="owner-todo-rows">')[0]
    assert "Vote on the 2027 budget" in banner and "Voting closes " in banner
    assert "It takes about 2 minutes." in banner and ">Vote now</a>" in banner
    # Never the same step twice; the rest are plain rows with Open.
    assert card.count("Vote on the 2027 budget") == 1
    rows = card.split('<ol class="owner-todo-rows">', 1)[1]
    assert "Your ARC request needs changes" in rows and "Open" in rows
    assert card.count("data-primary") == 1  # one solid button: the top step's
    assert 'data-testid="home-steps-all"' not in card  # nothing more to see
    balance = _part(html, "owner-balance")
    assert "$0.00: nothing due." in balance and "paid up" not in html
    tasks = _part(html, "owner-tasks")
    for key in ("arc", "decisions", "contact", "help"):
        assert f'data-testid="owner-task-{key}"' in tasks
    # 0.67.0 (WP-HOME-004): the balance card is the one route to the
    # account; no "See my balance" button repeating it.
    assert 'data-testid="owner-task-balance"' not in tasks
    assert 'data-testid="owner-see-account"' in balance
    assert "Architectural Review Committee" in tasks  # the desktop subtitle
    assert f'href="{reverse("arc_list")}?mine=1&amp;new=1#new-request"' in tasks
    assert f'href="{reverse("resolutions")}"' in tasks and f'href="{reverse("help")}"' in tasks
    assert f'href="{reverse("my_profile")}#contact"' in tasks


def test_money_owed_is_always_the_top_step(client, owner, monkeypatch):
    """Owner 2026-12-03: money owed is always number one in For you to do,
    even when a vote closes sooner; the vote becomes a row under it."""
    vote = Item(
        "Voting",
        "Vote on the 2027 budget",
        "x",
        "/voting/1/",
        side="home",
        kind="ballot",
        due=_today() + datetime.timedelta(days=1),
        action_label="Vote",
        action_url="/voting/1/",
    )
    _items(monkeypatch, [vote, _owe(days=20)])
    card = _part(_page(client, owner), "what-you-need")
    banner = card.split('data-testid="owner-banner"', 1)[1].split('<ol class="owner-todo-rows">')[0]
    assert "Pay $46.00" in banner and ">Pay now</a>" in banner
    assert "Vote on the 2027 budget" not in banner
    rows = card.split('<ol class="owner-todo-rows">', 1)[1]
    assert "Vote on the 2027 budget" in rows
    assert card.count("Pay $46.00") == 1


def test_owner_home_shows_three_rows_under_the_top_step_then_see_all(client, owner, monkeypatch):
    items = [
        Item("My home", f"Thing {n}", "x", f"/thing/{n}/", side="home", kind=f"k{n}")
        for n in range(1, 7)
    ]
    _items(monkeypatch, items)
    card = _part(_page(client, owner), "what-you-need")
    assert ">6</span>" in card  # N counts every waiting item, the top one too
    assert card.count('data-testid="home-step"') == 3
    assert card.count('data-testid="home-step-more"') == 2
    assert 'data-testid="home-steps-all">See all 6</summary>' in card
    titles = re.findall(r"(Thing \d)", card)
    assert sorted(titles) == [f"Thing {n}" for n in range(1, 7)]  # each once


def test_owner_home_with_nothing_waiting_has_no_to_do_card(client, owner, monkeypatch):
    """Owner 2026-12-03: only shown when something waits; no "all caught up"."""
    _items(monkeypatch, [])
    html = _page(client, owner)
    assert 'data-testid="what-you-need"' not in html and 'id="todos"' not in html
    assert "caught up" not in html and 'data-testid="caught-up"' not in html
    assert 'data-testid="owner-banner"' not in html and "For you to do" not in html
    assert 'data-testid="owner-tasks"' in html and 'data-testid="owner-balance"' in html


def test_owner_home_has_no_more_fold_your_home_card_or_quick_actions(client, owner, monkeypatch):
    """Owner 2026-12-03: More repeated the balance card and the task buttons;
    the open requests line moved to the balance card, linked to My requests."""
    from operations import services as ops

    with system_access("test"):
        lot = Lot.objects.get(street_address="42 Pretend Meadow Lane")
    ops.submit_request(
        lot=lot, request_type="general", subject="Gutter", description="?", actor=owner
    )
    _items(monkeypatch, [])
    html = _page(client, owner)
    assert 'data-testid="owner-more"' not in html and "More: everything" not in html
    assert 'data-testid="home-balances"' not in html and 'id="quick-actions"' not in html
    balance = _part(html, "owner-balance")
    assert "1 open request (Gutter, submitted)." in balance
    assert f'href="{reverse("requests")}?mine=1" data-testid="owner-requests"' in balance


def test_owner_never_sees_another_homes_steps_on_the_home(client, owner):
    """Cross-owner: owner B's waiting steps never reach owner A's home."""
    from core.policy import SYSTEM
    from ledger import services as ledger

    other = make_member(lots=[LotFactory(street_address="9 Other Owner Row")])
    with system_access("test"):
        lot_b = Lot.objects.get(street_address="9 Other Owner Row")
    ledger.post_charge(
        lot=lot_b, kind="other_charge", amount_cents=98700, description="Fine", actor=SYSTEM
    )
    html_b = _page(client, other)
    assert "9 Other Owner Row" in html_b and "$987.00" in html_b
    html = _page(client, owner)
    assert "9 Other Owner Row" not in html and "$987.00" not in html
    if 'data-testid="what-you-need"' in html:
        assert "Other Owner" not in _part(html, "what-you-need")


def test_owner_who_owes_reads_you_owe_with_the_due_date_and_pay_now(client, owner, monkeypatch):
    with system_access("test"):
        lot = Lot.objects.get(street_address="42 Pretend Meadow Lane")
    homes = [{"lot": lot, "balance": 4600, "next": None, "pay_now": "/pay/now/", "pay_ahead": ""}]
    due = _today() + datetime.timedelta(days=5)
    rows = zones.owner_balances(
        owner, homes, [_owe(lot_label=lot.label, lot_id=lot.pk)], today=_today()
    )
    assert rows[0]["headline"] == "You owe $46.00."
    assert rows[0]["line"].startswith(f"It is due {due:%B} {due.day}")
    assert rows[0]["pay_url"] == "/pay/now/" and rows[0]["pay_label"] == "Pay now"
    late = zones.owner_balances(
        owner, homes, [_owe(lot_label=lot.label, days=-3, lot_id=lot.pk)], today=_today()
    )
    assert late[0]["line"].startswith("It was due ")
    paid = zones.owner_balances(
        owner, [{**homes[0], "balance": 0, "pay_now": ""}], [], today=_today()
    )
    # Always an amount, never "paid up" (owner, 2026-12-02).
    assert paid[0]["headline"] == "$0.00: nothing due." and paid[0]["pay_url"] == ""
    credit = zones.owner_balances(owner, [{**homes[0], "balance": -4000}], [], today=_today())
    assert credit[0]["headline"] == "$40.00 credit"
    from types import SimpleNamespace

    jan = datetime.date(_today().year + 1, 1, 1)
    nxt = SimpleNamespace(amount_cents=18500, due_on=jan)
    with_next = zones.owner_balances(
        owner, [{**homes[0], "balance": 0, "next": nxt}], [], today=_today()
    )
    assert with_next[0]["line"].startswith("Your next payment is $185.00 on January 1")
    for row in (*paid, *credit, *with_next, *rows, *late):
        assert "paid up" not in f"{row['headline']} {row['line']}".lower()


def test_each_balance_card_takes_its_own_homes_due_date_not_an_address_match(owner):
    """Review BUG-003 (0.64.0): "12 Oak" is inside "112 Oak"; the card for
    12 must not take 112's due date."""
    short = LotFactory(street_address="12 Pretend Oak Lane")
    long = LotFactory(street_address="112 Pretend Oak Lane")
    homes = [
        {"lot": short, "balance": 4600, "next": None, "pay_now": "", "pay_ahead": ""},
        {"lot": long, "balance": 4600, "next": None, "pay_now": "", "pay_ahead": ""},
    ]
    items = [
        _owe(lot_label=long.label, days=-30, lot_id=long.pk),  # listed first
        _owe(lot_label=short.label, days=5, lot_id=short.pk),
    ]
    rows = zones.owner_balances(owner, homes, items, today=_today())
    assert rows[0]["line"].startswith("It is due ")
    assert rows[1]["line"].startswith("It was due ")
    # An item with no lot id never lands on a home by its address text.
    loose = zones.owner_balances(owner, homes[:1], [_owe(lot_label=short.label)], today=_today())
    assert loose[0]["line"] == ""


def test_no_pay_now_for_a_view_only_contact_and_pay_for_an_authorized_one(client, monkeypatch):
    lot = LotFactory()
    make_member(lots=[lot])  # the account the contacts are on
    viewer = _contact(lot, "view_only")
    keys = {t["key"] for t in zones.owner_tasks(viewer)}
    assert "arc" not in keys and "balance" in keys  # only owners ask the ARC
    homes = [{"lot": lot, "balance": 4600, "next": None, "pay_now": "", "pay_ahead": ""}]
    assert zones.owner_balances(viewer, homes, [])[0]["pay_url"] == ""
    html = _page(client, viewer)
    assert 'data-testid="owner-pay-now"' not in html and 'data-testid="owner-balance"' in html
    tasks = {t["key"]: t for t in zones.owner_tasks(viewer)}
    assert tasks["balance"]["title"] == "See my balance"  # cannot pay: no "and pay"
    # With online payments on, a household member (who may pay) reads "and pay";
    # the view-only contact still does not.
    from core import features

    monkeypatch.setattr(features, "enabled", lambda key, request=None: True)
    authorized = _contact(lot, "authorized")
    assert {t["key"]: t for t in zones.owner_tasks(authorized)}["balance"]["title"] == (
        "See my balance and pay"
    )
    assert {t["key"]: t for t in zones.owner_tasks(viewer)}["balance"]["title"] == "See my balance"


def test_a_tenant_gets_no_balance_and_no_arc(client):
    lot = LotFactory()
    make_member(lots=[lot])  # the account the tenant is on
    tenant = _contact(lot, "tenant")
    keys = {t["key"] for t in zones.owner_tasks(tenant)}
    assert "balance" not in keys and "arc" not in keys
    assert {"contact", "help"} <= keys
    html = _page(client, tenant)
    assert 'data-testid="owner-balance"' not in html


def test_feature_toggles_hide_or_change_the_buttons(owner, monkeypatch):
    from core import features

    states = {"owner_help": False, "online_payments": False}
    monkeypatch.setattr(features, "enabled", lambda key, request=None: states.get(key, True))
    tasks = {t["key"]: t for t in zones.owner_tasks(owner)}
    # Help pages off: Get help asks the board instead (Ask the board stays on).
    assert tasks["help"]["url"] == reverse("ask_board")
    # Online payments off: the balance stays, without "and pay".
    assert tasks["balance"]["title"] == "See my balance"
    states["owner_help"] = True
    states["online_payments"] = True
    tasks = {t["key"]: t for t in zones.owner_tasks(owner)}
    assert tasks["help"]["url"] == reverse("help")
    assert tasks["balance"]["title"] == "See my balance and pay"


def test_a_switched_off_page_has_no_button(owner, monkeypatch):
    from core import features

    monkeypatch.setattr(
        features, "url_name_enabled", lambda name, request=None: name != "resolutions"
    )
    assert "decisions" not in {t["key"] for t in zones.owner_tasks(owner)}


def test_no_contact_line_on_the_owner_home_even_when_one_is_recorded(client, owner, monkeypatch):
    """Owner review of the screenshots (2026-12-02): no phone or contact line."""
    from community.models import CommunityProfile

    _items(monkeypatch, [])
    profile = CommunityProfile.get()
    profile.signin_help_contact = "the manager, 555-0100 (demo)"
    profile.save()
    html = _page(client, owner)
    home = html.split('data-testid="owner-home"', 1)[1].split('data-testid="owner-more"', 1)[0]
    assert "555-0100" not in home and "Contact the association" not in home
    assert 'data-testid="owner-contact"' not in html


def test_coming_up_and_latest_news_stay_below_the_five_buttons(client, owner, monkeypatch):
    """Owner review (2026-12-02): Coming up and Latest news on the home, below
    the five buttons, not folded under More; urgent news keeps Urgent."""
    from comms.models import Announcement, Audience

    _items(monkeypatch, [])
    Announcement.objects.create(
        title="Water main break (demo)",
        body="Low pressure today.",
        audience=Audience.MEMBERS,
        urgent=True,
        published_by=owner,
    )
    html = _page(client, owner)
    home = html.split('data-testid="owner-home"', 1)[1].split('data-testid="owner-more"', 1)[0]
    assert home.index('data-testid="owner-tasks"') < home.index('data-testid="home-coming"')
    assert 'data-testid="dash-news"' in home and "Water main break (demo)" in home
    assert '<span class="status tone-danger">Urgent</span>' in home
    # Shown once: not again under More.
    assert (
        html.count('data-testid="home-coming"') == 1 and html.count('data-testid="dash-news"') == 1
    )


def test_need_you_tile_gives_the_time_only_under_about_two_hours(client, board, monkeypatch):
    today = _today()
    short = _board_items()
    _items(monkeypatch, short)
    tiles = _page(client, board, mode="board").split('data-testid="plain-tiles"')[1]
    tiles = tiles.split("</nav>")[0]
    assert " in all" in tiles and 'data-testid="tile-needs-start"' not in tiles
    # Long and some overdue: "Start with the N overdue".
    long = [
        Item("Records requests", f"Answer {n}", "x", f"/r/{n}/", due=today - datetime.timedelta(1))
        for n in range(3)
    ] + [Item("Architectural review", f"Review {n}", "x", f"/a/{n}/") for n in range(8)]
    _items(monkeypatch, long)
    tiles = _page(client, board, mode="board").split('data-testid="plain-tiles"')[1]
    tiles = tiles.split("</nav>")[0]
    assert "Start with the 3 overdue" in tiles and " in all" not in tiles
    # Long and none overdue: "Start with the top 5".
    _items(monkeypatch, [Item("Architectural review", f"R {n}", "x", f"/a/{n}/") for n in range(9)])
    tiles = _page(client, board, mode="board").split('data-testid="plain-tiles"')[1]
    tiles = tiles.split("</nav>")[0]
    assert "Start with the top 5" in tiles and " in all" not in tiles


def test_needs_you_start_text_threshold():
    week = zones.Week(total=0)
    under = [Item("Architectural review", "r", "x", "/a/")] * 7  # 105 minutes
    assert zones.needs_you(week, under, None).start_text == ""
    over = [*under, Item("Architectural review", "r", "x", "/b/")]  # 120 minutes
    assert zones.needs_you(week, over, None).start_text == "Start with the top 5"


def test_former_owner_keeps_the_read_only_records_card(client):
    former = _former_owner()
    html = _page(client, former)
    assert 'data-testid="owner-tasks"' not in html and "read-only" in html


def test_owner_a_never_sees_owner_bs_balance(client, owner):
    other = make_member(lots=[LotFactory(street_address="7 Elsewhere Court")])
    html = _page(client, owner)
    assert "7 Elsewhere Court" not in html
    html = _page(client, other)
    assert "42 Pretend Meadow Lane" not in html


# --- Phone and desktop rendering ---------


def test_phone_and_desktop_words_and_big_tap_targets(client, owner, monkeypatch):
    from pathlib import Path

    _items(monkeypatch, [])
    html = _page(client, owner)
    tasks = _part(html, "owner-tasks")
    # Desktop subtitle and the phone's short one, each shown at its width by CSS.
    assert '<span class="sub hide-narrow">A fence, shed' in tasks
    assert '<span class="sub show-narrow">Fence, shed, paint, trees</span>' in tasks
    css = Path("static/css/site.css").read_text()
    block = css.split("/* ===== Plain-language dashboards", 1)[1].split(
        "/* ===== end of plain-language", 1
    )[0]
    assert ".owner-big-btn { min-height: 52px;" in block
    assert re.search(r"\.owner-task \{[^}]*min-height: 96px", block)
    phone = block.split("@media (max-width: 640px) {", 1)[1]
    assert (
        "min-height: 76px" in phone
        and ".owner-task-grid { grid-template-columns: minmax(0, 1fr);" in phone
    )
    assert ".need-list > li:nth-child(n+4) { display: none; }" in phone


def test_each_mode_draws_its_own_new_part_only(client, board, monkeypatch):
    _items(monkeypatch, _board_items())
    html = _page(client, board)  # the first dashboard of a session: Board Mode only
    assert 'data-testid="plain-tiles"' in zone(html, "board")
    assert 'data-testid="owner-tasks"' not in html
    html = _page(client, board, mode="home")
    assert 'data-testid="owner-tasks"' in zone(html, "home")
    assert 'data-testid="plain-tiles"' not in html


def test_the_owe_item_carries_its_homes_lot_id(monkeypatch):
    """Review BUG-003: the card matches on this id, so it must be set."""
    from types import SimpleNamespace

    from core import my_items
    from core.policy import roles_for
    from ledger import services as ledger

    short = LotFactory(street_address="12 Pretend Oak Lane")
    long = LotFactory(street_address="112 Pretend Oak Lane")
    owner = make_member(lots=[short, long])
    monkeypatch.setattr(
        ledger, "owner_statement", lambda lot_id, since: SimpleNamespace(balance=4600)
    )
    monkeypatch.setattr(ledger, "amount_due", lambda lot_id: SimpleNamespace(due_on=_today()))
    items = my_items._balance_items(owner, roles_for(owner))
    assert {i.lot_id for i in items if i.kind == "owe"} == {short.pk, long.pk}
