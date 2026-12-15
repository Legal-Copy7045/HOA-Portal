// The nightly walk's multi-person flows (D201): every flow end to end in a real browser.
//   node regression/flows/run.js <base url> <flow-people.json> <out.json> <shots dir> [--only key,key]
//
// Flows are the regression/flows/*.flow.js modules ({ key, title, order, people, run(t, facts) }),
// run one after another in `order` against the demo site the walkthrough stage serves (after its
// crawl). Each person signs in as themselves in their own browser context (lib.js). A flow passes
// when every step passes; the first failed step stops it, with screenshots (1x) of every person's
// page in <shots dir>/<flow key>/. After each flow, every page its people opened is checked in
// dark mode at 390 px wide with axe-core color-contrast (the dark-mode phone pass).
//
// <out.json>: { seconds, flows: [{ key, title, status, seconds, failed_step, detail, steps, shots }],
//               dark: [{ who, key, path, status, nodes, violations, error }] }
// Progress lines on stderr: "FLOW <key> pass|fail <seconds>s".
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const { Flow, darkPass, scrub } = require('./lib.js');

const args = process.argv.slice(2);
const only = (() => { const i = args.indexOf('--only'); if (i < 0) return null; const v = args.splice(i, 2)[1]; return new Set(v.split(',')); })();
const [base, peopleFile, outFile, shotsDir] = args;
const scene = JSON.parse(fs.readFileSync(peopleFile, 'utf8'));

function load() {
  return fs.readdirSync(__dirname)
    .filter((f) => f.endsWith('.flow.js'))
    .map((f) => require(path.join(__dirname, f)))
    .filter((def) => !only || only.has(def.key))
    .sort((a, b) => (a.order || 99) - (b.order || 99) || a.key.localeCompare(b.key));
}

(async () => {
  const T0 = Date.now();
  const browser = await chromium.launch({ args: ['--no-proxy-server'] });
  const result = { seconds: 0, flows: [], dark: [] };
  const darkSeen = new Set(); // person + page type: each checked once in the night
  for (const def of load()) {
    const facts = (scene.flows || {})[def.key] || {};
    const flow = new Flow({ browser, base, people: scene.people || {}, facts, def, shotsDir });
    const started = Date.now();
    const rec = { key: def.key, title: def.title, status: 'pass', seconds: 0, failed_step: 0, detail: '', steps: flow.steps, shots: flow.shots, layout: flow.layout };
    if (facts.skip) {
      rec.status = 'fail';
      rec.detail = scrub(`the scene could not be set: ${facts.skip}`);
    } else {
      try {
        await def.run(flow, facts);
      } catch (e) {
        rec.status = 'fail';
        const bad = flow.steps.find((s) => s.status === 'fail');
        if (bad) {
          rec.failed_step = bad.n;
          rec.detail = `step ${bad.n} (${bad.who}: ${bad.what}): ${bad.detail}`;
        } else {
          rec.detail = scrub(`${e && e.name}: ${String(e && e.message).split('\n')[0]}`);
          await flow.screenshots(0);
        }
      }
    }
    rec.seconds = Math.round((Date.now() - started) / 1000);
    rec.people = Object.fromEntries([...flow.persons.keys()].map((k) => [k, (scene.people[k] || {}).name || k]));
    // The dark-mode phone pass on the pages this flow's people opened.
    for (const [key, person] of flow.persons) {
      const paths = [...person.visited].filter(([k]) => !darkSeen.has(`${key} ${k}`)).map(([k, p]) => { darkSeen.add(`${key} ${k}`); return p; });
      if (!paths.length) continue;
      try {
        const storageState = await person.ctx.storageState();
        result.dark.push(...await darkPass(browser, { base, storageState, paths, who: `${key} (${def.key})` }));
      } catch (e) { /* a closed context: its pages are not checked */ }
    }
    await flow.close();
    result.flows.push(rec);
    process.stderr.write(`FLOW ${def.key} ${rec.status} ${rec.seconds}s${rec.detail ? ` - ${rec.detail}` : ''}\n`);
    fs.writeFileSync(outFile, JSON.stringify({ ...result, seconds: Math.round((Date.now() - T0) / 1000) }, null, 1));
  }
  await browser.close();
  result.seconds = Math.round((Date.now() - T0) / 1000);
  fs.writeFileSync(outFile, JSON.stringify(result, null, 1));
})().catch((e) => { process.stderr.write(`flows crashed: ${e && e.name}\n`); process.exit(1); });
