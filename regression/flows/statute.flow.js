// The Act 115 of 2022 meeting rules (0.95.0, D-STATUTE-0.95; walked from 0.98.0): a candidate
// asks for a meet-the-candidates session on a phone (§ 5308(d)); a board member schedules it
// and voting is held back 7 days; a board member adds an owners' meeting's recording and an
// owner opens it on a phone (§ 5308(e)); the board names a Bylaws amendment vote's
// independent reviewer, which the manager can't (§ 5306(a)(6)(ii)); a board member records
// the meeting adjourned for lack of a quorum (§ 5309(a)(2)). Another owner asks nothing.
const { fail } = require('./lib.js');

module.exports = {
  key: 'statute',
  title: 'Act 115 meeting rules: candidates\' session, recording, Bylaws reviewer, no quorum',
  order: 150,
  people: ['owner3', 'owner', 'president', 'manager', 'owner2', 'director'],
  async run(t, facts) {
    const election = `/elections/${facts.election}/`;
    const held = `/meetings/${facts.held}/`;
    const vote = `/votes/${facts.vote}/`;
    await t.step('owner3', 'a candidate asks for a meet-the-candidates session on a phone', async () => {
      const cand = await t.as('owner3', { width: 'phone' });
      await cand.go(election);
      await cand.submit({}, { form: 'main #candidate-session form', button: 'Ask for a meet-the-candidates session' });
      await cand.see('Asked by');
      await cand.see(facts.candidate.replace(/ \(demo\)$/, ''));
      if (await cand.page.locator('main [data-testid=session-schedule]').count()) fail('the candidate has the board\'s schedule form');
    });
    await t.step('owner', 'an owner who is not standing has no ask button', async () => {
      const owner = await t.as('owner', { width: 'phone' });
      await owner.go(election);
      if (await owner.page.locator('main [data-testid=session-request]').count()) fail('an owner who is not a candidate can ask for the session');
      await owner.notSee('Schedule the session');
    });
    await t.step('manager', 'the manager sees the request but cannot schedule it', async () => {
      const mgr = await t.as('manager');
      await mgr.go(election);
      await mgr.see('Meet the candidates');
      if (await mgr.page.locator('main [data-testid=session-schedule]').count()) fail('the manager has the schedule form');
    });
    await t.step('president', 'schedules the session; voting waits 7 days after it', async () => {
      const pres = await t.as('president');
      await pres.go(election);
      await pres.see('A candidate asked for a session');
      await pres.submit({ starts_at: facts.session_at, location: 'Community room (fictional)' }, { form: 'main form[data-testid=session-schedule]', button: 'Schedule the session' });
      await pres.go(election);
      await pres.see('Voting can open from');
      await pres.see('Meet the candidates:');
    });
    await t.step('president', 'adds the recording of an owners\' meeting that started', async () => {
      const pres = t.persons.get('president');
      await pres.go(held);
      await pres.submit({ url: facts.link, announced: true }, { form: 'main form[data-testid=recording-form]', button: 'Add the recording' });
      await pres.go(held);
      await pres.see('Open the recording');
      await pres.see('Available to owners until at least');
    });
    await t.step('owner2', 'an owner opens the meeting on a phone and finds the recording', async () => {
      const owner = await t.as('owner2', { width: 'phone' });
      await owner.go(held);
      const link = owner.page.locator('main a[data-testid=recording-link]');
      if (!(await link.count())) fail('no recording link for the owner');
      if ((await link.first().getAttribute('href')) !== facts.link) fail('the recording link is not the one the board added');
      if (await owner.page.locator('main form[data-testid=recording-form]').count()) fail('the owner has the add-recording form');
    });
    await t.step('manager', 'the manager cannot name the Bylaws vote\'s independent reviewer', async () => {
      // A draft vote is the board's: the manager is refused it, or sees it without the form.
      const mgr = t.persons.get('manager');
      const resp = await mgr.page.goto(t.base + vote, { waitUntil: 'load' });
      const got = resp ? resp.status() : 0;
      if (got === 200) {
        if (await mgr.page.locator('main form[data-testid=reviewer-form]').count()) fail('the manager has the reviewer form');
      } else if (got !== 403 && got !== 404) fail(`the manager's vote page answered HTTP ${got}`);
    });
    await t.step('director', 'names the independent reviewer; board members are not offered', async () => {
      const dir = await t.as('director');
      await dir.go(vote);
      const options = await dir.page.locator('main form[data-testid=reviewer-form] select[name=person] option').allInnerTexts();
      for (const key of ['president', 'director']) {
        const name = t.people[key].name.replace(/ \(demo\)$/, '');
        if (options.some((o) => o.includes(name))) fail(`board member ${name} is offered as the independent reviewer`);
      }
      await dir.submit({ person: String(facts.reviewer) }, { form: 'main form[data-testid=reviewer-form]', button: 'Name the reviewer' });
      await dir.go(vote);
      await dir.see('Independent reviewer:');
      await dir.see(facts.reviewer_name.replace(/ \(demo\)$/, ''));
    });
    await t.step('president', 'records the meeting adjourned for lack of a quorum', async () => {
      const pres = t.persons.get('president');
      await pres.go(held);
      await pres.submit({ to_meeting: String(facts.later) }, { form: 'main form[data-testid=no-quorum-form]', button: 'Record no quorum' });
      await pres.go(held);
      await pres.see('Adjourned to');
      await pres.see(facts.later_title);
      await pres.go(`/meetings/${facts.later}/`);
      await pres.see('This meeting follows 1 meeting adjourned for lack of a quorum');
    });
  },
};
