"""History rows (owner 2026-12-02, "this layout needs to be fixed"): on the
whole-history page and a request's History card the title takes the card's
width with the date and actor after it (beneath it on a narrow card), never a
narrow title column; a long file name breaks only where it runs out of room."""

from pathlib import Path

from django.template.loader import render_to_string

CSS = (Path(__file__).resolve().parents[2] / "static" / "css" / "site.css").read_text()


def test_no_narrow_grid_column_for_history_rows():
    assert "grid-template-columns: 5.5rem 1fr auto" not in CSS
    assert "grid-template-columns: 4.5rem 1fr" not in CSS
    # The old phone rule hid the source label (and the legal panel's dates).
    assert ".timeline li .muted { display: none; }" not in CSS


def test_title_takes_the_width_and_the_date_follows():
    assert ".timeline li:has(> .what) { display: flex; flex-wrap: wrap;" in CSS
    assert ".timeline li > .what { flex: 1 1 auto; min-width: 0; }" in CSS
    assert ".timeline li > .what a { overflow-wrap: anywhere; }" in CSS
    assert ".timeline li > .when { flex: 0 1 auto; margin-left: auto;" in CSS
    narrow = CSS.split("@container (max-width: 30rem) {", 1)[1].split("}\n", 1)[0]
    assert ".timeline li > .when { flex-basis: 100%; margin-left: 0;" in narrow
    # The collection case page keeps its own stacked rows (declared later).
    assert CSS.index(".case-history .timeline li { display: block; }") > CSS.index(
        ".timeline li:has(> .what)"
    )


def test_both_history_templates_use_what_and_when():
    import datetime

    from django.utils import timezone

    entry = type(
        "Entry",
        (),
        {
            "url": "/x",
            "title": "File added: screencapture-portal-example-com-2026-11-22-21_55_47.png",
            "amount_cents": None,
            "source_label": "Document",
            "detail": "",
            "at": timezone.make_aware(datetime.datetime(2026, 12, 2, 10, 57)),
            "who": None,
            "note": "",
        },
    )()
    html = render_to_string("partials/subject_timeline.html", {"entries": [entry]})
    assert '<ol class="timeline">' in html
    assert '<li><div class="what"><a href="/x">File added:' in html
    assert '<div class="when">Dec 2, 2026 10:57 AM</div>' in html
    workflow = Path("templates/partials/workflow.html")
    src = (Path(__file__).resolve().parents[2] / workflow).read_text()
    assert '<li><div class="what">' in src and '<div class="when">' in src
