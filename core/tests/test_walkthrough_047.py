"""0.47.0 walkthrough fix: System status tiles fit a phone (WP-001)."""

import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()


def _phone_block():
    # The phone rules that keep amounts on one line also let sentence values wrap.
    start = CSS.index("Amounts never break mid-number")
    return CSS[start : CSS.index("}\n", CSS.index(".grid > .stat", start)) + 2]


def test_small_tile_values_wrap_on_a_phone():
    block = _phone_block()
    assert re.search(r"\.stat \.value\.small-value[^{]*\{[^}]*white-space: normal", block)


def test_a_tile_never_widens_the_page_on_a_phone():
    block = _phone_block()
    assert re.search(r"\.grid > \.stat \{[^}]*min-width: 0", block)


def test_form_buttons_never_stretch_to_a_tall_field():
    # A form-grid's actions take a full row and keep the button's own height (0.47.1).
    assert re.search(r"\.form-grid > \.form-actions \{[^}]*grid-column: 1 / -1", CSS)
    assert re.search(r"\.form-actions \{ align-items: center; \}", CSS)


def test_phone_menu_button_keeps_its_width():
    # The association name shrinks and truncates; the Menu button never does (owner screenshot).
    assert re.search(r"\.menu-button \{[^}]*flex: none;[^}]*white-space: nowrap", CSS)


def test_phone_top_bar_brand_keeps_a_tap_area_and_one_menu_button_rule():
    # 0.48.0 full check: a merged duplicate .menu-button rule undid flex:none, and the brand
    # link shrank below 44px beside the new logo and mode chip.
    assert CSS.count(".menu-button { background: transparent;") == 1
    assert re.search(r"\.topbar \.brand \{[^}]*min-width: 44px", CSS)


def test_scrolling_tables_clip_screen_reader_text():
    # 0.48.0 walkthrough: the role map's hidden Yes/No text escaped the table's scroll box and
    # made the whole page 438px wider than a desktop screen.
    assert re.search(r"\.table-wrap, \.scroll \{ position: relative; \}", CSS)


def test_phone_tabs_are_wide_enough_to_tap():
    assert re.search(r"nav\.tabs > a \{[^}]*min-width: 44px", CSS)
