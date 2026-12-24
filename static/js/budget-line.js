// Budget line forms: "Left to place" updates while a person types (owner,
// 2026-11-29). No inline script (CSP); the page renders the same line on the
// server (ledger/budget_versions.py placement / placement_text), so it reads
// without this file. Amounts are parsed to integer cents, never floats.
(function () {
  "use strict";

  // "1,234.5" or "$1234.56" -> 123456; "" -> null; anything else -> NaN.
  function cents(text) {
    var raw = (text || "").trim().replace(/[$,]/g, "");
    if (raw === "") return null;
    var m = /^(-?)(\d{1,9})(?:\.(\d{1,2}))?$/.exec(raw);
    if (!m) return NaN;
    var value = parseInt(m[2], 10) * 100 + parseInt(((m[3] || "") + "00").slice(0, 2), 10);
    return m[1] ? -value : value;
  }

  function money(c) {
    var sign = c < 0 ? "-" : "";
    c = Math.abs(c);
    var dollars = Math.floor(c / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    var rest = (c % 100).toString();
    return sign + "$" + dollars + "." + (rest.length < 2 ? "0" + rest : rest);
  }

  function update(form) {
    var out = form.querySelector("[data-placed]");
    if (!out) return;
    var year = cents(form.querySelector("[data-year]").value);
    var placed = 0, filled = 0, bad = false;
    form.querySelectorAll("[data-month]").forEach(function (box) {
      var c = cents(box.value);
      if (c === null) return;
      if (isNaN(c)) { bad = true; return; }
      placed += c;
      filled += 1;
    });
    var text, tone;
    if (bad || (year !== null && isNaN(year))) {
      text = "Check the amounts: numbers like 500 or 416.66.";
      tone = "warning";
    } else if (filled === 0) {
      text = "No months entered: the year is spread evenly.";
      tone = "neutral";
    } else if (year === null) {
      text = "Months add up to " + money(placed);
      tone = "neutral";
    } else {
      var head = "Placed " + money(placed) + " of " + money(year);
      if (placed < year) { text = head + " · " + money(year - placed) + " left to place"; tone = "info"; }
      else if (placed > year) { text = head + " · " + money(placed - year) + " over"; tone = "warning"; }
      else { text = head + " · All placed"; tone = "success"; }
    }
    var span = document.createElement("span");
    span.className = "status tone-" + tone;
    span.textContent = text;
    out.replaceChildren(span);
  }

  document.querySelectorAll("form[data-budget-line]").forEach(function (form) {
    form.addEventListener("input", function () { update(form); });
  });

  // Restating a line (owner, 2026-12-15): months that have begun are locked
  // as budgeted. Changing the year spreads what the locked months (and any
  // open month before the effective month) do not already hold over the
  // months from the effective month on, the cents remainder in the last, as
  // the server does (budget_versions._restated_months); "Spread over open
  // months" does it again; changing a month makes the year follow. Without
  // this file the server spreads a changed year itself.
  var effective = document.getElementById("reff");
  document.querySelectorAll("[data-restate-line]").forEach(function (row) {
    var year = row.querySelector("[data-restate-year]");
    var button = row.querySelector("[data-restate-spread]");
    var open = Array.prototype.slice.call(row.querySelectorAll("[data-restate-month]"));
    var locked = Array.prototype.slice.call(row.querySelectorAll("[data-restate-locked]"));
    if (!year || !open.length) return;
    function plain(c) {
      var rest = (c % 100).toString();
      return Math.floor(c / 100) + "." + (rest.length < 2 ? "0" + rest : rest);
    }
    function spread() {
      var total = cents(year.value);
      if (total === null || isNaN(total)) return;
      var skip = effective ? Math.max(0, Math.min(effective.selectedIndex, open.length - 1)) : 0;
      var held = 0;
      locked.forEach(function (box) { held += cents(box.value) || 0; });
      open.slice(0, skip).forEach(function (box) { held += cents(box.value) || 0; });
      var rest = total - held;
      if (rest < 0) { year.setCustomValidity("Less than the locked months already budget (" + money(held) + ")."); year.reportValidity(); return; }
      year.setCustomValidity("");
      var boxes = open.slice(skip), base = Math.floor(rest / boxes.length);
      boxes.forEach(function (box, i) {
        box.value = plain(i === boxes.length - 1 ? rest - base * (boxes.length - 1) : base);
      });
    }
    function follow() {
      var total = 0, bad = false;
      locked.concat(open).forEach(function (box) {
        var c = cents(box.value);
        if (c === null) return;
        if (isNaN(c)) bad = true; else total += c;
      });
      if (!bad) { year.value = plain(total); year.setCustomValidity(""); }
    }
    year.addEventListener("change", spread);
    open.forEach(function (box) { box.addEventListener("change", follow); });
    if (button) { button.hidden = false; button.addEventListener("click", spread); }
  });

  // A restatement's "Add another line" (owner, 2026-11-30): three blank rows
  // come from the server (they work without this file); the button, hidden
  // without script, adds a copy of a pristine row, numbered on.
  document.querySelectorAll("[data-new-lines]").forEach(function (box) {
    var rows = box.querySelectorAll("[data-new-line]");
    var button = box.querySelector("[data-add-new-line]");
    if (!rows.length || !button) return;
    var pristine = rows[rows.length - 1].cloneNode(true);
    var count = rows.length;
    button.hidden = false;
    button.addEventListener("click", function () {
      if (count >= 30) { button.hidden = true; return; }
      count += 1;
      var row = pristine.cloneNode(true);
      row.querySelectorAll("[role=alert]").forEach(function (el) { el.remove(); });
      row.querySelectorAll("[id], [for], [name], [data-budget-category]").forEach(function (el) {
        ["id", "for", "name", "data-budget-category"].forEach(function (attr) {
          var v = el.getAttribute(attr);
          if (v) el.setAttribute(attr, v.replace(/^(new|n[kcna])\d+/, "$1" + count));
        });
      });
      row.querySelectorAll("input").forEach(function (el) { el.value = ""; });
      row.querySelectorAll("option").forEach(function (el) { el.selected = false; });
      var type = row.querySelector("[data-budget-type]");
      if (type) type.value = "expense";
      button.parentNode.before(row);
      var select = row.querySelector("select[data-budget-category]");
      if (select) wire(select);
      var first = row.querySelector("select, input");
      if (first) first.focus();
      if (count >= 30) button.hidden = true;
    });
  });

  // Type and Category (owner, 2026-11-30): one Category select whose
  // options carry their list ("income:..." or "expense:..."). Without this
  // file both lists show under their own headings and the server takes only
  // the one matching the Type; with it, only the Type's list is shown and it
  // swaps at once when the Type changes.
  document.querySelectorAll("select[data-budget-category]").forEach(wire);

  function wire(select) {
    var form = select.form;
    var type = form && form.elements[select.getAttribute("data-budget-category")];
    if (!type) return;
    // Each list keeps its headings (owner 2026-12-16: the expense accounts
    // under the chart of accounts' headings): a list is its option groups,
    // each with the options that belong to that list.
    // The saved category, read before its option moves: taking the chosen option out
    // of the select empties the select's value.
    var saved = select.value;
    var blank = null, lists = { income: [], expense: [] };
    Array.prototype.slice.call(select.children).forEach(function (child) {
      if (child.tagName === "OPTION") {
        if (child.value === "") blank = child;
        return;
      }
      var opts = Array.prototype.slice.call(child.querySelectorAll("option"));
      ["income", "expense"].forEach(function (kind) {
        var mine = opts.filter(function (o) { return o.value.split(":")[0] === kind; });
        if (!mine.length) return;
        var group = child.cloneNode(false);
        mine.forEach(function (o) { group.appendChild(o); });
        lists[kind].push(group);
      });
    });
    function swap() {
      var chosen = saved || select.value;
      saved = "";
      var groups = lists[type.value] || [];
      select.replaceChildren();
      if (blank) select.appendChild(blank);
      groups.forEach(function (g) { select.appendChild(g); });
      var keep = groups.some(function (g) {
        return Array.prototype.some.call(g.children, function (o) { return o.value === chosen; });
      });
      select.value = keep ? chosen : "";
    }
    type.addEventListener("change", swap);
    swap();
  }
})();
