"""D-PASSKEY-FIRST: when the sign-in page asks the browser for a passkey, and when it must not.
The session keeps one question (challenge) only, so a second one would spoil the first. Runs
where Node and Playwright are installed; the passkeys and the server's answers are stand-ins."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - a fixed node command on this checkout

import pytest

from core.tests.test_working_buttons_browser import ROOT, _playwright

SCRIPT = """
const fs = require("fs"), { chromium } = require("playwright");
const offer = fs.readFileSync("static/js/passkey-offer.js", "utf8");
const html = `<!doctype html><title>x</title><form id="mfa_login" action="/ask">
<input id="mfa_credential"></form><form><input id="id_login"></form>
<button type="button" id="passkey_login">Passkey</button>
<p data-passkey-missing hidden>No passkey was used.</p>`;
const stubs = () => {
  window.asked = 0; window.now = 0;
  Date.now = () => window.now;
  window.PublicKeyCredential = class {
    static parseRequestOptionsFromJSON (o) { return o }
    static async isConditionalMediationAvailable () { return true }
    toJSON () { return {} }
  };
  const question = { request_options: { publicKey: {} } };
  window.fetch = async () => ({ ok: true, json: async () => question });
  navigator.credentials.get = (o) => new Promise((resolve, reject) => {
    window.asked++; window.pick = resolve;
    o.signal.addEventListener("abort", () => reject(new Error("stopped")));
  });
};
(async () => {
  const browser = await chromium.launch(), out = {};
  const ctx = await browser.newContext();
  await ctx.route("**/*", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await ctx.addInitScript(stubs);
  const open = async () => {
    const tab = await ctx.newPage();
    await tab.goto("http://localhost/");
    await tab.addScriptTag({ content: offer });
    await tab.waitForFunction(() => window.asked === 1);
    return tab;
  };
  const back = async (tab, later = 0) => {
    await tab.evaluate((ms) => {
      window.now += ms; document.dispatchEvent(new Event("visibilitychange"));
    }, later);
    await tab.waitForTimeout(150);
    return tab.evaluate(() => window.asked);
  };
  const HOUR = 3600e3;
  let tab = await open();
  out.back_soon = await back(tab);
  out.back_late = await back(tab, HOUR);
  await tab.click("#passkey_login");
  out.while_the_button_asks = await back(tab, HOUR);
  await tab.evaluate(() => document.dispatchEvent(new CustomEvent("allauth.error")));
  await tab.waitForTimeout(150);
  out.after_it_was_canceled = await tab.evaluate(() => window.asked);
  await open();
  await tab.evaluate(() => window.dispatchEvent(new Event("focus")));
  out.after_another_window_asked = await back(tab);
  await tab.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    document.dispatchEvent(new CustomEvent("allauth.error"));
  });
  out.in_the_background = await back(tab);
  await tab.evaluate(() => { delete document.visibilityState });
  out.once_somebody_comes = await back(tab);
  await tab.evaluate(() => {
    const fetched = window.fetch;
    window.fetch = async () => {
      window.fetch = fetched;
      new BroadcastChannel("passkey-offer").postMessage("asked");
      await new Promise((done) => setTimeout(done, 100));
      return fetched();
    };
  });
  out.another_tab_asks_while_this_one_fetches = await back(tab, HOUR);
  await tab.waitForTimeout(200);
  out.so_it_asks_again = await back(tab);
  out.note_before = await tab.isVisible("[data-passkey-missing]");
  await tab.evaluate(() => window.pick({ toJSON () { throw new Error("no") } }));
  await tab.waitForTimeout(150);
  out.note_after_a_pick_that_failed = await tab.isVisible("[data-passkey-missing]");
  await browser.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_the_offer_never_spoils_a_question_that_is_still_open():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads(run.stdout) == {
        "back_soon": 1,  # the question is still good: a password manager may be answering it
        "back_late": 2,
        "while_the_button_asks": 2,
        "after_it_was_canceled": 3,
        "after_another_window_asked": 4,
        "in_the_background": 4,
        "once_somebody_comes": 5,
        "another_tab_asks_while_this_one_fetches": 6,
        "so_it_asks_again": 7,
        "note_before": False,
        "note_after_a_pick_that_failed": True,
    }
