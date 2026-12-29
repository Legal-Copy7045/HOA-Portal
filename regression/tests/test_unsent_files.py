"""A photo chosen but not added (#661): "Send to my neighbors" stops once and asks, in a
real browser with the portal's own script (static/js/unsent-files.js).

Needs node and Playwright's Chromium, as test_reported_layouts.py does."""

import json
import shutil
import subprocess  # nosec B404 - fixed command list
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
SCRIPT = HERE.parent / "static" / "js" / "unsent-files.js"

PAGE = """<main>
<form id="add"><input id="f" type="file" data-added-separately><button>Add photo</button></form>
<form id="send" data-needs-files-added><button name="go" value="1">Send to my neighbors</button></form>
<p data-unsent-note hidden><button type="button" data-unsent-add>Add it now</button>
<button type="button" data-unsent-drop>Send without it</button></p></main>
<script>window.sent = []; document.addEventListener('submit', (e) => { e.preventDefault();
window.sent.push(e.target.id) })</script>"""

DRIVER = r"""
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const file = { name: 'fence.png', mimeType: 'image/png', buffer: Buffer.from('x') };
  const run = async (withFile, press) => {
    await page.setContent(process.argv[1]);
    await page.addScriptTag({ content: fs.readFileSync(process.argv[2], 'utf8') });
    if (withFile) await page.setInputFiles('#f', file);
    await page.click('#send button');
    const asked = await page.isVisible('[data-unsent-note]');
    const before = await page.evaluate(() => window.sent.slice());
    if (press) await page.click(press);
    return { asked, before, after: await page.evaluate(() => window.sent.slice()) };
  };
  console.log(JSON.stringify([
    await run(false, ''),
    await run(true, '[data-unsent-add]'),
    await run(true, '[data-unsent-drop]'),
  ]));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_sending_with_a_photo_not_added_asks_first():
    node = shutil.which("node")
    if not node or not (HERE / "node_modules" / "playwright").is_dir():
        pytest.skip("needs node and Playwright (npm ci --prefix regression)")
    done = subprocess.run(  # nosec B603 - fixed command list
        [node, "-e", DRIVER, PAGE, str(SCRIPT)],
        cwd=HERE,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    nothing_chosen, add, drop = json.loads(done.stdout)
    assert nothing_chosen == {"asked": False, "before": ["send"], "after": ["send"]}
    assert add == {"asked": True, "before": [], "after": ["add"]}
    assert drop == {"asked": True, "before": [], "after": ["send"]}
