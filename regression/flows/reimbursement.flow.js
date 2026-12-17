// A reimbursement claim through to a check (D77, D201): a board member files a claim with its
// receipt; at $500 or more two other board members approve (never the claimant); the treasurer
// records the check on the Checks page; the claimant sees the claim paid. An owner never
// reaches the claim.
const { fail } = require('./lib.js');

// Today in the community's time zone: after 7 PM Eastern, today in UTC is already tomorrow
// there, and a date in the future is refused.
const today = () => new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' });

module.exports = {
  key: 'reimbursement',
  title: 'Reimbursement claim through to a check',
  order: 100,
  people: ['director', 'owner', 'president', 'vice_president', 'treasurer'],
  async run(t, facts) {
    const stamp = Date.now().toString(36);
    const payee = `Hillside Hardware (walk ${stamp})`;
    let claim = '';
    let id = 0;

    await t.step('director', 'claims an expense with its receipt', async () => {
      const d = await t.as('director');
      await d.go('/reimbursements/new/');
      await d.submit({
        amount_cents: '612.40',
        spent_on: today(),
        payee,
        category: '5100 Pond and stormwater',
        description: 'Replacement aerator pump for the pond (walk).',
        receipts: { file: facts.receipt },
      }, { button: 'Submit claim', expectPath: /^\/reimbursements\/\d+\/$/ });
      claim = d.path;
      id = d.idFrom('/reimbursements/');
      await d.see(payee);
      await d.see('$612.40');
      await d.see('Waiting for approval');
      if (await d.page.locator('main form[action$="/do/approve/"]').count()) fail('the claimant is offered Approve on their own claim');
    });

    await t.step('owner', 'cannot open the claim or the list', async () => {
      const o = await t.as('owner');
      await o.refused(claim);
      await o.go('/', {});
      await o.notSee(payee);
    });

    await t.step('president', 'approves first: one more approval is needed', async () => {
      const p = await t.as('president');
      await p.go(claim);
      await p.submit({}, { form: 'main form[action$="/do/approve/"]' });
      await p.see('Approval recorded', { within: 'body' });
      await p.see('Waiting for approval');
      if (await p.page.locator('main form[action$="/do/approve/"]').count()) fail('the president is offered Approve a second time');
    });

    await t.step('vice_president', 'approves second: approved, to be paid', async () => {
      const v = await t.as('vice_president');
      await v.go(claim);
      await v.submit({}, { form: 'main form[action$="/do/approve/"]' });
      await v.see('Approved, to be paid');
    });

    await t.step('treasurer', 'records the check on the Checks page', async () => {
      const tr = await t.as('treasurer');
      await tr.go('/finance/checks/');
      const row = tr.page.locator('main tr').filter({ hasText: `Reimbursement claim #${id}` });
      if (!(await row.count())) fail(`the claim is not on the Checks page to pay`);
      const invoice = await row.first().locator('input[name=invoice]').getAttribute('value');
      const form = 'main form:has(input[name=first_number])';
      const first = tr.page.locator(`${form} input[name=first_number]`);
      const number = (await first.inputValue()) || String(7000 + Math.floor(Math.random() * 2000));
      await tr.submit({ invoice: [invoice], issued_on: today(), first_number: number },
        { form, button: 'Record as issued' });
      await tr.see('check(s) recorded', { within: 'body' });
      await tr.see(`#${number}`);
    });

    await t.step('director', 'sees the claim paid by check', async () => {
      const d = t.persons.get('director');
      await d.go(claim);
      await d.see('Paid');
      await d.see('Paid so far $612.40');
      await d.notSee('Waiting for approval');
      // Two board members approved it: the Approved stage is done, never "not needed".
      await d.notSee('Skipped: not needed');
    });
  },
};
