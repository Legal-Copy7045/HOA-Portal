// The portal's join page (owner 2026-12-16): "Join the online meeting" logs the join, opens
// the video link (Teams, Zoom...) in a new window and moves this window on to the meeting
// page. Owner 2026-12-20: the form used to post into the new window and be redirected to the
// video link there, which the site's form-action policy blocks (an untitled blank page). Now
// a window is opened from the click (so no pop-up blocker stops it), the join is posted in
// the background, and the window is sent to the link the answer gives. Without JavaScript the
// form posts here and the page comes back with the link to open.
(function () {
  "use strict";
  document.querySelectorAll("form[data-join-fetch]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var then = form.getAttribute("data-join-then") || "";
      var win = window.open("", "_blank");
      if (win) {
        try { win.opener = null; } catch (e) { /* already cut */ }
      }
      fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch", Accept: "application/json" }
      }).then(function (r) {
        return r.json().then(function (data) { return { ok: r.ok, data: data }; });
      }).then(function (res) {
        var url = res.data && res.data.url;
        if (!res.ok || typeof url !== "string" || url.indexOf("https://") !== 0) {
          if (win) win.close();
          window.location.reload(); // the page shows why
          return;
        }
        if (win) {
          win.location.replace(url);
        } else {
          window.open(url, "_blank", "noopener,noreferrer");
        }
        // Only a path on this site: never "//host" or "/\\host" (CodeQL js/xss-through-dom).
        if (then.charAt(0) === "/" && then.charAt(1) !== "/" && then.charAt(1) !== "\\") window.location.assign(then);
      }).catch(function () {
        if (win) win.close();
        window.location.reload();
      });
    });
  });
})();
