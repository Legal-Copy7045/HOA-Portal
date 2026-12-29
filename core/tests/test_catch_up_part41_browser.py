"""Catch-up #590 point 19: a refused Back returns to the page it was asked on, also with a
"Skip to content" between two filters. Runs where Node and Playwright are installed."""

from __future__ import annotations

import subprocess  # nosec B404 - a fixed node command on this checkout

import pytest

from core.tests.test_working_buttons_browser import ROOT, _playwright

SCRIPT = """
const fs = require("fs"), http = require("http"), { chromium } = require("playwright");
const app = fs.readFileSync("static/js/app.js");
const page = (q) => `<!doctype html><title>x</title><a href="#main" id="skip">Skip to content</a>
<nav data-swap><a href="/?f=a">A</a><a href="/?f=b" id="b">B</a><a href="/?f=c" id="c">C</a></nav>
<main id="main"><div data-swap-region id="r">${q}<form method="post" data-warn-unsaved="Notes">
<input name="n" id="n"></form></div></main><script src="/app.js"></script>`;
(async () => {
  const server = http.createServer((req, res) => {
    const js = req.url === "/app.js";
    res.writeHead(200, { "Content-Type": js ? "text/javascript" : "text/html" });
    res.end(js ? app : page("list " + req.url));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const browser = await chromium.launch(), tab = await browser.newPage();
  await tab.goto(`http://127.0.0.1:${server.address().port}/?f=a`);
  const at = async (q) => {
    await tab.waitForFunction((u) => location.search === u, q);
    await tab.waitForFunction((u) => document.getElementById("r").textContent.includes(u), q);
  };
  await tab.click("#b"); await at("?f=b");
  await tab.click("#skip"); await tab.waitForTimeout(200);
  await tab.click("#skip"); await tab.waitForTimeout(200);
  await tab.click("#c"); await at("?f=c");
  await tab.fill("#n", "unsaved");
  let asked = 0;
  tab.on("dialog", (d) => { asked += 1; d.dismiss(); });
  await tab.evaluate(() => history.go(-2));
  await tab.waitForTimeout(800);
  const end = await tab.evaluate(() => location.search + location.hash);
  await browser.close(); server.close();
  console.log(JSON.stringify({ asked, end }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_a_refused_back_over_skip_to_content_stays_on_the_page():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False
    )
    assert run.stdout.strip() == '{"asked":1,"end":"?f=c"}', run.stdout + run.stderr
