// D-SIGNIN-EASY (owner 2026-12-21): show "Sign in faster on this device next
// time?" only where this device can make a passkey (a fingerprint, face or
// screen lock the browser can use). An old browser, or a computer with no
// screen lock set up for passkeys, never sees it, and nothing is remembered.
(function () {
  'use strict'
// A board or staff login that still needs a backup sees that question instead.
  var box = document.querySelector('[data-passkey-ask]')
  if (!box) return
  function show (able) {
    var fallback = document.querySelector('[data-backup-fallback]')
    if (able) box.hidden = false
    else if (fallback) fallback.hidden = false
  }
  var pkc = window.PublicKeyCredential
  if (!pkc || typeof pkc.isUserVerifyingPlatformAuthenticatorAvailable !== 'function') return show(false)
  pkc.isUserVerifyingPlatformAuthenticatorAvailable().then(show, function () { show(false) })
})()
