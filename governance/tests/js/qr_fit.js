// The check-in code fits its box on a phone and a desktop (0.91.0 walk fix):
// reads an HTML file (argv[2]), prints the code's and its box's sizes as JSON.
const { chromium } = require('playwright');
const fs = require('fs');

(async () => {
  const html = fs.readFileSync(process.argv[2], 'utf8');
  const browser = await chromium.launch();
  const out = {};
  for (const [name, width] of [['phone', 390], ['desktop', 1280]]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    await page.setContent(html);
    out[name] = await page.evaluate(() => {
      const box = document.querySelector('.checkin-code').getBoundingClientRect();
      const svg = document.querySelector('.checkin-code svg').getBoundingClientRect();
      const pre = document.querySelector('pre.minutes-text');
      return {
        box: [box.width, box.height], svg: [svg.width, svg.height],
        pageWidth: document.documentElement.scrollWidth, viewport: window.innerWidth,
        preOverflows: pre.scrollWidth > pre.clientWidth + 1,
      };
    });
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(out));
})();
