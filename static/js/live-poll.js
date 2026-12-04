// The guided meeting (D-LIVE): a region marked data-live-url is fetched again
// every few seconds (same origin, X-Requested-With) and swapped in place, so
// every board screen, the owners' "Now discussing" and the screen-share
// window follow the chair. HTMX is not loaded in this app (D48); this
// is the same pattern with no inline script (CSP unchanged). The region is
// not swapped while someone is typing in it (a motion being amended).
(function () {
  "use strict";
  var regions = document.querySelectorAll("[data-live-url]");
  Array.prototype.forEach.call(regions, function (region) {
    var url = region.getAttribute("data-live-url");
    if (!url || url.charAt(0) !== "/") { return; }
    var every = parseInt(region.getAttribute("data-live-every") || "3", 10) * 1000;
    function busy() {
      var a = document.activeElement;
      return !!(a && region.contains(a) && /^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName));
    }
    function tick() {
      if (document.hidden || busy()) { return; }
      fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) { if (html !== null && !busy()) { region.innerHTML = html; } })
        .catch(function () {});
    }
    window.setInterval(tick, Math.max(every, 2000));
  });
})();
