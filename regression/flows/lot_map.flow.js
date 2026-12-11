// The lot map on the Neighbor directory (0.92.0; walked from 0.98.0): an owner on a desktop
// opens the lightbox, sees the named streets, points at their own home and gets its card; an
// owner on a phone taps a lot and its card stays in the panel; the map shows an email only
// where the directory does. Without script the button opens the map as a page (?map=1).
const { fail } = require('./lib.js');

module.exports = {
  key: 'lot_map',
  title: 'Lot map: hover on a desktop, tap on a phone, the map page without the lightbox',
  order: 190,
  people: ['owner', 'owner2'],
  async run(t, facts) {
    await t.step('owner', 'opens the lot map and points at their own home on a desktop', async () => {
      const owner = await t.as('owner');
      await owner.go('/directory/');
      const page = owner.page;
      await page.locator('main [data-testid=lot-map-open]').click();
      const dialog = page.locator('dialog#lot-map-dialog');
      await dialog.waitFor({ state: 'visible', timeout: 10000 }).catch(() => fail('the lot map lightbox did not open'));
      for (const street of facts.streets) {
        if (!(await dialog.locator('.lot-map-street-name', { hasText: street }).count())) fail(`the map does not name ${street}`);
      }
      const mine = dialog.locator('.lot-map-lot.is-mine').first();
      if (!(await mine.count())) fail('the owner\'s own home is not outlined on the map');
      await mine.hover();
      const tip = dialog.locator('[data-lot-tip]');
      await tip.waitFor({ state: 'visible', timeout: 5000 }).catch(() => fail('pointing at a lot shows no card'));
      if (!/Your home/.test(await tip.innerText())) fail('the card for the owner\'s own home does not say "Your home"');
      await dialog.locator('[data-lot-map-close]').click();
      await dialog.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => fail('Close does not close the lot map'));
    });
    await t.step('owner2', 'taps a lot on a phone and its card stays in the panel', async () => {
      const owner = await t.as('owner2', { width: 'phone' });
      await owner.go('/directory/');
      const page = owner.page;
      await page.locator('main [data-testid=lot-map-open]').click();
      const dialog = page.locator('dialog#lot-map-dialog');
      await dialog.waitFor({ state: 'visible', timeout: 10000 }).catch(() => fail('the lot map lightbox did not open on a phone'));
      const lot = dialog.locator('.lot-map-lot').nth(facts.tap_index);
      await lot.scrollIntoViewIfNeeded();
      await lot.tap();
      const panel = dialog.locator('[data-lot-panel]');
      const text = await panel.innerText();
      if (!/Lot \d+/.test(text)) fail(`after a tap the panel shows no lot ("${text.slice(0, 80)}")`);
      // Email only for owners listed in the directory: whatever the panel shows, the
      // directory's own list must show too.
      for (const mail of await panel.locator('a[href^="mailto:"]').allInnerTexts()) {
        await owner.go('/directory/');
        await owner.see(mail);
      }
    });
    await t.step('owner2', 'the map opens as a page without the lightbox (?map=1)', async () => {
      const owner = t.persons.get('owner2');
      await owner.go('/directory/?map=1');
      if (!(await owner.page.locator('main [data-testid=lot-map-svg]').count())) fail('?map=1 shows no map');
      await owner.see('Every home on the map');
    });
    await t.step('owner', 'an owner cannot name the streets (the board\'s Settings page)', async () => {
      const owner = t.persons.get('owner');
      await owner.refused('/board/lot-map/');
      await owner.go('/directory/');
      await owner.notSee('Name the streets');
    });
  },
};
