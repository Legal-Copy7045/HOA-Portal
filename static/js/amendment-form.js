// The guided amendment form (owner 2026-12-20: "If I'm moving from one doc to another, I don't
// need all the boxes"). The type of change is picked first; then only the boxes that change
// uses are shown, with labels in its words. The section's text as it reads today is filled in
// from the portal's copy of the document when it has one. Without JavaScript every box shows
// and the server keeps only the ones the change uses.
(function () {
  "use strict";
  var form = document.querySelector("form[data-amend-form]");
  if (!form) return;
  var today = {};
  var data = document.getElementById("amend-today-text");
  if (data) {
    try { today = JSON.parse(data.textContent) || {}; } catch (e) { today = {}; }
  }
  var docSelect = form.querySelector("select[name=document]");
  var section = form.querySelector("input[name=section]");
  var current = form.querySelector("textarea[name=current_text]");
  var proposed = form.querySelector("textarea[name=proposed_text]");
  var list = document.getElementById("amend-sections");
  var filled = { current: "", proposed: "" };

  function kind() {
    var picked = form.querySelector("input[name=kind]:checked");
    return picked ? picked.value : "";
  }

  function show() {
    var k = kind();
    form.querySelectorAll("[data-amend-rest]").forEach(function (el) { el.hidden = !k; });
    form.querySelectorAll("[data-kinds]").forEach(function (el) {
      var on = el.getAttribute("data-kinds").split(" ").indexOf(k) !== -1;
      el.hidden = !on;
      el.querySelectorAll("input, textarea, select").forEach(function (f) { f.disabled = !on; });
    });
    form.querySelectorAll("label[data-label-default]").forEach(function (label) {
      label.textContent = label.getAttribute("data-label-" + k) || label.getAttribute("data-label-default");
    });
    fill();
  }

  function moveTo() {
    var target = form.querySelector("[data-move-to]");
    if (!target || !docSelect) return;
    for (var i = 0; i < docSelect.options.length; i++) {
      if (docSelect.options[i].value !== docSelect.value) {
        target.textContent = docSelect.options[i].text;
        return;
      }
    }
  }

  function sections() {
    return today[docSelect ? docSelect.value : ""] || {};
  }

  function options() {
    if (!list) return;
    while (list.firstChild) list.removeChild(list.firstChild);
    if (kind() === "add") return;
    Object.keys(sections()).forEach(function (number) {
      var opt = document.createElement("option");
      opt.value = number;
      list.appendChild(opt);
    });
  }

  // Fill today's text only into a box that is empty or still holds what was filled in before,
  // never over the board's own typing.
  function fill() {
    var k = kind();
    if (!section || !current || k === "add" || !k) return;
    var text = sections()[section.value.replace(/^\s*§\s*/, "").trim()];
    if (text === undefined) return;
    if (!current.value.trim() || current.value === filled.current) {
      current.value = text;
      filled.current = text;
    }
    if ((k === "change" || k === "move") && proposed && (!proposed.value.trim() || proposed.value === filled.proposed)) {
      proposed.value = text;
      filled.proposed = text;
    }
  }

  form.querySelectorAll("input[name=kind]").forEach(function (radio) {
    radio.addEventListener("change", function () { options(); show(); });
  });
  if (docSelect) docSelect.addEventListener("change", function () { options(); moveTo(); fill(); });
  if (section) {
    section.addEventListener("change", fill);
    section.addEventListener("input", fill);
  }
  options();
  moveTo();
  show();
})();
