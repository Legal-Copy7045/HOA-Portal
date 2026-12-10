"""D-MENUS (owner, 2026-12-02): four menu changes.

1. One name for the voting pages: "Votes and surveys" (every role's read
   view, phone tab "Votes") and "Votes and surveys" (the board's),
   with binding votes and informal surveys kept as separate kinds.
2. Work-section headings link to their overview, with a separate toggle;
   no "... overview" rows.
3. One "My requests" for requests, ARC requests and violations, with filter
   chips and counts, own homes only; "More" is named "Community".
4. The owner's What you need to do: at most three rows, ballots grouped in
   one row, "See all N", counts unchanged.
Fictional data only."""

from __future__ import annotations

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from core import my_items, navigation
from core.my_items import Item
from core.tests.test_nav_streamline import role_users

pytestmark = pytest.mark.django_db


def _h1(html: str) -> str:
    return re.search(r"<h1>(.*?)</h1>", html, re.S).group(1).strip()


def _title(html: str) -> str:
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()


def _get(client, user, url="/", mode=None):
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(url)
    assert response.status_code == 200, url
    return response


def _labels(response) -> dict[str, str]:
    nav = response.context["nav"]
    return {i["name"]: i["label"] for s in nav["sections"] for i in navigation.entries(s)}


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


# --- 1. One name for the voting pages ---------------------------------------------------------


@pytest.mark.parametrize(
    "role", ["owner", "authorized", "view_only", "tenant", "manager", "auditor"]
)
def test_every_role_reads_votes_and_surveys(client, board, role):
    user = role_users(board)[role]
    labels = _labels(_get(client, user))
    assert labels.get("voting") == "Votes and surveys", role
    assert not {"Voting", "Votes and results", "Surveys"} & set(labels.values()), role
    page = _get(client, user, reverse("voting")).content.decode()
    assert _h1(page) == "Votes and surveys", role
    assert "Votes and surveys ·" in _title(page), role


def test_the_board_manages_votes_and_surveys(client, board):
    response = _get(client, board, mode="board")
    labels = _labels(response)
    assert labels["voting_manage"] == "Votes and surveys"
    assert "Votes and elections" not in labels.values()
    html = _get(client, board, reverse("voting_manage")).content.decode()
    assert _h1(html) == "Votes and surveys"
    assert "Votes and surveys ·" in _title(html)
    # The Publish and decide overview's tiles say the same; its Surveys tile
    # (the list filtered to surveys) keeps its own heading.
    tiles = {
        t["name"]: t["label"]
        for t in navigation.section_hub_links(response.wsgi_request, "publish_hub")
    }
    assert tiles["voting_manage"] == "Votes and surveys"
    surveys = _get(client, board, reverse("voting_manage") + "?type=surveys").content.decode()
    assert _h1(surveys) == "Surveys"
    # Homeowner Mode reads the owners' name.
    home = _get(client, board, reverse("voting"), mode="home").content.decode()
    assert _h1(home) == "Votes and surveys"
    assert "Votes and surveys" in home  # the hint to Board Mode


def test_breadcrumbs_and_help_use_the_one_name(client):
    owner = make_member(lots=[LotFactory()])
    from community import help as helpdocs
    from core import nav_labels

    assert nav_labels.voting_label(owner) == "Votes and surveys"
    topic = next(t for t in helpdocs.TOPICS if t.slug == "voting-and-meetings")
    assert topic.section == ("Votes and surveys", "voting")
    html = _get(client, owner, reverse("help")).content.decode()
    assert ">Voting<" not in html


def test_phone_tab_is_votes(client, board):
    owner = role_users(board)["owner"]
    tabs = _get(client, owner).context["nav"]["tabbar"]
    assert [t["label"] for t in tabs] == ["Dashboard", "Pay", "Votes"]
    # The sidebar keeps the full name.
    assert _labels(_get(client, owner))["voting"] == "Votes and surveys"


def test_binding_votes_and_surveys_stay_separate_kinds(client, board):
    from governance import services as governance
    from governance import surveys

    governance.create_vote(
        title="Draft: fence rule", kind="formal", options=["Yes", "No"], actor=board
    )
    surveys.create_survey(
        title="Draft survey: pool hours",
        opens_on=timezone.localdate(),
        closes_on=timezone.localdate() + datetime.timedelta(days=7),
        actor=board,
    )
    html = _get(
        client, board, reverse("voting_manage") + "?status=drafts", mode="board"
    ).content.decode()
    assert "Formal vote (binding)" in html and "Survey (not binding)" in html
    # Separate create forms and the type filter stay.
    # 0.68.0 (WP-BOARD-021): the type filter sits in the one filter row.
    for anchor in ('id="new-vote"', 'id="new-election"', 'id="new-survey"', "?type=surveys"):
        assert anchor in html


# --- 2. Section headings link to their overview ------------------------------------------


def test_section_headings_link_to_their_overview(client, board):
    response = _get(client, board, mode="board")
    nav = response.context["nav"]
    titles = {s["title"]: s for s in nav["work_sections"]}
    for title, hub in (
        ("Association", "association_hub"),
        ("Publish and decide", "publish_hub"),
        ("Property and vendors", "property_hub"),
        ("Finance", "finance_overview"),
    ):
        section = titles[title]
        assert section["hub"]["name"] == hub, title
        assert section["hub"]["url"] == reverse(hub)
        labels = [i["label"] for i in section["items"]]
        assert not [x for x in labels if x.endswith(" overview")], (title, labels)
        assert section["items"], title  # the leaf entries stay
    html = response.content.decode()
    key = titles["Association"]["key"]
    link = html.split(f'data-testid="nav-hub-{key}"')[0].rsplit("<a ", 1)[1]
    assert f'href="{reverse("association_hub")}"' in link
    head = html.split(f'data-testid="nav-hub-{key}"', 1)[1].split("</a>", 1)[0]
    assert 'Association</span><span class="sr-only"> overview</span>' in head
    # A separate toggle with its own name; the link is not inside it.
    group = html.split(f'data-nav-group="{key}"', 1)[1].split("</summary>", 1)[0]
    assert 'class="nav-heading nav-toggle"' in group
    assert "Association pages" in group and "<a " not in group
    # The phone bar still finds the Finance overview.
    assert [t["label"] for t in nav["tabbar"]] == ["Dashboard", "My items", "Finance"]


def test_an_overview_page_marks_its_heading_current_and_opens_it(client, board):
    response = _get(client, board, reverse("association_hub"), mode="board")
    nav = response.context["nav"]
    section = next(s for s in nav["work_sections"] if s["title"] == "Association")
    assert section["hub"]["current"] and section["open"] and section.get("current")
    html = response.content.decode()
    head = html.split('data-testid="nav-hub-association"')[0].rsplit("<a ", 1)[1]
    assert 'aria-current="page"' in head
    assert '<details class="nav-section nav-group" data-nav-group="association" open' in html
    # A leaf page opens its group too.
    nav = _get(client, board, reverse("invoices"), mode="board").context["nav"]
    finance = next(s for s in nav["work_sections"] if s["title"] == "Finance")
    assert finance["open"] and not finance["hub"]["current"]


def test_section_heading_counts_the_hidden_pages_once(client, board, monkeypatch):
    items = [
        Item("Paper mail", "Mail a notice", "x", "/paper-mail/", nav="paper_mail"),
        Item("Owner requests", "Reply", "x", "/requests/1/", nav="inbox"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    # D200 (0.90.0): the Inbox entry counts "Needs reply" (here one waiting
    # question), never the My items rows filed under it.
    from comms import inbox_list

    monkeypatch.setattr(inbox_list, "sidebar_count", lambda user, request=None: 1)
    nav = _get(client, board, mode="board").context["nav"]
    section = next(s for s in nav["work_sections"] if s["title"] == "Association")
    # Paper mail lives only on the overview: its count is the heading's (and
    # the overview's), Requests keeps its own on its row.
    assert section["count"] == 2
    assert section["hub"]["count"] == 2
    assert {i["label"]: i["count"] for i in section["items"]}["Inbox"] == 1  # D179


def test_toggle_targets_are_44px_and_keyboard_reachable():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert "a.nav-hub-link { position: absolute;" in css
    rule = css.split("a.nav-hub-link { position: absolute;", 1)[1].split("}", 1)[0]
    assert "min-height: 44px" in rule
    toggle = css.split("summary.nav-toggle {", 1)[1].split("}", 1)[0]
    assert "width: 44px" in toggle
    template = Path("templates/partials/nav_section.html").read_text()
    # The toggle is a <summary> (a native button: Enter and Space, expanded state).
    assert '<summary class="nav-heading nav-toggle"' in template


# --- 3. One My requests -------------------------------------------------------------------


@pytest.fixture
def homes():
    from arc import services as arc
    from compliance import services as compliance
    from operations import services as operations

    board = make_member(board=True)
    lot_a, lot_b = LotFactory(), LotFactory()
    owner_a, owner_b = make_member(lots=[lot_a]), make_member(lots=[lot_b])
    for lot, owner, tag in ((lot_a, owner_a, "A"), (lot_b, owner_b, "B")):
        operations.submit_request(
            lot=lot,
            request_type="maintenance",
            subject=f"Lot {tag} gutter (demo)",
            description="Water",
            actor=owner,
        )
        arc.create_request(
            lot=lot, title=f"Lot {tag} shed (demo)", description="Rear yard", actor=owner
        )
        v = compliance.report(
            lot=lot, category="parking", description=f"Lot {tag} trailer (demo)", actor=board
        )
        # Owners see a violation once its notice is sent.
        compliance.VIOLATION.apply(v, "send_notice", actor=board)
    return {"a": owner_a, "b": owner_b, "lot_a": lot_a, "board": board}


def _chips(html: str) -> dict[str, int]:
    nav = html.split('data-testid="my-requests-kinds"', 1)[1].split("</nav>", 1)[0]
    return {
        k: int(n) for k, n in re.findall(r'data-kind="(\w+)">\w+ <span class="badge">(\d+)', nav)
    }


def test_my_requests_lists_requests_arc_and_violations(client, homes):
    url = reverse("requests") + "?mine=1"
    html = _get(client, homes["a"], url).content.decode()
    assert _h1(html) == "My requests"
    assert _chips(html) == {"all": 3, "requests": 1, "arc": 1, "violations": 1}
    rows = html.split('data-testid="my-requests-rows"', 1)[1].split("</table>", 1)[0]
    for text in ("Lot A gutter (demo)", "Lot A shed (demo)", "Lot A trailer (demo)"):
        assert text in rows
    from arc.models import ArcRequest
    from compliance.models import Violation
    from core.scoping import system_access

    with system_access("t"):
        arc_a = ArcRequest.objects.get(title="Lot A shed (demo)")
        v_a = Violation.objects.get(description="Lot A trailer (demo)")
    assert reverse("arc_detail", args=[arc_a.pk]) in rows
    assert reverse("violation_detail", args=[v_a.pk]) in rows
    # Each chip filters the list.
    only = _get(client, homes["a"], url + "&kind=arc").content.decode()
    rows = only.split('data-testid="my-requests-rows"', 1)[1].split("</table>", 1)[0]
    assert "Lot A shed (demo)" in rows and "gutter" not in rows and "trailer" not in rows
    assert re.search(r'aria-current="true" data-kind="arc"', only)


@pytest.mark.parametrize("kind", ["all", "requests", "arc", "violations"])
def test_my_requests_never_shows_another_home(client, homes, kind):
    for show in ("open", "closed", "all"):
        url = reverse("requests") + f"?mine=1&kind={kind}&show={show}"
        html = _get(client, homes["a"], url).content.decode()
        assert "Lot B" not in html, (kind, show)


def test_a_board_member_sees_only_their_own_home_on_my_requests(client, homes):
    from community import services
    from community.models import Person
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    board = homes["board"]
    services.record_ownership(
        person=Person.objects.unscoped("t").get(user=board),
        lot=LotFactory(),
        start_date=days_ago(5),
        actor=SYSTEM,
    )
    html = _get(client, board, reverse("requests") + "?mine=1&show=all", mode="home")
    html = html.content.decode()
    assert "Lot A" not in html and "Lot B" not in html


def test_contacts_and_tenants_see_only_their_kinds(client, board):
    users = role_users(board)
    url = reverse("requests") + "?mine=1"
    for role in ("authorized", "view_only"):
        html = _get(client, users[role], url).content.decode()
        chips = _chips(html)
        assert "arc" not in chips and set(chips) == {"all", "requests", "violations"}, role
    tenant = _get(client, users["tenant"], url).content.decode()
    assert 'data-testid="my-requests-kinds"' not in tenant


def test_owner_menu_has_one_my_requests_and_a_community_group(client, board):
    owner = role_users(board)["owner"]
    nav = _get(client, owner).context["nav"]
    groups = {s["title"]: [i["label"] for i in s["items"]] for s in nav["sections"]}
    assert "My requests" in groups["My home"]
    # 0.69.0 (owner 2026-12-03): they have their own entries again.
    assert {"Home change requests (ARC)", "Violation notices"} <= set(groups["My home"])
    assert "My violations" not in {x for v in groups.values() for x in v}
    assert "More" not in groups
    assert "Common area bookings" not in groups["My home"]
    community = next(s for s in nav["sections"] if s["title"] == "Community")
    assert community["open"] is True  # 0.88.0: every group starts expanded
    # The ARC and violation lists mark their own entries current.
    for url, label in (
        (reverse("arc_list") + "?mine=1", "Home change requests (ARC)"),
        (reverse("violations") + "?mine=1", "Violation notices"),
        (reverse("signoffs_mine"), "Home change requests (ARC)"),
    ):
        nav = _get(client, owner, url).context["nav"]
        current = [i["label"] for s in nav["sections"] for i in s["items"] if i["current"]]
        assert current == [label], url


def test_my_requests_bubble_counts_arc_and_violation_items(client, board, monkeypatch):
    owner = role_users(board)["owner"]
    items = [
        Item("Architectural review", "Fix plans", "x", "/arc/1/", nav="arc_list?mine=1"),
        Item("Violations", "Respond", "x", "/violations/1/", nav="violations?mine=1"),
        Item("Owner requests", "Reply", "x", "/requests/1/", nav="requests?mine=1"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    nav = _get(client, owner).context["nav"]
    by_label = {i["label"]: i["count"] for s in nav["sections"] for i in s["items"]}
    # 0.69.0: each entry counts its own items; the My home heading counts all three.
    assert by_label["My requests"] == 1
    assert by_label["Home change requests (ARC)"] == 1 and by_label["Violation notices"] == 1
    assert next(s for s in nav["sections"] if s["title"] == "My home")["count"] == 3


# --- 4. What you need to do -----------------------------------------------------------------


def _ballots_and_more():
    today = timezone.localdate()
    return [
        Item(
            "Voting",
            "Vote: fence",
            "x",
            "/votes/1/",
            side="home",
            kind="ballot",
            due=today + datetime.timedelta(days=5),
        ),
        Item(
            "Voting",
            "Election: board",
            "x",
            "/elections/1/",
            side="home",
            kind="ballot",
            due=today + datetime.timedelta(days=9),
        ),
        Item("Voting", "Survey: pool", "x", "/surveys/1/", side="home", kind="ballot"),
        Item("Owner requests", "Reply to the board", "x", "/requests/1/", side="home"),
        Item("My home", "Update your phone", "x", "/my-home/", side="home"),
        Item(
            "My account",
            "Late notice",
            "x",
            "/my-account/",
            side="home",
            due=today - datetime.timedelta(days=3),
        ),
    ]


def _two_more():
    return [
        Item("My home", "Renew your pool pass", "x", "/pool/", side="home"),
        Item("My home", "Confirm your mailing address", "x", "/mail/", side="home"),
    ]


def test_what_you_need_to_do_groups_ballots_and_shows_three(client, monkeypatch):
    owner = make_member(lots=[LotFactory()])
    monkeypatch.setattr(my_items, "items_for", lambda user: _ballots_and_more() + _two_more())
    html = _get(client, owner).content.decode()
    card = html.split('data-testid="what-you-need"', 1)[1].split("</section>", 1)[0]
    # Owner 2026-12-03: For you to do's top step, then three rows.
    assert card.count('data-testid="home-step"') == 3
    # Overdue first: the top step.
    top = card.split('data-testid="owner-banner"', 1)[1].split("<ol", 1)[0]
    assert "Late notice" in top
    # b067 (WD-HOME-003): "waiting for you", not "open" (the Votes page's word for all).
    assert "Votes and surveys: 3 waiting for you" in card
    assert f'href="{reverse("voting")}"' in card
    assert "Vote: fence" not in card and "Survey: pool" not in card
    # The counts still count every item: 8, and "See all 8".
    assert re.search(r'data-testid="what-you-need-count">8<', card)
    assert "to do)" not in html and 'data-testid="owner-more"' not in html
    # An owner has no My items: the rest unfolds in place, so every counted
    # item is listed.
    assert 'data-testid="home-steps-all">See all 8</summary>' in card
    # Six rows stand for the eight items: the top, three, two behind See all.
    assert card.count('data-testid="home-step-more"') == 2


def test_see_all_goes_to_my_items_for_who_may_open_it(client, monkeypatch):
    board = make_member(board=True, lots=[LotFactory()])
    monkeypatch.setattr(my_items, "items_for", lambda user: _ballots_and_more() + _two_more())
    html = _get(client, board, mode="home").content.decode()
    card = html.split('data-testid="what-you-need"', 1)[1].split("</section>", 1)[0]
    assert card.count('data-testid="home-step"') == 3
    # b067: See all opens the home side's list, with the same total.
    assert f'href="{reverse("my_items")}?side=home" data-testid="home-steps-all">See all 8' in card
    assert 'data-testid="home-step-more"' not in card


def test_no_see_all_when_the_rows_stand_for_every_item(client, monkeypatch):
    owner = make_member(lots=[LotFactory()])
    items = [i for i in _ballots_and_more() if i.kind == "ballot"] + [
        Item("Owner requests", "Reply to the board", "x", "/requests/1/", side="home")
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    card = _get(client, owner).content.decode().split('data-testid="what-you-need"', 1)[1]
    card = card.split("</section>", 1)[0]
    # Owner 2026-12-03: the top step and one row stand for all 4.
    assert card.count('data-testid="owner-banner"') == 1
    assert card.count('data-testid="home-step"') == 1
    assert 'data-testid="home-steps-all"' not in card


def test_one_ballot_keeps_its_own_row():
    from core import dashboard_zones as zones

    owner = make_member(lots=[LotFactory()])
    one = [_ballots_and_more()[0]]
    week = zones.this_week(owner, one, side="home", limit=3, group_ballots=True)
    assert [r.title for r in week.rows] == ["Vote: fence"]
    assert week.shown == week.total == 1


def test_grouped_row_counts_as_its_items():
    from core import dashboard_zones as zones

    owner = make_member(lots=[LotFactory()])
    items = _ballots_and_more()
    week = zones.this_week(owner, items, side="home", limit=3, group_ballots=True)
    grouped = next(r for r in week.rows if r.item.kind == zones.BALLOT_GROUP)
    assert grouped.stands_for == 3 and grouped.label == "Vote"
    assert week.total == 6
    assert week.shown == sum(r.stands_for for r in week.rows) == 5
    # Without grouping (Board Mode's next steps) nothing changes.
    plain = zones.this_week(owner, items, side="home", limit=None)
    assert len(plain.rows) == 6 and all(r.stands_for == 1 for r in plain.rows)
