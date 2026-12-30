// The public Verify page (D-VERIFY-REDESIGN): choosing or dropping a PDF checks
// it at once. Without JavaScript the form's own button does it. The button shows
// while a file is chosen, so a check that did not go through can be sent again.
(function () {
  "use strict";
  function ready(root) {
    Array.prototype.forEach.call(root.querySelectorAll("form[data-verify-file]"), function (form) {
      var input = form.querySelector("input[type=file]");
      var send = form.querySelector("[data-file-send]");
      if (send) send.hidden = !(input && input.files && input.files.length);
    });
  }
  document.addEventListener("change", function (event) {
    var form = event.target.closest ? event.target.closest("form[data-verify-file]") : null;
    if (!form || event.target.type !== "file") return;
    ready(document);
    if (!event.target.files.length) return;
    var words = form.querySelector("[data-file-words]");
    if (words) words.textContent = event.target.files[0].name;
    if (form.requestSubmit) form.requestSubmit(form.querySelector("button[type=submit]"));
  });
  // One file at a time: no other is chosen while one is being checked.
  document.addEventListener("click", function (event) {
    var form = event.target.closest ? event.target.closest("form[data-verify-file][aria-busy=true]") : null;
    if (form && event.target.type === "file") event.preventDefault();
  });
  document.addEventListener("hoa:content-replaced", function (event) { ready(event.detail.root); });
  ready(document);
})();
