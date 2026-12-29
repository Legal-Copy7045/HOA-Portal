// Placing signatures on a PDF's pages before sending (D-ESIGN-PLACE).
// [data-place]: the signers beside one page of the document. The worker draws
// each page; this asks for it, waits, and shows the picture. A click puts the
// chosen signer's signature there (its left end and foot at the click); it can
// be dragged, moved with the arrow keys or the Move buttons, and removed. The
// places go back in the hidden "places" field as numbers only:
// [{"person": id, "page": n, "x": share of the width, "y": share of the height}].
// The server works out and checks the real places. No inline scripts (CSP).
(function () {
  "use strict";

  var ASK_EVERY = 700; // ms between two asks for a page still being drawn
  var GIVE_UP = 90000; // ms before saying it takes too long
  var NEAR_X = 104, NEAR_Y = 20; // points: as documents/esign_place.py

  // Send for signature: the button says when a step follows.
  var choice = document.querySelector("[data-place-choice]");
  if (choice) {
    var select = choice.querySelector("select[name=spot_preset]");
    var send = choice.querySelector(".form-actions button[type=submit]");
    if (select && send) {
      var plain = send.textContent;
      var label = function () {
        send.textContent = select.value === "place" ? "Next: place the signatures" : plain;
      };
      select.addEventListener("change", label);
      window.addEventListener("pageshow", label);
      label();
    }
  }

  var root = document.querySelector("[data-place]");
  if (!root) return;
  var stage = root.querySelector("[data-place-stage]");
  var wait = root.querySelector("[data-place-wait]");
  var field = root.querySelector("[data-place-field]");
  var pageInput = root.querySelector("[data-place-page]");
  var back = root.querySelector("[data-place-back]");
  var next = root.querySelector("[data-place-next]");
  var nudge = root.querySelector("[data-place-nudge]");
  var moving = root.querySelector("[data-place-moving]");
  var say = root.querySelector("[data-place-say]");
  var token = root.querySelector("input[name=csrfmiddlewaretoken]");
  var total = Number(root.dataset.pages);
  var boxW = Number(root.dataset.boxWidth);
  var boxH = Number(root.dataset.boxHeight);
  var foot = Number(root.dataset.boxFoot);
  var pages = {}; // number -> {width, height, img}
  var current = 0;
  var chosen = null;
  var ghost = null;

  var signers = Array.prototype.map.call(
    root.querySelectorAll("[data-place-signer]"),
    function (row, i) {
      return {
        id: Number(row.dataset.placeSigner),
        number: i + 1,
        name: row.dataset.name,
        row: row,
        pick: row.querySelector("[data-place-pick]"),
        toggle: row.querySelector("[data-place-toggle]"),
        where: row.querySelector("[data-place-where]"),
        place: null, // {page, x, y}
        box: null
      };
    }
  );

  // The server's answer after a refusal, or the browser's own after Back.
  try {
    JSON.parse(field.value || "[]").forEach(function (p) {
      signers.forEach(function (s) {
        if (s.id === p.person && p.page >= 1 && p.page <= total) {
          s.place = { page: p.page, x: Number(p.x), y: Number(p.y) };
        }
      });
    });
  } catch (e) {
    field.value = "";
  }

  function clamp(v, low, high) {
    return Math.min(Math.max(v, low), high);
  }
  // Inside the page and above the footer stamped on every signed page.
  function inside(size, x, y) {
    return {
      x: clamp(x, 0, 1 - boxW / size.width),
      y: clamp(y, boxH / size.height, 1 - foot / size.height)
    };
  }
  function lay(el, size, place) {
    el.style.left = place.x * 100 + "%";
    el.style.top = (place.y - boxH / size.height) * 100 + "%";
    el.style.width = (boxW / size.width) * 100 + "%";
    el.style.height = (boxH / size.height) * 100 + "%";
  }
  function onTop(a, b) {
    var size = pages[a.place.page];
    return (
      a !== b && size && b.place && a.place.page === b.place.page &&
      Math.abs(a.place.x - b.place.x) * size.width < NEAR_X &&
      Math.abs(a.place.y - b.place.y) * size.height < NEAR_Y
    );
  }
  function fill(el, s) {
    var n = document.createElement("span");
    n.textContent = s.number + ". " + s.name;
    el.appendChild(n);
  }

  function draw() {
    var size = pages[current];
    signers.forEach(function (s) {
      var here = size && s.place && s.place.page === current;
      if (!here && s.box) {
        s.box.remove();
        s.box = null;
      }
      if (here) {
        if (!s.box) s.box = makeBox(s);
        lay(s.box, size, s.place);
        s.box.classList.toggle("is-chosen", s === chosen);
      }
      var clash = s.place && signers.some(function (o) { return onTop(s, o); });
      if (s.box) s.box.classList.toggle("is-clash", !!clash);
      s.row.classList.toggle("is-chosen", s === chosen);
      s.pick.setAttribute("aria-pressed", s === chosen ? "true" : "false");
      s.where.textContent = s.place
        ? "On page " + s.place.page + (clash ? ": on top of another signature" : "")
        : "On the Signing Details sheet only";
      s.toggle.hidden = !s.place && !size;
      s.toggle.textContent = s.place ? "Remove" : "Put on this page";
      s.toggle.setAttribute("aria-label", s.toggle.textContent + ": " + s.name);
    });
    nudge.hidden = !(chosen && chosen.box);
    moving.textContent = chosen ? chosen.name : "";
    back.disabled = current <= 1;
    next.disabled = current >= total;
    field.value = JSON.stringify(
      signers.filter(function (s) { return s.place; }).map(function (s) {
        return { person: s.id, page: s.place.page, x: s.place.x, y: s.place.y };
      })
    );
  }

  function put(s, x, y) {
    var at = inside(pages[current], x, y);
    s.place = { page: current, x: at.x, y: at.y };
    say.textContent = s.name + ": signature on page " + current + ".";
  }
  function shift(s, dx, up) {
    var size = pages[s.place.page];
    var at = inside(size, s.place.x + dx / size.width, s.place.y - up / size.height);
    s.place.x = at.x;
    s.place.y = at.y;
    draw();
  }
  function nextUnplaced(after) {
    var n = signers.length;
    for (var i = 1; i < n; i++) {
      var s = signers[(signers.indexOf(after) + i) % n];
      if (!s.place) return s;
    }
    return after;
  }

  function makeBox(s) {
    var box = document.createElement("button");
    box.type = "button";
    box.className = "place-box";
    box.setAttribute("aria-label", s.name + "'s signature. Arrow keys move it, Delete removes it.");
    fill(box, s);
    var grab = null;
    box.addEventListener("pointerdown", function (event) {
      if (event.button) return;
      var r = stage.getBoundingClientRect();
      grab = {
        x: s.place.x - (event.clientX - r.left) / r.width,
        y: s.place.y - (event.clientY - r.top) / r.height
      };
      box.setPointerCapture(event.pointerId);
      chosen = s;
      hideGhost();
      draw();
    });
    box.addEventListener("pointermove", function (event) {
      if (!grab) return;
      var r = stage.getBoundingClientRect();
      var at = inside(
        pages[current],
        (event.clientX - r.left) / r.width + grab.x,
        (event.clientY - r.top) / r.height + grab.y
      );
      s.place.x = at.x;
      s.place.y = at.y;
      draw();
    });
    function drop() {
      grab = null;
    }
    box.addEventListener("pointerup", drop);
    box.addEventListener("pointercancel", drop);
    box.addEventListener("click", function (event) {
      event.stopPropagation(); // never a new place under it
      chosen = s;
      draw();
    });
    box.addEventListener("keydown", function (event) {
      var step = event.shiftKey ? 12 : 2;
      var moves = {
        ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step]
      };
      if (moves[event.key]) {
        event.preventDefault();
        chosen = s;
        shift(s, moves[event.key][0], moves[event.key][1]);
      } else if (event.key === "Delete" || event.key === "Backspace") {
        event.preventDefault();
        s.place = null;
        chosen = s;
        draw();
        s.pick.focus();
      }
    });
    stage.appendChild(box);
    return box;
  }

  function hideGhost() {
    if (ghost) ghost.remove();
    ghost = null;
  }
  stage.addEventListener("pointermove", function (event) {
    var size = pages[current];
    if (event.pointerType !== "mouse" || !size || !chosen || event.buttons ||
        (event.target.closest && event.target.closest("button.place-box"))) {
      hideGhost();
      return;
    }
    if (!ghost || ghost.signer !== chosen) {
      hideGhost();
      ghost = document.createElement("div");
      ghost.className = "place-box place-ghost";
      ghost.setAttribute("aria-hidden", "true");
      ghost.signer = chosen;
      fill(ghost, chosen);
      stage.appendChild(ghost);
    }
    var r = stage.getBoundingClientRect();
    lay(ghost, size,
      inside(size, (event.clientX - r.left) / r.width, (event.clientY - r.top) / r.height));
  });
  stage.addEventListener("pointerleave", hideGhost);
  stage.addEventListener("click", function (event) {
    if (!pages[current] || !chosen) return;
    var r = stage.getBoundingClientRect();
    put(chosen, (event.clientX - r.left) / r.width, (event.clientY - r.top) / r.height);
    var placed = chosen;
    chosen = nextUnplaced(chosen);
    hideGhost();
    draw();
    if (chosen === placed && placed.box) placed.box.focus({ preventScroll: true });
  });

  signers.forEach(function (s) {
    s.pick.addEventListener("click", function () {
      chosen = s;
      if (s.place && s.place.page !== current) show(s.place.page);
      else draw();
    });
    s.toggle.addEventListener("click", function () {
      chosen = s;
      if (s.place) {
        s.place = null;
        say.textContent = s.name + ": on the Signing Details sheet only.";
        draw();
        return;
      }
      // The foot of the page, a free row up for each signature already there.
      var size = pages[current];
      var up = Math.min(96, size.height - boxH);
      do {
        put(s, 54 / size.width, 1 - up / size.height);
        up += 38;
      } while (up < size.height - boxH && signers.some(function (o) { return onTop(s, o); }));
      draw();
      s.box.focus();
    });
  });
  Array.prototype.forEach.call(nudge.querySelectorAll("[data-move]"), function (button) {
    var by = button.dataset.move.split(",").map(Number);
    button.addEventListener("click", function () {
      if (chosen && chosen.box) shift(chosen, by[0], by[1]);
    });
  });

  // --- The pages ---

  function words(text, retry) {
    wait.textContent = text;
    wait.hidden = false;
    if (retry) {
      var again = document.createElement("button");
      again.type = "button";
      again.className = "secondary small";
      again.textContent = "Try again";
      again.addEventListener("click", function (event) {
        event.stopPropagation();
        show(current);
      });
      wait.appendChild(document.createElement("br"));
      wait.appendChild(again);
    }
  }
  function hang(number) {
    Object.keys(pages).forEach(function (n) {
      pages[n].img.hidden = Number(n) !== number;
    });
  }
  function fetchPage(number, started) {
    var url = root.dataset.pageUrl.replace(/0\/$/, number + "/");
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": token.value, Accept: "application/json" }
    })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error("page");
        return r.json();
      })
      .then(function (answer) {
        if (current !== number) return;
        if (answer.state === "problem") {
          words(answer.words);
        } else if (answer.state === "ready") {
          var img = new Image();
          img.alt = "Page " + number + " of the document";
          img.draggable = false;
          img.onload = function () {
            if (pages[number]) return;
            pages[number] = { width: answer.width, height: answer.height, img: img };
            img.hidden = current !== number;
            stage.insertBefore(img, stage.firstChild);
            if (current !== number) return;
            wait.hidden = true;
            draw();
          };
          img.onerror = function () {
            if (current === number) words("The page could not be shown.", true);
          };
          img.src = answer.src;
        } else if (Date.now() - started > GIVE_UP) {
          words(answer.words || "The page is taking longer than usual.", true);
        } else {
          if (answer.words) words(answer.words);
          window.setTimeout(function () {
            if (current === number) fetchPage(number, started);
          }, ASK_EVERY);
        }
      })
      .catch(function () {
        if (current === number) words("The page could not be opened. Check your connection.", true);
      });
  }
  function show(number) {
    current = clamp(Math.round(number) || 1, 1, total);
    pageInput.value = current;
    hideGhost();
    hang(current);
    if (pages[current]) {
      wait.hidden = true;
    } else {
      words("Opening page " + current + "…");
      fetchPage(current, Date.now());
    }
    draw();
  }
  back.addEventListener("click", function () { show(current - 1); });
  next.addEventListener("click", function () { show(current + 1); });
  pageInput.addEventListener("change", function () { show(Number(pageInput.value)); });

  chosen = signers.filter(function (s) { return !s.place; })[0] || signers[0] || null;
  var first = signers.filter(function (s) { return s.place; })[0];
  show(first ? first.place.page : total);
})();
