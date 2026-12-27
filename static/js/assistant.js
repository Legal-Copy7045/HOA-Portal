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
  // The panel's inside comes with the page (owner 2026-12-18: "takes a second to load on
  // cell"), so it opens at once; the old fetch stays only for a page without it.
  var loaded = !!(inner && inner.children.length);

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
    // A different "thinking" line each time (owner 2026-12-18), read as data, never run.
    var said = frag.querySelector("[data-assistant-thinking-text]");
    var list = inner.querySelector("#acorn-thinking-lines");
    if (said && list) {
      try {
        var lines = JSON.parse(list.textContent);
        if (lines.length) said.textContent = lines[Math.floor(Math.random() * lines.length)];
      } catch (e) { /* keep the line the page came with */ }
    }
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

  // On a phone the panel fills the screen; it follows the visible area so the header,
  // the conversation and the question box all stay in view above the on-screen keyboard.
  // iPhone pans the visible area down when the keyboard opens (owner 2026-12-18: the panel
  // went almost off the screen), so the panel's top follows that pan as well as its height,
  // and the page behind it is kept from scrolling while it is open.
  var phone = window.matchMedia("(max-width: 760px)");
  function fit() {
    var vv = window.visualViewport;
    var on = !panel.hidden && phone.matches;
    document.documentElement.classList.toggle("assistant-open", on);
    if (!vv || !on) {
      panel.style.height = "";
      panel.style.top = "";
      panel.style.bottom = "";
      return;
    }
    panel.style.top = vv.offsetTop + "px";
    panel.style.bottom = "auto";
    panel.style.height = vv.height + "px";
  }

  function fitKeyboard() {
    var vv = window.visualViewport;
    if (vv) {
      vv.addEventListener("resize", fit);
      vv.addEventListener("scroll", fit);
    }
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

  // Only this portal's own pages (Aikido PR 238): the link comes from the server, but a
  // fallback visit never leaves the site.
  function sameSite(url) {
    try { return new URL(url, window.location.href).origin === window.location.origin; }
    catch (e) { return false; }
  }

  function goTo(url) {
    if (sameSite(url)) window.location.assign(new URL(url, window.location.href).href);
  }

  function openSend(link) {
    var row = link.closest("[data-testid=assistant-send-row]") || link.parentNode;
    fetch(link.href, { credentials: "same-origin", headers: { "X-Assistant": "1", Accept: "text/html" } })
      .then(function (r) {
        // 0.138.0 review BUG-02: an ended sign-in says so, never the sign-in page in the panel.
        if (r.redirected || r.status === 401 || r.status === 403) return SIGNED_OUT;
        return r.ok ? r.text() : null;
      })
      .then(function (html) {
        if (html === SIGNED_OUT) { signedOut(inner.querySelector("[data-assistant-log]")); return; }
        if (html === null) { goTo(link.href); return; }
        var box = document.createElement("div");
        box.setAttribute("data-assistant-send-box", "");
        put(box, html, false);
        row.hidden = true;
        row.parentNode.insertBefore(box, row.nextSibling);
        var area = box.querySelector("textarea");
        if (area) area.focus();
      })
      .catch(function () { goTo(link.href); });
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
        log.classList.add("is-started");
        var asked = input.value;
        var wait = waiting(log, asked.trim());
        toLatest(log);
        update();
        function settle() { wait.forEach(function (el) { el.remove(); }); }
        var extra = form.assistantExtra || null;
        form.assistantExtra = null;
        post(form, extra).then(function (html) {
          settle();
          var before = log.children.length;
          if (html === SIGNED_OUT) {
            signedOut(log);
          } else if (html) {
            put(log, html, true);
            if (input.value === asked) input.value = ""; // not a next question typed meanwhile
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
    // First use (D-HELPERS): "Keep Acorn" answers the question without leaving the page.
    Array.prototype.forEach.call(inner.querySelectorAll("form[data-helper-keep]"), function (keepForm) {
      if (keepForm.assistantReady) return;
      keepForm.assistantReady = true;
      keepForm.addEventListener("submit", function (e) {
        e.preventDefault();
        fetch(keepForm.action, { method: "POST", body: new FormData(keepForm), credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
          .then(function (r) {
            if (!r.ok) throw new Error("not saved");
            Array.prototype.forEach.call(document.querySelectorAll("[data-helper-ask]"), function (box) { box.remove(); });
          })
          .catch(function () { keepForm.submit(); });
      });
    });
    // Page-aware welcome (D-ACORN-PAGE-TIPS): a tap asks the question exactly as if it were typed.
    var tipBox = inner.querySelector("[data-acorn-tips]");
    if (tipBox && form && !tipBox.assistantReady) {
      tipBox.assistantReady = true;
      tipBox.addEventListener("click", function (e) {
        var tip = e.target.closest("[data-acorn-tip]");
        var box = form.querySelector("input[name=question]");
        if (!tip || !box) return;
        box.value = tip.textContent.trim();
        if (form.requestSubmit) form.requestSubmit(); else form.dispatchEvent(new Event("submit", { cancelable: true }));
      });
    }
    if (log && !log.assistantReady) {
      log.assistantReady = true;
      log.addEventListener("click", function (e) {
        var link = e.target.closest("a[data-testid=assistant-send]");
        if (link) { e.preventDefault(); openSend(link); return; }
        var cancel = e.target.closest("[data-assistant-send-cancel]");
        if (cancel) {
          var box = cancel.closest("[data-assistant-send-box]");
          if (box) {
            var row = box.previousElementSibling;
            if (row) row.hidden = false;
            box.remove();
          }
        }
      });
      log.addEventListener("submit", function (e) {
        // "See more from the governing documents" under a quick answer (D-ASSISTANT-QUICK):
        // asked again through the question box, this time with the documents.
        var more = e.target.closest("[data-assistant-more]");
        if (more && form) {
          e.preventDefault();
          var box = form.querySelector("input[name=question]");
          var q = more.querySelector("input[name=question]");
          if (!box || !q) return;
          box.value = q.value;
          form.assistantExtra = { name: "documents", value: "1" };
          if (form.requestSubmit) form.requestSubmit(); else form.dispatchEvent(new Event("submit", { cancelable: true }));
          return;
        }
        // Send to the board inside the panel (owner 2026-12-18: "could it be done from the
        // Acorn window?"): the form replaces the link; Send puts a "Sent!" line in its place.
        var sendForm = e.target.closest("[data-assistant-send-form]");
        if (sendForm) {
          e.preventDefault();
          var go = sendForm.querySelector("button[type=submit]");
          if (go) { go.disabled = true; go.classList.add("is-working"); }
          post(sendForm).then(function (html) {
            // 0.138.0 review BUG-01: an ended sign-in keeps the typed message and says so.
            if (html === SIGNED_OUT) {
              if (go) { go.disabled = false; go.classList.remove("is-working"); }
              signedOut(log);
            } else if (html) { put(sendForm.parentNode, html, false); }
            else if (go) { go.disabled = false; go.classList.remove("is-working"); }
          }).catch(function () { if (go) { go.disabled = false; go.classList.remove("is-working"); } });
          return;
        }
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

  // He stays open from page to page on a wider screen (owner 2026-12-18: "can his
  // conversation remain current and open through the session?"). Only an open/closed flag is
  // kept in this tab; the conversation itself comes with the page from the server. On a phone
  // he opens full screen, so a link followed from an answer shows its page, not Acorn again.
  var OPEN_KEY = "acorn-open";
  function remember(isOpen) {
    try {
      if (isOpen) window.sessionStorage.setItem(OPEN_KEY, "1");
      else window.sessionStorage.removeItem(OPEN_KEY);
    } catch (e) { /* storage off: he just starts closed */ }
  }
  function wasOpen() {
    try { return window.sessionStorage.getItem(OPEN_KEY) === "1"; } catch (e) { return false; }
  }
  function wide() { return window.matchMedia("(min-width: 761px)").matches; }

  function open(quiet) {
    remember(true);
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    if (tab) tab.setAttribute("aria-expanded", "true");
    if (quiet !== true) play(panel.querySelector("[data-acorn-head]"), "is-hello");
    fit();
    if (loaded) {
      var carriedLog = inner.querySelector("[data-assistant-carried]");
      if (carriedLog) { toLatest(carriedLog); carriedLog.removeAttribute("data-assistant-carried"); }
      var input = inner.querySelector("input[name=question]");
      if (input && quiet !== true) input.focus();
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

  // On a phone Acorn is a tab in the bottom bar (owner 2026-12-18: "The button still blocks
  // other buttons underneath"), so he never covers the page; the floating button stays on a
  // wider screen. The tab is made here because the panel needs this script anyway.
  var tab = null;
  var bar = document.querySelector(".tabbar");
  if (bar) {
    tab = document.createElement("button");
    tab.type = "button";
    tab.className = "tab-acorn" + (button.classList.contains("is-off") ? " is-off" : "");
    tab.setAttribute("aria-controls", "assistant-panel");
    tab.setAttribute("aria-expanded", "false");
    tab.setAttribute("data-testid", "assistant-tab");
    var face = button.querySelector(".acorn-port");
    var port = document.createElement("span");
    port.className = "acorn-port";
    if (face) port.appendChild(face.firstElementChild.cloneNode(true));
    var words = document.createElement("span");
    words.textContent = button.getAttribute("data-helper-name") || "Acorn";
    tab.appendChild(port);
    tab.appendChild(words);
    var menu = bar.querySelector("[data-nav-toggle]");
    bar.insertBefore(tab, menu);
    document.documentElement.classList.add("acorn-in-tabbar");
  }

  function opener() {
    return tab && window.getComputedStyle(tab).display !== "none" ? tab : button;
  }

  function close() {
    remember(false);
    panel.hidden = true;
    fit();
    button.setAttribute("aria-expanded", "false");
    if (tab) tab.setAttribute("aria-expanded", "false");
    opener().focus();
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
  if (loaded) wire();
  button.addEventListener("click", function () { if (panel.hidden) open(); else close(); });
  if (loaded && wasOpen() && wide()) open(true);
  if (tab) tab.addEventListener("click", function () { if (panel.hidden) open(); else close(); });
  // "Ask me anything" on his welcome card for someone new (D-ACORN-NEWCOMER).
  Array.prototype.forEach.call(document.querySelectorAll("[data-acorn-open]"), function (el) {
    el.addEventListener("click", function () { if (panel.hidden) open(); });
  });
  panel.querySelector("[data-assistant-close]").addEventListener("click", close);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !panel.hidden) close();
  });
})();
