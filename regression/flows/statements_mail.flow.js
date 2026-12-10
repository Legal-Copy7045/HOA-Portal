// Statements by mail in test mode (D201): an owner chooses mail on My profile; the manager
// prepares the month's paper statements on Paper mail (the owner's home is in the batch); a
// board member sends the batch through the print-and-mail service, PostGrid in test mode; the
// worker sends it (PostGrid faked: nothing leaves the machine); the board sees every letter
// accepted and nothing mailed; the owner opens their own statement and another owner cannot.
const { execFileSync } = require('child_process');
const { fail } = require('./lib.js');

function workerSend(facts, mailing) {
  const out = execFileSync(facts.python, ['-m', 'regression.flows.scene_statements_mail', 'send', String(mailing)], {
    cwd: facts.root, env: { ...process.env, ...facts.env }, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'],
  });
  return JSON.parse(out.trim().split('\n').pop());
}

module.exports = {
  key: 'statements_mail',
  title: 'Statements by mail in test mode',
  order: 90,
  people: ['owner', 'manager', 'treasurer', 'owner4'],
  async run(t, facts) {
    let mailing = 0;
    let detail = '';
    const address = facts.address;
    let statement = '';

    await t.step('owner', 'chooses mail for notices, statements and letters', async () => {
      const o = await t.as('owner');
      await o.go('/my-account/');
      statement = await o.page.locator('main form[action$="/statement.pdf"]').first().getAttribute('action');
      if (!statement) fail('no statement download on My account');
      await o.go('/account/profile/');
      await o.submit({ choice: 'post' }, { button: 'Save my choice' });
      await o.see('By mail');
    });

    await t.step('manager', 'prepares the paper statements', async () => {
      const m = await t.as('manager');
      await m.go('/paper-mail/');
      await m.see('Paper statements');
      if (!(await m.page.getByRole('button', { name: /Prepare the statements for/ }).count())) {
        // This month's batch was prepared before (an earlier run): set it aside as not sent.
        await m.click('print them and mark them mailed');
        await m.page.locator('#print-yourself > summary').click();
        await m.submit({}, { button: 'Not sending this' });
        await m.go('/paper-mail/');
      }
      await m.submit({}, { button: /Prepare the statements for/, expectPath: /^\/paper-mail\/\d+\/$/ });
      mailing = m.idFrom('/paper-mail/');
      detail = m.path;
      await m.see('Paper statements prepared', { within: 'body' });
      await m.see('Test mode: nothing is mailed');
      const homes = await m.page.locator('main').textContent();
      if (address && !homes.includes(address)) fail(`the owner's home (${address}) is not in the batch`);
    });

    await t.step('owner4', 'cannot open the paper mail batch', async () => {
      const o = await t.as('owner4');
      await o.refused(detail);
    });

    await t.step('treasurer', 'sends the batch through PostGrid (test mode)', async () => {
      const tr = await t.as('treasurer');
      await tr.go(detail);
      await tr.see('Test mode: nothing is mailed');
      await tr.submit({ category: '5500 Management' }, { button: 'Send through PostGrid' });
      await tr.see('Waiting for the background worker');
    });

    await t.step('worker', 'sends the letters (PostGrid faked, test mode)', async () => {
      const r = workerSend(facts, mailing);
      if (r.state !== 'finished') fail(`the worker's send ended "${r.state}"`);
      if (!r.letters) fail('no letter reached the (fake) service');
      t.letters = r.letters;
    });

    await t.step('treasurer', 'sees every letter accepted and nothing mailed', async () => {
      const tr = t.persons.get('treasurer');
      await tr.go(detail);
      await tr.see(`accepted ${t.letters} piece(s)`);
      await tr.see(/test mode|not sent/i);
      if (await tr.page.locator('main form[action$="/send/"]').count()) fail('Send through PostGrid is offered again');
    });

    await t.step('owner', 'opens their own statement', async () => {
      const o = t.persons.get('owner');
      const r = await o.page.request.get(t.base + statement);
      if (r.status() !== 200 || !/pdf/.test(r.headers()['content-type'] || '')) fail(`own statement: HTTP ${r.status()}`);
    });

    await t.step('owner4', "cannot open the other owner's statement", async () => {
      const o = t.persons.get('owner4');
      const r = await o.page.request.get(t.base + statement);
      if (r.status() !== 404 && r.status() !== 403) fail(`another owner's statement answered HTTP ${r.status()}`);
    });

    await t.step('owner', 'goes back to email', async () => {
      const o = t.persons.get('owner');
      await o.go('/account/profile/');
      await o.submit({ choice: 'email' }, { button: 'Save my choice' });
      await o.see('By email');
    });
  },
};
