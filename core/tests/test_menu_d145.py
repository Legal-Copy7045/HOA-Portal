"""D145 (owner 2026-11-30): the board's sidebar by section, each work section
with its overview listing every page as a tile with its count, only the most
common pages in the sidebar; and the phone bar by role."""

import re

import pytest
from django.urls import reverse
from django.utils.html import escape

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features, navigation, policy
from core.my_items import Item
from core.tests.test_nav_streamline import _draw, role_users

pytestmark = pytest.mark.django_db

# Every sidebar entry of 0.53.0's work sections: (label, url name, permission).
OLD_WORK_ENTRIES = [
    ("Inbox", "inbox", "request.manage"),  # D179: was Owner questions and problems
    ("Architectural review", "arc_list", "arc.view_all"),
    ("Violations", "violations", "violation.view_all"),
    ("Records requests", "records_requests", "records_request.manage"),
    ("Tasks and deadlines", "tasks", "task.manage"),
    ("People", "people", "person.manage"),
    ("Homes and owners", "lot_list", "lot.view_all"),
    ("Paper mail", "paper_mail", "mail.print"),
    ("Signatures", "signatures", "esign.view"),
    ("Board agenda", "board_agenda", "agenda.view"),
    ("Manage voting", "voting_manage", ("vote.manage", "survey.manage")),
    ("Announcements", "announcements?manage=1", "announcement.publish"),
    ("Calendar", "calendar?manage=1", "meeting.manage"),
    ("Documents", "documents?manage=1", "document.manage"),
    ("Review moderation", "vendor_review_moderation", "vendor_review.queue"),
    ("Annual Board Letter", "presidents_letters", "letter.manage"),
    ("Work orders", "work_orders", "finance.view"),
    ("Vendors", "vendors", "finance.view"),
    ("Contracts", "contracts", "finance.view"),
    ("Renewals", "renewals", "renewals.view"),
    ("Capital projects", "capital_projects", "capital_project.view"),
    ("Insurance claims", "insurance_claims", "insurance.view"),
    ("Finance overview", "finance_overview", "finance.view"),
    ("Owner accounts", "ledger_home", "finance.view"),
    ("Invoices", "invoices", "finance.view"),
    ("Collections", "collections", "finance.view"),
    ("Accounting", "accounting", "finance.view"),
    ("Reports", "reports", "reports.view"),
]
OPTIONAL = ("vendor_reviews", "capital_projects", "insurance_claims")


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _board_mode(client, user):
    client.force_login(user)
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    return client.get(reverse("home")).context["nav"]


def test_the_board_sidebar_groups(client, board):
    for key in OPTIONAL:
        features.set_feature(key, True, actor=board)
    nav = _board_mode(client, board)
    # 0.84.0: a board member's Settings is drawn after Community (tail_sections).
    drawn = nav["work_sections"] + nav["tail_sections"]
    got = {s["title"]: [i["label"] for i in s["items"]] for s in drawn}
    # D-MENUS: each overview is its section heading's link, not a row.
    heads = {s["title"]: (s["hub"] or {}).get("name") for s in drawn}
    assert heads == {
        "Association": "association_hub",
        "Publish & decide": "publish_hub",
        "Property & vendors": "property_hub",
        "Finance": "finance_overview",
        # 0.78.0: Settings is its heading's own link (was Admin).
        "Settings": "settings_hub",
    }
    assert got == {
        "Association": [
            "Inbox",  # D179
            "ARC review queue",
            "Violations",
            "Tasks and deadlines",
            "Homes and owners",
            "Invitations",
            "People",
            "Records requests",
            "Committees",
        ],
        # 0.78.0: the board's side of a shared page reads "Manage …".
        "Publish & decide": [
            "Board agenda",
            "Votes and surveys",
            "Announcements",
            "Board letters",
            "Signatures",
            "Calendar",
            "Documents",
            "Resolutions and policies",
        ],
        "Property & vendors": [
            "Work orders",
            "Inspections & upkeep",  # D-INSPECT
            "Vendors",
            "Contracts",
        ],
        "Finance": [
            "Owner accounts",
            "Invoices",
            "Collections",
            "Accounting",
            "Reports",
        ],
        "Settings": [],
    }
    labels = [i["label"] for s in nav["sections"] for i in s["items"]]
    # 0.84.0: no "Manage " prefix anywhere in the menu.
    assert not [label for label in labels if label.startswith("Manage ")]
    # Board letters and Signatures are tiles of Publish & decide, not Association.
    moved = {"board_letters", "signatures"}
    tiles = {
        hub: {link["name"] for link in client.get(reverse(hub)).context["links"]}
        for hub in ("publish_hub", "association_hub")
    }
    assert moved <= tiles["publish_hub"] and not moved & tiles["association_hub"]


def test_every_page_once_in_a_menu_is_still_reachable(client, board):
    """Every work page of 0.53.0's menu that a role could open is in that
    role's sidebar or on an overview its sidebar offers."""
    for key in OPTIONAL:
        features.set_feature(key, True, actor=board)
    missing = []
    users = role_users(board)
    users["officer"] = board
    for role, user in users.items():
        groups = policy.roles_for(user).groups
        reachable: set[str] = set()
        for _mode, response in _draw(client, user):
            request = response.wsgi_request
            for s in response.context["nav"]["sections"]:
                for item in navigation.entries(s):
                    reachable.add(item["url"])
                    # A tab of the entry's page (Records requests on Requests).
                    reachable.update(
                        navigation._url(n) for n in navigation.SUBPAGES.get(item["name"], [])
                    )
                    for hub in navigation.SECTION_HUBS:
                        if item["name"] == hub:
                            page = client.get(item["url"])
                            assert page.status_code == 200, (role, hub)
                            reachable.update(
                                link["url"] for link in navigation.section_hub_links(request, hub)
                            )
        for label, name, permission in OLD_WORK_ENTRIES:
            if not navigation.allowed(groups, permission):
                continue
            if not features.url_name_enabled(name.partition("?")[0]):
                continue
            url = navigation._url(name)
            if url not in reachable:
                missing.append((role, label))
    assert not missing, missing


def test_overviews_list_every_page_with_counts_and_the_bubble_is_their_sum(
    client, board, monkeypatch
):
    from core import my_items

    items = [
        Item("People", "Seat ends", "x", "/p/", nav="people"),
        Item("Requests", "Reply", "x", "/r/", nav="inbox"),
        Item("Paper mail", "Print", "x", "/m/", nav="paper_mail"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    # D200 (0.90.0): the Inbox entry counts "Needs reply" (here one waiting
    # question), never the My items rows filed under it.
    from comms import inbox_list

    monkeypatch.setattr(inbox_list, "sidebar_count", lambda user, request=None: 1)
    nav = _board_mode(client, board)
    association = next(s for s in nav["sections"] if s["title"] == "Association")
    overview = association["hub"]
    assert overview["name"] == "association_hub" and overview["count"] == 3
    requests = next(i for i in association["items"] if i["name"] == "inbox")
    assert requests["count"] == 1
    assert association["count"] == 3  # each item once
    page = client.get(reverse("association_hub"))
    html = page.content.decode()
    assert "<h1>Association overview</h1>" in html
    tiles = {link["label"]: link["count"] for link in page.context["links"]}
    assert tiles["People"] == 1 and tiles["Inbox"] == 1 and tiles["Paper mail"] == 1
    assert sum(tiles.values()) == overview["count"]
    assert html.count('data-testid="tile-count"') == 3


def test_rare_pages_mark_their_overview_current(client, board):
    _board_mode(client, board)
    for name, hub in (
        ("paper_mail", "Association overview"),
        ("presidents_letters", "Publish & decide overview"),
        ("renewals", "Property & vendors overview"),
    ):
        nav = client.get(reverse(name)).context["nav"]
        current = [
            i["label"] for s in nav["sections"] for i in navigation.entries(s) if i["current"]
        ]
        assert current == [hub], name
    # Surveys filter the board's voting list: Votes and surveys stays current.
    nav = client.get(reverse("voting_manage") + "?type=surveys").context["nav"]
    current = [i["label"] for s in nav["sections"] for i in s["items"] if i["current"]]
    assert current == ["Votes and surveys"]


def test_headings_match_the_new_labels(client, board):
    client.force_login(board)
    html = client.get(reverse("voting_manage")).content.decode()
    assert "<h1>Votes and surveys</h1>" in html
    surveys = client.get(reverse("voting_manage") + "?type=surveys").content.decode()
    assert "<h1>Surveys</h1>" in surveys
    for hub in navigation.SECTION_HUBS:
        page = client.get(reverse(hub)).content.decode()
        assert f"<h1>{escape(navigation.SECTION_HUBS[hub][0])} overview</h1>" in page


def test_the_manager_follows_the_groups_without_decide_entries(client):
    manager = make_member(roles=[Role.MANAGER])
    client.force_login(manager)
    nav = client.get(reverse("home")).context["nav"]
    titles = [s["title"] for s in nav["work_sections"]]
    assert titles == [
        "Association",
        "Publish & decide",
        "Property & vendors",
        "Finance",
        "Settings",
    ]
    names = {i["name"] for s in nav["sections"] for i in s["items"]}
    assert "voting_manage" not in names  # the manager reads Votes and surveys, never manages
    tiles = {link["name"] for link in client.get(reverse("publish_hub")).context["links"]}
    assert "voting_manage" not in tiles and "presidents_letters" not in tiles
    assert "voting_manage?type=surveys" not in tiles


def test_an_arc_reviewer_gets_no_overview_for_one_page(client):
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    client.force_login(reviewer)
    nav = client.get(reverse("home")).context["nav"]
    association = next(s for s in nav["sections"] if s["title"] == "Association")
    assert [i["label"] for i in association["items"]] == ["ARC review queue"]
    assert client.get(reverse("association_hub")).status_code == 200  # still opens
    assert client.get(reverse("publish_hub")).status_code == 403


def test_overviews_refuse_owners(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for hub in navigation.SECTION_HUBS:
        assert client.get(reverse(hub)).status_code == 403, hub


# --- The phone bar by role -----------------------------------------------------------------


def _tabs(client, user, mode=None):
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    return client.get(reverse("home")).context["nav"]["tabbar"]


def test_phone_bar_per_role(client, board):
    users = role_users(board)
    labels = {role: [t["label"] for t in _tabs(client, u)] for role, u in users.items()}
    assert labels["owner"] == ["Dashboard", "Pay", "Votes"]
    assert labels["authorized"] == ["Dashboard", "Pay", "Votes"]
    assert labels["view_only"] == ["Dashboard", "My account", "Votes"]
    assert labels["arc_reviewer"] == ["Dashboard", "My items", "ARC"]
    # Everyone else keeps today's bar.
    assert labels["manager"] == ["Dashboard", "My items", "Inbox"]  # D179
    assert labels["auditor"] == ["Dashboard", "Reports", "Accounting"]
    assert labels["tenant"][0] == "Dashboard"
    assert [t["label"] for t in _tabs(client, board, "board")] == [
        "Dashboard",
        "My items",
        "Finance",
    ]
    assert [t["label"] for t in _tabs(client, board, "home")] == ["Dashboard", "Pay", "Votes"]
    # The sidebar keeps the pages' own names.
    nav = client.get(reverse("home")).context["nav"]
    assert "My account" in [i["label"] for s in nav["sections"] for i in s["items"]]


def test_pay_opens_the_make_a_payment_panel(client, monkeypatch):
    from core import my_items
    from payments import hub

    lot = LotFactory()
    owner = make_member(lots=[lot])
    tab = next(t for t in _tabs(client, owner) if t["label"] == "Pay")
    assert tab["url"] == reverse("my_account")  # online payments off: My account
    monkeypatch.setattr(my_items, "_payable_online", lambda user: frozenset({lot.pk}))
    tab = next(t for t in _tabs(client, owner) if t["label"] == "Pay")
    assert tab["url"] == hub.option_url(lot.pk, hub.PAY)
    html = client.get(reverse("home")).content.decode()
    bar = html.split('class="tabbar"', 1)[1].split("</nav>", 1)[0]
    assert re.search(r"<span>Pay</span>", bar)


def test_tabs_are_44px_tap_targets():
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    rule = css.split(".tabbar a, .tabbar button {", 1)[1].split("}", 1)[0]
    height = re.search(r"min-height:\s*(?:(\d+)px|var\((--[a-z-]+)\))", rule)
    px = height.group(1) or re.search(height.group(2) + r":\s*(\d+)px", css).group(1)
    assert int(px) >= 44  # the tab bar's height token (0.61.0) counts too
