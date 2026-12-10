// Pure rules of the walkthrough (0.89.0), kept apart so tests can run them with node alone.
'use strict';

// A landing on the re-authentication step is the expected fresh second-factor prompt (D136), for
// any page that asks for one (Mail hold, server tasks, Keys and connections), not a dead end.
const REAUTH_LANDING = /\/accounts\/2fa\/reauthenticate(\/webauthn)?\//;
function isReauthLanding(finalPath) {
  return REAUTH_LANDING.test(String(finalPath || ''));
}

// A link that sends a file (work-order PDF, check printing) makes page.goto fail with
// "Download is starting". That is a download, not an HTTP 0 page with a console error.
const DOWNLOAD_ERROR = /Download is starting/;
function isDownloadError(message) {
  return DOWNLOAD_ERROR.test(String(message || ''));
}

// The expected file types of a download: never a web page or an empty type.
const DOWNLOAD_TYPES = /^(application\/(pdf|zip|octet-stream|csv|json|vnd\.[a-z0-9.+-]+)|text\/(csv|calendar|plain)|image\/[a-z.+-]+)$/;
function isDownloadOk(status, type) {
  return status === 200 && DOWNLOAD_TYPES.test(String(type || '').split(';')[0].trim().toLowerCase());
}

module.exports = { REAUTH_LANDING, isReauthLanding, isDownloadError, isDownloadOk, DOWNLOAD_TYPES };
