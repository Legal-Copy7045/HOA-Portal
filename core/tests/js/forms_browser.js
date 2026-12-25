// Typing is never lost by the portal's own scripts (0.174), in a real browser on small
// made-up pages: an autosave in flight, a list replaced in place, a budget line's saved
// category. Run by core/tests/test_forms_browser.py.
"use strict";
const { chromium } = require("playwright");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "..", "static", "js");
const BASE = "http://portal.test";

async function open(browser, scripts, body, answer) {
  const page = await (await browser.newContext()).newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.route(`${BASE}/**`, async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith("/js/")) {
      const text = fs.readFileSync(path.join(STATIC, path.basename(url.pathname)), "utf8");
      return route.fulfill({ contentType: "text/javascript", body: text });
    }
    const custom = answer ? answer(route, url) : null;
    if (custom) { return custom; }
    const html = typeof body === "function" ? body(url) : body;
    const tags = scripts.map((s) => `<script src="/js/${s}"></script>`).join("");
    return route.fulfill({ contentType: "text/html", body: `<!doctype html><title>t</title><body>${html}${tags}</body>` });
  });
  await page.goto(`${BASE}/`);
  page.errors = errors;
  return page;
}

async function autosave(browser) {
  const saves = [];
  const page = await open(
    browser,
    ["live-autosave.js"],
    `<form data-autosave action="/save" method="post"><textarea name="notes"></textarea>
     <span data-autosave-status></span></form><button id="away">x</button>`,
    (route, url) => {
      if (url.pathname !== "/save") { return null; }
      return new Promise((resolve) => {
        const words = /name="notes"\r\n\r\n([^\r]*)/.exec(route.request().postData())[1];
        saves.push({ words, done: () => resolve(route.fulfill({ json: { ok: true, saved: "Saved" } })) });
      });
    }
  );
  const until = async (n) => { while (saves.length < n) { await page.waitForTimeout(20); } };
  const state = () => page.$eval("textarea", (t) => [t.value, t.defaultValue]);
  await page.fill("textarea", "A");
  await page.focus("#away");
  await until(1);
  await page.fill("textarea", "B");
  await page.focus("#away");
  await page.waitForTimeout(1500); // longer than the typing pause
  assert.equal(saves.length, 1, "one save at a time");
  saves[0].done();
  await until(2);
  assert.deepEqual(saves.map((s) => s.words), ["A", "B"]);
  assert.deepEqual(await state(), ["B", "A"], "only what was sent counts as saved");
  saves[1].done();
  await page.waitForFunction(() => document.querySelector("textarea").defaultValue === "B");
  assert.deepEqual(await state(), ["B", "B"]);
  assert.deepEqual(page.errors, []);
}

async function replaced(browser) {
  const page = await open(browser, ["app.js"], (url) =>
    `<nav data-swap><a id="all" href="/">All</a><a id="missing" href="/?show=missing">Missing</a></nav>
     <div data-swap-region><p id="which">${url.search || "all"}</p>
     <form data-warn-unsaved="Home neighbors"><input name="left"></form></div>`);
  let answer = false;
  const asked = [];
  page.on("dialog", (d) => { asked.push(d.message()); return answer ? d.accept() : d.dismiss(); });
  const which = () => page.textContent("#which");
  await page.click("#missing");
  await page.waitForFunction(() => document.querySelector("#which").textContent === "?show=missing");
  assert.equal(asked.length, 0, "nothing typed, nothing asked");
  await page.fill("input[name=left]", "5 Alpha Way");
  await page.click("#all");
  await page.waitForTimeout(200);
  assert.equal(asked.length, 1);
  assert.match(asked[0], /Unsaved changes in: Home neighbors/);
  assert.equal(await page.inputValue("input[name=left]"), "5 Alpha Way");
  const entries = () => page.evaluate(() => history.length);
  const before = await entries();
  await page.evaluate(() => history.back());
  await page.waitForTimeout(300);
  assert.equal(asked.length, 2);
  assert.equal(await entries(), before, "a refused Back adds no entry");
  assert.equal(await page.inputValue("input[name=left]"), "5 Alpha Way");
  assert.equal(new URL(page.url()).search, "?show=missing", "the address still names what is shown");
  answer = true;
  await page.evaluate(() => history.back()); // the page before is still one step away
  await page.waitForFunction(() => document.querySelector("#which").textContent === "all");
  assert.equal(await page.inputValue("input[name=left]"), "");
  answer = false;
  await page.fill("input[name=left]", "6 Alpha Way");
  await page.evaluate(() => history.forward());
  await page.waitForTimeout(300);
  assert.equal(new URL(page.url()).search, "", "a refused Forward stays too");
  assert.equal(await page.inputValue("input[name=left]"), "6 Alpha Way");
  answer = true;
  await page.evaluate(() => history.forward());
  await page.waitForFunction(() => document.querySelector("#which").textContent === "?show=missing");
  assert.deepEqual(page.errors, []);
}

async function budget(browser) {
  const page = await open(
    browser,
    ["budget-line.js"],
    `<form><select name="kind"><option value="income">Income</option><option value="expense" selected>Expense</option></select>
     <select name="category" data-budget-category="kind"><option value="">Choose</option>
     <optgroup label="Income"><option value="income:9">Assessments</option></optgroup>
     <optgroup label="Grounds"><option value="expense:1" selected>Mowing</option><option value="expense:2">Snow</option></optgroup>
     </select></form>`
  );
  const picked = () => page.inputValue("select[name=category]");
  assert.equal(await picked(), "expense:1", "the saved category stays chosen");
  await page.selectOption("select[name=category]", "expense:2");
  await page.selectOption("select[name=kind]", "income");
  assert.equal(await picked(), "");
  await page.selectOption("select[name=kind]", "expense");
  assert.equal(await picked(), "", "a choice of the other type is not remembered");
  assert.deepEqual(page.errors, []);
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const check of [autosave, replaced, budget]) { await check(browser); }
    console.log("ok");
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
