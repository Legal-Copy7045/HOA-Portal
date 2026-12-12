"""The menu's mode switch at the sidebar's width (0.100.0, found by the
illustrated manual): an ARC member's "Committee work" / "My home" overlapped
because each segment kept its words on one line. The sidebar pill's segments
may now shrink and wrap their words; the phone's compact pill is unchanged."""

from pathlib import Path

from django.conf import settings

CSS = (Path(settings.BASE_DIR) / "static" / "css" / "site.css").read_text()


def test_the_sidebar_pill_wraps_long_words_inside_each_segment():
    rule = ".mode-switch:not(.mode-switch-compact) .mode-seg {"
    assert rule in CSS
    body = CSS.split(rule, 1)[1].split("}", 1)[0]
    for part in ("flex: 0 1 auto", "min-width: 0", "white-space: normal"):
        assert part in body
    # It comes after the base rule, so it wins over its nowrap.
    assert CSS.index(".mode-seg { display: inline-flex") < CSS.index(rule)
