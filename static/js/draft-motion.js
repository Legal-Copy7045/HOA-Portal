// "Draft a motion" and "Draft a full resolution" (D-MOTION-DRAFT, owner 2026-12-22): the agenda
// item's title, description and motion box go to the portal, which asks the AI for a draft, and
// the draft replaces the box's text for a person to read and edit. Undo puts the old text back.
// Nothing is saved or sent for approval until the form is submitted as before.
(function () {
  "use strict";
  var BLANK = /\[(?:fill in\b[^\]]*|removed)\]/i;
  var before = new WeakMap(); // the box -> what each draft replaced, the newest last

  function csrf(form) {
    var input = (form || document).querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function fit(box) {
    var wide = Math.max(20, Math.floor(box.clientWidth / 8.5)); // letters on a line
    var lines = box.value.split("\n").reduce(function (n, line) {
      return n + 1 + Math.floor(line.length / wide);
    }, 0);
    box.rows = Math.max(box.rows, Math.min(lines + 1, 20));
  }

  function put(box, text) {
    box.value = text;
    fit(box);
    box.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function tick(checkbox, on) {
    checkbox.checked = on;
    checkbox.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // The portal refuses a blank on its way to the board; said here first, so nothing typed is lost.
  document.addEventListener("submit", function (event) {
    var area = event.target.querySelector("[data-draft-motion][data-no-blanks]");
    var box = area && document.getElementById(area.getAttribute("data-draft-motion"));
    var blank = box && BLANK.exec(box.value);
    if (!blank) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    area.querySelector("[data-draft-status]").textContent =
      "Fill in the blanks in the motion first: " + blank[0];
    box.focus();
    box.setSelectionRange(blank.index, blank.index + blank[0].length);
  }, true);

  function message(data) {
    var words = "Draft ready. Check that every statement in it is true, then edit it as you like.";
    if (data.blanks) {
      words += " Fill in the " + (data.blanks === 1 ? "blank" : data.blanks + " blanks") +
        " marked [fill in: ...] before you send it for approval.";
    }
    if (data.left_out && data.left_out.length) {
      words += " Not in the draft: " + data.left_out.join("; ") + ".";
    }
    return words;
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest
      ? event.target.closest("[data-draft-motion] button[data-draft-style], [data-draft-motion] button[data-draft-undo]")
      : null;
    if (!button) return;
    event.preventDefault();
    var area = button.closest("[data-draft-motion]");
    var box = document.getElementById(area.getAttribute("data-draft-motion"));
    var status = area.querySelector("[data-draft-status]");
    var undo = area.querySelector("[data-draft-undo]");
    var url = area.getAttribute("data-url") || "";
    if (!box || url.charAt(0) !== "/" || url.charAt(1) === "/") return;
    var say = function (text) { status.textContent = text; };

    if (button === undo) {
      var steps = before.get(box) || [];
      var last = steps.pop();
      if (last) {
        put(box, last.text);
        if (last.ticked) tick(last.ticked, false);
      }
      undo.hidden = !steps.length;
      say("Your earlier text is back.");
      box.focus();
      return;
    }

    var form = box.form;
    var body = new FormData();
    body.append("style", button.getAttribute("data-draft-style"));
    var wording = area.querySelector("[data-draft-wording]");
    if (wording) body.append("wording", wording.value);
    body.append("notes", box.value);
    if (area.hasAttribute("data-item")) body.append("item", area.getAttribute("data-item"));
    var title = form && form.querySelector("[name=title]");
    if (title) {
      var description = form.querySelector("[name=description]");
      var hidden = form.querySelector("input[name=private]");
      body.append("title", title.value);
      body.append("description", description ? description.value : "");
      if (hidden && hidden.checked) body.append("private", "on");
    }
    var buttons = area.querySelectorAll("button");
    var busy = function (on) { buttons.forEach(function (b) { b.disabled = on; }); };
    var old = box.value;
    busy(true);
    box.readOnly = true;
    say("Drafting it…");
    fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf(form), "X-Requested-With": "XMLHttpRequest", Accept: "application/json" }
    }).then(function (r) {
      return r.json();
    }).then(function (data) {
      if (!data || !data.ok || typeof data.motion !== "string") {
        say((data && data.error) || "That didn't work. Write it yourself, or try again.");
        return;
      }
      put(box, data.motion);
      undo.hidden = false;
      // A motion is something the board votes on; Undo takes the tick back.
      var decision = form && form.querySelector("input[type=checkbox][name=needs_decision]");
      var ticked = decision && !decision.checked ? decision : null;
      if (ticked) tick(ticked, true);
      if (!before.has(box)) before.set(box, []);
      before.get(box).push({ text: old, ticked: ticked });
      say(message(data));
      box.focus();
      box.setSelectionRange(0, 0);
      box.scrollTop = 0;
    }).catch(function () {
      say("That didn't work. Write it yourself, or try again.");
    }).then(function () { busy(false); box.readOnly = false; });
  });
})();
