// draft-motion.js in a real browser (D-MOTION-DRAFT): a click sends the form's words, the draft
// fills the box, Undo puts the old text back. The portal's answer is played by a stub fetch.
const { chromium } = require('playwright');
const assert = require('node:assert');
const path = require('path');

const PAGE = `<form><input name="csrfmiddlewaretoken" value="tok" type="hidden">
  <input name="title" value="Plowing"><textarea name="description">Snow.</textarea>
  <input type="checkbox" name="needs_decision"><input type="checkbox" name="private" checked>
  <textarea id="box" name="motion_text" rows="3">my notes</textarea>
  <div data-draft-motion="box" data-url="/board/agenda/draft-motion/" data-item="7">
    <button type="button" data-draft-style="motion">Draft a motion</button>
    <button type="button" data-draft-style="resolution">Draft a full resolution</button>
    <button type="button" data-draft-undo hidden>Undo</button>
    <p data-draft-status></p></div></form>`;

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.setContent(PAGE);
  await page.evaluate(() => {
    window.sent = [];
    window.answer = { ok: true, motion: 'WHEREAS, a;\n\nBE IT RESOLVED, that b.', blanks: 2, left_out: ['$5'] };
    window.fetch = (url, init) => {
      window.sent.push({ url, token: init.headers['X-CSRFToken'], ...Object.fromEntries(init.body) });
      return Promise.resolve({ json: () => Promise.resolve(window.answer) });
    };
  });
  await page.addScriptTag({ path: path.join(__dirname, '..', '..', '..', 'static', 'js', 'draft-motion.js') });
  const status = page.locator('[data-draft-status]');
  const undo = page.locator('[data-draft-undo]');

  await page.click('[data-draft-style=resolution]');
  await undo.waitFor({ state: 'visible' });
  assert.deepEqual(await page.evaluate(() => window.sent), [{
    url: '/board/agenda/draft-motion/', token: 'tok', style: 'resolution', notes: 'my notes',
    item: '7', title: 'Plowing', description: 'Snow.', private: 'on',
  }]);
  assert.match(await page.inputValue('#box'), /^WHEREAS, a;\n\nBE IT RESOLVED/);
  assert.match(await status.textContent(), /2 blanks.*Not in the draft: \$5\./);
  assert.equal(await page.isChecked('[name=needs_decision]'), true);

  await undo.click();
  assert.equal(await page.inputValue('#box'), 'my notes');
  assert.equal(await undo.isVisible(), false);

  // A refusal keeps the person's text and leaves the buttons usable.
  await page.evaluate(() => { window.answer = { ok: false, error: 'Not now.' }; });
  await page.click('[data-draft-style=motion]');
  await page.waitForFunction(() => document.querySelector('[data-draft-status]').textContent === 'Not now.');
  assert.equal(await page.inputValue('#box'), 'my notes');
  assert.equal(await page.isEnabled('[data-draft-style=motion]'), true);
  await browser.close();
  console.log('OK');
})().catch((err) => { console.error(err); process.exit(1); });
