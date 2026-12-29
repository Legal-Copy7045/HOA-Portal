// Page stage, part 2: passkey sign-in end to end with Chromium's virtual
// authenticator (password + app code, add a passkey, sign out, sign in with it).
//   node regression/passkey.js <base url on localhost> <user.json> <totp command>
// Prints one JSON result line per check.
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');
const fs = require('fs');
const [base, userFile, totpCmd] = process.argv.slice(2);
const u = JSON.parse(fs.readFileSync(userFile, 'utf8'));
// No shell (Aikido 0.117): the command's words and the secret go as arguments.
const [totpExe, ...totpArgs] = totpCmd.trim().split(/\s+/);
const code = () => execFileSync(totpExe, [...totpArgs, u.secret]).toString().trim().split('\n').pop();
const report = (check, ok, detail = '') =>
  console.log(JSON.stringify({ check: `passkey: ${check}`, status: ok ? 'pass' : 'fail', detail }));
(async () => {
  const browser = await chromium.launch({ args: ['--no-proxy-server'] });
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const auth = await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  // 1. Password + authenticator app.
  await page.goto(base + '/accounts/login/');
  // D-OWNER-SETUP: the password is folded under "Other sign-in options".
  await page.evaluate(() => document.querySelectorAll('details.signin-password').forEach((d) => { d.open = true; }));
  await page.fill('input[name=login]', u.email);
  await page.fill('input[name=password]', u.password);
  await page.click('#password_sign_in');
  await page.waitForURL(/2fa\/authenticate/);
  await page.fill('input[name=code]', code());
  await page.click('button[type=submit]');
  await page.waitForURL(base + '/');
  report('signs in with password and authenticator app', true);
  // 2. Add a passkey.
  await page.goto(base + '/accounts/2fa/webauthn/add/?passwordless=1');
  if (page.url().includes('reauthenticate')) {
    await page.fill('input[name=password]', u.password);
    // D-SIGNIN-EASY: the "Sign in faster on this device?" prompt (Not now) also sits in main.
    await Promise.all([page.waitForNavigation(), page.click('form[action*="reauthenticate"] button[type=submit]')]);
  }
  const before = (await cdp.send('WebAuthn.getCredentials', { authenticatorId: auth.authenticatorId })).credentials.length;
  const name = await page.$('input[name=name]');
  if (name) await name.fill('E2E key');
  const pw = await page.$('input[name=passwordless]');
  if (pw && !(await pw.isChecked())) await pw.check();
  await Promise.all([page.waitForNavigation({ timeout: 15000 }), page.click('#mfa_webauthn_add')]);
  const after = (await cdp.send('WebAuthn.getCredentials', { authenticatorId: auth.authenticatorId })).credentials.length;
  report('adds a passkey', after === before + 1, `credentials ${before} -> ${after}`);
  // 3. Sign out, then sign in with the passkey only. The sign-in page offers the passkey as
  // soon as it opens, so the virtual key stops answering before the sign-out leads there.
  const answers = (enabled) => cdp.send('WebAuthn.setAutomaticPresenceSimulation', { authenticatorId: auth.authenticatorId, enabled });
  await answers(false);
  await page.goto(base + '/accounts/logout/');
  await Promise.all([page.waitForNavigation(), page.click('form[action*="logout"] button[type=submit]')]);
  // The dashboard greets by first name since 0.64.0 ("Hello, Passkey" / "Welcome back, Passkey").
  const signedIn = async (check) => {
    const final = new URL(page.url()).pathname;
    const greeting = await page.textContent('h1').catch(() => '');
    report(check, final === '/' && /Passkey/.test(greeting), final);
  };
  // D-PASSKEY-FIRST: nobody touches the browser's offer, so the page just waits; typing an
  // email ends the offer, and the button still works after that.
  await page.goto(base + '/accounts/login/');
  await page.waitForFunction(() => document.activeElement && document.activeElement.id === 'id_login', null, { timeout: 15000 });
  await page.keyboard.type(u.email);
  report('an unanswered passkey offer leaves the email box ready to type in',
    new URL(page.url()).pathname === '/accounts/login/' && (await page.inputValue('#id_login')) === u.email
      && !(await page.isVisible('[data-passkey-missing]')));
  await answers(true);
  await Promise.all([page.waitForNavigation({ timeout: 15000 }), page.click('#passkey_login')]);
  await signedIn('signs in with the passkey alone');
  // 4. The browser's own offer, without the button (the virtual key answers it at once).
  await page.goto(base + '/accounts/logout/');
  await Promise.all([page.waitForNavigation(), page.click('form[action*="logout"] button[type=submit]')]);
  await page.goto(base + '/accounts/login/').catch(() => {});
  await page.waitForURL(base + '/', { timeout: 15000 });
  await signedIn('signs in from the passkey the browser offers, without the button');
  report('no console errors during passkey flows', errors.length === 0, errors.join(' | '));
  await browser.close();
})().catch((e) => { report('flow completed', false, e.message.split('\n')[0]); process.exit(1); });
