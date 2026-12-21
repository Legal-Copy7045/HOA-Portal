// "Word it as a motion" (owner 2026-12-20): the topic or notes typed in a motion box go to the
// portal, which asks the AI to phrase them as a formal motion ("Resolved, that the Board of
// Directors ..."), and the answer replaces the box's text for the board to read and edit.
// Nothing is saved until the form is submitted as before. The buttons sit in regions the live
// page swaps every few seconds, so clicks are caught on the document.
(function () {
  "use strict";
  function csrf() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var input = document.querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("button[data-word-motion]") : null;
    if (!button) return;
    event.preventDefault();
    var box = document.getElementById(button.getAttribute("data-word-motion"));
    var status = button.parentNode.querySelector("[data-word-motion-status]");
    var url = button.getAttribute("data-url") || "";
    if (!box || url.charAt(0) !== "/" || url.charAt(1) === "/") return;
    var say = function (text) { if (status) status.textContent = text; };
    if (!box.value.trim()) { say("Type the topic or details first."); box.focus(); return; }
    var body = new FormData();
    body.append("text", box.value);
    button.disabled = true;
    say("Wording it…");
    fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf(), "X-Requested-With": "XMLHttpRequest", Accept: "application/json" }
    }).then(function (r) {
      return r.json();
    }).then(function (data) {
      if (data && data.ok && typeof data.motion === "string") {
        box.value = data.motion;
        box.dispatchEvent(new Event("input", { bubbles: true }));
        say("Read it over and change anything before you use it.");
        box.focus();
      } else {
        say((data && data.error) || "That didn't work. Write the motion yourself.");
      }
    }).catch(function () {
      say("That didn't work. Write the motion yourself.");
    }).then(function () { button.disabled = false; });
  });
})();
