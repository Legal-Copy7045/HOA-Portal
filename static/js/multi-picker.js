// The searchable picker (D-PICKER, owner 2026-12-15: the "Documents from the library" list box
// "could become unwieldy"). Every <select multiple> becomes a type-to-filter box with the chosen
// entries as removable chips, unless it says data-picker="off". The options keep their order (the
// views list documents newest first). Without this script each stays a plain list box that still
// works. No inline scripts or handlers (CSP); everything is built with textContent only. The
// original select stays in the form, hidden, and keeps the choices, so the post is the same as
// without JavaScript. ARIA combobox and listbox pattern: Up/Down move, Enter picks, Escape
// closes. An option's data-hint (a date, a folder) shows as a muted second line.
(function () {
  "use strict";
  var SHOW = 50;
  var counter = 0;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function norm(s) { return (s || "").toLowerCase().replace(/\s+/g, " ").trim(); }

  function setup(select) {
    if (select.multiPickerReady || select.getAttribute("data-picker") === "off") return;
    select.multiPickerReady = true;
    counter += 1;
    var uid = (select.id || "mp" + counter) + "-picker";
    var noun = select.getAttribute("data-picker-noun") || "entry";
    var nouns = select.getAttribute("data-picker-nouns") || noun + "s";

    var box = el("div", "home-picker multi-picker");
    box.setAttribute("data-multi-picker", "");
    var chips = el("ul", "home-picker-chips");
    var input = el("input");
    input.type = "text";
    input.id = uid;
    input.autocomplete = "off";
    input.setAttribute("data-picker-search", "");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    var list = el("ul", "home-picker-list");
    list.id = uid + "-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    input.setAttribute("aria-controls", list.id);
    var status = el("p", "sr-only");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    var label = select.id ? document.querySelector("label[for='" + select.id + "']") : null;
    var name = label ? label.textContent.replace(/\s+/g, " ").trim() : (select.getAttribute("aria-label") || nouns);
    if (label) label.setAttribute("for", input.id);
    else input.setAttribute("aria-label", name);
    chips.setAttribute("aria-label", name + ": chosen");
    if (select.getAttribute("aria-describedby")) input.setAttribute("aria-describedby", select.getAttribute("aria-describedby"));
    if (select.getAttribute("aria-invalid")) input.setAttribute("aria-invalid", select.getAttribute("aria-invalid"));

    select.parentNode.insertBefore(box, select);
    box.appendChild(chips);
    box.appendChild(input);
    box.appendChild(list);
    box.appendChild(status);
    box.appendChild(select);
    select.hidden = true;
    select.setAttribute("aria-hidden", "true");
    select.tabIndex = -1;

    var shown = [];
    var active = -1;

    function all() { return Array.prototype.filter.call(select.options, function (o) { return !o.disabled && o.value !== ""; }); }
    function say(text) { status.textContent = text; }

    function renderChips() {
      chips.textContent = "";
      var picked = all().filter(function (o) { return o.selected; });
      picked.forEach(function (o) {
        var li = el("li", "home-picker-chip");
        li.appendChild(el("span", "home-picker-chip-label", o.textContent));
        var remove = el("button", "home-picker-remove");
        remove.type = "button";
        remove.setAttribute("aria-label", "Remove " + o.textContent);
        remove.appendChild(el("span", null, "×")).setAttribute("aria-hidden", "true");
        remove.addEventListener("click", function () {
          o.selected = false;
          select.dispatchEvent(new Event("change", { bubbles: true }));
          renderChips();
          say(o.textContent + " removed.");
          input.focus();
        });
        li.appendChild(remove);
        chips.appendChild(li);
      });
      chips.hidden = picked.length === 0;
      input.placeholder = picked.length ? "Add another " + noun : (select.getAttribute("data-placeholder") || "Type to search the " + nouns);
    }

    function close() {
      list.hidden = true;
      list.textContent = "";
      shown = [];
      active = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function highlight(i) {
      var items = list.querySelectorAll("[data-index]");
      Array.prototype.forEach.call(items, function (li, j) { li.setAttribute("aria-selected", j === i ? "true" : "false"); });
      active = i;
      if (i >= 0 && items[i]) {
        input.setAttribute("aria-activedescendant", items[i].id);
        if (items[i].scrollIntoView) items[i].scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function choose(i) {
      var o = shown[i];
      if (!o) return;
      o.selected = true;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      input.value = "";
      renderChips();
      say(o.textContent + " added.");
      close();
    }

    function open() {
      var words = norm(input.value).split(" ").filter(Boolean);
      var matches = all().filter(function (o) {
        if (o.selected) return false;
        var text = norm(o.textContent + " " + (o.getAttribute("data-hint") || ""));
        return words.every(function (w) { return text.indexOf(w) !== -1; });
      });
      shown = matches.slice(0, SHOW);
      list.textContent = "";
      active = -1;
      if (!shown.length) {
        var none = el("li", "home-picker-empty", words.length ? "Nothing matches. Try fewer words." : "Everything is chosen.");
        none.setAttribute("role", "option");
        none.setAttribute("aria-disabled", "true");
        list.appendChild(none);
        say("Nothing matches.");
      } else {
        shown.forEach(function (o, i) {
          var li = el("li", "home-picker-option");
          li.id = uid + "-opt-" + i;
          li.setAttribute("role", "option");
          li.setAttribute("aria-selected", "false");
          li.setAttribute("data-index", String(i));
          li.appendChild(el("span", null, o.textContent));
          var hint = o.getAttribute("data-hint");
          if (hint) li.appendChild(el("span", "small muted", hint));
          // mousedown, not click: picks before the box loses focus.
          li.addEventListener("mousedown", function (e) { e.preventDefault(); choose(i); });
          list.appendChild(li);
        });
        if (matches.length > shown.length) {
          var more = el("li", "home-picker-empty", (matches.length - shown.length) + " more: type to narrow the list.");
          more.setAttribute("aria-disabled", "true");
          list.appendChild(more);
        }
        say(matches.length + " " + (matches.length === 1 ? noun : nouns) + " found. Use the up and down arrows to choose.");
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    input.addEventListener("input", open);
    input.addEventListener("focus", open);
    input.addEventListener("click", function () { if (list.hidden) open(); });
    input.addEventListener("blur", function () { setTimeout(close, 120); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (list.hidden) open();
        if (shown.length) highlight(Math.min(active + 1, shown.length - 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (shown.length) highlight(Math.max(active - 1, 0));
      } else if (e.key === "Enter") {
        // Never submits the form from the search box.
        e.preventDefault();
        if (!list.hidden && active >= 0) choose(active);
        else if (!list.hidden && shown.length === 1) choose(0);
      } else if (e.key === "Escape") {
        if (!list.hidden) { e.preventDefault(); close(); }
      } else if (e.key === "Backspace" && !input.value) {
        var picked = all().filter(function (o) { return o.selected; });
        var last = picked[picked.length - 1];
        if (last) {
          last.selected = false;
          // Same as a chip's remove button: tell the form, refresh an open list (0.113 review BUG-003).
          select.dispatchEvent(new Event("change", { bubbles: true }));
          renderChips();
          if (!list.hidden) open();
          say(last.textContent + " removed.");
        }
      }
    });
    // A required list: the hidden select can't show the browser's message, so the search box does.
    if (select.required && select.form) {
      select.required = false;
      select.form.addEventListener("submit", function (e) {
        // A Cancel-style button (formnovalidate) still goes through (0.113 review BUG-006).
        if ((e.submitter && e.submitter.formNoValidate) || select.form.noValidate) return;
        if (all().some(function (o) { return o.selected; })) return;
        e.preventDefault();
        input.setCustomValidity("Choose at least one " + noun + ".");
        input.reportValidity();
      });
      select.addEventListener("change", function () { input.setCustomValidity(""); });
    }
    // A form reset clears the chips too.
    if (select.form) select.form.addEventListener("reset", function () { setTimeout(renderChips, 0); });
    renderChips();
  }

  function init(root) {
    Array.prototype.forEach.call((root || document).querySelectorAll("select[multiple]"), setup);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { init(); });
  else init();
})();
