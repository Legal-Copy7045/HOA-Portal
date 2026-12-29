// Upload progress for every form that sends files (0.71.0). The browser
// uploads with a progress bar and a percent, then "Checking the file..."
// while the server checks and scans it, and a clear message if it fails. The
// button is disabled while it works, so it is not pressed twice.
//
// Progressive enhancement: the form is a plain multipart form and works with
// no JavaScript at all. This script only takes over a submit that has files
// chosen; the server's checks, scan and authorization are unchanged (it
// receives the same POST). No inline script and no dynamic code (CSP). Status text is
// set with textContent only. A form the server answers again (what to fix)
// replaces #main in place, parsed with DOMParser; a redirect after a saved
// upload opens the new page with window.location.assign (0.90.0: no
// document.write, which wiped the page's scripts and broke a second try).
(function () {
  "use strict";
  if (!window.XMLHttpRequest || !window.FormData) return;

  var counter = 0;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function hasFiles(form) {
    return Array.prototype.some.call(form.querySelectorAll("input[type=file]"), function (input) {
      return input.files && input.files.length > 0;
    });
  }

  function build(form, anchor) {
    counter += 1;
    var box = el("div", "upload-progress");
    box.hidden = true;
    var label = el("span", "sr-only", "Upload progress");
    label.id = "upload-label-" + counter;
    var track = el("div", "upload-track");
    track.setAttribute("role", "progressbar");
    track.setAttribute("aria-labelledby", label.id);
    track.setAttribute("aria-valuemin", "0");
    track.setAttribute("aria-valuemax", "100");
    track.setAttribute("aria-valuenow", "0");
    var fill = el("div", "upload-fill");
    track.appendChild(fill);
    var percent = el("span", "upload-percent", "0%");
    var row = el("div", "upload-row");
    row.appendChild(track);
    row.appendChild(percent);
    // The live region is present from the start (a region added together
    // with its text is often not announced) and is not hidden.
    var status = el("p", "upload-status small");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    box.appendChild(label);
    box.appendChild(row);
    anchor.parentNode.insertBefore(box, anchor.nextSibling);
    anchor.parentNode.insertBefore(status, box.nextSibling);
    return { box: box, track: track, fill: fill, percent: percent, status: status };
  }

  function show(ui, value) {
    ui.fill.style.width = value + "%";
    ui.track.setAttribute("aria-valuenow", String(value));
    ui.percent.textContent = value + "%";
  }

  function setup(form) {
    if (form.uploadProgressReady) return;
    form.uploadProgressReady = true;
    var anchor = form.querySelector("button[type=submit], input[type=submit]");
    if (!anchor) return;
    var ui = build(form, anchor.closest(".form-actions") || anchor);
    var busy = false;

    function done(message) {
      busy = false;
      form.removeAttribute("aria-busy");
      Array.prototype.forEach.call(form.querySelectorAll("[data-upload-disabled]"), function (b) {
        b.disabled = false;
        b.removeAttribute("data-upload-disabled");
      });
      ui.box.hidden = true;
      ui.status.classList.add("upload-error");
      ui.status.textContent = message;
    }

    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;
      if (busy) { event.preventDefault(); return; }
      if (!hasFiles(form)) return; // nothing to upload: the plain submit
      event.preventDefault();
      busy = true;
      form.setAttribute("aria-busy", "true");
      ui.status.classList.remove("upload-error");
      var data = new FormData(form);
      var submitter = event.submitter;
      // A button with an address of its own ("Remove photo") goes there.
      var own = submitter && submitter.hasAttribute("formaction") ? submitter.formAction : "";
      if (submitter && submitter.name) data.append(submitter.name, submitter.value);
      Array.prototype.forEach.call(form.querySelectorAll("button, input[type=submit]"), function (b) {
        if (!b.disabled) { b.disabled = true; b.setAttribute("data-upload-disabled", "1"); }
      });
      ui.box.hidden = false;
      show(ui, 0);
      ui.status.textContent = "Uploading… 0%";

      var xhr = new XMLHttpRequest();
      xhr.open((form.method || "post").toUpperCase(), own || form.action || window.location.href);
      xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      xhr.upload.addEventListener("progress", function (e) {
        if (!e.lengthComputable) return;
        var value = Math.min(100, Math.round((e.loaded / e.total) * 100));
        show(ui, value);
        ui.status.textContent = "Uploading… " + value + "%";
      });
      xhr.upload.addEventListener("load", function () {
        show(ui, 100);
        ui.status.textContent = "Checking the file…";
      });
      xhr.addEventListener("error", function () {
        done("The upload did not go through. Check your connection and try again.");
      });
      xhr.addEventListener("abort", function () { done("The upload was stopped. Try again."); });
      xhr.addEventListener("timeout", function () { done("The upload took too long. Try again."); });
      xhr.responseType = "blob";
      xhr.addEventListener("load", function () {
        var type = xhr.getResponseHeader("Content-Type") || "";
        var disposition = xhr.getResponseHeader("Content-Disposition") || "";
        if (xhr.status === 413) {
          done("That file is too large. Choose a smaller file and try again.");
        } else if (xhr.status >= 500) {
          done("The file could not be added (error " + xhr.status + "). Try again, or choose another file.");
        } else if (type.indexOf("text/html") !== -1) {
          xhr.response.text().then(function (html) {
            if (redirected(form, xhr, own)) {
              // A saved upload (the server answered with a redirect, which the
              // browser followed): open that page for real. Its messages were
              // already read by that request, so they travel along.
              keepMessages(html);
              window.location.assign(xhr.responseURL);
              return;
            }
            // The form again, with what to fix: swap the page's content in
            // place (never document.write), so the address, the history and
            // the scripts already running stay as they are.
            if (!swapMain(html)) {
              done("The file could not be added (error " + xhr.status + "). Try again, or choose another file.");
            }
          });
        } else if (xhr.status < 400 && disposition.indexOf("attachment") !== -1) {
          // A form whose answer is a file to save (a report, a check result).
          var match = /filename="?([^";]+)"?/.exec(disposition);
          var link = el("a");
          link.href = URL.createObjectURL(xhr.response);
          link.download = match ? match[1] : "download";
          document.body.appendChild(link);
          link.click();
          document.body.removeChild(link);
          done("");
          ui.status.textContent = "Done. Your download has started.";
        } else {
          done("The file could not be added (error " + xhr.status + "). Try again, or choose another file.");
        }
      });
      xhr.send(data);
    });
  }

  function withoutHash(url) {
    var u = new URL(url, window.location.href);
    u.hash = "";
    return u.href;
  }

  // The browser followed a redirect when the answer came from another
  // address than the one the form was sent to.
  function redirected(form, xhr, own) {
    if (!xhr.responseURL) return false;
    var sent = own || form.getAttribute("action") || window.location.href;
    return withoutHash(xhr.responseURL) !== withoutHash(sent);
  }

  var KEEP = "hoa-upload-messages";

  // The redirected page's messages ("Saved.", "Added 2 files."), as text
  // with their kind, read back by the next page (below). Text only.
  function keepMessages(html) {
    try {
      var doc = new DOMParser().parseFromString(html, "text/html");
      var rows = [];
      Array.prototype.forEach.call(doc.querySelectorAll("#main .messages .message"), function (m) {
        rows.push({ tags: m.className.replace(/\bmessage\b/, "").trim(), text: m.textContent.trim() });
      });
      if (rows.length) window.sessionStorage.setItem(KEEP, JSON.stringify(rows));
    } catch (e) { /* no storage: the page opens without the message */ }
  }

  function showKeptMessages() {
    var rows;
    try {
      rows = JSON.parse(window.sessionStorage.getItem(KEEP) || "null");
      window.sessionStorage.removeItem(KEEP);
    } catch (e) { return; }
    var main = document.getElementById("main");
    if (!rows || !rows.length || !main || main.querySelector(".messages")) return;
    var errors = rows.some(function (r) { return /\berror\b/.test(r.tags); });
    var box = el("div", "messages");
    box.setAttribute("role", errors ? "alert" : "status");
    rows.forEach(function (r) {
      var kind = String(r.tags || "").replace(/[^a-z -]/g, "");
      var row = el("div", "message " + kind);
      row.appendChild(el("span", "", String(r.text || "")));
      box.appendChild(row);
    });
    var first = main.querySelector(".page-head") || main.firstElementChild;
    if (first && first.classList.contains("page-head")) {
      first.parentNode.insertBefore(box, first.nextSibling);
    } else {
      main.insertBefore(box, main.firstChild);
    }
  }

  // Swap #main for the answer's #main; false when the answer has none.
  function swapMain(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var fresh = doc.getElementById("main");
    var old = document.getElementById("main");
    if (!fresh || !old) return false;
    var node = document.importNode(fresh, true);
    // Scripts parsed into a document never run; each file script inside the
    // new content is made again so it does (same file, so CSP is unchanged:
    // script-src 'self'; inline code is never copied or run, and JSON data
    // blocks stay as they are).
    Array.prototype.forEach.call(node.querySelectorAll("script[src]"), function (dead) {
      var live = document.createElement("script");
      Array.prototype.forEach.call(dead.attributes, function (a) {
        if (a.name.indexOf("on") !== 0) live.setAttribute(a.name, a.value);
      });
      dead.parentNode.replaceChild(live, dead);
    });
    old.parentNode.replaceChild(node, old);
    if (doc.title) document.title = doc.title;
    init(node);
    // Other scripts that set up elements of the page listen for this.
    document.dispatchEvent(new CustomEvent("hoa:content-replaced", { detail: { root: node } }));
    var focus = node.querySelector(".form-errors") || node.querySelector(".messages, .errorlist, [aria-invalid=true]") || node;
    if (!focus.hasAttribute("tabindex")) focus.setAttribute("tabindex", "-1");
    focus.focus({ preventScroll: false });
    return true;
  }

  // Every upload form under ``root`` (the page, or the swapped-in content,
  // so a second try after a failed upload is handled the same way).
  function init(root) {
    Array.prototype.forEach.call(root.querySelectorAll("form[enctype='multipart/form-data']"), function (form) {
      if (form.querySelector("input[type=file]")) setup(form);
    });
  }

  showKeptMessages();
  init(document);
})();
