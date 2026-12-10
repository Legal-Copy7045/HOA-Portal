// The Inbox (D179, D200): an owner's email waits in the association's Inbox; the manager turns
// it into the owner's question and assigns it to the treasurer; the treasurer finds it under
// Mine and replies; the owner reads the reply on their question; the thread shows the reply and
// who it is assigned to. Owners reach no part of the Inbox, and another owner never reaches the
// question. The email arrived before the walk (scene_inbox.py: no mailbox is connected on the
// demo site); the reply is sent through the demo site's test mail backend, never a real send.
// The name shown in the question's Assigned to card (its list keeps the assignee chosen).
async function assignedTo(person, name) {
  const select = person.page.locator('main form[action$="/assign/"] select[name="person"]');
  const shown = (await select.count()) ? await select.evaluate((el) => (el.selectedOptions[0] ? el.selectedOptions[0].textContent.trim() : '')) : '';
  if (shown !== name) throw new Error(`the question shows Assigned to "${shown}", expected "${name}"`);
}

module.exports = {
  key: 'inbox',
  title: 'Inbox: an owner\'s email assigned by the manager and answered by a board member',
  order: 130,
  people: ['owner2', 'manager', 'treasurer', 'owner'],
  async run(t, facts) {
    const email = `/board/inbox/${facts.email_id}/`;
    const reply = 'Thank you. Our landscaper will regrade the swale by your mailbox next week (walk).';
    let question = '';

    await t.step('owner2', 'cannot open the board\'s Inbox or the email they sent', async () => {
      const sender = await t.as('owner2');
      await sender.refused('/board/inbox/');
      await sender.refused(email);
    });

    await t.step('manager', 'finds the email waiting under Needs reply', async () => {
      const manager = await t.as('manager');
      await manager.go('/board/inbox/?view=needs');
      await manager.see(facts.subject);
      await manager.go(email);
      await manager.see(facts.subject);
      await manager.see('Waiting in the Inbox');
      await manager.see('standing water by my mailbox');
    });

    await t.step('manager', 'turns the email into the owner\'s question', async () => {
      const manager = await t.as('manager');
      await manager.submit({}, { form: 'main form[action$="/to-question/"]', button: 'Turn into an owner question', expectPath: /^\/requests\/\d+\/$/ });
      question = new URL(manager.url).pathname;
      await manager.see('Turned into an owner question');
      await manager.see(facts.subject);
    });

    await t.step('manager', 'assigns the question to the treasurer', async () => {
      const manager = await t.as('manager');
      const name = t.people.treasurer.name;
      const form = 'main form[action$="/assign/"]';
      const select = manager.page.locator(`${form} select[name="person"]`);
      if (!(await select.count())) throw new Error('no assignee list on the question');
      await select.selectOption({ label: name }).catch(async () => {
        const value = await select.locator('option').filter({ hasText: name }).first().getAttribute('value');
        await select.selectOption(value);
      });
      await manager.submit({}, { form });
      await manager.go(question);
      await assignedTo(manager, name);
    });

    await t.step('owner', 'another owner cannot open the question', async () => {
      const other = await t.as('owner');
      await other.refused(question);
    });

    await t.step('treasurer', 'finds the question under Mine and replies', async () => {
      const treasurer = await t.as('treasurer');
      await treasurer.go('/board/inbox/?view=mine');
      await treasurer.see(facts.subject);
      await treasurer.go(question);
      await assignedTo(treasurer, t.people.treasurer.name);
      const box = treasurer.page.locator('main form textarea:visible').first();
      if (!(await box.count())) throw new Error('no reply box on the question');
      await box.fill(reply);
      const form = box.locator('xpath=ancestor::form[1]');
      await treasurer.clickAndWait(form.getByRole('button', { name: /^send$/i }).first(), 'pressing Send');
      await treasurer.see(reply);
    });

    await t.step('owner2', 'reads the board\'s reply on their question', async () => {
      const sender = await t.as('owner2');
      await sender.go(question);
      await sender.see(facts.subject);
      await sender.see(reply);
    });

    await t.step('manager', 'sees the reply and the assignment on the thread; the email no longer waits', async () => {
      const manager = await t.as('manager');
      await manager.go(question);
      await manager.see(reply);
      await assignedTo(manager, t.people.treasurer.name);
      await manager.go(email);
      await manager.notSee('Waiting in the Inbox');
      await manager.notSee('Turn into an owner question');
    });
  },
};
