"""Layout and usability fixes from the 0.60.0 walkthrough: phone tap targets
on the dashboard and Finance overview (D48), the last button clear of the
phone tab bar, Board permissions folded by area with 44 px tick boxes, the
roll-out's send page (wrapped preview, folded recipients, the button near the
top), links a viewer could only open into a 403 (Testers, Keys and
connections, System status) shown to those who may open them, and the
Getting started tour's tile named as its page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member

pytestmark = pytest.mark.django_db

CSS = (Path(dj_settings.BASE_DIR) / "static" / "css" / "site.css").read_text()


def _rule(selector: str) -> str:
    """The declarations of every rule whose selector list contains ``selector``."""
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    found = [
        m.group(2)
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [s.strip() for s in m.group(1).split(",")]
    ]
    assert found, f"no rule for {selector}"
    return " ".join(found)


def _phone_block(start: str) -> str:
    """The text of the phone (max-width: 640px) block that follows ``start``."""
    at = CSS.index(start)
    block = CSS.index("@media (max-width: 640px)", at)
    return CSS[block : CSS.index("\n}\n", block)]


# --- The last button clears the phone tab bar (0.60.0 walkthrough, board effort) -----------


def test_the_content_clears_the_tab_bar_and_the_safe_area():
    assert re.search(r"--tabbar-h:\s*56px", CSS)
    assert "min-height: var(--tabbar-h)" in _rule(".tabbar a")
    pad = _rule(".shell:has(.tabbar) .content")
    # At least the bar's own height, plus the phone's safe area: nothing sits under the bar.
    assert "var(--tabbar-h)" in pad and "env(safe-area-inset-bottom)" in pad
    assert re.search(r"padding-bottom:\s*calc\(var\(--tabbar-h\) \+ [0-9.]+rem", pad)
    # The sticky save bars stand on top of the bar, not under it.
    assert "bottom: calc(var(--tabbar-h) + env(safe-area-inset-bottom))" in CSS


# --- Tap targets (D48) -----------------------------------------------------------------------


def test_dashboard_rows_and_small_buttons_are_44px_on_a_phone():
    block = _phone_block("Phone tap targets (D48; 0.60.0 walkthrough)")
    for sel in (
        ".hub-rows a:not(.btn)",
        ".fund-figs dd > a",
        ".news-row form button",
        ".hub-foot a",
        ".hub-foot button.link",
        ".hub-step .step-links a",
        ".hub-step .step-links button.link",
    ):
        assert sel in block, sel
    assert block.count("min-height: 44px") >= 2 and "min-width: 44px" in block
    # Hide never wraps to "Hi / de": its form keeps its width beside the row.
    assert "flex: none" in _rule(".news-row form")
    assert "white-space: nowrap" in _rule(".news-row form button")


def test_preformatted_text_wraps_inside_its_card():
    rule = _rule("pre.wrap")
    assert "white-space: pre-wrap" in rule and "overflow-wrap: anywhere" in rule


# --- Board permissions on a phone ------------------------------------------------------------


def test_board_permissions_fold_by_area_with_44px_tick_boxes(client):
    board = make_member(board=True)
    client.force_login(board)
    # 0.68.0 (WD-BOARD-018): the whole matrix (?office=all) opens every area;
    # the page itself opens on your own office with the areas folded.
    page = client.get(reverse("board_permissions"), {"office": "all"}).content.decode()
    areas = re.findall(r"<details[^>]*data-testid=\"matrix-area\"[^>]*>", page)
    assert areas and all("data-collapse-narrow" in a and " open" in a for a in areas)
    own = client.get(reverse("board_permissions")).content.decode()
    folded = re.findall(r"<details[^>]*data-testid=\"matrix-area\"[^>]*>", own)
    assert len(folded) == len(areas) and not any(" open" in a for a in folded)
    boxes = re.findall(r"(.{0,40})<input type=\"checkbox\" name=\"a__", page)
    assert boxes and all(b.endswith('<label class="tap-check">') for b in boxes)
    assert "label.tap-check" in CSS and "min-width: 44px; min-height: 44px" in _rule(
        "label.tap-check"
    )


# --- The roll-out ----------------------------------------------------------------------------


def test_rollout_send_folds_the_recipients_below_the_button(client):
    from accounts.tests.test_rollout import _owner

    for i in range(3):
        _owner(f"Fold {i} (demo)", f"fold{i}@example.com")
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("rollout_send"), {"next": "3"}).content.decode()
    assert '<pre class="wrap small">' in page
    button = page.index("Send 3 invitations")
    folded = page.index('data-testid="rollout-recipients"')
    assert button < folded
    assert re.search(r"<summary>Who gets it \(3\)</summary>", page)
    # The details is closed: the list is one tap away, the form still sends everyone.
    assert not re.search(r"<details[^>]*rollout-recipients[^>]*\bopen\b", page)
    assert page.count('name="person"') == 3


def test_rollout_choose_boxes_are_44px_labels(client):
    from accounts.tests.test_rollout import _owner

    _owner("Choose (demo)", "choose@example.com")
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    boxes = re.findall(r"(.{0,30})<input type=\"checkbox\" name=\"person\"", page)
    assert boxes and all(b.endswith('<label class="tap-check">') for b in boxes)


# --- No link into a 403 ----------------------------------------------------------------------


@pytest.fixture
def test_system(settings):
    from comms import testmail

    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = "fallback-inbox@example.com"
    return settings


def test_board_pages_do_not_link_to_the_sysadmins_testers_page(client, test_system):
    assert PersonFactory()  # a community to set up
    testers = reverse("testers")
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(testers).status_code == 403
    for url in (reverse("setup_step", args=["server"]), reverse("server_tasks")):
        page = client.get(url).content.decode()
        assert f'href="{testers}"' not in page, url
    page = client.get(reverse("server_tasks")).content.decode()
    assert "The system administrator keeps the list on Testers." in page
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    assert client.get(testers).status_code == 200
    assert f'href="{testers}"' in client.get(reverse("server_tasks")).content.decode()


def test_the_test_box_page_links_keys_only_for_the_sysadmin(client, settings):
    settings.TEST_BOX_PUBLIC_KEY = ""
    keys = reverse("keys_connections")
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(keys).status_code == 403
    page = client.get(reverse("test_copy")).content.decode()
    assert f'href="{keys}"' not in page
    assert "the system administrator can change this on Keys and connections" in page
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    assert f'href="{keys}"' in client.get(reverse("test_copy")).content.decode()


def test_templates_gate_every_sysadmin_only_link():
    """A link to a sysadmin-only page in a template a board member can open sits
    inside a check of the same permission the page's view requires."""
    base = Path(dj_settings.BASE_DIR) / "templates"
    gated = {
        "templates/core/server_tasks.html": ("testers", "testers.manage"),
        "templates/community/person_detail.html": ("testers", "testers.manage"),
        "templates/core/test_copy.html": ("keys_connections", "system.manage_keys"),
        "templates/community/setup/step.html": ("testers", "testers.manage"),
        "templates/core/keys_change.html": ("system_status", "system.view_status"),
    }
    for rel, (name, perm) in gated.items():
        text = (base.parent / rel).read_text()
        for m in re.finditer(r"\{% url '" + name + r"' %\}", text):
            before = text[: m.start()]
            opened = before.rfind(f'{{% if user|can:"{perm}" %}}')
            assert opened != -1 and before.rfind("{% endif %}") < opened, (rel, name)


# --- Tile labels equal page headings ---------------------------------------------------------


def test_the_tour_tile_is_named_as_its_page(rf):
    from community.help_views import _tour

    owner = make_member(lots=[LotFactory()])
    labels = {t["label"]: t["url"] for t in _tour(owner)}
    assert labels.get("My requests") == reverse("requests") + "?mine=1"
    assert "Requests" not in labels
