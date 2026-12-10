// Upload retry: an owner reports a problem on My requests and adds a photo. The first file is
// refused (named .jpg, but its contents are text: the file checks read the first bytes, not
// the name), the owner sees why beside the upload and nothing is stored; the retry with a real
// picture is accepted. The manager opens the request and the photo; another owner reaches
// neither.
const fs = require('fs');
const os = require('os');
const path = require('path');
const { fail } = require('./lib.js');

module.exports = {
  key: 'upload_retry',
  title: 'Upload retry: a refused photo, then a good one, seen by the manager only',
  order: 50,
  people: ['owner3', 'manager', 'owner2'],
  async run(t, facts) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'walk-upload-'));
    const bad = path.join(dir, 'fence-photo.jpg');
    const good = path.join(dir, 'fence-board.png');
    fs.writeFileSync(bad, 'This is a note, not a picture (walk).\n');
    let url;
    let fileUrl;
    try {
      await t.step('owner3', 'reports the problem on My requests', async () => {
        const owner = await t.as('owner3', { width: 'phone' });
        // A real picture of a page, taken in the browser (fictional content, no metadata).
        await owner.page.setContent('<p style="font:40px sans-serif">Fence board (walk)</p>');
        fs.writeFileSync(good, await owner.page.screenshot({ type: 'png', clip: { x: 0, y: 0, width: 300, height: 120 } }));
        await owner.go('/requests/?mine=1');
        await owner.page.locator('main [data-testid=ask-the-board]').click();
        await owner.page.locator('main form:has([name=subject])').waitFor({ state: 'visible' });
        await owner.submit(
          { request_type: 'maintenance', subject: facts.subject, description: 'One board on the trail fence is loose.' },
          { form: 'main form:has([name=subject])', button: 'Send to the board', expectPath: /^\/requests\/\d+\/$/ },
        );
        url = `/requests/${owner.idFrom('/requests/')}/`;
        await owner.see(facts.subject);
      });
      await t.step('owner3', 'adds a file that is not a picture: refused, with the reason', async () => {
        const owner = t.persons.get('owner3');
        await owner.submit({ photos: { file: bad } }, { form: 'main form:has([name=photos])', button: /^Add$/ });
        await owner.see("The file's contents do not match its type", { within: 'body' });
        await owner.notSee('File added', { within: 'body' });
        if (await owner.page.locator('main a[href*="/files/"]').count()) fail('a refused file is listed on the request');
      });
      await t.step('owner3', 'tries again with a real picture: accepted and listed', async () => {
        const owner = t.persons.get('owner3');
        await owner.submit({ photos: { file: good } }, { form: 'main form:has([name=photos])', button: /^Add$/ });
        await owner.see('File added', { within: 'body' });
        await owner.notSee("The file's contents do not match its type", { within: 'body' });
        const link = owner.page.locator('main a', { hasText: 'fence-board' });
        if ((await link.count()) !== 1) fail(`the picture is listed ${await link.count()} times, expected once`);
        fileUrl = new URL(await link.getAttribute('href'), owner.url).pathname;
      });
      await t.step('manager', 'opens the request and the picture', async () => {
        const mgr = await t.as('manager');
        await mgr.go(url);
        await mgr.see(facts.subject);
        await mgr.see('fence-board');
        await mgr.notSee('fence-photo');
        const resp = await mgr.page.request.get(t.base + fileUrl);
        const type = resp.headers()['content-type'] || '';
        if (resp.status() !== 200 || !type.startsWith('image/png')) fail(`the picture answered HTTP ${resp.status()} ${type}`);
      });
      await t.step('owner2', 'another owner reaches neither the request nor the picture', async () => {
        const other = await t.as('owner2');
        await other.refused(url);
        const resp = await other.page.request.get(t.base + fileUrl);
        if (resp.status() !== 404 && resp.status() !== 403) fail(`another owner opened the picture (HTTP ${resp.status()})`);
      });
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  },
};
