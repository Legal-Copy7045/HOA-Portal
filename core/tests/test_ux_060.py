"""Owner-reported UI fixes and the approved dashboard (owner, 2026-12-02).

1. What you need to do: whatever is counted is listed (the Getting started
   step is a row), never "all caught up" beside a count.
2. Coming up shows once (the hub card, not again under More).
3. A filter pill's count sits after its label with a gap.
4. Budget and money's headline tiles are siblings, not nested.
5. Budget and money has one budget-against-actual view (history and books).
7. Every count of waiting items equals the rows My items lists.
8. The approved dashboard: a tag per step, one solid button per list,
   Money at a glance's four sibling cards and the surplus worked out.
Fictional data only."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.my_items import Item

pytestmark = pytest.mark.django_db

CSS = Path("static/css/site.css").read_text()


def _get(client, user, url="/", mode=None) -> str:
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def _section(html: str, testid: str) -> str:
    return html.split(f'data-testid="{testid}"', 1)[1].split("</section>", 1)[0]


# --- 1. What you need to do: counted = listed ---------------------------------------------


def test_the_getting_started_step_is_a_row_with_its_count(client, monkeypatch):
    """The owner's screenshot: "1 thing to do", a count pill "1", yet "all
    caught up" with Finish setting up as a separate card."""
    owner = make_member(lots=[LotFactory(street_address="100 Pretend Hollow Court")])
    from community import checklist

    found = checklist.for_user(owner)
    if found is None:
        pytest.skip("no checklist for this login")
    item = Item(
        "My home",
        "Finish getting started",
        "x",
        reverse("getting_started"),
        side=my_items.HOME,
    )
    monkeypatch.setattr(my_items, "items_for", lambda user: [item])
    monkeypatch.setattr(checklist, "for_dashboard", lambda user, request=None: found)
    html = _get(client, owner)
    card = _section(html, "what-you-need")
    assert 'data-testid="caught-up"' not in card
    assert 'data-testid="what-you-need-count"' in card
    # Owner 2026-12-03: the only step is For you to do's top step; owner 2026-12-21:
    # "Finish setting up · N left" with Open, Not now and Don't show again.
    assert card.count('data-testid="owner-banner"') == 1
    assert card.count('data-testid="home-step"') == 0
    assert "Finish setting up · " in card and ">Open<" in card
    assert 'data-testid="checklist-links"' in card and 'data-testid="checklist-snooze"' in card
    # The separate Finish setting up card is not drawn beside it.
    assert 'id="getting-started"' not in html
    # Owner 2026-12-03: the card sits above the task buttons; More has no count.
    assert "to do)" not in html


def test_never_all_caught_up_beside_a_count():
    text = Path("templates/partials/dash_hub_board.html").read_text()
    assert "steps-elsewhere" in text.split('data-testid="caught-up"')[0]
    # The homeowner home (owner 2026-12-03): no caught-up line at all; the card
    # is drawn only with a count, and rows or the steps-elsewhere line fill it.
    home = Path("templates/partials/dash_hub_home.html").read_text()
    assert 'data-testid="caught-up"' not in home and "caught up</p>" not in home
    card = home.split('id="todos"')[0].rsplit("\n", 1)[1]
    assert card.startswith("{% if s.total %}<section")
    assert "steps-elsewhere" in home


# --- 2. Coming up once ----------------------------------------------------------------------


def test_coming_up_shows_once_for_an_owner_and_a_board_member_with_a_home(client):
    owner = make_member(lots=[LotFactory()])
    assert _get(client, owner).count(">Coming up</h2>") == 1
    board = make_member(board=True, lots=[LotFactory()])
    html = _get(client, board)  # one mode at a time (0.69.0): Board Mode's
    assert html.count(">Coming up</h2>") == 0
    client.post(reverse("ui_mode"), {"mode": "home", "next": "/"})
    assert _get(client, board).count(">Coming up</h2>") == 1


# --- 3. Pill counts ---------------------------------------------------------------------------


def test_a_pill_count_sits_after_its_label():
    assert ".filters a, .subnav a { gap: .4rem; white-space: nowrap; }" in CSS
    assert ".filters a > .badge" in CSS and "flex: none; margin: 0;" in CSS


# --- 4. and 5. Budget and money ---------------------------------------------------------------


class _Tree(HTMLParser):
    """Where each data-testid sits: its ancestors' data-testids."""

    VOID = {"br", "img", "input", "meta", "link", "hr", "source", "wbr", "area", "col"}

    def __init__(self):
        super().__init__()
        self.stack: list[tuple[str, str]] = []
        self.parents: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        testid = dict(attrs).get("data-testid", "")
        if testid:
            self.parents.setdefault(testid, [t for _tag, t in self.stack if t])
        self.stack.append((tag, testid))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return


def _tree(html: str) -> _Tree:
    tree = _Tree()
    tree.feed(html)
    return tree


from ledger.tests import test_historic_budgets as world  # noqa: E402

w = world.w
today = world.today


def test_money_tiles_are_siblings_not_nested(client, w):
    html = _get(client, w["owner"], reverse("owner_budget"))
    tree = _tree(html)
    for testid in ("tile-operating", "tile-reserve", "surplus-tile"):
        assert testid in tree.parents, testid
        parents = tree.parents[testid]
        assert parents[-1] == "money-tiles", (testid, parents)
        assert not {"tile-operating", "tile-reserve", "surplus-tile"} & set(parents), testid


def test_budget_and_money_has_one_budget_against_actual_with_the_basis_once(client, w):
    html = _get(client, w["owner"], reverse("owner_budget"))
    # One comparison, from the imported history and the books (budget_progress).
    assert html.count('data-testid="budget-progress"') == 1
    # The money part's spending table leaves the operating lines to it.
    assert 'data-testid="spend-group-operating"' not in html
    assert 'data-testid="spend-see-budget"' in html
    # Where the figures come from, once.
    assert html.count('id="basis-line"') <= 1
    assert html.count('data-testid="progress-unaudited"') == 0


def test_the_surplus_working_is_a_two_column_sum(client, w):
    html = _get(client, w["owner"], reverse("owner_budget"))
    work = html.split('data-testid="surplus-working"', 1)[1].split("</dl>", 1)[0]
    # Each label and its amount in one row of the sum; "less" rows with a minus sign.
    assert re.search(r"<dt>Operating income</dt><dd[^>]*>\$", work)
    assert re.search(r"<dt>less operating expenses</dt><dd[^>]*>\u2212\$", work)
    assert '<dt class="total">' in work and '<dd class="total"' in work
    assert ".surplus-sum { display: grid; grid-template-columns: minmax(0, 1fr) auto;" in CSS
    assert 'data-testid="working-period"' in html
    assert "(imported lines" not in html


# --- 7. Counts equal listed rows ------------------------------------------------------------


def _badge(html: str) -> int:
    m = re.search(r'href="/my-items/"[^>]*>.*?<span class="badge-count[^"]*">(\d+)', html, re.S)
    return int(m.group(1)) if m else 0


def _pill(html: str, side: str) -> int:
    m = re.search(rf'data-testid="mode-count-{side}">(\d+)', html)
    return int(m.group(1)) if m else 0


def _header(html: str, key: str) -> int:
    m = re.search(rf'data-testid="part-{key}-count">(\d+)', html)
    return int(m.group(1)) if m else 0


def _rows(html: str, key: str) -> int:
    part = html.split(f'id="part-{key}"', 1)[1]
    other = "home" if key == "board" else "board"
    part = part.split(f'id="part-{other}"', 1)[0]
    return part.count('<li class="todo">')


def _assert_counts_match(client, user):
    # b067: in a mode the menu badge and My items count the mode's side, the
    # same number as that segment of the switch; "Both" lists the two sides.
    html = _get(client, user, reverse("my_items"))
    board, home = _pill(html, "board"), _pill(html, "home")
    mode = re.search(r'data-ui-mode="(board|home)"', html).group(1)
    here = board if mode == "board" else home
    assert _badge(html) == here
    assert html.count('<li class="todo">') == here
    html = _get(client, user, reverse("my_items") + "?side=all")
    assert (_pill(html, "board"), _pill(html, "home")) == (board, home)
    for key, pill in (("board", board), ("home", home)):
        assert _header(html, key) == pill, key
        assert _rows(html, key) == pill, key
    # Every group with a count lists that many rows.
    for group in html.split('data-testid="my-items-group"')[1:]:
        count = int(re.search(r'class="badge-count">(\d+)', group).group(1))
        body = group.split("</details>", 1)[0] if "more-items" not in group else group
        assert body.count('<li class="todo">') >= min(count, 4)


def _seed(settings, dataset):
    import io

    from django.core.management import call_command

    settings.SEED_DEMO_ALLOWED = True
    call_command("seed_demo", dataset=dataset, stdout=io.StringIO())


def test_counts_match_rows_for_the_demo_board_member(client, settings):
    from community.models import Ownership, Person
    from core.scoping import system_access

    _seed(settings, "oak_creek")
    with system_access("t"):
        owners = Ownership.objects.active().values("person_id")
        person = (
            Person.objects.filter(board_seats__isnull=False, user__isnull=False, pk__in=owners)
            .select_related("user")
            .first()
        )
    from community.tests.factories import enroll_totp

    enroll_totp(person.user)  # a demo login has no second factor until set up
    _assert_counts_match(client, person.user)


def test_counts_match_rows_in_a_fresh_setup_mode_community(client, settings):
    from community import services
    from community.models import Lot, Person
    from community.tests.factories import days_ago
    from core import setup_mode
    from core.policy import SYSTEM
    from core.scoping import system_access

    _seed(settings, "fresh_start")
    if not setup_mode.on():
        setup_mode.start(reason="fresh install")
    assert setup_mode.on()
    board = make_member(board=True)
    with system_access("t"):
        lot = Lot.objects.order_by("number").first()
    services.record_ownership(
        person=Person.objects.unscoped("t").get(user=board),
        lot=lot,
        start_date=days_ago(5),
        actor=SYSTEM,
    )
    _assert_counts_match(client, board)


def test_setup_warnings_are_rows_in_their_own_group(client, monkeypatch):
    board = make_member(board=True)
    items = [
        Item("Setup", "Finish the Setup guide: 3 steps left", "Settings", "/board/setup/"),
        Item("Board agenda", "Consider a surplus distribution", "x", "/board/agenda/1/"),
        Item("Vendors", "Renew a contract", "x", "/board/vendors/1/"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    html = _get(client, board, reverse("my_items"))
    assert html.count('<li class="todo">') == 3
    assert 'data-kind="Setup"' in html
    # A short page opens every group, so each count sits over its rows.
    assert html.count('data-testid="my-items-group" data-kind') == 3
    assert len(re.findall(r'data-testid="my-items-group" data-kind="[^"]+" open', html)) == 3


# --- 8. The approved dashboard ------------------------------------------------------------


def test_one_solid_button_per_list_and_a_tag_per_step(client, monkeypatch):
    import datetime

    from django.utils import timezone

    owner = make_member(lots=[LotFactory()])
    today = timezone.localdate()
    items = [
        Item(
            "Voting",
            "Vote: budget",
            "closes soon",
            "/votes/1/",
            side="home",
            due=today + datetime.timedelta(days=3),
        ),
        Item(
            "Voting",
            "Vote: chickens",
            "x",
            "/votes/2/",
            side="home",
            due=today - datetime.timedelta(days=2),
        ),
        Item("Owner requests", "Reply", "x", "/requests/1/", side="home"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    card = _section(_get(client, owner), "what-you-need")
    assert card.count("data-primary") == 1
    # Owner 2026-12-03: the overdue step leads as the top step with the one
    # solid button and when it was due; the rest are rows with a tag each.
    top = card.split('data-testid="owner-banner"', 1)[1].split("</div>\n  ", 1)[0]
    assert "Vote: chickens" in card.split('data-testid="owner-banner"', 1)[1].split("<ol", 1)[0]
    assert "It was due" in card.split("<ol", 1)[0] and top
    assert card.count('data-testid="step-tag"') == 2
    assert "Vote: chickens" not in card.split("<ol", 1)[1]
    assert "btn danger" not in card and "step-action danger" not in card


def test_step_tags_share_one_width_and_shrink_on_phones():
    assert ".step-tag { flex: none; box-sizing: border-box; width: 8.5rem;" in CSS
    assert "text-align: center;" in CSS.split(".step-tag {", 1)[1].split("}", 1)[0]
    phone = CSS.split("/* The approved dashboard (owner, 2026-12-02", 1)[1]
    assert ".hub-step .step-tag { order: -1; width: auto; white-space: nowrap; }" in phone


def test_money_at_a_glance_cards_are_siblings(client):
    board = make_member(board=True)
    html = _get(client, board)
    if 'data-testid="money-glance"' not in html:
        pytest.skip("no finance view")
    tree = _tree(html)
    for testid in ("glance-operating", "glance-reserve", "glance-owed"):
        assert tree.parents[testid][-1] == "money-cards", testid
    assert html.count('data-testid="glance-source"') == 1


def test_since_your_last_visit_sits_beside_needs_you():
    # Plain-language dashboards (D-PLAIN, owner 2026-12-02): New since sits in
    # the column beside Needs you, under Waiting on someone else.
    hub = Path("templates/partials/dash_hub_board.html").read_text()
    aside = hub.split('<div class="plain-aside">', 1)[1].split("\n</div>\n</div>", 1)[0]
    assert 'data-testid="waiting-on-others"' in aside and 'data-testid="since-last-visit"' in aside


def test_the_manager_sees_the_same_hub(client):
    manager = make_member(roles=[Role.MANAGER])
    assert 'data-testid="next-steps"' in _get(client, manager)


def test_every_step_has_a_tag_and_owed_money_says_pay(client, monkeypatch):
    """Owner 2026-12-02: no row without a tag (the titles line up); the owed
    row's button is Pay to the payment panel when it can be paid online."""
    owner = make_member(lots=[LotFactory()])
    items = [
        Item("My home", "Choose how to get official notices", "x", "/n/", side="home"),
        Item("Sign-in and security", "Add a backup", "x", "/s/", side="home"),
        Item("Somewhere new", "Odd one", "x", "/o/", side="home"),
        Item(
            "My account",
            "$46.00 due for 1 Test Way",
            "x",
            "/finance/my-account/",
            side="home",
            kind="owe",
            pay_url="/finance/my-account/?pay=1",
        ),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    card = _section(_get(client, owner), "what-you-need")
    # Owner 2026-12-03: the top step, then the other three as rows with a tag each.
    assert card.count('data-testid="owner-banner"') == 1
    rows = re.split(r'data-testid="home-step(?:-more)?"', card)[1:]
    assert len(rows) == 3 and all('data-testid="step-tag"' in r.split("</li>")[0] for r in rows)
    # Money owed is always the top step (owner 2026-12-03): its button is
    # Pay now to the payment panel.
    banner = card.split('data-testid="owner-banner"', 1)[1].split('<ol class="owner-todo-rows">')[0]
    assert "$46.00" in banner
    assert 'href="/finance/my-account/?pay=1"' in banner and ">Pay now</a>" in banner


# --- One source for the year against its budget (owner, 2026-12-02) -----------------------


def test_months_without_history_or_books_read_the_ledger(monkeypatch):
    import datetime

    from ledger import insights
    from ledger import services as ledger_services
    from ledger.models import Budget, BudgetLine, BudgetStatus
    from operations.models import ExpenseCategory

    category, _ = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    budget = Budget.objects.create(fiscal_year=2026, status=BudgetStatus.DRAFT)
    line = BudgetLine.objects.create(
        budget=budget, kind="expense", name="Lawn care", category=category, annual_cents=120000
    )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    budget.refresh_from_db()
    # No history, no books.
    monkeypatch.setattr(insights, "historic_months", lambda: {})
    monkeypatch.setattr(insights, "live_total", lambda first, last: None)
    monkeypatch.setattr(
        ledger_services,
        "budget_vs_actual",
        lambda b: {"months": [], "rows": [{"line": line, "actual": [5000] * 12}]},
    )
    today = datetime.date(2026, 4, 15)  # January to March have ended
    progress = insights.budget_progress(2026, today)
    assert progress["totals"]["expense"]["actual"] == 3 * 5000  # never $0
    assert len(progress["ledger_months"]) == 3


def test_finance_overview_and_budget_and_money_show_the_same_year(client, w):
    from django.utils.html import escape

    from core.money import format_cents
    from ledger import insights

    world._portal_budget(2026)
    progress = insights.budget_progress(insights.current_year())
    totals = progress["totals"]
    client.force_login(w["board"])
    response = client.get(reverse("finance_overview"))
    year = next(g for g in response.context["groups"] if g["title"] == "How the year is going")
    assert year["working"]["income"] == totals["income"]["actual"]
    assert year["working"]["spend"] == totals["expense"]["actual"]
    assert year["working"]["reserve"] == totals["reserve"]["actual"]
    page = _get(client, w["owner"], reverse("owner_budget"))
    assert escape(format_cents(totals["expense"]["actual"])) in page
