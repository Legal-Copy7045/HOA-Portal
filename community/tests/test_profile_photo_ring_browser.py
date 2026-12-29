"""My profile's photo fills its round ring (owner 2026-12-29: the fold arrow sat in the circle
and pushed the photo to the right). Runs where Node and Playwright are installed."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - a fixed node command on this checkout

import pytest

from core.tests.test_working_buttons_browser import ROOT, _playwright

SCRIPT = """
const fs = require("fs"), { chromium } = require("playwright");
const css = fs.readFileSync("static/css/site.css", "utf8");
const dot = "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='72' height='72'/>";
const page = (inner) => `<!doctype html><title>x</title><style>${css}</style>
<div class="page-head profile-head"><details class="photo-picker" id="photo">
<summary class="avatar avatar-lg">${inner}<span class="avatar-badge"></span></summary></details>
<div><h1>My profile</h1></div></div>`;
(async () => {
  const browser = await chromium.launch(), out = [];
  for (const width of [390, 1280]) for (const open of [false, true]) {
    const tab = await browser.newPage({ viewport: { width, height: 800 } });
    for (const inner of [`<img src="${dot}" alt="" width="72" height="72">`, "<span>CM</span>"]) {
      await tab.setContent(page(inner));
      out.push(await tab.evaluate((o) => {
        document.getElementById("photo").open = o;
        const ring = document.querySelector("summary"), it = ring.firstElementChild;
        const a = ring.getBoundingClientRect(), b = it.getBoundingClientRect();
        return { photo: it.tagName === "IMG", ring: [a.width, a.height], size: [b.width, b.height],
          off: [b.x + b.width / 2 - a.x - a.width / 2, b.y + b.height / 2 - a.y - a.height / 2] };
      }, open));
    }
  }
  await browser.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_the_profile_photo_and_initials_sit_centered_in_the_ring():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False
    )
    assert run.returncode == 0, run.stdout + run.stderr
    seen = json.loads(run.stdout)
    assert len(seen) == 8
    for one in seen:
        assert one["ring"] == [72, 72], one
        assert all(abs(gap) < 0.6 for gap in one["off"]), one
        if one["photo"]:
            assert one["size"] == [72, 72], one
