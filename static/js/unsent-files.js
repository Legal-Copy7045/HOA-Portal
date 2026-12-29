// A photo chosen but not added yet (#661): choosing a file and pressing
// "Send to my neighbors" sent the request without it, and nothing said so.
// The send stops once and asks: add it now, or send without it.
(function () {
  'use strict'
  var note = document.querySelector('[data-unsent-note]')
  if (!note) return
  var waiting = null // the form that was stopped, and its button

  function chosen () {
    return Array.prototype.filter.call(
      document.querySelectorAll('input[type=file][data-added-separately]'),
      function (input) { return input.files && input.files.length > 0 }
    )[0]
  }

  // Before the page's own submit handlers, its question included (#756), so no button is
  // left "working" and nobody confirms twice: on window, and loaded
  // before app.js, whose own listener there asks that question.
  window.addEventListener('submit', function (event) {
    var form = event.target
    if (!form.matches || !form.matches('form[data-needs-files-added]') || !chosen()) return
    event.preventDefault()
    event.stopImmediatePropagation()
    waiting = { form: form, button: event.submitter }
    form.insertAdjacentElement('afterend', note)
    note.hidden = false
    note.querySelector('[data-unsent-add]').focus()
  }, true)

  note.querySelector('[data-unsent-add]').addEventListener('click', function () {
    var input = chosen()
    if (input) input.form.requestSubmit()
  })
  note.querySelector('[data-unsent-drop]').addEventListener('click', function () {
    var input
    while ((input = chosen())) input.value = ''
    note.hidden = true
    if (waiting) waiting.form.requestSubmit(waiting.button)
  })
})()
