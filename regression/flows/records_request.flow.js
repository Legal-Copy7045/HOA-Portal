// A records request (PA UPCA § 5316): an owner asks, the manager acknowledges it, shares a
// document from the library (a board-only one is never offered), marks it fulfilled, and the
// owner opens the shared document. Another owner never reaches the request.
const { fail } = require('./lib.js');

// No button with these words on the person's page (history lines may still name the step).
async function noButton(person, words) {
  if (await person.page.locator('main').getByRole('button', { name: words }).count()) fail(`${person.name} still has a "${words}" button`);
}

module.exports = {
  key: 'records_request',
  title: 'Records request: owner asks, manager shares a document, owner opens it',
  order: 70,
  people: ['owner2', 'manager', 'owner3'],
  async run(t, facts) {
    let url;
    await t.step('owner2', 'asks for a record on Records requests', async () => {
      const owner = await t.as('owner2', { width: 'phone' });
      await owner.go('/records-requests/');
      await owner.page.locator('main summary', { hasText: 'Make a request' }).click();
      await owner.submit({ description: facts.description }, { button: 'Submit request', expectPath: /^\/records-requests\/\d+\/$/ });
      url = `/records-requests/${owner.idFrom('/records-requests/')}/`;
      await owner.see(facts.description);
      await noButton(owner, 'Acknowledge');
    });
    await t.step('manager', 'sees the request with who asked, and acknowledges it', async () => {
      const mgr = await t.as('manager');
      await mgr.go(url);
      await mgr.see(facts.description);
      await mgr.see(t.people.owner2.name.replace(/ \(demo\)$/, ''));
      await mgr.submit({}, { button: /^Acknowledge$/ });
      await mgr.see(/in progress/i);
    });
    await t.step('owner2', 'sees it in progress and no staff buttons', async () => {
      const owner = t.persons.get('owner2');
      await owner.go(url);
      await owner.see(/in progress/i);
      await noButton(owner, 'Mark fulfilled');
      await noButton(owner, 'Share');
      await owner.notSee(facts.board_only);
    });
    await t.step('manager', 'shares the owners\' document; the board-only one is not offered', async () => {
      const mgr = t.persons.get('manager');
      await mgr.go(url);
      const options = await mgr.page.locator('main select[name=document] option').allInnerTexts();
      if (!options.some((o) => o.includes(facts.shared))) fail(`"${facts.shared}" is not offered to share`);
      if (options.some((o) => o.includes(facts.board_only))) fail(`the board-only "${facts.board_only}" is offered to share`);
      await mgr.submit({ document: String(facts.shared_id) }, { form: 'main form[data-testid=records-share-form]', button: /^Share$/ });
      await mgr.see(facts.shared);
    });
    await t.step('manager', 'marks it fulfilled', async () => {
      const mgr = t.persons.get('manager');
      await mgr.go(url);
      await mgr.submit({}, { form: 'main form[data-testid=wf-step-fulfil]', button: 'Mark fulfilled' });
      await mgr.see('Mark fulfilled: done');
      await noButton(mgr, 'Mark fulfilled');
    });
    await t.step('owner2', 'sees it fulfilled and opens the shared document', async () => {
      const owner = t.persons.get('owner2');
      await owner.go(url);
      await owner.see(/fulfilled/i);
      await owner.notSee(facts.board_only);
      await owner.click(facts.shared);
      await owner.see(facts.shared, { within: 'main h1' });
    });
    await t.step('owner3', 'another owner cannot open the request or see it listed', async () => {
      const other = await t.as('owner3');
      await other.refused(url);
      await other.go('/records-requests/');
      await other.notSee(facts.description);
    });
  },
};
