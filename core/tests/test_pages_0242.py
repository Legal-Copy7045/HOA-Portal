"""Pages that say what is so, to whom it is so (D-PAGES-0242, issue #862)."""

from __future__ import annotations

import re

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from community import services, setup
from community.models import Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_directory_houses_0108 import _contact
from core import my_items
from core.models import FeatureSetting

pytestmark = pytest.mark.django_db


def _html(client, user, name, query="", **kw):
    client.force_login(user)
    return client.get(reverse(name, **kw) + query).content.decode()


# --- Ask the board (WD-007) ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "asks"), [("owner", True), ("manager", False), ("auditor", False), ("sysadmin", False)]
)
def test_ask_the_board_shows_only_to_logins_that_can_ask(client, who, asks):
    user = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN]),
    }[who]()
    page = _html(client, user, "help")
    assert ('data-testid="help-ask-board"' in page) is asks
    assert (f'href="{reverse("ask_board")}' in page) is asks


def test_a_view_only_contact_is_never_sent_to_a_page_that_refuses_them(client):
    from community import checklist

    lot = LotFactory()
    make_member(lots=[lot])
    viewer = _contact(lot, "view_only", "Vic Viewonly")
    assert "ask" not in {s.key for s in checklist.steps(viewer)}
    assert "ask" in {s.key for s in checklist.steps(make_member(lots=[LotFactory()]))}
    home = _html(client, viewer, "home")
    assert reverse("ask_board") not in home and "ask the board" not in home.lower()
    assert reverse("ask_board") not in _html(client, viewer, "my_account")


@pytest.mark.parametrize("state", ["portal_only", "used_up", "ready"])
@pytest.mark.parametrize("asks", [True, False])
def test_the_helpers_panel_offers_the_board_to_who_can_ask(client, monkeypatch, state, asks):
    from community import assistant

    FeatureSetting.objects.update_or_create(key=assistant.FEATURE, defaults={"enabled": True})
    monkeypatch.setattr(assistant, "state", lambda *a, **kw: state)
    user = make_member(lots=[LotFactory()]) if asks else make_member(roles=[Role.AUDITOR])
    page = _html(client, user, "search")
    panel = page.split('data-testid="assistant-panel"', 1)[1].split("</aside>", 1)[0]
    assert (f'href="{reverse("ask_board")}"' in panel) is asks


# --- One count (WD-015) -------------------------------------------------------------------


def _counts(client, board) -> tuple[int, int, int]:
    settings = _html(client, board, "community_settings")
    needs = _html(client, board, "setup_needs")
    mine = [i for i in my_items.items_for(board) if i.area == "Setup"]
    words = " ".join(f"{i.title} {i.detail}" for i in mine)
    return (
        int(re.search(r"(\d+) need a value or citation</a>", settings)[1]),
        int(re.search(r"(\d+) settings? from every step", needs)[1]),
        int(re.search(r"(\d+) (?:governing )?rules? (?:missing|needs?) a value", words)[1]),
    )


def test_settings_that_need_attention_are_counted_once(client):
    board = make_member(board=True)
    counts = _counts(client, board)
    assert len(set(counts)) == 1 and counts[0] == len(setup.open_rules()) > 1
    # The ones set on another page are named, with their link.
    needs = _html(client, board, "setup_needs")
    assert reverse("community_settings") + "#rule-dues.monthly_cents" in needs
    assert needs.count('data-testid="needs-row"') == counts[0] - needs.count("#rule-")
    services.set_rule(
        key="vote.min_open_days", value="10", citation="Bylaws § 2.11(a)", actor=board
    )
    assert _counts(client, board) == (counts[0] - 1,) * 3


def test_a_switched_off_features_settings_wait_until_it_is_on():
    from core import features

    every = {f.key: True for f in features.FEATURES}
    everything_on = {s.key for s in setup.open_rules(every)}
    everything_off = {s.key for s in setup.open_rules(dict.fromkeys(every, False))}
    assert everything_off and everything_off < everything_on


# --- Small layout points ------------------------------------------------------------------


def test_the_search_button_stands_beside_its_box(client):
    page = _html(client, make_member(lots=[LotFactory()]), "search")
    form = page.split('search-form" role="search">', 1)[1].split("</form>", 1)[0]
    assert "search-page-help" in form and '<p class="small muted"' not in form
    assert 'id="search-page-help"' in page


def test_the_sign_up_funnel_stacks_on_a_phone():
    row = {"label": "Invited", "n": "9", "lost": "2", "lost_share": "20%"}
    step = {"label": "Paying", "opened": "9", "on": "7", "left": "2", "left_share": "20%"}
    html = render_to_string(
        "analytics/_setup_funnel.html",
        {"funnel": {"any": True, "signups": [row], "steps": [step]}},
    )
    assert html.count('class="stack-sm"') == 2 and "data-wide" not in html
    for label in ("Did not get this far", "Share", "Left here"):
        assert f'data-label="{label}"' in html


def test_the_strip_and_the_pill_use_one_name_for_your_own_side(client):
    board = make_member(board=True, lots=[LotFactory()])
    page = _html(client, board, "violations")
    assert "Switch to Owner" in page and "Switch to Homeowner Mode" not in page
    arc = make_member(lots=[LotFactory()], roles=[Role.ARC_REVIEWER])
    page = _html(client, arc, "arc_list")
    assert "Switch to My home" in page and "Switch to Homeowner Mode" not in page


def test_helper_insights_says_where_it_is(client):
    page = _html(client, make_member(roles=[Role.SYSADMIN]), "helper_insights")
    crumbs = page.split('aria-label="Breadcrumb">', 1)[1].split("</nav>", 1)[0]
    assert crumbs.endswith("/ Helper insights")
