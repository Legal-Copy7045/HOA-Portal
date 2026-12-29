// The live meeting (D-LIVE; 0.90.0, D195): a region marked data-live-url is
// fetched again every few seconds (same origin, X-Requested-With) and swapped
// in place, so every board screen, the owners' "Now discussing", the
// screen-share window and the check-in screen follow the chair. HTMX is not
// loaded in this app (D48); this is the same pattern with no inline script
// (CSP unchanged).
//
// It never loses typing (owner 2026-12-10): no swap while any field in the
// region is dirty (its value differs from its default, a box's checked state
// from its default, a select's choice changed, a contenteditable edited), has
// the focus, or is in the middle of an IME composition. "Updates paused while
// you edit" shows meanwhile; updates resume once the field is submitted
// (autosaved: live-autosave.js makes the saved value the default) or cleared
// back to its default. An unchanged page is not swapped (a hash of the HTML);
// a changed one keeps the open <details> and the scroll position.
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) { module.exports = api; }
  if (root && root.document) { api.start(root.document, root); }
})(typeof window !== "undefined" ? window : null, function () {
  "use strict";
  var SKIP = { hidden: 1, submit: 1, button: 1, reset: 1, image: 1 };

  function editable(el) {
    if (!el || !el.getAttribute) { return false; }
    if (el.isContentEditable) { return true; }
    var v = el.getAttribute("contenteditable");
    return v === "" || v === "true" || v === "plaintext-only";
  }

  function fieldDirty(el) {
    if (!el) { return false; }
    if (editable(el)) { return el.getAttribute("data-live-edited") === "1"; }
    var tag = (el.tagName || "").toUpperCase();
    if (tag === "TEXTAREA") { return el.value !== el.defaultValue; }
    if (tag === "SELECT") {
      var opts = el.options || [], i, any = false;
      for (i = 0; i < opts.length; i++) { if (opts[i].defaultSelected) { any = true; break; } }
      for (i = 0; i < opts.length; i++) {
        // With no default marked, the first option is the default of a
        // single choice; a multiple choice selects nothing by default.
        var def = any ? !!opts[i].defaultSelected : (!el.multiple && i === 0);
        if (!!opts[i].selected !== def) { return true; }
      }
      return false;
    }
    if (tag === "INPUT") {
      var type = (el.type || "text").toLowerCase();
      if (SKIP[type]) { return false; }
      if (type === "checkbox" || type === "radio") { return !!el.checked !== !!el.defaultChecked; }
      if (type === "file") { return !!el.value; }
      return el.value !== el.defaultValue;
    }
    return false;
  }

  function fields(region) {
    return region.querySelectorAll("input, textarea, select, [contenteditable]");
  }

  function isDirty(region) {
    var list = fields(region);
    for (var i = 0; i < list.length; i++) { if (fieldDirty(list[i])) { return true; } }
    return false;
  }

  function hasFocus(region, doc) {
    var a = doc && doc.activeElement;
    if (!a || !region.contains(a)) { return false; }
    var tag = (a.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || editable(a);
  }

  function busy(region, doc, composing) {
    // A question open over the page (ask.js) is about a form in it: no swap meanwhile.
    var asking = !!(doc && doc.querySelector && doc.querySelector("dialog.ask[open]"));
    return !!composing || asking || hasFocus(region, doc) || isDirty(region);
  }

  // FNV-1a, 32 bits: enough to tell an unchanged page from a changed one.
  function hash(text) {
    var h = 0x811c9dc5;
    for (var i = 0; i < text.length; i++) {
      h ^= text.charCodeAt(i);
      h = (h + ((h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24))) >>> 0;
    }
    return ("0000000" + h.toString(16)).slice(-8);
  }

  function detailsKey(d, i) {
    return d.id || d.getAttribute("data-live-key") ||
      ((d.querySelector("summary") || {}).textContent || "").trim() || "#" + i;
  }

  function swap(region, html, win) {
    var open = {};
    var details = region.querySelectorAll("details");
    for (var i = 0; i < details.length; i++) {
      if (details[i].open) { open[detailsKey(details[i], i)] = true; }
    }
    var x = win ? win.scrollX : 0, y = win ? win.scrollY : 0, inner = region.scrollTop;
    region.innerHTML = html;
    details = region.querySelectorAll("details");
    for (var j = 0; j < details.length; j++) {
      if (open[detailsKey(details[j], j)]) { details[j].open = true; }
    }
    region.scrollTop = inner;
    if (win && (win.scrollX !== x || win.scrollY !== y)) { win.scrollTo(x, y); }
  }

  function start(doc, win) {
    var regions = doc.querySelectorAll("[data-live-url]");
    Array.prototype.forEach.call(regions, function (region) {
      var url = region.getAttribute("data-live-url");
      if (!url || url.charAt(0) !== "/") { return; }
      var every = parseInt(region.getAttribute("data-live-every") || "3", 10) * 1000;
      var composing = false;
      var last = null;
      var note = doc.createElement("p");
      note.className = "live-paused small muted";
      note.setAttribute("role", "status");
      note.setAttribute("data-testid", "live-paused");
      note.hidden = true;
      note.textContent = "Updates paused while you edit";
      region.parentNode.insertBefore(note, region);
      region.addEventListener("compositionstart", function () { composing = true; }, true);
      region.addEventListener("compositionend", function () { composing = false; }, true);
      region.addEventListener("input", function (e) {
        if (editable(e.target)) { e.target.setAttribute("data-live-edited", "1"); }
      }, true);
      function paused() {
        var on = busy(region, doc, composing);
        note.hidden = !on;
        return on;
      }
      // One request at a time (0.96.0): a refresh still on its way when the
      // next is due is not doubled, so a slow server is never sent a growing
      // queue of refreshes from every screen in the meeting.
      var inFlight = false;
      function tick() {
        if (inFlight || doc.hidden || paused()) { return; }
        inFlight = true;
        // A request that never answers (a phone waking, a half-open connection) is
        // given up after 15 seconds, so refreshes never stop for good (0.96.0 review BUG-004).
        var ctl = win.AbortController ? new win.AbortController() : null;
        var timer = ctl ? win.setTimeout(function () { ctl.abort(); }, 15000) : null;
        win.fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" },
          signal: ctl ? ctl.signal : undefined })
          .then(function (r) { return r.ok ? r.text() : null; })
          .then(function (html) {
            if (html === null || paused()) { return; }
            var h = hash(html);
            if (h === last) { return; }
            last = h;
            swap(region, html, win);
          })
          .catch(function () {})
          .then(function () { if (timer) { win.clearTimeout(timer); } inFlight = false; });
      }
      win.setInterval(tick, Math.max(every, 2000));
    });
  }

  return { fieldDirty: fieldDirty, isDirty: isDirty, busy: busy, hash: hash, swap: swap, start: start };
});
