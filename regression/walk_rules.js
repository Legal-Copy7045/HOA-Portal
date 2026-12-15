// Pure rules of the walkthrough (0.89.0), kept apart so tests can run them with node alone.
'use strict';

// A landing on the re-authentication step is the expected fresh second-factor prompt (D136), for
// any page that asks for one (Message hold, server tasks, Keys and connections), not a dead end.
const REAUTH_LANDING = /\/accounts\/2fa\/reauthenticate(\/webauthn)?\//;
function isReauthLanding(finalPath) {
  return REAUTH_LANDING.test(String(finalPath || ''));
}

// A link that sends a file (work-order PDF, check printing) makes page.goto fail with
// "Download is starting". That is a download, not an HTTP 0 page with a console error.
const DOWNLOAD_ERROR = /Download is starting/;
function isDownloadError(message) {
  return DOWNLOAD_ERROR.test(String(message || ''));
}

// The expected file types of a download: never a web page or an empty type.
const DOWNLOAD_TYPES = /^(application\/(pdf|zip|octet-stream|csv|json|vnd\.[a-z0-9.+-]+)|text\/(csv|calendar|plain)|image\/[a-z.+-]+)$/;
function isDownloadOk(status, type) {
  return status === 200 && DOWNLOAD_TYPES.test(String(type || '').split(';')[0].trim().toLowerCase());
}

// Large empty gaps (owner 2026-12-11: the board agenda item showed a short card beside a tall
// "Board actions" panel, and a screen of blank space under the card before "Edit the draft").
// Run in the page (page.evaluate(emptyGaps, { min })): every grid or flex box in #main whose
// children sit side by side, where a column at least as wide as the tallest (the main
// column, or one of equal columns) ends at least `min` px above the
// row's bottom AND the page goes on below the box (a gap at the very end of the page is
// only a short column, not a hole). Self-contained: no outer names, it is serialized.
function emptyGaps(args) {
  const min = (args && args.min) || 320;
  const main = document.querySelector('#main') || document.body;
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (cs.position === 'absolute' || cs.position === 'fixed') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  // Where the content of a column ends: its own bottom, unless the box was stretched to the
  // row's height (grid/flex stretch), then the bottom of the last thing drawn inside it.
  const contentBottom = (el) => {
    const r = el.getBoundingClientRect();
    let bottom = -Infinity;
    for (const d of el.querySelectorAll('*')) {
      if (d.closest('details:not([open])') && !d.closest('summary')) continue;
      const cs = getComputedStyle(d);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.position === 'fixed') continue;
      const dr = d.getBoundingClientRect();
      if (dr.width > 0 && dr.height > 0) bottom = Math.max(bottom, dr.bottom);
    }
    if (bottom === -Infinity) return r.bottom;
    const cs = getComputedStyle(el);
    const pad = (parseFloat(cs.paddingBottom) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
    return Math.min(r.bottom, bottom + pad);
  };
  // Something visible after the box, at any level up to #main: the gap is a hole in the page.
  const followed = (el) => {
    for (let n = el; n && n !== main && n !== document.body; n = n.parentElement) {
      for (let s = n.nextElementSibling; s; s = s.nextElementSibling) {
        if (s.tagName === 'SCRIPT' || s.tagName === 'TEMPLATE') continue;
        if (shown(s)) return true;
      }
    }
    return false;
  };
  const name = (el) => {
    const id = el.id ? '#' + el.id : '';
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : '';
    return `${el.tagName.toLowerCase()}${id}${cls}`;
  };
  const label = (el) => {
    const h = el.querySelector('h1, h2, h3, h4, summary, legend, label');
    const t = (h ? h.textContent : el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
    return `${name(el)}${t ? ` "${t}"` : ''}`;
  };
  const found = [];
  for (const box of [main, ...main.querySelectorAll('*')]) {
    const cs = getComputedStyle(box);
    if (!['grid', 'flex'].includes(cs.display) || !shown(box)) continue;
    if (box.closest('details:not([open])') && !box.closest('summary')) continue;
    const kids = [...box.children].filter(shown).map((el) => [el, el.getBoundingClientRect()]);
    if (kids.length < 2) continue;
    // Columns: children that share a horizontal range (a grid area or a stacked part) are one
    // column; a column ends where its lowest content ends.
    const cols = [];
    for (const [el, r] of kids) {
      const end = contentBottom(el);
      const col = cols.find((c) => c.left < r.right - 1 && r.left < c.right - 1);
      if (col) {
        col.left = Math.min(col.left, r.left); col.right = Math.max(col.right, r.right);
        col.top = Math.min(col.top, r.top);
        if (end > col.end) { col.end = end; col.last = el; }
      } else cols.push({ left: r.left, right: r.right, top: r.top, end, last: el });
    }
    // Two or three columns: a tile grid of four or more whose last row is short is not a hole.
    if (cols.length < 2 || cols.length > 3) continue;
    const tall = cols.reduce((x, y) => (y.end > x.end ? y : x));
    // A narrow side panel that ends early is the usual sidebar, not a hole: only a column at
    // least about as wide as the tallest one counts (the main column, or equal columns), and
    // only beside it (it starts before the tall column ends).
    let worst = null;
    for (const c of cols) {
      if (c === tall || c.right - c.left < (tall.right - tall.left) * 0.9 || c.top >= tall.end) continue;
      const gap = tall.end - c.end;
      if (!worst || gap > worst.gap) worst = { c, gap };
    }
    if (!worst || worst.gap < min || !followed(box)) continue;
    found.push(`${label(worst.c.last)} ends ${Math.round(worst.gap)}px above ${label(tall.last)} in ${name(box)}, with the page going on below`);
  }
  return found;
}

// Buttons on the next section (owner 2026-12-12: the ARC vote form's "Record decision" sat
// directly on the "Give a private opinion first" panel below it, with no gap). Run in the page
// (page.evaluate(tightBelow, { min })): for every visible button and button link in #main, its
// action row (or the button itself) and the next thing shown after it. When the row is the last
// thing in its form or wrapper, the next thing is found at the parent's level, up to the first
// box (a card, a panel, a list row, a table cell, a fieldset): the end of a box is its padding.
// The next thing must sit below the row, overlap it sideways and start a new section: a box (a
// border, a background or a shadow), a form, a fold, a table or table row, a heading, or a field
// and its label. Closer than `min` px is cramped. A caption line under its own button and a
// stack of buttons (Up / Down) are not a new section. Self-contained: it is serialized.
function tightBelow(args) {
  const min = (args && args.min) || 8;
  const main = document.querySelector('#main') || document.body;
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (cs.position === 'absolute' || cs.position === 'fixed') return false;
    // Inside a closed fold (other than its summary) is not shown; the closed fold itself is.
    const closed = el.parentElement && el.parentElement.closest('details:not([open])');
    if (closed && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const ROW = '.form-actions, .actions-row, .quick-row, .row-actions, .decision-actions, .button-row, .actions, .stack-actions';
  const BOX = '.card, details, fieldset, li, td, th, section, dialog, .panel, .panel-body, .stat, .tile, #main';
  const name = (el) => {
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/)[0] : '';
    const h = el.matches('details') ? el.querySelector('summary') : null;
    const t = ((h || el).textContent || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 30);
    return `${el.tagName.toLowerCase()}${cls}${t ? ` "${t}"` : ''}`;
  };
  // What comes next after `el`: its next shown sibling, else its parent's, stopping at a box.
  const after = (el) => {
    for (let n = el; n && n !== main; n = n.parentElement) {
      for (let s = n.nextElementSibling; s; s = s.nextElementSibling) {
        if (['SCRIPT', 'TEMPLATE', 'INPUT'].includes(s.tagName) && (s.tagName !== 'INPUT' || s.type === 'hidden')) continue;
        if (shown(s)) return s;
      }
      if (n.parentElement && n.parentElement.matches(BOX)) return null;
      // A flex or grid row lays its children side by side: what follows it is not below this.
      const pcs = n.parentElement ? getComputedStyle(n.parentElement) : null;
      if (pcs && pcs.display.includes('flex') && !pcs.flexDirection.startsWith('column')) return null;
    }
    return null;
  };
  const SECTION = 'form, fieldset, details, section, table, tr, h1, h2, h3, h4, label, select, textarea, ul.list, '
    + 'input:not([type=hidden]):not([type=checkbox]):not([type=radio])';
  const boxed = (el) => {
    const cs = getComputedStyle(el);
    const bg = cs.backgroundColor;
    return (parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== 'none')
      || (bg && bg !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(bg))
      || (cs.boxShadow && cs.boxShadow !== 'none');
  };
  const buttonOnly = (el) => el.matches('button, a.btn, input[type=submit]')
    || (!el.querySelector('label, select, textarea, input:not([type=hidden])')
      && [...el.querySelectorAll('*')].filter(shown).length > 0
      // A closed fold whose summary is a button (Mark fulfilled…) is one more button (0.110).
      && [...el.querySelectorAll('*')].filter(shown).every((d) => d.closest('button, a.btn, summary.btn')));
  const section = (el) => !buttonOnly(el) && (el.matches(SECTION) || boxed(el));
  const found = [];
  const seen = new Set();
  for (const btn of main.querySelectorAll('button, a.btn, input[type=submit]')) {
    if (!shown(btn) || btn.closest('summary, nav, .crumbs, .subnav, .page-head, .topbar, dialog:not([open]), .sr-only')) continue;
    if (btn.matches('.explain-term')) continue; // a term to explain, inside running text
    // The row of buttons it is in, unless that row is itself a box (a table cell of actions).
    let row = btn.closest(ROW) || btn;
    if (row !== btn && row.matches(BOX)) row = btn;
    // A small form wrapped round one button (form.inline, a lone button) is part of the row.
    let top = row;
    while (top.parentElement && top.parentElement !== main && top.parentElement.tagName === 'FORM'
      && [...top.parentElement.children].filter(shown).length === 1) top = top.parentElement;
    if (seen.has(top)) continue;
    seen.add(top);
    const next = after(top);
    if (!next || !section(next)) continue;
    const a = top.getBoundingClientRect();
    const b = next.getBoundingClientRect();
    if (!(a.left < b.right - 1 && b.left < a.right - 1)) continue;
    if (b.top < a.bottom - 2) continue; // beside, not below
    const gap = b.top - a.bottom;
    if (gap < min) found.push(`${name(btn)} sits ${Math.round(gap)}px above ${name(next)} (at least ${min}px)`);
  }
  return found;
}

// Year columns that do not line up (owner 2026-12-12: the finance Year over year card had
// Spending and Regular income as two tables, so 2023-2026 sat at different places in each).
// Run in the page (page.evaluate(splitColumns)): tables in one card (or section) whose header
// rows name the same columns after the first are one comparison; each named column must end at
// the same x in all of them (within 2 px). Self-contained: it is serialized.
function splitColumns() {
  const main = document.querySelector('#main') || document.body;
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const closed = el.parentElement && el.parentElement.closest('details:not([open])');
    if (closed && !el.closest('summary')) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const found = [];
  const groups = new Map();
  for (const t of main.querySelectorAll('table')) {
    if (!shown(t)) continue;
    const head = t.tHead && t.tHead.rows[0];
    if (!head || head.cells.length < 3) continue;
    // A table stacked into cards on a phone (no header row shown) has no columns to line up.
    if (!shown(head)) continue;
    const cells = [...head.cells].slice(1);
    // Tables of four or more like columns (months, years) are one comparison across the whole
    // page, card or not (owner 2026-12-12, Budget: the monthly lines and the Operating budget
    // cards put JAN..DEC at different places; 0.110).
    const box = cells.length >= 4 ? main : (t.closest('.card, section, details') || main);
    const key = cells.map((c) => c.textContent.replace(/\s+/g, ' ').trim()).join('|');
    if (!key.replace(/\|/g, '')) continue;
    const k = groups.get(box) || new Map();
    groups.set(box, k);
    if (!k.has(key)) k.set(key, []);
    k.get(key).push({ t, cells });
  }
  for (const [, byKey] of groups) {
    for (const [key, tables] of byKey) {
      if (tables.length < 2) continue;
      const first = tables[0];
      for (const other of tables.slice(1)) {
        const off = first.cells.map((c, i) => Math.round(other.cells[i].getBoundingClientRect().right - c.getBoundingClientRect().right));
        const worst = off.reduce((a, b) => (Math.abs(b) > Math.abs(a) ? b : a), 0);
        if (Math.abs(worst) > 2) {
          const label = (tb) => (tb.t.tHead.rows[0].cells[0].textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
          found.push(`columns ${key.split('|').slice(0, 4).join(', ')} of "${label(other)}" sit up to ${Math.abs(worst)}px off those of "${label(first)}": one table, or shared column widths`);
        }
      }
    }
  }
  return found;
}

// Menu items on one line (owner 2026-12-12: "Property and Vendors" wrapped, and "Publish and
// Decide" wrapped when it had a count). Run in the page (page.evaluate(navWraps)): every shown
// menu link and section heading in the sidebar, its words and its count badge, on one line.
// Self-contained: it is serialized.
function navWraps() {
  const side = document.querySelector('.sidebar');
  if (!side) return [];
  const cs0 = getComputedStyle(side);
  if (cs0.display === 'none' || cs0.visibility === 'hidden') return [];
  const found = [];
  for (const el of side.querySelectorAll('nav a, nav summary')) {
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) continue;
    if (el.closest('details:not([open])') && !el.matches('summary')) continue;
    const tops = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (!n.textContent.trim()) continue;
      const pe = n.parentElement;
      if (pe && (pe.closest('.sr-only') || getComputedStyle(pe).display === 'none')) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const rr of range.getClientRects()) if (rr.width > 0) tops.push([rr.top, rr.height]);
    }
    if (tops.length < 2) continue;
    const lineH = Math.max(...tops.map((t) => t[1]));
    const ys = tops.map((t) => t[0] + t[1] / 2);
    if (Math.max(...ys) - Math.min(...ys) > lineH * 0.6) {
      found.push(`menu item "${el.textContent.replace(/\s+/g, ' ').trim().slice(0, 40)}" wraps onto more than one line`);
    }
  }
  return found;
}

module.exports = { emptyGaps, tightBelow, splitColumns, navWraps, REAUTH_LANDING, isReauthLanding, isDownloadError, isDownloadOk, DOWNLOAD_TYPES };
