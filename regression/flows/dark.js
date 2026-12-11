// The dark-mode phone pass over the crawl's pages (D201, owner 2026-12-10).
//   node regression/flows/dark.js <base url> <walk-sessions.json> <walkthrough.json> <out.json>
//
// Every page the walkthrough's crawl opened for each role (its inventory, both widths, each
// page type once) is opened again signed in as that role, in dark mode at 390 px wide, and
// checked with axe-core's color-contrast rule (WCAG 2 AA). GET only. The flows' own pages are
// checked by run.js as each flow ends.
//
// <out.json>: { seconds, pages: [{ who, key, path, status, nodes, violations, error }] }
const { chromium } = require('playwright');
const fs = require('fs');
const { darkPass } = require('./lib.js');

const [base, sessionsFile, inventoryFile, outFile] = process.argv.slice(2);
const sessions = JSON.parse(fs.readFileSync(sessionsFile, 'utf8'));
const inventory = JSON.parse(fs.readFileSync(inventoryFile, 'utf8'));

// Downloads and pages that need a fresh check are not pages to look at.
const SKIP = /\/accounts\/|logout|download|\.(pdf|ics|csv|xlsx|zip)(\?|$)|\/zip\/?$|format=(csv|pdf)/;

(async () => {
  const T0 = Date.now();
  const browser = await chromium.launch({ args: ['--no-proxy-server'] });
  const pages = [];
  for (const [role, byWidth] of Object.entries(inventory.roles || {})) {
    if (!sessions[role]) continue;
    const paths = new Map();
    for (const width of ['phone', 'desktop']) {
      for (const rec of ((byWidth[width] || {}).pages || [])) {
        const p = rec.final || rec.path;
        if (!p || rec.status !== 200 || (rec.download) || SKIP.test(p)) continue;
        const key = rec.key || p;
        if (!paths.has(key)) paths.set(key, p);
      }
    }
    const cookies = [{ name: 'sessionid', value: sessions[role], url: base }];
    pages.push(...await darkPass(browser, { base, cookies, paths: [...paths.values()], who: role }));
    process.stderr.write(`DARK ${role} ${paths.size} pages ${Math.round((Date.now() - T0) / 1000)}s\n`);
  }
  await browser.close();
  fs.writeFileSync(outFile, JSON.stringify({ seconds: Math.round((Date.now() - T0) / 1000), pages }, null, 1));
})().catch((e) => { process.stderr.write(`dark pass crashed: ${e && e.name}\n`); process.exit(1); });
