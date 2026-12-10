"""Every piece of unescaped HTML has a reason (0.90.0).

``mark_safe(...)`` in Python (keyed by file and function) and ``|safe`` /
``|safeseq`` in templates (keyed by template and expression) are listed in
``core/safe_html_allowlist.yaml`` with a one-line reason. A new one fails here
until someone writes down why it cannot carry a person's words unescaped.
"""

from __future__ import annotations

from core import guard_inventory as inv


def test_every_mark_safe_and_safe_filter_has_a_reason():
    issues = inv.problems(inv.scan_safe_html(), inv.load(inv.SAFE_HTML_FILE))
    assert not issues, (
        "Unescaped HTML without a matching entry in core/safe_html_allowlist.yaml. Prefer "
        "format_html or autoescaping; otherwise run `python3 -m core.guard_inventory --write` "
        "and replace each TODO with a one-line reason:\n  " + "\n  ".join(issues)
    )


def test_the_template_scan_finds_safe_and_safeseq(tmp_path, monkeypatch):
    text = "{{ a|safe }} {{ b.c | safe }} {{ d|safeseq|join:',' }} {{ e|safe_name }} {{ f }}"
    match = [" ".join(m.group("expr").split()) for m in inv.SAFE_FILTER.finditer(text)]
    assert match == ["a", "b.c", "d"]


def test_mark_safe_is_found_by_function():
    found = inv.scan_safe_html()
    assert found["ledger/charts.py"]["line_chart"]["uses"] == 1
