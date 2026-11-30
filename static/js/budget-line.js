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
})();
