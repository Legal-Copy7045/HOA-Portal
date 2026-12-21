"""One way to lay things out (0.110, owner 2026-12-14: "How do we get to a place where these UI
elements don't keep reoccurring, or that I don't have to keep finding them and reporting them?").

Most of the layout faults the owner found by eye came from one-off layouts: a page's own margin,
gap or flex row instead of the shared ones, so its buttons sat on the next section or its fields
did not line up. Button rows, forms and section spacing come from the shared design system at
the top of static/css/site.css. This guard holds the line:

- the spacing and layout declarations in the page-specific part of site.css (below the
  "Page-specific styles" marker) may only go down: a new page uses the shared styles, and a
  change that removes one-offs lowers FROZEN here;
- no template sets its own layout in a style attribute (emails excepted: mail clients need
  inline styles);
- the walkthrough's layout rules (regression/layout_rules.js) catch what a static check cannot,
  on every page and flow step.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")
MARKER = "/* ========== Page-specific styles =========="

# The spacing and layout declarations below the marker when this guard came in (0.110). Lower it
# when one-offs are removed; never raise it. 0.114 removed 33 in rules no page used any more and
# laid its reworked pages out with the shared .actions-row. 0.139 dropped the old Online
# payments list's receipt spacing. 0.149's password eye took five, given back by dropping the
# unused .zone-title and Server tasks' .task-group rules (nightly walk 2026-12-20).
FROZEN = 1521

LAYOUT = re.compile(
    r"(?<![-\w])(?:margin(?:-[a-z]+)?|padding(?:-[a-z]+)?|gap|row-gap|column-gap|"
    r"grid-template-[a-z]+|display\s*:\s*(?:flex|grid|inline-flex|inline-grid))\s*:?",
    re.I,
)

# Templates that may carry inline styles: email bodies (mail clients ignore style sheets) and the
# standalone error page served before the app's styles load.
INLINE_OK = re.compile(r"(^|/)email/|/email/|^upload_too_large\.html$")


def _page_part() -> str:
    assert CSS.count(MARKER) == 1, "site.css needs its one 'Page-specific styles' marker"
    return re.sub(r"/\*.*?\*/", "", CSS.split(MARKER, 1)[1], flags=re.S)


def test_one_off_layout_declarations_never_grow():
    count = len(LAYOUT.findall(_page_part()))
    assert count <= FROZEN, (
        f"{count - FROZEN} new spacing or layout declaration(s) in the page-specific part of "
        "site.css: lay the page out with the shared styles (.stack, .actions, .form-actions, "
        ".form-grid, .grid-2, .split, .list, .card, .panel) instead"
    )


def test_frozen_count_is_current():
    # When one-offs are removed, FROZEN comes down with them so they cannot creep back.
    count = len(LAYOUT.findall(_page_part()))
    assert count >= FROZEN, f"lower FROZEN to {count}: one-offs were removed"


def test_no_template_sets_its_own_layout_inline():
    offenders = []
    for path in sorted((ROOT / "templates").rglob("*.html")):
        rel = path.relative_to(ROOT / "templates").as_posix()
        if INLINE_OK.search(rel):
            continue
        for m in re.finditer(r'style="([^"]*)"', path.read_text(encoding="utf-8")):
            if LAYOUT.search(m.group(1)) or re.search(r"\bwidth\s*:", m.group(1)):
                offenders.append(f"{rel}: {m.group(1)[:60]}")
    assert offenders == [], f"layout set inline instead of with the shared styles: {offenders}"


def test_the_shared_button_rows_and_forms_exist():
    shared = CSS.split(MARKER, 1)[0]
    for selector in (".form-actions", ".actions", ".stack", ".form-grid", ".field", ".panel"):
        assert re.search(re.escape(selector) + r"[\s,{:.>]", shared), selector


def test_a_fold_is_a_panel_or_a_folding_card():
    """A plain card that opens drew a bare box with its heading under the arrow (owner
    2026-12-15, Investments): an opening section is details.panel (a + box and a body) or a
    folding card (details.card.collapsible, its heading on the title line)."""
    bare = [
        f"{path.relative_to(ROOT)}"
        for path in sorted((ROOT / "templates").rglob("*.html"))
        if '<details class="card"' in path.read_text(encoding="utf-8")
    ]
    assert not bare, f"plain opening cards: {bare}"
