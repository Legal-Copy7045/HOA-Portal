"""Phone layout fixes from the 0.52.0 walkthrough: long tokens in cards wrap
(WP-002), dashboard titles and the budget page's link are tap targets
(WP-003), and the dashboard's label and value pairs stack on narrow screens
(WP-006)."""

from pathlib import Path

CSS = Path("static/css/site.css").read_text()


def test_code_in_cards_wraps_anywhere():
    assert ".card code { overflow-wrap: anywhere; word-break: break-word; }" in CSS


def test_dashboard_titles_are_40px_tap_targets_on_phones():
    block = CSS.split('[class*="dash-"] a.title, .week-list a.title, .timeline a.title {', 1)[1]
    assert "min-height: 40px" in block.split("}", 1)[0]
    before = CSS.split('[class*="dash-"] a.title', 1)[0]
    assert before.rstrip().endswith("@media (max-width: 820px) {")


def test_label_and_value_pairs_stack_below_480px():
    block = CSS.split("@media (max-width: 480px) {\n  a.title.dash-pair", 1)[1].split("\n}\n", 1)[0]
    assert "flex-wrap: wrap" in block and ".dash-pair .dash-label { flex: 1 0 100%" in block
    template = Path("templates/partials/dash_home_zone.html").read_text()
    assert '<a class="title dash-pair"' in template and 'class="dash-value"' in template


def test_where_our_money_stands_is_a_button_on_the_budget_page():
    for path in ("templates/ledger/owner_budget.html", "templates/ledger/owner_finance.html"):
        text = Path(path).read_text()
        assert '<a class="btn secondary" href="{% url \'money_stands\' %}"' in text
