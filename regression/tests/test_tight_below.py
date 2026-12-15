"""Buttons on the next section (owner 2026-12-12: the ARC vote form's "Record decision" sat
directly on the "Give a private opinion first" panel below it, and the ARC Decisions card's
Letter and Send by email buttons sat at different heights). The walkthrough's rule
(regression/walk_rules.js tightBelow) and the shared styles that fix it, checked in a real
browser on small pages styled with the portal's own site.css.

Needs node and the Playwright package with Chromium (npm ci --prefix regression); without
them the tests skip, and a skip is not a pass: run them where the walkthrough runs."""

import json
import os
import shutil
import subprocess  # nosec B404 - fixed command list
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
CSS = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")

SCRIPT = r"""
const { chromium } = require('playwright');
const { tightBelow, splitColumns } = require('./walk_rules.js');
const cases = JSON.parse(process.argv[1]);
const css = require('fs').readFileSync(process.argv[2], 'utf8');
(async () => {
  const browser = await chromium.launch();
  const out = {};
  for (const width of [1280, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    for (const [name, body] of Object.entries(cases)) {
      await page.setContent(`<!DOCTYPE html><html><head><style>${css}</style></head><body><main id="main">${body}</main></body></html>`);
      const tight = await page.evaluate(tightBelow, { min: 8 });
      // The decision row: where each button's top is, and its height and font size.
      const buttons = await page.evaluate(() => [...document.querySelectorAll('[data-row] :is(a.btn, button)')].map((b) => {
        const r = b.getBoundingClientRect();
        return { top: Math.round(r.top), height: Math.round(r.height), font: getComputedStyle(b).fontSize };
      }));
      const icon = await page.evaluate(() => {
        const i = document.querySelector('[data-row] .todo-icon');
        const t = document.querySelector('[data-row] .title');
        return i && t ? Math.round(i.getBoundingClientRect().top - t.getBoundingClientRect().top) : null;
      });
      const columns = await page.evaluate(splitColumns);
      out[`${name}@${width}`] = { tight, buttons, icon, columns };
    }
    await page.close();
  }
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# The owner's screenshot: templates/arc/_vote_form.html, a form ending in its buttons, then a panel.
VOTE = (
    '<section class="card"><h2>Vote on the decision</h2><form method="post">'
    '<p><label for="g">Governing section</label><input id="g"></p>'
    '<div class="form-actions"><button type="submit">Record decision</button></div></form>'
    '<details class="panel"><summary>Give a private opinion first (optional)</summary>'
    '<div class="panel-body">x</div></details></section>'
)
# The rule itself, with the gap made by hand: no margin at all, then a proper one.
RAW = (
    '<div style="padding:20px"><div class="form-actions" style="margin:0"><button>Save</button></div>'
    '<div style="margin:0;height:40px;border:1px solid #888">{next}</div></div>'
)
# A form at the end of its card: the card's padding is the gap, nothing more is added.
END_OF_CARD = (
    '<section class="card"><form method="post"><p><input></p>'
    '<div class="form-actions"><button>Save</button></div></form></section><p>After</p>'
)
# Inline and row forms keep margin 0: a list row's Remove button stays centred in the row.
ROW = (
    '<ul class="list"><li><div class="grow"><a href="#">plan.pdf</a></div>'
    '<form method="post"><button class="secondary small">Remove</button></form>'
    "<span>after</span></li></ul>"
)
# The ARC Decisions card (templates/arc/detail.html): icon, text, Letter, send_document.
DECISION = (
    '<section class="card"><h2>Decisions</h2><ul class="list"><li data-row>'
    '<div class="todo-icon">i</div><div class="grow"><div class="title">Approved</div>'
    '<div class="small muted">Dec 11, 2026</div><details class="small"><summary>About this approval'
    '</summary><p>x</p></details><div class="small">Decision email to the applicant: '
    '<span class="status tone-neutral">Pending</span> (not sent yet: the worker sends it within '
    "minutes)</div></div>"
    '<a class="btn secondary small" href="#">Letter</a>'
    '<div class="send-document stack"><p class="small muted">Test Homeowner\'s chosen way is mail. '
    "Either way can be used.</p>"
    '<div class="actions"><form method="post"><button type="submit" class="secondary">Send by email'
    "</button></form></div></div></li></ul></section>"
)


def _table(first, rows):
    head = "".join(f'<th class="num">{y}</th>' for y in (2023, 2024, 2025, 2026))
    body = "".join(
        f"<tr><td>{r}</td>" + '<td class="num">$1,000.00</td>' * 4 + "</tr>" for r in rows
    )
    return f'<table class="dense"><thead><tr><th>{first}</th>{head}</tr></thead><tbody>{body}</tbody></table>'


# The finance Year over year card (owner 2026-12-12): two tables, different first-column text,
# so the year columns land in different places; then one table with a group per section.
SPLIT = (
    '<section class="card">'
    + _table("Spending", ["5500 Third Party Management", "5000 Operating expenses"])
    + _table("Regular income", ["4000 Assessment income"])
    + "</section>"
)
CASES = {
    "vote": VOTE,
    "touching": RAW.format(next="next"),
    "end_of_card": END_OF_CARD,
    "row": ROW,
    "decision": DECISION,
    "split": SPLIT,
}


def _run():
    if shutil.which("node") is None or not (HERE / "node_modules" / "playwright").exists():
        pytest.skip("node with Playwright not installed (npm ci --prefix regression)")
    css_file = HERE / "out" / f"tight-below-site-{os.getpid()}.css"  # one per xdist worker
    css_file.parent.mkdir(exist_ok=True)
    css_file.write_text(CSS, encoding="utf-8")
    try:
        done = subprocess.run(  # nosec B603 B607 - fixed command list
            ["node", "-e", SCRIPT, json.dumps(CASES), str(css_file)],
            cwd=HERE,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    finally:
        css_file.unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


@pytest.fixture(scope="module")
def found():
    return _run()


WIDTHS = (1280, 390)


def test_the_rule_flags_a_button_row_sitting_on_the_box_below(found):
    for w in WIDTHS:
        assert len(found[f"touching@{w}"]["tight"]) == 1
        assert "sits 0px above" in found[f"touching@{w}"]["tight"][0]


def test_the_vote_form_buttons_keep_a_gap_above_the_private_opinion_panel(found):
    for w in WIDTHS:
        assert found[f"vote@{w}"]["tight"] == [], found[f"vote@{w}"]


def test_a_form_at_the_end_of_a_card_or_in_a_list_row_is_not_flagged(found):
    for w in WIDTHS:
        assert found[f"end_of_card@{w}"]["tight"] == []
        assert found[f"row@{w}"]["tight"] == []


def test_the_decision_row_buttons_share_top_height_and_size(found):
    for w in WIDTHS:
        row = found[f"decision@{w}"]
        buttons = row["buttons"]
        assert len(buttons) == 2
        letter, send = buttons
        assert letter["height"] == send["height"] and letter["font"] == send["font"], row
        # One row of buttons: at the top of the list row on a computer, under the text on a phone.
        assert letter["top"] == send["top"], row
        # The icon lines up with the title, not the middle of the row.
        assert abs(row["icon"]) <= 4, row


def test_the_walkthrough_runs_the_rule_on_every_page():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "tightBelow" in js and "buttons keep a gap above the next section" in js


def test_the_shared_style_is_in_site_css():
    assert ":where(form:not(:last-child):has(" in CSS
    assert ".list > li:has(> .send-document) { align-items: flex-start; flex-wrap: wrap; }" in CSS


def test_tables_in_one_card_with_the_same_columns_must_line_them_up(found):
    assert found["split@1280"]["columns"], found["split@1280"]
    assert "2023" in found["split@1280"]["columns"][0]
    for name in ("vote", "decision", "row"):
        assert found[f"{name}@1280"]["columns"] == []


def test_the_walkthrough_runs_the_column_rule_on_every_page():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "splitColumns" in js and "tables compared side by side line up their columns" in js


NAV_SCRIPT = r"""
const { chromium } = require('playwright');
const { navWraps } = require('./walk_rules.js');
const css = require('fs').readFileSync(process.argv[1], 'utf8');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const item = (label) => `<a href="#"><span>${label}</span><span class="badge-count">12</span></a>`;
  await page.setContent(`<!DOCTYPE html><html><head><style>${css}</style></head><body>
    <div class="shell"><aside class="sidebar" id="sidebar"><nav class="nav">
    ${item('Publish & decide')}${item('Property & vendors')}${item('Home change requests (ARC)')}
    </nav></aside><main id="main" class="content">x</main></div></body></html>`);
  const fits = await page.evaluate(navWraps);
  await page.evaluate(() => { document.querySelector('.sidebar').style.width = '120px'; });
  const narrow = await page.evaluate(navWraps);
  console.log(JSON.stringify({ fits, narrow }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_menu_items_fit_the_menu_on_one_line_and_the_rule_sees_a_wrap():
    if shutil.which("node") is None or not (HERE / "node_modules" / "playwright").exists():
        pytest.skip("node with Playwright not installed (npm ci --prefix regression)")
    css_file = HERE / "out" / f"nav-wraps-site-{os.getpid()}.css"  # one per xdist worker
    css_file.parent.mkdir(exist_ok=True)
    css_file.write_text(CSS, encoding="utf-8")
    try:
        done = subprocess.run(  # nosec B603 B607 - fixed command list
            ["node", "-e", NAV_SCRIPT, str(css_file)],
            cwd=HERE,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    finally:
        css_file.unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout)
    assert out["fits"] == [], out
    assert out["narrow"], out


def test_the_walkthrough_runs_the_menu_rule_on_a_desktop():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "navWraps" in js and "menu items stay on one line" in js
