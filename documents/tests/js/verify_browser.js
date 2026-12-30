// The public Verify page in a real browser (test_verify_browser.py): the code, then the
// PDF chosen with no other press, a changed copy, one that is right, and a phone's width.
"use strict";
const { chromium } = require("playwright");
const { VERIFY_BASE: BASE, VERIFY_CODE: CODE, VERIFY_GOOD: GOOD, VERIFY_BAD: BAD, VERIFY_SHOTS: SHOTS } = process.env;

function must(ok, words) { if (!ok) throw new Error(words); }

(async () => {
  const browser = await chromium.launch();
  try {
    for (const [name, width, height] of [["desktop", 1280, 800], ["phone", 390, 844]]) {
      const page = await browser.newPage({ viewport: { width, height } });
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      const look = async (step) => {
        const wide = await page.evaluate(() => document.documentElement.scrollWidth);
        must(wide <= width, `${name} ${step}: ${wide} px wide`);
        must((await page.url()).indexOf(CODE) === -1, "the code is in the address");
        if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}-${step}.png`, fullPage: true });
      };
      await page.goto(BASE + "/verify/");
      must(!(await page.locator("[data-file-send]").isVisible()), "the button shows before a file");
      await look("start");
      await page.fill("#id_code", CODE);
      await page.click("[data-testid=verify-button]");
      await page.waitForSelector("text=We found this document");
      if (name === "desktop") {
        const foot = await page.locator(".answer-foot").boundingBox();
        must(foot.y + foot.height <= height, "the answer needs scrolling on a computer");
      }
      await look("found");
      await page.setInputFiles("#id_copy", BAD);
      await page.waitForSelector("[data-testid=verify-mismatch]");
      must(await page.locator("[data-testid=verify-title]").isVisible(), "the document is not shown");
      await look("mismatch");
      await page.setInputFiles("#id_copy", GOOD); // on the page the answer replaced
      await page.waitForSelector("text=Your copy is genuine");
      await look("genuine");
      const [file] = await Promise.all([
        page.waitForEvent("download"),
        page.click("[data-testid=verify-certificate]"),
      ]);
      must(file.suggestedFilename() === `certificate-${CODE}.pdf`, file.suggestedFilename());
      must(!errors.length, errors.join("; "));
      await page.close();
    }
    console.log("OK");
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
