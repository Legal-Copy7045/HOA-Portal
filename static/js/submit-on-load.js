// <form data-submit-on-load>: sent as soon as the page opens (owner
// 2026-12-16: scanning the meeting's code and signing in is the check-in;
// no extra tap). Without JavaScript the form's own button does it.
(function () {
  "use strict";
  var form = document.querySelector("form[data-submit-on-load]");
  if (!form || form.dataset.sent) return;
  form.dataset.sent = "1";
  var button = form.querySelector("button[type=submit]");
  if (button) button.hidden = true;
  form.submit();
})();
