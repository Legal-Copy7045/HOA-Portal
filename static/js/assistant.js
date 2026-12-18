// The help assistant (D-ASSISTANT, owner 2026-12-17): the floating "Ask Acorn"
// button opens the side panel (full screen on a phone), loads its inside from the
// server and sends questions without leaving the page. Without this script the
// button is not shown and Help, Ask Acorn works as a plain page. No inline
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

  // Acorn moves only at three moments (D-ACORN, owner 2026-12-18): hello when the panel
  // opens, thinking while an answer is looked up, one happy bounce when it arrives.
  // The CSS keeps it still for anyone with reduced motion turned on.
  function play(el, cls) {
    if (!el) return;
    el.classList.remove(cls);
    void el.getBoundingClientRect();
    el.classList.add(cls);
    window.setTimeout(function () { el.classList.remove(cls); }, 1200);
  }

  // The question shows at once, with Acorn thinking under it, until the answer replaces both.
  function waiting(log, text) {
    var tpl = inner.querySelector("template[data-assistant-thinking]");
    if (!tpl || !log) return [];
    var frag = document.importNode(tpl.content, true);
    var asked = frag.querySelector("[data-assistant-asked]");
    if (asked) asked.textContent = text;
    var els = Array.prototype.slice.call(frag.children);
    log.appendChild(frag);
    return els;
  }

  function failed(log) {
    var tpl = inner.querySelector("template[data-assistant-failed]");
    if (tpl && log) log.appendChild(document.importNode(tpl.content, true));
  }

  // The conversation scrolls on its own (owner 2026-12-18). Away from the newest message,
  // the Latest button brings it back.
  function gap(log) { return log.scrollHeight - log.scrollTop - log.clientHeight; }

  function toLatest(log) { log.scrollTop = log.scrollHeight; }

  function showFrom(log, el) {
    if (!el) { toLatest(log); return; }
    log.scrollTop = Math.max(0, el.offsetTop - log.offsetTop - 8);
  }

  function latestButton(log) {
    var latest = inner.querySelector("[data-assistant-latest]");
    if (!latest) return function () {};
    function update() { latest.hidden = gap(log) < 120; }
    log.addEventListener("scroll", update, { passive: true });
    latest.addEventListener("click", function () { toLatest(log); update(); });
    return update;
  }

  // On a phone the panel fills the screen; it follows the visible area so the question
  // box stays above the on-screen keyboard.
  function fitKeyboard() {
    var vv = window.visualViewport;
    if (!vv) return;
    function fit() {
      if (panel.hidden || !window.matchMedia("(max-width: 760px)").matches) {
        panel.style.height = "";
        return;
      }
      panel.style.height = vv.height + "px";
    }
    vv.addEventListener("resize", fit);
    window.addEventListener("orientationchange", fit);
    fit();
  }

  function post(form, extra) {
    var data = new FormData(form);
    if (extra) data.append(extra.name, extra.value);
    return fetch(form.action, {
      method: "POST",
      body: data,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf(form), "X-Assistant": "1", Accept: "text/html" }
    }).then(function (r) {
      // 0.131.0 review EXP-002: a sign-in that ended (sent on to the sign-in page) or a
      // page left open past its form key (403) says so, not "busy".
      if (r.redirected || r.status === 401 || r.status === 403) return SIGNED_OUT;
      return r.ok ? r.text() : null;
    });
  }
  var SIGNED_OUT = {};

  function signedOut(log) {
    var tpl = inner.querySelector("template[data-assistant-signed-out]");
    if (!tpl || !log) { failed(log); return; }
    var frag = document.importNode(tpl.content, true);
    var again = frag.querySelector("[data-assistant-reload]");
    if (again) again.setAttribute("href", window.location.pathname + window.location.search);
    log.appendChild(frag);
  }

  function wire() {
    var form = inner.querySelector("[data-assistant-form]");
    var log = inner.querySelector("[data-assistant-log]");
    var update = log ? latestButton(log) : function () {};
    if (form && log && !form.assistantReady) {
      form.assistantReady = true;
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        var input = form.querySelector("input[name=question]");
        var send = form.querySelector("button[type=submit]");
        if (!input || !input.value.trim() || send.disabled) return;
        send.disabled = true;
        send.classList.add("is-working");
        var head = panel.querySelector("[data-acorn-head]");
        if (head) head.classList.add("is-thinking");
        // The welcome card shrinks to one line once the conversation starts.
        log.classList.add("is-started");
        var wait = waiting(log, input.value.trim());
        toLatest(log);
        update();
        function settle() { wait.forEach(function (el) { el.remove(); }); }
        post(form).then(function (html) {
          settle();
          var before = log.children.length;
          if (html === SIGNED_OUT) {
            signedOut(log);
          } else if (html) {
            put(log, html, true);
            input.value = "";
            var said = log.querySelectorAll("[data-acorn-answer]");
            play(said[said.length - 1], "is-happy");
          } else {
            failed(log);
          }
          // Show the new question at the top, its answer under it.
          showFrom(log, log.children[before]);
          update();
        }).catch(function () { settle(); failed(log); toLatest(log); update(); }).then(function () {
          if (head) head.classList.remove("is-thinking");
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
          if (html && html !== SIGNED_OUT) put(fb, html, false);
        }).catch(function () {});
      });
    }
  }

  function open() {
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    play(panel.querySelector("[data-acorn-head]"), "is-hello");
    if (window.visualViewport) window.visualViewport.dispatchEvent(new Event("resize"));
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

  // D-FAB-CLEAR (owner 2026-12-18): the button never sits on a page's buttons. Over a
  // sticky bottom bar (the setup wizard's Save and next and Back, a bulk editor's Save)
  // it is lifted just above the bar; elsewhere the page ends with room for it (site.css).
  var BARS = ".save-bar, .setup-actions, [data-sticky-bottom]";
  var queued = false;
  function clearBars() {
    queued = false;
    button.style.setProperty("--fab-lift", "0px");
    var f = button.getBoundingClientRect();
    if (!f.height) return;
    var need = 0;
    Array.prototype.forEach.call(document.querySelectorAll(BARS), function (bar) {
      var r = bar.getBoundingClientRect();
      if (!r.height || r.bottom <= f.top || r.top >= f.bottom || r.right <= f.left || r.left >= f.right) return;
      need = Math.max(need, Math.ceil(f.bottom - r.top) + 10);
    });
    if (need) button.style.setProperty("--fab-lift", need + "px");
  }
  function soon() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(clearBars);
  }
  window.addEventListener("scroll", soon, { passive: true });
  window.addEventListener("resize", soon);
  document.addEventListener("htmx:afterSettle", soon);
  if (window.ResizeObserver) new ResizeObserver(soon).observe(document.body);
  soon();

  fitKeyboard();
  button.addEventListener("click", function () { if (panel.hidden) open(); else close(); });
  panel.querySelector("[data-assistant-close]").addEventListener("click", close);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !panel.hidden) close();
  });
})();
