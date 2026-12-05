// The Inbox's File under type-ahead (0.77.0, owner 2026-12-05). Enhances every
// [data-item-find] search box: a short pause after typing, it asks the
// server for the matching items (the same scoped lookup as the Find button)
// and puts the returned piece of the page in the element named by
// data-find-target. Without this script the box and its Find button work as
// a plain search. No inline scripts or handlers (CSP); the piece is parsed
// as inert HTML (scripts in it never run) and moved into place.
(function () {
  "use strict";
  var DELAY = 250;
  var MIN = 2;

  function setup(input) {
    if (input.itemFindReady) return;
    input.itemFindReady = true;
    var url = input.getAttribute("data-find-url");
    var target = document.getElementById(input.getAttribute("data-find-target") || "");
    if (!url || !target) return;
    var timer = null;
    var last = input.value.trim();
    var asked = 0;

    function put(html) {
      var doc = new DOMParser().parseFromString(html, "text/html");
      var nodes = Array.prototype.slice.call(doc.body.childNodes);
      target.textContent = "";
      nodes.forEach(function (node) { target.appendChild(document.adoptNode(node)); });
    }

    function run(force) {
      var q = input.value.trim();
      if (!force && q === last) return;
      last = q;
      var mine = ++asked;
      if (q.length < MIN) { target.textContent = ""; return; }
      fetch(url + (url.indexOf("?") < 0 ? "?" : "&") + "q=" + encodeURIComponent(q), {
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest", Accept: "text/html" }
      })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) { if (html !== null && mine === asked) put(html); })
        .catch(function () { /* the plain Find still works */ });
    }

    input.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () { run(false); }, DELAY);
    });
    input.addEventListener("keydown", function (e) {
      // Enter looks the items up at once instead of sending the surrounding
      // form (on the Inbox list that form also files with tags).
      if (e.key === "Enter") {
        e.preventDefault();
        clearTimeout(timer);
        run(true);
      }
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll("[data-item-find]"), setup);
})();
