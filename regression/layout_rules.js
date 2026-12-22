// Layout rules learned from the owner's own reports (0.110, owner 2026-12-14: "How do we get to
// a place where these UI elements don't keep reoccurring, or that I don't have to keep finding
// them and reporting them?"). Each rule names the report it comes from; the corpus of those
// reports, rebuilt as small pages, is regression/tests/test_reported_layouts.py, so a rule that
// stops catching its report fails the unit stage. Run in the page (page.evaluate(rule, args));
// every function is self-contained because Playwright serializes it.
//
// The walkthrough runs them on every page it opens (desktop and phone, light and dark) and on
// every page a multi-person flow lands on (so pages in states the crawl never sees, such as an
// ARC request waiting on a township permit or a live meeting with people checked in, are
// checked too). One call, `allLayoutRules`, returns every finding by rule.

// --- squeezed: words broken letter by letter ---------------------------------------------------
// Report 2026-12-12 (live meeting, Who's here): "Test BoardMember" was squeezed into a column a
// few letters wide beside "Checked in on their own device" and broke as "Test / Boa / rdM / em /
// ber". A word broken over lines because its box is too narrow (not a long address or code that
// is allowed to break) is a squeezed column.
function squeezed() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const seen = new Set();
  const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n && found.length < 20; n = walker.nextNode()) {
    const text = n.textContent;
    if (!text || text.trim().length < 4) continue;
    const el = n.parentElement;
    if (!el || seen.has(el) || el.closest('pre, code, textarea, .sr-only, script, style, svg, .break-ok')) continue;
    if (el.closest('details:not([open])') && !el.closest('summary')) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    // A word that breaks is one whose letters land on more than one line.
    const re = /[A-Za-z]{4,}/g;
    let m;
    while ((m = re.exec(text))) {
      // Long tokens (an email address, a file name, a URL) may wrap where they must.
      const word = m[0];
      const around = text.slice(Math.max(0, m.index - 1), m.index + word.length + 1);
      if (/[@/._\\]/.test(around) || word.length > 24) continue;
      const range = document.createRange();
      range.setStart(n, m.index);
      range.setEnd(n, m.index + word.length);
      const tops = new Set([...range.getClientRects()].filter((r) => r.width > 0).map((r) => Math.round(r.top)));
      if (tops.size > 1) {
        seen.add(el);
        const box = el.getBoundingClientRect();
        found.push(`"${word}" breaks over ${tops.size} lines in a ${Math.round(box.width)}px-wide ${el.tagName.toLowerCase()}: the column is squeezed`);
        break;
      }
    }
  }
  return found;
}

// --- fieldRows: fields side by side whose boxes do not line up ---------------------------------
// Report 2026-12-13 (setup wizard, Insurance requirements): when "Do the governing documents or
// the board set insurance minimums?" wrapped onto two lines, its select sat lower than the
// Citation box beside it. Fields laid out side by side in one row must start their inputs at
// one height.
function fieldRows() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (el.closest('details:not([open])') && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const CONTROL = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]), select, textarea';
  // Each field: the nearest wrapper of a label and its control.
  const fields = [];
  for (const c of main.querySelectorAll(CONTROL)) {
    if (!shown(c)) continue;
    let w = c.parentElement;
    while (w && w !== main && !w.querySelector('label')) w = w.parentElement;
    if (!w || w === main || w.tagName === 'FORM') continue;
    // A field is one label and one control: a wrapper holding several controls is a section,
    // not a field (0.110 walk: a whole sidebar counted as one field beside itself).
    if ([...w.querySelectorAll(CONTROL)].filter(shown).length !== 1) continue;
    const label = w.querySelector('label');
    if (!label || !shown(label)) continue;
    const lr = label.getBoundingClientRect();
    const cr = c.getBoundingClientRect();
    if (lr.bottom > cr.top + 2) continue; // label beside the control, not above it
    fields.push({ w, c, cr });
  }
  // Fields that sit side by side (their wrappers overlap vertically, not horizontally) and share
  // a parent row should have their controls at one top.
  const byParent = new Map();
  for (const f of fields) {
    const p = f.w.parentElement;
    if (!byParent.has(p)) byParent.set(p, []);
    byParent.get(p).push(f);
  }
  for (const [, list] of byParent) {
    if (list.length < 2) continue;
    // Group by visual row: wrappers whose tops are within 4px.
    const rows = [];
    for (const f of list) {
      const t = f.w.getBoundingClientRect().top;
      let row = rows.find((r) => Math.abs(r.top - t) <= 4);
      if (!row) rows.push((row = { top: t, items: [] }));
      row.items.push(f);
    }
    for (const r of rows) {
      // Side by side means one beside the other, not the same spot twice.
      const lefts = new Set(r.items.map((f) => Math.round(f.w.getBoundingClientRect().left / 20)));
      if (r.items.length < 2 || lefts.size < 2) continue;
      const tops = r.items.map((f) => f.cr.top);
      const off = Math.max(...tops) - Math.min(...tops);
      if (off > 3) {
        const name = (f) => (f.w.querySelector('label').textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
        found.push(`fields "${r.items.map(name).join('", "')}" sit side by side but their boxes are ${Math.round(off)}px apart in height (a label wrapped?): give the row one label height or align the boxes to the bottom`);
      }
    }
  }
  return found;
}

// --- bands: a tinted strip that runs to one edge of its card ------------------------------------
// Report 2026-12-13 ("Waiting for you" on the dashboard): the overdue row was a beige band that
// ran to the right edge of the card but not the left, which "looks accidental and amateurish".
// A child with its own background inside a padded box keeps the box's padding on both sides, or
// fills the box edge to edge on both sides; never one side only.
function bands() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const bg = (el) => {
    const c = getComputedStyle(el).backgroundColor;
    return c && c !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(c) ? c : '';
  };
  const BOX = '.card, .panel, .alert, section, .waiting, .todo, aside, dialog';
  for (const box of main.querySelectorAll(BOX)) {
    const bcs = getComputedStyle(box);
    if (bcs.display === 'none' || bcs.visibility === 'hidden') continue;
    if (box.closest('details:not([open])') && !box.closest('summary')) continue;
    const br = box.getBoundingClientRect();
    if (br.width < 120 || br.height < 20) continue;
    const borderL = parseFloat(bcs.borderLeftWidth) || 0;
    const borderR = parseFloat(bcs.borderRightWidth) || 0;
    const innerL = br.left + borderL;
    const innerR = br.right - borderR;
    const boxBg = bg(box);
    for (const el of box.querySelectorAll('*')) {
      if (el.closest(BOX) !== box || el.matches('button, a.btn, input, select, textarea, .status, .badge, .chip, svg, svg *, img, td, th, tr, table, thead, tbody, summary, label, .badge-count, code')) continue;
      const c = bg(el);
      if (!c || c === boxBg) continue;
      // A closed fold's contents, or a menu that floats over the page, is not a strip in the box.
      if (el.closest('details:not([open])') && !el.closest('summary')) continue;
      if (/^(absolute|fixed)$/.test(getComputedStyle(el).position)) continue;
      const r = el.getBoundingClientRect();
      if (r.width < br.width * 0.5 || r.height < 8) continue;
      const l = r.left - innerL;
      const rr = innerR - r.right;
      // One side flush (or past the edge), the other inset by the padding.
      if ((l <= 1 && rr > 6) || (rr <= 1 && l > 6)) {
        const t = (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
        found.push(`a tinted ${el.tagName.toLowerCase()} "${t}" runs to the ${l <= 1 ? 'left' : 'right'} edge of its box but sits ${Math.round(l <= 1 ? rr : l)}px in on the other side`);
      }
    }
  }
  return found;
}

// --- rawCodes: program names shown as words -----------------------------------------------------
// Report 2026-12-14 (ARC "Who can vote"): the votes read "approved_pending_permit" and
// "approved" instead of "Approved pending township permit". Text a person reads never shows a
// code with underscores.
function rawCodes() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n && found.length < 10; n = walker.nextNode()) {
    const el = n.parentElement;
    if (!el || el.closest('pre, code, kbd, samp, textarea, script, style, .sr-only, .code-ok, [data-code]')) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if (el.closest('details:not([open])') && !el.closest('summary')) continue;
    const m = n.textContent.match(/(^|[\s(:"'])([a-z]{2,}(?:_[a-z0-9]{2,})+)(?=$|[\s).,:;"'])/);
    if (m) found.push(`"${m[2]}" is a program name shown to people (in ${el.tagName.toLowerCase()} "${n.textContent.replace(/\s+/g, ' ').trim().slice(0, 40)}")`);
  }
  return found;
}

// --- twice: the same action offered twice on one screen -----------------------------------------
// Report 2026-12-13 (owner Dashboard): "Pay now" sat in the You owe card and again in the For you
// to do row below it. The same button (same words, same destination) is offered once per page.
function twice() {
  const main = document.querySelector('#main') || document.body;
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (el.closest('details:not([open])') && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const seen = new Map();
  const found = [];
  for (const el of main.querySelectorAll('a.btn, button')) {
    if (!shown(el) || el.closest('table, li, .list, nav, .tabbar, form[data-row], .twice-ok')) continue;
    const words = (el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!words) continue;
    // A button that only works the page (a stepper, a toggle) goes nowhere: not an action offered.
    if (el.tagName === 'BUTTON' && (el.getAttribute('type') || '').toLowerCase() === 'button') continue;
    // One button per item (Reject this document, Save this rule): the same words and address,
    // but each form carries its own item in hidden fields, so it is a different action.
    const hidden = el.form ? [...el.form.querySelectorAll('input[type=hidden]')]
      .filter((i) => i.name !== 'csrfmiddlewaretoken').map((i) => `${i.name}=${i.value}`).join('&') : '';
    const named = el.name ? `${el.name}=${el.value}` : '';
    const dest = el.tagName === 'A' ? el.getAttribute('href') || '' : (el.form && el.form.getAttribute('action')) || '';
    const key = `${words.toLowerCase()}|${dest}|${hidden}|${named}`;
    if (seen.has(key)) found.push(`"${words}" is offered twice on the page: keep one`);
    else seen.set(key, el);
  }
  return [...new Set(found)];
}

// --- ragged: a row of buttons that wraps with its second line indented ---------------------------
// Report 2026-12-14 (ARC decision letters): "Letter" and "Send by email" on one line, then the
// mail class picker and "Send by paper mail" on a second line starting under "Send by email": the
// buttons for one thing should form one tidy row or one tidy column. Every row of actions that
// wraps starts each line at the row's left edge; and a set of buttons side by side belongs in one
// of the shared action rows (.form-actions, .actions), not a one-off layout.
function ragged(args) {
  const phone = args && args.phone;
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (el.closest('details:not([open])') && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const ROW = '.form-actions, .actions, .actions-row, .quick-row, .row-actions, .decision-actions, .button-row, .stack-actions, .send-document';
  // A row: the parent of buttons (or of small forms holding one button) laid out as flex/inline.
  const rows = new Set();
  for (const b of main.querySelectorAll('button, a.btn')) {
    if (!shown(b) || b.closest('summary, nav, .crumbs, .page-head, table, .segmented, .tabbar, .pager')) continue;
    let unit = b;
    while (unit.parentElement && unit.parentElement.tagName === 'FORM' && unit.parentElement.querySelectorAll('button, a.btn').length === 1) unit = unit.parentElement;
    // A wrapper drawn as display: contents (send-document inside a decide row) is not a row of
    // its own: its children sit in the row around it.
    let row = unit.parentElement;
    while (row && row !== main && getComputedStyle(row).display === 'contents') row = row.parentElement;
    if (row) rows.add(row);
  }
  const items = (el) => [...el.children].flatMap((c) => (getComputedStyle(c).display === 'contents' ? items(c) : [c]));
  for (const row of rows) {
    const units = items(row).filter((c) => shown(c) && (c.matches('button, a.btn, select') || c.querySelector('button, a.btn')));
    if (units.length < 2) continue;
    const rects = units.map((u) => u.getBoundingClientRect());
    // Lines: units that overlap top to bottom share a line. A button centred beside a taller
    // block of text starts lower than it does, and is still beside it; a wrapped one starts
    // under the line before.
    const lines = [];
    for (const r of rects) {
      let line = lines.find((l) => r.top < l.bottom - 1 && r.bottom > l.top + 1);
      if (!line) lines.push((line = { top: r.top, bottom: r.bottom, left: r.left }));
      line.top = Math.min(line.top, r.top);
      line.bottom = Math.max(line.bottom, r.bottom);
      line.left = Math.min(line.left, r.left);
    }
    if (lines.length > 1 && !phone) {
      const lefts = lines.map((l) => l.left);
      const off = Math.max(...lefts) - Math.min(...lefts);
      if (off > 4) {
        const t = (units[0].textContent || '').replace(/\s+/g, ' ').trim().slice(0, 24);
        found.push(`the buttons starting "${t}" wrap onto ${lines.length} lines that start ${Math.round(off)}px apart: one tidy row or one column`);
      }
    }
  }
  return found;
}

// --- labelSides: one form, labels both above and beside their boxes ------------------------------
// Report 2026-12-14 (ARC paper acknowledgment form): "Name as signed" sat beside its box while
// "Date signed" and "Comments" sat above theirs. In one form, labels go one way.
function labelSides() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  for (const form of main.querySelectorAll('form')) {
    let above = 0;
    let beside = [];
    for (const label of form.querySelectorAll('label[for]')) {
      const id = label.getAttribute('for');
      const c = id ? document.getElementById(id) : null;
      if (c && !Node.prototype.contains.call(form, c)) continue;
      if (!c || !c.matches('input:not([type=checkbox]):not([type=radio]):not([type=hidden]), select, textarea')) continue;
      const lr = label.getBoundingClientRect();
      const cr = c.getBoundingClientRect();
      if (!(lr.width > 0 && cr.width > 0)) continue;
      if (lr.bottom <= cr.top + 2) above += 1;
      else if (lr.right <= cr.left + 2 && lr.top < cr.bottom && cr.top < lr.bottom) beside.push(label.textContent.replace(/\s+/g, ' ').trim().slice(0, 30));
    }
    if (above && beside.length) found.push(`in one form, "${beside[0]}" sits beside its box while ${above} other label${above > 1 ? 's sit' : ' sits'} above: labels go one way`);
  }
  return found;
}

// --- crowded: a box sitting on the heading below it --------------------------------------------
// Report 2026-12-14 (My home, owners on the deed): the "Ask to change the owners on the deed"
// fold sat right on the "Changes you asked for" heading. A heading starts a new section: it keeps
// at least `min` px from the box above it.
function crowded(args) {
  const min = (args && args.min) || 12;
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const boxed = (el) => {
    const cs = getComputedStyle(el);
    const bg = cs.backgroundColor;
    return (parseFloat(cs.borderBottomWidth) > 0 && cs.borderBottomStyle !== 'none')
      || (bg && bg !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(bg))
      || (cs.boxShadow && cs.boxShadow !== 'none');
  };
  for (const h of main.querySelectorAll('h2, h3, h4')) {
    const hcs = getComputedStyle(h);
    if (hcs.display === 'none' || hcs.visibility === 'hidden') continue;
    if (h.closest('details:not([open])') && !h.closest('summary')) continue;
    let prev = h.previousElementSibling;
    while (prev && (getComputedStyle(prev).display === 'none' || prev.tagName === 'SCRIPT')) prev = prev.previousElementSibling;
    if (!prev || !boxed(prev)) continue;
    const a = prev.getBoundingClientRect();
    const b = h.getBoundingClientRect();
    if (!(a.width > 0 && b.width > 0) || !(a.left < b.right && b.left < a.right)) continue;
    const gap = b.top - a.bottom;
    if (gap >= -1 && gap < min) found.push(`heading "${h.textContent.replace(/\s+/g, ' ').trim().slice(0, 30)}" sits ${Math.round(gap)}px under the ${prev.tagName.toLowerCase()} above it (at least ${min}px)`);
  }
  return found;
}

// --- narrowCells: a table column squeezed into a tall thin strip --------------------------------
// Report 2026-12-12 (Possible double payments): the Payments column was a strip a few words wide,
// so one row ran to a dozen lines while the Why column had room to spare.
function narrowCells() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  for (const td of main.querySelectorAll('td')) {
    const cs = getComputedStyle(td);
    if (cs.display !== 'table-cell' || cs.visibility === 'hidden') continue;
    if (td.closest('details:not([open])')) continue;
    const r = td.getBoundingClientRect();
    const line = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4;
    const lines = Math.round((r.height - (parseFloat(cs.paddingTop) || 0) - (parseFloat(cs.paddingBottom) || 0)) / line);
    if (r.width > 0 && r.width < 140 && lines > 6 && (td.textContent || '').trim().length > 60) {
      const th = td.closest('table').tHead;
      const col = th && th.rows[0] && th.rows[0].cells[td.cellIndex] ? th.rows[0].cells[td.cellIndex].textContent.trim() : `column ${td.cellIndex + 1}`;
      found.push(`the "${col}" column is ${Math.round(r.width)}px wide and runs to ${lines} lines: give it room or list the items another way`);
    }
  }
  return [...new Set(found)];
}

// --- icons: an icon that draws nothing --------------------------------------------------------
// 0.110 (the email / paper mail icons): an icon name that is not in the sprite draws an empty
// square, silently. Every icon on the page draws something.
function missingIcons() {
  const main = document.querySelector('#main') || document.body;
  const found = new Set();
  for (const use of document.querySelectorAll('svg.icon use')) {
    const svg = use.closest('svg');
    const cs = getComputedStyle(svg);
    if (cs.display === 'none' || cs.visibility === 'hidden' || !(svg.getBoundingClientRect().width > 0)) continue;
    let box;
    try { box = use.getBBox(); } catch (e) { continue; }
    if (!(box.width > 0 || box.height > 0)) found.add(`icon "${(use.getAttribute('href') || '').split('#')[1]}" draws nothing (not in the sprite)`);
  }
  return main ? [...found] : [];
}

// --- overdraw: a drawing that spills onto a heading ----------------------------------------------
// Report 2026-12-19 (owner setup, "You're all set!" with Duncan and Lilly): the helper portraits
// grew to fill the card and the "You're all set!" heading sat on the bottom of the dogs. A
// picture drawn in the page (an inline SVG, clipped by any box around it that hides overflow)
// never covers a heading's text.
function overdraw(args) {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  const hit = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  const clip = (el, r) => {
    let out = { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflow === 'visible' && cs.overflowX === 'visible' && cs.overflowY === 'visible') continue;
      const c = p.getBoundingClientRect();
      out = { left: Math.max(out.left, c.left), right: Math.min(out.right, c.right), top: Math.max(out.top, c.top), bottom: Math.min(out.bottom, c.bottom) };
    }
    return out;
  };
  // Only headings a reader sees (nightly walk 2026-12-20: 59 false findings): a heading in a
  // folded <details> (its summary excepted) or a screen-reader-only one (.sr-only, a 1 px
  // box that clips its text) is drawn nowhere, though its text still reports a box.
  const shown = (h) => {
    const fold = h.closest('details:not([open])');
    if (fold && !h.closest('summary')) return false;
    if (h.checkVisibility && !h.checkVisibility({ contentVisibilityAuto: true, visibilityProperty: true })) return false;
    const r = h.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  const heads = [...main.querySelectorAll('h1, h2, h3, h4')].filter((h) => {
    const cs = getComputedStyle(h);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && shown(h);
  });
  if (!heads.length) return found;
  for (const svg of main.querySelectorAll('svg')) {
    if (svg.closest('h1, h2, h3, h4') || svg.closest('details:not([open])')) continue;
    const cs = getComputedStyle(svg);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const parts = [...svg.querySelectorAll('path, circle, ellipse, rect, polygon, polyline, line, use, image, text')];
    for (const h of heads) {
      const range = document.createRange();
      range.selectNodeContents(h);
      const text = range.getBoundingClientRect();
      if (!(text.width > 0)) continue;
      const over = parts.find((g) => { const r = clip(g, g.getBoundingClientRect()); return r.right > r.left && r.bottom > r.top && hit(r, text); });
      if (over) found.push(`a drawing covers the heading "${h.textContent.replace(/\s+/g, ' ').trim().slice(0, 30)}"`);
    }
  }
  return [...new Set(found)];
}

// Every rule in one call (the walkthrough and the flows run this). tightBelow lives in
// walk_rules.js; it is run beside these with the stricter gap from 0.110.
// --- apart: buttons side by side that touch -----------------------------------------------------
// Report 2026-12-15 (Committees, the Social Committee card): "Settings and members" and "Open the
// workspace" sat side by side with no gap between them ("check side-by-side buttons as well").
// Two buttons on one line, one after the other, keep at least 6px between them; a joined control
// (a segmented choice, a tab bar) is one control, not two buttons.
function apart() {
  const main = document.querySelector('#main') || document.body;
  const found = new Set();
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (el.closest('details:not([open])') && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const BTN = 'a.btn, button:not(.link):not(.explain-term), input[type=submit], summary.btn';
  const list = [...main.querySelectorAll(BTN)].filter((b) => shown(b) && !b.closest('.segmented, .tabbar, nav, .joined, .pager'));
  const label = (b) => (b.textContent || b.value || '').replace(/\s+/g, ' ').trim().slice(0, 30);
  for (const a of list) {
    const ra = a.getBoundingClientRect();
    for (const b of list) {
      if (a === b || a.contains(b) || b.contains(a)) continue;
      const rb = b.getBoundingClientRect();
      // b starts to the right of a, on the same line (their middles within a few px of each other).
      if (rb.left < ra.right - 1 || Math.abs((ra.top + ra.bottom) / 2 - (rb.top + rb.bottom) / 2) > 6) continue;
      const gap = rb.left - ra.right;
      if (gap < 6) found.add(`"${label(a)}" and "${label(b)}" touch side by side (${Math.max(0, Math.round(gap))}px apart, at least 6px): put them in a shared row of buttons`);
    }
  }
  return [...found];
}

// --- folds: an opening section that does not look like one ----------------------------------------
// Report 2026-12-15 (Finance, Investments): "Record a purchase" was a bare outlined box with its
// heading pushed to the bottom edge and no + box ("isn't styled the same as other CTAs"). A fold
// shows a + box, an arrow or a button look on its title line; a heading inside the title must sit on
// the same line as the marker, never below it.
function folds() {
  const main = document.querySelector('#main') || document.body;
  const found = new Set();
  const drawn = (el, pseudo) => { const c = getComputedStyle(el, pseudo).content; return c && c !== 'none' && c !== 'normal'; };
  for (const d of main.querySelectorAll('details')) {
    const s = d.querySelector(':scope > summary');
    if (!s || (d.parentElement && d.parentElement.closest('details:not([open])'))) continue;
    const r = s.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) continue;
    const cs = getComputedStyle(s);
    const nativeMarker = cs.display === 'list-item' && cs.listStyleType !== 'none';
    const name = (s.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
    const heading = s.querySelector(':scope > h1, :scope > h2, :scope > h3, :scope > h4');
    if (heading && nativeMarker && getComputedStyle(heading).display === 'block') {
      found.add(`"${name}" opens with its arrow on a line of its own above the heading: use a panel (details.panel) or a folding card (details.card.collapsible)`);
      continue;
    }
    const looksLikeButton = parseFloat(cs.borderTopWidth) > 0 || (cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent');
    if (!nativeMarker && !drawn(s, '::before') && !drawn(s, '::after') && !s.querySelector('svg') && !looksLikeButton && !d.classList.contains('collapsible')) {
      found.add(`"${name}" opens but shows no + box, arrow or button look`);
    }
  }
  return [...found];
}

// --- listBoxes: a long multi-select shown as a plain list box ----------------------------------------
// Report 2026-12-15 (Board agenda, Add an item): "Documents from the library (optional)" was a plain
// list box of every document ("could become unwieldy"). A list of more than a handful of choices
// where several can be picked is the searchable picker (static/js/multi-picker.js), never a raw
// <select multiple>.
function listBoxes() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  for (const s of main.querySelectorAll('select[multiple]')) {
    const cs = getComputedStyle(s);
    if (cs.display === 'none' || cs.visibility === 'hidden' || s.hidden) continue;
    if (s.closest('details:not([open])')) continue;
    const r = s.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0) || s.options.length < 8) continue;
    const label = (s.id && document.querySelector(`label[for="${s.id}"]`)) || null;
    const name = (label ? label.textContent : s.name).replace(/\s+/g, ' ').trim().slice(0, 40);
    found.push(`"${name}" is a plain list box of ${s.options.length} choices: use the searchable picker`);
  }
  return found;
}

// --- widths: cards stacked in one column at different widths ------------------------------------------
// Report 2026-12-15 (survey draft): the description card was narrower than the Questions card under
// it, and Documents ran wider than both ("This page needs some rework"). Cards and panels stacked
// one above the other in one column share its width.
function widths() {
  const main = document.querySelector('#main') || document.body;
  const found = new Set();
  const BOX = ':scope > .card, :scope > details.panel, :scope > section.card';
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const parents = new Set([...main.querySelectorAll('.card, details.panel')].map((c) => c.parentElement));
  for (const p of parents) {
    if (!p || p.closest('details:not([open])')) continue;
    const boxes = [...p.querySelectorAll(BOX)].filter(shown).map((b) => ({ b, r: b.getBoundingClientRect() }));
    for (let i = 1; i < boxes.length; i++) {
      const a = boxes[i - 1];
      const b = boxes[i];
      if (b.r.top < a.r.bottom - 1 || Math.abs(a.r.left - b.r.left) > 2) continue; // not stacked in one column
      const off = Math.abs(a.r.width - b.r.width);
      if (off > 24) {
        const name = (el) => ((el.querySelector('h2, h3, summary') || el).textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
        found.add(`"${name(a.b)}" and "${name(b.b)}" are stacked in one column but ${Math.round(off)}px apart in width: one column, one width`);
      }
    }
  }
  return [...found];
}

// --- cutOff: text cut off inside a narrow box ----------------------------------------------------------
// Report 2026-12-15 (Annual Board Letter, Checking the facts): about 35 facts in a narrow side column;
// "Not in the imported history (it has no home-by-home figures)" sat cut off in a money box. A box
// under 320px wide whose own text does not fit is a box too narrow for what it holds (or a sentence
// that belongs beside it as a note).
function cutOff() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  for (const i of main.querySelectorAll('input:not([type]), input[type=text]')) {
    if (!i.value || i.closest('details:not([open])')) continue;
    const r = i.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0) || r.width >= 320) continue;
    // A box already about as wide as the screen (a phone) cannot be made wider (0.114 walk).
    if (r.width >= 0.75 * window.innerWidth) continue;
    if (i.scrollWidth > i.clientWidth + 4) {
      const label = (i.id && document.querySelector(`label[for="${i.id}"]`)) || null;
      const name = (label ? label.textContent : i.name).replace(/\s+/g, ' ').trim().slice(0, 40);
      found.push(`"${name}": its text is cut off in a ${Math.round(r.width)}px box`);
      if (found.length >= 10) break;
    }
  }
  return found;
}

// --- lopsided: a side column far longer than the page beside it ----------------------------------------
// Report 2026-12-15 (Annual Board Letter): the facts sheet ran thousands of pixels down a narrow right
// column beside a mostly empty left column. A side column more than three times as tall as the main
// column and over 2000px (about two screens of empty page) taller is the main content: give it the
// full width. A short main card beside a board's actions panel is not (0.114 walk: agenda items). The main column is every
// child in the first child's column (a .split-flow continues it under the side column); a column
// stacked under it (a phone) is not beside it (0.114 walk).
function lopsided() {
  const main = document.querySelector('#main') || document.body;
  const found = [];
  for (const split of main.querySelectorAll('.split')) {
    const kids = [...split.children].filter((k) => k.getBoundingClientRect().height > 0);
    if (kids.length < 2) continue;
    const fr = kids[0].getBoundingClientRect();
    const col = kids.filter((k) => Math.abs(k.getBoundingClientRect().left - fr.left) < 2);
    const h = Math.max(...col.map((k) => k.getBoundingClientRect().bottom)) - Math.min(...col.map((k) => k.getBoundingClientRect().top));
    for (const k of kids) {
      if (col.includes(k) || k.getBoundingClientRect().left < fr.right - 1) continue;
      const kh = k.getBoundingClientRect().height;
      if (kh > 3 * h && kh - h > 2000) {
        const name = ((k.querySelector('h2, h3') || k).textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
        found.push(`the side column "${name}" is ${Math.round(kh)}px tall beside ${Math.round(h)}px: give it the page's full width`);
      }
    }
  }
  return found;
}

function allLayoutRules(args) {
  // One rule that throws on an odd page reports that, and the other rules still run.
  const run = (f) => { try { return f(args); } catch (e) { return [`the check could not run: ${e.message}`]; } };
  return {
    squeezed: run(squeezed),
    fields: run(fieldRows),
    bands: run(bands),
    codes: run(rawCodes),
    twice: run(twice),
    ragged: run(ragged),
    labels: run(labelSides),
    crowded: run(crowded),
    cells: run(narrowCells),
    icons: run(missingIcons),
    apart: run(apart),
    folds: run(folds),
    lists: run(listBoxes),
    widths: run(widths),
    cutoff: run(cutOff),
    lopsided: run(lopsided),
    overdraw: run(overdraw),
  };
}

// Node side: run every rule in a Playwright page in one round trip. The rules are sent as source
// (they call each other, so one serialized function is not enough); CDP evaluation is not
// subject to the page's CSP.
const RULES_SOURCE = [squeezed, fieldRows, bands, rawCodes, twice, ragged, labelSides, crowded, narrowCells, missingIcons, apart, folds, listBoxes, widths, cutOff, lopsided, overdraw, allLayoutRules]
  .map((f) => f.toString()).join('\n');
async function runLayoutRules(page, args) {
  return page.evaluate(`(() => { ${RULES_SOURCE}\n return allLayoutRules(${JSON.stringify(args || {})}); })()`);
}

// The walkthrough's check words for each rule (stable: they become WALK- check IDs).
const RULE_CHECKS = [
  ['squeezed', 'no word is broken letter by letter in a squeezed column'],
  ['fields', 'fields side by side line up their boxes'],
  ['bands', 'no tinted strip runs to one edge of its box only'],
  ['codes', 'shows no program names such as approved_pending_permit'],
  ['twice', 'offers each button once'],
  ['ragged', 'rows of buttons wrap into tidy lines'],
  ['labels', 'labels in one form go one way'],
  ['crowded', 'headings keep a gap under the box above'],
  ['cells', 'no table column is squeezed into a tall strip'],
  ['icons', 'every icon draws'],
  ['apart', 'buttons side by side keep a gap'],
  ['folds', 'an opening section shows its + or arrow'],
  ['lists', 'long pick-several lists are searchable'],
  ['widths', 'cards stacked in one column share its width'],
  ['cutoff', 'no text is cut off inside a narrow box'],
  ['lopsided', 'no side column runs far longer than the page beside it'],
  ['overdraw', 'no drawing covers a heading'],
];

module.exports = { RULE_CHECKS, squeezed, fieldRows, bands, rawCodes, twice, ragged, labelSides, crowded, narrowCells, missingIcons, apart, folds, listBoxes, widths, cutOff, lopsided, overdraw, allLayoutRules, runLayoutRules, RULES_SOURCE };
