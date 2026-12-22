// draft-motion.js in a real browser (D-MOTION-DRAFT): a click sends the form's words, the draft
// fills the box, Undo puts the old text back. The portal's answer is played by a stub fetch.
const { chromium } = require('playwright');
const assert = require('node:assert');
const path = require('path');

const PAGE = `<form><input name="csrfmiddlewaretoken" value="tok" type="hidden">
  <input name="title" value="Plowing"><textarea name="description">Snow.</textarea>
  <input type="checkbox" name="needs_decision"><input type="checkbox" name="private" checked>
  <textarea id="box" name="motion_text" rows="3">my notes</textarea>
  <div data-draft-motion="box" data-url="/board/agenda/draft-motion/" data-item="7" data-no-blanks>
    <select data-draft-wording><option value="plain">Plain</option><option value="traditional">Traditional</option></select>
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
    url: '/board/agenda/draft-motion/', token: 'tok', style: 'resolution', wording: 'plain', notes: 'my notes',
    item: '7', title: 'Plowing', description: 'Snow.', private: 'on',
  }]);
  assert.match(await page.inputValue('#box'), /^WHEREAS, a;\n\nBE IT RESOLVED/);
  assert.match(await status.textContent(), /2 blanks.*Not in the draft: \$5\./);
  assert.equal(await page.isChecked('[name=needs_decision]'), true);

  await undo.click();
  assert.equal(await page.inputValue('#box'), 'my notes');
  assert.equal(await undo.isVisible(), false);
  assert.equal(await page.isChecked('[name=needs_decision]'), false);

  // Two drafts, two steps back: the person's own words are never lost.
  for (const style of ['motion', 'resolution']) {
    await page.click(`[data-draft-style=${style}]`);
    await page.waitForFunction(() => /^Draft ready/.test(document.querySelector('[data-draft-status]').textContent));
    await page.evaluate(() => { window.answer.motion += ' again'; });
  }
  await undo.click();
  assert.match(await page.inputValue('#box'), /that b\.$/);
  await undo.click();
  assert.equal(await page.inputValue('#box'), 'my notes');

  await page.selectOption('[data-draft-wording]', 'traditional');
  await page.click('[data-draft-style=motion]');
  await undo.waitFor({ state: 'visible' });
  assert.equal(await page.evaluate(() => window.sent.at(-1).wording), 'traditional');
  await undo.click();

  // A blank stops the form before it is sent.
  await page.evaluate(() => {
    window.went = 0;
    document.querySelector('form').addEventListener('submit', (e) => { e.preventDefault(); window.went += 1; });
  });
  await page.fill('#box', 'pay [fill in: amount]');
  await page.evaluate(() => document.querySelector('form').requestSubmit());
  assert.match(await status.textContent(), /Fill in the blanks.*\[fill in: amount\]/);
  await page.fill('#box', 'my notes');
  await page.evaluate(() => document.querySelector('form').requestSubmit());
  assert.equal(await page.evaluate(() => window.went), 1);

  // A refusal keeps the person's text and leaves the buttons usable.
  await page.evaluate(() => { window.answer = { ok: false, error: 'Not now.' }; });
  await page.click('[data-draft-style=motion]');
  await page.waitForFunction(() => document.querySelector('[data-draft-status]').textContent === 'Not now.');
  assert.equal(await page.inputValue('#box'), 'my notes');
  assert.equal(await page.isEnabled('[data-draft-style=motion]'), true);
  await browser.close();
  console.log('OK');
})().catch((err) => { console.error(err); process.exit(1); });
