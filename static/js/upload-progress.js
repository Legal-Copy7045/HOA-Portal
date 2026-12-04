// Upload progress for every form that sends files (0.71.0). The browser
// uploads with a progress bar and a percent, then "Checking the file..."
// while the server checks and scans it, and a clear message if it fails. The
// button is disabled while it works, so it is not pressed twice.
//
// Progressive enhancement: the form is a plain multipart form and works with
// no JavaScript at all. This script only takes over a submit that has files
// chosen; the server's checks, scan and authorization are unchanged (it
// receives the same POST). No inline script and no dynamic code (CSP). Status text is
// set with textContent only.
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
      if (submitter && submitter.name) data.append(submitter.name, submitter.value);
      Array.prototype.forEach.call(form.querySelectorAll("button, input[type=submit]"), function (b) {
        if (!b.disabled) { b.disabled = true; b.setAttribute("data-upload-disabled", "1"); }
      });
      ui.box.hidden = false;
      show(ui, 0);
      ui.status.textContent = "Uploading… 0%";

      var xhr = new XMLHttpRequest();
      xhr.open((form.method || "post").toUpperCase(), form.action || window.location.href);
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
          // The page the server answered with (the saved page with its
          // message, or the form with what to fix), shown as a normal
          // submit would show it.
          xhr.response.text().then(function (html) {
            try {
              if (xhr.responseURL && xhr.responseURL !== window.location.href) {
                window.history.pushState({}, "", xhr.responseURL);
              }
            } catch (e) { /* the address stays; the page still shows */ }
            document.open();
            document.write(html);
            document.close();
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

  document.querySelectorAll("form[enctype='multipart/form-data']").forEach(function (form) {
    if (form.querySelector("input[type=file]")) setup(form);
  });
})();
