#!/usr/bin/env node
// Browser check of the "working" state of forms in static/js/app.js
// (D-WORKING, owner 2026-12-17: "anything that would make the user think
// they didn't do something ... grey out buttons and disable repeat clicks"),
// run by core/tests/test_working_buttons_browser.py when Node and Playwright
// are installed. A tiny server stands in for the portal and answers slowly.
// The page carries the portal's CSP (script-src 'self', no inline script).
//
// Checks: a slow post greys out every button of its form, the pressed one
// shows a spinner and its data-busy text, a second press and Enter send
// nothing more, the pressed button's name and value still reach the server,
// a "still working" note appears after a few seconds, and the next page
// arrives; a dismissed confirm leaves the form alone; a GET form is left
// alone; a download form comes back after a moment; data-no-busy opts out.
// Prints "ok" or throws.
"use strict";

const http = require("http");
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const ROOT = path.resolve(__dirname, "..");
const APP = fs.readFileSync(path.join(ROOT, "static/js/app.js"));
const ASK = fs.readFileSync(path.join(ROOT, "static/js/ask.js"));
const CSS = fs.readFileSync(path.join(ROOT, "static/css/site.css"));
const CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:";

function page(main, title) {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title>
<link rel="stylesheet" href="/static/css/site.css"></head><body>
<main id="main">${main}</main>
<script src="/static/js/ask.js"></script><script src="/static/js/app.js"></script></body></html>`;
}

const FORMS = `<h1>Actions</h1>
<form method="post" action="/slow" id="slow" data-busy="Issuing…">
  <input type="text" name="note" id="note">
  <div class="form-actions"><button type="submit" name="go" value="issue" id="issue">Issue the certificate</button>
  <button type="submit" name="go" value="other" class="secondary" id="other">Something else</button></div>
</form>
<form method="post" action="/never" id="confirm" data-confirm="Really?"><button type="submit" id="confirm-btn">Ask first</button></form>
<form method="get" action="/search" id="search"><input name="q"><button type="submit" id="search-btn">Search</button></form>
<form method="post" action="/file" id="dl" data-download><button type="submit" id="dl-btn">Download (PDF)</button></form>
<form method="post" action="/plain" id="optout" data-no-busy><button type="submit" id="optout-btn">Opt out</button></form>`;

async function main() {
  const posts = [];
  const server = http.createServer((req, res) => {
    const send = (code, body, type = "text/html; charset=utf-8", extra = {}) => {
      res.writeHead(code, { "Content-Type": type, "Content-Security-Policy": CSP, ...extra });
      res.end(body);
    };
    if (req.url === "/static/js/ask.js") return send(200, ASK, "text/javascript");
    if (req.url === "/static/js/app.js") return send(200, APP, "text/javascript");
    if (req.url === "/static/css/site.css") return send(200, CSS, "text/css");
    if (req.url === "/form") return send(200, page(FORMS, "Actions"));
    if (req.method === "POST") {
      const chunks = [];
      req.on("data", (c) => chunks.push(c));
      req.on("end", () => {
        posts.push({ url: req.url, body: Buffer.concat(chunks).toString() });
        if (req.url === "/slow") return setTimeout(() => send(200, page("<h1>Issued</h1>", "Issued")), 3500);
        if (req.url === "/file") return send(200, "%PDF-1.4\n", "application/pdf", { "Content-Disposition": 'attachment; filename="a.pdf"' });
        return send(200, page("<h1>Done</h1>", "Done"));
      });
      return undefined;
    }
    return send(404, "no");
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ acceptDownloads: true });
    const tab = await ctx.newPage();
    const errors = [];
    tab.on("pageerror", (e) => errors.push(String(e)));
    await tab.goto(`${base}/form`);

    // 1. A dismissed confirm leaves the form as it was.
    await tab.click("#confirm-btn");
    await tab.click("[data-testid=ask-no]");
    await tab.waitForTimeout(100);
    if (await tab.isDisabled("#confirm-btn")) throw new Error("a dismissed confirm greyed out its button");

    // 2. A GET form is left alone (no working state).
    await tab.evaluate(() => document.getElementById("search").addEventListener("submit", (e) => e.preventDefault()));
    await tab.click("#search-btn");
    await tab.waitForTimeout(100);
    if (await tab.isDisabled("#search-btn")) throw new Error("a search form was greyed out");

    // 3. data-no-busy opts out.
    await tab.evaluate(() => document.getElementById("optout").addEventListener("submit", (e) => e.preventDefault()));
    await tab.click("#optout-btn");
    await tab.waitForTimeout(100);
    if (await tab.isDisabled("#optout-btn")) throw new Error("data-no-busy was greyed out");

    // 4. A download comes back after a moment.
    const download = tab.waitForEvent("download");
    await tab.click("#dl-btn");
    await download;
    await tab.waitForTimeout(100);
    if (!(await tab.isDisabled("#dl-btn"))) throw new Error("the download button was not greyed out while it was asked for");
    await tab.waitForFunction(() => !document.getElementById("dl-btn").disabled, null, { timeout: 8000 });

    // 5. The slow post. While a post is on its way the page cannot be
    // asked from outside (Playwright sees a navigation), so the page reports
    // its own state on the console every 100 ms.
    const states = [];
    tab.on("console", (m) => { if (m.text().startsWith("STATE ")) states.push(JSON.parse(m.text().slice(6))); });
    await tab.evaluate(() => {
      window.setInterval(() => {
        const issue = document.getElementById("issue");
        const note = document.querySelector("[data-testid=working-note]");
        if (!issue) return;
        console.log("STATE " + JSON.stringify({
          disabled: issue.disabled, other: document.getElementById("other").disabled,
          text: issue.textContent.trim(), working: issue.classList.contains("is-working"),
          busy: document.getElementById("slow").getAttribute("aria-busy"), note: note ? note.textContent : "",
        }));
      }, 100);
      // A second press and Enter while it works (they must send nothing).
      document.getElementById("slow").addEventListener("submit", () => {
        window.setTimeout(() => {
          document.getElementById("other").click();
          document.getElementById("slow").requestSubmit();
        }, 300);
      });
    });
    const arrived = tab.waitForURL(`${base}/slow`, { timeout: 15000 });
    await tab.click("#issue", { noWaitAfter: true });
    await arrived;
    await tab.waitForSelector("text=Issued");
    const busy = states.filter((x) => x.disabled);
    if (!busy.length) throw new Error("the pressed button was never greyed out");
    const first = busy[0];
    if (!first.other) throw new Error("the form's other button stayed usable");
    if (first.text !== "Issuing…") throw new Error(`the pressed button says "${first.text}"`);
    if (!first.working || first.busy !== "true") throw new Error("no spinner or aria-busy on the working form");
    const noted = states.find((x) => x.note);
    if (!noted || !/Still working/.test(noted.note)) throw new Error("no still-working note while it worked");
    const slow = posts.filter((p) => p.url === "/slow");
    if (slow.length !== 1) throw new Error(`expected one post, the server got ${slow.length}`);
    if (!/go=issue/.test(slow[0].body)) throw new Error(`the pressed button's value was not sent: ${slow[0].body}`);
    if (posts.some((p) => p.url === "/never")) throw new Error("a dismissed confirm was sent");
    if (errors.length) throw new Error(`page errors: ${errors.join(" | ")}`);
  } finally {
    await browser.close();
    server.close();
  }
  console.log("ok");
}

main().catch((e) => {
  console.error(e && e.stack ? e.stack : String(e));
  process.exit(1);
});
