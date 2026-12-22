// The portal's join page (owner 2026-12-16): "Join the online meeting" posts
// to a new window (which goes on to the video link) and this window moves on
// to the meeting page. Without JavaScript the new window still opens and the
// "Go to the meeting page" link stays.
(function () {
  "use strict";
  document.querySelectorAll("form[data-join-then]").forEach(function (form) {
    form.addEventListener("submit", function () {
      var then = form.getAttribute("data-join-then");
      // Only a path on this site: never "//host" or "/\\host" (CodeQL js/xss-through-dom).
      if (!then || then.charAt(0) !== "/" || then.charAt(1) === "/" || then.charAt(1) === "\\") return;
      window.setTimeout(function () { window.location.assign(then); }, 400);
    });
  });
})();
