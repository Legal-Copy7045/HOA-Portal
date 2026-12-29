// Board effort pass (D133): a normal month of board tasks, done by clicking from
// the dashboard like a person, with clicks, page loads and seconds counted per
// task and width, and compared with regression/effort.yaml's targets.
//   required from walkthrough.js after the crawl (it changes demo data: approves,
//   decides and sends), so the crawl's pages never move under it.
// Counting: a click or tap is one (a click into a field to type is one; choosing
// from a list is one); a page load is a full document load (a click that only
// opens a menu or a section, or an in-page change, is not); seconds run from
// the loaded dashboard to the task's confirmation.
const fs = require('fs');
const { execFileSync } = require('child_process');

const WIDTHS = {
  desktop: { viewport: { width: 1280, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1 },
};

function tracker(page, phone) {
  const t = { clicks: 0, loads: 0, notes: [] };
  // The "Are you sure?" ask (data-confirm): the person presses OK, one more click.
  t.answer = async () => {
    const box = page.locator('dialog.ask[open]');
    if (!(await box.count().catch(() => 0))) return;
    const word = box.getByTestId('ask-word');
    if (await word.count()) await word.fill('SEND');
    t.clicks += 1;
    await box.getByTestId('ask-yes').click();
  };
  // A page load is a navigation that returned a document (redirects count once).
  page.on('response', (r) => {
    const q = r.request();
    if (q.resourceType() === 'document' && q.frame() === page.mainFrame() && (r.status() < 300 || r.status() >= 400)) t.loads += 1;
  });
  // A click that leads somewhere: wait for the page's answer (a full document, or the
  // fragment an in-page navigation fetched) and let it settle; a boosted link or form
  // is a click but not a full page load.
  t.click = async (locator, nav = true) => {
    t.clicks += 1;
    try {
      if (nav) {
        const answered = page.waitForResponse((r) => {
          const kind = r.request().resourceType();
          return (kind === 'document' || kind === 'xhr' || kind === 'fetch') && (r.status() < 300 || r.status() >= 400)
            && r.request().method() !== 'OPTIONS';
        }, { timeout: 10000 });
        answered.catch(() => {});
        await locator.click();
        await t.answer(); // the question box, one more click
        await answered;
        await page.waitForLoadState('domcontentloaded');
        await page.waitForTimeout(60);
      } else {
        await locator.click();
      }
      if (process.env.EFFORT_TRACE) console.log(`  click ${t.clicks}: ${String(locator).slice(0, 70)} -> ${page.url().replace(/^https?:\/\/[^/]+/, '')} loads=${t.loads}`);
    } catch (e) {
      throw new Error(`click ${t.clicks} (${String(locator).slice(0, 90)}): ${String(e).split('\n')[0].slice(0, 100)}`);
    }
  };
  t.type = async (locator, text) => { t.clicks += 1; await locator.fill(text); };
  // Open the menu on a phone and the section on any width, then follow the entry.
  t.menu = async (href) => {
    const link = page.locator(`#sidebar a[href="${href}"]`).first();
    if (phone && !(await link.isVisible())) await t.click(page.locator('.topbar [data-nav-toggle]'), false);
    // Menu groups start open (0.88.0): only a folded group needs its heading pressed.
    if (!(await link.isVisible())) {
      const heading = link.locator('xpath=ancestor::details[1]/summary');
      if ((await heading.count()) && (await heading.isVisible())) await t.click(heading, false);
    }
    await t.click(link);
  };
  // A card inside a folded group (the finance cards on a phone): open the group first,
  // as a person would, then follow the link.
  t.reveal = async (locator) => {
    if (await locator.isVisible()) return;
    const heading = locator.locator('xpath=ancestor::details[1]/summary');
    if ((await heading.count()) && (await heading.isVisible())) await t.click(heading, false);
  };
  return t;
}

// textContent, not innerText: a confirmation inside a folded section still counts as shown.
const text = async (page) => (await page.locator('main').first().textContent()).replace(/\s+/g, ' ');
// The confirmation the person reads: wait (up to 5 s) for the page to show it.
async function shows(page, re, otherwise) {
  for (let i = 0; i < 50; i += 1) {
    if (re.test(await text(page))) return '';
    await page.waitForTimeout(100);
  }
  return otherwise;
}

// A task that cannot be done twice on the demo data (one request is decidable): not a failure.
const SKIP = 'skip: ';

const TASKS = {
  async approve_invoice(t, page, ctx) {
    await t.menu('/finance/invoices/');
    await t.click(page.locator('a[href^="?state=pending_approval"]').first());
    // The first invoice this board member can approve: one they have not approved yet
    // (the desktop pass approves one before the phone pass), not one they entered, and
    // with a scanned file (0.60.0 walkthrough WALK-10511: the first row of the demo's
    // list had no Approve for the persona). A person reads that on the invoice; the pass
    // looks it up without counting, as decide_arc reads the status from the list.
    const hrefs = await page.locator('main a.row-main[href^="/finance/invoices/"]').evaluateAll(
      (as) => as.map((a) => a.getAttribute('href')).filter((h) => /^\/finance\/invoices\/\d+\/$/.test(h)));
    let href = '';
    for (const h of hrefs) {
      const body = await (await page.request.get(new URL(h, page.url()).href)).text();
      if (body.includes(`action="${h}do/approve/"`)) { href = h; break; }
    }
    if (!href) return SKIP + 'no invoice waiting for this board member\'s approval is left in the demo data';
    await t.click(page.locator(`main a[href="${href}"]`).first());
    await t.click(page.getByRole('button', { name: /^Approve( \$[\d,.]+| for the board)?$/ }));
    return shows(page, /Approved|approvals? recorded|1 of \d+ approval|Your approval/i, 'no approval shown');
  },
  async decide_arc(t, page, ctx) {
    await t.menu('/arc/');
    // The first request that is in review (the status is in its row).
    const href = await page.locator('main a[href^="/arc/"]').evaluateAll((as) => {
      const hit = as.find((a) => /^\/arc\/\d+\/$/.test(a.getAttribute('href')) && /In review/.test((a.closest('tr') || {}).innerText || ''));
      return hit ? hit.getAttribute('href') : '';
    });
    if (!href) return SKIP + 'no request in review is left for the committee member in the demo data';
    await t.click(page.locator(`main a[href="${href}"]`).first());
    if (!(await page.locator('details.panel > summary', { hasText: 'Record the decision' }).count())) {
      return SKIP + 'the one request left is the reviewer\'s own neighbor (recused)';
    }
    await t.click(page.locator('details.panel > summary', { hasText: 'Record the decision' }), false);
    const select = page.locator('form[action$="/decide/decision/"] select[name=outcome]');
    const first = await select.locator('option').evaluateAll((o) => o.map((x) => x.value).filter(Boolean)[0]);
    t.clicks += 1; // choosing the outcome
    await select.selectOption(first);
    await t.click(page.getByRole('button', { name: 'Record decision' }));
    return shows(page, /Decided|Approved|Denied|decision recorded/i, 'no decision shown');
  },
  async batch_decisions(t, page, ctx) {
    // The dashboard's own link to the page (WP-013, WD-001), not the old
    // /board/agenda/decisions/ address, which only redirects.
    await t.click(page.locator('main a[href="/board/decisions/"]:visible').first());
    // One card per decision with Skip, Approve and Decline (0.8x page): approve two invoices
    // (a sign-in reset or a sysadmin nomination is decided one at a time or needs a fresh check).
    const approve = (row) => row.locator('label.choice', { hasText: /^\s*Approve\s*$/ });
    const rows = page.locator('section.decision-row', { hasText: 'Invoice' }).filter({ has: page.locator('label.choice', { hasText: /^\s*Approve\s*$/ }) });
    const n = Math.min(2, await rows.count());
    if (!n) return SKIP + 'no invoice is waiting for this board member in the demo data';
    for (let i = 0; i < n; i += 1) await t.click(approve(rows.nth(i)), false);
    await t.click(page.getByRole('button', { name: 'Check my decisions' }));
    // The review's one button (0.60.0 UI): "Record my decisions" when nothing chosen needs
    // a fresh check (or it is still fresh), else "Confirm with your ... and record", which
    // asks for the code and then records the kept submission by itself (D168,
    // core/fresh_resume.py): no second Record press (0.60.0 walkthrough WALK-10515/10516).
    const record = page.locator('#review form button[type=submit]').first();
    const words = (await record.innerText()).replace(/\s+/g, ' ');
    await t.click(record);
    if (/Confirm with your/.test(words)) {
      await t.type(page.locator('input[name=code]'), ctx.code());
      await t.click(page.locator('form[action*=reauthenticate] button[type=submit]'));
      const again = page.getByRole('button', { name: /Record my decisions/ });
      if (await again.count()) await t.click(again.first());
    }
    return shows(page, /recorded|Approved/i, 'no confirmation shown');
  },
  async close_month(t, page) {
    await t.menu('/finance/overview/');
    await t.reveal(page.locator('main a[href="/finance/close/"]').first());
    await t.click(page.locator('main a[href="/finance/close/"]').first());
    await t.click(page.getByRole('button', { name: 'Check now' }));
    return shows(page, /Month and year close/, 'the close page did not come back');
  },
  async send_budget(t, page) {
    await t.menu('/finance/overview/');
    await t.reveal(page.locator('main a[href="/finance/budgets/"]').first());
    await t.click(page.locator('main a[href="/finance/budgets/"]').first());
    const before = await page.getByRole('button', { name: 'Send for board approval' }).count();
    if (!before) return 'no draft budget to send';
    await t.click(page.getByRole('button', { name: 'Send for board approval' }).first());
    for (let i = 0; i < 50 && (await page.getByRole('button', { name: 'Send for board approval' }).count()) >= before; i += 1) {
      await page.waitForTimeout(100);
    }
    return (await page.getByRole('button', { name: 'Send for board approval' }).count()) < before ? '' : 'the budget was not sent';
  },
  async reply_request(t, page) {
    // Owners' questions come to the one Inbox (/requests/ only redirects there).
    await t.menu('/board/inbox/');
    // A request that is not the persona's own (a board member cannot answer their own matter).
    await t.click(page.locator('main a', { hasText: 'Loose paver' }).first());
    await t.type(page.locator('form[action$="/post/"] textarea[name=body]').first(), 'Thank you, the board will look at this on Saturday.');
    await t.click(page.locator('form[action$="/post/"] button[type=submit]').first());
    return shows(page, /board will look at this on Saturday/, 'the reply is not shown');
  },
};

async function one(browser, opts, task, width, round) {
  const { base, sessions, spec } = opts;
  const role = task.as || spec.persona || 'board';
  const phone = width === 'phone';
  const ctx = await browser.newContext(WIDTHS[width]);
  // A session of its own for each width, so a fresh confirmation on one is not
  // there for the next (regression/page_setup.py walk-sessions).
  const own = (opts.secrets && opts.secrets.sessions && opts.secrets.sessions[width]) || {};
  await ctx.addCookies([{ name: 'sessionid', value: own[role] || sessions[role], url: base }]);
  ctx.setDefaultTimeout(10000);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 120)));
  // Board Mode is where a board member works (D116): a page of that side puts the
  // session there, whatever mode the crawl left it in, before the clock starts.
  await page.goto(base + (role === 'board' ? '/finance/overview/' : '/arc/'), { waitUntil: 'load' });
  await page.goto(base + '/', { waitUntil: 'load' });
  const t = tracker(page, phone);
  const code = () => {
    const secret = (opts.secrets || {})[role] || '';
    if (!secret || !opts.totpCmd) throw new Error('no authenticator secret for the persona');
    // No shell (Aikido 0.117): the command's words and the secret go as arguments.
    const [cmd, ...args] = opts.totpCmd.trim().split(/\s+/);
    return execFileSync(cmd, [...args, secret]).toString().trim().split('\n').pop();
  };
  const started = Date.now();
  let problem = '';
  try {
    problem = await TASKS[task.id](t, page, { code, round });
    if (problem && process.env.EFFORT_TRACE) console.log('  buttons:', await page.locator('main button').allInnerTexts());
  } catch (e) {
    problem = String(e).split('\n')[0].slice(0, 200);
  }
  const seconds = Math.round(((Date.now() - started) / 1000) * 10) / 10;
  await ctx.close();
  const target = task[width];
  const measured = { clicks: t.clicks, loads: t.loads, seconds };
  const skipped = problem.startsWith(SKIP);
  const ratios = Object.keys(target).map((k) => measured[k] / target[k]);
  return { id: task.id, title: task.title, as: role, width, measured, target, worst: Math.max(...ratios), completed: !problem, skipped, problem: skipped ? problem.slice(SKIP.length) : problem, from: task.from || '' };
}

async function run(opts) {
  const spec = opts.spec;
  const limit = spec.over_limit || 1.5;
  const rows = [];
  const results = [];
  for (const [round, width] of Object.keys(WIDTHS).entries()) {
    for (const task of spec.tasks) {
      const row = await one(opts.browser, opts, task, width, round);
      rows.push(row);
      const m = row.measured;
      const over = row.worst > 1;
      const fail = (!row.completed && !row.skipped) || (row.completed && row.worst > limit);
      const bits = `${m.clicks} clicks (target ${row.target.clicks}), ${m.loads} page loads (${row.target.loads}), ${m.seconds} s (${row.target.seconds})`;
      results.push({
        check: `board effort: ${task.title} (${width}) is done within its target`,
        status: row.skipped ? 'skip' : fail ? 'fail' : 'pass',
        detail: row.skipped ? `not measured: ${row.problem}` : row.completed ? `${bits}${over ? '; over target (informational, a failure only past ' + Math.round((limit - 1) * 100) + '%)' : ''}` : `the task could not be finished: ${row.problem}; ${bits}`,
        evidence: '',
      });
      console.log(`effort ${width} ${task.id}: ${bits}${row.completed ? '' : ' NOT DONE: ' + row.problem}`);
    }
  }
  return { rows, results };
}

module.exports = { run, WIDTHS };
