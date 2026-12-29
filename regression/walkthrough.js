// Walkthrough stage: every role, every menu and hub page, on a desktop and a phone.
//   node regression/walkthrough.js <base url> <sessions.json> <inventory.json> <shots dir> <checks.json>
//
// For each role session (regression/page_setup.py walk-sessions) and each width
// (desktop 1280x900, phone 390x844 with touch), it records the menu (sections,
// items, badges, hub tiles; on the phone after opening the menu), then visits
// every menu and hub page and every page type reached from them (numbers in the
// path are one page type, as in pages.js; GET only, no downloads, no sign-out).
// Per page it records the final URL, HTTP status, <h1>, breadcrumbs, section
// headings, buttons, links and forms (labels only) and a full-page screenshot in
// <shots dir>/<role>/<desktop|phone>/<slug>.png (and <role>-homeowner/ for the
// Homeowner Mode pass of a role with the Homeowner/Board switch, D116).
//
// Automated checks (stable IDs WALK-, regression/ids/walkthrough.yaml):
//   - a menu entry or hub tile has the same label as its page's <h1>;
//   - no sideways scroll; nothing (button, input, card, table cell...) wider
//     than its container or running off the screen;
//   - (0.88.0, owner 2026-12-08) every 50%-radius circle is square, status chips and badges
//     are one line, buttons on one line of an action row share top and height, event and
//     calendar title links are not underlined at rest;
//   - (owner 2026-12-11) no large empty gap: no column as wide as the one beside it ends 320 px
//     or more above it while the page goes on below (walk_rules.js emptyGaps);
//   - (owner 2026-12-12) a button or action row keeps at least 8 px above the next section
//     (walk_rules.js tightBelow);
//   - (owner 2026-12-12) tables in one card with the same columns line them up (walk_rules.js
//     splitColumns);
//   - (owner 2026-12-12) on a desktop, every menu item and section heading, with its count, is one
//     line (walk_rules.js navWraps);
//   - on a phone, buttons and links outside running text are at least 40x40 px;
//   - no duplicate labels in one role's menu (sidebar and hub tiles);
//   - every page a role can reach opens (HTTP 200) instead of only redirecting;
//   - no console or Content-Security-Policy errors;
//   - first-time homeowner (owner role, desktop and phone): the home page's five tasks
//     are each reachable in at most 2 clicks and land on a page with an obvious next step.
// With WALK_EFFORT_SPEC (regression/effort.yaml as JSON) it also runs the board effort
// pass (regression/effort.js, D133) after the crawl: a normal month of board tasks by
// clicking, with clicks, page loads and seconds counted per task against a target.
// The inventory (role -> width -> menu + pages) is what the reviewers read.
const { chromium } = require('playwright');
const fs = require('fs');
// The report records the kind of error (err.name), never String(err): its text can carry a
// server address, a path or a page's own words (0.89.0 security review, E-5).
const errName = (e) => (e && e.name ? String(e.name).slice(0, 60) : 'Error');
const { isReauthLanding, isDownloadError, isDownloadOk, emptyGaps, tightBelow, splitColumns, navWraps } = require('./walk_rules.js');
// 0.110: the rules learned from the owner's own reports (regression/tests/test_reported_layouts.py).
const { runLayoutRules, RULE_CHECKS } = require('./layout_rules.js');
// Large empty gaps (owner 2026-12-11): a column as wide as its neighbour ending this far above it,
// with the page going on below, is a hole (walk_rules.js emptyGaps).
const GAP_MIN = 320;
// Buttons on the next section (owner 2026-12-12): at least this far above what follows them.
const CROWDED_MIN = 12;
const TIGHT_MIN = 16; // 0.110 (was 8): the gaps the owner reported were 4-14px
const path = require('path');

const [base, sessionsFile, inventoryFile, shotsDir, checksFile] = process.argv.slice(2);
const sessions = JSON.parse(fs.readFileSync(sessionsFile, 'utf8'));
const ROLE_ORDER = ['owner', 'authorized', 'view_only', 'tenant', 'former_owner', 'board', 'officer',
  'manager', 'arc_reviewer', 'auditor', 'sysadmin'];
const allRoles = [...ROLE_ORDER.filter((r) => sessions[r]), ...Object.keys(sessions).filter((r) => !ROLE_ORDER.includes(r))];
// WALK_ROLES=owner,board (0.91.1, owner 2026-12-10, release speed-up B): a builder's walk of
// the roles its change touches, before handback. Unset: every role, as the nightly and
// full-check walks always run. A role name that is not signed in is an error, not a quiet skip.
const ONLY = (process.env.WALK_ROLES || '').split(',').map((r) => r.trim()).filter(Boolean);
const unknownRoles = ONLY.filter((r) => !allRoles.includes(r));
if (unknownRoles.length) {
  process.stderr.write(`WALK_ROLES names roles with no session: ${unknownRoles.join(', ')}\n`);
  process.exit(2);
}
const roles = ONLY.length ? allRoles.filter((r) => ONLY.includes(r)) : allRoles;
// WALK_SCOPE (D-WALK-NIGHTLY, owner 2026-12-15: "Do full walks overnight"; "Only the areas it
// changes"): a pull request's walk, regression/walk_scope.py's plan as JSON. Only pages whose
// address matches one of its patterns are opened and checked (desktop and phone, in their
// states); the others are only read for their links (one request, no browser), so the pages
// behind them are still found. No board effort pass; the mode and first-time homeowner passes
// only with the home page. Unset: the whole walk, as the nightly and full-check walks run.
const SCOPE = process.env.WALK_SCOPE ? JSON.parse(fs.readFileSync(process.env.WALK_SCOPE, 'utf8')) : null;
const SCOPE_RES = SCOPE ? SCOPE.pages.map((p) => new RegExp(p)) : [];
const inScope = (href) => !SCOPE || SCOPE_RES.some((re) => re.test(href.split('?')[0].replace(/^\//, '')));
const HOME_IN_SCOPE = inScope('/');
const WIDTHS = {
  desktop: { viewport: { width: 1280, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1 },
};
// Downloads (with or without a query string) are not pages; same list as pages.js.
// /help/ask/ is the "Ask the board" shortcut: it forwards to a new owner request by design (D73).
// Getting started (0.54.0): the steps index opens the first step, and each step's
// "go" link forwards to the real page with ?next= back to the flow, by design.
const SKIP = [/logout/, /\/help\/ask\//, /\/help\/getting-started\/steps\/$/, /\/help\/getting-started\/steps\/[a-z_-]+\/go\//, /\/ops\/status\/keys\/.+/, /\/ops\/status\/restart\//, /\/ops\/tasks\/restore\//, /\/receipts\//, /\.(pdf|ics|csv|xlsx|zip)(\?|$)/, /\/zip\/?$/, /format=(csv|pdf)/, /\/disbursements\/\d+\/register\//, /download/, /\/files?\//, /\/letters?\//, /statement/,
  /export/, /\/static\//, /\/2fa\/.+/, /reauthenticate/, /\/password\//, /\/email\//, /#/];
// Downloads checked as downloads (expect a file, not a page): the meeting
// packet .zip (WT-003, WT-042).
const DOWNLOADS = [{ re: /\/meetings\/\d+\/packets\/\d+\/zip\/?$/, type: 'application/zip' }];
// Pages that must ask for a fresh second factor before they open (server tasks, Keys and
// connections, Message hold, the recovery kit, the sign-in email, where logins are kept):
// landing on /accounts/2fa/reauthenticate/ is expected (WD-010), so it is a pass ("asks for a
// fresh check"), not a redirect (walk_rules.js). A link that sends a file is a download pass,
// not HTTP 0 (0.89.0).
// Exactly the pages that ask on opening (D168, owner 2026-12-01: routine server tasks such as Back
// up now, the DR test, the schedule, the test box, testers, file storage, repair, and the Server
// tasks and Keys and connections lists open without one and ask only when something is changed).
// The extra tunnel connectors (tunnel_orphans) and a key change's own page open without one
// (0.96.0 review SEC-001); Make this the production site and Use preview ask (SEC-002).
// Kept in step with the views by core/tests/test_walk_fresh_pages.py, both ways (the server
// secrets from the task registry's fresh flag).
const REAUTH_EXPECTED = [/^\/ops\/tasks\/secret\/(?!tunnel_orphans\/)[a-z_]+\//, /^\/ops\/tasks\/recovery-kit\//,
  /^\/ops\/tasks\/restore\//, /^\/ops\/tasks\/make-production\//, /^\/ops\/tasks\/preview\//,
  /^\/ops\/status\/keys\/(?!change\/)[a-z0-9_-]+\//, /^\/board\/mail-hold\/open\//,
  /^\/account\/sign-in-email\//, /^\/ops\/emergency-sheet\/where\//];
const REAUTH_LANDING = /\/accounts\/2fa\/reauthenticate(\/webauthn)?\//;
// High enough for every page type of the busiest roles (board, officer stopped at 200 in
// the 0.55.0 run); a full check has no time pressure (one 4-hour dead-task limit).
const MAX_PAGES = Number(process.env.WALK_MAX_PAGES || 1000);
// Progress (0.89.0): short lines on stderr that run.py shows as they arrive (walk_progress.py
// rebuilds each one from checked parts). Only the role name, counts and elapsed seconds.
const T0 = Date.now();
const PROGRESS_EVERY = Math.max(1, Number(process.env.WALK_PROGRESS_EVERY || 10));
function progress(event, role, extra = {}) {
  const n = roles.indexOf(role) + 1;
  if (n < 1) return;
  const line = { event, role, n, of: roles.length, s: Math.round((Date.now() - T0) / 1000), ...extra };
  process.stderr.write(`WALK-PROGRESS ${JSON.stringify(line)}\n`);
}
const CONCURRENCY = Number(process.env.WALK_CONCURRENCY || 3);
// Records of one page type opened in different states (0.110): the first and up to SAMPLES - 1 more.
const SAMPLES = Math.max(1, Number(process.env.WALK_SAMPLES || 3));
const TAP = 40;

const pattern = (p) => {
  const [pth, q = ''] = p.split('?');
  const mine = /(^|&)mine=1(&|$)/.test(q) ? '?mine=1' : '';
  return pth.replace(/\/\d+(?=\/|$)/g, '/{id}') + mine;
};
const slug = (key) => (key === '/' ? 'home' : key.replace(/\{id\}/g, 'id').replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '').toLowerCase());
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();

// --- In-page readers (run in the browser) ---------------------------------------

function readMenu() {
  const txt = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : '');
  const clean = (el) => {
    if (!el) return '';
    const c = el.cloneNode(true);
    c.querySelectorAll('.badge-count, .sr-only, svg').forEach((n) => n.remove());
    return txt(c);
  };
  const badge = (el) => {
    const b = el && el.querySelector('.badge-count');
    return b && b.firstChild ? Number(b.firstChild.textContent.trim()) || 0 : 0;
  };
  // Every section, open or collapsed (WD-007): the work sections sit inside one Board group
  // (D64, .nav-work) and a staff member's own home and Community after them (.nav-own, D100).
  // D-MENUS: a work section's heading is a link to its overview (a.nav-hub-link beside the
  // <details>, whose summary is only the open/close button); it is read as the section's
  // title and as its first entry, named as its page ("Association overview").
  const hubName = (a) => {
    const c = a.cloneNode(true);
    c.querySelectorAll('.badge-count, svg').forEach((n) => n.remove());
    return txt(c);
  };
  const sections = [...document.querySelectorAll('#sidebar .nav .nav-section')].map((sec) => {
    const summary = sec.querySelector(':scope > summary');
    const group = sec.parentElement && sec.parentElement.classList.contains('nav-hub-group') ? sec.parentElement : null;
    const hub = group ? group.querySelector(':scope > a.nav-hub-link') : null;
    const shown = hub ? hub.querySelector('.group-count') : null;
    return {
      key: sec.getAttribute('data-nav-group') || '',
      work: !!sec.closest('.nav-work'),
      title: hub ? clean(hub) : clean(summary),
      count: hub ? (shown ? Number(shown.firstChild.textContent.trim()) || 0 : 0) : badge(summary),
      open: sec.tagName === 'DETAILS' ? sec.open : true,
      items: [...(hub ? [hub] : []), ...sec.querySelectorAll(':scope > a')].map((a) => ({
        label: a === hub ? hubName(a) : clean(a), href: a.getAttribute('href'),
        count: a === hub ? (a.querySelector('.hub-count') ? Number(a.querySelector('.hub-count').firstChild.textContent.trim()) || 0 : 0) : badge(a),
        current: a.getAttribute('aria-current') === 'page',
      })),
    };
  });
  const foot = [...document.querySelectorAll('#sidebar .foot-links a')].map((a) => ({ label: clean(a), href: a.getAttribute('href') }));
  // name: the persona's display name (fictional demo person), for the nightly report.
  return { sections, foot, name: txt(document.querySelector('#sidebar .who')), roles: txt(document.querySelector('#sidebar .who-sub')), mode: document.body.getAttribute('data-ui-mode') || '' };
}

function readPage() {
  const txt = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : '');
  const clean = (el) => {
    if (!el) return '';
    const c = el.cloneNode(true);
    c.querySelectorAll('.badge-count, .sr-only, svg').forEach((n) => n.remove());
    return txt(c);
  };
  const main = document.querySelector('#main') || document.body;
  const uniq = (xs) => [...new Set(xs.filter(Boolean))];
  const labelFor = (f) => {
    if (f.id) { const l = document.querySelector(`label[for="${CSS.escape(f.id)}"]`); if (l) return clean(l); }
    const wrap = f.closest('label'); if (wrap) return clean(wrap);
    return f.getAttribute('aria-label') || f.getAttribute('name') || f.type || f.tagName.toLowerCase();
  };
  const forms = [...main.querySelectorAll('form')].map((f) => ({
    method: (f.getAttribute('method') || 'get').toLowerCase(),
    fields: uniq([...f.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea')].map(labelFor)).slice(0, 30),
    submit: uniq([...f.querySelectorAll('button, input[type=submit]')].map((b) => clean(b) || b.value)).slice(0, 10),
  }));
  const buttons = uniq([...main.querySelectorAll('.page-actions a, .page-actions button, a.btn, button, input[type=submit]')]
    .map((b) => clean(b) || b.value || b.getAttribute('aria-label'))).slice(0, 40);
  const links = [...main.querySelectorAll('a[href]')];
  // Hub tiles only: Welcome's tiles introduce pages that are also in the menu.
  const tiles = [...main.querySelectorAll('ul.tiles:not(.welcome-tiles) a.tile')].map((a) => ({
    label: clean(a.querySelector('strong')), href: a.getAttribute('href'), text: clean(a.querySelector('span')),
  }));
  return {
    // The page's shape (0.110): which parts are on it and in what state, so the sample pass
    // can tell a record in a new state from another record in a state already checked.
    shape: uniq([
      ...[...main.querySelectorAll('[data-testid]')].map((e) => e.getAttribute('data-testid').replace(/\d+/g, '#')),
      ...[...main.querySelectorAll('.status, .badge, .step-tag')].map((e) => txt(e).replace(/[\d,.$]+/g, '#')),
      ...[...main.querySelectorAll('form')].map((f) => (f.getAttribute('action') || '').replace(/\d+/g, '#')),
    ]).sort().join('|'),
    title: document.title,
    h1: clean(main.querySelector('h1')),
    h1_count: main.querySelectorAll('h1').length,
    subtitle: txt(main.querySelector('.page-head .subtitle')),
    crumbs: uniq([...main.querySelectorAll('.crumbs')].map(clean)),
    headings: uniq([...main.querySelectorAll('h2, h3')].map(clean)).slice(0, 40),
    buttons,
    links: uniq(links.map(clean)).slice(0, 60),
    link_count: links.length,
    hrefs: uniq(links.map((a) => a.getAttribute('href'))),
    forms,
    tables: main.querySelectorAll('table').length,
    tiles,
    // D64: the page carries the Board (or Staff) badge from its menu entry.
    board_badge: !!document.querySelector('[data-board-badge]'),
    height: document.documentElement.scrollHeight,
  };
}

function layoutChecks(args) {
  const { phone, tap } = args;
  const vw = document.documentElement.clientWidth;
  const scroll = document.documentElement.scrollWidth - window.innerWidth;
  const main = document.querySelector('#main') || document.body;
  const scope = [main, document.querySelector('.topbar')].filter(Boolean);
  const all = (sel) => scope.flatMap((s) => [...s.querySelectorAll(sel)]);
  const visible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    // Inside a closed <details> (other than its summary): not shown.
    const closed = el.closest('details:not([open])');
    if (closed && !el.closest('summary')) return false;
    if (el.checkVisibility && !el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const scroller = (el) => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const ox = getComputedStyle(p).overflowX;
      if (ox === 'auto' || ox === 'scroll') return p;
    }
    return null;
  };
  const describe = (el, extra) => {
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/)[0] : '';
    const t = (el.textContent || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 30);
    return `${el.tagName.toLowerCase()}${cls}${t ? ` "${t}"` : ''} ${extra}`;
  };
  const overflow = [];
  for (const el of all('button, input:not([type=hidden]), select, textarea, .card, .stat, .tile, td, th, a.btn, img, table, pre, .page-actions')) {
    if (!visible(el) || scroller(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.right > vw + 1 || r.left < -1) { overflow.push(describe(el, `runs off the screen (${Math.round(r.left)}..${Math.round(r.right)} of ${vw}px)`)); continue; }
    const parent = el.parentElement;
    if (!['TD', 'TH', 'TABLE'].includes(el.tagName) && parent && parent.clientWidth > 0) {
      const pr = parent.getBoundingClientRect();
      const pad = parseFloat(getComputedStyle(parent).paddingRight) || 0;
      if (r.right > pr.right - pad + 1 && getComputedStyle(parent).overflowX === 'visible') {
        overflow.push(describe(el, `wider than its container (${Math.round(r.width)}px in ${Math.round(pr.width)}px)`));
        continue;
      }
    }
    if ((el.tagName === 'TD' || el.tagName === 'TH' || el.classList.contains('card')) && el.scrollWidth > el.clientWidth + 1
      && getComputedStyle(el).overflowX === 'visible') {
      overflow.push(describe(el, `content spills out (${el.scrollWidth}px in ${el.clientWidth}px)`));
    }
  }
  const small = [];
  if (phone) {
    for (const el of all('a[href], button, input[type=submit], input[type=button], input[type=checkbox], input[type=radio], select, summary')) {
      if (!visible(el)) continue;
      if (el.tagName === 'A' && getComputedStyle(el).display === 'inline') {
        // A link inside running text (a sentence) is exempt.
        const p = el.parentElement;
        const around = p ? p.textContent.replace(/\s+/g, ' ').trim().length - el.textContent.replace(/\s+/g, ' ').trim().length : 0;
        if (around > 3) continue;
      }
      const target = (el.type === 'checkbox' || el.type === 'radio') && el.closest('label') ? el.closest('label') : el;
      const r = target.getBoundingClientRect();
      if (r.width < tap || r.height < tap) small.push(describe(el, `${Math.round(r.width)}x${Math.round(r.height)}px`));
    }
  }
  // Action rows that sit on, or touch, the boxes after them (D88: the
  // dashboard's Record payments received sat on the stat tiles), and stat
  // tiles or tiles that overlap a button. Cards in one column of the
  // dashboard have one width (WT-033).
  const touch = [];
  const meets = (a, b) => a.left < b.right && b.left < a.right;
  for (const row of all('.form-actions, .quick-row, .actions-row')) {
    if (!visible(row)) continue;
    const next = row.nextElementSibling;
    if (!next || !visible(next)) continue;
    const a = row.getBoundingClientRect();
    const b = next.getBoundingClientRect();
    if (meets(a, b) && b.top < a.bottom + 4) touch.push(describe(row, `touches the ${next.tagName.toLowerCase()}${typeof next.className === 'string' && next.className ? '.' + next.className.split(/\s+/)[0] : ''} below it (${Math.round(b.top - a.bottom)}px apart)`));
  }
  const boxes = all('.stat, .tiles .tile').filter(visible).map((el) => [el, el.getBoundingClientRect()]);
  for (const btn of all('a.btn, button').filter(visible)) {
    const r = btn.getBoundingClientRect();
    for (const [box, b] of boxes) {
      if (box.contains(btn) || btn.contains(box)) continue;
      if (r.left < b.right - 1 && b.left < r.right - 1 && r.top < b.bottom - 1 && b.top < r.bottom - 1) {
        touch.push(describe(btn, `overlaps ${describe(box, '')}`));
        break;
      }
    }
  }
  const dash = document.querySelector('.split.dash');
  if (phone && dash) {
    const widths = all('.split.dash .card').filter(visible).map((el) => Math.round(el.getBoundingClientRect().width));
    if (widths.length > 1 && Math.max(...widths) - Math.min(...widths) > 2) touch.push(`dashboard cards differ in width (${widths.join(', ')}px)`);
  }
  // 0.88.0 (owner 2026-12-08): the layout faults the owner found by eye fail the
  // stage. (1) A circle (radio, avatar, initials, swatch, dot: anything with a
  // 50% radius) is as wide as it is tall; (2) a status chip or badge is one
  // line; (3) buttons on one line of an action row share top and height;
  // (4) an event or calendar title link has no underline until hovered or
  // focused. (5) no sideways scroll is `scroll` above.
  const round = [];
  for (const el of all('*')) {
    const cs = getComputedStyle(el);
    if (cs.borderTopLeftRadius !== '50%' || !visible(el)) continue;
    const r = el.getBoundingClientRect();
    if (Math.abs(r.width - r.height) > 1) round.push(describe(el, `is ${Math.round(r.width)}x${Math.round(r.height)}px, not round`));
  }
  const wrapped = [];
  // A chip is one line: its box is no taller than about one line of its text
  // (a stacked calendar date chip, month over day, is two lines by design).
  for (const el of all('.status, .badge, .badge-count, .chip')) {
    if (!visible(el) || el.closest('.sr-only')) continue;
    const cs = getComputedStyle(el);
    const fs = parseFloat(cs.fontSize) || 14;
    const lh = parseFloat(cs.lineHeight) || fs * 1.3;
    const inner = el.getBoundingClientRect().height - (parseFloat(cs.paddingTop) || 0) - (parseFloat(cs.paddingBottom) || 0)
      - (parseFloat(cs.borderTopWidth) || 0) - (parseFloat(cs.borderBottomWidth) || 0);
    if (inner > lh * 1.6) wrapped.push(describe(el, `wraps onto more than one line (${Math.round(inner)}px tall, line ${Math.round(lh)}px)`));
  }
  const misaligned = [];
  for (const row of all('.form-actions, .actions-row, .quick-row, .row-actions, .decision-actions, .button-row')) {
    if (!visible(row)) continue;
    const btns = [...row.querySelectorAll('button, a.btn, input[type=submit]')].filter(visible);
    const lines = [];
    for (const b of btns) {
      const r = b.getBoundingClientRect();
      const line = lines.find((l) => Math.abs(l.top - r.top) < r.height / 2);
      if (line) line.items.push([b, r]); else lines.push({ top: r.top, items: [[b, r]] });
    }
    for (const line of lines) {
      const [first, fr] = line.items[0];
      for (const [b, r] of line.items.slice(1)) {
        if (Math.abs(r.height - fr.height) > 2 || Math.abs(r.top - fr.top) > 2) {
          misaligned.push(describe(b, `is ${Math.round(r.height)}px tall at ${Math.round(r.top)}, beside ${describe(first, '')} ${Math.round(fr.height)}px at ${Math.round(fr.top)}`));
        }
      }
    }
  }
  const underlined = [];
  for (const a of all('a.todo-link, .hub-dates .grow > a:first-child, .card a.title[href*="/calendar/"], .list a.title[href*="/calendar/"]')) {
    if (!visible(a)) continue;
    if (a.matches(':hover, :focus-visible')) continue;
    if (a.closest('nav, .crumbs, .filters, .subnav, .page-actions')) continue;
    const t = a.querySelector('.title');
    if (getComputedStyle(a).textDecorationLine.includes('underline') || (t && getComputedStyle(t).textDecorationLine.includes('underline'))) {
      underlined.push(describe(a, 'is underlined at rest'));
    }
  }
  return { scroll, overflow, small, touch, round, wrapped, misaligned, underlined };
}

// --- Crawl ---------------------------------------------------------------------------

async function context(browser, role, width) {
  const ctx = await browser.newContext(WIDTHS[width]);
  await ctx.addCookies([{ name: 'sessionid', value: sessions[role], url: base }]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(30000);
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)); });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 200)));
  return { ctx, page, errors };
}

async function menuFor(view, role, width, add) {
  const { page } = view;
  await page.goto(base + '/', { waitUntil: 'load' });
  const dir = path.join(shotsDir, role, width);
  fs.mkdirSync(dir, { recursive: true });
  let opened = true;
  if (width === 'phone') {
    const toggle = page.locator('.topbar [data-nav-toggle]');
    if (await toggle.count()) {
      await toggle.click();
      await page.waitForTimeout(400);
    }
    opened = await page.evaluate(() => {
      const s = document.querySelector('#sidebar');
      return !!s && getComputedStyle(s).visibility === 'visible' && s.getBoundingClientRect().right > 0;
    });
    add(`${role} phone: the menu opens from the Menu button`, opened, opened ? '' : 'sidebar not visible after tapping Menu');
  }
  const menu = await page.evaluate(readMenu);
  // Open every group, then measure the entries (tap size on a phone).
  const sizes = await page.evaluate((tap) => {
    document.querySelectorAll('#sidebar details').forEach((d) => { d.open = true; });
    // A hidden heading (a hub group with no pages under it) is not an entry anyone taps.
    return [...document.querySelectorAll('#sidebar .nav a, #sidebar summary')].filter((a) => !a.closest('[hidden]') && getComputedStyle(a).display !== 'none').map((a) => {
      const r = a.getBoundingClientRect();
      return { label: a.textContent.replace(/\s+/g, ' ').trim().slice(0, 40), w: Math.round(r.width), h: Math.round(r.height), ok: r.width >= tap && r.height >= tap };
    });
  }, TAP);
  if (width === 'phone' && opened) {
    const bad = sizes.filter((s) => !s.ok);
    add(`${role} phone: menu entries are at least ${TAP}x${TAP} px`, bad.length === 0,
      bad.slice(0, 8).map((s) => `"${s.label}" ${s.w}x${s.h}`).join('; '));
  }
  // Screenshot of the whole menu with every group open.
  const shot = path.join(dir, 'menu.png');
  try {
    await page.evaluate(() => {
      const s = document.querySelector('#sidebar');
      // Drawn above the page (WD-008): the unrolled menu is taller than the screen, so page
      // content beside it must never paint over its entries in the capture.
      if (s) Object.assign(s.style, { position: 'absolute', top: '0', left: '0', bottom: 'auto', height: 'auto', maxHeight: 'none', overflow: 'visible', transform: 'none', transition: 'none', zIndex: '1000' });
    });
    await page.locator('#sidebar').screenshot({ path: shot });
    menu.screenshot = path.relative(process.cwd(), shot);
  } catch (e) { menu.screenshot = ''; }
  return menu;
}

async function visit(view, role, width, p, tag = '') {
  const { page, errors } = view;
  errors.length = 0;
  let status = 0;
  let redirects = 0;
  try {
    const resp = await page.goto(base + p, { waitUntil: 'load' });
    status = resp ? resp.status() : 0;
    for (let r = resp && resp.request().redirectedFrom(); r; r = r.redirectedFrom()) redirects += 1;
  } catch (e) {
    if (isDownloadError(e)) {
      // A download, not a page: fetch it the way the browser would and record what came back.
      let type = '';
      try {
        const resp = await page.request.get(base + p);
        status = resp.status();
        type = (resp.headers()['content-type'] || '').split(';')[0];
        await resp.body();
      } catch (err) { type = errName(err); }
      return { key: pattern(p), path: p, final: p, status, redirects: 0, download: { type }, layout: { scroll: 0, overflow: [], small: [], touch: [], round: [], wrapped: [], misaligned: [], underlined: [] }, console: [], screenshot: '' };
    }
    errors.push(errName(e));
  }
  await page.waitForTimeout(50);
  const u = new URL(page.url());
  const final = u.pathname + u.search;
  let info = {};
  let layout = { scroll: 0, overflow: [], small: [], touch: [], round: [], wrapped: [], misaligned: [], underlined: [] };
  try {
    info = await page.evaluate(readPage);
    layout = await page.evaluate(layoutChecks, { phone: width === 'phone', tap: TAP });
    layout.gaps = await page.evaluate(emptyGaps, { min: GAP_MIN });
    layout.tight = await page.evaluate(tightBelow, { min: TIGHT_MIN });
    layout.columns = await page.evaluate(splitColumns);
    if (width === 'desktop') layout.navwrap = await page.evaluate(navWraps);
    layout.rules = await runLayoutRules(page, { phone: width === 'phone', min: CROWDED_MIN });
  } catch (e) { errors.push(errName(e)); }
  const key = pattern(p);
  const file = path.join(shotsDir, role, width, `${slug(key)}${tag}.png`);
  try { await page.screenshot({ path: file, fullPage: true }); } catch (e) { /* page gone: recorded by status */ }
  return {
    key, path: p, final, status, redirects, ...info, layout,
    console: [...errors], screenshot: path.relative(process.cwd(), file),
  };
}


// Homeowner Mode and Board Mode (D116): a role with the switch is recorded in both. The
// crawl above runs in Board Mode (the staff default; a page of the homeowner side flips
// the mode by itself and flips back on the next board page). This pass switches by the
// pill itself and records the Homeowner Mode menu and its pages in <role>-homeowner/,
// then switches back. Roles without the switch (owners, committee members) are skipped,
// and checked to have none.
// The first-time homeowner check (owner, 2026-12-02, plain-language dashboards): on a
// desktop and a phone, each of the owner home's five tasks (core.dashboard_zones.owner_tasks:
// balance, arc, decisions, contact, help) is on the home page, its page opens in at most
// 2 clicks or taps from there, and that page shows an obvious next step: a primary button,
// a submit button or a form field the person can use, in sight without opening anything.
const FIRST_TIME_TASKS = ['balance', 'arc', 'decisions', 'contact', 'help'];
const MAX_TASK_CLICKS = 2;

async function nextStepOnPage(page) {
  return page.evaluate(() => {
    const main = document.querySelector('#main') || document.body;
    const seen = (el) => {
      const r = el.getBoundingClientRect();
      const st = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && !el.closest('details:not([open])');
    };
    const sel = 'a.btn:not(.secondary):not(.link), button.btn:not(.secondary):not(.link), button[type="submit"]:not(.link), '
      + 'form input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]), form textarea, form select';
    // A filter or search box (a GET form) is not a next step.
    const found = [...main.querySelectorAll(sel)].filter(seen)
      .filter((el) => !el.closest('form') || (el.closest('form').getAttribute('method') || 'get').toLowerCase() === 'post' || el.matches('a.btn'));
    return found.slice(0, 3).map((el) => (el.textContent || el.getAttribute('name') || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 40));
  });
}

async function firstTimeOwner(views, role, add) {
  for (const width of Object.keys(WIDTHS)) {
    const { page } = views[width];
    const label = `${role} ${width}: first-time homeowner`;
    await page.goto(base + '/', { waitUntil: 'load' });
    // 0.67.0 (WP-HOME-004): the balance card is the one route to the amount owed, so the
    // "balance" task is the card's own button ("Pay now" or "See my account") or, where online payment is off and
    // the card has none, the first button of "For you to do" (Pay by check), not a fifth button.
    const present = await page.evaluate(() => [...document.querySelectorAll('[data-testid^="owner-task-"]')]
      .map((a) => a.getAttribute('data-testid').replace('owner-task-', ''))
      .concat(document.querySelector('[data-testid="owner-balance"]') ? ['balance'] : []));
    add(`${label}: the home page has the five tasks`, FIRST_TIME_TASKS.every((t) => present.includes(t)),
      `found: ${present.join(', ') || '(none)'}`);
    for (const task of FIRST_TIME_TASKS) {
      await page.goto(base + '/', { waitUntil: 'load' });
      const link = page.locator(task === 'balance' ? '[data-testid="owner-pay-now"], [data-testid="owner-see-account"], #todos a.btn' : `[data-testid="owner-task-${task}"]`).first();
      const there = (await link.count()) > 0 && (await link.isVisible());
      add(`${label} task "${task}" is on the home page`, there, there ? '' : 'no visible button on the home page');
      if (!there) continue;
      let clicks = 0;
      await link.click();
      clicks += 1;
      await page.waitForLoadState('load');
      let steps = await nextStepOnPage(page);
      // One more tap is allowed (2 in all): a page whose form sits behind one disclosure.
      if (!steps.length) {
        const opener = page.locator('#main summary:visible, #main [data-opens]:visible').first();
        if ((await opener.count()) > 0) {
          await opener.click();
          clicks += 1;
          steps = await nextStepOnPage(page);
        }
      }
      const status = await page.evaluate(() => document.title);
      add(`${label} task "${task}" is reached in at most ${MAX_TASK_CLICKS} clicks`, clicks <= MAX_TASK_CLICKS && !/not found|forbidden/i.test(status),
        `${clicks} click(s) to ${new URL(page.url()).pathname} ("${status}")`);
      add(`${label} task "${task}" landing page has an obvious next step`, steps.length > 0,
        steps.length ? `next: ${steps.join(' | ')}` : `nothing to do on ${new URL(page.url()).pathname}`);
    }
  }
}

async function modePass(views, role, add, inv) {
  for (const width of Object.keys(WIDTHS)) {
    const { page } = views[width];
    await page.goto(base + '/', { waitUntil: 'load' });
    const has = await page.locator('[data-mode-switch]').count();
    if (!has) {
      // WP-008 / WD-010: board and staff with a homeowner side have the switch; staff with no
      // home here (the demo's manager, auditor and sysadmin) are always in Board/Staff Mode.
      const noHome = ['manager', 'auditor', 'sysadmin'].includes(role);
      const boardMode = (await page.locator('body[data-ui-mode="board"]').count()) > 0;
      const ok = noHome ? boardMode : !['board', 'officer', 'arc_reviewer'].includes(role);
      add(`${role} ${width}: no mode switch for this role`, ok,
        noHome ? 'staff with no home should be drawn in Board/Staff Mode, with no switch'
          : 'a board or staff role with a home should have the Homeowner/Board switch');
      continue;
    }
    const open = async () => {
      if (width === 'phone' && (await page.locator('.topbar [data-nav-toggle]').count())) {
        await page.locator('.topbar [data-nav-toggle]').click();
        await page.waitForTimeout(300);
      }
    };
    // Owner 2026-11-30: one Board / Owner pill per screen (the sidebar on a desktop, the top
    // bar on a phone; the other copy is hidden), so only the visible segments count.
    const seg = await page.evaluate((tap) => {
      // The slide-out menu's copy is visibility: hidden (and off screen) while the menu is
      // closed; its box still has a size, so the box alone is not "visible" (0.60.0 WALK-12126).
      const shown = (el) => {
        const r = el.getBoundingClientRect();
        if (!(r.width > 0 && r.height > 0) || r.right <= 0 || r.left >= window.innerWidth) return false;
        return el.checkVisibility ? el.checkVisibility({ visibilityProperty: true }) : getComputedStyle(el).visibility !== 'hidden';
      };
      const b = [...document.querySelectorAll('[data-mode-switch] [role=radio]')].filter(shown).map((el) => {
        const r = el.getBoundingClientRect();
        return { label: (el.textContent || '').replace(/\s+/g, ' ').trim(), w: Math.round(r.width), h: Math.round(r.height), checked: el.getAttribute('aria-checked') };
      });
      return b;
    }, TAP);
    add(`${role} ${width}: the mode switch has two visible segments, at least ${TAP} px tall`, seg.length === 2 && seg.every((x) => x.h >= TAP),
      JSON.stringify(seg));
    if (width === 'phone') {
      const bar = await page.evaluate((tap) => {
        const b = document.querySelector('.topbar');
        const box = (el) => { const r = el.getBoundingClientRect(); return { w: Math.round(r.width), h: Math.round(r.height) }; };
        const menuBtn = b.querySelector('[data-nav-toggle]');
        const chip = b.querySelector('[data-testid="mode-chip"]');
        return {
          menuIcon: !!menuBtn && menuBtn.getAttribute('aria-label') === 'Menu' && !menuBtn.textContent.trim() && box(menuBtn).w >= tap && box(menuBtn).h >= tap,
          // Owner, 2026-11-30: the community's short name beside the logo, shown in full.
          nameFits: (() => { const n = b.querySelector('.topbar-name'); return !n || n.scrollWidth <= n.clientWidth + 1; })(),
          noSearchHelp: !b.querySelector('a[href$="/search/"], .topbar-search, .topbar-help'),
          chipOneLine: !chip || (box(chip).h >= tap && box(chip).h < 60),
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      }, TAP);
      add(`${role} phone: top bar is the Menu icon, the logo with the name in full and the chip (no search or Help), one line, no overflow`,
        bar.menuIcon && bar.nameFits && bar.noSearchHelp && bar.chipOneLine && !bar.overflow, JSON.stringify(bar));
    }
    // Switch to Homeowner Mode with the pill.
    await page.locator('[data-mode-switch] .mode-seg-home:visible').click();
    await page.waitForLoadState('load');
    await open();
    const dir = path.join(shotsDir, `${role}-homeowner`, width);
    fs.mkdirSync(dir, { recursive: true });
    const menu = await page.evaluate(readMenu);
    const workTitles = ['Association', 'Board tools', 'Maintenance', 'Finance', 'Admin'];
    const leaked = menu.sections.filter((x) => workTitles.includes(x.title)).map((x) => x.title);
    add(`${role} ${width}: Homeowner Mode shows no board section`, menu.mode === 'home' && leaked.length === 0,
      `mode ${menu.mode}; board sections: ${leaked.join(', ') || 'none'}`);
    await page.screenshot({ path: path.join(dir, 'menu.png'), fullPage: false });
    const homeInv = { menu, pages: [] };
    const hrefs = [...new Set(menu.sections.flatMap((x) => x.items.map((i) => i.href)))].filter((h) => h && h.startsWith('/')).slice(0, 14);
    for (const href of hrefs) {
      const rec = await visit(views[width], `${role}-homeowner`, width, href);
      delete rec.hrefs;
      homeInv.pages.push(rec);
      add(`${role} ${width}: Homeowner Mode ${rec.key} has no sideways scroll`, rec.layout.scroll <= 1, `${rec.layout.scroll}px wider than the screen`, rec.screenshot);
      add(`${role} ${width}: Homeowner Mode ${rec.key} has no console or CSP errors`, rec.console.length === 0, rec.console.join(' | '), rec.screenshot);
    }
    inv[width].homeowner_mode = homeInv;
    // And back to Board Mode through the pill (the staff default).
    await page.goto(base + '/', { waitUntil: 'load' });
    await page.locator('[data-mode-switch] .mode-seg-board:visible').click();
    await page.waitForLoadState('load');
    const back = await page.evaluate(() => document.body.getAttribute('data-ui-mode'));
    add(`${role} ${width}: the pill switches back to Board Mode`, back === 'board', `mode ${back}`);
  }
}

// The checks on one opened page (one width). Shared by the first record of a page type and by
// the further records the sample pass opens in other states (0.110).
function addPageChecks(rec, role, width, key, add) {
  const ev = rec.screenshot;
  add(`${role} ${width}: ${key} has no sideways scroll`, rec.layout.scroll <= 1, `${rec.layout.scroll}px wider than the screen`, ev);
  add(`${role} ${width}: ${key} nothing runs off screen or out of its box`, rec.layout.overflow.length === 0,
    rec.layout.overflow.slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} buttons and boxes do not overlap or touch`, (rec.layout.touch || []).length === 0,
    (rec.layout.touch || []).slice(0, 6).join('; '), ev);
  const list = (k) => (rec.layout[k] || []);
  add(`${role} ${width}: ${key} every circle is round (width equals height)`, list('round').length === 0, list('round').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} status chips stay on one line`, list('wrapped').length === 0, list('wrapped').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} buttons in a row share height and top`, list('misaligned').length === 0, list('misaligned').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} event titles are not underlined at rest`, list('underlined').length === 0, list('underlined').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} has no large empty gap beside a short column`, list('gaps').length === 0, list('gaps').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} buttons keep a gap above the next section`, list('tight').length === 0, list('tight').slice(0, 6).join('; '), ev);
  add(`${role} ${width}: ${key} tables compared side by side line up their columns`, list('columns').length === 0, list('columns').slice(0, 6).join('; '), ev);
  for (const [rule, words] of RULE_CHECKS) {
    const got = (rec.layout.rules && rec.layout.rules[rule]) || [];
    add(`${role} ${width}: ${key} ${words}`, got.length === 0, got.slice(0, 6).join('; '), ev);
  }
  if (width === 'desktop') add(`${role} desktop: ${key} menu items stay on one line`, list('navwrap').length === 0, list('navwrap').slice(0, 6).join('; '), ev);
  if (width === 'phone') {
    add(`${role} phone: ${key} tap targets at least ${TAP}x${TAP} px`, rec.layout.small.length === 0,
      `${rec.layout.small.length} small: ${rec.layout.small.slice(0, 6).join('; ')}`, ev);
  }
  add(`${role} ${width}: ${key} has no console or CSP errors`, rec.console.length === 0, rec.console.join(' | '), ev);
}

// A page outside the scope: its same-site links from the HTML, without opening it in a browser.
async function linksOf(page, href) {
  try {
    const resp = await page.request.get(base + href);
    const type = resp.headers()['content-type'] || '';
    if (!type.startsWith('text/html')) return [];
    const html = await resp.text();
    const found = [];
    for (const m of html.matchAll(/href="(\/[^"#]*)"/g)) found.push(m[1].replace(/&amp;/g, '&'));
    return found;
  } catch (e) {
    return [];
  }
}

async function walkRole(browser, role) {
  progress('start', role);
  const results = [];
  // One result per check name: a page type opened more than once (0.110: up to WALK_SAMPLES
  // records of one type, in different states) fails when any of them fails.
  const byCheck = new Map();
  const add = (check, ok, detail = '', evidence = '') => {
    const had = byCheck.get(check);
    if (!had) {
      const r = { check, status: ok ? 'pass' : 'fail', detail: ok ? detail : detail, evidence };
      byCheck.set(check, r);
      results.push(r);
      return;
    }
    if (ok) return;
    if (had.status === 'pass') Object.assign(had, { status: 'fail', detail, evidence });
    else if (detail && !had.detail.includes(detail)) had.detail = `${had.detail}; ${detail}`.slice(0, 1200);
  };
  const views = {};
  const inv = {};
  for (const width of Object.keys(WIDTHS)) {
    views[width] = await context(browser, role, width);
    inv[width] = { menu: await menuFor(views[width], role, width, add), pages: [], hubs: {} };
  }
  const via = new Map(); // pattern -> how it was reached
  const queue = [];
  const downloads = new Map(); // pattern -> href
  const samples = new Map(); // pattern -> other real addresses of that type (0.110)
  const push = (href, how, from) => {
    if (!href || !href.startsWith('/') || href.startsWith('//')) return;
    const key = pattern(href);
    if (DOWNLOADS.some((d) => d.re.test(href)) && !downloads.has(key)) downloads.set(key, href);
    if (SKIP.some((re) => re.test(href))) return;
    if (via.has(key)) {
      if (key !== href.split('?')[0] && SAMPLES > 1 && inScope(href)) {
        const list = samples.get(key) || samples.set(key, new Set()).get(key);
        if (list.size < 40) list.add(href);
      }
      return;
    }
    via.set(key, { how, from });
    queue.push(href);
  };
  push('/', 'home', '');
  for (const width of Object.keys(WIDTHS)) {
    for (const sec of inv[width].menu.sections) for (const item of sec.items) push(item.href, 'menu', sec.title || '(top)');
    for (const item of inv[width].menu.foot) push(item.href, 'menu', 'footer');
  }
  const pages = {};
  let count = 0;
  const shapes = new Map(); // pattern -> page shapes seen (0.110)
  // The sample pass (0.110, owner 2026-12-14): after every page type has been opened once, up
  // to WALK_SAMPLES - 1 more records of each type, spread over the list (first, last, middle),
  // so a page is also checked in the states the first record was not in (an ARC request
  // waiting on its permit as well as a decided one). A record that shows a shape already seen
  // (the same parts on the page) is not opened on the phone and adds nothing.
  let sampled = SAMPLES <= 1;
  const refill = () => {
    if (sampled) return false;
    sampled = true;
    for (const [key, set] of samples) {
      const list = [...set];
      const pick = [list[list.length - 1], list[Math.floor(list.length / 2)], list[0]].filter(Boolean);
      for (const href of [...new Set(pick)].slice(0, SAMPLES - 1)) queue.push(href);
    }
    return queue.length > 0;
  };
  while ((queue.length || refill()) && count < MAX_PAGES) {
    const p = queue.shift();
    count += 1;
    if (count % PROGRESS_EVERY === 0) progress('page', role, { page: count, pages: count + queue.length });
    const key = pattern(p);
    if (!inScope(p)) {
      // Outside a pull request's scope: read for its links only (D-WALK-NIGHTLY).
      for (const href of await linksOf(views.desktop.page, p)) push(href, 'link', key);
      continue;
    }
    // A second or third record of a type already opened (queued by the sample pass below):
    // opened only when it shows the page in a state not seen yet.
    const sample = pages[key] !== undefined;
    // Desktop and phone side by side (0.110): two browser contexts, one page each.
    const tag = sample ? `--${(shapes.get(key) || new Set()).size + 1}` : '';
    const widths = Object.keys(WIDTHS);
    const recs = await Promise.all(widths.map((width) => visit(views[width], role, width, p, tag)));
    {
      const seen = shapes.get(key) || shapes.set(key, new Set()).get(key);
      const shape = recs[0].shape || '';
      if (sample && seen.has(shape)) continue; // a state already checked
      seen.add(shape);
    }
    for (const [i, width] of widths.entries()) {
      const rec = recs[i];
      if (sample) {
        // Checks only: the inventory keeps the first record of each type.
        addPageChecks(rec, role, width, key, add);
        for (const href of rec.hrefs || []) push(href, 'link', key);
        continue;
      }
      rec.via = via.get(key).how;
      rec.from = via.get(key).from;
      inv[width].pages.push(rec);
      (pages[key] = pages[key] || {})[width] = rec;
      addPageChecks(rec, role, width, key, add);
      if (rec.tiles && rec.tiles.length) {
        inv[width].hubs[key] = { h1: rec.h1, tiles: rec.tiles };
        for (const t of rec.tiles) push(t.href, 'hub', rec.h1 || key);
      }
    }
    if (sample) continue;
    const d = pages[key].desktop;
    // A sensitive server-task page first asks to confirm it's you (a fresh
    // passkey or authenticator check, D136): landing on the re-authentication
    // step is the expected result there, not a dead end (WD-010).
    const expected = REAUTH_EXPECTED.some((re) => re.test(key));
    const landed = REAUTH_LANDING.test(d.final || '') && isReauthLanding(d.final);
    const reauth = expected && landed;
    const redirected = p !== '/' && pattern(d.final) !== key && !reauth;
    const opens = `${role}: ${key} opens a page (HTTP 200, not only a redirect)`;
    if (d.download) {
      add(opens, isDownloadOk(d.status, d.download.type), `download, HTTP ${d.status} ${d.download.type}`, d.screenshot);
    } else if (landed && !expected) {
      // Any page may ask for a fresh check; one off the list is shown to the owner as a warning.
      results.push({ check: opens, status: 'warn', detail: 'asked for a fresh check unexpectedly', evidence: d.screenshot });
    } else if (expected && !landed && d.status === 200) {
      add(opens, false, 'should ask for a fresh check but opened without one', d.screenshot);
    } else {
      add(opens, d.status === 200 && !redirected,
        reauth ? 'asks for a fresh check' : `HTTP ${d.status}${redirected ? ` -> ${pattern(d.final)}` : ''}`, d.screenshot);
    }
    for (const href of d.hrefs || []) push(href, 'link', key);
    for (const href of (pages[key].phone && pages[key].phone.hrefs) || []) push(href, 'link', key);
  }
  if (queue.length && !SCOPE) add(`${role}: walkthrough reached every page type`, false, `stopped at ${MAX_PAGES} pages; ${queue.length} not visited`);
  for (const [key, href] of downloads) {
    if (!inScope(href)) continue;
    const want = DOWNLOADS.find((d) => d.re.test(href));
    let status = 0;
    let type = '';
    try {
      const resp = await views.desktop.page.request.get(base + href, { maxRedirects: 0 });
      status = resp.status();
      type = (resp.headers()['content-type'] || '').split(';')[0];
      await resp.body();
    } catch (e) { type = errName(e); }
    add(`${role}: ${key} downloads a file (HTTP 200, ${want.type})`, status === 200 && type === want.type,
      `HTTP ${status} ${type}`);
  }

  // Menu label = page <h1>; no duplicate labels in the menu.
  for (const width of Object.keys(WIDTHS)) {
    const { menu, hubs } = inv[width];
    const seen = new Map();
    const entries = [];
    for (const sec of menu.sections) for (const item of sec.items) entries.push({ kind: 'menu', label: item.label, href: item.href, where: sec.title || '(top)' });
    for (const [hubKey, hub] of Object.entries(hubs)) for (const t of hub.tiles) entries.push({ kind: 'hub tile', label: t.label, href: t.href, where: hub.h1 || hubKey });
    for (const e of entries) {
      const l = norm(e.label).toLowerCase();
      (seen.get(l) || seen.set(l, []).get(l)).push(`${e.kind} in ${e.where} -> ${e.href}`);
      const rec = pages[pattern(e.href)] && pages[pattern(e.href)][width];
      // The Dashboard's heading is a greeting (core/tests/test_ux_nav.py exempts it too).
      if (!rec || pattern(e.href) === '/') continue;
      // A tile or entry that only filters a page (Surveys: /voting/manage/?type=surveys) is
      // compared with the heading of that filtered address, which the crawl (one record per
      // page type) does not keep (0.60.0 walkthrough WALK-11581 and siblings).
      let h1 = rec.h1;
      const q = (e.href.split('?')[1] || '').replace(/(^|&)mine=1(?=&|$)/, '').replace(/^&/, '');
      if (q) {
        try {
          const { page } = views[width];
          await page.goto(base + e.href, { waitUntil: 'load' });
          h1 = await page.evaluate(() => {
            const main = document.querySelector('#main') || document.body;
            const el = main.querySelector('h1');
            if (!el) return '';
            const c = el.cloneNode(true);
            c.querySelectorAll('.badge-count, .sr-only, svg').forEach((n) => n.remove());
            return c.textContent.replace(/\s+/g, ' ').trim();
          });
        } catch (err) { h1 = rec.h1; }
      }
      const ok = norm(h1).toLowerCase() === norm(e.label).toLowerCase();
      add(`${role} ${width}: ${e.kind} "${e.label}" (${pattern(e.href)}) matches its page heading`, ok,
        ok ? '' : `${e.kind} "${e.label}" (${e.where}) opens a page titled "${h1 || '(no h1)'}"`, rec.screenshot);
    }
    // A duplicate is one label used for two different destinations, or one label twice in
    // the sidebar itself. An overview's tile for a page the sidebar also lists (same label,
    // same address) is the owner's design (D145: an overview lists every page of its
    // section), not a duplicate (0.55.0 walkthrough WALK-4049 and siblings).
    const dests = (v) => new Set(v.map((x) => x.split(' -> ').pop()));
    const dups = [...seen.entries()].filter(([, v]) => {
      const menuTimes = v.filter((x) => x.startsWith('menu ')).length;
      return menuTimes > 1 || dests(v).size > 1;
    });
    add(`${role} ${width}: no duplicate labels in the menu`, dups.length === 0,
      dups.map(([k, v]) => `"${k}": ${v.join(', ')}`).join('; '), menu.screenshot);
    inv[width].menu.item_count = menu.sections.reduce((n, s) => n + s.items.length, 0);
    inv[width].menu.tile_count = Object.values(hubs).reduce((n, h) => n + h.tiles.length, 0);
    for (const rec of inv[width].pages) delete rec.hrefs;
  }
  if (HOME_IN_SCOPE) {
    try { await modePass(views, role, add, inv); } catch (e) { add(`${role}: the mode pass ran`, false, errName(e)); }
  }
  if (role === 'owner' && HOME_IN_SCOPE) {
    try { await firstTimeOwner(views, role, add); } catch (e) { add(`${role}: the first-time homeowner pass ran`, false, errName(e)); }
  }
  for (const v of Object.values(views)) await v.ctx.close();
  progress('done', role, { page: count, pages: count });
  console.log(`${role}: ${count} page types, ${results.filter((r) => r.status === 'fail').length} failing checks`);
  return { role, inv, results };
}

(async () => {
  const started = Date.now();
  const browser = await chromium.launch({ args: ['--no-proxy-server'] });
  const done = {};
  const todo = [...roles];
  async function worker() {
    while (todo.length) {
      const role = todo.shift();
      try {
        done[role] = await walkRole(browser, role);
      } catch (e) {
        done[role] = { role, inv: {}, results: [{ check: `${role}: walkthrough ran`, status: 'fail', detail: errName(e), evidence: '' }] };
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, roles.length) }, worker));
  // The board's effort pass (D133, regression/effort.js) changes demo data, so
  // it runs after the crawl, on its own contexts.
  let effort = null;
  // The board effort pass is part of the whole walk only (not a WALK_ROLES subset).
  if (process.env.WALK_EFFORT_SPEC && !ONLY.length && !SCOPE) {
    try {
      const secrets = process.env.WALK_EFFORT_SECRETS ? JSON.parse(fs.readFileSync(process.env.WALK_EFFORT_SECRETS, 'utf8')) : {};
      effort = await require('./effort.js').run({
        browser, base, sessions, secrets, totpCmd: process.env.WALK_TOTP_CMD || '',
        spec: JSON.parse(fs.readFileSync(process.env.WALK_EFFORT_SPEC, 'utf8')),
      });
    } catch (e) {
      effort = { rows: [], results: [{ check: 'board effort: the pass ran', status: 'fail', detail: errName(e), evidence: '' }] };
    }
  }
  await browser.close();
  // Results in a fixed role order so new IDs are numbered the same way every time.
  const results = roles.flatMap((r) => done[r].results).concat(effort ? effort.results : []);
  const inventory = {
    generated: new Date().toISOString(),
    seconds: Math.round((Date.now() - started) / 1000),
    widths: Object.fromEntries(Object.entries(WIDTHS).map(([k, v]) => [k, v.viewport])),
    tap_target_px: TAP,
    roles: Object.fromEntries(roles.map((r) => [r, done[r].inv])),
    effort: effort ? effort.rows : [],
  };
  fs.writeFileSync(inventoryFile, JSON.stringify(inventory, null, 1));
  fs.writeFileSync(checksFile, JSON.stringify(results, null, 1));
  console.log(`${results.length} checks, ${results.filter((r) => r.status === 'fail').length} failing, ${inventory.seconds}s`);
})();
