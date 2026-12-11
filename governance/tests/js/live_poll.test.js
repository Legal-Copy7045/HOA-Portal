// Unit tests for static/js/live-poll.js's dirty check (0.90.0, D195): the
// live page must never swap a region while a field in it is being edited.
// Run with `node --test` (governance/tests/test_live_poll_js.py runs it).
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");

const poll = require(path.join(__dirname, "..", "..", "..", "static", "js", "live-poll.js"));

function el(tag, props) {
  const attrs = Object.assign({}, (props && props.attrs) || {});
  return Object.assign(
    {
      tagName: tag,
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      setAttribute: (k, v) => { attrs[k] = String(v); },
    },
    props || {}
  );
}

function region(list) {
  return { querySelectorAll: () => list, contains: (x) => list.includes(x) };
}

test("a textarea is dirty only when its value differs from its default", () => {
  assert.equal(poll.fieldDirty(el("TEXTAREA", { value: "a", defaultValue: "a" })), false);
  assert.equal(poll.fieldDirty(el("TEXTAREA", { value: "ab", defaultValue: "a" })), true);
  assert.equal(poll.fieldDirty(el("TEXTAREA", { value: "", defaultValue: "" })), false);
});

test("text inputs compare value and default; buttons and hidden fields never count", () => {
  assert.equal(poll.fieldDirty(el("INPUT", { type: "text", value: "x", defaultValue: "" })), true);
  assert.equal(poll.fieldDirty(el("INPUT", { type: "date", value: "", defaultValue: "" })), false);
  assert.equal(poll.fieldDirty(el("INPUT", { type: "hidden", value: "1", defaultValue: "2" })), false);
  assert.equal(poll.fieldDirty(el("INPUT", { type: "submit", value: "Go", defaultValue: "" })), false);
});

test("checkboxes and radios compare checked with their default", () => {
  assert.equal(poll.fieldDirty(el("INPUT", { type: "checkbox", checked: true, defaultChecked: false })), true);
  assert.equal(poll.fieldDirty(el("INPUT", { type: "checkbox", checked: true, defaultChecked: true })), false);
  assert.equal(poll.fieldDirty(el("INPUT", { type: "radio", checked: false, defaultChecked: true })), true);
});

test("a select is dirty when its choice moved from the default", () => {
  const opts = (sel, def) => sel.map((s, i) => ({ selected: s, defaultSelected: def[i] }));
  assert.equal(poll.fieldDirty(el("SELECT", { options: opts([true, false], [true, false]) })), false);
  assert.equal(poll.fieldDirty(el("SELECT", { options: opts([false, true], [true, false]) })), true);
  // No default marked: the first option is the default of a single choice.
  assert.equal(poll.fieldDirty(el("SELECT", { options: opts([true, false], [false, false]) })), false);
  assert.equal(poll.fieldDirty(el("SELECT", { options: opts([false, true], [false, false]) })), true);
  assert.equal(
    poll.fieldDirty(el("SELECT", { multiple: true, options: opts([false, false], [false, false]) })),
    false
  );
});

test("a contenteditable counts once edited", () => {
  const div = el("DIV", { isContentEditable: true });
  assert.equal(poll.fieldDirty(div), false);
  div.setAttribute("data-live-edited", "1");
  assert.equal(poll.fieldDirty(div), true);
  assert.equal(poll.fieldDirty(el("DIV", { attrs: { contenteditable: "true", "data-live-edited": "1" } })), true);
});

test("the region is busy while dirty, focused or composing", () => {
  const clean = el("TEXTAREA", { value: "a", defaultValue: "a" });
  const r = region([clean]);
  const doc = { activeElement: null };
  assert.equal(poll.busy(r, doc, false), false);
  assert.equal(poll.busy(r, doc, true), true, "mid IME composition");
  doc.activeElement = clean;
  assert.equal(poll.busy(r, doc, false), true, "a field in the region has the focus");
  doc.activeElement = el("BUTTON");
  assert.equal(poll.busy(r, doc, false), false, "a focused button is not editing");
  clean.value = "ab";
  assert.equal(poll.isDirty(r), true);
  assert.equal(poll.busy(r, doc, false), true);
  clean.value = "a";
  assert.equal(poll.busy(r, doc, false), false, "cleared back to the default: updates resume");
});

test("the hash tells an unchanged page from a changed one", () => {
  assert.equal(poll.hash("<p>a</p>"), poll.hash("<p>a</p>"));
  assert.notEqual(poll.hash("<p>a</p>"), poll.hash("<p>b</p>"));
  assert.match(poll.hash(""), /^[0-9a-f]{8}$/);
});

test("a refresh still on its way is never doubled (0.96.0)", async () => {
  const live = {
    getAttribute: (k) => ({ "data-live-url": "/meetings/1/live/?part=1", "data-live-every": "3" })[k] || null,
    parentNode: { insertBefore: () => {} },
    addEventListener: () => {},
    querySelectorAll: () => [],
    contains: () => false,
  };
  const doc = {
    hidden: false,
    activeElement: null,
    querySelectorAll: () => [live],
    createElement: () => ({ setAttribute: () => {} }),
  };
  let ticks = null;
  const answers = [];
  const win = {
    setInterval: (fn) => { ticks = fn; },
    fetch: () => new Promise((resolve) => { answers.push(resolve); }),
  };
  poll.start(doc, win);
  ticks();
  ticks();
  ticks();
  assert.equal(answers.length, 1, "one request while the first is on its way");
  answers[0]({ ok: false });
  await new Promise((r) => setTimeout(r, 0));
  ticks();
  assert.equal(answers.length, 2, "the next refresh goes once the first is back");
});

test("a refresh that never answers is given up, so refreshes go on (0.96.0 review)", async () => {
  const live = {
    getAttribute: (k) => ({ "data-live-url": "/meetings/1/live/?part=1", "data-live-every": "3" })[k] || null,
    parentNode: { insertBefore: () => {} },
    addEventListener: () => {},
    querySelectorAll: () => [],
    contains: () => false,
  };
  const doc = {
    hidden: false,
    activeElement: null,
    querySelectorAll: () => [live],
    createElement: () => ({ setAttribute: () => {} }),
  };
  let ticks = null;
  let timeouts = [];
  let calls = 0;
  const win = {
    AbortController,
    setInterval: (fn) => { ticks = fn; },
    setTimeout: (fn, ms) => { timeouts.push({ fn, ms }); return timeouts.length; },
    clearTimeout: () => {},
    fetch: (_url, opts) => new Promise((_resolve, reject) => {
      calls += 1;
      opts.signal.addEventListener("abort", () => reject(new Error("aborted")));
    }),
  };
  poll.start(doc, win);
  ticks();
  ticks();
  assert.equal(calls, 1, "still on its way");
  assert.equal(timeouts.length, 1);
  assert.equal(timeouts[0].ms, 15000);
  timeouts[0].fn();
  await new Promise((r) => setTimeout(r, 0));
  ticks();
  assert.equal(calls, 2, "after giving up, the next refresh goes");
});
