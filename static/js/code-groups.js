// The activation code from a printed letter: capitals, shown in groups of four as on the
// letter (catch-up #665). Without this script the box takes the code just the same.
(function () {
  'use strict'
  var box = document.querySelector('[data-code-groups]')
  if (!box) return
  function show () {
    // Typing in the middle is left alone, so the cursor never jumps.
    if (box.selectionStart !== box.value.length) return
    var raw = box.value.toUpperCase().replace(/[\s-]/g, '')
    box.value = (raw.match(/.{1,4}/g) || []).join('-')
  }
  box.addEventListener('input', function (event) {
    if (event.inputType && event.inputType.indexOf('delete') === 0) return
    show()
  })
  if (box.value) show()
})()
