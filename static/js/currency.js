// Thousands separators while typing a dollar amount (owner 2026-12-13).
// Enhances every text box marked data-currency, and every inputmode="decimal"
// text box whose label says dollars ("$" or "dollar"); data-currency="off"
// opts out. Typed "1000000.5" shows as "1,000,000.5"; a leading "$" is
// dropped; at most two decimals. The server accepts commas and a "$" either
// way (core.money.parse_cents), so without this script the boxes still work.
// No inline scripts or handlers (CSP).
(function () {
  "use strict";
  var DOLLARS = /\$|dollar/i;
  var NOT_MONEY = /percent|%|rate\b/i;

  function labelText(input) {
    var text = input.getAttribute("aria-label") || "";
    var labels = input.labels ? Array.prototype.slice.call(input.labels) : [];
    labels.forEach(function (l) { text += " " + l.textContent; });
    if (input.id && !labels.length) {
      var l = document.querySelector('label[for="' + input.id.replace(/"/g, "") + '"]');
      if (l) text += " " + l.textContent;
    }
    return text;
  }

  function isCurrency(input) {
    if (!input || input.tagName !== "INPUT") return false;
    var mark = input.getAttribute("data-currency");
    if (mark === "off") return false;
    var type = (input.getAttribute("type") || "text").toLowerCase();
    if (type !== "text") return false;
    if (mark !== null) return true;
    if (input.getAttribute("inputmode") !== "decimal") return false;
    var text = labelText(input);
    return DOLLARS.test(text) && !NOT_MONEY.test(text);
  }

  // The text with separators, from any typed text; null when it holds no digit.
  // Only plain amounts are reshaped; anything else is left exactly as typed, for
  // the server to refuse (0.106.0 review BUG-005: never "1e5" -> "15").
  var PLAIN = /^\s*[-\u2212]?\s*\$?\s*[-\u2212]?[\d,]*(\.\d{0,2})?\s*$/;

  function format(raw) {
    if (!PLAIN.test(raw)) return raw;
    var neg = /^\s*[-−]/.test(raw) || /^\s*\$\s*[-−]/.test(raw);
    var cleaned = raw.replace(/[^0-9.]/g, "");
    var dot = cleaned.indexOf(".");
    var whole = dot === -1 ? cleaned : cleaned.slice(0, dot);
    var frac = dot === -1 ? null : cleaned.slice(dot + 1).replace(/\./g, "").slice(0, 2);
    whole = whole.replace(/^0+(?=\d)/, "");
    whole = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    if (whole === "" && frac === null && !neg) return "";
    var out = (neg ? "-" : "") + whole + (frac === null ? "" : "." + frac);
    return out;
  }

  // Characters of the text that the formatter keeps (digits and the point).
  function significant(text, upto) {
    return text.slice(0, upto).replace(/[^0-9.]/g, "").length;
  }

  function place(text, count) {
    if (count <= 0) return /^-/.test(text) ? 1 : 0;
    var seen = 0;
    for (var i = 0; i < text.length; i++) {
      if (/[0-9.]/.test(text.charAt(i))) seen++;
      if (seen === count) return i + 1;
    }
    return text.length;
  }

  function apply(input, keepCaret) {
    var before = input.value;
    var after = format(before);
    if (after === before) return;
    var caret = keepCaret && document.activeElement === input ? input.selectionStart : null;
    var count = caret === null ? 0 : significant(before, caret);
    input.value = after;
    if (caret !== null && input.setSelectionRange) {
      var at = place(after, count);
      input.setSelectionRange(at, at);
    }
  }

  function enhance(root) {
    var boxes = (root || document).querySelectorAll("input[data-currency], input[inputmode='decimal']");
    Array.prototype.forEach.call(boxes, function (input) {
      if (input.currencyReady || !isCurrency(input)) return;
      input.currencyReady = true;
      if (input.value) apply(input, false);
    });
  }

  document.addEventListener("input", function (event) {
    var input = event.target;
    if (event.isComposing || !input || input.tagName !== "INPUT") return;
    if (!input.currencyReady && !isCurrency(input)) return;
    input.currencyReady = true;
    apply(input, true);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { enhance(document); });
  } else {
    enhance(document);
  }
  document.addEventListener("htmx:afterSettle", function (event) { enhance(event.target); });
})();
