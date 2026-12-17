import logging
import uuid

from django.http import HttpRequest, HttpResponse

from core.static_headers import CORP

COEP = "credentialless"


def _loaded_clarity(request) -> bool:
    from community import clarity

    return bool(getattr(request, clarity.LOADED_FLAG, False))


PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
    "microphone=(), payment=(), usb=(), browsing-topics=()"
)


class RequestIDMiddleware:
    """Gives every request a random ID, echoed in X-Request-ID and audit events.

    An incoming X-Request-ID is ignored: clients must not choose IDs that end
    up in the audit log.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.request_id = uuid.uuid4().hex
        response = self.get_response(request)
        if response.status_code >= 500:
            # Monitoring: the hourly count, and the error's signature (class,
            # route name, code location; never the URL, message or user, D45).
            try:
                from core.health import record_server_error

                record_server_error()
            except Exception as exc:  # counting must never break a response
                logging.getLogger(__name__).warning(
                    "error tally failed", extra={"exc_type": type(exc).__name__}
                )
            try:
                from core import errors

                errors.record(request, response.status_code)
            except Exception as exc:  # recording must never break a response
                logging.getLogger(__name__).warning(
                    "error signature failed", extra={"exc_type": type(exc).__name__}
                )
        response["X-Request-ID"] = request.request_id
        # Browser features the portal never uses (review E10). Passkeys
        # (publickey-credentials-*) are deliberately left allowed.
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        # Weekly scan 2026-12-17 (D-SCAN-HEADERS): nothing the portal answers
        # is for another site to load, and a page loads only what agrees to be
        # loaded. A page that loaded Clarity (the board's optional analytics,
        # third-party script and pictures) keeps no embedder policy, so the
        # board's choice keeps working.
        response.setdefault("Cross-Origin-Resource-Policy", CORP)
        if not _loaded_clarity(request):
            response.setdefault("Cross-Origin-Embedder-Policy", COEP)
        return response

    def process_exception(self, request, exception):
        """Note the unhandled exception's class and code location for the
        error signature (D45). Never handles it: Django still answers 500."""
        try:
            from core import errors

            errors.capture_exception(request, exception)
        except Exception as exc:  # monitoring must never break a response
            logging.getLogger(__name__).warning(
                "error capture failed", extra={"exc_type": type(exc).__name__}
            )
        return None


class EmailUnavailableMiddleware:
    """When the mail server is down, say so plainly instead of a 500."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from django.shortcuts import render

        from core.email import EmailUnavailable

        if isinstance(exception, EmailUnavailable):
            from core.errors import EMAIL_UNAVAILABLE, label_error

            label_error(request, EMAIL_UNAVAILABLE)
            return render(request, "email_unavailable.html", status=503)
        return None


class CommunityTimeZoneMiddleware:
    """Every request runs in the community's time zone (D125), so "today",
    times shown on pages and in emails sent from the request are the
    association's, whatever the server's clock says."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from community import site_time

        with site_time.active():
            return self.get_response(request)


def _safe_back(request, value: str | None) -> str | None:
    """A same-site page to return to (path and query only), else None."""
    from urllib.parse import urlsplit

    from django.utils.http import url_has_allowed_host_and_scheme

    if not value or not url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    parts = urlsplit(value)
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        return None
    return path + (f"?{parts.query}" if parts.query else "")


class PostOnlyReturnMiddleware:
    """A button posts to an address that only accepts a form submission. When
    the sign-in has ended (or a fresh second-factor check is asked), the
    person is sent away and then *back* to that address, which the browser
    opens instead of submitting: 405. Owner 2026-12-02.

    - A form posted without a sign-in: the sign-in page returns to the page
      the button was on (the Referer, same site only), not the button's own
      address; nothing was saved, and the page says so.
    - Opening a submit-only address (405 on GET) for a signed-in person:
      back to that page, or the dashboard, with a note; nothing was done."""

    NOTE = "Your sign-in had ended, so nothing was saved: press the button again."
    GET_NOTE = "That button works from its page: nothing was done. Press it again there."

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        user = getattr(request, "user", None)
        signed_in = bool(user is not None and user.is_authenticated)
        if request.method == "POST" and not signed_in and response.status_code == 302:
            return self._login_back(request, response)
        if (
            request.method == "GET"
            and response.status_code == 405
            and signed_in
            and self._after_a_check(request)
        ):
            from django.contrib import messages
            from django.shortcuts import redirect

            messages.info(request, self.GET_NOTE)
            # The Referer is the sign-in or check page itself: the dashboard.
            return redirect("/")
        return response

    @staticmethod
    def _after_a_check(request) -> bool:
        """Only right after the sign-in or a fresh check sent the browser here
        (its Referer is that page): elsewhere a submit-only address still
        answers 405 as before."""
        from urllib.parse import urlsplit

        from django.urls import NoReverseMatch, reverse

        referer = urlsplit(request.META.get("HTTP_REFERER", "") or "").path
        if not referer:
            return False
        pages = []
        for name in (
            "account_login",
            "account_reauthenticate",
            "mfa_reauthenticate",
            "mfa_reauthenticate_webauthn",
            "mfa_authenticate",
            "mfa_phone_authenticate",
        ):
            try:
                pages.append(reverse(name))
            except NoReverseMatch:
                continue
        return any(referer.startswith(p) for p in pages)

    def _login_back(self, request, response):
        from urllib.parse import parse_qs, urlencode, urlsplit

        from django.conf import settings
        from django.shortcuts import resolve_url

        location = response.get("Location", "")
        login = resolve_url(settings.LOGIN_URL)
        parts = urlsplit(location)
        if parts.path != login:
            return response
        back = _safe_back(request, request.META.get("HTTP_REFERER"))
        if not back:
            return response
        query = parse_qs(parts.query)
        query["next"] = [back]
        response["Location"] = f"{login}?{urlencode(query, doseq=True)}"
        import contextlib

        from django.contrib import messages

        with contextlib.suppress(Exception):  # no message store: the redirect still helps
            messages.info(request, self.NOTE)
        return response


class FreshResumeMiddleware:
    """A signed-in submission a service refused for want of a fresh passkey
    or app check (``core.fresh_mfa.refusal``) goes to the check instead of
    showing the refusal, and what was entered is finished after it
    (``core.fresh_resume``; owner 2026-12-02). Never while demo-switched,
    never after the sign-in ended."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if request.method != "POST":
            return response
        from core import fresh_resume

        return fresh_resume.after_refusal(request, response)
