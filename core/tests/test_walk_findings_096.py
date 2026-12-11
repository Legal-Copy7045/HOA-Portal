"""Fixes for the crawl findings the 0.91.0 nightly walk listed (0.96). Layout itself is
checked in a browser by the walkthrough (regression/walkthrough.js); these tests pin the
shared CSS rules and the markup they rely on.

- Tap targets (40 findings): the "Waiting for you" strip's links were 32 px on a phone,
  the Inbox subject 26 px, a one-word "Remove" button 26 px.
- Off the screen (14): Appearance's three modes on My profile spilled 3 px out of the
  card on a phone; a long "Test mode: nothing is mailed" chip spilled out of its column
  on Print and mail service.
- Links through a redirect (4): the setup step's Committees link and My requests' "All
  requests" went through the old addresses' redirects.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse

from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - the shared fixture
from comms.tests.test_print_mail_docupost import d  # noqa: F401 - the shared fixture
from community.tests.factories import LotFactory, make_member
from core import features

pytestmark = pytest.mark.django_db

RAW = (Path(dj_settings.BASE_DIR) / "static" / "css" / "site.css").read_text()
CSS = re.sub(r"/\*.*?\*/", "", RAW, flags=re.S)


def _phone_rules(selector: str) -> list[str]:
    """Bodies of every rule for ``selector`` inside a (max-width: 820px) block."""
    out = []
    for m in re.finditer(r"@media \(max-width: 820px\) \{", CSS):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        block = CSS[m.end() : i]
        for r in re.finditer(r"([^{}]+)\{([^{}]*)\}", block):
            if selector in [s.strip() for s in r.group(1).split(",")]:
                out.append(r.group(2))
    return out


def _min_height(selector: str) -> int:
    best = 0
    for body in _phone_rules(selector):
        m = re.search(r"min-height:\s*(\d+)px", body)
        if m:
            best = max(best, int(m.group(1)))
    return best


@pytest.mark.parametrize(
    "selector",
    [
        ".waiting-strip-list a",
        ".waiting-strip-list a.tap",
        ".inbox-cell-subject > a.title",
        "form.inline > button.link",
    ],
)
def test_phone_tap_targets_are_44_px(selector):
    assert _min_height(selector) >= 44, selector


def test_the_waiting_strip_rule_comes_after_its_32_px_desktop_rule():
    # Same specificity: the phone rule must come later in the file to win.
    desktop = CSS.index(
        ".waiting-strip-list a { display: inline-flex; align-items: center; min-height: 32px; }"
    )
    phone = CSS.index(
        "@media (max-width: 820px) { .waiting-strip-list a, .waiting-strip-list a.tap { "
        "min-height: 44px; } }"
    )
    assert phone > desktop


def test_appearance_modes_share_the_cards_width_on_a_phone():
    seg = " ".join(_phone_rules(".segmented"))
    assert "min-width: 0" in seg and "max-width: 100%" in seg
    label = " ".join(_phone_rules(".segmented label"))
    assert "flex: 1 1 0" in label and "min-width: 0" in label


def test_print_and_mail_state_chip_is_one_short_word_and_the_rest_is_text(client, d, settings):  # noqa: F811
    settings.CLICK2MAIL_USERNAME = ""
    client.force_login(d["board"])
    page = html.unescape(client.get(reverse("print_mail_choice")).content.decode())
    # PostGrid's test key: the chip says Test mode, the words follow as text.
    assert re.search(
        r'<span class="badge tone-warning">Test mode</span> '
        r'<span class="small">Nothing is mailed\.</span>',
        page,
    )
    assert '<span class="badge tone-danger">Not set up</span>' in page
    assert (
        '<span class="badge tone-warning">Set up</span> '
        '<span class="small">Sandbox Mode is shown after the first letter.</span>' in page
    )
    # No chip carries a sentence.
    for chip in re.findall(r'<span class="badge[^"]*">([^<]*)</span>', page):
        assert ":" not in chip and len(chip) <= 20, chip


def test_the_setup_steps_committees_link_goes_where_it_lands(client):
    board = make_member(board=True)
    features.set_feature("committees", True, actor=board)
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["committees"])).content.decode()
    assert f'href="{reverse("committees_manage")}"' in page
    assert f'href="{reverse("committees")}"' not in page


def test_my_requests_all_requests_opens_the_inbox_directly(client):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    page = client.get(reverse("requests") + "?mine=1").content.decode()
    assert f'href="{reverse("inbox")}?view=owners">All requests' in page
    assert f'href="{reverse("requests")}">All requests' not in page
