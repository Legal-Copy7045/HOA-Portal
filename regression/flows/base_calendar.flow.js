// The base operational calendar (0.94.0, D-BASECAL; walked from 0.98.0): the manager reads
// the proposed year but cannot confirm it; an owner is refused the page; a board member
// confirms a board meeting and a publication on a phone; the manager then finds the
// publication on Tasks and deadlines. Nothing is sent to owners.
const { fail } = require('./lib.js');

module.exports = {
  key: 'base_calendar',
  title: 'Base calendar: the board confirms a year, the manager reads it and sees the reminder',
  order: 160,
  people: ['manager', 'owner', 'treasurer'],
  async run(t, facts) {
    const page = `/board/base-calendar/?year=${facts.year}`;
    const line = (key) => `main li[data-testid=plan-line][data-key="${key}"]`;
    await t.step('manager', 'reads the proposed year; only a board member confirms', async () => {
      const mgr = await t.as('manager');
      await mgr.go(page);
      await mgr.see(facts.meeting_title);
      await mgr.see(facts.publication_title);
      await mgr.see('A board member reviews and confirms the plan');
      if (await mgr.page.locator('main [data-testid=confirm-plan]').count()) fail('the manager has the confirm button');
      if (await mgr.page.locator('main input[name=line]').count()) fail('the manager can tick lines');
    });
    await t.step('owner', 'an owner is refused the base calendar', async () => {
      const owner = await t.as('owner', { width: 'phone' });
      await owner.refused('/board/base-calendar/');
    });
    await t.step('treasurer', 'confirms a board meeting and the proposed budget on a phone', async () => {
      const tr = await t.as('treasurer', { width: 'phone' });
      await tr.go(page);
      // Every line starts ticked: leave only the two (set in the page, as a tap on each would).
      const wanted = [facts.meeting_key, facts.publication_key];
      const form = tr.page.locator('main form[data-testid=base-calendar-form]');
      for (const key of wanted) if (!(await form.locator(`input[name=line][value="${key}"]`).count())) fail(`line ${key} has no tick box`);
      await form.evaluate((el, keep) => { el.querySelectorAll('input[name=line]').forEach((b) => { b.checked = keep.includes(b.value); }); }, wanted);
      await tr.submit(
        { location: 'Community room (fictional)' },
        { form: 'main form[data-testid=base-calendar-form]', button: 'Add the checked lines to the calendar' },
      );
      await tr.go(page);
      for (const key of [facts.meeting_key, facts.publication_key]) {
        const status = await tr.page.locator(line(key)).getAttribute('data-status');
        if (status !== 'added') fail(`line ${key} is "${status}" after confirming, expected "added"`);
      }
    });
    await t.step('manager', 'finds the publication on Tasks and deadlines', async () => {
      const mgr = t.persons.get('manager');
      await mgr.go('/board/tasks/?tab=deadlines');
      await mgr.see(facts.publication_title);
      await mgr.go(page);
      const status = await mgr.page.locator(line(facts.meeting_key)).getAttribute('data-status');
      if (status !== 'added') fail(`the manager sees the meeting line as "${status}"`);
    });
  },
};
