// D-FAB-CLEAR browser check (core/tests/test_fab_clear.py): a page with a sticky
// setup bar of buttons and the "Ask Acorn" button, on a phone and a desktop. Reads
// the real site.css and assistant.js; prints one JSON line of what it found.
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const css = fs.readFileSync(path.join(root, "static/css/site.css"), "utf8");
const js = fs.readFileSync(path.join(root, "static/js/assistant.js"), "utf8");
const filler = Array.from({ length: 60 }, (_, i) => `<p>Line ${i + 1}</p>`).join("");
const page = (tabbar) => `<!doctype html><html><head><meta name="viewport" content="width=device-width">
<style>${css}</style></head><body><div class="shell">
<main class="content">${filler}<div class="setup-actions"><a class="btn" href="#">Back</a>
<button class="primary" data-testid="save">Save and next</button>
<button data-testid="skip">Skip for now</button></div><p data-testid="last">The end</p></main>
${tabbar ? '<nav class="tabbar">tabs</nav>' : ""}
<button type="button" class="assistant-fab primary" data-assistant-open aria-expanded="false">Ask Acorn</button>
<div id="assistant-panel" hidden><div data-assistant-inner></div><button data-assistant-close>x</button></div>
</div><script>${js}</script></body></html>`;

function overlap(a, b) {
  return !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
}

(async () => {
  const browser = await chromium.launch();
  const out = [];
  for (const [name, viewport, tabbar] of [
    ["phone", { width: 390, height: 700 }, true],
    ["desktop", { width: 1280, height: 800 }, false],
  ]) {
    const ctx = await browser.newContext({ viewport });
    const p = await ctx.newPage();
    await p.setContent(page(tabbar));
    for (const at of [0, 0.5, 1]) {
      await p.evaluate((f) => window.scrollTo(0, (document.body.scrollHeight - innerHeight) * f), at);
      await p.waitForTimeout(150);
      const boxes = await p.evaluate(() => {
        const r = (el) => { const b = el.getBoundingClientRect(); return { left: b.left, right: b.right, top: b.top, bottom: b.bottom, h: b.height }; };
        return {
          fab: r(document.querySelector(".assistant-fab")),
          buttons: Array.from(document.querySelectorAll(".setup-actions .btn, .setup-actions button, [data-testid=last]")).map((el) => ({ text: el.textContent.trim(), box: r(el) })),
        };
      });
      for (const b of boxes.buttons) {
        if (b.box.h && b.box.bottom > 0 && b.box.top < viewport.height && overlap(boxes.fab, b.box)) {
          out.push({ view: name, at, covered: b.text });
        }
      }
    }
    await ctx.close();
  }
  await browser.close();
  console.log(JSON.stringify({ covered: out }));
})().catch((e) => { console.error(e); process.exit(1); });
