"""Large empty gaps (owner 2026-12-11): the walkthrough's rule (regression/walk_rules.js
emptyGaps) and the layouts that remove the holes it found (.split-flow, .item-layout
.side-under-main, the profile grid's odd card), checked in a real browser on small pages
styled with the portal's own site.css.

Needs node and the Playwright package with Chromium (npm ci --prefix regression); without
them the tests skip, and a skip is not a pass: run them where the walkthrough runs."""

import json
import shutil
import subprocess  # nosec B404 - fixed command list
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
CSS = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")

SCRIPT = r"""
const { chromium } = require('playwright');
const { emptyGaps } = require('./walk_rules.js');
const cases = JSON.parse(process.argv[1]);
const css = require('fs').readFileSync(process.argv[2], 'utf8');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const out = {};
  for (const [name, body] of Object.entries(cases)) {
    await page.setContent(`<html><head><style>${css}</style></head><body><main id="main" style="width:1000px">${body}</main></body></html>`);
    out[name] = await page.evaluate(emptyGaps, { min: 320 });
  }
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

TALL = '<section class="card" style="height:900px">Board actions</section>'
SHORT = '<section class="card" style="height:120px">The item</section>'
BELOW = '<section class="card" style="height:400px">Edit the draft</section>'

CASES = {
    # The owner's screenshot: a short item beside a tall panel, the draft form below both.
    "hole": f'<div class="split">{SHORT}<aside>{TALL}</aside></div>{BELOW}',
    # Nothing below: a short column at the end of the page is not a hole.
    "end_of_page": f'<div class="split">{SHORT}<aside>{TALL}</aside></div>',
    # A short side panel beside a long main column is the usual sidebar.
    "short_sidebar": f'<div class="split">{TALL}<aside>{SHORT}</aside></div>{BELOW}',
    # Equal columns count both ways.
    "equal_columns": f'<div class="grid grid-2">{SHORT}{TALL}</div>{BELOW}',
    # The fix: what follows continues the wide column under the item.
    "split_flow": f'<div class="split split-flow">{SHORT}<aside>{TALL}</aside>'
    f'<div class="split-after">{BELOW}{BELOW}</div></div>',
    # An item page: a short conversation beside tall status and details ...
    "item_beside": '<div class="item-layout"><div class="item-top">'
    + TALL
    + '</div><div class="item-main">'
    + SHORT
    + '</div><aside class="item-side">'
    + BELOW
    + "</aside></div><p>See the whole history</p>",
    # ... and with the details under the conversation (app.js sets the class).
    "item_under": '<div class="item-layout side-under-main"><div class="item-top">'
    + TALL
    + '</div><div class="item-main">'
    + SHORT
    + BELOW
    + '</div><aside class="item-side">'
    + BELOW
    + "</aside></div><p>See the whole history</p>",
    # A tile grid with a short last row is not a hole.
    "tiles": '<div class="grid grid-4">'
    + "".join('<div class="stat" style="height:100px">t</div>' for _ in range(8))
    + '<div class="stat" style="height:500px">tall</div></div>'
    + BELOW,
}


def _run():
    if shutil.which("node") is None or not (HERE / "node_modules" / "playwright").exists():
        pytest.skip("node with Playwright not installed (npm ci --prefix regression)")
    css_file = HERE / "out" / "empty-gaps-site.css"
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


def test_a_short_main_column_beside_a_tall_panel_with_more_below_is_a_hole(found):
    assert len(found["hole"]) == 1 and "with the page going on below" in found["hole"][0]
    assert found["equal_columns"]


def test_a_short_column_at_the_end_of_the_page_or_a_short_sidebar_is_not(found):
    assert found["end_of_page"] == []
    assert found["short_sidebar"] == []
    assert found["tiles"] == []


def test_the_fixed_layouts_leave_no_hole(found):
    assert found["split_flow"] == []
    assert found["item_beside"], "the item page without the class has the hole"
    assert found["item_under"] == []


def test_the_walkthrough_runs_the_gap_rule_on_every_page():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "emptyGaps" in js and "has no large empty gap beside a short column" in js


def test_item_pages_choose_the_layout_with_the_smaller_hole():
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    block = js[js.index("Item pages without empty holes") :]
    assert 'classList.add("side-under-main")' in block
    # Decided at load and on resize only: never when a fold opens (nothing jumps while reading).
    assert '"resize"' in block and '"toggle"' not in block
    # Again once pictures have loaded: thumbnails make the details column taller after the
    # first decision (0.101.0 walk, the ARC reviewer's request page).
    assert 'addEventListener("load", balance)' in block
