// Portal behavior: mobile navigation, menu groups, confirmations and ballot
// limits. No inline scripts (CSP).

// The portal's question box (ask.js); the browser's own only if that script did not load.
function portalQuestion(q, answered) {
  "use strict";
  if (window.portalAsk) { window.portalAsk(q, answered); return; }
  var words = [q.title, q.text].filter(Boolean).join("\n");
  if (q.simple) window.alert(words); else answered(window.confirm(words));
}
// A script that would replace part of the page waits while a question is open.
function portalAsking() { "use strict"; return Boolean(window.portalAsk && window.portalAsk.open()); }

// Content set-up (0.90.0): every initializer that binds elements of the page's
// content registers here. It runs on the whole page at load and again on new
// content swapped into the page (the "hoa:content-replaced" event, sent by
// upload-progress.js when a form comes back with what to fix, and by a list
// replaced in place), scoped to that
// content. Each element is set up once (each() marks it), so running an
// initializer twice never binds twice.
var portalContent = (function () {
  "use strict";
  var inits = [];
  function within(root, selector) {
    var list = Array.prototype.slice.call(root.querySelectorAll(selector));
    if (root.matches && root.matches(selector)) list.unshift(root);
    return list;
  }
  function each(root, selector, key, fn) {
    var mark = "portalReady_" + key;
    within(root, selector).forEach(function (el) {
      if (el[mark]) return;
      el[mark] = true;
      fn(el);
    });
  }
  function on(fn) {
    inits.push(fn);
    fn(document);
  }
  document.addEventListener("hoa:content-replaced", function (event) {
    var root = event.detail && event.detail.root;
    if (!root || !root.querySelectorAll) return;
    inits.forEach(function (fn) { fn(root); });
  });
  return { on: on, each: each };
})();

(function () {
  "use strict";
  // Hand-over to Stripe's hosted page (payments/to_stripe.html): follow the
  // link at once. A link, not a form, so the CSP's form-action 'self' allows it.
  var goNow = document.querySelector("a[data-go-now]");
  if (goNow && /^https:\/\/checkout\.stripe\.com\//.test(goNow.href)) {
    window.location.assign(goNow.href);
  }
  // Board / Owner switch (D116): a radio group; the arrow keys move the
  // choice (the form then submits, which reloads in the new mode). The
  // sidebar and the phone's top bar each have one (only one is shown).
  Array.prototype.forEach.call(document.querySelectorAll("[data-mode-switch]"), function (modeSwitch) {
    modeSwitch.addEventListener("keydown", function (event) {
      var keys = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 };
      if (!(event.key in keys)) { return; }
      var radios = Array.prototype.slice.call(modeSwitch.querySelectorAll("[role=radio]"));
      var at = radios.indexOf(document.activeElement);
      if (at < 0) { return; }
      event.preventDefault();
      radios[(at + keys[event.key] + radios.length) % radios.length].click();
    });
  });
  var shell = document.querySelector(".shell");
  var sidebar = document.getElementById("sidebar");
  var button = document.querySelector("[data-nav-toggle]");
  // The topbar's Menu and the phone tab bar's Menu (D48) work the same way.
  var toggles = document.querySelectorAll("[data-nav-toggle]");
  var scrim = document.querySelector(".scrim");
  var phone = window.matchMedia ? window.matchMedia("(max-width: 820px)") : null;

  function isPhone() { return !!(phone && phone.matches); }

  // The off-canvas menu: hidden from keyboard and screen readers while
  // closed (inert + visibility in CSS), focus moves in on open and back to
  // the Menu button on close.
  function setInert(closed) {
    if (!sidebar) return;
    if (closed && isPhone()) sidebar.setAttribute("inert", "");
    else sidebar.removeAttribute("inert");
  }
  function setOpen(open, returnFocus) {
    if (!shell || !button) return;
    shell.classList.toggle("nav-open", open);
    Array.prototype.forEach.call(toggles, function (t) { t.setAttribute("aria-expanded", open ? "true" : "false"); });
    setInert(!open);
    if (open) {
      var target = sidebar && (sidebar.querySelector("[aria-current=page]") || sidebar.querySelector("a, summary"));
      if (target) target.focus();
    } else if (returnFocus) {
      button.focus();
    }
  }
  setInert(true);
  if (phone && phone.addEventListener) {
    phone.addEventListener("change", function () {
      if (!isPhone() && shell) shell.classList.remove("nav-open");
      setInert(!(shell && shell.classList.contains("nav-open")));
    });
  }
  Array.prototype.forEach.call(toggles, function (t) {
    t.addEventListener("click", function () {
      button = t;
      setOpen(!shell.classList.contains("nav-open"), true);
    });
  });
  if (scrim) scrim.addEventListener("click", function () { setOpen(false, true); });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && shell && shell.classList.contains("nav-open")) setOpen(false, true);
  });

  // Menu groups remember being opened or closed in this browser. The group
  // holding the current page always opens.
  function store(key, value) {
    try {
      if (value === undefined) return window.localStorage.getItem(key);
      window.localStorage.setItem(key, value);
    } catch (err) { /* private mode or blocked storage: defaults apply */ }
    return null;
  }
  var groups = document.querySelectorAll("details[data-nav-group]");
  // WD-006: on a desktop screen a staff section holding this person's own
  // waiting items starts open (data-open-wide); a phone keeps it closed.
  var wideMenu = window.matchMedia && window.matchMedia("(min-width: 821px)").matches;
  Array.prototype.forEach.call(groups, function (group) {
    var key = "nav-group:" + group.getAttribute("data-nav-group");
    if (!group.hasAttribute("data-nav-current")) {
      var saved = store(key);
      if (saved === null && wideMenu && group.hasAttribute("data-open-wide")) group.open = true;
      if (saved === "1") group.open = true;
      if (saved === "0") group.open = false;
    }
    group.addEventListener("toggle", function () { store(key, group.open ? "1" : "0"); });
  });

  // Every question before a form goes (D-ASK, static/js/ask.js draws the box):
  // <form data-confirm="Question? What happens."> and the same on a button;
  // data-confirm-ballot builds it from the boxes ticked; data-confirm-extra (on
  // the form, or on the chosen home's option) adds a sentence, e.g. that a ballot
  // counts for the whole home (0.60.0); data-confirm-yes names the button, data-confirm-no
  // the one that stays; data-confirm-caution (on the button, the address of the icon) adds a warning triangle and
  // makes staying the main button. A
  // formal communication carries {% confirm_send %} instead (core/send_confirm.py).
  // Uploads too large together, and unsaved changes in another section, are said
  // in the same place, so one press asks one question. It runs on window, before
  // every other submit handler, and none of them sees a submit that was not agreed.
  function tellLimit(form) {
    var meta = document.querySelector('meta[name="max-upload-bytes"]');
    var limit = meta ? parseInt(meta.getAttribute("content"), 10) : 0;
    if (!limit) return false;
    var total = 0;
    Array.prototype.forEach.call(form.querySelectorAll("input[type=file]"), function (input) {
      Array.prototype.forEach.call(input.files || [], function (f) { total += f.size; });
    });
    if (total <= limit) return false;
    portalQuestion({ simple: true, title: "These files are too large to send together",
      text: "The limit is " + Math.round(limit / 1048576) + " MB in all. Please choose fewer, or add them in smaller groups." });
    return true;
  }
  function chosenHomeWords(form) {
    var home = form.querySelector("select[name=lot]");
    if (home && home.selectedIndex >= 0) return home.options[home.selectedIndex].getAttribute("data-confirm-extra") || "";
    return form.getAttribute("data-confirm-extra") || "";
  }
  function askedOf(form, button) {
    var message = (button && button.getAttribute("data-confirm")) || form.getAttribute("data-confirm") || "";
    if (form.hasAttribute("data-confirm-ballot")) {
      var names = [];
      Array.prototype.forEach.call(form.querySelectorAll("input[type=checkbox]:checked"), function (box) {
        names.push(box.getAttribute("data-name") || box.value);
      });
      var lot = form.querySelector("select[name=lot]");
      var forLot = lot && lot.options.length > 1 ? " for " + lot.options[lot.selectedIndex].text : "";
      message = "Cast your ballot" + forLot + " for " + (names.join(" and ") || "nobody") + "? It can't be changed afterwards.";
    }
    var extra = message ? chosenHomeWords(form) : "";
    return extra ? message + " " + extra : message;
  }
  // The question is the box's heading, the other sentences its text.
  function splitQuestion(message) {
    var words = message.replace(/\s+/g, " ").trim();
    var end = words.search(/\?(\s|$)/);
    if (end < 0) return { title: "Are you sure?", text: words };
    var start = 0, stop = -1;
    // A name's initial or a short form ("Casey Q. Morgan", "Lake Co.") doesn't end a sentence.
    while ((stop = words.indexOf(". ", stop + 1)) >= 0 && stop < end) {
      if (!/(^|\s)([A-Z]|Jr|Sr|Dr|Mr|Mrs|Ms|St|No|Co|Corp|Inc|Ltd)$/.test(words.slice(0, stop))) start = stop + 2;
    }
    return { title: words.slice(start, end + 1), text: (words.slice(0, start) + words.slice(end + 1)).trim() };
  }
  function buttonWords(form, button) {
    var set = (button && button.getAttribute("data-confirm-yes")) || form.getAttribute("data-confirm-yes");
    if (set) return set;
    var words = button ? (button.value && button.tagName === "INPUT" ? button.value : button.textContent) : "";
    words = words.replace(/\s+/g, " ").trim();
    return words && words.length <= 40 ? words : "Yes";
  }
  var TAKES_AWAY = /^(delete|remove|discard|void|purge|dispose|suspend|withdraw|revoke|cancel|reverse|undo|clear|drop)\b/i;
  // "name=value|name": does the form go with one of these (the pressed button, a
  // field's value, or a ticked box)? The same reading as send_confirm._sent_with.
  function sentWith(form, button, pairs) {
    return pairs.split("|").some(function (pair) {
      var name = pair.split("=")[0], value = pair.length > name.length ? pair.slice(name.length + 1) : null;
      if (button && button.name === name) return value === null || button.value === value;
      return Array.prototype.some.call(form.elements, function (el) {
        if (el.name !== name || el.disabled || el.type === "submit" || el.type === "button") return false;
        if ((el.type === "checkbox" || el.type === "radio") && !el.checked) return false;
        return value === null ? Boolean(el.value) : el.value === value;
      });
    });
  }
  function sendAsked(form, button) {
    return Array.prototype.filter.call(form.querySelectorAll("input[data-send-check]"), function (el) {
      var on = el.getAttribute("data-send-on"), unless = el.getAttribute("data-send-unless");
      return (!on || sentWith(form, button, on)) && !(unless && sentWith(form, button, unless));
    })[0] || null;
  }
  function sendQuestion(form, el) {
    // A box ticked on the form ("Also mail this to paper homes") adds its way.
    var how = [el.getAttribute("data-send-how")];
    Array.prototype.forEach.call(form.querySelectorAll("[data-send-how]:checked"), function (box) { how.push(box.getAttribute("data-send-how")); });
    // Who it goes to where a list on the form decides it (an announcement's Audience).
    var who = form.querySelector("select[data-send-who]");
    var to = who && who.selectedIndex >= 0 ? who.options[who.selectedIndex].text : el.getAttribute("data-send-to");
    var facts = [["To", to], ["How", how.filter(Boolean).join(", ")], ["Postage", el.getAttribute("data-send-cost")]];
    return { title: el.getAttribute("data-send-title"), facts: facts.filter(function (f) { return f[1]; }),
      text: el.getAttribute("data-send-note") || "", yes: el.getAttribute("data-send-yes"), word: el.getAttribute("data-send-word") || "" };
  }
  window.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || !form.getAttribute || form.portalAgreed || form.workingTimers) return;
    var button = e.submitter && e.submitter.getAttribute ? e.submitter : null;
    function stop() { e.preventDefault(); e.stopImmediatePropagation(); }
    if (tellLimit(form)) { stop(); return; }
    var send = sendAsked(form, button);
    // Without the box's own script the server asks (core/send_confirm.py).
    if (send && !window.portalAsk) send = null;
    var message = send ? "" : askedOf(form, button);
    var others = portalWarnUnsaved.others ? portalWarnUnsaved.others(form, button) : [];
    if (!send && !message && !others.length) return;
    stop();
    var q = send ? sendQuestion(form, send) : splitQuestion(message || "Go on without saving?");
    if (others.length) q.text = ("You have unsaved changes in " + others.join(", ") + ". Going on loses them. " + q.text).trim();
    if (!send) {
      q.yes = buttonWords(form, button || workingButtons(form)[0]);
      q.no = (button && button.getAttribute("data-confirm-no")) || undefined;
      q.caution = (button && button.getAttribute("data-confirm-caution")) || "";
      q.danger = TAKES_AWAY.test(q.yes) || Boolean(others.length) || Boolean(button && button.classList.contains("danger"));
      if (/^cancel\b/i.test(q.yes)) q.no = "Go back";
      if (others.length && !message) q.no = "Keep editing";
    }
    portalQuestion(q, function (yes) {
      if (!yes) return;
      if (!form.isConnected) {
        portalQuestion({ simple: true, title: "Nothing was sent", text: "This page changed while the question was open. Please press the button again." });
        return;
      }
      if (send) send.value = "yes";
      if (others.length) portalWarnUnsaved.leave();
      form.portalAgreed = true;
      try {
        if (form.requestSubmit) form.requestSubmit(button || undefined); else if (button) button.click(); else form.submit();
      } finally { form.portalAgreed = false; }
    });
  }, true);

  // D-WORKING (owner 2026-12-17: "anything that would make the user think
  // they didn't do something ... grey out buttons and disable repeat
  // clicks"). Every form that sends (method post, or any form with
  // data-busy) greys out its buttons the moment it is sent, so a second
  // press or Enter does nothing; the pressed button shows a spinner (and the
  // data-busy text in place of its label, e.g. "Sending…"). After a few
  // seconds a note under the buttons says it is still working. The next page
  // replaces all of this. A download (data-download) stays on the page, so
  // its buttons come back after a moment; any other form comes back after
  // RELEASE_MS with a note, in case the network dropped the answer. Opt out:
  // data-no-busy. Forms the upload script or live autosave take over are not
  // touched (they show their own progress).
  var WORKING = { NOTE_MS: 2500, DOWNLOAD_MS: 4000, RELEASE_MS: 60000 };
  function workingButtons(form) {
    return Array.prototype.filter.call(form.elements || [], function (el) {
      return el.tagName === "BUTTON" ? (el.type || "submit") === "submit" : el.type === "submit" || el.type === "image";
    });
  }
  function workingNote(form, create) {
    var note = form.workingNote;
    if (!note && create) {
      note = document.createElement("p");
      note.className = "working-note small muted";
      note.setAttribute("role", "status");
      note.setAttribute("data-testid", "working-note");
      var buttons = workingButtons(form);
      var anchor = buttons.length ? (buttons[buttons.length - 1].closest(".form-actions, .actions") || buttons[buttons.length - 1]) : null;
      if (anchor && form.contains(anchor)) anchor.insertAdjacentElement("afterend", note); else form.appendChild(note);
      form.workingNote = note;
    }
    return note;
  }
  function releaseWorking(form, message) {
    if (!form.workingTimers) return;
    form.workingTimers.forEach(window.clearTimeout);
    form.workingTimers = null;
    form.removeAttribute("aria-busy");
    workingButtons(form).forEach(function (b) {
      if (!b.hasAttribute("data-working-disabled")) return;
      b.disabled = false;
      b.removeAttribute("data-working-disabled");
      b.classList.remove("is-working");
      b.removeAttribute("aria-busy");
      if (b.workingLabel) { b.textContent = ""; b.appendChild(b.workingLabel); b.workingLabel = null; }
    });
    var note = workingNote(form, false);
    if (note) {
      if (message) note.textContent = message; else { note.remove(); form.workingNote = null; }
    }
  }
  function startWorking(form, submitter) {
    if (form.workingTimers) return;
    var isDownload = form.hasAttribute("data-download") || (submitter && submitter.hasAttribute("data-download")) ||
      (form.target && form.target !== "_self") || (submitter && submitter.getAttribute("formtarget"));
    form.setAttribute("aria-busy", "true");
    var pressed = submitter && form.contains(submitter) ? submitter : workingButtons(form)[0];
    workingButtons(form).forEach(function (b) {
      if (b.disabled) return;
      b.disabled = true;
      b.setAttribute("data-working-disabled", "1");
    });
    if (pressed && pressed.hasAttribute("data-working-disabled")) {
      pressed.classList.add("is-working");
      pressed.setAttribute("aria-busy", "true");
      var text = form.getAttribute("data-busy");
      if (text && pressed.tagName === "BUTTON") {
        var label = document.createDocumentFragment();
        while (pressed.firstChild) label.appendChild(pressed.firstChild);
        pressed.workingLabel = label;
        pressed.textContent = text;
      }
    }
    var later = form.getAttribute("data-busy-note") ||
      (isDownload ? "Preparing your file…" : "Still working on it. Please keep this page open.");
    form.workingTimers = [
      window.setTimeout(function () { var n = workingNote(form, true); n.textContent = later; }, WORKING.NOTE_MS),
      window.setTimeout(function () {
        releaseWorking(form, isDownload ? "" : "No answer yet. If nothing has changed in a minute, reload the page to check before pressing again.");
      }, isDownload ? WORKING.DOWNLOAD_MS : WORKING.RELEASE_MS)
    ];
  }
  // A form that is already working ignores another submit (Enter in a field,
  // a second button), before any other handler sees it.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form && form.workingTimers) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || !form.getAttribute || form.hasAttribute("data-no-busy") || form.hasAttribute("data-autosave")) return;
    var submitter = e.submitter || null;
    var method = ((submitter && submitter.getAttribute("formmethod")) || form.getAttribute("method") || "get").toLowerCase();
    if (method !== "post" && !form.hasAttribute("data-busy")) return;
    // Wait until every handler has run: one that stops the submit (a
    // dismissed confirm, the upload script) leaves the buttons alone, and
    // the pressed button's name and value are already in what is sent.
    window.setTimeout(function () { if (!e.defaultPrevented) startWorking(form, submitter); }, 0);
  });
  // Back to this page from the browser's cache: the buttons work again.
  window.addEventListener("pageshow", function (e) {
    if (!e.persisted) return;
    Array.prototype.forEach.call(document.forms, function (form) { releaseWorking(form, ""); });
  });

  // <button data-reveal-password="id"> (the eye at the end of a password field, owner
  // 2026-12-20) shows or hides that password; hidden until this script runs.
  Array.prototype.forEach.call(document.querySelectorAll("button[data-reveal-password]"), function (b) { b.hidden = false; });
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("button[data-reveal-password]");
    if (!b) return;
    var input = document.getElementById(b.getAttribute("data-reveal-password"));
    if (!input) return;
    var show = input.type === "password";
    input.type = show ? "text" : "password";
    b.setAttribute("aria-pressed", show ? "true" : "false");
    b.setAttribute("aria-label", show ? "Hide password" : "Show password");
  });
  // <input data-enter-presses="button-id">: Enter anywhere in that field's form presses
  // that button once the field holds something (the sign-in page: a typed password signs
  // in, never sends a code; owner 2026-12-20, release 0.149 review SIR-001/SIR-502).
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter" || e.isComposing || !e.target.form || e.target.tagName !== "INPUT") return;
    var field = e.target.form.querySelector("input[data-enter-presses]");
    if (!field || !field.value) return;
    var button = document.getElementById(field.getAttribute("data-enter-presses"));
    if (!button) return;
    e.preventDefault();
    button.click();
  });
  // A password shown with the eye goes back to hidden before its form is sent, so it is
  // never kept in form history or left showing on Back (release 0.149 review SIR-503).
  document.addEventListener("submit", function (e) {
    Array.prototype.forEach.call(e.target.querySelectorAll("button[data-reveal-password]"), function (b) {
      var input = document.getElementById(b.getAttribute("data-reveal-password"));
      if (input && input.type === "text") input.type = "password";
      b.setAttribute("aria-pressed", "false");
      b.setAttribute("aria-label", "Show password");
    });
  });

  // <select data-submit-on-change> sends its GET form at once (the Inbox's
  // View, Sort and Show, D200); without a script the form's button does.
  document.addEventListener("change", function (e) {
    var sel = e.target;
    if (!sel.matches || !sel.matches("select[data-submit-on-change]") || !sel.form) return;
    if (sel.form.requestSubmit) sel.form.requestSubmit(); else sel.form.submit();
  });

  // <button data-print> prints the page (recovery codes).
  document.addEventListener("click", function (e) {
    var el = e.target.closest && e.target.closest("[data-print]");
    if (el) { e.preventDefault(); window.print(); }
  });
  // <button data-copy="id"> copies that element's text (the update log, 0.80.0)
  // and says so on the button for two seconds.
  document.addEventListener("click", function (e) {
    var el = e.target.closest && e.target.closest("[data-copy]");
    if (!el) return;
    e.preventDefault();
    var source = document.getElementById(el.getAttribute("data-copy"));
    if (!source || !navigator.clipboard) return;
    var label = el.textContent;
    navigator.clipboard.writeText(source.textContent).then(function () {
      el.textContent = "Copied";
      setTimeout(function () { el.textContent = label; }, 2000);
    }).catch(function () {});
  });
  // Installable app: the service worker caches static files only (signed-in pages).
  var sw = document.body.getAttribute("data-sw");
  if (sw && "serviceWorker" in navigator) {
    navigator.serviceWorker.register(sw, { scope: "/" }).catch(function () {});
  }
  // Ballots that allow up to N choices: once N are ticked the rest are
  // disabled, and the count is shown.
  portalContent.on(function (root) { portalContent.each(root, "[data-max-choices]", "maxChoices", function (box) {
    var max = parseInt(box.getAttribute("data-max-choices"), 10) || 1;
    var inputs = box.querySelectorAll("input[type=checkbox]");
    var status = box.querySelector("[data-choice-count]");
    function update() {
      var ticked = box.querySelectorAll("input[type=checkbox]:checked").length;
      Array.prototype.forEach.call(inputs, function (input) {
        input.disabled = !input.checked && ticked >= max;
      });
      if (status) status.textContent = ticked + " of " + max + " chosen";
    }
    box.addEventListener("change", update);
    update();
  }); });
})();

// --- Finance and board settings pages (UX review) -------------------------------

// Unsaved-changes warning for pages with one Save per section (Letters).
// Forms marked data-warn-unsaved="Section name" are tracked: a changed form
// shows its "Unsaved changes" note, saving one section asks before losing
// edits in another, and leaving the page asks first.
function portalWarnUnsaved() {
  "use strict";
  var dirty = [];
  var submitting = false;
  var listening = false;
  function live() { return dirty.filter(function (f) { return document.contains(f); }); }
  function markDirty(form) {
    if (dirty.indexOf(form) === -1) dirty.push(form);
    var note = form.querySelector("[data-unsaved-note]");
    if (note) note.hidden = false;
  }
  // The names of the changed forms inside ``box``: replacing it would lose them.
  portalWarnUnsaved.inside = function (box) {
    return live().filter(function (f) { return box.contains(f); })
      .map(function (f) { return f.getAttribute("data-warn-unsaved"); });
  };
  // The other changed sections, for the question before ``form`` is sent.
  portalWarnUnsaved.others = function (form, button) {
    // One that stays on the page (a download, a new tab, saved in the background) loses nothing.
    if (["data-download", "data-autosave", "data-swap"].some(function (a) { return form.hasAttribute(a); })) return [];
    // The helper's own forms are answered inside its panel.
    if (Array.prototype.some.call(form.attributes, function (a) { return /^data-(assistant|helper)-/.test(a.name); })) return [];
    if (button && (button.getAttribute("formtarget") || button.hasAttribute("data-download"))) return [];
    if (form.target && form.target !== "_self") return [];
    return live().filter(function (f) { return f !== form; })
      .map(function (f) { return f.getAttribute("data-warn-unsaved"); });
  };
  // Agreed: the browser needn't ask again. Only for this going: one that turns out to be a
  // download stays on the page, and the next one asks.
  function leave() { submitting = true; window.setTimeout(function () { submitting = false; }, 1000); }
  portalWarnUnsaved.leave = leave;
  // A link to another page asks in the portal's own box. Closing the tab, Back and a
  // typed address can only be asked by the browser itself (beforeunload, below).
  window.addEventListener("click", function (e) {
    if (e.defaultPrevented || submitting || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a || (a.target && a.target !== "_self") || a.hasAttribute("download") || !/^https?:$/.test(a.protocol)) return;
    if (a.href.split("#")[0] === window.location.href.split("#")[0] || !live().length) return;
    e.preventDefault();
    var names = live().map(function (f) { return f.getAttribute("data-warn-unsaved"); });
    // One form that can keep a draft offers it (D-DRAFTS).
    var keep = live().length === 1 && live()[0].requestSubmit ? live()[0].querySelector("[data-save-draft]") : null;
    portalQuestion({ also: keep ? "Save as draft" : "", title: "Leave without saving?", text: "You have unsaved changes in " + names.join(", ") + ". Leaving loses them.",
      yes: "Leave without saving", no: "Keep editing", danger: true }, function (yes) {
      if (yes === "also") { keep.form.requestSubmit(keep); return; }
      if (yes) { leave(); window.location.href = a.href; }
    });
  });
  portalContent.on(function (root) { portalContent.each(root, "form[data-warn-unsaved]", "warnUnsaved", function (form) {
    form.addEventListener("input", function () { markDirty(form); });
    form.addEventListener("change", function () { markDirty(form); });
    if (form.hasAttribute("data-unsaved")) markDirty(form); // came back with words that were not kept
    form.addEventListener("submit", function (e) {
      if (!e.defaultPrevented) leave();
    });
    if (listening) return;
    listening = true;
    window.addEventListener("beforeunload", function (e) {
      if (submitting || !live().length) return;
      e.preventDefault();
      e.returnValue = "";
    });
  }); });
}

// Money typed in dollars shows what it will be saved as: an input with
// data-money-preview="per month" fills its sibling [data-money-out] with
// "= $75.00 per month" (the server parses the same way and checks again).
function portalMoneyPreview() {
  "use strict";
  function show(input) {
    var out = input.parentNode.querySelector("[data-money-out]");
    if (!out) return;
    var raw = input.value.replace(/[$,\s]/g, "");
    if (!/^\d+(\.\d{0,2})?$/.test(raw)) { out.textContent = raw ? "Enter dollars, e.g. 75.00" : ""; return; }
    var parts = raw.split(".");
    var cents = (parts[1] || "") + "00";
    var dollars = String(parseInt(parts[0], 10)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    var unit = input.getAttribute("data-money-preview");
    out.textContent = "= $" + dollars + "." + cents.slice(0, 2) + (unit ? " " + unit : "");
  }
  portalContent.on(function (root) {
    portalContent.each(root, "input[data-money-preview]", "moneyPreview", function (input) {
      input.addEventListener("input", function () { show(input); });
    });
  });
}

portalWarnUnsaved();
portalMoneyPreview();

// Record payments (WT-033): "Add another row" copies an empty row in place, so
// nothing typed is lost; without JavaScript the button re-posts the form and
// the server adds the row.
(function () {
  "use strict";
  portalContent.on(function (root) { portalContent.each(root, "[data-add-row]", "addRow", function (button) {
    var form = button.form;
    var body = form && form.querySelector("[data-batch-rows]");
    var count = form && form.querySelector("input[name=rows]");
    if (!body || !count) return;
    var max = parseInt(body.getAttribute("data-max"), 10) || 60;
    button.addEventListener("click", function (e) {
      var rows = body.querySelectorAll("tr[data-batch-row]");
      var n = parseInt(count.value, 10) || rows.length;
      if (!rows.length || n >= max) return;
      e.preventDefault();
      var row = rows[0].cloneNode(true);
      row.classList.remove("row-error");
      row.removeAttribute("id");
      Array.prototype.forEach.call(row.querySelectorAll("[id], [for], [name]"), function (el) {
        ["id", "for", "name"].forEach(function (attr) {
          var v = el.getAttribute(attr);
          if (v) el.setAttribute(attr, v.replace(/_\d+$/, "_" + n));
        });
        el.removeAttribute("aria-invalid");
        el.removeAttribute("aria-describedby");
        if (el.tagName === "SELECT") el.selectedIndex = 0;
        else if (el.tagName === "INPUT" && el.type !== "date") el.value = "";
      });
      Array.prototype.forEach.call(row.querySelectorAll("label.sr-only"), function (l) {
        l.textContent = l.textContent.replace(/row \d+$/, "row " + (n + 1));
      });
      var title = row.querySelector(".cell-title");
      if (title) title.textContent = "Check " + (n + 1);
      body.appendChild(row);
      count.value = n + 1;
      if (n + 1 >= max) button.hidden = true;
      var first = row.querySelector("select, input");
      if (first) first.focus();
    });
  }); });
})();

// <details data-collapse-narrow open> starts closed on a phone (board
// controls that would push the page's own content down, WT-044). Without
// JavaScript it stays open.
(function () {
  "use strict";
  if (!window.matchMedia || !window.matchMedia("(max-width: 820px)").matches) return;
  portalContent.on(function (root) {
    portalContent.each(root, "details[data-collapse-narrow]", "collapseNarrow", function (d) {
      d.open = false;
    });
  });
})();

// --- Phone layout and in-page navigation (walkthrough fixes, D48) ----------------

// Filter and tab links (<nav data-swap>) swap only the list region
// ([data-swap-region]) in place: no reload, no jump to the top. The address
// bar follows (back and forward work). Without JavaScript the plain link
// loads the page at #results, which is the list, so it stays in view.
(function () {
  "use strict";
  if (!window.fetch || !window.DOMParser || !window.history || !history.pushState) return;
  function region() { return document.querySelector("[data-swap-region]"); }
  if (!region()) return;
  function plain(url) { var u = new URL(url, window.location.href); u.hash = ""; return u.href; }
  function markCurrent(url) {
    var here = plain(url);
    Array.prototype.forEach.call(document.querySelectorAll("nav[data-swap]"), function (nav) {
      var links = nav.querySelectorAll("a[href]");
      var match = null;
      Array.prototype.forEach.call(links, function (a) { if (plain(a.href) === here) match = a; });
      if (!match) return;
      var attr = nav.classList.contains("filters") ? "true" : "page";
      Array.prototype.forEach.call(links, function (a) { a.removeAttribute("aria-current"); });
      match.setAttribute("aria-current", attr);
    });
  }
  // The list is replaced without leaving the page, so ask here as leaving would.
  function mayReplace(go, stay) {
    var names = portalWarnUnsaved.inside && region() ? portalWarnUnsaved.inside(region()) : [];
    if (!names.length) { go(); return; }
    portalQuestion({ title: "Continue without saving?", text: "You have unsaved changes in " + names.join(", ") + ". Continuing loses them.",
      yes: "Continue without saving", no: "Keep editing", danger: true }, function (yes) { if (yes) go(); else if (stay) stay(); });
  }
  function swap(url, push, focusHref) {
    var current = region();
    if (!current) { window.location.href = url; return; }
    current.setAttribute("aria-busy", "true");
    fetch(plain(url), { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error("reload");
        return r.text();
      })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var fresh = doc.querySelector("[data-swap-region]");
        if (!fresh) throw new Error("reload");
        // Navs outside the region come from the new page too (counts, links).
        var oldNavs = document.querySelectorAll("nav[data-swap]");
        var newNavs = doc.querySelectorAll("nav[data-swap]");
        var placed = document.importNode(fresh, true);
        current.replaceWith(placed);
        // Its forms, pickers and tables are set up as on a page just opened.
        document.dispatchEvent(new CustomEvent("hoa:content-replaced", { detail: { root: placed } }));
        if (oldNavs.length === newNavs.length) {
          Array.prototype.forEach.call(oldNavs, function (nav, i) {
            if (document.contains(nav)) nav.replaceWith(document.importNode(newNavs[i], true));
          });
        }
        if (doc.title) document.title = doc.title;
        if (push) { at += 1; history.pushState({ swap: true, at: at }, "", plain(url)); last = window.location.href; }
        markCurrent(url);
        var target = null;
        if (focusHref) {
          Array.prototype.forEach.call(document.querySelectorAll("nav[data-swap] a[href]"), function (a) {
            if (!target && plain(a.href) === plain(focusHref)) target = a;
          });
        }
        if (target) target.focus({ preventScroll: true });
      })
      .catch(function () { window.location.href = url; });
  }
  // Where this page stands in the history, so a refused Back or Forward returns to it.
  var at = (history.state && history.state.at) || 0;
  var returning = false;
  history.replaceState({ swap: true, at: at }, "", window.location.href);
  var last = window.location.href;
  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("nav[data-swap] a[href]");
    if (!a || a.target || a.hasAttribute("download")) return;
    if (new URL(a.href, window.location.href).origin !== window.location.origin) return;
    e.preventDefault();
    mayReplace(function () { swap(a.href, true, a.href); });
  });
  window.addEventListener("popstate", function (e) {
    var before = last;
    last = window.location.href;
    if (returning) { returning = false; return; }
    if (!e.state) {
      // A link inside the page ("Skip to content") adds an entry of its own: count it too.
      // The same link again adds none.
      if (last !== before) at += 1;
      history.replaceState({ swap: true, at: at }, "", last);
      return;
    }
    if (!e.state.swap) return;
    var there = e.state.at || 0;
    mayReplace(function () { at = there; swap(window.location.href, false, null); },
      function () { if (there !== at) { returning = true; history.go(at - there); } });
  });
})();

// Make a payment (owner, 2026-12-02: "clicking Make a one-time payment loses
// where you were"): a link in [data-pay-swap] inside a [data-pay-panel] opens
// that option in place. The panels are fetched and swapped (no reload, no
// jump to the top); it is scrolled into view and focus moves to
// the opened form's first field (else its heading). The address bar follows,
// so back and forward work. Without JavaScript the plain link loads My
// account at the panel's #anchor.
(function () {
  "use strict";
  if (!window.fetch || !window.DOMParser || !window.history || !history.pushState) return;
  if (!document.querySelector("[data-pay-panel]")) return;
  function plain(url) { var u = new URL(url, window.location.href); u.hash = ""; return u.href; }
  function focusIn(panel) {
    var open = document.getElementById(panel.id + "-open") || panel;
    // The first field that is shown (not one inside a closed <details>).
    var field = null;
    Array.prototype.some.call(open.querySelectorAll("input:not([type=hidden]):not([disabled]), select, textarea, button, summary"), function (el) {
      if (el.getClientRects().length) { field = el; return true; }
      return false;
    });
    if (!field) {
      field = open.querySelector("h4") || panel.querySelector("h3");
      if (field && !field.hasAttribute("tabindex")) field.setAttribute("tabindex", "-1");
    }
    if (field) field.focus({ preventScroll: true });
  }
  // Every home's panel comes from the fetched page (the server opens one
  // option at a time), then the one clicked is scrolled to and focused.
  function swap(url, id, push) {
    var current = document.getElementById(id);
    if (!current) { window.location.href = url; return; }
    current.setAttribute("aria-busy", "true");
    fetch(plain(url), { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error("reload");
        return r.text();
      })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var fresh = doc.getElementById(id);
        if (!fresh || !fresh.hasAttribute("data-pay-panel")) throw new Error("reload");
        Array.prototype.forEach.call(document.querySelectorAll("[data-pay-panel]"), function (old) {
          var next = old.id && doc.getElementById(old.id);
          if (next && next.hasAttribute("data-pay-panel")) old.replaceWith(document.importNode(next, true));
        });
        if (push) history.pushState({ payPanel: id }, "", plain(url) + "#" + id);
        var panel = document.getElementById(id);
        panel.scrollIntoView({ block: "start" });
        focusIn(panel);
      })
      .catch(function () { window.location.href = url; });
  }
  // The page as first loaded is a step back and forward can return to.
  var first = window.location.hash.slice(1);
  // The hash may name a step inside the panel (#…-choose).
  var firstPanel = first && document.getElementById(first);
  firstPanel = firstPanel && firstPanel.closest("[data-pay-panel]");
  if (!history.state) {
    history.replaceState({
      payPanel: (firstPanel || document.querySelector("[data-pay-panel]")).id
    }, "", window.location.href);
  }
  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("a[data-pay-swap], [data-pay-swap] a[href]");
    if (!a || a.target || a.hasAttribute("download")) return;
    var panel = a.closest("[data-pay-panel]");
    var url = new URL(a.href, window.location.href);
    if (!panel || !panel.id || url.origin !== window.location.origin || url.hash !== "#" + panel.id) return;
    e.preventDefault();
    swap(a.href, panel.id, true);
  });
  window.addEventListener("popstate", function (e) {
    if (e.state && e.state.payPanel) swap(window.location.href, e.state.payPanel, false);
  });
})();

// One control per form: a header button (<a data-opens="panel-id">) opens its
// <details> panel in place, and is hidden while that panel is open.
(function () {
  "use strict";
  portalContent.on(function (root) { portalContent.each(root, "[data-opens]", "opens", function (button) {
    var panel = document.getElementById(button.getAttribute("data-opens"));
    if (!panel || panel.tagName !== "DETAILS") return;
    function sync() {
      button.hidden = panel.open;
      // A panel marked data-hide-closed is shown only while open.
      if (panel.hasAttribute("data-hide-closed")) panel.hidden = !panel.open;
    }
    button.addEventListener("click", function (e) {
      e.preventDefault();
      panel.hidden = false;
      panel.open = true;
      sync();
      panel.scrollIntoView({ block: "start" });
      var field = panel.querySelector("input:not([type=hidden]), select, textarea");
      if (field) field.focus({ preventScroll: true });
    });
    panel.addEventListener("toggle", sync);
    sync();
  }); });
})();

// Phones: a sideways-scrolling tab bar shows its current tab (WT-046); list
// filters (details.list-filter) start open on wider screens (WT-047).
(function () {
  "use strict";
  var wide = window.matchMedia && window.matchMedia("(min-width: 821px)").matches;
  portalContent.on(function (root) {
    portalContent.each(root, ".subnav [aria-current=page]", "subnavScroll", function (a) {
      var bar = a.parentElement;
      if (bar && bar.scrollWidth > bar.clientWidth) {
        bar.scrollLeft = a.offsetLeft - bar.offsetLeft - (bar.clientWidth - a.offsetWidth) / 2;
      }
    });
    // A link that stands alone in its paragraph or cell (no sentence around
    // it) gets the 44px tap height on phones (WT-036), like p.link-row.
    var main = root === document ? document.getElementById("main") : root;
    if (main) {
      portalContent.each(main, "p > a, dd > a, li > a, div > a, span > a", "tapLink", function (a) {
        var parent = a.parentElement;
        // Summary tiles (.stat) are cards, not text links: they keep their
        // stacked label, amount and hint (WT-026).
        if (a.classList.contains("btn") || a.classList.contains("stat") || parent.children.length !== 1) return;
        var around = parent.textContent.replace(/\s+/g, " ").trim().length - a.textContent.replace(/\s+/g, " ").trim().length;
        if (around <= 3) a.classList.add("tap");
      });
    }
    // "Jump to section" on a phone (WT-027): the same as following the link.
    portalContent.each(root, "select[data-jump]", "jump", function (sel) {
      sel.addEventListener("change", function () {
        if (sel.value && sel.value.charAt(0) === "#") window.location.hash = sel.value;
      });
    });
    if (wide) {
      portalContent.each(root, "details.list-filter", "listFilter", function (d) {
        d.open = true;
        d.classList.add("js-open");
      });
    }
  });
  // A link to #something inside a closed panel or folded section (<details>,
  // e.g. the Community settings index, WT-014) opens it first, on load and on
  // in-page links.
  function openTo(hash) {
    if (!hash || hash.length < 2) return;
    var target = null;
    try { target = document.getElementById(decodeURIComponent(hash.slice(1))); } catch (err) { return; }
    for (var d = target && target.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) {
      d.hidden = false;
      d.open = true;
    }
    // A rule on Community settings (#rule-<key>, the setup wizard's and
    // other pages' links) also opens its edit panel.
    var edit = target && target.matches("li.rule") && target.querySelector(":scope > details.rule-edit");
    if (edit) { target.hidden = false; edit.open = true; }
    if (target) target.scrollIntoView({ block: "start" });
  }
  // A form that came back with something to fix opens at the message naming it
  // (#719): it can sit below a phone's first screen, and then the page looks
  // as if nothing happened. An address with a #part on the page opens there.
  function toErrors() {
    var box = document.querySelector("main .form-errors, main .errorlist.nonfield");
    if (!box) return;
    for (var d = box.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
    if (!box.hasAttribute("tabindex")) box.setAttribute("tabindex", "-1");
    box.focus({ preventScroll: true });
    var r = box.getBoundingClientRect();
    if (r.top < 0 || r.bottom > window.innerHeight) {
      box.scrollIntoView({ block: "start" });
    }
  }
  var part = "";
  try { part = decodeURIComponent(window.location.hash.slice(1)); } catch (err) { part = ""; }
  if (part && document.getElementById(part)) openTo(window.location.hash);
  else toErrors();
  window.addEventListener("hashchange", function () { openTo(window.location.hash); });
})();

// Board cue (D64): the "Board" badge rendered by base.html in the strip at
// the top of a board page moves beside the page's heading (an eyebrow above
// the <h1>, so the heading's own text stays the page name).
(function () {
  "use strict";
  portalContent.on(function (root) {
    var badge = root.querySelector("[data-board-badge]");
    var main = root === document ? document.querySelector("main") : root;
    var h1 = main && (main.querySelector(".page-head h1") || main.querySelector("h1"));
    if (!badge || !h1 || !h1.parentNode || h1.portalReady_boardBadge) return;
    h1.portalReady_boardBadge = true;
    var tag = badge.cloneNode(true);
    tag.removeAttribute("data-board-badge");
    tag.classList.add("board-badge-head");
    tag.setAttribute("aria-hidden", "true"); // the strip already says it
    h1.parentNode.insertBefore(tag, h1);
    document.documentElement.classList.add("board-badge-moved");
  });
})();

// <input type="checkbox" data-gate> in a form: the form's <button data-gated>
// stay disabled until it is ticked (the release-notes review, D141). The server
// checks the box too, so this only saves a round trip.
(function () {
  "use strict";
  portalContent.on(function (root) { portalContent.each(root, "input[data-gate]", "gate", function (box) {
    var form = box.form;
    if (!form) return;
    function sync() {
      Array.prototype.forEach.call(form.querySelectorAll("button[data-gated]"), function (b) {
        b.disabled = !box.checked;
      });
    }
    box.addEventListener("change", sync);
    sync();
  }); });
  // <fieldset data-gate-pick>: they stay disabled until one of its choices is picked
  // (Continue on the setup steps' Paying step, D-SETUP-PAY). Again on pageshow: Back can
  // bring a pick back without a change event.
  portalContent.on(function (root) { portalContent.each(root, "fieldset[data-gate-pick]", "gatePick", function (set) {
    var form = set.form;
    if (!form) return;
    function sync() {
      var picked = Boolean(set.querySelector("input[type=radio]:checked"));
      Array.prototype.forEach.call(form.querySelectorAll("button[data-gated]"), function (b) { b.disabled = !picked; });
    }
    set.addEventListener("change", sync);
    window.addEventListener("pageshow", sync);
    sync();
  }); });
})();

// Finance review U4: ticked amounts added up as you tick.
//   <div data-tick-sum> holds checkboxes with data-cents, a [data-tick-total]
//   that reads "N ticked, $X" and a <button data-tick-all> that ticks or
//   unticks them all.
(function () {
  "use strict";
  function money(cents) {
    var sign = cents < 0 ? "-" : "";
    cents = Math.abs(cents);
    var dollars = Math.floor(cents / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    var rest = cents % 100;
    return sign + "$" + dollars + "." + (rest < 10 ? "0" : "") + rest;
  }
  portalContent.on(function (root) { portalContent.each(root, "[data-tick-sum]", "tickSum", function (box) {
    var boxes = box.querySelectorAll("input[type=checkbox][data-cents]");
    var out = box.querySelector("[data-tick-total]");
    var all = box.querySelector("[data-tick-all]");
    function update() {
      var n = 0, sum = 0;
      Array.prototype.forEach.call(boxes, function (b) {
        if (b.checked) { n += 1; sum += parseInt(b.getAttribute("data-cents"), 10) || 0; }
      });
      if (out) out.textContent = n + " checked, " + money(sum);
      if (all) all.textContent = n === boxes.length ? "Uncheck all" : "Select all";
    }
    if (all) {
      all.hidden = false;
      all.addEventListener("click", function (e) {
        e.preventDefault();
        var tick = box.querySelectorAll("input[type=checkbox][data-cents]:checked").length !== boxes.length;
        Array.prototype.forEach.call(boxes, function (b) { b.checked = tick; });
        update();
      });
    }
    box.addEventListener("change", update);
    update();
  }); });
  // The dashboard's "Approve ticked (N)" (0.57.0): how many steps are ticked; the form
  // goes to Decisions waiting for you, which shows the choices and asks once for a passkey.
  portalContent.on(function (root) { portalContent.each(root, "[data-batch-form]", "batchForm", function (form) {
    // The button sits beside the Decisions waiting link, tied to the form by form="<id>".
    var out = form.querySelector("[data-batch-count]") ||
      document.querySelector('[form="' + form.id + '"] [data-batch-count]');
    function update() {
      var n = form.querySelectorAll("input[data-batch-tick]:checked").length;
      if (out) out.textContent = "(" + n + ")";
    }
    form.addEventListener("change", update);
    update();
  }); });
})();

// Community settings (owner 2026-12-02): one rule's edit panel open at a
// time, and Find a setting filters the rules by label or key as typed
// (without scripts the box stays hidden and every rule is listed).
(function () {
  "use strict";
  portalContent.on(function (root) {
    portalContent.each(root, "details.rule-edit", "ruleEdit", function (d) {
      d.addEventListener("toggle", function () {
        if (!d.open) return;
        Array.prototype.forEach.call(document.querySelectorAll("details.rule-edit"), function (other) {
          if (other !== d && other.open) other.open = false;
        });
      });
    });
    portalContent.each(root, "[data-rule-search-box]", "ruleSearch", search);
  });
  function search(box) {
  var input = box.querySelector("[data-rule-search]");
  if (!input) return;
  box.hidden = false;
  var none = box.querySelector("[data-rule-search-none]");
  var sections = document.querySelectorAll("details.rules");
  var others = document.querySelectorAll("[data-rule-other]");
  var initial = Array.prototype.map.call(sections, function (s) { return s.open; });
  function run() {
    var q = input.value.trim().toLowerCase();
    var total = 0;
    Array.prototype.forEach.call(sections, function (sec, i) {
      var shown = 0;
      Array.prototype.forEach.call(sec.querySelectorAll("li.rule[data-search]"), function (li) {
        var hit = !q || li.getAttribute("data-search").indexOf(q) !== -1;
        li.hidden = !hit;
        if (hit) shown += 1;
      });
      total += shown;
      sec.hidden = Boolean(q) && shown === 0;
      sec.open = q ? shown > 0 : initial[i];
      var link = document.querySelector('.page-index [data-sec="' + sec.id + '"]');
      if (link) link.hidden = sec.hidden;
    });
    Array.prototype.forEach.call(others, function (el) {
      el.hidden = Boolean(q);
      var link = document.querySelector('.page-index [data-sec="' + el.id + '"]');
      if (link) link.hidden = Boolean(q);
    });
    if (none) none.textContent = !q ? "" : total ? total + (total === 1 ? " setting matches." : " settings match.") : "No settings match.";
  }
  input.addEventListener("input", run);
  if (input.value) run();
  }
})();

// Finance words explained (owner 2026-12-02, D-TERMS): {% explain %} draws a
// dotted word (a button) and its popover (role=tooltip, in the page for screen
// readers). Hover and keyboard focus show it by CSS; here a tap or click opens
// and closes it, Escape closes it, and the popover is placed so it stays on
// screen (position fixed, clamped to the viewport; CSSOM, allowed by the CSP).
(function () {
  "use strict";
  var MARGIN = 8;
  var listening = false;
  function words() { return document.querySelectorAll("[data-explain]"); }

  function place(word) {
    var trigger = word.querySelector(".explain-term");
    var pop = word.querySelector(".explain-pop");
    if (!trigger || !pop) { return; }
    var box = trigger.getBoundingClientRect();
    var vw = document.documentElement.clientWidth || window.innerWidth;
    var vh = window.innerHeight;
    var width = Math.min(340, vw - 2 * MARGIN);
    var left = Math.max(MARGIN, Math.min(box.left - 12, vw - width - MARGIN));
    pop.style.left = left + "px";
    pop.style.top = box.bottom + 8 + "px";
    pop.style.width = width + "px";
    // Not enough room below: above the word instead.
    var height = pop.offsetHeight;
    if (height && box.bottom + 8 + height > vh - MARGIN && box.top - 8 - height >= MARGIN) {
      pop.style.top = box.top - 8 - height + "px";
    }
  }
  function setOpen(word, open) {
    word.classList.toggle("is-open", open);
    var trigger = word.querySelector(".explain-term");
    if (trigger) { trigger.setAttribute("aria-expanded", open ? "true" : "false"); }
    if (open) { place(word); }
  }
  function closeAll(except) {
    Array.prototype.forEach.call(document.querySelectorAll("[data-explain].is-open"), function (w) {
      if (w !== except) { setOpen(w, false); }
    });
  }
  function bind(word) {
    var trigger = word.querySelector(".explain-term");
    if (!trigger) { return; }
    trigger.addEventListener("click", function (event) {
      event.preventDefault();
      var open = !word.classList.contains("is-open");
      closeAll(word);
      word.classList.remove("is-dismissed");
      setOpen(word, open);
      if (!open) { word.classList.add("is-dismissed"); }
    });
    word.addEventListener("mouseenter", function () { place(word); });
    trigger.addEventListener("focus", function () { word.classList.remove("is-dismissed"); place(word); });
    word.addEventListener("mouseleave", function () { word.classList.remove("is-dismissed"); });
    trigger.addEventListener("blur", function () { setOpen(word, false); });
  }
  portalContent.on(function (root) {
    var found = false;
    portalContent.each(root, "[data-explain]", "explain", function (word) { found = true; bind(word); });
    if (found && !listening) { listening = true; listen(); }
  });
  function listen() {
  document.documentElement.classList.add("explain-js");
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") { return; }
    Array.prototype.forEach.call(words(), function (word) {
      if (word.classList.contains("is-open") || word.contains(document.activeElement) || word.matches(":hover")) {
        setOpen(word, false);
        word.classList.add("is-dismissed");
      }
    });
  });
  document.addEventListener("click", function (event) {
    if (!event.target.closest || !event.target.closest("[data-explain]")) { closeAll(null); }
  });
  function replace() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-explain].is-open"), place);
  }
  window.addEventListener("scroll", replace, { passive: true });
  window.addEventListener("resize", replace);
  }
})();

// Checklist search (b068, WD-BOARD-023): a search box (data-check-filter =
// the id of a list of checkboxes) hides the choices whose label does not
// match. Ticked choices always stay visible. Without script the box stays
// hidden and the whole list shows.
(function () {
  "use strict";
  portalContent.on(function (root) { portalContent.each(root, "[data-check-filter]", "checkFilter", function (input) {
    var list = document.getElementById(input.getAttribute("data-check-filter"));
    if (!list) return;
    var box = input.closest("[data-check-filter-box]");
    if (box) box.hidden = false;
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase();
      Array.prototype.forEach.call(list.querySelectorAll("label"), function (label) {
        var tick = label.querySelector("input[type=checkbox]");
        if (!tick) return;
        var hit = !q || tick.checked || label.textContent.toLowerCase().indexOf(q) !== -1;
        label.parentElement.hidden = !hit;
      });
    });
  }); });
})();

// <div data-poll="/url/"> follows a background job (owner 2026-12-04: a
// print-and-mail send, and the long jobs of core/background.py): every 2
// seconds the element is replaced by the URL's answer. A background-run
// answer (core/_background_status.html) is swapped in place and followed until
// it no longer polls; slower after a minute, and a dropped connection tries
// again later. Any other answer (the send panel) ends with one page reload so
// everything on the page shows the result. Without script the page has a
// <noscript> refresh instead. No inline script.
(function () {
  "use strict";
  if (!window.fetch || !window.DOMParser) return;
  function follow(el, wait, misses) {
    misses = misses || 0;
    var url = el.getAttribute("data-poll");
    if (!url || url.charAt(0) !== "/") return;
    window.setTimeout(function () {
      if (!document.contains(el)) return;
      if (portalAsking()) { follow(el, 1000, misses); return; }
      fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
        .then(function (r) {
          if (!r.ok || r.redirected) return null; // signed out or gone: stop following
          return r.text();
        })
        .then(function (html) {
          if (html === null) return;
          if (portalAsking()) { follow(el, 1000, misses); return; }
          var doc = new DOMParser().parseFromString(html.trim(), "text/html");
          var run = doc.querySelector("[data-testid=background-run]");
          var next = run || doc.body.firstElementChild;
          if (!next) return;
          next = document.importNode(next, true);
          el.replaceWith(next);
          if (next.hasAttribute("data-poll")) follow(next, run ? Math.min(wait * 1.25, 10000) : wait);
          // A run whose result is this page (data-reload, 0.90.0): reload once
          // so the page shows it; any other answer (the send panel) too.
          else if (!run || next.hasAttribute("data-reload")) window.location.reload();
        })
        .catch(function () {
          if (misses < 30) follow(el, Math.max(wait, 15000), misses + 1); // a dropped connection: try again
        });
    }, wait);
  }
  portalContent.on(function (root) {
    portalContent.each(root, "[data-poll]", "poll", function (el) { follow(el, 2000); });
  });
})();
// "Select all on this page" (Inbox, 0.73.0): ticks every box of its group. The
// server also files the whole page when it is ticked, so it works without this.
(function () {
  portalContent.on(function (root) { portalContent.each(root, "[data-select-all]", "selectAll", function (all) {
    var group = all.getAttribute("data-select-all");
    var boxes = document.querySelectorAll('[data-select-item="' + group + '"]');
    // D203: the bulk bar's count ("3 selected") beside the button.
    var count = document.querySelector('[data-select-count="' + group + '"]');
    function sync() {
      var ticked = 0;
      Array.prototype.forEach.call(boxes, function (b) { if (b.checked) { ticked += 1; } });
      all.checked = boxes.length > 0 && ticked === boxes.length;
      all.indeterminate = ticked > 0 && ticked < boxes.length;
      if (count) { count.textContent = ticked + " selected"; count.hidden = false; }
    }
    all.addEventListener("change", function () {
      Array.prototype.forEach.call(boxes, function (b) { b.checked = all.checked; });
      sync();
    });
    Array.prototype.forEach.call(boxes, function (b) { b.addEventListener("change", sync); });
    sync();
  }); });
})();
// Inbox tag picker (0.73.0): type to narrow the tags; a board member creates a
// tag in place (it is added and ticked, the page and its ticks stay).
(function () {
  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    if (m) { return decodeURIComponent(m[1]); }
    var i = document.querySelector("input[name=csrfmiddlewaretoken]");
    return i ? i.value : "";
  }
  portalContent.on(function (root) { portalContent.each(root, "[data-tag-picker]", "tagPicker", function (box) {
    var filter = box.querySelector("[data-tag-filter]");
    var list = box.querySelector("[data-tag-list]");
    var input = box.querySelector("[data-tag-new]");
    var button = box.querySelector("[data-tag-create]");
    var status = box.querySelector("[data-tag-status]");
    var url = box.getAttribute("data-create-url");
    var formId = box.getAttribute("data-form");
    if (filter) {
      filter.hidden = false;
      filter.addEventListener("input", function () {
        var q = filter.value.trim().toLowerCase();
        Array.prototype.forEach.call(list.children, function (li) {
          var hit = !q || li.textContent.toLowerCase().indexOf(q) !== -1 || li.querySelector("input:checked");
          li.hidden = !hit;
        });
        if (input && q && !input.value) { input.placeholder = filter.value.trim(); }
      });
    }
    if (!(url && input && button && window.fetch)) { return; }
    button.hidden = false;
    function label() {
      var name = input.value.trim() || (filter && filter.value.trim()) || "";
      button.textContent = name ? "Create tag “" + name + "”" : "Create tag";
    }
    input.addEventListener("input", label);
    if (filter) { filter.addEventListener("input", label); }
    button.addEventListener("click", function (e) {
      e.preventDefault();
      var name = input.value.trim() || (filter && filter.value.trim()) || "";
      if (!name) { input.focus(); return; }
      var body = new FormData();
      body.append("name", name);
      fetch(url, { method: "POST", body: body, credentials: "same-origin",
        headers: { "Accept": "application/json", "X-CSRFToken": csrf() } })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.error) { status.textContent = data.error; return; }
          var existing = list.querySelector('input[value="' + data.id + '"]');
          if (!existing) {
            var li = document.createElement("li");
            var lab = document.createElement("label");
            lab.className = "tag-chip";
            existing = document.createElement("input");
            existing.type = "checkbox"; existing.name = "tags"; existing.value = String(data.id);
            if (formId) { existing.setAttribute("form", formId); }
            var span = document.createElement("span");
            span.textContent = data.name;
            lab.appendChild(existing); lab.appendChild(document.createTextNode(" ")); lab.appendChild(span);
            li.appendChild(lab); list.appendChild(li);
          }
          existing.checked = true;
          existing.closest("li").hidden = false;
          input.value = ""; label();
          status.textContent = "Tag “" + data.name + "” " + (data.created ? "created and chosen." : "chosen.");
        })
        .catch(function () { status.textContent = "The tag could not be created. Try again."; });
    });
  }); });
})();

// A list filter (Paper mail batch's homes, 0.90.0): <input data-list-filter="id">
// hides the list's items that do not contain the typed words. Without script
// the whole list shows and the box stays hidden.
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("[data-list-filter]"), function (input) {
    var list = document.getElementById(input.getAttribute("data-list-filter"));
    if (!list) return;
    var box = input.closest("[data-list-filter-box]");
    if (box) box.hidden = false;
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase();
      Array.prototype.forEach.call(list.children, function (li) {
        li.hidden = !!q && li.textContent.toLowerCase().indexOf(q) === -1;
      });
    });
  });
})();

// Item pages without empty holes (owner 2026-12-11): on a wide screen an item page
// (.item-layout) shows the conversation (.item-main) in the wide column and the status and
// actions (.item-top) with the details (.item-side) beside it. When the conversation is short
// and that side column is long, the details move under the conversation instead
// (.side-under-main), whichever arrangement leaves the smaller empty hole in the wide column.
// Decided at load (again once pictures load) and on a resize only, never when a fold
// opens, so nothing jumps while someone reads. Presentation only: the page's order (and a
// phone's) is unchanged.
(function () {
  "use strict";
  var HOLE = 240;
  var wide = window.matchMedia ? window.matchMedia("(min-width: 1101px)") : null;
  function balance() {
    Array.prototype.forEach.call(document.querySelectorAll(".item-layout"), function (box) {
      var main = box.querySelector(":scope > .item-main");
      var top = box.querySelector(":scope > .item-top");
      var side = box.querySelector(":scope > .item-side");
      box.classList.remove("side-under-main");
      if (!wide || !wide.matches || !main || !top || !side) return;
      var m = main.offsetHeight, t = top.offsetHeight, s = side.offsetHeight;
      var besideHole = Math.max(0, t + s - m);
      var underHole = Math.max(0, t - (m + s));
      if (besideHole > HOLE && underHole < besideHole) box.classList.add("side-under-main");
    });
  }
  balance();
  // Once pictures (plans and photos thumbnails) have loaded the details column is its real
  // height: decide again then (0.101.0 walk: the ARC reviewer's page kept the details beside a
  // short conversation because the decision was made before its thumbnails had a height).
  if (document.readyState !== "complete") window.addEventListener("load", balance);
  var timer = null;
  window.addEventListener("resize", function () {
    clearTimeout(timer);
    timer = setTimeout(balance, 150);
  });
})();

// D-OWNER-SETUP (owner 2026-12-19): the sign-in email's button opens the
// code page with its code after "#code=" (a fragment never reaches the
// server or its logs). It only fills the box; the person still presses Confirm.
(function () {
  "use strict";
  var match = /^#code=([A-Za-z0-9-]{4,12})$/.exec(window.location.hash || "");
  if (!match) return;
  var box = document.querySelector('form input[name="code"]');
  if (box && !box.value) { box.value = match[1].toUpperCase(); }
  if (window.history && window.history.replaceState) {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }
})();
