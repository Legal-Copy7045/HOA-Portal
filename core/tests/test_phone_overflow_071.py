"""Owner 2026-12-04: on a phone, long status labels ("Not checked: the mail
server could not confirm the sender") and long web addresses in emails ran
off the screen."""

from pathlib import Path

CSS = Path("static/css/site.css").read_text()


def _last_rule(selector: str) -> str:
    """The body of the last rule that starts with ``selector``."""
    start = CSS.rindex(selector + " {")
    return CSS[start : CSS.index("}", start)]


def test_status_labels_wrap_within_the_screen():
    assert "white-space: normal" in _last_rule(".status")
    assert "max-width: 100%" in _last_rule(".status, .badge")


def test_long_words_break_in_email_text_and_messages():
    rule = _last_rule(".prose, .page-head h1, .list .grow, .meta > *")
    assert "overflow-wrap: anywhere" in rule and "min-width: 0" in rule
    # The email and thread messages use .prose.
    assert 'class="prose"' in Path("templates/comms/inbox_email.html").read_text()
    assert 'class="prose"' in Path("templates/partials/thread.html").read_text()
