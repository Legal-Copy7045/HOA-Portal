#!/usr/bin/env node
// Browser check of static/js/upload-progress.js (0.90.0), run by
// core/tests/test_upload_progress_browser.py when Node and Playwright are
// installed. A tiny server stands in for the portal (the script only sees
// HTTP): the first upload is refused with the form again ("what to fix"),
// the second is saved and redirected. The page carries the portal's CSP
// (script-src 'self', no inline script), so a script that needed inline code
// or eval would fail here.
//
// Checks: the refused upload shows its error in place (same address, no
// navigation), the script inside the new content ran, a retry is handled by
// the upload script again (progress, X-Requested-With), and the saved upload
// navigates to the redirected page with its message. Prints "ok" or throws.
"use strict";

const http = require("http");
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const ROOT = path.resolve(__dirname, "..");
const SCRIPT = fs.readFileSync(path.join(ROOT, "static/js/upload-progress.js"));
const CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:";

function page(main, title) {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body>
<main id="main">${main}</main>
<script src="/static/js/upload-progress.js"></script></body></html>`;
}

function form(error) {
  return `<h1>Add a file</h1>${error ? `<ul class="errorlist"><li>${error}</li></ul>` : ""}
<form method="post" action="/upload" enctype="multipart/form-data">
  <input type="file" name="file" id="file">
  <div class="form-actions"><button type="submit">Upload</button></div>
</form>${error ? '<script src="/static/js/marker.js"></script>' : ""}`;
}

async function main() {
  const seen = [];
  let doneReads = 0;
  const server = http.createServer((req, res) => {
    const send = (code, body, type = "text/html; charset=utf-8", extra = {}) => {
      res.writeHead(code, { "Content-Type": type, "Content-Security-Policy": CSP, ...extra });
      res.end(body);
    };
    if (req.url === "/static/js/upload-progress.js") return send(200, SCRIPT, "text/javascript");
    if (req.url === "/static/js/marker.js") {
      return send(200, 'document.body.setAttribute("data-marker-ran", "1");', "text/javascript");
    }
    if (req.url === "/form") return send(200, page(form(""), "Add a file"));
    if (req.url === "/done") {
      // Like Django's messages: shown by the first read only (the script's
      // own request, which followed the redirect), so the page opened after
      // it has none of its own and the script carries the message over.
      doneReads += 1;
      const note = doneReads === 1
        ? '<div class="messages" role="status"><div class="message success"><span>File added.</span></div></div>'
        : "";
      return send(200, page(`${note}<h1>Saved</h1>`, "Saved"));
    }
    if (req.url === "/upload" && req.method === "POST") {
      const chunks = [];
      req.on("data", (c) => chunks.push(c));
      req.on("end", () => {
        seen.push(req.headers["x-requested-with"] || "");
        if (seen.length === 1) return send(200, page(form("That file type is not allowed."), "Fix the file"));
        res.writeHead(302, { Location: "/done" });
        res.end();
      });
      return undefined;
    }
    return send(404, "no");
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch();
  try {
    const tab = await browser.newPage();
    const errors = [];
    tab.on("pageerror", (e) => errors.push(String(e)));
    tab.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    await tab.goto(`${base}/form`);
    let navigations = 0;
    tab.on("framenavigated", (f) => { if (f === tab.mainFrame()) navigations += 1; });

    // 1. Refused: the error appears in place, the address stays.
    await tab.setInputFiles("#file", { name: "a.exe", mimeType: "application/octet-stream", buffer: Buffer.from("x") });
    await tab.click("button[type=submit]");
    await tab.waitForSelector(".errorlist");
    await tab.waitForSelector("body[data-marker-ran='1']");
    if (tab.url() !== `${base}/form`) throw new Error(`address changed: ${tab.url()}`);
    if (navigations !== 0) throw new Error("the refused upload navigated");
    if ((await tab.title()) !== "Fix the file") throw new Error("title not updated");
    if (seen[0] !== "XMLHttpRequest") throw new Error("first upload not sent by the script");

    // 2. Retry: the swapped-in form is handled by the upload script again.
    await tab.setInputFiles("#file", { name: "a.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") });
    await Promise.all([tab.waitForURL(`${base}/done`), tab.click("button[type=submit]")]);
    if (seen[1] !== "XMLHttpRequest") throw new Error("the retry was not handled by the script");

    // 3. Saved: a real navigation to the redirected page, its message shown once.
    await tab.waitForSelector("text=File added.");
    const count = await tab.locator(".message").count();
    if (count !== 1) throw new Error(`expected one message, found ${count}`);
    if (doneReads !== 2) throw new Error(`expected the script's read and the page's, got ${doneReads}`);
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
