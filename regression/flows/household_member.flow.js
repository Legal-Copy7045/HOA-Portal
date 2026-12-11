// A household member added: the owner asks on My home, the manager sees the ask but cannot
// approve it (board members decide account changes), the secretary approves it on the home's
// page, and the owner sees the new member on the account. Another owner never sees it.
const { fail } = require('./lib.js');

module.exports = {
  key: 'household_member',
  title: 'Household member: owner asks, the board (not the manager) approves, owner sees them',
  order: 170,
  people: ['owner4', 'manager', 'secretary', 'owner2'],
  async run(t, facts) {
    const lot = `/lots/${facts.lot_id}/`;
    const row = (person) => person.page.locator('main li').filter({ hasText: facts.name }).first();
    await t.step('owner4', 'asks the board to add a household member on My home', async () => {
      const owner = await t.as('owner4', { width: 'phone' });
      await owner.go('/my-home/');
      await owner.page.locator('main summary', { hasText: 'Ask to add someone' }).click();
      await owner.submit(
        { name: facts.name, email: facts.email, kind: 'authorized', reason: 'My adult child helps with the home (walk)' },
        { form: 'main form:has(select[name=kind])', button: 'Send to the board' },
      );
      await owner.go('/my-home/');
      await owner.see(facts.name);
    });
    await t.step('manager', 'sees the ask on the home but has no Approve', async () => {
      const mgr = await t.as('manager');
      await mgr.go(lot);
      await mgr.see(facts.name);
      if (await row(mgr).getByRole('button', { name: /Approve/ }).count()) fail('the manager can approve an account change');
    });
    await t.step('secretary', 'approves it on the home\'s page', async () => {
      const sec = await t.as('secretary');
      await sec.go(lot);
      const approve = row(sec).getByRole('button', { name: /Approve/ });
      if (!(await approve.count())) fail('no Approve beside the ask');
      await sec.click(approve.first());
      await sec.go(lot);
      if (await sec.page.locator('main li').filter({ hasText: facts.name }).getByRole('button', { name: /Approve/ }).count()) fail('the ask still waits after approval');
      await sec.see(facts.name);
    });
    await t.step('owner4', 'sees the new household member on the account', async () => {
      const owner = t.persons.get('owner4');
      await owner.go('/my-home/');
      await owner.see(facts.name);
      await owner.see('Household member');
    });
    await t.step('owner2', 'another owner cannot open the home or see the member', async () => {
      const other = await t.as('owner2');
      await other.refused(lot);
      await other.go('/my-home/');
      await other.notSee(facts.name);
    });
  },
};
