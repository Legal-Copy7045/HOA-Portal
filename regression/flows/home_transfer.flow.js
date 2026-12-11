// A home transfer (a sale): the seller asks on My home, the president starts the transfer from
// the request (sale date, the buyer, the review), chooses which of the home's documents go
// with the home ("Goes with the home", D194) and confirms. The buyer then has the home and sees
// only the document that went with it; the seller is a former owner who no longer has the home
// on My home; another owner never reaches the home's documents.
const { fail } = require('./lib.js');

function today() {
  const d = new Date(new Date().toLocaleString('en-US', { timeZone: 'America/New_York' }));
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function inDays(n) {
  const d = new Date(Date.now() + n * 86400000);
  return d.toISOString().slice(0, 10);
}

module.exports = {
  key: 'home_transfer',
  title: 'Home transfer: seller asks, board transfers with "Goes with the home", buyer takes over',
  order: 60,
  people: ['seller', 'president', 'buyer', 'owner3'],
  async run(t, facts) {
    const lot = `/lots/${facts.lot_id}/`;
    const permit = `/documents/${facts.permit_id}/`;
    const letter = `/documents/${facts.letter_id}/`;
    await t.step('seller', 'asks the board for a transfer to a new owner on My home', async () => {
      const seller = await t.as('seller', { width: 'phone' });
      await seller.go('/my-home/');
      await seller.see(facts.address);
      await seller.page.locator('main summary', { hasText: 'Request a transfer to a new owner' }).click();
      await seller.submit(
        { settlement_date: inDays(30), name: facts.buyer, reason: 'Under agreement of sale (walk)' },
        { form: 'main form:has(input[name=settlement_date])', button: 'Send to the board' },
      );
      await seller.go('/my-home/');
      await seller.see(facts.buyer);
      await seller.go('/documents/');
      await seller.see(facts.permit);
      await seller.see(facts.letter);
    });
    await t.step('president', 'sees the request on the home with Start the transfer and no Approve', async () => {
      const pres = await t.as('president');
      await pres.go(lot);
      await pres.see(facts.buyer);
      const start = pres.page.locator('main a', { hasText: /Start the transfer/i });
      if (!(await start.count())) fail('no "Start the transfer" on the home page');
      if (await pres.page.locator('main').getByRole('button', { name: /^Approve$/ }).count()) fail('the transfer request offers Approve');
      await pres.click(start.first());
      await pres.see('Transfer');
    });
    await t.step('president', 'records the sale date and the buyer', async () => {
      const pres = t.persons.get('president');
      if (!/\/transfer\/sale\//.test(pres.path)) await pres.go(`${lot}transfer/sale/`);
      const fields = { transfer_date: today() };
      if (await pres.page.locator('main [name=kind]').count()) fields.kind = 'sale';
      if (await pres.page.locator('main [name=contribution_method]').count()) fields.contribution_method = 'charge';
      await pres.submit(fields, { form: 'main form:has([name=transfer_date])', button: /^Continue$/, expectPath: /\/transfer\/owners\// });
      await pres.see('No new owner added yet');
      await pres.submit({ person: String(facts.buyer_id) }, { form: 'main form:has(button[value=add_existing])', button: /^Add$/ });
      await pres.see(facts.buyer, { within: 'main [data-testid=transfer-chosen]' });
      await pres.submit({}, { form: 'main form.flow-nav', button: /^Continue$/, expectPath: /\/transfer\/review\// });
    });
    await t.step('president', 'on the review, ticks the pool permit to go with the home (not the fence letter)', async () => {
      const pres = t.persons.get('president');
      await pres.see('Home documents: choose which go to the new owner');
      await pres.see(facts.permit);
      await pres.see(facts.letter);
      const form = 'main [data-testid=home-documents] form';
      await pres.page.locator(`main input[name=goes][value="${facts.permit_id}"]`).check();
      await pres.page.locator(`main input[name=goes][value="${facts.letter_id}"]`).setChecked(false);
      await pres.submit({}, { form, button: /^Save$/, expectPath: /\/transfer\/review\// });
      if (!(await pres.page.locator(`main input[name=goes][value="${facts.permit_id}"]`).isChecked())) fail('the pool permit is not ticked after saving');
    });
    await t.step('president', 'confirms the transfer', async () => {
      const pres = t.persons.get('president');
      // Mail is checked for a seller who never chose email: the letter needs where they live now.
      const forward = pres.page.locator('main textarea[name^=forward_]');
      for (let i = 0; i < await forward.count(); i += 1) await forward.nth(i).fill('12 Example Street\nSpringfield, PA 19000');
      await pres.submit({}, { form: 'main form:has(input[name=confirm_token])', button: 'Confirm the transfer', expectPath: /\/transfer\/done\// });
      await pres.see(facts.buyer);
      await pres.go(lot);
      await pres.see(facts.buyer);
    });
    await t.step('buyer', 'signs in, has the home and sees only the document that went with it', async () => {
      const buyer = await t.as('buyer', { width: 'phone' });
      await buyer.go('/my-home/');
      await buyer.see(facts.address);
      await buyer.go('/documents/');
      await buyer.see(facts.permit);
      await buyer.notSee(facts.letter);
      await buyer.go(permit);
      await buyer.see(facts.permit);
      await buyer.refused(letter);
    });
    await t.step('seller', 'is a former owner: My home is closed to them, My history shows their time', async () => {
      const seller = t.persons.get('seller');
      await seller.refused('/my-home/');
      await seller.refused(lot);
      await seller.refused(permit);
      await seller.go('/my-history/');
      await seller.see(facts.address);
      await seller.notSee(facts.buyer);
    });
    await t.step('owner3', 'another owner cannot open the home\'s documents', async () => {
      const other = await t.as('owner3');
      await other.refused(permit);
      await other.refused(letter);
      await other.refused(lot);
    });
  },
};
