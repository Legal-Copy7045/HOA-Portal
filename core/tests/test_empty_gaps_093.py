"""Large empty gaps (owner 2026-12-11): pages where a short column sat beside a tall one with
more content below now continue the wide column instead (the walkthrough's emptyGaps rule;
browser checks of the layouts in regression/tests/test_empty_gaps.py)."""

import re
from pathlib import Path

from django.conf import settings

T = Path(settings.BASE_DIR) / "templates"
CSS = (Path(settings.BASE_DIR) / "static" / "css" / "site.css").read_text(encoding="utf-8")


def _split_flow(text):
    """The .split-flow block: the item, the side panel, then .split-after inside the same grid."""
    start = text.index('<div class="split split-flow">')
    aside = text.index("</aside>", start)
    after = text.index('<div class="split-after">', start)
    return start, aside, after


def test_the_agenda_item_draft_form_and_history_continue_the_wide_column():
    text = (T / "governance" / "agenda" / "item.html").read_text(encoding="utf-8")
    _start, aside, after = _split_flow(text)
    # Page order: the item, Board actions, then the draft form, history and emails (a phone
    # shows Board actions before the form, as before).
    assert aside < after
    tail = text[after:]
    for part in ('id="edit"', "<h2>History</h2>", '{% related_emails "agenda_item" item %}'):
        assert part in tail, part
    assert text.count('id="edit"') == 1


def test_the_vendor_details_form_continues_the_wide_column():
    text = (T / "operations" / "vendor_detail.html").read_text(encoding="utf-8")
    start, aside, after = _split_flow(text)
    assert aside < after
    assert "<h3>Details</h3>" in text[after:] and "<h3>Details</h3>" not in text[start:aside]


def test_site_use_puts_the_long_table_in_the_wide_column():
    text = (T / "analytics" / "site_use.html").read_text(encoding="utf-8")
    entries = text.index('data-testid="site-use-entries"')
    devices = text.index('data-testid="site-use-devices"')
    split = text.rindex('<div class="split">', 0, entries)
    assert entries < devices and "<aside>" in text[entries:devices]
    assert split < entries


def test_the_split_flow_css_places_the_panel_beside_and_the_rest_under_the_item():
    assert re.search(
        r"\.split\.split-flow > aside \{ grid-column: 2; grid-row: 1 / span 2; \}", CSS
    )
    assert re.search(r"\.split\.split-flow > \.split-after \{ grid-column: 1; grid-row: 2;", CSS)
    # One column (phone): the page's own order.
    phone = CSS[CSS.index("@media (max-width: 960px) {\n  .grid-4") :]
    phone = phone[: phone.index("\n}") + 2]
    assert (
        ".split.split-flow > aside, .split.split-flow > .split-after "
        "{ grid-column: auto; grid-row: auto; }"
    ) in phone


def test_item_pages_can_move_the_details_under_the_conversation():
    assert '.item-layout.side-under-main { grid-template-areas: "main top" "side top"; }' in CSS


def test_an_odd_profile_card_takes_the_whole_row():
    assert ".profile-grid > .card:last-child:nth-child(odd) { grid-column: 1 / -1; }" in CSS


def test_voter_names_wrap_instead_of_breaking_letter_by_letter():
    assert ".list.voters > li { flex-wrap: wrap; }" in CSS
