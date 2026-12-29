// The nightly walk's multi-person flows (D201, owner 2026-12-10): shared helpers.
//
// Each person signs in as themselves through the real sign-in pages (email and password, then
// the authenticator app's code) in their own browser context, and every step goes through the
// pages (real form posts, no services). A flow is a list of steps; a step names who acts and
// what they do, and asserts what each person sees, and what they must NOT see. The first step
// that fails stops the flow: it is recorded with its number, person and reason, and every
// open person's page is screenshotted at 1x (failures only).
//
// Fictional demo personas only (regression/flows/scene.py). Nothing here prints a password,
// a code or a cookie: the report gets the step's words and the error's kind and message,
// scrubbed of the server address.
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
// 0.110: every page a flow's people land on passes the layout rules too (the states a crawl of
// the seeded demo never sees: an ARC request waiting on a permit, a live meeting with people in).
const { runLayoutRules } = require('../layout_rules.js');
const { tightBelow, splitColumns } = require('../walk_rules.js');

const errName = (e) => (e && e.name ? String(e.name).slice(0, 60) : 'Error');
// The server's own address never reaches the report (nightly_walk.py artifact refuses it).
const scrub = (s) => String(s || '').replace(/https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/gi, '').slice(0, 400);
const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
// Numbers in a path are one page type (as walkthrough.js), so a page is checked once per flow.
const pattern = (p) => p.split('?')[0].replace(/\/\d+(?=\/|$)/g, '/{id}');

// --- Authenticator codes (RFC 6238, 30 s, 6 digits, SHA-1) ----------------------------------

function base32(text) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = '';
  for (const ch of text.replace(/=+$/, '').toUpperCase()) {
    const v = alphabet.indexOf(ch);
    if (v < 0) continue;
    bits += v.toString(2).padStart(5, '0');
  }
  const bytes = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(bytes);
}

function totpAt(secret, counter) {
  const msg = Buffer.alloc(8);
  msg.writeBigUInt64BE(BigInt(counter));
  const h = crypto.createHmac('sha1', base32(secret)).update(msg).digest();
  const o = h[h.length - 1] & 0xf;
  const n = ((h[o] & 0x7f) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
  return String(n % 1e6).padStart(6, '0');
}

// A code is accepted once (allauth refuses a reused code): each person waits for the next
// 30-second window when their last code came from this one.
const lastCounter = new Map();
async function freshCode(secret) {
  for (;;) {
    const counter = Math.floor(Date.now() / 30000);
    if (lastCounter.get(secret) !== counter) {
      lastCounter.set(secret, counter);
      return totpAt(secret, counter);
    }
    await new Promise((r) => setTimeout(r, 30000 - (Date.now() % 30000) + 300));
  }
}

class StepFailed extends Error {
  constructor(message) { super(message); this.name = 'StepFailed'; }
}

function fail(message) { throw new StepFailed(message); }

const REAUTH = /\/accounts\/(2fa\/)?reauthenticate\//;

// --- One person in their own browser context -------------------------------------------------

class Person {
  constructor(flow, key, creds, ctx, page, width) {
    Object.assign(this, { flow, key, creds, ctx, page, width });
    this.name = creds.name || key;
    this.visited = new Map(); // page type -> a real path, for the dark-mode pass
    // For a failure's detail: the last requests that set a new session cookie (a sign-in, a
    // session started again) and the last pages, ids and codes left out.
    this.sessionSets = [];
    page.on('response', (r) => {
      const set = r.headers()['set-cookie'] || '';
      if (/(^|\n)sessionid=/.test(set)) this.sessionSets.push(`${r.request().method()} ${pattern(new URL(r.url()).pathname).replace(/\d+\.[0-9a-f]+/, "{code}")} ${r.status()}`.slice(0, 120));
    });
  }

  // Where this person's session cookie was last set, for a failure's detail.
  sessionTrail() { return this.sessionSets.slice(-6).join(' | ') || 'none'; }

  get url() { return this.page.url(); }
  get path() { const u = new URL(this.page.url()); return u.pathname + u.search; }

  note() {
    const u = new URL(this.page.url());
    if (u.origin !== new URL(this.flow.base).origin) return;
    if (REAUTH.test(u.pathname) || /\/accounts\/(login|logout|2fa\/authenticate)\//.test(u.pathname)) return;
    const key = pattern(u.pathname);
    if (!this.visited.has(key)) this.visited.set(key, u.pathname + u.search);
  }

  // After any navigation: a fresh-check page asks for a new code (or the password), then
  // returns to where the person was going. Errors (HTTP 4xx/5xx) fail the step.
  async settle(resp, what) {
    await this.page.waitForLoadState('load').catch(() => {});
    for (let i = 0; i < 2 && REAUTH.test(new URL(this.page.url()).pathname); i += 1) {
      const code = this.page.locator('main input[name=code]');
      if (await code.count()) {
        await code.fill(await freshCode(this.creds.secret));
      } else {
        await this.page.locator('main input[name=password]').fill(this.creds.password);
      }
      [resp] = await Promise.all([
        this.page.waitForNavigation({ waitUntil: 'load' }),
        this.page.locator('main form button[type=submit]').first().click(),
      ]);
    }
    const status = resp ? resp.status() : 200;
    if (status >= 400) fail(`${what}: HTTP ${status} at ${pattern(new URL(this.page.url()).pathname)}`);
    this.note();
    return resp;
  }

  async signIn() {
    const page = this.page;
    await page.goto(this.flow.base + '/accounts/login/', { waitUntil: 'load' });
    // D-OWNER-SETUP: the password is folded under "Other sign-in options".
    await page.evaluate(() => document.querySelectorAll('details.signin-password').forEach((d) => { d.open = true; }));
    await page.fill('input[name=login]', this.creds.email);
    await page.fill('input[name=password]', this.creds.password);
    await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click('#password_sign_in')]);
    if (/2fa\/authenticate/.test(page.url())) {
      await page.fill('input[name=code]', await freshCode(this.creds.secret));
      await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click('main button[type=submit]')]);
    }
    if (/\/accounts\/(login|2fa)\//.test(new URL(page.url()).pathname)) fail(`${this.name} could not sign in (still on ${pattern(new URL(page.url()).pathname)})`);
    this.note();
  }

  // GET a page; it must open (HTTP < 400) unless `status` says otherwise (e.g. 404 for a page
  // this person must not reach).
  async go(p, { status } = {}) {
    let resp;
    // The page may still be following a background job (static/js/app.js data-poll) and reload
    // itself when the job ends, interrupting this navigation (0.139.0 PR walk, statements_mail
    // step 6): open it once more in that case.
    for (let tries = 0; ; tries += 1) {
      try {
        resp = await this.page.goto(this.flow.base + p, { waitUntil: 'load' });
        break;
      } catch (e) {
        const raced = /interrupted by another navigation|ERR_ABORTED/i.test(String((e && e.message) || ''));
        if (!raced || tries >= 1) fail(`opening ${pattern(p)}: ${errName(e)} (${String((e && e.message) || '').split('\n')[0].slice(0, 80)})`);
        await this.page.waitForLoadState('load').catch(() => {});
      }
    }
    if (status !== undefined) {
      const got = resp ? resp.status() : 0;
      if (got !== status) fail(`${pattern(p)} answered HTTP ${got}, expected ${status}`);
      return resp;
    }
    return this.settle(resp, `opening ${pattern(p)}`);
  }

  // The person must not reach the page: 404 (out of scope) or 403.
  async refused(p) {
    const resp = await this.page.goto(this.flow.base + p, { waitUntil: 'load' }).catch(() => null);
    const got = resp ? resp.status() : 0;
    if (got !== 404 && got !== 403) fail(`${this.name} reached ${pattern(p)} (HTTP ${got}); it should be refused`);
  }

  async text(selector = 'main') {
    const loc = this.page.locator(selector);
    if (!(await loc.count())) return '';
    return norm(await loc.first().innerText().catch(() => ''));
  }

  // Visible text on the page (main by default): a string (case-insensitive) or a RegExp.
  async see(what, { within = 'main' } = {}) {
    const text = await this.text(within);
    const ok = what instanceof RegExp ? what.test(text) : text.toLowerCase().includes(String(what).toLowerCase());
    if (!ok) fail(`${this.name} does not see "${String(what)}" on ${pattern(new URL(this.page.url()).pathname)}`);
  }

  async notSee(what, { within = 'main' } = {}) {
    const text = await this.text(within);
    const found = what instanceof RegExp ? what.test(text) : text.toLowerCase().includes(String(what).toLowerCase());
    if (found) fail(`${this.name} sees "${String(what)}" on ${pattern(new URL(this.page.url()).pathname)}; they must not`);
  }

  // Fill a form's fields by name. Values: string (text, textarea, select by value or label),
  // true/false (checkbox), {file: path} (upload), an array (multi-select or checkboxes of one name).
  async fill(fields, form = 'main form') {
    const scope = typeof form === 'string' ? this.page.locator(form).first() : form;
    for (const [name, value] of Object.entries(fields)) {
      const all = scope.locator(`[name="${name}"]`);
      const n = await all.count();
      if (!n) fail(`no field "${name}" in the form on ${pattern(new URL(this.page.url()).pathname)}`);
      const first = all.first();
      const tag = (await first.evaluate((el) => el.tagName)).toLowerCase();
      const type = ((await first.getAttribute('type')) || '').toLowerCase();
      if (value && typeof value === 'object' && value.file) {
        await first.setInputFiles(value.file);
      } else if (tag === 'select') {
        const values = Array.isArray(value) ? value.map(String) : [String(value)];
        const done = await first.selectOption(values).catch(() => null);
        if (!done || !done.length) await first.selectOption(values.map((label) => ({ label })));
      } else if (type === 'checkbox' || type === 'radio') {
        if (typeof value === 'boolean') {
          if (type === 'checkbox') await first.setChecked(value, { force: true });
          else if (value) await first.check({ force: true });
        } else {
          const wanted = (Array.isArray(value) ? value : [value]).map(String);
          for (let i = 0; i < n; i += 1) {
            const box = all.nth(i);
            const v = await box.getAttribute('value');
            if (type === 'radio') { if (wanted.includes(v)) await box.check({ force: true }); } else await box.setChecked(wanted.includes(v), { force: true });
          }
        }
      } else if (type === 'hidden') {
        await first.evaluate((el, v) => { el.value = v; }, String(value));
      } else {
        await first.fill(String(value));
      }
    }
  }

  // Fill (optional) and press a submit button: by its words (string or RegExp) within `form`,
  // or the form's first submit button. Waits for the page that comes back.
  async submit(fields = {}, { form = 'main form', button, expectPath } = {}) {
    const words = button === undefined ? null : (button instanceof RegExp ? button : new RegExp(escapeRe(button), 'i'));
    let scope = typeof form === 'string' ? this.page.locator(form) : form; // a selector or a locator
    // The form that holds the button (a page often has several).
    if (words) scope = scope.filter({ has: this.page.getByRole('button', { name: words }) });
    if (!(await scope.count())) fail(`no form ${button ? `with "${button}" ` : ''}on ${pattern(new URL(this.page.url()).pathname)}`);
    const target = scope.first();
    if (Object.keys(fields).length) await this.fill(fields, target);
    const btn = words ? target.getByRole('button', { name: words }) : target.locator('button[type=submit], button:not([type]), input[type=submit]');
    if (!(await btn.count())) fail(`no button "${button || 'submit'}" on ${pattern(new URL(this.page.url()).pathname)}`);
    const resp = await this.clickAndWait(btn.first(), `pressing "${button || 'submit'}"`);
    if (expectPath && !(expectPath instanceof RegExp ? expectPath.test(this.path) : this.path.startsWith(expectPath))) {
      fail(`after "${button || 'submit'}" ${this.name} is on ${pattern(this.path)}, expected ${String(expectPath)}`);
    }
    return resp;
  }

  // Press a link or button by its words (or a locator) and wait for the page.
  async click(what, { within = 'main' } = {}) {
    const loc = typeof what === 'string' || what instanceof RegExp
      ? this.page.locator(within).locator('a, button, [role=button], input[type=submit]').filter({ hasText: what instanceof RegExp ? what : new RegExp(escapeRe(what), 'i') }).first()
      : what;
    if (!(await loc.count())) fail(`no "${String(what)}" to press on ${pattern(new URL(this.page.url()).pathname)}`);
    return this.clickAndWait(loc, `pressing "${String(what)}"`);
  }

  // Answers the question box if one opened: types the word when it asks for one.
  async answerAsk() {
    const box = this.page.locator('dialog.ask[open]');
    if (!(await box.count().catch(() => 0))) return;
    const word = box.getByTestId('ask-word');
    if (await word.count()) await word.fill('send');
    await box.getByTestId('ask-yes').click();
  }

  async clickAndWait(loc, what) {
    // The portal's question box (static/js/ask.js) is answered yes: the person meant it.
    let resp;
    try {
      [resp] = await Promise.all([
        this.page.waitForNavigation({ waitUntil: 'load', timeout: 60000 }),
        loc.click().then(() => this.answerAsk()),
      ]);
    } catch (e) { fail(`${what}: ${errName(e)} (no new page)`); }
    return this.settle(resp, what);
  }

  // A same-page (fetch/HTMX) post: press, then wait for the network to be quiet.
  async press(what, { within = 'main' } = {}) {
    const loc = typeof what === 'string' || what instanceof RegExp
      ? this.page.locator(within).locator('a, button, [role=button], input[type=submit]').filter({ hasText: what instanceof RegExp ? what : new RegExp(escapeRe(what), 'i') }).first()
      : what;
    if (!(await loc.count())) fail(`no "${String(what)}" to press on ${pattern(new URL(this.page.url()).pathname)}`);
    const resp = this.page.waitForResponse((r) => r.request().method() === 'POST', { timeout: 30000 }).catch(() => null);
    await loc.click();
    await this.answerAsk();
    const r = await resp;
    if (r && r.status() >= 400) fail(`pressing "${String(what)}": HTTP ${r.status()}`);
    await this.page.waitForLoadState('networkidle').catch(() => {});
    if (/\/accounts\/(2fa\/)?reauthenticate\//.test(new URL(this.page.url()).pathname)) await this.settle(null, String(what));
    this.note();
  }

  // The href of the first link on the page whose words match (a string or RegExp).
  async href(what, { within = 'main' } = {}) {
    const loc = this.page.locator(within).locator('a').filter({ hasText: what instanceof RegExp ? what : new RegExp(escapeRe(what), 'i') }).first();
    if (!(await loc.count())) fail(`no link "${String(what)}" on ${pattern(new URL(this.page.url()).pathname)}`);
    const href = await loc.getAttribute('href');
    return new URL(href, this.page.url()).pathname + new URL(href, this.page.url()).search;
  }

  // The number in the path after `prefix` (e.g. idFrom('/arc/') on /arc/12/ -> 12).
  idFrom(prefix) {
    const m = new URL(this.page.url()).pathname.match(new RegExp(escapeRe(prefix) + '(\\d+)'));
    if (!m) fail(`no id after ${prefix} in ${pattern(new URL(this.page.url()).pathname)}`);
    return Number(m[1]);
  }
}

function escapeRe(s) { return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

const WIDTHS = {
  desktop: { viewport: { width: 1280, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1 },
};

// --- A flow run: its people, its steps, its result -------------------------------------------

class Flow {
  constructor({ browser, base, people, facts, def, shotsDir }) {
    Object.assign(this, { browser, base, people, facts, def, shotsDir });
    this.steps = [];
    this.persons = new Map();
    this.shots = [];
    this.layout = []; // { who, width, page, rule, finding, step }
    this.layoutSeen = new Set();
  }

  // The layout rules on every person's open page after a step (owner 2026-12-14, 0.110).
  async checkLayout(n) {
    for (const [key, p] of this.persons) {
      let found;
      let where = '';
      try {
        const u = new URL(p.page.url());
        if (!u.pathname || u.protocol === 'about:') continue;
        where = pattern(u.pathname);
        found = await runLayoutRules(p.page, { phone: p.width === 'phone', min: 12 });
        found.tight = await p.page.evaluate(tightBelow, { min: 16 });
        found.columns = await p.page.evaluate(splitColumns);
      } catch (e) { continue; } // a page mid-navigation or closed: the next step checks it
      for (const [rule, list] of Object.entries(found)) {
        for (const finding of list) {
          const id = `${where} ${p.width} ${rule} ${finding}`;
          if (this.layoutSeen.has(id)) continue;
          this.layoutSeen.add(id);
          this.layout.push({ who: key, width: p.width, page: where, rule, finding: scrub(finding), step: n });
        }
      }
    }
  }

  // Sign `key` in (once per flow) in their own browser context. width: desktop | phone.
  async as(key, { width = 'desktop' } = {}) {
    if (this.persons.has(key)) return this.persons.get(key);
    const creds = this.people[key];
    if (!creds) fail(`no persona "${key}" (regression/flows/scene.py)`);
    const ctx = await this.browser.newContext(WIDTHS[width]);
    const page = await ctx.newPage();
    page.setDefaultTimeout(30000);
    const person = new Person(this, key, creds, ctx, page, width);
    this.persons.set(key, person);
    await person.signIn();
    return person;
  }

  // A signed-out browser (someone who has not signed in yet, e.g. scanning a QR code).
  async stranger(key, { width = 'phone' } = {}) {
    const creds = this.people[key];
    if (!creds) fail(`no persona "${key}" (regression/flows/scene.py)`);
    const ctx = await this.browser.newContext(WIDTHS[width]);
    const page = await ctx.newPage();
    page.setDefaultTimeout(30000);
    const person = new Person(this, key, creds, ctx, page, width);
    this.persons.set(key, person);
    return person;
  }

  // One step: who acts and what they do. The first failure stops the flow.
  async step(who, what, fn) {
    const n = this.steps.length + 1;
    const started = Date.now();
    const rec = { n, who, what, status: 'pass', detail: '', seconds: 0 };
    this.steps.push(rec);
    try {
      await fn();
      if (process.env.WALK_FLOW_LAYOUT !== 'off') await this.checkLayout(n);
    } catch (e) {
      rec.status = 'fail';
      rec.detail = scrub(e instanceof StepFailed ? e.message : `${errName(e)}: ${norm(e.message).split(' Call log:')[0]}`);
      await this.screenshots(n);
      throw e;
    } finally {
      rec.seconds = Math.round((Date.now() - started) / 100) / 10;
    }
  }

  async screenshots(n) {
    const dir = path.join(this.shotsDir, this.def.key);
    fs.mkdirSync(dir, { recursive: true });
    for (const [key, p] of this.persons) {
      const file = path.join(dir, `step-${String(n).padStart(2, '0')}-${key.replace(/[^a-z0-9_-]/gi, '')}.png`);
      try {
        await p.page.screenshot({ path: file, fullPage: true });
        this.shots.push({ who: key, file: path.relative(process.cwd(), file) });
      } catch (e) { /* a closed page: no picture */ }
    }
  }

  async close() {
    for (const p of this.persons.values()) await p.ctx.close().catch(() => {});
  }
}

// --- Dark mode on a phone: axe-core's color-contrast rule ------------------------------------

// Resolved when the dark pass runs, so the helpers load where axe-core is not installed (CI's unit tests).
const axePath = () => require.resolve('axe-core/axe.min.js');
const DARK = { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1, colorScheme: 'dark', bypassCSP: true };

// Each path opened in a dark, 390-px-wide context with the given sign-in (cookies), checked
// with axe-core color-contrast (WCAG 2 AA). GET only. Returns one record per page.
async function darkPass(browser, { base, cookies = [], storageState, paths, who }) {
  const ctx = await browser.newContext({ ...DARK, ...(storageState ? { storageState } : {}) });
  if (cookies.length) await ctx.addCookies(cookies);
  const page = await ctx.newPage();
  page.setDefaultTimeout(30000);
  const out = [];
  for (const p of paths) {
    const rec = { who, key: pattern(p), path: p.split('?')[0], status: 0, violations: [], nodes: 0, error: '' };
    try {
      const resp = await page.goto(base + p, { waitUntil: 'load' });
      rec.status = resp ? resp.status() : 0;
      if (REAUTH.test(new URL(page.url()).pathname)) { rec.error = 'asks for a fresh check'; out.push(rec); continue; }
      await page.addScriptTag({ path: axePath() });
      const res = await page.evaluate(async () => {
        // eslint-disable-next-line no-undef
        const r = await axe.run(document, { runOnly: { type: 'rule', values: ['color-contrast'] }, resultTypes: ['violations'] });
        return r.violations.map((v) => ({
          id: v.id,
          impact: v.impact,
          nodes: v.nodes.slice(0, 12).map((n) => {
            const d = (n.any && n.any[0] && n.any[0].data) || {};
            return { target: String(n.target && n.target[0] || '').slice(0, 120), text: (document.querySelector(n.target[0]) || {}).textContent ? String(document.querySelector(n.target[0]).textContent).replace(/\s+/g, ' ').trim().slice(0, 60) : '', fg: d.fgColor || '', bg: d.bgColor || '', ratio: d.contrastRatio || 0, need: d.expectedContrastRatio || '' };
          }),
          count: v.nodes.length,
        }));
      });
      rec.violations = res;
      rec.nodes = res.reduce((a, v) => a + v.count, 0);
    } catch (e) { rec.error = errName(e); }
    out.push(rec);
  }
  await ctx.close();
  return out;
}

module.exports = { Flow, Person, StepFailed, fail, freshCode, totpAt, pattern, scrub, norm, darkPass, WIDTHS };
