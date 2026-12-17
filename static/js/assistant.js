// The help assistant (D-ASSISTANT, owner 2026-12-17): the floating "Ask a question"
// button opens the side panel (full screen on a phone), loads its inside from the
// server and sends questions without leaving the page. Without this script the
// button is not shown and Help, Ask a question works as a plain page. No inline
// scripts or handlers (CSP); answers are parsed as inert HTML and moved into place.
(function () {
  "use strict";
  var button = document.querySelector("[data-assistant-open]");
  var panel = document.getElementById("assistant-panel");
  if (!button || !panel) return;
  var inner = panel.querySelector("[data-assistant-inner]");
  var loaded = false;

  function csrf(form) {
    var input = form.querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function nodes(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    return Array.prototype.slice.call(doc.body.childNodes);
  }

  function put(target, html, append) {
    if (!append) target.textContent = "";
    nodes(html).forEach(function (n) { target.appendChild(document.adoptNode(n)); });
  }

  function post(form, extra) {
    var data = new FormData(form);
    if (extra) data.append(extra.name, extra.value);
    return fetch(form.action, {
      method: "POST",
      body: data,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf(form), "X-Assistant": "1", Accept: "text/html" }
    }).then(function (r) { return r.ok ? r.text() : null; });
  }

  function wire() {
    var form = inner.querySelector("[data-assistant-form]");
    var log = inner.querySelector("[data-assistant-log]");
    if (form && log && !form.assistantReady) {
      form.assistantReady = true;
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        var input = form.querySelector("input[name=question]");
        var send = form.querySelector("button[type=submit]");
        if (!input || !input.value.trim() || send.disabled) return;
        send.disabled = true;
        send.classList.add("is-working");
        post(form).then(function (html) {
          if (html) {
            put(log, html, true);
            input.value = "";
          }
          log.scrollTop = log.scrollHeight;
        }).catch(function () {}).then(function () {
          send.disabled = false;
          send.classList.remove("is-working");
          input.focus();
        });
      });
    }
    if (log && !log.assistantReady) {
      log.assistantReady = true;
      log.addEventListener("submit", function (e) {
        var fb = e.target.closest("[data-assistant-feedback]");
        if (!fb) return;
        e.preventDefault();
        var pressed = e.submitter && fb.contains(e.submitter) ? e.submitter : null;
        post(fb, pressed ? { name: pressed.name, value: pressed.value } : null).then(function (html) {
          if (html) put(fb, html, false);
        }).catch(function () {});
      });
    }
  }

  function open() {
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    if (loaded) {
      var input = inner.querySelector("input[name=question]");
      if (input) input.focus();
      return;
    }
    loaded = true;
    fetch(button.getAttribute("data-panel-url"), { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) {
        if (html === null) { loaded = false; return; }
        put(inner, html, false);
        wire();
        var input = inner.querySelector("input[name=question]");
        if (input) input.focus();
      })
      .catch(function () { loaded = false; });
  }

  function close() {
    panel.hidden = true;
    button.setAttribute("aria-expanded", "false");
    button.focus();
  }

  button.addEventListener("click", function () { if (panel.hidden) open(); else close(); });
  panel.querySelector("[data-assistant-close]").addEventListener("click", close);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !panel.hidden) close();
  });
})();
