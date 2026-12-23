/* Microsoft Clarity loader (community/clarity.py). Drawn only on pages where
   Clarity may load; the project ID comes from this tag's data attribute, so
   no inline script is needed and the Content-Security-Policy stays strict.
   Strict masking is set on <body> (data-clarity-mask="True"). */
(function () {
  "use strict";
  var me = document.currentScript;
  var id = me && me.getAttribute("data-clarity-id");
  if (!id || !/^[a-z0-9]{8,12}$/.test(id)) {
    return;
  }

  /* Clarity's masking leaves out four things (clarity-js 0.8.78: metadata.ts,
     dom.ts, change.ts): the page's title, which can name a person or a home;
     the address of the page before, which can hold a search or a link's code;
     and a short fingerprint of what is typed, from which a phone number can be
     worked out. The first two read as empty to scripts from here on (the tab
     still shows the title). Fields carry the word "hidden", which makes
     Clarity send nothing of them; that would show their placeholder, so it
     reads as empty too. If any of this can't be done, Clarity isn't loaded. */
  function readsEmpty(target, name, set) {
    var rule = { configurable: true, get: function () { return ""; } };
    if (set) { rule.set = set; }
    Object.defineProperty(target, name, rule);
  }
  /* Clarity also sends the address of a tapped link as it is, so an email or
     phone link would name the person: those read as empty too. A link to
     another site (a video meeting's address can hold its passcode) reads as
     that site only. The browser still opens them all. */
  function hideTappedLinks() {
    var href = Object.getOwnPropertyDescriptor(HTMLAnchorElement.prototype, "href");
    Object.defineProperty(HTMLAnchorElement.prototype, "href", {
      configurable: true,
      enumerable: true,
      get: function () {
        var address = href.get.call(this);
        if (/^(mailto|tel|sms):/i.test(address)) { return ""; }
        if (!/^https?:/i.test(address)) { return address; }
        var site = new URL(address).origin;
        return site === window.location.origin ? address : site + "/";
      },
      set: href.set
    });
    var probe = document.createElement("a");
    probe.setAttribute("href", "mailto:x");
    var contact = probe.href;
    probe.setAttribute("href", "https://other.invalid/room?code=x");
    return contact === "" && probe.href === "https://other.invalid/";
  }
  function hideTitleText() {
    document.querySelectorAll("title").forEach(function (title) {
      title.childNodes.forEach(function (node) {
        ["nodeValue", "data", "textContent"].forEach(function (name) { readsEmpty(node, name); });
      });
    });
  }
  function hideFields(root) {
    root.querySelectorAll("input, select, textarea").forEach(function (field) {
      if (field.type === "radio" || field.type === "checkbox") { return; }
      field.setAttribute("data-private", "hidden");
      var hint = field.getAttributeNode("placeholder");
      if (hint) { readsEmpty(hint, "value"); }
    });
  }
  try {
    if (!hideTappedLinks()) { return; }
    hideFields(document);
    // Before Clarity's own observer, so a field added later is marked first.
    new MutationObserver(function (changes) {
      changes.forEach(function (change) {
        change.addedNodes.forEach(function (node) {
          if (node.nodeType === 1) { hideFields(node.parentNode || node); }
        });
      });
    }).observe(document.documentElement, { childList: true, subtree: true });
    var title = Object.getOwnPropertyDescriptor(Document.prototype, "title");
    readsEmpty(document, "referrer");
    readsEmpty(document, "title", function (value) {
      title.set.call(document, value);
      hideTitleText();  // a new title is a new piece of text
    });
    hideTitleText();
    if (document.title !== "" || document.referrer !== "") { return; }
  } catch (e) {
    return;
  }

  window.clarity =
    window.clarity ||
    function () {
      (window.clarity.q = window.clarity.q || []).push(arguments);
    };
  // Nothing for advertising (D-PRIVACY-POLICY): use of the pages only.
  window.clarity("consentv2", { ad_Storage: "denied", analytics_Storage: "granted" });
  var tag = document.createElement("script");
  tag.async = true;
  tag.src = "https://www.clarity.ms/tag/" + id;
  document.head.appendChild(tag);
})();
