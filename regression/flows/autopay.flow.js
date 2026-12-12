// Special assessments in monthly autopay and Pay now (0.92.0, D207; walked from 0.98.0): an
// owner on monthly autopay sees on a phone that autopay doesn't pay the special assessment,
// with a Pay now link; includes the installments with the authorization ticked; sees them
// marked "paid by autopay"; another owner can't open that home's autopay; the payer takes
// them out again. No Stripe call is made (the walk's server has a stand-in, fake_services.py).
const { fail } = require('./lib.js');

module.exports = {
  key: 'autopay',
  title: 'Autopay: an owner includes special assessments on a phone, Pay now, and takes them out',
  order: 180,
  people: ['owner2', 'owner', 'president'],
  async run(t, facts) {
    const account = `/my-account/?home=${facts.lot}`;
    await t.step('owner2', 'sees the installment is not paid by autopay, with a Pay now link', async () => {
      const owner = await t.as('owner2', { width: 'phone' });
      await owner.go(account);
      await owner.see('not paid by autopay');
      const payNow = owner.page.locator('main a', { hasText: /^Pay now$/ });
      if (!(await payNow.count())) fail('no Pay now link beside the special assessment');
      await owner.click(/include special assessments in your monthly autopay/i);
      await owner.see('Include special assessments in my monthly payment');
    });
    await t.step('owner2', 'includes the installments with the authorization ticked', async () => {
      const owner = t.persons.get('owner2');
      const details = owner.page.locator('main details[data-testid=autopay-installments-off]');
      if (!(await details.count())) fail('no "Include special assessments" choice on the monthly auto-pay option');
      await details.evaluate((el) => { el.open = true; });
      await owner.submit({ authorize: true }, { form: 'main details[data-testid=autopay-installments-off] form', button: 'Include special assessments' });
      await owner.see('Special assessments included');
    });
    await t.step('owner2', 'My account now marks the installments paid by autopay', async () => {
      const owner = t.persons.get('owner2');
      await owner.go(account);
      await owner.see('paid by autopay');
      if (await owner.page.locator('main [data-testid=upcoming-not-autopay], main [data-testid=schedule-not-autopay]').count()) fail('an installment still says "not paid by autopay"');
    });
    await t.step('owner', 'an owner of another home cannot open that home\'s automatic payments', async () => {
      const other = await t.as('owner');
      await other.refused(`/my-account/${facts.lot}/autopay/`);
    });
    await t.step('owner2', 'takes the special assessments out again', async () => {
      const owner = t.persons.get('owner2');
      await owner.go(`/my-account/?option=monthly&home=${facts.lot}`);
      await owner.submit({}, { form: 'main [data-testid=autopay-installments-on] form', button: 'Stop including special assessments' });
      await owner.see('no longer included');
      await owner.go(account);
      await owner.see('not paid by autopay');
    });
    // 0.98.0 review (info): the board switches back off what the scene switched on, so the
    // later flows and the dark pass see the demo as it was.
    const off = (facts.switch_off || []).slice().reverse(); // autopay before online payments
    if (off.length) {
      await t.step('president', 'switches back off what the scene switched on', async () => {
        const pres = t.persons.get('president') || (await t.as('president'));
        await pres.go('/board/features/');
        for (const key of off) {
          const status = await pres.page.evaluate(async (feature) => {
            const token = document.querySelector('input[name=csrfmiddlewaretoken]');
            const body = new URLSearchParams({ csrfmiddlewaretoken: token ? token.value : '', feature });
            const r = await fetch('/board/features/', { method: 'POST', body, credentials: 'same-origin', redirect: 'manual' });
            return r.type === 'opaqueredirect' ? 302 : r.status;
          }, key);
          if (status !== 302) fail(`switching ${key} off answered ${status}`);
        }
      });
    }
  },
};
