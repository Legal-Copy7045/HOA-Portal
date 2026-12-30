// The portal's own question boxes (D-ASK, owner 2026-12-25: "stylised like the
// site, not what appears to be system warning boxes in edge"). Loaded before
// app.js, which decides when to ask. One question at a time:
//
//   portalAsk({ title, text, facts: [[label, words]], yes, no, danger,
//               word, simple, also }, answered)
//
// answered(true) runs only when the person presses the button that names the
// action; Cancel, Escape or leaving answers false. ``word`` (SEND) must be typed
// before that button works. ``also`` ("Save as draft") is a third button, answered
// with "also". ``simple`` is a message with one OK button. ``caution`` (an icon's
// address in the sprite) shows it beside the question and makes ``no`` the main button. Every
// word is set with textContent, never as HTML. Without <dialog> the browser's own
// box asks instead, so nothing goes out unasked.
(function () {
  "use strict";
  var ARM_MS = 400; // a second tap of the button that opened the box presses nothing
  var count = 0;

  function el(tag, className, words) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (words) node.textContent = words;
    return node;
  }
  function button(className, words, testid) {
    var b = el("button", className, words);
    b.type = "button";
    b.setAttribute("data-testid", testid);
    return b;
  }
  function plain(q, answered) {
    var words = [q.title, q.text].concat((q.facts || []).map(function (f) { return f[0] + ": " + f[1]; }))
      .filter(Boolean).join("\n");
    if (q.simple) { window.alert(words); answered(true); return; }
    if (!q.word) { answered(window.confirm(words)); return; }
    var typed = window.prompt(words + "\n\nType " + q.word + " to go on.") || "";
    answered(typed.trim().toUpperCase() === q.word);
  }

  function portalAsk(q, answered) {
    answered = answered || function () {};
    if (typeof HTMLDialogElement === "undefined" || !HTMLDialogElement.prototype.showModal) { plain(q, answered); return; }
    if (document.querySelector("dialog.ask[open]")) { answered(false); return; } // one question at a time
    var id = "ask-" + (count += 1);
    var back = document.activeElement;
    var done = false;
    var box = el("dialog", "ask" + (q.danger ? " ask-danger" : "") + (q.caution ? " ask-caution" : "") + (q.word ? " ask-send" : ""));
    box.setAttribute("aria-labelledby", id + "-title");
    box.setAttribute("aria-describedby", id + "-about");
    box.setAttribute("data-testid", "ask");
    var title = el("h2", "ask-title", q.title);
    title.id = id + "-title";
    title.tabIndex = -1;
    if (q.caution) {
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      var use = document.createElementNS("http://www.w3.org/2000/svg", "use");
      svg.setAttribute("class", "icon");
      svg.setAttribute("aria-hidden", "true");
      use.setAttribute("href", q.caution);
      svg.appendChild(use);
      title.insertBefore(svg, title.firstChild);
    }
    var about = el("div", "ask-about");
    about.id = id + "-about";
    if (q.facts && q.facts.length) {
      var list = el("dl", "ask-facts");
      q.facts.forEach(function (f) {
        var row = el("div");
        row.appendChild(el("dt", "", f[0]));
        row.appendChild(el("dd", "", f[1]));
        list.appendChild(row);
      });
      about.appendChild(list);
    }
    if (q.text) about.appendChild(el("p", "", q.text));
    box.appendChild(title);
    box.appendChild(about);

    var input = null;
    if (q.word) {
      var field = el("div", "ask-word");
      var label = el("label", "", "Type ");
      label.appendChild(el("strong", "", q.word));
      label.appendChild(document.createTextNode(" to confirm"));
      input = el("input");
      input.type = "text";
      input.id = id + "-word";
      label.htmlFor = input.id;
      // A phone's keyboard must not correct, suggest or remember the word.
      [["autocomplete", "off"], ["autocorrect", "off"], ["autocapitalize", "characters"], ["spellcheck", "false"],
        ["enterkeyhint", "done"], ["maxlength", "20"], ["data-testid", "ask-word"]].forEach(function (a) { input.setAttribute(a[0], a[1]); });
      field.appendChild(label);
      field.appendChild(input);
      box.appendChild(field);
    }
    var actions = el("div", "ask-actions");
    var no = q.simple ? null : button(q.caution ? "primary" : "secondary", q.no || "Cancel", "ask-no");
    var yes = button(q.danger ? "danger ask-yes" : (q.caution ? "secondary" : "primary") + " ask-yes", q.yes || (q.simple ? "OK" : "Yes"), "ask-yes");
    if (no) actions.appendChild(no);
    var also = q.also ? button("secondary", q.also, "ask-also") : null;
    if (also) actions.appendChild(also);
    if (q.caution && no) actions.insertBefore(yes, no); else actions.appendChild(yes); // the main button last
    box.appendChild(actions);

    var armed = false;
    function ready() { return armed && (!input || input.value.trim().toUpperCase() === q.word); }
    function sync() { yes.disabled = !ready(); }
    function finish(answer) {
      if (done) return; // a second press answers nothing
      done = true;
      if (box.open) box.close();
      box.remove();
      if (back && back.isConnected && back.focus) back.focus();
      answered(answer);
    }
    sync();
    window.setTimeout(function () { armed = true; sync(); }, ARM_MS);
    yes.addEventListener("click", function () { if (ready()) finish(true); });
    if (no) no.addEventListener("click", function () { finish(false); });
    if (also) also.addEventListener("click", function () { if (armed) finish("also"); });
    if (input) {
      input.addEventListener("input", sync);
      input.addEventListener("keydown", function (e) {
        if (e.key !== "Enter" || e.isComposing) return;
        e.preventDefault();
        if (!e.repeat && ready()) finish(true);
      });
    }
    box.addEventListener("cancel", function (e) { e.preventDefault(); finish(Boolean(q.simple)); });
    box.addEventListener("close", function () { finish(Boolean(q.simple)); });
    document.body.appendChild(box);
    box.showModal();
    // The word's box, else the question itself: Enter pressed twice by mistake answers nothing.
    (input || title).focus();
  }
  // While a question is open, scripts that replace part of the page wait.
  portalAsk.open = function () { return Boolean(document.querySelector("dialog.ask[open]")); };
  window.portalAsk = portalAsk;
})();
