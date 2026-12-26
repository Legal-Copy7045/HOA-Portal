// The portal's own question boxes (D-ASK) in a real browser on small made-up pages: the
// typed SEND, one send for a double press, Escape and Cancel, a box that says a mailing goes
// too, the unsaved and too-large notes. Run by core/tests/test_send_confirm.py.
"use strict";
const { chromium } = require("playwright");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "..", "static");
const BASE = "http://portal.test";
const CHECK = `<input type="hidden" name="send_check" value="signed" data-send-check data-send-title="Send the notice?"
  data-send-to="44 homes" data-send-how="38 by email, 6 by printed mail" data-send-cost="About $7.50"
  data-send-note="Recorded permanently." data-send-yes="Send to 44 homes" data-send-word="SEND" data-send-unless="step=preview|also_mail">`;
const PAGE = `<main><h1>Test</h1>
<form method="post" action="/send" id="send">${CHECK}
  <label><input type="checkbox" name="also_mail" id="mail"> Also mail</label>
  <label><input type="checkbox" name="send_text" id="text" data-send-how="by text to 5"> Text</label>
  <button id="go">Send it</button> <button id="look" name="step" value="preview">Preview</button></form>
<form method="post" action="/remove" data-confirm="Remove this file? It is kept on record."><button id="remove">Remove</button></form>
<form method="post" action="/notes" data-warn-unsaved="Board notes"><input name="n" id="n"></form>
<form method="post" action="/news" data-warn-unsaved="the announcement"><input name="title" id="title"><input name="body" required>
  <button id="publish">Publish</button><button name="step" value="save_draft" formnovalidate data-save-draft>Save as draft</button></form>
<form method="post" action="/plain"><button id="plain">Save</button></form>
<form method="post" action="/who"><input type="hidden" name="send_check" value="s" data-send-check data-send-title="Publish?" data-send-to="Everyone you chose" data-send-word="SEND" data-send-yes="Publish">
  <select name="audience" data-send-who><option>All owners</option><option selected>Board only</option></select><button id="who">Publish</button></form>
<form method="post" action="/acorn" data-assistant-form><button id="acorn">Ask</button></form>
<a href="/file.pdf" id="pdf">Test letter</a> <a href="/elsewhere" id="away">Elsewhere</a>
<form method="post" action="/link" data-confirm="Email Casey Q. Morgan a new link? The old one stops working."><button id="link">Send link</button></form>
<form method="post" action="/upload" enctype="multipart/form-data"><input type="file" name="f" id="f"><button id="up">Upload</button></form></main>`;

async function open(browser, options) {
  const page = await (await browser.newContext(options)).newPage();
  page.posts = [];
  page.errors = [];
  page.native = 0;
  page.on("pageerror", (e) => page.errors.push(e.message));
  page.on("dialog", (d) => { page.native += 1; d.dismiss(); });
  await page.route(`${BASE}/**`, async (route) => {
    const request = route.request(), url = new URL(request.url());
    const file = /\/(js|css)\/[\w.-]+$/.exec(url.pathname);
    if (file) return route.fulfill({ contentType: file[1] === "js" ? "text/javascript" : "text/css", body: fs.readFileSync(path.join(STATIC, file[0]), "utf8") });
    if (request.method() === "POST") {
      page.posts.push([url.pathname, request.postData() || ""]);
      await new Promise((r) => setTimeout(r, 300));
      return route.fulfill({ contentType: "text/html", body: "<h1>Done</h1>" });
    }
    if (url.pathname.endsWith(".pdf")) return route.fulfill({ contentType: "application/pdf", headers: { "Content-Disposition": "attachment; filename=t.pdf" }, body: "%PDF" });
    return route.fulfill({ contentType: "text/html", headers: { "Content-Security-Policy": "default-src 'self'" },
      body: `<!doctype html><html lang="en"><title>t</title><meta name="viewport" content="width=device-width"><meta name="max-upload-bytes" content="1048576">
        <link rel="stylesheet" href="/css/site.css"><body>${PAGE}<script src="/js/ask.js"></script><script src="/js/app.js"></script></body></html>` });
  });
  await page.goto(`${BASE}/`);
  return page;
}
const box = (page) => page.getByTestId("ask");
const yes = (page) => page.getByTestId("ask-yes");
const armed = (page) => page.waitForTimeout(500);

async function typed(browser, options) {
  const page = await open(browser, options);
  await page.click("#go");
  const words = await box(page).innerText();
  for (const part of ["Send the notice?", "44 homes", "38 by email, 6 by printed mail", "About $7.50", "Recorded permanently."]) assert.ok(words.includes(part), part);
  await armed(page);
  assert.ok(await yes(page).isDisabled(), "nothing typed, nothing sends");
  await page.getByTestId("ask-word").fill("SEN");
  assert.ok(await yes(page).isDisabled());
  await page.keyboard.press("Enter");
  await page.waitForTimeout(100);
  assert.equal(page.posts.length, 0);
  await page.keyboard.press("Escape");
  assert.equal(await box(page).count(), 0);
  assert.equal(await page.evaluate(() => document.activeElement.id), "go", "focus goes back to the button");
  await page.click("#go");
  assert.equal(await page.getByTestId("ask-word").inputValue(), "", "asked afresh");
  await page.getByTestId("ask-no").click();
  await page.click("#go");
  await page.getByTestId("ask-word").fill(" send ");
  await armed(page);
  await yes(page).dblclick().catch(() => {});
  await page.waitForSelector("text=Done");
  assert.equal(page.posts.length, 1, "a double press sends once");
  assert.match(page.posts[0][1], /send_check=yes/);
  assert.equal(page.native, 0);
  assert.deepEqual(page.errors, []);
}

async function conditions(browser) {
  let page = await open(browser);
  await page.click("#look");
  await page.waitForSelector("text=Done"); // a preview sends nothing, so it asks nothing
  page = await open(browser);
  await page.check("#mail");
  await page.click("#go");
  await page.waitForSelector("text=Done"); // the next page asks, with the price
  page = await open(browser);
  await page.check("#text");
  await page.click("#go");
  assert.ok((await box(page).innerText()).includes("by text to 5"));
}

async function others(browser) {
  const page = await open(browser);
  await page.click("#remove");
  assert.equal(await box(page).getByRole("heading").innerText(), "Remove this file?");
  assert.equal(await yes(page).innerText(), "Remove");
  await page.keyboard.press("Enter"); // the question has the focus, not the button
  await page.waitForTimeout(100);
  assert.equal(page.posts.length, 0);
  await page.getByTestId("ask-no").click();
  await page.setInputFiles("#f", { name: "big.pdf", mimeType: "application/pdf", buffer: Buffer.alloc(1500000) });
  await page.click("#up");
  assert.match(await box(page).innerText(), /too large to send together/);
  await armed(page);
  await yes(page).click();
  assert.equal(page.posts.length, 0);
  await page.fill("#n", "words");
  await page.click("#plain");
  assert.match(await box(page).innerText(), /unsaved changes in Board notes/);
  await armed(page);
  await yes(page).click();
  await page.waitForSelector("text=Done");
  assert.deepEqual(page.posts.map((p) => p[0]), ["/plain"]);
  assert.equal(page.native, 0, "no browser box");
  assert.deepEqual(page.errors, []);
}

// D-DRAFTS: leaving a half-written announcement offers Save as draft; other forms don't.
async function drafts(browser) {
  let page = await open(browser);
  await page.fill("#n", "words");
  await page.click("#away");
  assert.equal(await page.getByTestId("ask-also").count(), 0, "Board notes keeps no drafts");
  await page.getByTestId("ask-no").click();
  page = await open(browser);
  await page.fill("#title", "Pool");
  await page.click("#away");
  assert.equal(await page.getByTestId("ask-also").innerText(), "Save as draft");
  await armed(page);
  await page.getByTestId("ask-also").click();
  await page.waitForSelector("text=Done");
  assert.deepEqual(page.posts, [["/news", "title=Pool&body=&step=save_draft"]]);
}

// What stays on the page loses nothing and never switches the warning off; a name's initial
// isn't the end of a sentence.
async function stays(browser) {
  const page = await open(browser);
  await page.click("#who");
  assert.match(await box(page).innerText(), /Board only/, "the audience chosen, by name");
  await page.getByTestId("ask-no").click();
  await page.click("#link");
  assert.equal(await box(page).getByRole("heading").innerText(), "Email Casey Q. Morgan a new link?");
  await page.getByTestId("ask-no").click();
  await page.evaluate(() => document.querySelector("[data-assistant-form]").addEventListener("submit", (e) => { e.preventDefault(); window.asked = true; }));
  await page.fill("#n", "words");
  await page.click("#acorn");
  assert.equal(await box(page).count(), 0, "the helper is asked at once");
  assert.ok(await page.evaluate(() => window.asked));
  await page.click("#pdf");
  await armed(page);
  await yes(page).click();
  await page.waitForTimeout(1300);
  assert.equal(await page.inputValue("#n"), "words", "the download left the page open");
  await page.click("#away");
  assert.match(await box(page).innerText(), /unsaved changes in Board notes/);
  assert.equal(page.native, 0);
  assert.deepEqual(page.errors, []);
}

(async () => {
  const browser = await chromium.launch();
  try {
    await typed(browser);
    await typed(browser, { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    await conditions(browser);
    await others(browser);
    await drafts(browser);
    await stays(browser);
    console.log("ok");
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
