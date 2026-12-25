// An approval rule's two-person step (D181, core/approval_rules.py "community.sysadmin_grant",
// "Grant the sysadmin role": a different board member approves). The president nominates a
// person with no role as sysadmin from the person's page; the president cannot approve their
// own nomination; the secretary approves it on Decisions waiting for you; the new sysadmin then
// opens System administration. An owner reaches neither the person page nor the second approvals.
module.exports = {
  key: 'approval_rule',
  title: 'Approval rule: one board member nominates a sysadmin, a second approves',
  order: 120,
  people: ['president', 'secretary', 'nominee', 'owner'],
  async run(t, facts) {
    const person = `/board/people/${facts.person_id}/`;
    const second = '/board/decisions/?kind=second';

    await t.step('nominee', 'has no sysadmin pages before the grant', async () => {
      const nominee = await t.as('nominee');
      await nominee.refused('/ops/');
    });

    await t.step('president', 'nominates the person as sysadmin from their page', async () => {
      const president = await t.as('president');
      await president.go('/settings/approval-rules/');
      await president.see('Grant the sysadmin role');
      await president.go(person);
      await president.see(facts.name);
      await president.submit({}, { form: 'main form[action$="/nominate-sysadmin/"]', button: 'Nominate as sysadmin' });
      // A fresh check first (D168) returns to the person's page: press again when asked.
      if (!/Nominated/i.test(await president.text())) {
        await president.go(person);
        await president.submit({}, { form: 'main form[action$="/nominate-sysadmin/"]', button: 'Nominate as sysadmin' });
      }
      await president.see('A different board member must approve');
    });

    let id = 0;
    await t.step('president', 'sees the nomination waiting on another board member, with no Approve', async () => {
      const president = await t.as('president');
      await president.go(second);
      await president.see('Your proposals waiting for another board member');
      await president.see(`Sysadmin nomination: ${facts.name}`);
      // The nomination's id, from the Withdraw beside its name.
      id = await president.page.evaluate((name) => {
        for (const form of document.querySelectorAll('main form[action*="/board/nominations/"]')) {
          const row = form.closest('li, tr, div, section');
          if (row && row.textContent.includes(name)) return Number(form.getAttribute('action').match(/nominations\/(\d+)\//)[1]);
        }
        return 0;
      }, facts.name);
      if (!id) throw new Error('no Withdraw beside the nomination');
      if (await president.page.locator(`main [name="choice_sysadmin_nomination_${id}"]`).count()) {
        throw new Error('the president is offered a decision on their own nomination');
      }
      if (await president.page.locator(`main form[action$="/board/nominations/${id}/approve/"]`).count()) {
        throw new Error('the president is offered Approve on their own nomination');
      }
    });

    await t.step('owner', 'cannot reach the person page or the second approvals', async () => {
      const owner = await t.as('owner');
      await owner.refused(person);
      await owner.refused(second);
    });

    await t.step('secretary', 'approves the nomination on Decisions waiting for you', async () => {
      const secretary = await t.as('secretary');
      await secretary.go(second);
      await secretary.see(`Sysadmin nomination: ${facts.name}`);
      await secretary.submit({ [`choice_sysadmin_nomination_${id}`]: 'approve' }, { button: 'Submit my decisions' });
      await secretary.see('You are approving 1 and objecting to 0');
      await secretary.see(`Sysadmin nomination: ${facts.name}`);
      await secretary.submit({}, { button: 'Record my decisions for the board' });
      // Granting sysadmin asks for a fresh authenticator check (D168); after it the batch
      // is asked for again when the check sent the secretary back to the list.
      if (await secretary.page.getByRole('button', { name: 'Record my decisions for the board' }).count()) {
        await secretary.submit({}, { button: 'Record my decisions for the board' });
      }
      await secretary.notSee(`Sysadmin nomination: ${facts.name}`);
    });

    // 0.148 folded System status into System administration (D-SYSADMIN); /ops/status/ only redirects.
    await t.step('nominee', 'opens System administration as the new sysadmin', async () => {
      const nominee = await t.as('nominee');
      await nominee.go('/ops/');
      await nominee.see('System administration');
    });

    await t.step('president', 'sees the person listed as sysadmin', async () => {
      const president = await t.as('president');
      await president.go(person);
      await president.see('Roles: Sysadmin');
      await president.see('System administrator');
    });
  },
};
