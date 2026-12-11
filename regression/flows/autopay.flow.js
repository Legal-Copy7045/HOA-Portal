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
  people: ['owner2', 'owner3', 'owner4', 'owner'],
  async run(t, facts) {
    const payer = facts.payer;
    const account = `/my-account/?home=${facts.lot}`;
    await t.step(payer, 'sees the installment is not paid by autopay, with a Pay now link', async () => {
      const owner = await t.as(payer, { width: 'phone' });
      await owner.go(account);
      await owner.see('not paid by autopay');
      const payNow = owner.page.locator('main a', { hasText: /^Pay now$/ });
      if (!(await payNow.count())) fail('no Pay now link beside the special assessment');
      await owner.click(/include special assessments in your monthly autopay/i);
      await owner.see('Include special assessments in my monthly payment');
    });
    await t.step(payer, 'includes the installments with the authorization ticked', async () => {
      const owner = t.persons.get(payer);
      const details = owner.page.locator('main details[data-testid=autopay-installments-off]');
      if (!(await details.count())) fail('no "Include special assessments" choice on the monthly auto-pay option');
      await details.evaluate((el) => { el.open = true; });
      await owner.submit({ authorize: true }, { form: 'main details[data-testid=autopay-installments-off] form', button: 'Include special assessments' });
      await owner.see('Special assessments included');
    });
    await t.step(payer, 'My account now marks the installments paid by autopay', async () => {
      const owner = t.persons.get(payer);
      await owner.go(account);
      await owner.see('paid by autopay');
      if (await owner.page.locator('main [data-testid=upcoming-not-autopay], main [data-testid=schedule-not-autopay]').count()) fail('an installment still says "not paid by autopay"');
    });
    await t.step(facts.other, 'another owner cannot open that home\'s automatic payments', async () => {
      const other = await t.as(facts.other);
      await other.refused(`/my-account/${facts.lot}/autopay/`);
    });
    await t.step(payer, 'takes the special assessments out again', async () => {
      const owner = t.persons.get(payer);
      await owner.go(`/my-account/?option=monthly&home=${facts.lot}`);
      await owner.submit({}, { form: 'main [data-testid=autopay-installments-on] form', button: 'Stop including special assessments' });
      await owner.see('no longer included');
      await owner.go(account);
      await owner.see('not paid by autopay');
    });
  },
};
