// An owner vote opened from a board meeting (D201; the chair's "Put to an owner vote", D195):
// the president chairs, the board approves sending the question on their own devices, the
// owner vote opens; two owners cast ballots on their own (one on a phone); a tenant and the
// manager can read it but never vote; the board watches turnout (never the choices), closes
// voting early with a reason (the scene's fictional rule allows it) and the owners read the result.
const { fail } = require('./lib.js');

module.exports = {
  key: 'owner_vote',
  title: 'Owner vote opened from a meeting: ballots by owners, turnout, closed and announced',
  order: 40,
  people: ['president', 'treasurer', 'secretary', 'director', 'owner', 'owner2', 'tenant', 'manager'],
  async run(t, f) {
    const live = `/meetings/${f.meeting}/live/`;
    let chair; let vote;
    const members = [];

    await t.step('president', 'starts the meeting, able to vote at once', async () => {
      chair = await t.as('president');
      await chair.go(live);
      await chair.submit({}, { button: 'Start meeting', expectPath: live });
      await chair.see('You can vote here', { within: '[data-testid=live-bar]' });
    });

    // 0.131 (owner 2026-12-17): the live page open is enough to vote; no "I'm here" step.
    await t.step('treasurer, secretary, director', 'open the live page on their own devices', async () => {
      for (const [key, width] of [['treasurer', 'desktop'], ['secretary', 'phone'], ['director', 'desktop']]) {
        const p = await t.as(key, { width });
        await p.go(live);
        await p.see('You can vote here', { within: '[data-testid=live-bar]' });
        members.push(p);
      }
    });

    await t.step('president', 'discusses the question and puts it to an owner vote', async () => {
      await chair.click(chair.page.getByRole('button', { name: `Discuss ${f.question}` }));
      await chair.submit({}, { button: 'Put to an owner vote', expectPath: live });
      await chair.see('The board is asked to approve sending this question to an owner vote');
      await chair.see('Send this question to an owner vote');
    });

    await t.step('treasurer, secretary, director, president', 'approve sending it to owners on their own devices; the chair closes the board vote', async () => {
      for (const p of [...members, chair]) {
        await p.go(live);
        await p.see('Send this question to an owner vote');
        if (!(await p.page.locator('[data-testid=live-vote]').count())) {
          fail(`${p.name} has no vote buttons; bar: "${(await p.text('[data-testid=live-bar]')).slice(0, 120)}"; session set by: ${p.sessionTrail()}`);
        }
        await p.submit({}, { form: '[data-testid=live-vote]', button: /^For$/, expectPath: live });
      }
      await chair.submit({}, { button: 'Close the vote', expectPath: live });
      await chair.see('Owner vote');
    });

    await t.step('president', 'finds the open owner vote (an owner too, the president may vote for their own home) and ends the meeting', async () => {
      await chair.go('/votes/');
      vote = await chair.href(f.question);
      if (!/^\/votes\/\d+\/$/.test(vote)) fail(`the owner vote's link is ${vote}`);
      await chair.go(vote);
      await chair.see('Formal vote');
      await chair.see('Turnout so far');
      await chair.go(live);
      await chair.submit({}, { button: 'End meeting and review minutes', expectPath: `/meetings/${f.meeting}/minutes/review/` });
    });

    await t.step('owner', 'casts a ballot for their home', async () => {
      const owner = await t.as('owner');
      await owner.go(vote);
      await owner.see('Sent to owners by the board at its meeting');
      await owner.submit({ option: await optionValue(owner, 'For') }, { button: 'Cast ballot', expectPath: vote });
      await owner.see('for “For”');
      await owner.notSee('Cast ballot');
    });

    await t.step('owner2', 'casts a ballot on a phone', async () => {
      const owner2 = await t.as('owner2', { width: 'phone' });
      await owner2.go(vote);
      await owner2.submit({ option: await optionValue(owner2, 'Against') }, { button: 'Cast ballot', expectPath: vote });
      await owner2.see('for “Against”');
    });

    await t.step('tenant', 'cannot vote (reads it at most)', async () => {
      const tenant = await t.as('tenant');
      const resp = await tenant.page.goto(t.base + vote, { waitUntil: 'load' });
      if (resp && resp.status() === 200) {
        await tenant.notSee('Cast ballot');
        await tenant.notSee('Your choice');
      } else if (!resp || ![403, 404].includes(resp.status())) fail(`the tenant's vote page answered HTTP ${resp && resp.status()}`);
    });

    await t.step('manager', 'reads the vote and its turnout but has no ballot', async () => {
      const manager = await t.as('manager');
      await manager.go(vote);
      await manager.notSee('Cast ballot');
      await manager.notSee('Your choice');
    });

    await t.step('president', 'sees the turnout (never the choices) and closes voting early with a reason', async () => {
      await chair.go(vote);
      const turnout = await chair.text('#turnout');
      if (!/\b2\b/.test(turnout)) fail(`the turnout reads "${turnout.slice(0, 160)}", expected 2 homes voted`);
      if (await resultsShown(chair)) fail('the board sees results while voting is open');
      await chair.page.locator('#close-early summary').click();
      await chair.submit({ reason: 'The board asked for a quick answer (walk).' }, { form: '#close-early form', button: 'Close voting now', expectPath: vote });
      await chair.see('Closed early by the board');
      if (!(await resultsShown(chair))) fail('no results once voting closed');
    });

    await t.step('owner, owner2', 'read the result', async () => {
      for (const key of ['owner', 'owner2']) {
        const p = t.persons.get(key);
        await p.go(vote);
        if (!(await resultsShown(p))) fail(`${p.name} sees no results`);
        await p.see('2 ballots');
      }
    });
  },
};

// The Results card (a heading "Results"; "Results appear once it closes" does not count).
async function resultsShown(person) {
  return person.page.locator('main h2').filter({ hasText: /^\s*Results\s*$/ }).count();
}

// The value of the ballot choice whose words are `label`.
async function optionValue(person, label) {
  const box = person.page.locator('#ballot label.choice').filter({ hasText: new RegExp(`^\\s*${label}\\s*$`) }).locator('input');
  if (!(await box.count())) fail(`no choice "${label}" on the ballot`);
  return box.first().getAttribute('value');
}
