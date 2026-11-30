"""Two-column forms keep every label with its box (owner, 0.52.0: the Backup
schedule form put bare labels and boxes straight into the grid, so labels
sat in one column and boxes in the other). In a ``class="form-grid"`` form
each ``{{ ... .label_tag }}`` must sit inside a ``<div class="field">``
wrapper (or use ``as_field_group`` / the field partial, which add it)."""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATES = Path("templates")
FORM = re.compile(r'<form\b[^>]*\bclass="[^"]*\bform-grid\b[^"]*"[^>]*>(.*?)</form>', re.S)
LABEL_TAG = re.compile(r"\{\{\s*[\w.]+\.label_tag\s*\}\}")


def bare_labels(text: str) -> list[str]:
    """The label_tag uses in form-grid forms that no .field wrapper holds."""
    found = []
    for form in FORM.finditer(text):
        body = form.group(1)
        for label in LABEL_TAG.finditer(body):
            before = body[: label.start()]
            opened = before.rfind('<div class="field')
            if opened == -1 or before.rfind("</div>") > opened:
                found.append(label.group(0))
    return found


def test_no_form_grid_puts_a_bare_label_into_the_grid():
    problems = {
        str(path): bare
        for path in sorted(TEMPLATES.rglob("*.html"))
        if (bare := bare_labels(path.read_text(encoding="utf-8")))
    }
    assert problems == {}, 'Wrap each field in <div class="field"> (or as_field_group)'


def test_the_guard_catches_the_old_backup_schedule_markup():
    old = (
        '<form method="post" class="form-grid">{{ form.mode.label_tag }}{{ form.mode }}'
        "<fieldset><legend>Keep</legend>{{ form.local_daily.label_tag }}"
        "{{ form.local_daily }}</fieldset></form>"
    )
    assert bare_labels(old) == ["{{ form.mode.label_tag }}", "{{ form.local_daily.label_tag }}"]
    closed = (
        '<form class="card form-grid"><div class="field">{{ f.label_tag }}{{ f }}</div>'
        "</div>{{ g.label_tag }}</form>"
    )
    assert bare_labels(closed) == ["{{ g.label_tag }}"]


def test_wrapped_fields_and_other_forms_pass():
    good = (
        '<form class="card form-grid">{% for field in form %}<div class="field">'
        "{{ field.label_tag }}{{ field }}</div>{% endfor %}</form>"
        '<form class="inline">{{ form.x.label_tag }}{{ form.x }}</form>'
    )
    assert bare_labels(good) == []


def test_month_and_time_boxes_look_like_the_other_boxes():
    # Owner 2026-11-30: "Covers a period from (month)" on Enter an invoice was
    # drawn as a bare browser box: month (and time) inputs share the field style.
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    base = css.split("select, textarea {", 1)[0].rsplit("\n\n", 1)[-1]
    assert "input[type=month]" in base and "input[type=time]" in base


def test_a_folded_cards_heading_has_a_light_focus_ring():
    # Owner 2026-11-30: the focus ring around "Finish setting up" looked heavy.
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert "summary:focus:not(:focus-visible) { outline: none; }" in css
    assert (
        "details.card > summary:focus-visible, details.panel > summary:focus-visible { outline: 2px"
        in css
    )


def test_settings_setup_card_sits_apart_from_the_tiles():
    # Owner 2026-11-30: the Community setup card touched the tiles above it.
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    css = (root / "static/css/site.css").read_text()
    tpl = (root / "templates/community/setup/home.html").read_text()
    assert ".setup-card { margin-top: 1.75rem; }" in css
    assert 'class="card setup-card" id="setup"' in tpl
