// A live board meeting, end to end (D201; the chair's live meeting D195, QR check-in D196):
// the president chairs from the live page; the treasurer (desktop) checks in on their own
// device, the secretary scans the QR code on the screen share with a phone (counted present,
// lands on the live page), then checks in there to vote; the director is recused on the
// private item about their own home; two owners scan the code on their phones and sign in,
// which checks them in (owner 2026-12-16: no extra tap); the chair adds a walk-in and marks them "Not present"; the meeting ends, the
// minutes are reviewed, approved by the board on their own devices and published; an owner
// reads them, without the executive session.
const { fail, freshCode } = require('./lib.js');
const { readQr, onPhoneFromQr } = require('./qr.js');

module.exports = {
  key: 'live_meeting',
  title: 'Live board meeting: check-in by QR, votes with a recusal, minutes approved and published',
  order: 30,
  people: ['president', 'treasurer', 'secretary', 'director', 'owner', 'owner2', 'owner3', 'manager'],
  async run(t, f) {
    const live = `/meetings/${f.meeting}/live/`;
    const checkin = `/meetings/${f.meeting}/check-in/`;
    const present = `/meetings/${f.meeting}/present/`;
    const meetingPage = `/meetings/${f.meeting}/`;
    let chair; let treasurer; let secretary; let director; let owner; let owner2;
    const bar = (p) => p.text('[data-testid=live-bar]');

    await t.step('president', 'opens the live page and starts the meeting as chair', async () => {
      chair = await t.as('president');
      await chair.go(live);
      await chair.see('Not started');
      await chair.submit({}, { button: 'Start meeting', expectPath: live });
      await chair.see(`Chair: ${chair.name}`);
      await chair.submit({}, { button: "I'm here", expectPath: live });
      if (!/You're checked in/.test(await bar(chair))) fail('the chair is not shown as checked in');
    });

    await t.step('treasurer, director', 'check in on their own devices', async () => {
      treasurer = await t.as('treasurer');
      director = await t.as('director');
      for (const p of [treasurer, director]) {
        await p.go(live);
        await p.see('The chair chooses the next item');
        await p.notSee('End meeting and review minutes');
        await p.submit({}, { button: "I'm here", expectPath: live });
        if (!/You're checked in/.test(await bar(p))) fail(`${p.name} is not shown as checked in`);
      }
    });

    let here;
    // Owner 2026-12-16: board and owners' meetings show the code only on the screen share.
    await t.step('president', 'shows the check-in QR code on the screen share', async () => {
      await chair.go(checkin);
      await chair.see('The check-in code is on the', { within: '[data-testid=checkin-code-note]' });
      if (await chair.page.locator('[data-testid=checkin-code]').count()) fail('the check-in code still shows on the chair\'s Attendance page');
      await chair.go(present);
      await chair.see('Check in', { within: '[data-testid=present-qr]' });
      here = await readQr(chair.page.locator('[data-testid=present-qr] .present-qr-code').first(), t);
      if (!here.startsWith(`/meetings/${f.meeting}/here/`)) fail(`the QR code leads to ${here.replace(/\d+\.[0-9a-f]+/, '{code}')}, not this meeting's check-in`);
    });

    // Owner 2026-12-12: a board member who checks in by QR code is present (Who's here and the
    // quorum) and lands on the live page; voting there still takes "I'm here" on the device.
    await t.step('secretary', 'scans the code on a phone, signs in, lands on the live page and is counted present', async () => {
      secretary = await onPhoneFromQr(t, 'secretary', here, freshCode, live);
      await secretary.see("You're checked in");
      await secretary.see('You\'re counted as present');
      await chair.go(live);
      const row = chair.page.locator('[data-testid=live-attendance-list] li').filter({ hasText: secretary.name }).first();
      if ((await row.getAttribute('data-present')) !== 'yes') fail('the secretary checked in by QR code is not shown as present');
      if (!/Here/.test(await row.innerText())) fail('the secretary\'s row does not say "Here"');
      await secretary.submit({}, { button: "I'm here", expectPath: live });
      if (!/You're checked in/.test(await bar(secretary))) fail('the secretary is not shown as checked in on the phone');
    });

    await t.step('owner', 'scans the code on a phone, signs in and lands on the meeting, checked in', async () => {
      owner = await onPhoneFromQr(t, 'owner', here, freshCode, meetingPage);
      await owner.see("You're checked in");
      await owner.refused(live);
      await owner.refused(checkin);
      await owner.refused(`/meetings/${f.meeting}/minutes/review/`);
    });

    await t.step('owner2', 'scans the code on a phone and signs in, checked in', async () => {
      owner2 = await onPhoneFromQr(t, 'owner2', here, freshCode, meetingPage);
      await owner2.see("You're checked in");
      // A second scan records nothing new.
      await owner2.go(here);
      await owner2.see("You're checked in", { within: '[data-testid=here-done]' });
    });

    await t.step('president', 'adds a walk-in by hand, then marks them "Not present"', async () => {
      const o3 = t.people.owner3.name;
      await chair.go(checkin);
      await chair.see(t.people.owner.name);
      await chair.see(t.people.owner2.name);
      await chair.page.locator('[data-testid=checkin-fix] summary').click();
      const value = await optionFor(chair, '#ck-walkin', o3);
      await chair.submit({ person: value }, { form: chair.page.locator('form').filter({ has: chair.page.locator('#ck-walkin') }), button: 'Add to the attendance', expectPath: checkin });
      await chair.see(o3, { within: '[data-testid=checkin-people]' });
      await chair.page.locator('[data-testid=checkin-fix] summary').click();
      const arrival = await optionFor(chair, '#ck-np', o3);
      await chair.submit({ arrival, reason: 'Added by mistake (walk)' }, { form: chair.page.locator('form').filter({ has: chair.page.locator('#ck-np') }), button: 'Mark not present', expectPath: checkin });
      await chair.see('Marked not present');
      const people = await chair.text('[data-testid=checkin-people]');
      for (const n of [t.people.owner.name, t.people.owner2.name, secretary.name]) if (!people.includes(n)) fail(`${n} is not listed as checked in`);
      if (people.includes(o3)) fail('the walk-in marked not present is still listed');
    });

    await t.step('president', 'discusses the open item and asks the board to approve its motion', async () => {
      await chair.go(live);
      await chair.click(chair.page.getByRole('button', { name: `Discuss ${f.item}` }));
      await chair.page.fill('[data-testid=live-notes]', 'The Clubhouse is free that night.');
      await chair.page.waitForResponse((r) => r.url().includes('/save_item/'), { timeout: 15000 }).catch(() => fail('the notes were not autosaved'));
      await chair.submit({}, { button: 'Ask the board to approve', expectPath: live });
      await chair.see('Vote open');
    });

    await t.step('treasurer, secretary', 'vote on their own devices and see how many voted, never the choices', async () => {
      for (const [p, choice] of [[treasurer, 'For'], [secretary, 'Against']]) {
        await p.go(live);
        await p.see('The chair asks for your vote');
        await p.see('hold it on Tuesday, February 16, 2027');
        await p.submit({}, { form: '[data-testid=live-vote]', button: new RegExp(`^${choice}$`), expectPath: live });
        await p.see(`Your vote: ${choice}`);
      }
      await treasurer.go(live);
      const tally = await treasurer.text('[data-testid=live-tally]');
      if (/Against/.test(tally)) fail('the treasurer sees another member\'s choice while the vote is open');
      await treasurer.see(/2 of \d+ voted/);
    });

    await t.step('president', 'votes, closes the vote and sees the result', async () => {
      await chair.go(live);
      if (!(await chair.page.locator('[data-testid=live-vote]').count())) {
        const card = (await chair.page.locator('[data-testid=live-vote-card]').count()) ? await chair.text('[data-testid=live-vote-card]') : '(no vote card)';
        fail(`the chair has no vote buttons; bar: "${(await bar(chair)).slice(0, 120)}"; session set by: ${chair.sessionTrail()}; card: "${card.replace(/\s+/g, ' ').slice(0, 200)}"`);
      }
      await chair.submit({}, { form: '[data-testid=live-vote]', button: /^For$/, expectPath: live });
      await chair.submit({}, { button: 'Close the vote', expectPath: live });
      await chair.see('Vote closed');
      const results = await chair.text('[data-testid=live-results]');
      if (!/For 2, against 1/.test(results)) fail(`the result reads "${results.slice(0, 160)}", expected For 2, against 1`);
      // Owner 2026-12-12: a closed item shows its result, not the motion box and item buttons.
      await chair.see('Vote closed: Adopted', { within: '[data-testid=live-current]' });
      for (const name of ['Ask the board to approve', 'Table to next meeting', 'No action needed']) {
        if (await chair.page.locator('[data-testid=live-current]').getByRole('button', { name }).count()) fail(`"${name}" still shows after the vote closed`);
      }
    });

    await t.step('president', "starts the executive session and asks for a vote on the director's own home", async () => {
      await chair.submit({}, { button: 'Start the executive session', expectPath: live });
      await chair.see('Board only');
      await chair.click(chair.page.getByRole('button', { name: `Discuss ${f.own}` }));
      await chair.submit({}, { button: 'Ask the board to approve', expectPath: live });
    });

    await t.step('director', 'is recused on their own home: no vote buttons', async () => {
      await director.go(live);
      await director.see("You're recused");
      if (await director.page.locator('[data-testid=live-vote]').count()) fail('the recused director has vote buttons');
    });

    await t.step('owner', 'watching the meeting sees "Executive session", never the private item', async () => {
      await owner.go(`/meetings/${f.meeting}/watch/`);
      await owner.notSee(f.own);
      await owner.notSee('fence');
    });

    await t.step('treasurer, president', 'vote on the private item; the chair closes the vote and ends the executive session', async () => {
      await treasurer.go(live);
      await treasurer.submit({}, { form: '[data-testid=live-vote]', button: /^For$/, expectPath: live });
      await chair.go(live);
      if (!(await chair.page.locator('[data-testid=live-vote]').count())) {
        const card = (await chair.page.locator('[data-testid=live-vote-card]').count()) ? await chair.text('[data-testid=live-vote-card]') : '(no vote card)';
        fail(`the chair has no vote buttons; bar: "${(await bar(chair)).slice(0, 120)}"; session set by: ${chair.sessionTrail()}; card: "${card.replace(/\s+/g, ' ').slice(0, 200)}"`);
      }
      await chair.submit({}, { form: '[data-testid=live-vote]', button: /^For$/, expectPath: live });
      await chair.submit({}, { button: 'Close the vote', expectPath: live });
      await chair.submit({}, { button: 'End the executive session', expectPath: live });
    });

    await t.step('president', 'ends the meeting and reviews the assembled minutes', async () => {
      await chair.submit({}, { button: 'End meeting and review minutes', expectPath: `/meetings/${f.meeting}/minutes/review/` });
      const text = await chair.page.inputValue('[data-testid=minutes-text]');
      for (const part of ['Called to order', t.people.owner.name, t.people.owner2.name, f.item, 'The Clubhouse is free that night.', 'Adjourned']) {
        if (!text.includes(part)) fail(`the minutes do not include "${part}"`);
      }
      if (text.includes(f.own)) fail('the open minutes include the private item');
      if (text.includes(t.people.owner3.name)) fail('the minutes list the walk-in marked not present');
      await chair.submit({ mode: 'now' }, { button: 'Send to the board for approval' });
      await chair.see('each board member approves on their own device');
    });

    await t.step('manager', 'reads the live page but cannot approve the minutes', async () => {
      const manager = await t.as('manager');
      await manager.go(live);
      await manager.notSee('End meeting and review minutes');
      await manager.refused(`/meetings/${f.meeting}/minutes/review/`);
    });

    await t.step('president, treasurer, secretary, director', 'approve the minutes on their own devices until they are published', async () => {
      const review = `/meetings/${f.meeting}/minutes/review/`;
      for (const p of [chair, treasurer, secretary, director]) {
        await p.go(review);
        if (/Approved and published/.test(await p.text('[data-testid=minutes-approve]'))) break;
        await p.submit({}, { button: 'Approve these minutes', expectPath: review });
      }
      await chair.go(review);
      await chair.see('Approved and published');
    });

    await t.step('owner', 'reads the published minutes, without the executive session', async () => {
      await chair.go(`/meetings/${f.meeting}/minutes/review/`);
      const doc = await chair.href('open in Documents');
      await owner.go(doc);
      await owner.see(f.title);
      await owner.notSee(f.own);
      await owner.notSee('Executive session notes');
    });
  },
};

// The value of the option in `select` whose words include `name`.
async function optionFor(person, select, name) {
  const options = await person.page.locator(`${select} option`).evaluateAll((os) => os.map((o) => [o.value, o.textContent]));
  const hit = options.find(([, label]) => label.includes(name));
  if (!hit) fail(`"${name}" is not offered in ${select}`);
  return hit[0];
}
