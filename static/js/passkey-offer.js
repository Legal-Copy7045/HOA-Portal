// D-PASSKEY-FIRST (owner 2026-12-29): offer a saved passkey as soon as the
// sign-in page opens. The browser or password manager lists the passkeys it
// holds for this site under the email box ("conditional" WebAuthn); the page
// is never told whether there are any. Without one nothing opens by itself:
// the email box is simply ready to type in. Any failure before a passkey is
// picked is silent, since the button and the emailed code work without it.
(function () {
  'use strict'
  var STALE_MS = 10 * 60 * 1000
  var form = document.getElementById('mfa_login')
  var field = document.getElementById('mfa_credential')
  var email = document.getElementById('id_login')
  var button = document.getElementById('passkey_login')
  var pkc = window.PublicKeyCredential
  if (!form || !field || !email || !button || !pkc) return
  if (!pkc.parseRequestOptionsFromJSON || !pkc.prototype.toJSON || !pkc.isConditionalMediationAvailable) return

  var waiting = null
  var started = 0
  var typing = false
  var pressed = false // the button's own request is open
  var replaced = false // another tab asked since: the session keeps only the newest question
  var tabs = window.BroadcastChannel ? new BroadcastChannel('passkey-offer') : null
  if (tabs) tabs.onmessage = function () { replaced = true }

  function tellTabs () {
    if (tabs) tabs.postMessage('asked')
  }

  function stop () {
    if (waiting) waiting.abort()
    waiting = null
  }

  async function offer () {
    stop()
    if (typing || pressed) return
    // A page in the background waits until somebody comes to it, so that it doesn't spoil
    // the question of the page they are using.
    if (document.visibilityState !== 'visible') { replaced = true; return }
    var mine = waiting = new AbortController()
    var picked = false
    replaced = false // from here on, also while the question is fetched, another tab's is newer
    started = Date.now()
    try {
      if (!(await pkc.isConditionalMediationAvailable()) || mine.signal.aborted) return
      tellTabs() // the server may keep the new question even if this request is stopped
      var response = await fetch(form.action, {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        signal: mine.signal
      })
      if (!response.ok) return
      var data = await response.json()
      if (mine.signal.aborted) return
      tellTabs()
      var asked = navigator.credentials.get({
        mediation: 'conditional',
        publicKey: pkc.parseRequestOptionsFromJSON(data.request_options.publicKey),
        signal: mine.signal
      })
      ready()
      var credential = await asked
      if (!credential || mine.signal.aborted) return
      picked = true
      field.value = JSON.stringify(credential.toJSON())
      form.submit()
    } catch (e) {
      // Stopped, refused or not supported: the page works as it did before. A passkey
      // that was picked but can't be sent is said, as when the button finds none.
      var note = document.querySelector('[data-passkey-missing]')
      if (picked && note) note.hidden = false
    }
  }

  // The browser opens its list by itself only for the box being typed in.
  // Never move someone who has already gone somewhere else on the page.
  function ready () {
    var at = document.activeElement
    if (email.value || email.getAttribute('aria-invalid') || (at && at !== document.body)) return
    email.focus({ preventScroll: true })
  }

  // One question at a time: the button and the email form end this one first.
  button.addEventListener('click', function () {
    pressed = true
    stop()
    replaced = false
    tellTabs()
  }, true)
  if (email.form) email.form.addEventListener('submit', stop)
  // Someone typing an email isn't using a passkey: take the browser's list away, it
  // would cover the button below. A box filled in by the browser itself doesn't count.
  email.addEventListener('input', function (event) {
    if (!event.inputType || event.inputType === 'insertReplacementText') return
    typing = Boolean(email.value)
    if (typing) stop()
    else if (!waiting) offer()
  })
  document.addEventListener('allauth.error', function () {
    pressed = false
    offer()
  })
  // Back on this page: ask again only if the question is no longer good, because another
  // tab asked since or the session may have ended. Otherwise leave it: a password manager
  // that covered the page may be about to answer it.
  function back () {
    if (document.visibilityState !== 'visible') return
    if (replaced || Date.now() - started > STALE_MS) offer()
  }
  document.addEventListener('visibilitychange', back)
  window.addEventListener('focus', back) // two windows side by side are both visible
  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return
    pressed = false
    offer()
  })
  offer()
})()
