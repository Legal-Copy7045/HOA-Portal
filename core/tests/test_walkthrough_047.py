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
