"""Owner 2026-12-04: on a phone, long status labels ("Not checked: the mail
server could not confirm the sender") and long web addresses in emails ran
off the screen."""

from pathlib import Path

CSS = Path("static/css/site.css").read_text()


def _last_rule(selector: str) -> str:
    """The body of the last rule that starts with ``selector``."""
    start = CSS.rindex(selector + " {")
    return CSS[start : CSS.index("}", start)]


def test_status_labels_stay_within_the_screen_and_never_wrap():
    # Owner 2026-12-09 (0.88.0): chips never wrap ("Not / yet"); at most the
    # row's width, the row moving them to their own line.
    rule = _last_rule(".status, .badge")
    assert "max-width: 100%" in rule and "white-space: nowrap" in rule
    assert "white-space: normal" not in _last_rule(".status")
    # #720: on a phone a label takes a second line only when it is wider than its
    # whole row (its width stays its one-line width otherwise).
    assert "@media (max-width: 640px) { .status, .badge { white-space: normal;" in CSS
    assert ".status, .badge { width: max-content; min-width: 0; }" in CSS


def test_long_words_break_in_email_text_and_messages():
    rule = _last_rule(".prose, .page-head h1, .list .grow, .meta > *")
    assert "overflow-wrap: anywhere" in rule and "min-width: 0" in rule
    # The email and thread messages use .prose.
    assert 'class="prose"' in Path("templates/comms/inbox_email.html").read_text()
    assert 'class="prose"' in Path("templates/partials/thread.html").read_text()
