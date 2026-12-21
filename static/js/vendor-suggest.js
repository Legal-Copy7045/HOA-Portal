// Vendor reviews (D140): a type-ahead under the search box of the Vendor
// reviews list and of "Write a review". Enhances [data-vendor-suggest]; without
// this script the box is a plain search form. No inline scripts or handlers
// (CSP); results (business name and trade only) are built with textContent.
(function () {
  "use strict";
  var DELAY = 180;
  var MIN = 2;

  function setup(input) {
    if (input.vendorSuggestReady) return;
    input.vendorSuggestReady = true;
    var url = input.getAttribute("data-suggest-url");
    if (!url) return;
    var list = document.createElement("ul");
    list.className = "vendor-suggest-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    input.parentNode.insertBefore(list, input.nextSibling);
    var timer = null;
    var last = null;

    function show(results) {
      list.textContent = "";
      results.forEach(function (r) {
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        var a = document.createElement("a");
        a.href = r.url;
        a.textContent = r.name + " (" + r.trade + ")";
        li.appendChild(a);
        list.appendChild(li);
      });
      list.hidden = !results.length;
    }

    input.addEventListener("input", function () {
      var q = input.value.trim();
      clearTimeout(timer);
      if (q.length < MIN) { list.hidden = true; last = null; return; }
      timer = setTimeout(function () {
        if (q === last) return;
        last = q;
        fetch(url + "?q=" + encodeURIComponent(q), {
          credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" }
        })
          .then(function (r) { return r.ok ? r.json() : { results: [] }; })
          .then(function (data) { if (input.value.trim() === q) show((data && data.results) || []); })
          .catch(function () { /* the plain search still works */ });
      }, DELAY);
    });
    input.addEventListener("keydown", function (e) { if (e.key === "Escape") list.hidden = true; });
  }

  Array.prototype.forEach.call(document.querySelectorAll("[data-vendor-suggest]"), setup);
})();
