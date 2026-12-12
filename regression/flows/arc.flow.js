// ARC request to decision (D201): the applicant files and sends the request to the neighbors,
// each neighbor acknowledges it on their own sign-off page, the request goes to the committee by
// itself, the manager confirms it is complete, both ARC reviewers vote (two matching votes
// decide), and the applicant reads the decision and acknowledges the approval at the top of the
// page, with no appeal offered for a plain approval. Another owner never reaches the request.
module.exports = {
  key: 'arc',
  title: 'ARC request to decision (neighbor sign-off and the committee vote)',
  order: 10,
  people: ['arc_applicant', 'arc_neighbor1', 'arc_neighbor2', 'manager', 'arc1', 'arc2', 'arc_other_owner'],
  async run(t, facts) {
    const title = `Garden shed (walk) ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`;
    const neighbors = facts.neighbors || [];
    let url = '';
    let id = 0;

    await t.step('arc_applicant', 'files a new home change request (a draft)', async () => {
      const o = await t.as('arc_applicant');
      await o.go('/arc/?mine=1&new=1');
      const start = new Date(Date.now() + 40 * 864e5).toISOString().slice(0, 10);
      await o.submit({
        project_types: ['Shed or outbuilding'],
        title,
        description: 'An 8 by 10 foot cedar shed behind the garage.',
        locations: ['rear'],
        planned_start: start,
      }, { form: '#new-request form', button: 'Save and continue', expectPath: /^\/arc\/\d+\// });
      id = o.idFrom('/arc/');
      url = `/arc/${id}/`;
      await o.see('is saved as a draft');
      await o.see('Draft');
      await o.see('Send to my neighbors');
    });

    await t.step('arc_neighbor1', 'cannot open the draft, and is not asked yet', async () => {
      const n = await t.as('arc_neighbor1');
      await n.refused(url);
      await n.go('/signoffs/');
      await n.notSee(title);
    });

    await t.step('arc_applicant', 'sends the request to the neighbors', async () => {
      const o = await t.as('arc_applicant');
      await o.go(url);
      await o.submit({}, { form: `main form[action="${url}do/request_acknowledgements/"]`, button: 'Send to my neighbors' });
      await o.go(url);
      await o.notSee('Send to my neighbors');
      await o.see(/waiting/i);
    });

    await t.step('manager', 'does not decide while the neighbors are asked', async () => {
      const m = await t.as('manager');
      await m.go(url);
      await m.see(title);
      await m.notSee('Record decision');
    });

    for (const nb of neighbors) {
      await t.step(nb.key, `acknowledges the project on their sign-off page (${nb.lot})`, async () => {
        const n = await t.as(nb.key);
        await n.go('/signoffs/');
        await n.see(title);
        const link = await n.href(title);
        await n.go(link);
        await n.see('8 by 10 foot cedar shed');
        await n.submit({ position: 'approved', signer_name: n.name }, { button: 'Send my acknowledgment' });
        await n.see('Your acknowledgment has been sent to the committee');
        await n.notSee('Send my acknowledgment');
        // A neighbor reads the request's sign-off page only, never the request itself.
        await n.refused(url);
      });
    }

    await t.step('arc_applicant', 'sees the request went to the committee', async () => {
      const o = await t.as('arc_applicant');
      await o.go(url);
      await o.see(/Submitted|completeness/i);
      await o.notSee('Record decision');
    });

    await t.step('manager', 'confirms the application is complete (review starts)', async () => {
      const m = await t.as('manager');
      await m.go(url);
      await m.see('confirm the application has everything');
      await m.see('Neighbor acknowledgments (done)');
      await m.submit({}, { button: 'Complete: start review' });
      await m.see('Marked complete');
      await m.see(/In review|Under review/i);
      // The manager runs intake; the committee decides (the manager never decides).
      await m.notSee('Record decision');
    });

    await t.step('arc1', 'votes to approve (the first of two)', async () => {
      const r = await t.as('arc1', { width: 'phone' });
      await r.go('/my-items/');
      await r.see(title);
      await r.go(url);
      await r.see('Vote on the decision');
      await r.submit({ outcome: 'approved' }, { form: `main form[action="${url}decide/decision/"]`, button: 'Record decision' });
      await r.go(url);
      await r.see(/In review|Under review/i);
      await r.see('Change your vote');
      await r.go('/my-items/');
      await r.notSee(title);
    });

    await t.step('arc_applicant', 'still waits: one vote does not decide', async () => {
      const o = await t.as('arc_applicant');
      await o.go(url);
      await o.notSee(/\bApproved\b/);
    });

    await t.step('arc2', 'votes to approve: two matching votes decide', async () => {
      const r = await t.as('arc2');
      await r.go('/my-items/');
      await r.see(title);
      await r.go(url);
      await r.submit({ outcome: 'approved' }, { form: `main form[action="${url}decide/decision/"]`, button: 'Record decision' });
      await r.go(url);
      await r.see('Approved');
      await r.notSee('Vote on the decision');
      await r.go('/my-items/');
      await r.notSee(title);
    });

    await t.step('arc_applicant', 'reads the decision', async () => {
      const o = await t.as('arc_applicant');
      await o.go(url);
      await o.see('Approved');
      await o.notSee('Vote on the decision');
      await o.go('/arc/?mine=1');
      await o.see(title);
    });

    // Owner 2026-12-12 (D-ARC-APPEAL): the acknowledgment is at the top of the page, and a
    // plain approval offers no appeal.
    await t.step('arc_applicant', 'acknowledges the approval, front and centre (phone); no appeal is offered', async () => {
      const o = await t.as('arc_applicant', { width: 'phone' });
      await o.go(url);
      await o.see('About this approval', { within: '[data-testid="item-main"]' });
      await o.notSee('Appeal to the board');
      await o.notSee('Appeal by');
      await o.submit({ read: true }, { form: 'main form[data-testid="approval-ack-form"]', button: 'Acknowledge Approval' });
      await o.go(url);
      await o.see(/Acknowledged by/);
      await o.notSee('Appeal to the board');
    });

    await t.step('arc_other_owner', 'never reaches the request', async () => {
      const x = await t.as('arc_other_owner');
      await x.refused(url);
      await x.go('/arc/?mine=1');
      await x.notSee(title);
      await x.go('/signoffs/');
      await x.notSee(title);
    });
  },
};
