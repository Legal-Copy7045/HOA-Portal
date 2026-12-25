// Small form helpers for owner pages (no inline scripts: CSP). Every page
// works without them; they only make long forms shorter and clearer.
(function () {
  "use strict";

  // <div data-guidance-for="id_project_type"><p data-type="Fence">...</p></div>
  // shows only the guidance for the kind of project chosen.
  // The choice is a select, or a group of tick-boxes ([data-choice-group]
  // holds them): the guidance of every ticked kind shows.
  function chosenValues(control) {
    if (control.tagName === "SELECT") return [control.value];
    return Array.prototype.map.call(control.querySelectorAll("input:checked"), function (i) { return i.value; });
  }
  document.querySelectorAll("[data-guidance-for]").forEach(function (box) {
    var id = box.getAttribute("data-guidance-for");
    var control = document.getElementById(id);
    if (!control) return;
    function update() {
      var values = chosenValues(control);
      var any = false;
      box.querySelectorAll("[data-type]").forEach(function (p) {
        var match = values.indexOf(p.getAttribute("data-type")) !== -1;
        p.hidden = !match;
        any = any || match;
      });
      box.hidden = !any;
    }
    control.addEventListener("change", update);
    update();
  });

  // <div data-show-if="location=other"> is shown only while the field named
  // "location" in the same form has that value ("mode=a|b": either value).
  // <textarea data-required-if="position=objected"> is required only then.
  function refresh(form) {
    form.querySelectorAll("[data-show-if], [data-required-if]").forEach(function (el) {
      var rule = el.getAttribute("data-show-if") || el.getAttribute("data-required-if");
      var parts = rule.split("=");
      var field = form.elements[parts[0]];
      if (!field) return;
      var wanted = parts[1].split("|");
      var on;
      if (field.length !== undefined && field.tagName !== "SELECT") {
        // A group of tick-boxes or radio buttons: on while a named one is ticked.
        on = Array.prototype.some.call(field, function (i) { return i.checked && wanted.indexOf(i.value) !== -1; });
      } else {
        // A checkbox counts as its value only while ticked ("opt_in=on").
        var value = field.type === "checkbox" ? (field.checked ? field.value : "") : field.value;
        on = wanted.indexOf(value) !== -1;
      }
      if (el.hasAttribute("data-show-if")) {
        el.hidden = !on;
      } else {
        el.required = on;
        var mark = form.querySelector("[data-required-mark-for='" + el.id + "']");
        if (mark) mark.hidden = !on;
      }
    });
  }
  document.querySelectorAll("form").forEach(function (form) {
    if (!form.querySelector("[data-show-if], [data-required-if]")) return;
    form.addEventListener("change", function () { refresh(form); });
    refresh(form);
  });

  // A link to #some-panel opens that collapsed panel.
  function openTarget() {
    if (!location.hash || location.hash.length < 2) return;
    var target = document.getElementById(location.hash.slice(1));
    for (var el = target; el; el = el.parentElement) {
      if (el.tagName === "DETAILS") el.open = true;
    }
  }
  window.addEventListener("hashchange", openTarget);
  openTarget();

  // <div class="stepper"><button data-step="-1">…<input type=number>…<button data-step="1">
  // − / + buttons beside a number box (event RSVP counts, 0.77.0). Without
  // JavaScript the buttons are hidden and the number box works alone.
  document.querySelectorAll(".stepper").forEach(function (box) {
    var input = box.querySelector("input[type=number]");
    if (!input) return;
    box.classList.add("is-live");
    box.querySelectorAll("button[data-step]").forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () {
        var min = parseInt(input.min || "0", 10), max = parseInt(input.max || "99", 10);
        var value = (parseInt(input.value || "0", 10) || 0) + parseInt(button.getAttribute("data-step"), 10);
        input.value = String(Math.max(min, Math.min(max, value)));
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
  });

  // <form data-autosubmit>: a choice saves as soon as it is picked (My
  // profile's Email updates, 0.108, owner 2026-12-14). The form posts as
  // usual; with JavaScript its Save button is hidden, without it the button
  // stays.
  document.querySelectorAll("form[data-autosubmit]").forEach(function (form) {
    form.querySelectorAll("[data-autosubmit-button]").forEach(function (b) { b.hidden = true; });
    form.addEventListener("change", function (e) {
      var t = e.target;
      if (t && ((t.type === "radio" && t.checked) || (t.type === "checkbox" && t.classList.contains("switch")))) {
        if (form.requestSubmit) { form.requestSubmit(); } else { form.submit(); }
      }
    });
  });
})();
