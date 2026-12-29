// Scheduled jobs (D-JOB-PLAN): while a job's time is being changed, what it would meet is
// fetched and shown under the field. Without this script the page shows it for the time it
// opened with, and the server checks again on Save. No inline script (CSP).
(function () {
  "use strict";
  var form = document.querySelector("form[data-job-time]");
  var box = document.getElementById("job-check");
  var input = form && form.querySelector("input[name=run_at]");
  if (!input || !box) { return; }
  var timer = null, asked = 0;

  function failed() {
    box.textContent = "This time couldn't be checked now. It is checked when you save.";
  }

  function check() {
    var value = input.value, mine = asked;
    fetch(form.getAttribute("data-job-time") + "?run_at=" + encodeURIComponent(value), {
      credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" }
    }).then(function (r) { return r.ok && !r.redirected ? r.text() : null; })
      .then(function (html) {
        if (mine !== asked) { return; }
        if (html === null) { failed(); } else { box.innerHTML = html; }
      })
      .catch(function () { if (mine === asked) { failed(); } });
  }

  input.addEventListener("input", function () {
    window.clearTimeout(timer);
    asked += 1;  // an answer still on its way is for the time before
    box.textContent = input.value ? "Checking this time…" : "";
    if (input.value) { timer = window.setTimeout(check, 250); }
  });
  box.addEventListener("click", function (e) {
    var link = e.target.closest("[data-set-time]");
    if (!link) { return; }
    e.preventDefault();
    input.value = link.getAttribute("data-set-time");
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  });
})();
