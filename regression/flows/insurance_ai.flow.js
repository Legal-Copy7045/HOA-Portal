// Insurance declarations read by AI (D199) with a FAKE answer: the walk's server runs with
// REGRESSION_FAKE_SERVICES=1 (regression/fake_services.py), so the upload is scanned by a fake
// clamd and "Gemini" is answered in the server's own process with a fixed, fictional policy;
// nothing leaves the machine. The manager uploads the declarations page on Record a policy,
// checks the values the reading filled in and records the policy; the reading is the
// uploader's alone (the treasurer gets a 404 on it); the treasurer then reads the recorded
// policy; an owner reaches none of it.
const os = require('os');
const path = require('path');
const fs = require('fs');

const CARRIER = 'Keystone Mutual Insurance (walk)';
const NUMBER = 'GL-WALK-2027-0042';

// A declarations page as a real PNG: drawn in the manager's browser and screenshotted.
async function declarationsPng(person) {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'walk-decl-')), 'declarations.png');
  const page = await person.ctx.newPage();
  await page.setViewportSize({ width: 820, height: 1000 });
  await page.setContent(`<!doctype html><body style="font:16px serif;padding:40px">
    <h1>Commercial General Liability Declarations</h1>
    <p>Company: ${CARRIER}</p><p>Policy number: ${NUMBER}</p>
    <p>Named insured: Oak Creek Farms Homeowners Association</p>
    <p>Policy period: 01/01/2027 to 01/01/2028</p>
    <p>Each occurrence: $1,000,000 &nbsp; General aggregate: $2,000,000 &nbsp; Deductible: $1,000</p>
    <p>Total premium: $4,512.00</p><p>Producer: Brandywine Agency (walk)</p></body>`);
  await page.screenshot({ path: file });
  await page.close();
  return file;
}

module.exports = {
  key: 'insurance_ai',
  title: 'Insurance declarations read by AI (fake answer), recorded and read by the board',
  order: 140,
  people: ['manager', 'treasurer', 'owner'],
  async run(t) {
    let reading = 0;
    let policy = '';

    await t.step('owner', 'cannot open Record a policy', async () => {
      const owner = await t.as('owner');
      await owner.refused('/renewals/policies/new/');
    });

    await t.step('treasurer', 'confirms the Gemini key is on a paid plan (D-AI-PAID-KEY)', async () => {
      const treasurer = await t.as('treasurer');
      await treasurer.go('/ops/costs/');
      if (/Not confirmed/.test(await treasurer.text())) {
        await treasurer.submit({}, { form: '#gemini-plan form', button: 'This key is on a paid Google plan' });
      }
      await treasurer.see('Paid plan confirmed');
    });

    await t.step('manager', 'uploads the declarations page and gets the values filled in', async () => {
      const manager = await t.as('manager');
      const png = await declarationsPng(manager);
      await manager.go('/renewals/policies/new/');
      await manager.see('Upload the declarations page');
      await manager.submit({ file: { file: png } }, { form: 'main form[action$="/renewals/policies/declarations/"]', button: 'Upload and fill in' });
      const text = await manager.text();
      if (/not passed its malware scan|AI is off|not on|Gemini key/i.test(text) && !/Declarations page read/i.test(text)) {
        throw new Error('the page was not read: the walk server needs REGRESSION_FAKE_SERVICES=1 (fake clamd and Gemini)');
      }
      await manager.see('Declarations page read. Check every value before you save.');
      reading = Number(new URL(manager.url).searchParams.get('reading'));
      if (!reading) throw new Error('no reading id on the form after the upload');
      const value = (name) => manager.page.locator(`main form [name="${name}"]`).last().inputValue();
      const expect = { carrier: CARRIER, policy_number: NUMBER, starts_on: '2027-01-01', ends_on: '2028-01-01' };
      for (const [name, want] of Object.entries(expect)) {
        const got = await value(name);
        if (got !== want) throw new Error(`${name} reads "${got}", expected "${want}" from the page`);
      }
      const coverage = (await value('coverage_cents')).replace(/[,$]/g, '');
      if (Number(coverage) !== 1000000) throw new Error(`coverage reads "${coverage}", expected 1,000,000`);
      const premium = (await value('premium_cents')).replace(/[,$]/g, '');
      if (Number(premium) !== 4512) throw new Error(`premium reads "${premium}", expected 4,512.00`);
    });

    await t.step('treasurer', 'cannot open the manager\'s reading (it is the uploader\'s alone)', async () => {
      const treasurer = await t.as('treasurer');
      await treasurer.refused(`/renewals/policies/new/?reading=${reading}`);
    });

    await t.step('manager', 'checks the values and records the policy', async () => {
      const manager = await t.as('manager');
      await manager.submit({}, { form: 'main form:has([name="reading"])', button: 'Record policy', expectPath: /^\/renewals\/policies\/\d+\/$/ });
      policy = new URL(manager.url).pathname;
      await manager.see(CARRIER);
      await manager.see(NUMBER);
    });

    await t.step('treasurer', 'reads the recorded policy with the values from the page', async () => {
      const treasurer = await t.as('treasurer');
      await treasurer.go(policy);
      await treasurer.see(CARRIER);
      await treasurer.see(NUMBER);
      await treasurer.see('4,512');
      await treasurer.see('1,000,000');
    });

    await t.step('owner', 'cannot open the recorded policy', async () => {
      const owner = await t.as('owner');
      await owner.refused(policy);
    });
  },
};
