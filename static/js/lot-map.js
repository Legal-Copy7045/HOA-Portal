// The lot map (owner 2026-12-10): a lightbox on the Neighbor directory.
// Pointing at a lot shows its card beside the pointer; a click, a tap or
// Enter keeps it in the panel. The cards are the list under the map, copied.
(function () {
  "use strict";

  function info(map, id) {
    return map.querySelector('[data-lot-info="' + id + '"]');
  }

  function fill(target, source) {
    target.replaceChildren();
    if (source) {
      Array.prototype.forEach.call(source.childNodes, function (n) {
        target.appendChild(n.cloneNode(true));
      });
    }
  }

  function setUp(map) {
    var tip = map.querySelector("[data-lot-tip]");
    var panel = map.querySelector("[data-lot-panel]");
    var canvas = map.querySelector(".lot-map-canvas");
    var chosen = null;

    function showTip(lot, x, y) {
      fill(tip, info(map, lot.getAttribute("data-lot")));
      var box = canvas.getBoundingClientRect();
      tip.hidden = false;
      var left = Math.min(x - box.left + 14, box.width - tip.offsetWidth - 4);
      var top = y - box.top + 14;
      if (top + tip.offsetHeight > box.height) top = y - box.top - tip.offsetHeight - 10;
      tip.style.left = Math.max(4, left) + "px";
      tip.style.top = Math.max(4, top) + "px";
    }

    function hideTip() {
      tip.hidden = true;
    }

    function choose(lot) {
      if (chosen) chosen.classList.remove("is-chosen");
      chosen = lot;
      lot.classList.add("is-chosen");
      fill(panel, info(map, lot.getAttribute("data-lot")));
    }

    map.querySelectorAll(".lot-map-lot").forEach(function (lot) {
      lot.addEventListener("pointermove", function (e) {
        if (e.pointerType === "mouse") showTip(lot, e.clientX, e.clientY);
      });
      lot.addEventListener("pointerleave", hideTip);
      lot.addEventListener("focus", function () {
        var r = lot.getBoundingClientRect();
        showTip(lot, r.left + r.width / 2, r.top + r.height / 2);
      });
      lot.addEventListener("blur", hideTip);
      lot.addEventListener("click", function () {
        hideTip();
        choose(lot);
      });
      lot.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          hideTip();
          choose(lot);
        }
      });
    });

    var mine = map.querySelector(".lot-map-lot.is-mine");
    if (mine) choose(mine);
  }

  document.querySelectorAll("[data-lot-map]").forEach(setUp);

  document.querySelectorAll("[data-lot-map-open]").forEach(function (link) {
    var dialog = document.getElementById(link.getAttribute("data-lot-map-open"));
    if (!dialog || typeof dialog.showModal !== "function") return;
    link.addEventListener("click", function (e) {
      e.preventDefault();
      dialog.showModal();
    });
    dialog.querySelectorAll("[data-lot-map-close]").forEach(function (b) {
      b.addEventListener("click", function () {
        dialog.close();
      });
    });
    dialog.addEventListener("click", function (e) {
      if (e.target === dialog) dialog.close();
    });
  });
})();
