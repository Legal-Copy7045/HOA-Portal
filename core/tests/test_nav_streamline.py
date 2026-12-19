"""Navigation streamlining (owner-approved 2026-11-26): section names, the
sidebar per role, one-page hubs, Board overview folded into My items, Preview
as owner, the sysadmin home and the owner dashboard."""

from unittest import mock

import pytest
from django.urls import reverse

from community import services
from community.models import Account, BoardSeat, Ownership, Person, Role
from community.tests.factories import LotFactory, UserFactory, days_ago, enroll_totp, make_member
from core import navigation
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _contact(lot, kind):
    """A login on lot's account as an authorized, view-only or tenant contact."""
    user = UserFactory()
    person = services.record_person(display_name=f"{kind} person", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    person.refresh_from_db()
    enroll_totp(user)
    services.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


def _former_owner():
    user = make_member(lots=[LotFactory()])
    with system_access("test"):
        ownership = Ownership.objects.get(person__user=user)
    services.end_ownership(ownership, end_date=days_ago(1), actor=SYSTEM)
    return user


def role_users(board) -> dict:
    """One login per role (board passed in, so tests can reuse theirs)."""
    lot = LotFactory()
    owner = make_member(lots=[lot])
    return {
        "owner": owner,
        "authorized": _contact(lot, "authorized"),
        "view_only": _contact(lot, "view_only"),
        "tenant": _contact(lot, "tenant"),
        "former_owner": _former_owner(),
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "arc_reviewer": make_member(roles=[Role.ARC_REVIEWER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def _modes(user):
    """The modes a login can draw (D116): both for board and staff, else none."""
    from core import policy

    return ("home", "board") if navigation.has_toggle(policy.roles_for(user).groups) else (None,)


def _draw(client, user, url=None):
    """(mode, response) for each mode the login has, through the page's switch."""
    client.force_login(user)
    for mode in _modes(user):
        if mode:
            client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        yield mode, client.get(url or reverse("home"))


def menu(client, user, url=None) -> dict[str, list[str]]:
    """The sidebar as the login's modes draw it together (Homeowner Mode's
    sections, then Board Mode's work sections), without Publish & decide
    (D145, was Board tools), which repeats Community pages for creating
    (their own test below)."""
    merged: dict[str, list[str]] = {}
    for _mode, response in _draw(client, user, url):
        for s in response.context["nav"]["sections"]:
            if s["title"] != "Publish & decide":
                merged.setdefault(s["title"], [i["label"] for i in s["items"]])
    return merged


def entry(client, user, label, url=None) -> dict:
    for _mode, response in _draw(client, user, url):
        items = [i for s in response.context["nav"]["sections"] for i in navigation.entries(s)]
        found = next((i for i in items if i["label"] == label), None)
        if found:
            return found
    raise StopIteration(label)


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


# --- The sidebar per role -------------------------------------------------------------------

MY_HOME = [
    "My home",
    "My account",
    # D-MENUS (owner 2026-12-02): Home change requests (ARC) and My violations are part
    # of My requests (filter chips); records requests are a section of it.
    "My requests",
    # 0.69.0 (owner 2026-12-03): both have their own entries again.
    "Home change requests (ARC)",
    "Violation notices",
]
COMMUNITY = [
    "Announcements",
    "Calendar",
    "Votes and surveys",
    "Documents",
    "Resolutions and policies",
    "Budget and money",
    # 0.81.0 (owner 2026-12-06): Our community; 0.89.0 it is also About the
    # community (one entry).
    "Our community",
]
CONTACT_HOME = ["My home", "My account", "My requests", "Violation notices"]


def _owner_menu(home: list[str]) -> dict[str, list[str]]:
    """The owner's grouped menu (WP-010, owner 2026-11-30) from the entries
    the login has: My home (with My account), Votes & meetings, Documents,
    Community (collapsed; "More" before D-MENUS)."""
    mine = [
        i
        for i in (
            "My home",
            "My account",
            "My requests",
            "Home change requests (ARC)",
            "Violation notices",
        )
        if i in home
    ]
    return {
        "My home": mine,
        "Votes & meetings": ["Votes and surveys", "Calendar", "Announcements"],
        "Documents": ["Documents", "Resolutions and policies", "Budget and money"],
        "Community": ["Our community"],
    }


NOT_BUDGET = [c for c in COMMUNITY if c != "Budget and money"]
# D-MENUS: someone who reads votes and results but never votes (manager,
# auditor, an ARC reviewer with no home) reads the same "Votes and surveys".
READ_ONLY = list(COMMUNITY)
READ_ONLY_NOT_BUDGET = [c for c in READ_ONLY if c != "Budget and money"]
# Budgets, Month and year close, Financial statements and the old More
# finance pages open from the Finance overview (D89).


FINANCE = [
    # The Finance overview (D89) is the section heading's link (D-MENUS);
    # Budgets and the old More finance pages open from it.
    "Owner accounts",
    "Invoices",
    "Collections",
    "Accounting",
    "Reports",
]
# D145: Renewals (D72) is on the Property & vendors overview.
# D-MENUS: each overview is its section heading's link, not a row.
# D-INSPECT: Inspections & upkeep after Work orders.
MAINTENANCE = ["Work orders", "Inspections & upkeep", "Vendors", "Contracts"]
# D145: People, Paper mail, Signatures and Records requests are on the
# Association overview.
ASSOCIATION = [
    "Inbox",  # D179: owner questions and email in one
    "ARC review queue",
    "Violations",
    "Tasks and deadlines",
    "Homes and owners",
    # 0.69.0 (owner 2026-12-03): in the menu, no longer only on the overview.
    "Invitations",
    "People",
    "Records requests",
]
# A manager reads Records requests but neither invites nor manages people.
MANAGER_ASSOCIATION = [a for a in ASSOCIATION if a not in ("Invitations", "People")]
# Every role's sidebar with the default features (reservations, online
# payments and texts are off by default).
# Help (D73) is in the first section for everyone who sees the community
# pages and for sysadmins (WD-010); not for former owners.
MENUS = {
    "owner": {"": ["Dashboard", "Help"], **_owner_menu(MY_HOME)},
    "authorized": {"": ["Dashboard", "Help"], **_owner_menu(CONTACT_HOME)},
    "view_only": {"": ["Dashboard", "Help"], **_owner_menu(CONTACT_HOME)},
    # D-MENUS: a tenant (surveys only) reads "Votes and surveys" too.
    # WD-011: the one-entry My home section is folded into the lead section.
    "tenant": {
        "": ["Dashboard", "My requests", "Help"],
        "Community": NOT_BUDGET,
    },
    # WT-014: the former owner's one section is titled after its one page.
    # WT-027 (D100): the one entry sits in the lead section, not a one-entry group.
    "former_owner": {"": ["Dashboard", "My history"]},
    "board": {
        "": ["Dashboard", "My items", "Help"],
        # My reimbursements opens from the Finance overview (D95).
        **_owner_menu(MY_HOME),
        # WD-007: one Requests entry; Records requests is its second tab.
        # 0.78.0: Committees (setup) joins Association; the Sysadmin
        # activity log is on the Association overview, beside What happened.
        "Association": [*ASSOCIATION, "Committees"],
        "Property & vendors": MAINTENANCE,
        "Finance": FINANCE,
        # 0.78.0: Settings is the heading's own link, no rows (was Admin).
        "Settings": [],
    },
    "manager": {
        "": ["Dashboard", "My items", "Help"],
        # A manager with no home has no Homeowner Mode (WP-008): Announcements,
        # Calendar and Documents are drawn once, as their Board tools entries.
        "Community": [c for c in READ_ONLY if c not in ("Announcements", "Calendar", "Documents")],
        "Association": MANAGER_ASSOCIATION,
        "Property & vendors": MAINTENANCE,
        "Finance": FINANCE,
        # Paper mail settings opens from Paper mail, so Settings has one page
        # and the menu links straight to it (WT-009). 0.78.0: under Settings.
        "Settings": ["Community settings"],
    },
    "arc_reviewer": {
        "": ["Dashboard", "My items", "Help"],
        "Community": READ_ONLY_NOT_BUDGET,
        "Association": ["ARC review queue"],
    },
    "auditor": {
        "": ["Dashboard", "Help"],
        "Community": READ_ONLY,
        "Association": [
            "ARC review queue",
            "Violations",
            "Homes and owners",
        ],
        "Property & vendors": MAINTENANCE,
        "Finance": FINANCE,
        # 0.78.0: the Sysadmin activity log is on the Association overview.
        "Settings": ["Community settings"],
    },
    # WD-010: Help for the sysadmin too.
    "sysadmin": {
        "": ["Dashboard", "Help"],
        # 0.78.0: "Server" (was Admin), Site settings last.
        "Server": [
            "System status",
            "Server tasks",
            "Keys and connections",
            "Incidents",
            "Error reports",  # 0.82.0 (owner 2026-12-07)
            "Approval rules",  # D181 (owner 2026-12-08)
            "Site settings",  # Branding and Microsoft Clarity (0.77.0)
        ],
    },
}


def _same_community_info(sections):
    """About the community holds Board and committees and, by role, the
    directory (the FAQ is a tile on Help from 2026-11-30). Where only Board
    and committees is open the entry is that page itself (one-page rule);
    count it as About the community here."""
    return {
        title: [i for i in items if i not in ("About the community", "Board and committees")]
        for title, items in sections.items()
    }


def test_sections_are_renamed(client, board):
    sections = menu(client, board)
    assert list(sections) == [
        "",
        "My home",
        "Votes & meetings",
        "Documents",
        "Community",
        "Association",
        "Property & vendors",
        "Finance",
        "Settings",
    ]
    assert "Homeowner" not in sections and "Board" not in sections


def test_sidebar_for_every_role(client, board):
    wrong = {}
    for role, user in role_users(board).items():
        got = _same_community_info(menu(client, user))
        if got != MENUS[role]:
            wrong[role] = got
    assert not wrong, wrong


def test_board_menu_has_every_section_and_no_retired_entries(client, board):
    sections = menu(client, board)
    assert sections["Association"] == [*ASSOCIATION, "Committees"]
    assert sections["Property & vendors"] == MAINTENANCE
    assert sections["Finance"] == FINANCE
    assert sections["Settings"] == []  # 0.78.0: the heading is the link
    everything = [label for labels in sections.values() for label in labels]
    for gone in (
        "Board overview",
        "Approvals",
        "Invitations and sign-ups",
        "Second approvals",
        "Written consents",
        "Urgent texts",
        "Onboarding",
        "Roster",
        "Neighbor acknowledgments",
        "Lots",
        "Budget",
    ):
        assert gone not in everything, gone
    # Records requests is the second tab of Requests for the board (WD-007);
    # the owner side is a section of My requests (D95), and My
    # reimbursements left the menu.
    assert everything.count("Records requests") == 1
    for gone in ("My records requests", "My reimbursements", "Notices about my home"):
        assert gone not in everything, gone
    assert len(everything) == len(set(everything)), "duplicate menu labels"


def test_online_payments_only_with_payments_manage(client, board):
    from core import features

    features.set_feature("online_payments", True, actor=board)

    def cards(user):
        client.force_login(user)
        response = client.get(reverse("finance_overview"))
        return [c["label"] for g in response.context["groups"] for c in g["cards"]]

    assert "Online payments" in cards(board)
    for role in (Role.MANAGER, Role.AUDITOR):
        assert "Online payments" not in cards(make_member(roles=[role]))


def test_former_owner_has_history_not_my_requests(client, board):
    users = role_users(board)
    sections = menu(client, users["former_owner"])
    assert sections == {"": ["Dashboard", "My history"]} and "My home" not in sections
    for role in ("view_only", "tenant", "authorized"):
        labels = [label for items in menu(client, users[role]).values() for label in items]
        assert "My requests" in labels, role


# --- One visible page: link straight to it --------------------------------------------------


def test_tenant_voting_goes_straight_to_surveys(client, board):
    tenant = role_users(board)["tenant"]
    item = entry(client, tenant, "Votes and surveys")
    # Straight to the filtered list, not the old /surveys/ redirect, named
    # like the page's heading: one name for every role (D-MENUS).
    assert item["url"] == reverse("voting") + "?type=surveys"
    page = client.get(item["url"])
    assert page.status_code == 200
    assert "<h1>Votes and surveys</h1>" in page.content.decode()


def test_sysadmin_settings_opens_site_settings_with_branding_and_clarity(client):
    """Since 0.77.0 the sysadmin's settings hold Branding and Microsoft
    Clarity, so the entry is the hub, "Site settings"."""
    sysadmin = make_member(roles=[Role.SYSADMIN])
    sections = menu(client, sysadmin)
    assert sections["Server"] == [
        "System status",
        "Server tasks",
        "Keys and connections",
        "Incidents",
        "Error reports",
        "Approval rules",  # D181 (owner 2026-12-08)
        "Site settings",
    ]
    item = entry(client, sysadmin, "Site settings")
    assert item["url"] == reverse("settings_hub")
    html = client.get(reverse("settings_hub")).content.decode()
    assert reverse("branding_settings") in html and reverse("clarity_settings") in html


def test_board_and_committees_opens_from_our_community_not_the_menu(client, board):
    """0.89.0 (owner 2026-12-09): About the community (which for a tenant was
    Board and committees alone, the one-page rule) is part of Our community;
    Board and committees is its card, never its own menu entry."""
    tenant = role_users(board)["tenant"]
    labels = [label for items in menu(client, tenant).values() for label in items]
    assert "Board and committees" not in labels and "Our community" in labels
    item = entry(client, tenant, "Our community")
    assert item["url"] == reverse("our_community")


def test_hub_with_several_pages_links_to_the_hub(client, board):
    assert entry(client, board, "Settings")["url"] == reverse("settings_hub")
    assert entry(client, board, "Votes and surveys")["url"] == reverse("voting")


def test_subpages_mark_their_entry_current(client, board):
    cases = [
        ("access_review", "People"),  # 0.69.0: People is a menu entry
        ("tasks", "Tasks and deadlines"),
        ("signoffs_mine", "Home change requests (ARC)"),  # 0.69.0
    ]
    for name, label in cases:
        url = reverse(name) + ("?tab=deadlines" if name == "tasks" else "")
        assert entry(client, board, label, url)["current"], name


# --- Board overview folded into My items ----------------------------------------------------


def test_board_overview_redirects_to_my_items(client, board):
    client.force_login(board)
    assert client.get(reverse("board_home"))["Location"] == reverse("my_items")
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("board_home")).status_code == 403


def test_two_person_coverage_warning_stays_visible_to_the_board(client, board):
    """CLAUDE.md: every action must stay performable by two people with MFA
    and the app warns when it is not. WD-BOARD-009 (0.68.0): a condition, not
    a task: the board dashboard's Association health card says it once, with
    an Invite button; My items does not count it."""
    client.force_login(board)  # the only board member: most actions are thin
    home = client.get(reverse("home")).content.decode()
    assert 'data-testid="association-health"' in home and "Show which" in home
    assert 'data-testid="health-invite"' in home and reverse("people") in home
    page = client.get(reverse("my_items")).content.decode()
    assert 'id="coverage"' not in page
    assert "Fewer than two people with two-step sign-in can act" not in page
    from core.my_items import items_for

    assert not any("two-step sign-in can act" in i.title for i in items_for(board))


def test_coverage_warning_gone_when_two_people_can_act(client, board):
    with mock.patch("core.policy.thinly_covered_actions", return_value={}):
        client.force_login(board)
        home = client.get(reverse("home")).content.decode()
    assert 'data-testid="association-health"' not in home


def test_association_health_is_board_only(client, board):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert 'data-testid="association-health"' not in client.get(reverse("home")).content.decode()


def test_past_term_seat_and_missing_rules_alerts_top_my_items(client, board):
    other = make_member(board=True)
    with system_access("test"):
        BoardSeat.objects.filter(person__user=other).update(term_end=days_ago(5))
    with mock.patch("community.rules.rules_needing_attention", return_value=["x", "y"]):
        client.force_login(board)
        page = client.get(reverse("my_items")).content.decode()
    with system_access("test"):
        name = Person.objects.get(user=other).display_name
    assert f"{name}&#x27;s board term has ended" in page
    # One setup banner holds the rules missing a citation (WT-004).
    assert "Finish the Setup guide" in page and "2 rules missing a value or citation" in page
    # 0.60.0 (approved dashboard, counts equal rows): setup warnings are rows of
    # their own Setup group, the first group on the page.
    setup = page.split('id="area-board-setup"')[1].split("</ul>")[0]
    assert "board term has ended" in setup and "rules missing a value" in setup
    assert 'id="area-' not in page.split('id="area-board-setup"')[0]
    client.force_login(other)  # a dashboard to-do as well
    assert "board term has ended" in client.get(reverse("home")).content.decode()


def test_my_items_offers_record_checks_to_board_and_manager_only(client, board):
    for user, shown in (
        (board, True),
        (make_member(roles=[Role.MANAGER]), True),
        (make_member(roles=[Role.AUDITOR]), False),
    ):
        client.force_login(user)
        response = client.get(reverse("my_items"))
        if response.status_code != 200:
            assert not shown
            continue
        assert (reverse("record_payments") in response.content.decode()) is shown


def test_second_approvals_open_in_decisions_waiting_for_you(client, board):
    # D134: Second approvals is a filtered view of the one decisions page.
    client.force_login(board)
    response = client.get(reverse("approvals"))
    assert response["Location"] == reverse("decisions") + "?kind=second"
    page = client.get(response["Location"]).content.decode()
    assert "<h1>Decisions waiting for you</h1>" in page and "Second approvals" in page


# --- Preview as owner ---------------------------------------------------------------------


def test_preview_as_owner_wording(client, board):
    lot = LotFactory()
    make_member(lots=[lot])
    client.force_login(board)
    assert (
        "Preview as owner</button>"
        in client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    )
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    page = client.get(reverse("home")).content.decode()
    assert "<strong>Preview as owner:</strong>" in page and "Homeowner view" not in page


# --- Dashboards ---------------------------------------------------------------------------


def test_sysadmin_home_is_the_system_status_summary(client, board):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("home")).content.decode()
    assert 'id="system-summary"' in page and reverse("system_status") in page
    client.force_login(board)
    assert 'id="system-summary"' not in client.get(reverse("home")).content.decode()
    owner_admin = make_member(roles=[Role.SYSADMIN], lots=[LotFactory()])
    client.force_login(owner_admin)  # also an owner: the ordinary dashboard
    assert 'id="system-summary"' not in client.get(reverse("home")).content.decode()


def test_owner_dashboard_keeps_only_the_balance_tile(client, board):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    client.force_login(owner)
    page = client.get(reverse("home")).content.decode()
    # The balance is the balance card at the top (owner 2026-12-03: the Your
    # home card under More is gone), under the home's address.
    assert 'data-testid="owner-balance"' in page and 'data-testid="home-balances"' not in page
    assert lot.label in page.split('data-testid="hub-subtitle"')[1].split("</p>")[0]
    for gone in ("Open votes", "waiting for your ballot", '<div class="hint">open</div>'):
        assert gone not in page, gone


def _charge(lot, actor):
    from ledger import services as ledger

    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=4200,
        description="Key fob",
        posted_on=days_ago(3),
        actor=SYSTEM,
    )


def test_balance_todo_stays_visible_with_the_balance_tile(client, board):
    """The count tiles went, the balance to-do (which carries "Pay $X", from
    core.my_items) and the balance tile stay."""
    lot = LotFactory()
    owner = make_member(lots=[lot])
    _charge(lot, board)
    client.force_login(owner)
    page = client.get(reverse("home")).content.decode()
    todos = page.split('id="todos"')[1].split("</section>")[0]
    assert "Pay $42.00" in todos  # For you to do's top step (owner 2026-12-03)
    assert lot.label in page
    assert "You owe $42.00." in page.split('data-testid="owner-balance"')[1].split("</section>")[0]


def test_record_checks_quick_action_on_the_dashboard(client, board):
    client.force_login(board)
    assert f'href="{reverse("record_payments")}"' in client.get(reverse("home")).content.decode()
    client.force_login(make_member(lots=[LotFactory()]))
    assert reverse("record_payments") not in client.get(reverse("home")).content.decode()


def test_people_page_has_the_access_review_panel(client, board):
    client.force_login(board)
    page = client.get(reverse("people")).content.decode()
    assert 'id="access-review-panel"' in page and reverse("access_review") in page
    assert "Not reviewed yet" in page
