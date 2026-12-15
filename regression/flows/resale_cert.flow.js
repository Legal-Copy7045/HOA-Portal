// A resale certificate (68 Pa.C.S. § 5407): the selling owner asks for one, the manager starts
// preparing it, answers item 11 for the home, and issues it (signed as the manager); the owner
// sees it issued and opens the PDF. Another owner never reaches it.
const { fail } = require('./lib.js');

async function buttons(person, words) {
  return person.page.locator('main').getByRole('button', { name: words }).count();
}

module.exports = {
  key: 'resale_cert',
  title: 'Resale certificate: owner requests, manager prepares and issues, owner downloads it',
  order: 80,
  people: ['owner4', 'manager', 'owner2'],
  async run(t, facts) {
    let url;
    await t.step('owner4', 'requests a certificate for their home', async () => {
      const owner = await t.as('owner4', { width: 'phone' });
      await owner.go('/resale/');
      const summary = owner.page.locator('main summary', { hasText: 'Request a certificate' });
      if (await summary.count()) await summary.first().click();
      await owner.submit({ requester_name: facts.requester, requester_email: facts.email }, { button: /^Request$/, expectPath: /^\/resale\/\d+\/$/ });
      url = `/resale/${owner.idFrom('/resale/')}/`;
      await owner.see(facts.requester);
      if (await buttons(owner, /Issue/)) fail('the owner has an Issue button');
      await owner.notSee('Preview certificate');
    });
    await t.step('manager', 'starts preparing it', async () => {
      const mgr = await t.as('manager');
      await mgr.go('/resale/');
      await mgr.see(facts.requester);
      await mgr.go(url);
      await mgr.submit({}, { button: /Start preparing/ });
      await mgr.see(/in progress/i);
      await mgr.see('Item 11 for this home');
    });
    await t.step('manager', 'answers item 11 ("None known") and issues the certificate', async () => {
      const mgr = t.persons.get('manager');
      // 0.101.0 (D-NEEDS): items 3, 5, 8, 11 and 14 are answered on each certificate.
      await mgr.submit(
        { unit_conditions_answer: 'none_known', area_gov_answer: 'none_known', hazardous_answer: 'none_known', termination_answer: 'none' },
        { button: /^Save answers$/ },
      );
      await mgr.go(url);
      await mgr.submit({}, { button: /Issue/ });
      await mgr.see(/Issued and signed electronically by/);
      // From 0.107 an issued certificate can be corrected ("Issue a corrected certificate").
      const issueAgain = /^(?!Issue a corrected).*Issue/;
      if (await buttons(mgr, issueAgain)) {
        const names = await mgr.page.locator('main').getByRole('button', { name: issueAgain }).allInnerTexts();
        fail(`the Issue button is still there after issuing (${names.join(', ')})`);
      }
    });
    await t.step('owner4', 'sees it issued and downloads the certificate PDF', async () => {
      const owner = t.persons.get('owner4');
      await owner.go(url);
      await owner.see('Certificate (PDF)');
      await owner.notSee('Item 11 for this home');
      const pdf = await owner.page.request.get(t.base + url + 'certificate.pdf');
      if (pdf.status() !== 200 || !(pdf.headers()['content-type'] || '').startsWith('application/pdf')) {
        fail(`the certificate PDF answered HTTP ${pdf.status()} ${pdf.headers()['content-type'] || ''}`);
      }
    });
    await t.step('owner2', 'another owner cannot open the request, its PDF, or see it listed', async () => {
      const other = await t.as('owner2');
      await other.refused(url);
      await other.refused(url + 'certificate.pdf');
      await other.go('/resale/');
      await other.notSee(facts.requester);
    });
  },
};
