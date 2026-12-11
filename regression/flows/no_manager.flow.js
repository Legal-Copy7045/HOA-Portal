// When no manager serves (0.88.0; walked from 0.98.0): a board member ends every manager's
// role; an owner asks for a record on a phone; every board member now has it to do, and the
// secretary acknowledges and fulfils it, as the manager would. The roles are granted back at
// the end (always, even when a step fails) so the dark-mode pass after the flows is unchanged.
// Runs last: while it runs nobody serves as manager.
const { fail } = require('./lib.js');

module.exports = {
  key: 'no_manager',
  title: 'No manager serving: the board does the manager\'s part of a records request',
  order: 900,
  people: ['president', 'owner2', 'secretary', 'manager'],
  async run(t, facts) {
    const ended = [];
    let url;
    try {
      await t.step('president', 'ends every manager\'s role on their person page', async () => {
        const pres = await t.as('president');
        for (const id of facts.managers) {
          const person = `/board/people/${id}/`;
          await pres.go(person);
          // The row of the manager role, with its End menu.
          const row = pres.page.locator('main li', { hasText: /manager/i }).filter({ has: pres.page.locator('form[action$="/end/"]') }).first();
          if (!(await row.count())) fail(`no End button for the manager role on ${person}`);
          await row.locator('details.row-menu').evaluate((el) => { el.open = true; });
          await pres.submit({ end_date: facts.today }, { form: row.locator('form[action$="/end/"]'), button: /^End/ });
          ended.push(id);
          await pres.see('Role ended');
        }
      });
      await t.step('manager', 'the former manager no longer reaches the board\'s task list', async () => {
        const mgr = await t.as('manager');
        await mgr.refused('/board/tasks/');
      });
      await t.step('owner2', 'asks for a record on a phone', async () => {
        const owner = await t.as('owner2', { width: 'phone' });
        await owner.go('/records-requests/');
        await owner.page.locator('main summary', { hasText: 'Make a request' }).click();
        await owner.submit({ description: facts.description }, { button: 'Submit request', expectPath: /^\/records-requests\/\d+\/$/ });
        url = `/records-requests/${owner.idFrom('/records-requests/')}/`;
      });
      await t.step('secretary', 'has it on My items and acknowledges it, as the manager would', async () => {
        const sec = await t.as('secretary');
        await sec.go('/my-items/');
        await sec.see(/records request/i);
        await sec.go(url);
        await sec.see(facts.description);
        await sec.submit({}, { button: /^Acknowledge$/ });
        await sec.see(/in progress/i);
      });
      await t.step('secretary', 'marks it fulfilled', async () => {
        const sec = t.persons.get('secretary');
        await sec.go(url);
        // Nothing shared: "Mark fulfilled…" opens a note saying how the records were provided.
        await sec.page.locator('main details[data-testid=wf-step-fulfil] > summary').click();
        await sec.submit({ note: 'Inspected at the community room (walk).' }, { form: 'main details[data-testid=wf-step-fulfil] form', button: /^Mark fulfilled$/ });
        await sec.see('Mark fulfilled: done');
      });
    } finally {
      if (ended.length) {
        await t.step('president', 'grants the manager role back', async () => {
          const pres = t.persons.get('president') || (await t.as('president'));
          const form = 'form[action$="/roles/"]';
          for (const id of ended) {
            await pres.go(`/board/people/${id}/`);
            await pres.page.locator('main details.panel', { has: pres.page.locator(form) }).first().evaluate((el) => { el.open = true; });
            await pres.submit({ role: 'manager', start_date: facts.today }, { form: `main ${form}`, button: /^Grant/ });
            await pres.see('Role granted');
          }
        });
      }
    }
  },
};
