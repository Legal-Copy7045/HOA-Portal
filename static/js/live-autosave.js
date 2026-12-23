// Autosave for the chair's live meeting (0.90.0, D195): a form marked
// data-autosave is posted in the background (same origin, CSRF token from the
// form, X-Requested-With) a moment after typing stops and when a field loses
// the focus. Once saved, each field's saved value becomes its default, so the live
// page (live-poll.js) sees nothing left unsaved and resumes its updates; what was
// typed while it was being saved stays unsaved until its own save. One save at a
// time per form, so older words never land after newer ones.
// "Saved 7:21 PM" (or the refusal) shows in the form's [data-autosave-status].
// Delegated from the document, so it keeps working after the region is
// swapped. No inline script (CSP unchanged).
(function () {
  "use strict";
  var WAIT = 1200;
  var timers = new WeakMap();
  var sending = new WeakMap(); // form -> true while a save is on its way
  var again = new WeakMap(); // form -> true when it changed meanwhile

  function formOf(el) {
    return el && el.closest ? el.closest("form[data-autosave]") : null;
  }

  // What the form holds now, as steps that make exactly that the saved values.
  function snapshot(form) {
    return Array.prototype.map.call(form.elements, function (el) {
      if (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && el.type !== "hidden")) {
        if (el.type === "checkbox" || el.type === "radio") {
          var checked = el.checked;
          return function () {
            var now = el.checked;
            el.defaultChecked = checked;
            el.checked = now;
          };
        }
        var value = el.value;
        return function () {
          var now = el.value;
          el.defaultValue = value;
          if (el.value !== now) { el.value = now; }
        };
      }
      if (el.tagName === "SELECT") {
        var picked = Array.prototype.map.call(el.options, function (o) { return o.selected; });
        return function () {
          var now = Array.prototype.map.call(el.options, function (o) { return o.selected; });
          Array.prototype.forEach.call(el.options, function (o, i) { o.defaultSelected = !!picked[i]; });
          Array.prototype.forEach.call(el.options, function (o, i) { o.selected = now[i]; });
        };
      }
      return null;
    }).filter(Boolean);
  }

  function show(form, text, bad) {
    var out = form.querySelector("[data-autosave-status]");
    if (!out) { return; }
    out.textContent = text;
    out.classList.toggle("error", !!bad);
  }

  function save(form) {
    var t = timers.get(form);
    if (t) { window.clearTimeout(t); timers.delete(form); }
    if (sending.get(form)) { again.set(form, true); return; }
    sending.set(form, true);
    var settle = snapshot(form);
    show(form, "Saving...");
    // A connection that hangs must not hold back the saves that wait for this one.
    var stop = window.AbortController ? new AbortController() : null;
    var limit = window.setTimeout(function () { if (stop) { stop.abort(); } }, 15000);
    window.fetch(form.action, {
      method: "POST",
      signal: stop ? stop.signal : undefined,
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest" }
    }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, data: data }; });
    }).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        settle.forEach(function (step) { step(); });
        show(form, res.data.saved || "Saved");
      } else {
        show(form, (res.data && res.data.error) || "Not saved: try again.", true);
      }
    }).catch(function () { show(form, "Not saved: check your connection.", true); }).then(function () {
      window.clearTimeout(limit);
      sending.delete(form);
      if (again.get(form)) { again.delete(form); save(form); }
    });
  }

  document.addEventListener("input", function (e) {
    var form = formOf(e.target);
    if (!form) { return; }
    var t = timers.get(form);
    if (t) { window.clearTimeout(t); }
    timers.set(form, window.setTimeout(function () { save(form); }, WAIT));
  });
  document.addEventListener("change", function (e) {
    var form = formOf(e.target);
    if (form && e.target.tagName === "SELECT") { save(form); }
  });
  document.addEventListener("focusout", function (e) {
    var form = formOf(e.target);
    if (form && timers.get(form)) { save(form); }
  });
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form && form.hasAttribute && form.hasAttribute("data-autosave")) {
      e.preventDefault();
      save(form);
    }
  });
})();
