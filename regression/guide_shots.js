// The illustrated guides' pictures (owner 2026-12-12; community/guides.py, regression/guide_pictures.py).
//
//   node regression/guide_shots.js <base url> <sessions.json> <spec.json> <out dir> <result.json>
//
// For every picture in the spec (regression/guide_shots.yaml, as JSON), signs in as the persona
// of its role (the walkthrough's sessions: fictional demo people only), opens its page at its
// width in light mode, does its steps (open a section, click a link or button, fill a field,
// scroll to a heading), outlines what it highlights, and saves a 1x PNG to <out dir>/<name>.png.
// It also records the page's visible words (headings, buttons, links, labels, text), so the
// guide's [[labels]] can be checked against what the portal shows now (guide_pictures.py).
//
// <result.json>: { pictures: { <name>: { ok, error, path, status, words, width, height } } }
// Nothing here prints a cookie or a session; the server address is scrubbed from errors.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const [base, sessionsFile, specFile, outDir, resultFile] = process.argv.slice(2);
const sessions = JSON.parse(fs.readFileSync(sessionsFile, 'utf8'));
const spec = JSON.parse(fs.readFileSync(specFile, 'utf8'));
const scrub = (s) => String(s || '').replace(/https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/gi, '').split('\n')[0].slice(0, 300);

const WIDTHS = {
  desktop: { viewport: { width: 1280, height: 860 }, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'reduce' },
  phone: { viewport: { width: 390, height: 780 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1, colorScheme: 'light', reducedMotion: 'reduce' },
};

// A control or link by its visible words: exact first, then "starts with".
async function byText(page, text, scope = 'main') {
  const root = page.locator(scope).first();
  const exact = new RegExp(`^\\s*${text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`, 'i');
  for (const role of ['link', 'button', 'tab', 'menuitem', 'radio', 'checkbox']) {
    const found = root.getByRole(role, { name: exact });
    if (await found.count()) return found.first();
  }
  // Only words a person sees: "Add to calendar" names its event for screen readers (sr-only),
  // and clicking it instead of the event would stay on the calendar.
  const summaries = root.locator('summary', { hasText: text });
  for (const summary of await summaries.all()) {
    const seen = await summary.evaluate((el) => {
      const copy = el.cloneNode(true);
      copy.querySelectorAll('.sr-only').forEach((hidden) => hidden.remove());
      return copy.textContent.replace(/\s+/g, ' ');
    });
    if (seen.toLowerCase().includes(text.toLowerCase())) return summary;
  }
  const any = root.getByText(text, { exact: false });
  if (await any.count()) return any.first();
  throw new Error(`nothing reads "${text}" on ${new URL(page.url()).pathname}`);
}

async function step(page, s) {
  if (s.go) { await page.goto(base + s.go, { waitUntil: 'networkidle' }); return; }
  if (s.click) {
    const el = await byText(page, s.click, s.in || 'body');
    const before = page.url();
    await el.click();
    // A link opens a new page: wait for it (a button that changes nothing goes on at once).
    await page.waitForURL((u) => u.toString() !== before, { timeout: 5000 }).catch(() => {});
    await page.waitForLoadState('networkidle').catch(() => {});
    return;
  }
  if (s.open) {
    // Open a <details> by its summary's words (no navigation).
    const summary = page.locator('main summary', { hasText: s.open }).first();
    if (!(await summary.count())) throw new Error(`no section "${s.open}" to open`);
    await summary.evaluate((el) => { el.parentElement.open = true; });
    return;
  }
  if (s.open_all) {
    await page.locator('main details').evaluateAll((els) => els.forEach((d) => { d.open = true; }));
    return;
  }
  if (s.fill) {
    for (const [label, value] of Object.entries(s.fill)) {
      await page.locator('main').getByLabel(label, { exact: false }).first().fill(String(value));
    }
    return;
  }
  if (s.check) { await page.locator('main').getByLabel(s.check, { exact: false }).first().check(); return; }
  if (s.select) {
    for (const [label, value] of Object.entries(s.select)) {
      await page.locator('main').getByLabel(label, { exact: false }).first().selectOption({ label: value });
    }
    return;
  }
  if (s.menu) {
    // The phone's menu drawer.
    await page.getByRole('button', { name: /^menu$/i }).first().click();
    await page.waitForTimeout(300);
    return;
  }
  if (s.wait) { await page.waitForTimeout(Math.min(Number(s.wait) || 0, 3000)); return; }
  throw new Error(`unknown step ${JSON.stringify(s)}`);
}

// Outline what a picture points at: an accent ring, drawn on the page (never saved).
async function highlight(page, texts) {
  for (const text of texts || []) {
    // "css=<selector>" outlines an element by selector; anything else by its words.
    const el = text.startsWith('css=')
      ? ((await page.locator(text.slice(4)).count()) ? page.locator(text.slice(4)).first() : null)
      : await byText(page, text, 'body').catch(() => null);
    if (!el) throw new Error(`nothing to highlight reads "${text}"`);
    await el.evaluate((node) => {
      node.style.outline = '3px solid #d9480f';
      node.style.outlineOffset = '3px';
      node.style.borderRadius = node.style.borderRadius || '4px';
    });
  }
}

async function words(page) {
  return page.evaluate(() => {
    const out = new Set();
    const add = (t) => { t = (t || '').replace(/\s+/g, ' ').trim(); if (t && t.length <= 200) out.add(t); };
    document.querySelectorAll('h1,h2,h3,h4,a,button,summary,label,legend,th,option,strong,[role=tab],[aria-label]').forEach((el) => {
      add(el.textContent); add(el.getAttribute('aria-label')); add(el.getAttribute('title'));
    });
    document.querySelectorAll('input[type=submit],input[type=button]').forEach((el) => add(el.value));
    return { items: [...out], text: (document.body.innerText || '').replace(/\s+/g, ' ') };
  });
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ args: ['--no-proxy-server'] });
  const result = { pictures: {} };
  for (const shot of spec.pictures) {
    const rec = { ok: false, error: '', path: '', status: 0 };
    const sid = sessions[shot.role];
    if (!sid) { rec.error = `no demo persona for role ${shot.role}`; result.pictures[shot.name] = rec; continue; }
    const ctx = await browser.newContext(WIDTHS[shot.width || 'desktop']);
    await ctx.addCookies([{ name: 'sessionid', value: sid, url: base }]);
    const page = await ctx.newPage();
    page.setDefaultTimeout(15000);
    try {
      const res = await page.goto(base + shot.path, { waitUntil: 'networkidle' });
      rec.status = res ? res.status() : 0;
      if (rec.status >= 400) throw new Error(`HTTP ${rec.status} for ${shot.path}`);
      for (const s of shot.steps || []) await step(page, s);
      rec.path = new URL(page.url()).pathname;
      if (/\/accounts\/(2fa\/)?reauthenticate\//.test(rec.path) || /\/accounts\/login\//.test(rec.path)) {
        throw new Error(`asked to sign in again at ${rec.path}`);
      }
      Object.assign(rec, await words(page));
      await highlight(page, shot.highlight);
      if (shot.scroll_to) {
        // A heading with these words first (else any element; "css=" a selector), its top
        // just under the phone's top bar.
        const t = shot.scroll_to;
        let el = null;
        if (t.startsWith('css=')) el = page.locator(t.slice(4)).first();
        else {
          const heading = page.locator('main').getByRole('heading', { name: t });
          el = (await heading.count()) ? heading.first() : await byText(page, t, 'main');
        }
        await el.evaluate((n) => n.scrollIntoView({ block: 'start' }));
        await page.evaluate((phone) => window.scrollBy(0, phone ? -76 : -16), (shot.width || 'desktop') === 'phone');
      }
      const file = path.join(outDir, `${shot.name}.png`);
      if (shot.element) {
        const el = page.locator(shot.element).first();
        await el.screenshot({ path: file, animations: 'disabled' });
      } else {
        await page.screenshot({ path: file, animations: 'disabled', fullPage: false });
      }
      rec.ok = true;
    } catch (e) {
      rec.error = scrub(`${e && e.message}`);
    }
    result.pictures[shot.name] = rec;
    process.stderr.write(`PICTURE ${shot.name} ${rec.ok ? 'ok' : `fail - ${rec.error}`}\n`);
    await ctx.close();
  }
  await browser.close();
  fs.writeFileSync(resultFile, JSON.stringify(result));
})().catch((e) => { process.stderr.write(`guide pictures crashed: ${e && e.name}\n`); process.exit(1); });
