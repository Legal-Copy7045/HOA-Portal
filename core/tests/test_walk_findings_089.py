"""0.89.0: the first nightly walkthrough's findings (0.88.1, every role on
desktop and phone; owner 2026-12-09: "hide the links, put them all in
0.89.0").

P1  A link is shown only to a login the page's own permission lets in
    (``core.policy``, never a role name): Approval rules on the Security page,
    My requests on Change name and a request's breadcrumb, Accounting setup on
    the books pages, a deed file on an account change. Every menu entry and
    hub tile opens for each role (no 403, no redirect).
P2  Status chips stay on one line and the line around them still fits a
    390 px phone.
P3  The homeowner banner's slip link is a phone tap target.
P4  The Settings tile "Features" and the page it opens read the same.
P5  Links point at their final address: the Features tile and People's
    link, a committee discussion's breadcrumb, a meeting's paper notices.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import navigation, policy
from core.tests.test_nav_streamline import _draw, role_users

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static/css/site.css").read_text()
TEMPLATES = ROOT / "templates"


def _html(client, user, url) -> str:
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.content.decode()


def _hrefs(html: str) -> set[str]:
    return {h.replace("&amp;", "&") for h in re.findall(r'href="(/[^"#]*)', html)}


# --- P1: links only for logins that may open them ------------------------------------------


@pytest.mark.parametrize(
    "who, shown",
    [("board", True), ("sysadmin", True), ("manager", False), ("auditor", False)],
)
def test_approval_rules_link_follows_the_pages_permission(client, who, shown):
    user = {
        "board": lambda: make_member(board=True),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    html = _html(client, user, reverse("security_level"))
    target = reverse("approval_rules")
    assert (target in _hrefs(html)) is shown
    assert "Approval rules" in html  # the words stay, as plain text
    assert policy.can(user, "approval_rules.view") is shown
    assert client.get(target).status_code == (200 if shown else 403)


def test_name_change_page_offers_my_requests_only_to_who_can_send_one(client):
    from core.tests.test_nav_streamline import _contact

    sysadmin = make_member(roles=[Role.SYSADMIN])
    html = _html(client, sysadmin, reverse("my_name_change"))
    mine = reverse("requests") + "?mine=1"
    assert mine not in _hrefs(html)
    assert client.get(mine).status_code == 403

    lot = LotFactory()
    make_member(lots=[lot])
    contact = _contact(lot, "authorized")
    html = _html(client, contact, reverse("my_name_change"))
    assert mine in _hrefs(html)
    assert client.get(mine).status_code == 200


def _request_for(owner, lot):
    from operations import services

    return services.submit_request(
        lot=lot,
        actor=owner,
        request_type="general",
        subject="Fictional gate squeak",
        description="The side gate squeaks.",
    )


@pytest.mark.parametrize("who", ["owner", "board", "auditor", "manager"])
def test_a_requests_breadcrumb_opens_for_whoever_reads_the_request(client, who):
    board = make_member(board=True, lots=[LotFactory()])
    lot = LotFactory()
    owner = make_member(lots=[lot])
    req = _request_for(owner, lot)
    user = {
        "owner": owner,
        "board": board,
        "auditor": make_member(roles=[Role.AUDITOR]),
        "manager": make_member(roles=[Role.MANAGER]),
    }[who]
    client.force_login(user)
    response = client.get(reverse("request_detail", args=[req.pk]))
    if response.status_code != 200:
        pytest.skip(f"the {who} does not read this request")
    crumbs = response.content.decode().split('class="crumbs"', 1)[1].split("</div>", 1)[0]
    for href in _hrefs(crumbs):
        assert client.get(href).status_code == 200, (who, href)
    if who == "owner":
        assert reverse("requests") + "?mine=1" in _hrefs(crumbs)
    if who == "auditor":
        assert reverse("requests") + "?mine=1" not in _hrefs(crumbs)


def test_accounting_setup_link_only_for_who_may_set_up(client):
    board = make_member(board=True)
    auditor = make_member(roles=[Role.AUDITOR])
    setup = reverse("accounting") + "?tab=setup"
    for user, shown in ((board, True), (auditor, False)):
        html = _html(client, user, reverse("general_ledger"))
        assert (setup in _hrefs(html)) is shown, user
        assert policy.can(user, "accounting.manage") is shown
    assert client.get(setup).status_code == 403  # the auditor, last signed in


def test_templates_gate_the_links_they_used_to_offer_everyone():
    """The links the crawl found, each behind its page's own check."""
    checks = {
        "core/security_level.html": 'user|can:"approval_rules.view"',
        "core/_security_step.html": 'user|can:"approval_rules.view"',
        "community/name_change.html": 'user|can:"request.submit"',
        "ledger/general_ledger.html": 'user|can:"accounting.manage"',
        "ledger/books/statements.html": 'user|can:"accounting.manage"',
        "ledger/reconcile.html": 'user|can:"accounting.manage"',
        "community/_change_details.html": "user|can_view_deed:ch",
        "governance/meeting/_workspace.html": "paper.by_hand",
        "operations/request_detail.html": 'crumb == "mine"',
    }
    for name, guard in checks.items():
        assert guard in (TEMPLATES / name).read_text(), name


def test_the_deed_filter_is_the_download_views_own_check():
    from community import account_views
    from core.templatetags import portal

    source = Path(portal.__file__).read_text()
    assert "from community.account_views import can_view_deed as check" in source
    assert "can_view_deed(request.user, change)" in Path(account_views.__file__).read_text()


def _menu_and_tile_urls(client, user) -> set[str]:
    urls = set()
    for _mode, response in _draw(client, user):
        for section in response.context["nav"]["sections"]:
            for item in navigation.entries(section):
                urls.add(item["url"])
        request = response.wsgi_request
        groups = policy.roles_for(user).groups
        for hub in navigation.HUBS:
            if hub == "voting":
                continue  # never drawn as tiles: the page lists them itself
            for link in navigation.hub_links(request, hub, groups):
                urls.add(link["url"])
    return urls


@pytest.mark.parametrize(
    "who",
    [
        "owner",
        "authorized",
        "view_only",
        "tenant",
        "former_owner",
        "board",
        "manager",
        "arc_reviewer",
        "auditor",
        "sysadmin",
    ],
)
def test_every_menu_entry_and_hub_tile_opens_for_each_role(client, who):
    """No dead end (403/404) and no detour (a redirect) behind a menu entry
    or a hub tile, in either mode."""
    user = role_users(make_member(board=True, lots=[LotFactory()]))[who]
    client.force_login(user)
    urls = _menu_and_tile_urls(client, user)
    assert urls
    wrong = {}
    for url in sorted(urls):
        code = client.get(url).status_code
        if code != 200:
            wrong[url] = code
    assert not wrong, (who, wrong)


# --- P2 and P3: chips on one line, a tap target -----------------------------------------------


def test_chips_never_wrap_and_never_grow_into_a_tap_target():
    assert ".status, .badge, .badge-count, .chip, .date-chip { white-space: nowrap; }" in CSS
    # A chip in a flex row (.meta beside a 44 px link or button) was stretched to the row's
    # height and measured as two lines on a phone (walkthrough P2).
    assert ".status, .badge, .badge-count, .chip { align-self: center; }" in CSS
    assert "a.status, a.badge { min-height: 0; }" in CSS
    assert "a.chip-link { display: inline-flex;" in CSS


def test_the_no_login_chip_sits_inside_its_link():
    html = (TEMPLATES / "community/person_detail.html").read_text()
    assert (
        '<a class="chip-link" href="#login" data-testid="login-status"><span class="status' in html
    )
    assert '<a class="status' not in html


def test_the_banner_slip_link_is_a_phone_tap_target():
    rule = CSS.split("a.owner-banner-line {", 1)[1].split("}", 1)[0]
    assert "min-height: 40px" in rule and "inline-flex" in rule


# --- P4: the Features tile and its page read the same ----------------------------------------


def test_features_tile_and_page_heading_agree(client):
    board = make_member(board=True)
    client.force_login(board)
    request = client.get(reverse("settings_hub")).wsgi_request
    tile = next(
        t for t in navigation.hub_links(request, "settings_hub") if t["name"] == "feature_settings"
    )
    html = client.get(tile["url"]).content.decode()
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1).strip()
    assert h1 == tile["label"] == "Features"
    # Every other step still says it is setup (WT-017).
    html = client.get(reverse("setup_step", args=["vendors"])).content.decode()
    assert "<h1>Setup: Vendors</h1>" in html


# --- P5: links point at their final address ---------------------------------------------------


def test_features_links_go_straight_to_the_page(client):
    final = reverse("setup_step", args=["features"])
    assert navigation._url("feature_settings") == final
    assert navigation._url("feature_settings?x=1") == final + "?x=1"  # the query is kept
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(reverse("feature_settings"))["Location"] == final  # the old address
    assert client.get(final).status_code == 200
    assert navigation._url("setup_home") == reverse("settings_hub") + "#setup"


REDIRECT_ONLY = ("feature_settings", "committees", "setup_home")


def test_no_template_links_to_an_address_that_only_redirects():
    """Addresses kept only for old bookmarks (they redirect on GET for the
    people who reach them from a page): templates link to the final page."""
    pattern = re.compile(r"\{% url '(" + "|".join(REDIRECT_ONLY) + r")' %\}")
    found = [
        str(p.relative_to(TEMPLATES))
        for p in TEMPLATES.rglob("*.html")
        if pattern.search(p.read_text())
    ]
    assert not found, found


def test_a_committee_discussions_breadcrumb_is_the_list_the_login_lands_on(client):
    from governance.committee_views import committees_crumb

    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    assert committees_crumb(board) == ("Committees", reverse("committees_manage"))
    assert committees_crumb(make_member(roles=[Role.MANAGER])) == (
        "Committees",
        reverse("committees"),
    )
    assert committees_crumb(owner)[1] == reverse("board_and_committees")
    for user in (board, owner):
        client.force_login(user)
        assert client.get(committees_crumb(user)[1]).status_code == 200


def test_paper_notices_are_offered_by_hand_only_for_an_old_notice():
    from comms import services

    source = Path(services.__file__).read_text()
    assert '"by_hand": bool(papermail.legacy_meetings([meeting]))' in source


# --- P6: Send by email and Send by paper mail on one row ---------------------------------------


def test_send_by_email_and_by_mail_share_one_row():
    """The shared send-a-PDF partial (resale certificate, statement, notices, letters): both
    actions on one row at the same height, the mail class sized to its content beside its own
    button; on a phone the row wraps between the groups without stretching the select."""
    rule = CSS.split("\n.send-document > .actions {", 1)[1].split("}", 1)[0]
    assert "display: flex" in rule and "flex-wrap: wrap" in rule and "align-items: center" in rule
    group = CSS.split("\n.send-document .inline-form {", 1)[1].split("}", 1)[0]
    assert "display: inline-flex" in group and "flex: 0 0 auto" in group
    select = CSS.split("\n.send-document .inline-form select[name=mail_class] {", 1)[1]
    select = select.split("}", 1)[0]
    # Sized to the chosen class, not the longest option, and never stretched.
    assert "flex: none" in select and "width: auto" in select and "field-sizing: content" in select
    assert ".send-document .actions button { min-height: 44px; width: auto; flex: none; }" in CSS
    # On a phone the mail button stays beside its class while they fit.
    assert '.send-document .inline-form > button[data-testid="send-mail"] { flex: none; }' in CSS
    # Inside a decide row on a phone, the select is no longer stretched either.
    assert (
        ".decide-row .send-document .inline-form select { flex: 1 1 auto; max-width: none; }"
        not in CSS
    )
    # The partial keeps one group per channel, the mail class inside the mail form.
    html = (TEMPLATES / "comms/partials/send_document.html").read_text()
    mail_form = html.split('class="inline-form"', 1)[1].split("</form>", 1)[0]
    assert 'name="mail_class"' in mail_form and 'data-testid="send-mail"' in mail_form
    assert html.index('data-testid="send-mail-route"') > html.index("</div>")  # under the row
