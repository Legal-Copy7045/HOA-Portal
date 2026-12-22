"""0.53.0 walkthrough, remaining fixes: the desktop menu drawn above the page
(WD-008), one name per settings page (WD-001, WD-002), the tenant's survey
breadcrumb (WD-006), "Votes and results" for non-voters and an inventory of
every menu section (WD-007), the backup sign-in to-do's link text (WD-019),
ARC review queue (WD-020) and Resale certificates under Homes and owners
(WD-016)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import nav_labels, navigation
from core.tests.test_nav_streamline import _contact, _former_owner

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static/css/site.css").read_text()
WALK = (ROOT / "regression/walkthrough.js").read_text()


def _entries(response):
    return [i for s in response.context["nav"]["sections"] for i in navigation.entries(s)]


def _labels(client, user, url=None):
    client.force_login(user)
    return [i["label"] for i in _entries(client.get(url or reverse("home")))]


def _h1(html):
    found = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    return re.sub(r"<[^>]+>", "", found.group(1)).strip() if found else ""


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


# --- WD-008: the desktop menu is its own scroll area above the page ------------------------


def test_desktop_sidebar_scrolls_on_its_own_above_page_content():
    rule = re.search(r"\n\.sidebar \{[^}]*\}", CSS).group(0)
    for part in ("position: sticky", "height: 100vh", "overflow-y: auto", "z-index: 25"):
        assert part in rule, part
    # The dashboard timeline's dots are positioned inside their own row, under the menu.
    assert ".timeline li { position: relative;" in CSS
    assert int(re.search(r"z-index: (\d+)", rule).group(1)) > 5  # above sticky page bars


def test_walkthrough_menu_capture_draws_the_menu_on_top():
    assert "zIndex: '1000'" in WALK


# --- WD-007: the inventory records every section, open or collapsed ------------------------


def test_walkthrough_inventory_reads_every_menu_section():
    # A staff member's own sections sit in .nav-own after the work sections (D100).
    assert "document.querySelectorAll('#sidebar .nav .nav-section')" in WALK
    assert "open: sec.tagName === 'DETAILS' ? sec.open : true" in WALK


def test_manager_and_auditor_see_votes_and_results(client):
    # D-MENUS (owner 2026-12-02): one name for every role, "Votes and
    # surveys"; the read-only note stays for those who never vote.
    for role in (Role.MANAGER, Role.AUDITOR):
        user = make_member(roles=[role])
        labels = _labels(client, user)
        assert "Votes and surveys" in labels and "Votes and results" not in labels, role
        html = client.get(reverse("voting")).content.decode()
        assert _h1(html) == "Votes and surveys"
        assert "only owners vote" in html


def test_owners_and_the_board_keep_voting(client, board):
    owner = make_member(lots=[LotFactory()])
    assert "Votes and surveys" in _labels(client, owner)
    assert _h1(client.get(reverse("voting")).content.decode()) == "Votes and surveys"
    assert nav_labels.voting_label(board) == "Votes and surveys"


# --- WD-006: the tenant's breadcrumb on a survey says Surveys --------------------------------


def _open_survey(board):
    from governance import surveys

    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Pool hours",
        audience="residents",
        opens_on=today,
        closes_on=today + timedelta(days=7),
        actor=board,
    )
    surveys.add_question(survey, kind="text", prompt="Anything else?", actor=board)
    return surveys.open_survey(survey, actor=board)


def test_tenant_survey_breadcrumb_says_surveys(client, board):
    survey = _open_survey(board)
    lot = LotFactory()
    make_member(lots=[lot])  # the owner, which opens the home's account
    tenant = _contact(lot, "tenant")
    # D-MENUS: the tenant reads the same name as everyone.
    assert "Votes and surveys" in _labels(client, tenant)
    html = client.get(reverse("survey_detail", args=[survey.pk])).content.decode()
    assert f'<a href="{reverse("voting")}?type=surveys">Votes and surveys</a> /' in html
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    html = client.get(reverse("survey_detail", args=[survey.pk])).content.decode()
    assert f'<a href="{reverse("voting")}?type=surveys">Votes and surveys</a> /' in html


# --- WD-001 / WD-002: Settings, Community settings, Site settings ---------------------------


def test_board_settings_has_community_settings_as_a_tile(client, board):
    client.force_login(board)
    html = client.get(reverse("settings_hub")).content.decode()
    assert _h1(html) == "Settings"
    # 0.78.0: under the Setup heading, beside the Setup guide's card.
    tiles = html.split('id="sg-setup"', 1)[1].split('id="sg-home"', 1)[0]
    assert f'href="{reverse("community_settings")}"' in tiles
    assert "<strong>Community settings" in tiles
    assert 'id="all-rules"' not in html  # no footnote any more
    page = client.get(reverse("community_settings")).content.decode()
    assert _h1(page) == "Community settings"


def test_manager_and_auditor_read_community_settings_by_the_same_name(client):
    for role in (Role.MANAGER, Role.AUDITOR):
        user = make_member(roles=[role])
        client.force_login(user)
        response = client.get(reverse("home"))
        item = next(i for i in _entries(response) if i["name"] == "settings_hub")
        assert item["label"] == "Community settings"
        assert item["url"] == reverse("community_settings")
        assert _h1(client.get(item["url"]).content.decode()) == "Community settings"


def test_sysadmin_settings_is_site_settings(client, settings):
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    item = next(i for i in _entries(client.get(reverse("home"))) if i["name"] == "settings_hub")
    assert item["label"] == "Site settings"
    html = client.get(reverse("settings_hub")).content.decode()
    assert _h1(html) == "Site settings"
    assert "Logo and sign-in page picture." in html
    branding = client.get(reverse("branding_settings")).content.decode()
    assert f'<a href="{reverse("settings_hub")}">Site settings</a> /' in branding


def test_sysadmin_without_demo_data_still_has_site_settings(client, settings):
    """Branding and Microsoft Clarity (0.77.0): the hub stays."""
    settings.SEED_DEMO_ALLOWED = False
    sysadmin = make_member(roles=[Role.SYSADMIN])
    labels = _labels(client, sysadmin)
    assert "Site settings" in labels


def test_setup_means_only_the_wizard():
    hub = {row[1]: row for row in navigation.HUBS["settings_hub"]}
    assert hub["setup_home"][0] == "Setup guide"
    assert hub["branding_settings"][4] == "Logo and sign-in page picture."
    assert "citation" in hub["community_settings"][4]


# --- WD-019: the backup sign-in to-do's link is its title -----------------------------------


def test_former_owner_backup_sign_in_link_text_is_short(client):
    # Owner 2026-12-21 (fewer nudges): homeowners, former owners included, get no
    # backup to-do; a board member still does, with the short link text.
    former = _former_owner()
    client.force_login(former)
    html = client.get(reverse("home")).content.decode()
    links = re.findall(r'<a class="title todo-main" href="[^"]*">([^<]*)</a>', html)
    assert "Add a backup sign-in method" not in links
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    html = client.get(reverse("my_items") + "?side=home").content.decode()
    links = re.findall(r'<a class="title todo-main" href="[^"]*">([^<]*)</a>', html)
    assert "Add a backup sign-in method" in links
    # The description follows, outside the link.
    assert re.search(
        r'>Add a backup sign-in method</a> <span class="small muted todo-detail">'
        r'(<span class="todo-area">[^<]*</span> · )?A second passkey',
        html,
    )
    assert '.todo-link .todo-main::after { content: ""; position: absolute; inset: 0; }' in CSS


# --- WD-020: ARC review queue ----------------------------------------------------------------


def test_arc_reviewer_sees_arc_review_queue(client):
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    client.force_login(reviewer)
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    labels = [i["label"] for i in _entries(client.get(reverse("home")))]
    assert "ARC review queue" in labels and "Architectural review" not in labels
    assert _h1(client.get(reverse("arc_list")).content.decode()) == "ARC review queue"
    # Owners keep Home change requests (ARC).
    assert (
        _h1(client.get(reverse("arc_list") + "?mine=1").content.decode())
        == "Home change requests (ARC)"
    )


# --- WD-016: Resale certificates under Homes and owners; records requests a tab -------------


def test_resale_certificates_sit_under_homes_and_owners(client, board):
    client.force_login(board)
    html = client.get(reverse("resales")).content.decode()
    crumbs = html.split('class="crumbs"', 1)[1].split("</nav>", 1)[0]
    assert f'<a href="{reverse("lot_list")}">Homes and owners</a> /' in crumbs
    assert "Finance overview" not in crumbs
    homes = client.get(reverse("lot_list")).content.decode()
    assert f'href="{reverse("resales")}" data-testid="resales-link"' in homes


def test_owner_resale_crumb_stays_my_account(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    html = client.get(reverse("resales")).content.decode()
    crumbs = html.split('class="crumbs"', 1)[1].split("</nav>", 1)[0]
    assert "My account" in crumbs and "Homes and owners" not in crumbs
    homes = client.get(reverse("lot_list"))
    assert homes.status_code in (403, 404)


def test_records_requests_is_a_tab_of_requests():
    assert "records_requests" not in navigation.SUBPAGES.get("requests", [])  # 0.69.0
