// The live meeting in a real browser (0.90.0, D195): typing is never lost to
// the page's refresh, updates resume after a submit, and the chair's change
// still reaches the other board members. Run by
// governance/tests/test_live_poll_js.py against Django's live server; the
// sessions are made there (signed-in board members), never a password here.
"use strict";
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "..", "static");
const TYPES = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png" };

const BASE = process.env.LIVE_BASE;
const MEETING = process.env.LIVE_MEETING;
const COOKIE = process.env.LIVE_COOKIE_NAME || "sessionid";
const CHAIR = process.env.LIVE_CHAIR_SESSION;
const MEMBER = process.env.LIVE_MEMBER_SESSION;

function fail(msg) { console.error("FAIL: " + msg); process.exitCode = 1; process.exit(1); }

async function context(browser, session) {
  const ctx = await browser.newContext();
  await ctx.addCookies([{ name: COOKIE, value: session, url: BASE }]);
  // The app's own static files, straight from the repository (the test
  // server has no collected static files).
  await ctx.route(`${BASE}/static/**`, (route) => {
    const rel = decodeURIComponent(new URL(route.request().url()).pathname.replace(/^\/static\//, ""));
    const file = path.join(STATIC, rel);
    if (!file.startsWith(STATIC) || !fs.existsSync(file)) { return route.fulfill({ status: 404, body: "" }); }
    return route.fulfill({ status: 200, contentType: TYPES[path.extname(file)] || "application/octet-stream", body: fs.readFileSync(file) });
  });
  return ctx;
}

(async () => {
  const browser = await chromium.launch();
  try {
    const url = `${BASE}/meetings/${MEETING}/live/`;
    const chair = await (await context(browser, CHAIR)).newPage();
    const member = await (await context(browser, MEMBER)).newPage();
    const logs = [];
    chair.on("console", (m) => logs.push(m.type() + ": " + m.text()));
    chair.on("pageerror", (e) => logs.push("pageerror: " + e.message));
    chair.on("response", (r) => { if (r.status() >= 400) { logs.push(r.status() + " " + r.url()); } });
    process.on("exit", () => { if (process.exitCode) { console.error(logs.join("\n")); } });
    const first = await chair.goto(url);
    await member.goto(url);
    if (!(await chair.$('[data-testid="live-region"]'))) {
      fail(`no live page: ${first && first.status()} ${chair.url()} ${(await chair.content()).slice(0, 600)}`);
    }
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
