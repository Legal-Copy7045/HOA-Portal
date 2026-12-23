"""The Admin menu changes (0.78.0; owner approved 2026-12-05 the proposal in
docs/reviews/admin-menu-proposal.md, section 4, keeping section 5 apart).

- Board, manager and auditor: "Admin" became "Settings" (the board's is one
  heading link, its page grouped under seven headings); the manager and
  auditor read Settings > Community settings.
- The Sysadmin activity log is on the Association overview beside What
  happened (same permission).
- Association > Committees (committee.manage, board only) holds committee
  setup; the shared workspace keeps the committee's own work.
- "My committees" (owner side) only for current committee members.
- The sysadmin's "Admin" became "Server", with Site settings last.
- The Community setup wizard is shown as "Setup guide".
- The board's manage pages read "Manage …" in the menu and the heading.
"""

import html
import re

import pytest
from django.urls import reverse

from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core import navigation, policy
from core.scoping import system_access
from core.tests.test_nav_streamline import _draw
from governance import services
from governance.models import CommitteeMembership

pytestmark = pytest.mark.django_db

OLD_WORDS = ("Admin", "Community setup", "Sysadmin activity")


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    member = make_member(lots=[LotFactory()])
    other = make_member(lots=[LotFactory()])
    landscaping = services.create_committee(name="Landscaping", actor=board)
    welcome = services.create_committee(name="Welcome", actor=board)
    retired = services.create_committee(name="Old garden", actor=board)
    services.appoint_committee_member(landscaping, person=_person(member), actor=board)
    services.appoint_committee_member(retired, person=_person(member), actor=board)
    services.set_committee_active(retired, active=False, actor=board)
    services.appoint_committee_member(welcome, person=_person(other), actor=board)
    return {
        "board": board,
        "board2": make_member(board=True, lots=[LotFactory()]),
        "member": member,
        "other": other,
        "owner": make_member(lots=[LotFactory()]),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
        "arc": make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()]),
        "landscaping": landscaping,
        "welcome": welcome,
        "retired": retired,
    }


def _nav(client, user, mode=None, url=None):
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    return client.get(url or reverse("home")).context["nav"]


def _tree(nav) -> dict:
    """{section title: [entry labels]}, a heading link shown as "→ label"."""
    out = {}
    for s in nav["sections"]:
        rows = [i["label"] for i in s["items"]]
        if s.get("hub"):
            rows = [f"→ {s['hub']['label']}", *rows]
        out[s["title"]] = rows
    return out


def _labels(nav) -> set[str]:
    return {i["label"] for s in nav["sections"] for i in navigation.entries(s)} | {
        s["title"] for s in nav["sections"]
    }


# --- Menu tree per role -----------------------------------------------------------------------


def test_board_mode_tree(client, w):
    tree = _tree(_nav(client, w["board"], "board"))
    assert list(tree) == [
        "",
        "Association",
        "Publish & decide",
        "Property & vendors",
        "Finance",
        "Settings",
    ]
    # Settings is one entry: the heading's own link, no rows (no Admin > Settings > Settings).
    assert tree["Settings"] == ["→ Settings"]
    assert tree["Association"][-1] == "Committees"
    assert "Sysadmin activity log" not in tree["Association"]  # on the overview
    assert tree["Publish & decide"][-7:] == [
        "Votes and surveys",
        "Announcements",
        "Board letters",
        "Signatures",
        "Calendar",
        "Documents",
        "Resolutions and policies",
    ]
    nav = _nav(client, w["board"], "board")
    assert not _labels(nav) & set(OLD_WORDS)
    settings = next(s for s in nav["sections"] if s["title"] == "Settings")
    assert settings["hub"]["url"] == reverse("settings_hub") and settings["plain_head"]
    html = client.get(reverse("home")).content.decode()
    assert 'data-testid="nav-hub-settings"' in html
    head = re.search(r'data-testid="nav-hub-settings">(.*?)</a>', html, re.S).group(1)
    assert "overview" not in head  # the page itself, not an overview


def test_board_owner_mode_tree_has_no_work_sections(client, w):
    tree = _tree(_nav(client, w["board"], "home"))
    assert not set(tree) & set(navigation.WORK_SECTIONS)
    assert "My committees" not in str(tree)  # not on a committee


def test_board_member_on_a_committee_gets_my_committees_in_owner_mode(client, w):
    services.appoint_committee_member(w["welcome"], person=_person(w["board2"]), actor=w["board"])
    home = _tree(_nav(client, w["board2"], "home"))
    assert "My committees" in home["Community"]
    board = _tree(_nav(client, w["board2"], "board"))
    assert "My committees" not in str(board)


def test_manager_tree(client, w):
    tree = _tree(_nav(client, w["manager"]))
    assert "Admin" not in tree
    assert tree["Settings"] == ["Community settings"]
    assert "Committees" not in tree["Association"]
    assert "Server" not in tree


def test_auditor_tree(client, w):
    nav = _nav(client, w["auditor"])
    tree = _tree(nav)
    assert "Admin" not in tree
    assert tree["Settings"] == ["Community settings"]
    assert "Committees" not in tree.get("Association", [])
    tiles = {link["name"] for link in client.get(reverse("association_hub")).context["links"]}
    assert "sysadmin_activity" in tiles and "board_activity" in tiles


def test_sysadmin_tree(client, w):
    tree = _tree(_nav(client, w["sysadmin"]))
    assert "Admin" not in tree and "Settings" not in tree
    # D-SYSADMIN (owner 2026-12-18): one entry for System status, Server
    # tasks, Incidents and Error reports.
    assert tree["Server"][:3] == [
        "System administration",
        "Keys and connections",
        "Approval rules",  # D181
    ]
    # Site settings stays a sysadmin entry, last under Server (Branding when
    # it is the one page).
    assert tree["Server"][3] in ("Site settings", "Branding")


def test_sysadmin_on_the_board_keeps_server_tasks_and_incidents(client, w):
    both = make_member(board=True, roles=[Role.SYSADMIN])
    tree = _tree(_nav(client, both))
    # D-SYSADMIN (owner 2026-12-18): one entry for System status, Server
    # tasks, Incidents and Error reports.
    assert tree["Server"][:3] == [
        "System administration",
        "Keys and connections",
        "Approval rules",
    ]
    assert tree["Settings"] == ["→ Settings"]
    for url in (reverse("sysadmin_area", args=["backups"]), reverse("incidents")):
        nav = _nav(client, both, url=url)
        current = [
            i["label"] for s in nav["sections"] for i in navigation.entries(s) if i["current"]
        ]
        assert current == ["System administration"]


def test_arc_reviewer_tree(client, w):
    nav = _nav(client, w["arc"], "board")
    tree = _tree(nav)
    assert [x for x in tree["Association"] if not x.startswith("→")] == ["ARC review queue"]
    assert "Settings" not in tree and "Server" not in tree
    assert not _labels(nav) & set(OLD_WORDS)


def test_committee_member_not_on_the_board_tree(client, w):
    nav = _nav(client, w["member"])
    tree = _tree(nav)
    assert "My committees" in tree["Community"]
    assert not set(tree) & set(navigation.WORK_SECTIONS)
    entry = next(i for s in nav["sections"] for i in s["items"] if i["label"] == "My committees")
    assert entry["url"] == reverse("my_committees")


def test_owner_tree_has_no_committees_or_settings(client, w):
    nav = _nav(client, w["owner"])
    labels = _labels(nav)
    assert "My committees" not in labels and "Committees" not in labels
    assert not set(_tree(nav)) & set(navigation.WORK_SECTIONS)
    assert client.get(reverse("my_committees")).status_code == 403


# --- Menu label = page heading ----------------------------------------------------------------


def _h1(client, url):
    page = client.get(url, follow=True).content.decode()
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", h1.group(1))).strip() if h1 else None
    return html.unescape(text) if text else text


@pytest.mark.parametrize(
    "who", ["board", "manager", "auditor", "sysadmin", "arc", "member", "owner"]
)
def test_menu_label_equals_the_page_heading(client, w, who):
    wrong = []
    for _mode, response in _draw(client, w[who]):
        for s in response.context["nav"]["sections"]:
            for item in navigation.entries(s):
                if item["label"] == "Dashboard":
                    continue
                h1 = _h1(client, item["url"])
                if h1 != item["label"]:
                    wrong.append((item["label"], h1))
    assert not wrong, wrong


def test_overview_tiles_match_headings(client, w):
    client.force_login(w["board"])
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    for name in ("association_hub", "publish_hub"):
        for link in navigation.section_hub_links(client.get(reverse(name)).wsgi_request, name):
            if (
                link["name"] in ("committees_manage", "sysadmin_activity")
                or "manage=1" in (link["name"])
            ):
                assert _h1(client, link["url"]) == link["label"], link


def test_shared_pages_keep_the_owner_name_without_manage(client, w):
    client.force_login(w["board"])
    assert _h1(client, reverse("announcements")) == "Announcements"
    assert _h1(client, reverse("announcements") + "?manage=1") == "Announcements"
    client.force_login(w["owner"])
    # ?manage=1 never renames the page for someone who cannot manage it.
    assert _h1(client, reverse("announcements") + "?manage=1") == "Announcements"
    assert _h1(client, reverse("documents") + "?manage=1") == "Documents"


# --- The board's Settings page ----------------------------------------------------------------


def test_settings_page_groups(client, w):
    from core import features

    features.set_feature("reservations", True, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("settings_hub"))
    titles = [g["title"] for g in page.context["groups"]]
    assert titles == [t for t, _ in navigation.SETTINGS_GROUPS if t in titles]
    assert titles[:3] == ["Setup", "Home requests (ARC)", "Letters and mail"]
    for expected in (
        "Places and bookings",
        "Records and privacy",
        "Look and features",
        "Board rules and backup",
    ):
        assert expected in titles
    html = page.content.decode()
    assert '<h3 id="setup-h">Setup guide' in html
    setup = page.context["groups"][0]
    assert [link["name"] for link in setup["links"]] == ["community_settings"]
    looks = next(g for g in page.context["groups"] if g["title"] == "Look and features")
    assert [link["name"] for link in looks["links"]] == [
        "branding_settings",
        "lot_map_settings",
        "feature_settings",
    ]


def test_every_settings_page_is_in_exactly_one_group():
    grouped = [n for _t, names in navigation.SETTINGS_GROUPS for n in names]
    assert len(grouped) == len(set(grouped))
    hub = {row[1] for row in navigation.HUBS["settings_hub"]} - {"setup_home"}
    assert set(grouped) == hub


def test_manager_and_sysadmin_keep_their_plain_pages(client, w):
    nav = _nav(client, w["manager"])
    (item,) = next(s for s in nav["sections"] if s["title"] == "Settings")["items"]
    assert item["url"] == reverse("community_settings")
    assert _h1(client, item["url"]) == "Community settings"
    client.force_login(w["sysadmin"])
    assert client.get(reverse("settings_hub")).status_code == 200
    assert _h1(client, reverse("settings_hub")) in ("Site settings", "Branding")


# --- Setup guide ------------------------------------------------------------------------------


def test_the_wizard_is_called_setup_guide(client, w):
    client.force_login(w["board"])
    for url in (
        reverse("settings_hub"),
        reverse("setup_step", args=["review"]),
        reverse("my_items"),
    ):
        html = client.get(url, follow=True).content.decode()
        assert "Community setup" not in html, url
    assert any(
        link["label"] == "Setup guide"
        for link in navigation.hub_links(client.get("/").wsgi_request, "settings_hub")
    )
    assert reverse("setup_home")  # the address and code names stay


# --- Sysadmin activity log --------------------------------------------------------------------


def test_sysadmin_activity_log_permissions_unchanged(client, w):
    for who, ok in (
        ("board", 200),
        ("auditor", 200),
        ("manager", 403),
        ("sysadmin", 403),
        ("owner", 403),
        ("member", 403),
    ):
        client.force_login(w[who])
        assert client.get(reverse("sysadmin_activity")).status_code == ok, who
    client.force_login(w["board"])
    assert _h1(client, reverse("sysadmin_activity")) == "Sysadmin activity log"
    nav = client.get(reverse("sysadmin_activity")).context["nav"]
    here = next(s for s in nav["sections"] if s.get("current"))
    assert here["title"] == "Association"


# --- Committees: the board's setup pages ------------------------------------------------------


@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "owner", "member", "arc"])
def test_committee_setup_pages_refuse_non_board(client, w, who):
    client.force_login(w[who])
    pk = w["landscaping"].pk
    assert client.get(reverse("committees_manage")).status_code in (403, 404)
    assert client.get(reverse("committee_manage", args=[pk])).status_code in (403, 404)
    resp = client.post(reverse("committees_manage"), {"name": "Sneaky"})
    assert resp.status_code in (403, 404)
    from governance.models import Committee

    assert not Committee.objects.filter(name="Sneaky").exists()


def test_board_creates_a_committee_from_the_setup_page(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("committees_manage"))
    assert page.status_code == 200 and _h1(client, reverse("committees_manage")) == "Committees"
    names = [c.name for c, _m in page.context["rows"]]
    assert {"Landscaping", "Welcome", "Old garden"} <= set(names)
    resp = client.post(reverse("committees_manage"), {"name": "Pool"})
    from governance.models import Committee

    pool = Committee.objects.get(name="Pool")
    assert resp.url == reverse("committee_manage", args=[pool.pk])


def test_board_setup_page_appoints_ends_and_retires(client, w):
    client.force_login(w["board"])
    pk = w["welcome"].pk
    page = client.get(reverse("committee_manage", args=[pk])).content.decode()
    for words in ("Save settings", "Appoint a member", "Retire committee", "Committee type"):
        assert words in page
    person = _person(w["owner"])
    resp = client.post(
        reverse("committee_action", args=[pk, "appoint"]), {"person": person.pk, "role": "member"}
    )
    assert resp.url == reverse("committee_manage", args=[pk])
    with system_access("t"):
        membership = CommitteeMembership.objects.get(committee_id=pk, person=person)
    resp = client.post(reverse("committee_member_end", args=[membership.pk]))
    assert resp.url == reverse("committee_manage", args=[pk])
    resp = client.post(reverse("committee_action", args=[pk, "retire"]))
    assert resp.url == reverse("committee_manage", args=[pk])
    w["welcome"].refresh_from_db()
    assert not w["welcome"].active
    resp = client.post(
        reverse("committee_settings_save", args=[pk]), {"kind": "social", "sender_name": ""}
    )
    assert resp.url == reverse("committee_manage", args=[pk])


def test_workspace_has_no_setup_controls_for_a_member(client, w):
    client.force_login(w["member"])
    html = client.get(reverse("committee_detail", args=[w["landscaping"].pk])).content.decode()
    for words in (
        "Retire committee",
        "Appoint a member",
        "Change settings",
        "Save settings",
        "committee-setup-link",
        reverse("committee_manage", args=[w["landscaping"].pk]),
        "/end/",
    ):
        assert words not in html, words
    # The members' own work stays: discussions, tasks, documents.
    for words in ("Discussions", "Start a discussion", "Add a task", "Documents"):
        assert words in html
    assert reverse("my_committees") in html  # its breadcrumb


def test_workspace_for_the_board_links_to_setup_only(client, w):
    client.force_login(w["board"])
    html = client.get(reverse("committee_detail", args=[w["landscaping"].pk])).content.decode()
    assert "committee-setup-link" in html
    for words in ("Retire committee", "Appoint a member", "Save settings"):
        assert words not in html, words


def test_member_cannot_use_the_setup_actions(client, w):
    client.force_login(w["member"])
    pk = w["landscaping"].pk
    for name, data in (
        ("committee_action", {"person": _person(w["owner"]).pk}),
        ("committee_settings_save", {"kind": "social"}),
    ):
        args = [pk, "appoint"] if name == "committee_action" else [pk]
        assert client.post(reverse(name, args=args), data).status_code in (403, 404)
    assert client.post(reverse("committee_action", args=[pk, "retire"])).status_code in (403, 404)


# --- My committees ----------------------------------------------------------------------------


def test_my_committees_lists_only_my_current_committees(client, w):
    client.force_login(w["member"])
    page = client.get(reverse("my_committees"))
    assert page.status_code == 200
    assert [c.name for c, _m in page.context["rows"]] == ["Landscaping"]  # not retired, not Welcome
    html = page.content.decode()
    assert "Welcome" not in html and "Old garden" not in html
    assert reverse("committee_detail", args=[w["landscaping"].pk]) in html
    # Another committee's workspace stays out of scope (404).
    assert client.get(reverse("committee_detail", args=[w["welcome"].pk])).status_code == 404


def test_my_committees_goes_when_the_membership_ends(client, w):
    with system_access("t"):
        membership = CommitteeMembership.objects.get(
            committee=w["landscaping"], person__user=w["member"]
        )
    services.end_committee_membership(membership, actor=w["board"])
    client.force_login(w["member"])
    assert "My committees" not in _labels(client.get(reverse("home")).context["nav"])
    assert client.get(reverse("my_committees")).status_code == 403


def test_my_committees_refuses_staff_without_a_committee(client, w):
    for who in ("board", "manager", "auditor", "sysadmin", "owner"):
        client.force_login(w[who])
        assert client.get(reverse("my_committees")).status_code == 403, who


def test_committee_mine_is_members_only():
    assert policy.PERMISSIONS["committee.mine"] == frozenset({policy.COMMITTEE_MEMBER})
    assert policy.PERMISSIONS["committee.manage"] == frozenset({policy.BOARD})


# --- Old addresses ----------------------------------------------------------------------------


def test_old_committees_address_redirects(client, w):
    client.force_login(w["board"])
    resp = client.get(reverse("committees"))
    assert resp.status_code == 302 and resp.url == reverse("committees_manage")
    client.force_login(w["member"])
    resp = client.get(reverse("committees"))
    assert resp.status_code == 302 and resp.url == reverse("my_committees")
    client.force_login(w["manager"])
    assert client.get(reverse("committees")).status_code == 200  # the read-only list
    client.force_login(w["owner"])
    assert client.get(reverse("committees")).status_code == 403


def test_sender_name_item_opens_the_setup_page(client, w):
    from governance import committee_settings as cs

    cs.propose_sender_name(w["landscaping"], name="Landscaping Team", actor=w["member"])
    from core.my_items import items_for

    rows = [i for i in items_for(w["board"]) if i.area == "Committees"]
    assert rows and rows[0].url.startswith(reverse("committee_manage", args=[w["landscaping"].pk]))
    client.force_login(w["board"])
    html = client.get(rows[0].url.split("#")[0]).content.decode()
    assert "Use this name" in html
    member_html = client.get(
        reverse("committee_detail", args=[w["landscaping"].pk])
    ).content.decode()
    assert "Use this name" not in member_html
