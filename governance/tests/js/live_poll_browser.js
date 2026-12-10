// The live meeting in a real browser (0.90.0, D195): typing is never lost to
// the page's refresh, updates resume after a submit, and the chair's change
// still reaches the other board members. Run by
// governance/tests/test_live_poll_js.py against Django's live server; the
// sessions are made there (signed-in board members), never a password here.
"use strict";
const { chromium } = require("playwright");

const BASE = process.env.LIVE_BASE;
const MEETING = process.env.LIVE_MEETING;
const COOKIE = process.env.LIVE_COOKIE_NAME || "sessionid";
const CHAIR = process.env.LIVE_CHAIR_SESSION;
const MEMBER = process.env.LIVE_MEMBER_SESSION;

function fail(msg) { console.error("FAIL: " + msg); process.exit(1); }

async function context(browser, session) {
  const ctx = await browser.newContext();
  await ctx.addCookies([{ name: COOKIE, value: session, url: BASE }]);
  return ctx;
}

(async () => {
  const browser = await chromium.launch();
  try {
    const url = `${BASE}/meetings/${MEETING}/live/`;
    const chair = await (await context(browser, CHAIR)).newPage();
    const member = await (await context(browser, MEMBER)).newPage();
    await chair.goto(url);
    await member.goto(url);
    await chair.waitForSelector('[data-testid="live-region"]');
    // 1. Type, leave the field, wait for more than three refreshes: the text survives.
    await chair.click(".live-floor summary");
    await chair.fill("#floor-title", "Snow removal on the common drive");
    await chair.click("h1");
    await chair.waitForSelector('[data-testid="live-paused"]:not([hidden])', { timeout: 10000 });
    // Meanwhile another member checks in: a change every page would show.
    await member.click('[data-testid="live-checkin"]');
    await member.waitForSelector('[data-testid="live-checked-in"]');
    await chair.waitForTimeout(11000);
    const kept = await chair.inputValue("#floor-title");
    if (kept !== "Snow removal on the common drive") { fail("the typed title was lost: " + kept); }
    // The motion box (autosaved) keeps what is typed too.
    await chair.fill("#live-notes", "Discussed a weekday or a Saturday.");
    await chair.click("h1");
    await chair.waitForFunction(
      () => /Saved/.test((document.querySelector("#live-notes").closest("form").querySelector("[data-autosave-status]") || {}).textContent || ""),
      null, { timeout: 10000 }
    );
    // 2. Submit: the page reloads and its updates resume.
    await chair.click('[data-testid="live-floor-add"]');
    await chair.waitForLoadState("load");
    await chair.waitForSelector('[data-testid="live-paused"][hidden]', { state: "attached" });
    const agenda = await chair.textContent('[data-testid="live-agenda"]');
    if (!/Snow removal on the common drive/.test(agenda)) { fail("the floor item is not on the chair's agenda"); }
    const notes = await chair.inputValue("#live-notes");
    if (notes !== "Discussed a weekday or a Saturday.") { fail("the autosaved notes were lost: " + notes); }
    // 3. The chair's change reaches the member without a reload.
    await member.waitForFunction(
      () => /Snow removal on the common drive/.test(document.querySelector('[data-testid="live-agenda"]').textContent),
      null, { timeout: 15000 }
    );
    console.log("OK");
  } finally {
    await browser.close();
  }
})().catch((e) => fail(e && e.stack ? e.stack : String(e)));
