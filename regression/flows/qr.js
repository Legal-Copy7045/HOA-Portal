// Reading a meeting's check-in QR code the way a phone does (D196, D201): the code on the
// chair's screen is captured and decoded (zxing-cpp, already a portal dependency for paper ARC
// forms), and its link is opened in a signed-out phone browser, which signs in and lands back
// on the meeting's "I'm here" page. Only the link's path is used: the code names the portal's
// public address, the walk serves the demo site locally.
const { execFileSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { fail } = require('./lib.js');

const ROOT = path.resolve(__dirname, '..', '..');
const PY = process.env.WALK_PYTHON || (fs.existsSync(path.join(ROOT, '.venv', 'bin', 'python')) ? path.join(ROOT, '.venv', 'bin', 'python') : 'python3');
const DECODE = [
  'import sys, zxingcpp',
  'from PIL import Image, ImageOps',
  'image = ImageOps.expand(Image.open(sys.argv[1]).convert("L"), border=40, fill=255)',
  'found = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)',
  'print(found[0].text if found else "")',
].join('\n');

// The path the QR code on screen leads to (decoded from a picture of it).
async function readQr(locator, t) {
  if (!(await locator.count())) fail('no QR code on the screen');
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'walk-qr-')), 'code.png');
  try {
    await locator.screenshot({ path: file });
    const text = execFileSync(PY, ['-I', '-c', DECODE, file], { encoding: 'utf8' }).trim();
    if (!text) fail('the QR code on the screen could not be read');
    const u = new URL(text);
    return u.pathname + u.search;
  } finally {
    fs.rmSync(path.dirname(file), { recursive: true, force: true });
  }
}

// A signed-out phone opens the QR code's link, signs in (password, then the authenticator
// app) and is checked in by that page on its own (owner 2026-12-16: no extra tap), landing
// on `landsOn` (the live page for the board, the meeting's page for others). Returns the person.
async function onPhoneFromQr(t, key, link, freshCode, landsOn) {
  const p = await t.stranger(key, { width: 'phone' });
  const page = p.page;
  await page.goto(t.base + link, { waitUntil: 'load' });
  if (!/\/accounts\/login\//.test(page.url())) fail(`a signed-out phone opened the code without signing in (${new URL(page.url()).pathname.replace(/\d+\.[0-9a-f]+/, '{code}')})`);
  // D-OWNER-SETUP: the password is folded under "Use a password instead".
  await page.evaluate(() => document.querySelectorAll('details.signin-password').forEach((d) => { d.open = true; }));
  await page.fill('input[name=login]', p.creds.email);
  await page.fill('input[name=password]', p.creds.password);
  await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click('form[action$="/login/"] button[type=submit]')]);
  if (/2fa\/authenticate/.test(page.url())) {
    await page.fill('input[name=code]', await freshCode(p.creds.secret));
    await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click('main button[type=submit]')]);
  }
  if (landsOn) {
    await page.waitForURL((u) => u.pathname === landsOn, { timeout: 15000 }).catch(() => fail(`after signing in, ${p.name} was not checked in and taken to ${landsOn.replace(/\/\d+\//, '/{id}/')} (on ${new URL(page.url()).pathname.replace(/\d+\.[0-9a-f]+/, '{code}')})`));
    await page.waitForLoadState('load');
  } else if (new URL(page.url()).pathname !== link.split('?')[0]) fail(`after signing in, ${p.name} is not back on the check-in page`);
  p.note();
  return p;
}

module.exports = { readQr, onPhoneFromQr };
