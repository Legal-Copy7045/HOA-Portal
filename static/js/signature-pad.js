// Signature pictures (D-ESIGN-ART): the "Your signature" choice on the
// signing page and on My signature. Enhances every [data-signature-pick]:
// shows the "Draw it" option (hidden without script) and its pad when chosen,
// records the strokes drawn with a finger, a stylus or the mouse (pointer
// events), and keeps them as numbers in the hidden "strokes" field:
// {"w": pad width, "h": pad height, "strokes": [[x, y, x, y, ...], ...]}.
// The server draws the picture again from those numbers; no image leaves the
// browser. No inline scripts (CSP).
(function () {
  "use strict";

  var MAX_POINTS = 3500;
  var MAX_STROKES = 60; // the server's limit (documents/signature_art.py)

  function setup(pick) {
    var drawOption = pick.querySelector("[data-signature-draw-option]");
    var pad = pick.querySelector("[data-signature-pad]");
    if (!drawOption || !pad) return;
    var canvas = pad.querySelector("canvas");
    var field = pick.querySelector("input[name=strokes]");
    var clear = pad.querySelector("[data-signature-clear]");
    var ctx = canvas.getContext("2d");
    var strokes = [];
    var current = null;
    var pointer = null; // the finger or pen drawing now: a second one is ignored
    var points = 0;
    drawOption.hidden = false;

    function chosen() {
      var radio = pick.querySelector("input[name=picture]:checked");
      return radio && radio.value === "drawn";
    }
    function showPad() {
      pad.hidden = !chosen();
    }
    function ink() {
      var style = window.getComputedStyle(canvas);
      return style.color || "#111827";
    }
    function save() {
      field.value = strokes.length
        ? JSON.stringify({ w: canvas.width, h: canvas.height, strokes: strokes })
        : "";
      pad.classList.toggle("has-ink", strokes.length > 0);
    }
    function at(event) {
      var r = canvas.getBoundingClientRect();
      var x = ((event.clientX - r.left) * canvas.width) / r.width;
      var y = ((event.clientY - r.top) * canvas.height) / r.height;
      return [Math.round(x * 10) / 10, Math.round(y * 10) / 10];
    }
    function dot(p) {
      ctx.beginPath();
      ctx.arc(p[0], p[1], 2.5, 0, Math.PI * 2);
      ctx.fill();
    }

    canvas.addEventListener("pointerdown", function (event) {
      if (current) return;
      if (points >= MAX_POINTS || strokes.length >= MAX_STROKES) return;
      event.preventDefault();
      canvas.setPointerCapture(event.pointerId);
      pointer = event.pointerId;
      var p = at(event);
      current = [p[0], p[1]];
      strokes.push(current);
      points++;
      ctx.strokeStyle = ctx.fillStyle = ink();
      ctx.lineWidth = 5;
      ctx.lineCap = ctx.lineJoin = "round";
      dot(p);
    });
    canvas.addEventListener("pointermove", function (event) {
      if (!current || event.pointerId !== pointer || points >= MAX_POINTS) return;
      event.preventDefault();
      var p = at(event);
      var n = current.length;
      ctx.beginPath();
      ctx.moveTo(current[n - 2], current[n - 1]);
      ctx.lineTo(p[0], p[1]);
      ctx.stroke();
      current.push(p[0], p[1]);
      points++;
    });
    function end(event) {
      if (!current || event.pointerId !== pointer) return;
      current = pointer = null;
      save();
    }
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener("pointerleave", end);
    clear.addEventListener("click", function () {
      current = pointer = null;
      strokes = [];
      points = 0;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      save();
    });
    pick.addEventListener("change", function (event) {
      if (event.target && event.target.name === "picture") showPad();
    });
    showPad();
  }

  Array.prototype.forEach.call(document.querySelectorAll("[data-signature-pick]"), setup);
})();
