// Filter a list as you type (owner 2026-12-16: attendance lists must not be a
// long scroll). Enhances every input[data-name-filter]: the list named by
// data-filter-target keeps only items whose data-name contains the typed text
// (case ignored), and the element named by data-filter-empty shows when none
// match. No inline scripts (CSP). Re-applied after the live poll swaps the
// region in (the poll pauses while the box holds text, live-poll.js).
(function () {
  "use strict";

  function apply(input) {
    var list = document.getElementById(input.getAttribute("data-filter-target") || "");
    if (!list) return;
    var q = input.value.trim().toLowerCase();
    var shown = 0;
    Array.prototype.forEach.call(list.querySelectorAll("[data-name]"), function (item) {
      var hit = !q || (item.getAttribute("data-name") || "").toLowerCase().indexOf(q) >= 0;
      item.hidden = !hit;
      if (hit) shown++;
    });
    var empty = document.getElementById(input.getAttribute("data-filter-empty") || "");
    if (empty) empty.hidden = shown > 0;
  }

  document.addEventListener("input", function (event) {
    var input = event.target;
    if (input && input.matches && input.matches("input[data-name-filter]")) apply(input);
  });
})();
