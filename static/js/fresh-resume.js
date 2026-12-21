// Finish saving a change after the passkey or app check (no inline
// scripts: CSP). The page's Save button does the same without it.
(function () {
  "use strict";
  var form = document.getElementById("fresh-resume-form");
  if (!form || form.getAttribute("data-auto-submit") !== "1") return;
  form.setAttribute("data-auto-submit", "0"); // once
  HTMLFormElement.prototype.submit.call(form);
})();
