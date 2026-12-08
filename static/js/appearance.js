/* Live preview for the color chooser (D182): choosing a mode or a scheme
   changes <html data-theme / data-scheme> at once; nothing is saved until the
   form is sent. No inline script (strict CSP). */
(function () {
  "use strict";
  var root = document.documentElement;
  var forms = document.querySelectorAll("form[data-appearance-form]");
  Array.prototype.forEach.call(forms, function (form) {
    var start = {
      theme: root.getAttribute("data-theme"),
      scheme: root.getAttribute("data-scheme"),
    };
    form.addEventListener("change", function (event) {
      var input = event.target;
      if (!input || input.type !== "radio") { return; }
      if (input.hasAttribute("data-preview-mode")) {
        var mode = input.getAttribute("data-preview-mode");
        if (mode === "system") { root.removeAttribute("data-theme"); }
        else { root.setAttribute("data-theme", mode); }
      } else if (input.hasAttribute("data-preview-scheme")) {
        root.setAttribute("data-scheme", input.getAttribute("data-preview-scheme"));
      }
    });
    // Leaving the page unsaved returns to the saved look on the next load: the server draws it.
    form.addEventListener("reset", function () {
      if (start.theme) { root.setAttribute("data-theme", start.theme); } else { root.removeAttribute("data-theme"); }
      // Back to the saved scheme, else the site's default (release review B9).
      root.setAttribute("data-scheme", start.scheme || root.getAttribute("data-site-scheme") || "oak");
    });
  });
})();
