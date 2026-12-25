// A board vote with a recusal (D201; the director on a phone from 0.98.0): a director asks the board, as an owner, about their own
// home (a private topic); the president sends it for written consent (no meeting); the director
// is recused (their own matter, D65): only the title, no Approve or Object, not counted, not in their
// decisions waiting; every other board member signs on their own device and the consent is adopted.
// Another owner never reaches the private item.
module.exports = {
  key: 'board_vote',
  title: 'Board vote by written consent with a recusal',
  order: 20,
  people: ['director', 'president', 'vice_president', 'treasurer', 'secretary', 'director2', 'owner'],
  async run(t, facts) {
    const title = `Side fence at my home (walk) ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`;
    const motion = 'Resolved, that the board approves the side fence (walk).';
    const signers = facts.signers || ['president', 'vice_president', 'treasurer', 'secretary'];
    let url = '';

    await t.step('director', 'asks the board, as an owner, about their own home (private)', async () => {
      const d = await t.as('director', { width: 'phone' });
      await d.go('/topics/');
      // A walk on the same site before: its own topics still waiting are withdrawn first
      // (a home may have three waiting), through the page's Withdraw buttons.
      for (let i = 0; i < 3; i += 1) {
        const old = d.page.locator('main li').filter({ hasText: '(walk)' }).locator('form[action$="/withdraw/"] button');
        if (!(await old.count())) break;
        await d.clickAndWait(old.first(), 'withdrawing an earlier walk topic');
      }
      await d.submit({ title, description: 'I would like to replace the side fence.', about_own_home: true }, { button: 'Send to the board' });
      await d.see('Sent to the board');
      await d.see(title);
    });

    await t.step('president', 'sends it for written consent', async () => {
      const p = await t.as('president');
      await p.go('/board/agenda/');
      await p.see(title);
      url = await p.href(title);
      await p.go(url);
      await p.see('abstains: it is their own matter');
      await p.submit({ motion_text: motion, path: 'consent' }, { button: 'Send for board approval' });
      await p.see('Sent to every serving board member for written consent');
      await p.see(`0 of ${signers.length} approved`);
      await p.see('Abstains (own matter), not counted');
    });

    await t.step('director', 'is recused: no Approve or Object, not waiting on them', async () => {
      const d = await t.as('director');
      await d.go(url);
      // A private item of one's own matter: its title only (D-SWEEP-0179-5).
      await d.see("You're recused: this is your own matter");
      await d.see('Its details and its vote are withheld here');
      await d.notSee(motion);
      await d.notSee(/\bApprove\b/);
      if (await d.page.locator(`main form[action$="/sign/"]`).count()) throw new Error('the recused director has a signing form');
      // Decisions waiting for you lists it under Recused only, never as waiting.
      await d.go('/board/agenda/decisions/');
      const text = await d.text();
      const recused = text.indexOf('Recused Your own matters');
      const at = text.indexOf(title);
      if (recused < 0 || at < recused) throw new Error('the item is not under Recused on Decisions waiting for you');
      if (text.indexOf(title, at + 1) >= 0) throw new Error('the item is listed twice on Decisions waiting for you');
    });

    await t.step('owner', 'never reaches the private item', async () => {
      const o = await t.as('owner');
      await o.refused(url);
      await o.go('/meetings/archive/');
      await o.notSee(title);
    });

    for (const [i, key] of signers.entries()) {
      const last = i === signers.length - 1;
      await t.step(key, `approves on their own device${last ? ' (the last signature adopts it)' : ''}`, async () => {
        const m = await t.as(key);
        await m.go('/board/agenda/decisions/');
        await m.see(title);
        await m.go(url);
        await m.see(motion);
        await m.submit({}, { form: `main form[action$="/sign/"]`, button: /^Approve$/ });
        if (!last) {
          const own = m.page.locator('[data-testid="consent-signers"] li', { hasText: '(you)' });
          if (!(await own.locator('.badge.tone-success').count())) throw new Error('their own approval is not shown as signed');
          await m.see(`${i + 1} of ${signers.length} approved`);
          await m.notSee(/\bAdopted\b(?! \(not yet\))/);
        }
        await m.go('/board/agenda/decisions/');
        await m.notSee(title);
      });
    }

    await t.step('president', 'sees the consent adopted with the recusal on the record', async () => {
      const p = await t.as('president');
      await p.go(url);
      await p.see(/Adopted, EX-\d{4}-\d+/);
      await p.see(`${signers.length} for · 0 against`);
      await p.see(/1 abstaining as their own matter/);
      await p.see(/Abstained \(own matter\)/);
      await p.notSee('Send for board approval');
    });

    await t.step('director', 'is still not told how the vote went', async () => {
      const d = await t.as('director');
      await d.go(url);
      await d.see("You're recused: this is your own matter");
      await d.notSee(/Adopted/);
      if (await d.page.locator(`main form[action$="/sign/"]`).count()) throw new Error('the recused director has a signing form');
    });
  },
};
