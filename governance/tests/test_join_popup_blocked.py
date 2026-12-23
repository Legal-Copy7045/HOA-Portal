"""The join page when the browser blocks the new window (catch-up #433 SIR-504): the page
stays and shows the link to press, as the owners' manual says."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - a fixed node command on this checkout
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPT = ROOT / "static/js/join-meeting.js"

CHECK = """
const { chromium } = require('playwright');
(async () => {
  const [script, blocked] = [process.argv[1], process.argv[2] === 'blocked'];
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.route('**/*', (route) => {
    const url = route.request().url();
    if (url.endsWith('/join')) return route.fulfill({ json: { url: 'https://video.example/1' } });
    if (url.endsWith('/meeting')) return route.fulfill({ contentType: 'text/html', body: 'moved' });
    return route.fulfill({ contentType: 'text/html', body:
      '<form method="post" action="/join" data-join-fetch data-join-then="/meeting">' +
      '<button type="submit">Join</button></form>' });
  });
  await page.goto('https://portal.example/');
  await page.evaluate((b) => {
    window.open = () => (b ? null : { location: { replace() {} }, close() {} });
  }, blocked);
  await page.addScriptTag({ path: script });
  await page.click('button');
  await page.waitForTimeout(500);
  const link = page.locator('[data-testid=join-open-video]');
  const out = { path: new URL(page.url()).pathname, links: await link.count() };
  if (out.links) out.href = await link.getAttribute('href');
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _run(mode: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    probe = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", "require('playwright')"], cwd=ROOT / "regression", capture_output=True
    )
    if probe.returncode != 0:
        pytest.skip("Playwright is not installed")
    done = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", CHECK, str(SCRIPT), mode],
        cwd=ROOT / "regression",
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_blocked_new_window_leaves_the_link_on_the_page():
    assert _run("blocked") == {"path": "/", "links": 1, "href": "https://video.example/1"}


def test_an_opened_window_sends_this_one_to_the_meeting():
    assert _run("open") == {"path": "/meeting", "links": 0}
