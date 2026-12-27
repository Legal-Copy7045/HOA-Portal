"""0.88.0 (owner feedback 2026-12-08): layout and wording polish."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static/css/site.css").read_text()


def test_radio_buttons_are_true_circles_everywhere():
    tail = CSS.split("A radio is a fixed 18 px circle", 1)[1]
    rule = tail.split("}", 1)[0]
    assert "width: 18px !important" in rule and "height: 18px !important" in rule
    assert "flex: 0 0 18px" in rule and "border-radius: 50%" in rule
    # The choice cards no longer let a radio stretch ("width: auto" was the oval).
    assert ".choice input { width: auto" not in CSS


def test_chips_never_wrap():
    assert ".status, .badge, .badge-count, .chip, .date-chip { white-space: nowrap; }" in CSS
    # One exception: a phone whose reader set the browser's text to about double (0.207.0).
    start = CSS.index("@media (max-width: 17rem) {")
    css = CSS[:start] + CSS[CSS.index("\n}\n", start) :]
    for line in css.splitlines():
        if (".status" in line or ".badge" in line) and "{" in line:
            assert "white-space: normal" not in line, line


def test_event_titles_in_coming_up_have_no_underline_until_hover_or_focus():
    assert ".hub-dates .grow > a:first-child, .oc-coming a.title { text-decoration: none; }" in CSS
    assert ".hub-dates .grow > a:first-child:focus-visible" in CSS
    assert ".todo-link:focus-visible .title" in CSS


def test_menu_groups_remember_each_persons_choice_per_group():
    js = (ROOT / "static/js/app.js").read_text()
    assert 'var key = "nav-group:" + group.getAttribute("data-nav-group");' in js
    assert 'group.addEventListener("toggle"' in js


@pytest.mark.django_db
def test_the_menu_title_drops_the_redundant_portal(client):
    from django.urls import reverse

    from community.tests.factories import make_member

    board = make_member(board=True)
    client.force_login(board)
    html = client.get(reverse("home")).content.decode()
    brand = html.split('class="brand-name"', 1)[1].split("</span>", 1)[0]
    assert "portal" not in brand.lower()


def test_the_statement_title_has_room_above_the_names():
    source = (ROOT / "ledger/letters.py").read_text()
    # A statement on its own first page has its title below the names (D-ONE-SHEET).
    assert (
        '("title", f"{title} as of {_long(as_of)}"),\n'
        '            *([] if stamped else [("space", ""), ("gap", ""), ("gap", "")]),' in source
    )


def test_no_invitation_tells_people_to_ignore_it():
    from accounts import invite_email

    for name in ("invite_email", "rollout"):
        text = (ROOT / f"accounts/{name}.py").read_text()
        assert "you can ignore this email" not in text
        assert "weren't expecting" not in text and "Not sure this" not in text
    assert "added as a member of" in invite_email.why_line(
        {
            "association": "Oak Creek Farms",
            "portal_address": "portal.example.org",
            "contact": "board@example.org",
        }
    )
    assert (
        "ignore"
        not in (ROOT / "operations/vendor_onboarding.py")
        .read_text()
        .split("Never send a tax ID")[1]
        .split("send_mail")[0]
    )


def test_the_page_crawl_fails_on_the_layout_faults_the_owner_found_by_eye():
    js = (ROOT / "regression/walkthrough.js").read_text()
    for name in (
        "every circle is round (width equals height)",
        "status chips stay on one line",
        "buttons in a row share height and top",
        "event titles are not underlined at rest",
        "has no sideways scroll",
    ):
        assert name in js, name
    assert "borderTopLeftRadius !== '50%'" in js and "list('wrapped')" in js
