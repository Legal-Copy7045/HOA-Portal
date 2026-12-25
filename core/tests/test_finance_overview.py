"""Finance overview and hub tile counts (decision D89).

The owner: "We need a finance section, with a dashboard for all the different
components. The "More Finance" has a icon with (5) in it, but when you click
in, you can't see which section has the 5 items." Every hub tile and every
overview card shows its own waiting count; the menu bubble is their sum."""

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features, navigation
from core.my_items import Item
from ledger import finance_overview

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _entries(response):
    # D-MENUS: a section's overview is its heading's link (navigation.entries).
    return {
        i["name"]: i for s in response.context["nav"]["sections"] for i in navigation.entries(s)
    }


def _fake_items(monkeypatch, items):
    from core import my_items

    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))


FINANCE_ITEMS = [
    Item("Finance", "Refund waiting", "x", "/d/", nav="disbursements"),
    Item("Finance", "Refund 2 waiting", "x", "/d/", nav="disbursements"),
    Item("Finance", "Payment problem", "x", "/o/", nav="online_payments"),
    Item("Invoices", "Invoice PP-1", "x", "/i/"),
    Item("Collections", "Follow up", "x", "/c/"),
    Item("Finance", "Moved entries", "x", "/l/", nav="ledger_home"),
]


def test_overview_cards_carry_their_own_counts_and_the_bubble_is_their_sum(
    client, board, monkeypatch
):
    features.set_feature("online_payments", True, actor=board)
    _fake_items(monkeypatch, FINANCE_ITEMS)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "<h1>Finance overview</h1>" in html
    cards = {c["label"]: c for g in response.context["groups"] for c in g["cards"]}
    assert cards["Disbursements"]["count"] == 2
    assert cards["Online payments"]["count"] == 1
    assert cards["Invoices"]["count"] == 1
    assert cards["Collections"]["count"] == 1
    assert cards["Owner accounts"]["count"] == 1
    total = sum(c["count"] for c in cards.values())
    entry = _entries(response)["finance_overview"]
    assert entry["count"] == total == 6 and entry["current"]
    # The Finance section's own total counts nothing twice.
    finance = next(s for s in response.context["nav"]["sections"] if s["title"] == "Finance")
    assert finance["count"] == 6
    assert html.count('data-testid="card-count"') == 5


def test_finance_menu_is_short_and_more_finance_is_gone(client, board):
    client.force_login(board)
    response = client.get(reverse("home"))
    finance = next(s for s in response.context["nav"]["sections"] if s["title"] == "Finance")
    # D-MENUS: the Finance overview is the section heading's link.
    assert finance["hub"]["label"] == "Finance overview"
    assert [i["label"] for i in finance["items"]] == [
        "Owner accounts",
        "Invoices",
        "Collections",
        "Accounting",
        "Reports",
    ]
    assert client.get(reverse("finance_more"))["Location"] == reverse("finance_overview")
    # Pages that open from the overview mark it current.
    for name in ("budgets", "reserve_plan", "disbursements", "resales"):
        response = client.get(reverse(name))
        if response.status_code != 200:
            continue
        current = [i["label"] for i in _entries(response).values() if i["current"]]
        assert current == ["Finance overview"], name
        crumbs = response.content.decode().split('aria-label="Breadcrumb">')[1].split("</nav>")[0]
        # 0.53.0 WD-016: a resale certificate's breadcrumb is Homes and owners.
        parent = "lot_list" if name == "resales" else "finance_overview"
        assert f'href="{reverse(parent)}"' in crumbs, name


def test_overview_is_role_scoped(client, board):
    features.set_feature("online_payments", True, actor=board)
    features.set_feature("disbursements", True, actor=board)
    client.force_login(board)
    board_cards = {
        c["label"]
        for g in client.get(reverse("finance_overview")).context["groups"]
        for c in g["cards"]
    }
    assert {"Online payments", "Disbursements", "Resale certificates"} <= board_cards
    for role in (Role.MANAGER, Role.AUDITOR):
        user = make_member(roles=[role])
        client.force_login(user)
        response = client.get(reverse("finance_overview"))
        assert response.status_code == 200, role
        labels = {c["label"] for g in response.context["groups"] for c in g["cards"]}
        assert "Online payments" not in labels  # payments.manage is the board's
        groups = navigation.policy.roles_for(user).groups
        for card in finance_overview.CARDS:
            if card.label in labels:
                assert navigation.policy.PERMISSIONS[card.permission] & groups
        html = response.content.decode()
        assert reverse("online_payments") not in html.split("<h1>")[1]
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.ARC_REVIEWER])):
        client.force_login(user)
        assert client.get(reverse("finance_overview")).status_code in (403, 404)
        assert client.get(reverse("finance_more")).status_code in (403, 404)


def test_switched_off_features_leave_the_overview(client, board):
    features.set_feature("disbursements", False, actor=board)
    client.force_login(board)
    labels = {
        c["label"]
        for g in client.get(reverse("finance_overview")).context["groups"]
        for c in g["cards"]
    }
    assert "Disbursements" not in labels


def test_card_labels_are_the_pages_headings(client, board):
    for key in ALL_FINANCE_FEATURES:
        features.set_feature(key, True, actor=board)
    client.force_login(board)
    for card in finance_overview.CARDS:
        response = client.get(reverse(card.url_name))
        assert response.status_code == 200, card.url_name
        html = response.content.decode()
        if card.anchor:  # a section of a page: its heading and anchor
            assert f'id="{card.anchor[1:]}"' in html, card.label
            continue
        assert f"<h1>{card.label}</h1>" in html, card.url_name


ALL_FINANCE_FEATURES = (
    "online_payments",
    "disbursements",
    "reserves",
    "bank_feeds",
    "books",
    "financial_statements",
    "special_assessments",
    "payment_plans",
    "reimbursements",
    "vendor_checks",
    "overdue_interest",
    "cashflow_forecast",
    "capital_projects",
    "insurance_claims",
    "vendor_onboarding",
)


def test_every_old_more_finance_page_is_a_card_and_marks_the_overview(client, board):
    """The 0.40.0 More finance tiles all open from the overview (D89), which
    is current on them, and their My items land on their own cards."""
    for key in ALL_FINANCE_FEATURES:
        features.set_feature(key, True, actor=board)
    old_hub = (
        "reserve_plan",
        "online_payments",
        "disbursements",
        "books_accounts",
        "books_coding",
        "tax_worksheet",
        "special_assessments",
        "payment_plans",
        "reimbursements",
        "vendor_checks",
        "resales",
        "interest",
        "cashflow",
    )
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    urls = {c["url"] for g in response.context["groups"] for c in g["cards"]}
    for name in old_hub:
        assert reverse(name) in urls, name
        assert name in navigation.SUBPAGES["finance_overview"], name
        page = client.get(reverse(name))
        current = [i["label"] for i in _entries(page).values() if i["current"]]
        assert current == ["Finance overview"], name


def test_finance_items_land_on_their_cards(client, board, monkeypatch):
    for key in ALL_FINANCE_FEATURES:
        features.set_feature(key, True, actor=board)
    _fake_items(
        monkeypatch,
        [
            Item("Finance", "Notice", "x", "/s/", nav="special_assessments"),
            Item("Finance", "Low", "x", "/c/", nav="cashflow"),
            Item("Finance", "Approve", "x", "/r/", nav="reimbursements"),
            Item("Collections", "Plan", "x", "/p/", nav="payment_plans"),
            Item("Finance", "Close", "x", "/b/", nav="books_close"),
        ],
    )
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    cards = {c["label"]: c["count"] for g in response.context["groups"] for c in g["cards"]}
    for label in (
        "Special assessments",
        "Cash-flow forecast",
        "Reimbursements",
        "Payment plans",
        "Month and year close",
    ):
        assert cards[label] == 1, label
    assert _entries(response)["finance_overview"]["count"] == sum(cards.values()) == 5


def test_navs_of_finance_items_are_their_pages():
    """No finance item counts toward the retired More finance hub."""
    from pathlib import Path

    from django.conf import settings

    root = Path(settings.BASE_DIR)
    for path in (
        "ledger/special_assessments.py",
        "ledger/cashflow.py",
        "operations/reimbursements.py",
    ):
        assert 'nav="finance_more"' not in (root / path).read_text(), path
    assert 'nav="payment_plans"' in (root / "ledger/payment_plans.py").read_text()


def test_fund_strip_when_the_books_have_a_closed_month(client, board, monkeypatch):
    import datetime

    from ledger.books import close

    features.set_feature("books", True, actor=board)
    monkeypatch.setattr(close, "books_in_use", lambda: True)
    monkeypatch.setattr(
        close,
        "closed_fund_positions",
        lambda: (
            datetime.date(2026, 10, 31),
            {
                "operating": {"cash": 1234500, "balance": 0},
                "reserve": {"cash": 50000, "balance": 0},
            },
        ),
    )
    client.force_login(board)
    html = client.get(reverse("finance_overview")).content.decode()
    assert 'data-testid="fund-card"' in html and "$12,345.00" in html
    assert "From the books, end of October 2026 (closed)" in html
    # D147: before the books start the strip shows the typed figures, so labelled.
    monkeypatch.setattr(close, "books_in_use", lambda: False)
    monkeypatch.setattr(close, "closed_fund_positions", lambda: None)
    html = client.get(reverse("finance_overview")).content.decode()
    assert 'data-testid="fund-card"' in html and "$12,345.00" not in html
    assert "Typed, before the books started" in html


def test_overview_queries_are_bounded(client, board):
    """The cards cost the same however many homes there are (no query per
    home or per card row)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client.force_login(board)
    client.get(reverse("finance_overview"))  # warm caches

    def queries():
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(reverse("finance_overview")).status_code == 200
        return len(ctx.captured_queries)

    few = queries()
    for _ in range(15):
        LotFactory()
    assert queries() <= few + 2
    # The cards themselves: a few queries each (a rule read is one), never one per home.
    from ledger import finance_overview as fo

    request = client.get(reverse("finance_overview")).wsgi_request
    ctx = fo._Context(request)
    for card in fo.CARDS:
        with CaptureQueriesContext(connection) as cq:
            card.figure(ctx)
        assert len(cq.captured_queries) <= 8, card.label


def test_overview_cards_stack_on_phones():
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert "grid-template-columns: repeat(auto-fill, minmax(230px, 1fr))" in css
    assert ".tiles .tile .badge-count" in css


# --- Hub tiles: each shows its own count; the bubble is their sum -------------------------


def test_hub_tiles_show_their_own_counts_and_sum_to_the_bubble(client, board, monkeypatch):
    _fake_items(
        monkeypatch,
        [
            Item("Records retention", "Dispose", "x", "/r/", nav="records_retention"),
            Item("Records retention", "Dispose 2", "x", "/r/", nav="records_retention"),
        ],
    )
    features.set_feature("records_retention", True, actor=board)
    client.force_login(board)
    response = client.get(reverse("settings_hub"))
    # 0.78.0: the board's Settings groups its tiles under headings.
    tiles = {link["name"]: link["count"] for g in response.context["groups"] for link in g["links"]}
    assert tiles.get("records_retention") == 2
    entry = _entries(response)["settings_hub"]
    assert entry["count"] == sum(tiles.values()) + response.context["setup_count"]
    assert 'data-testid="tile-count">2<' in response.content.decode()


def test_every_hub_bubble_equals_its_tiles(rf, board, monkeypatch):
    _fake_items(
        monkeypatch,
        [Item("Records retention", "Dispose", "x", "/r/", nav="records_retention")],
    )
    request = rf.get("/")
    request.user = board
    counts = navigation.waiting_counts(request)
    groups = navigation.policy.roles_for(board).groups
    for hub in navigation.HUBS:
        links = navigation.hub_links(request, hub, groups, counts)
        found = navigation._item(request, groups, hub, hub, "x", navigation.HUB, counts)
        if found is None:
            continue
        item, _children = found
        assert item["count"] == counts.get(hub, 0) + sum(link["count"] for link in links), hub


def test_action_rows_never_touch_the_tiles_below():
    """The dashboard's Record payments received sat on the stat tiles."""
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    row = next(x for x in css.splitlines() if x.startswith(".form-actions + .grid,"))
    for below in (".form-actions + .stat", ".form-actions + .card", ".quick-row + .grid"):
        assert f"{below}," in row and "margin-top: 1rem" in row
    js = (Path(settings.BASE_DIR) / "regression/walkthrough.js").read_text()
    assert "buttons and boxes do not overlap or touch" in js


def test_historic_data_and_insights_cards_link_for_the_board_not_owners(client, board):
    # The owner asked where to import the finances: the Historic data page
    # (D129) and Finance insights (D130) are cards on the Finance overview.
    from ledger.tests import historic_helpers as h
    from operations.models import ExpenseCategory

    client.force_login(board)
    html = client.get(reverse("finance_overview")).content.decode()
    assert f'href="{reverse("historic_import")}"' in html
    assert f'href="{reverse("finance_insights")}"' in html
    assert "Bring in the figures from before the portal (management company reports)." in html
    # After an import: the history and the last import's summary.
    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    batch = h.import_package(h.quarter(), "2026-07", "2026-09", board)
    response = client.get(reverse("finance_overview"))
    cards = {c["label"]: c for g in response.context["groups"] for c in g["cards"]}
    status = cards["Historic data"]["status"]
    assert status.startswith("History to September 2026, unaudited; last import ")
    assert f"(2026-07 to 2026-09, {batch.counts['new']} new rows)" in status
    # Switched off, the card goes.
    features.set_feature("historic_import", False, actor=board)
    html = client.get(reverse("finance_overview")).content.decode()
    assert f'href="{reverse("historic_import")}"' not in html
    # An owner gets neither card (no Finance overview, no historic pages).
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    response = client.get(reverse("finance_overview"))
    page = response.content.decode()
    assert f'href="{reverse("historic_import")}"' not in page
    assert f'href="{reverse("finance_insights")}"' not in page
    assert client.get(reverse("historic_import")).status_code in (403, 404)


# --- Layout (owner 2026-11-30: "the layout is a bit all over the place") -----------------


def test_each_section_is_one_band_of_figures_and_a_list_of_pages(client):
    import re

    board = make_member(board=True)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    html = response.content.decode()
    sections = html.split('data-testid="finance-section"')[1:]
    assert sections
    for chunk in sections:
        chunk = chunk.split("</section>", 1)[0]
        # The pages are a list (one row each), never loose tiles.
        assert 'class="tiles finance-cards"' not in chunk
        if 'data-testid="finance-card"' in chunk:
            assert 'class="finance-links"' in chunk
        # The figures are one row whose columns match how many there are.
        m = re.search(r'finance-figures fig-cols-(\d)[^"]*"[^>]*data-figures="(\d+)"', chunk)
        if m:
            cols, n = int(m[1]), int(m[2])
            assert cols == (n if n <= 4 else (4 if n % 4 == 0 else 3))
            assert len(re.findall(r'class="stat[ "]', chunk)) == n
    # "What's left so far" is a figure of its band, not a loose paragraph.
    assert '<p class="finance-working"' not in html
    for g in response.context["groups"]:
        if g["working"]:
            assert g["figure_count"] == len(g["tiles"]) + 1


def test_my_reimbursements_is_listed_with_what_we_owe(client):
    board = make_member(board=True)
    client.force_login(board)
    html = client.get(reverse("finance_overview")).content.decode()
    owe = html.split('id="fo-what-we-owe"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="my-reimbursements-link"' in owe
    head = html.split('class="page-head"', 1)[1].split("<section", 1)[0]
    assert "my-reimbursements-link" not in head


# --- WD-BOARD-006 (0.68.0): what to decide this month leads; sections fold on a phone ----------


def test_decide_this_month_leads_with_at_most_five_most_urgent_first(client, board, monkeypatch):
    import datetime

    from django.utils import timezone

    today = timezone.localdate()
    items = (
        [
            Item(
                "Invoices",
                f"Invoice later {n}",
                "x",
                "/i/",
                due=today + datetime.timedelta(days=90),
            )
            for n in range(2)
        ]
        + [Item("Invoices", f"Invoice waiting {n}", "x", "/i/") for n in range(5)]
        + [
            Item(
                "Collections", "Overdue hearing", "x", "/c/", due=today - datetime.timedelta(days=1)
            ),
            # Not a finance page's item: never listed here.
            Item("Requests", "A homeowner question", "x", "/r/", nav="requests"),
        ]
    )
    _fake_items(monkeypatch, items)
    client.force_login(board)
    response = client.get(reverse("finance_overview"))
    html = response.content.decode()
    decide = response.context["decide"]
    titles = [i.title for i in decide["items"]]
    assert len(titles) == 5 and titles[0] == "Overdue hearing"
    assert "A homeowner question" not in titles
    assert not any(t.startswith("Invoice later") for t in titles)  # due after this month
    assert decide["total"] == 6 and decide["more"] == 1
    assert html.index('data-testid="finance-decide"') < html.index('data-testid="finance-section"')
    assert "1 more in My items" in html
    # Every section folds behind its heading; closed on a phone by app.js.
    assert html.count('<details class="collapsible finance-fold" open data-collapse-narrow>') == (
        len(response.context["groups"])
    )


def test_decide_this_month_absent_when_nothing_waits(client, board, monkeypatch):
    _fake_items(monkeypatch, [])
    client.force_login(board)
    html = client.get(reverse("finance_overview")).content.decode()
    assert 'data-testid="finance-decide"' not in html


def test_decide_this_month_lists_only_what_this_person_may_open(client, monkeypatch):
    """The list is the person's own My items: an auditor (read-only) is shown
    no approvals, and an owner cannot open the page at all."""
    auditor = make_member(roles=[Role.AUDITOR])
    client.force_login(auditor)
    response = client.get(reverse("finance_overview"))
    assert response.status_code == 200
    assert all("approval" not in i.detail.lower() for i in response.context["decide"]["items"])
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("finance_overview")).status_code in (403, 404)
