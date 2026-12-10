// Autosave for the chair's live meeting (0.90.0, D195): a form marked
// data-autosave is posted in the background (same origin, CSRF token from the
// form, X-Requested-With) a moment after typing stops and when a field loses
// the focus. Once saved, each field's value becomes its default, so the live
// page (live-poll.js) sees nothing left unsaved and resumes its updates.
// "Saved 7:21 PM" (or the refusal) shows in the form's [data-autosave-status].
// Delegated from the document, so it keeps working after the region is
// swapped. No inline script (CSP unchanged).
(function () {
  "use strict";
  var WAIT = 1200;
  var timers = new WeakMap();

  function formOf(el) {
    return el && el.closest ? el.closest("form[data-autosave]") : null;
  }

  function settle(form) {
    var els = form.elements;
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && el.type !== "hidden")) {
        if (el.type === "checkbox" || el.type === "radio") { el.defaultChecked = el.checked; }
        else { el.defaultValue = el.value; }
      } else if (el.tagName === "SELECT") {
        for (var j = 0; j < el.options.length; j++) { el.options[j].defaultSelected = el.options[j].selected; }
      }
    }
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
    show(form, "Saving...");
    window.fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest" }
    }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, data: data }; });
    }).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        settle(form);
        show(form, res.data.saved || "Saved");
      } else {
        show(form, (res.data && res.data.error) || "Not saved: try again.", true);
      }
    }).catch(function () { show(form, "Not saved: check your connection.", true); });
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
