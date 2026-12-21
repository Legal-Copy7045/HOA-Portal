// D-SIGNIN-EASY (owner 2026-12-21): count a passkey prompt that was cancelled
// or timed out on the device for Sign-in insights. The server never sees it
// otherwise. Sends nothing but the fact (the server adds the country).
(function () {
  'use strict'
  var me = document.currentScript
  var url = me && me.dataset.url
  if (!url) return
  document.addEventListener('allauth.error', function (event) {
    var detail = event.detail || {}
    var tags = detail.tags || []
    var name = detail.exception && detail.exception.name
    if (tags.indexOf('webauthn') === -1) return
    if (name !== 'NotAllowedError' && name !== 'AbortError') return
    var token = document.querySelector('input[name=csrfmiddlewaretoken]')
    if (!token) return
    var body = new FormData()
    body.append('csrfmiddlewaretoken', token.value)
    fetch(url, { method: 'POST', body: body, credentials: 'same-origin' }).catch(function () {})
  })
})()
