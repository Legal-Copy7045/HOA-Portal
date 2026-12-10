// Vendor onboarding with an approved activation (D79, D201): the manager invites a vendor, the
// worker emails the vendor its link, the vendor (signed out, on a phone) fills in the public
// form, uploads its W-9 and submits; the link then no longer works. The manager reviews but
// cannot approve; two board members approve (the second activates the vendor). An owner never
// reaches the onboarding pages.
const { execFileSync } = require('child_process');
const { fail } = require('./lib.js');

// The worker's step (scene_vendor_onboarding.py): run the named jobs, return the emails sent.
function worker(facts, tasks) {
  const out = execFileSync(facts.python, ['-m', 'regression.flows.scene_vendor_onboarding', 'worker', tasks.join(',')], {
    cwd: facts.root, env: { ...process.env, ...facts.env }, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'],
  });
  return JSON.parse(out.trim().split('\n').pop());
}

module.exports = {
  key: 'vendor_onboarding',
  title: 'Vendor onboarding with an approved activation',
  order: 110,
  people: ['manager', 'vendor', 'president', 'treasurer', 'owner'],
  async run(t, facts) {
    const stamp = Date.now().toString(36);
    const name = `Creekside Supply Co. (walk ${stamp})`;
    const email = `vendor-walk-${stamp}@example.com`;
    let review = '';
    let link = '';

    await t.step('manager', 'invites the vendor (Send the link)', async () => {
      const m = await t.as('manager');
      await m.go('/finance/vendors/onboarding/');
      await m.see('Invite a vendor');
      await m.submit({ name, email, services: 'Mulch and paving stone (walk)', vendor_type: 'supplier' },
        { button: 'Send the link', expectPath: /^\/finance\/vendors\/onboarding\/\d+\/$/ });
      review = m.path;
      await m.see(name);
      await m.see(`Onboarding link sent to ${email}`, { within: 'body' });
      // Nothing to approve yet.
      await m.notSee(/^Approve$/);
    });

    await t.step('owner', 'cannot open vendor onboarding', async () => {
      const o = await t.as('owner');
      await o.refused('/finance/vendors/onboarding/');
      await o.refused(review);
    });

    await t.step('worker', 'emails the vendor its link', async () => {
      const sent = worker(facts, ['send_vendor_onboarding_link']);
      const mine = sent.find((s) => s.to.includes(email));
      if (!mine) fail(`no onboarding email to the vendor (${sent.length} sent)`);
      const found = mine.links.find((l) => /\/vendor-form\/start\//.test(l));
      if (!found) fail('the onboarding email has no form link');
      link = new URL(found).pathname;
    });

    await t.step('vendor', 'opens the link and fills in the form', async () => {
      const v = await t.stranger('vendor');
      await v.go(link);
      if (/\/vendor-form\/start\//.test(v.path)) fail('the token stays in the address bar');
      await v.see('W-9');
      await v.submit({
        legal_name: name,
        entity_type: 'c_corp',
        contact_name: 'Jordan Creek (walk)',
        contact_email: email,
        remit_address: '100 Quarry Road\nSpringfield, PA 19064',
        services: 'Mulch and paving stone (walk)',
        w9_revision_confirmed: true,
        tin_type: 'ein',
        tin_last4: '4321',
        conflict: 'no',
        terms_accepted: true,
      }, { form: 'main form:has([name=legal_name])' });
      await v.see('Saved', { within: 'body' });
    });

    await t.step('vendor', 'uploads the W-9 and submits', async () => {
      const v = t.persons.get('vendor');
      await v.submit({ kind: 'w9', file: { file: facts.w9 } }, { form: 'main form:has(input[type=file])' });
      await v.see('File received', { within: 'body' });
      await v.submit({}, { form: 'main form[action$="/vendor-form/submit/"]' });
      if (!v.path.startsWith('/vendor-form/done/')) fail(`after submitting the vendor is on ${v.path}`);
    });

    await t.step('vendor', 'finds the link used up', async () => {
      const v = t.persons.get('vendor');
      await v.go(link, { status: 404 });
      await v.notSee('W-9');
    });

    await t.step('manager', 'reviews the submission but cannot approve', async () => {
      const m = t.persons.get('manager');
      await m.go(review);
      await m.see(name);
      // The W-9's number (its last four) is for the board only.
      await m.notSee('4321');
      const approve = m.page.locator('main form[action$="/do/approve/"]');
      if (await approve.count()) fail('the manager is offered Approve');
    });

    await t.step('president', 'approves first: the vendor stays inactive', async () => {
      const p = await t.as('president');
      await p.go(review);
      await p.see('4321');
      await p.submit({}, { form: 'main form[action$="/do/approve/"]' });
      await p.see('a second board member must approve too', { within: 'body' });
      await p.go(review);
      if (await p.page.locator('main form[action$="/do/approve/"] button').count()
        && !(await p.page.locator('main form[action$="/do/approve/"] button[disabled]').count())) {
        // A second press by the same person must not activate the vendor.
        await p.submit({}, { form: 'main form[action$="/do/approve/"]' });
        await p.notSee('the vendor is now active', { within: 'body' });
      }
    });

    await t.step('treasurer', 'approves second: the vendor is active', async () => {
      const tr = await t.as('treasurer');
      await tr.go(review);
      await tr.submit({}, { form: 'main form[action$="/do/approve/"]' });
      await tr.see('the vendor is now active', { within: 'body' });
    });

    await t.step('manager', 'sees the vendor active and the onboarding closed', async () => {
      const m = t.persons.get('manager');
      await m.go('/finance/vendors/onboarding/');
      await m.see(name);
      await m.go(review);
      await m.see('Approved');
      const v = t.persons.get('vendor');
      await v.go(link, { status: 404 });
    });
  },
};
