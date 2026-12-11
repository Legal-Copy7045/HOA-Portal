// Pure rules of the walkthrough (0.89.0), kept apart so tests can run them with node alone.
'use strict';

// A landing on the re-authentication step is the expected fresh second-factor prompt (D136), for
// any page that asks for one (Mail hold, server tasks, Keys and connections), not a dead end.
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

module.exports = { emptyGaps, REAUTH_LANDING, isReauthLanding, isDownloadError, isDownloadOk, DOWNLOAD_TYPES };
