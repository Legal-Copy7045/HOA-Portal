"""The outside heartbeat (0.119.0, owner 2026-12-16).

The background worker GETs the ping URL saved on Keys and connections
(``HEARTBEAT_URL``, a Checkly heartbeat monitor or any service like it) from
``core.tasks.worker_heartbeat``, every 5 minutes. When the pings stop (the
worker, the database or the whole server is down), the monitor alerts the
owner from outside. A ping never fails or slows the job: a short timeout, every
error swallowed. The URL holds the monitor's token, so it is never logged or
shown; only the outcome is kept, as two ``core.Heartbeat`` rows the Keys and
connections page reads ("Last ping").
"""

from __future__ import annotations

import contextlib
import logging
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from django.utils import timezone

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5  # for each wait
TOTAL_SECONDS = 20  # for the whole call, however slowly the other side answers
OK, FAILED = "outside_ping", "outside_ping_failed"
EVERY_MINUTES = 5  # core.tasks.worker_heartbeat's cron


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the token never follows a redirect to another host


def url_problem(url: str) -> str:
    """Why ``url`` is not a ping URL the portal will call ('' when it is)."""
    from core.credential_checks import host_problem

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "must be a plain https:// address"
    if parts.scheme != "https" or not parts.hostname:
        return "must be an https:// address"
    if port not in (None, 443) or parts.username or parts.password or parts.fragment:
        return "must be a plain https:// address"
    return host_problem(parts.hostname.lower())


def _pinned_https(addresses, total: float = TOTAL_SECONDS):
    """An HTTPS handler that connects only to the checked ``addresses`` while
    TLS still checks the URL's host name (0.122.0 review EXP-001: resolved
    once and pinned, as the mail-server tests do, so a second lookup cannot
    turn the ping toward an internal address). The connection is cut after
    ``total`` seconds: the timeout is per read, so a server that trickles its
    answer could otherwise hold the worker for as long as it likes."""
    import http.client
    import socket
    import ssl
    import threading
    import time

    from core.credential_checks import _connect_any

    class PinnedHTTPSConnection(http.client.HTTPSConnection):
        def connect(self):
            # The time is shared out, so several silent addresses can't add up to more.
            began = time.monotonic()
            sock = _connect_any(addresses, self.port, min(self.timeout, total / len(addresses)))
            sock.settimeout(self.timeout)  # from here on each wait has its full time again
            left = max(0.1, total - (time.monotonic() - began))
            self.sock = self._context.wrap_socket(
                sock, server_hostname=self.host, do_handshake_on_connect=False
            )
            timer = threading.Timer(left, _cut, [self.sock])
            timer.daemon = True
            timer.start()
            self.sock.do_handshake()

    def _cut(sock):
        # The raw socket's own shutdown: the one waiting in a read wakes up with an error.
        with contextlib.suppress(OSError):
            socket.socket.shutdown(sock, socket.SHUT_RDWR)

    class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(PinnedHTTPSConnection, req, context=self._context)

    return PinnedHTTPSHandler(context=ssl.create_default_context())


def send(url: str) -> tuple[bool, str]:
    """GET ``url`` once. (ok, words) - the words never hold the URL."""
    from core.credential_checks import public_addresses
    from core.outbound import http_request

    if url_problem(url):
        return False, "The ping URL is not a public https:// address."
    addresses = public_addresses(urlsplit(url).hostname.lower())
    if not addresses:
        return False, "The ping URL's host does not lead to a public address."
    # No proxy: the connection goes straight to the checked address.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect, _pinned_https(addresses)
    )
    try:
        with opener.open(http_request(url), timeout=TIMEOUT_SECONDS) as response:  # nosec B310
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"No answer ({type(exc).__name__})."
    if 200 <= status < 300:
        return True, f"The monitor answered {status}."
    return False, f"The monitor answered {status}."


def ping(now=None) -> bool | None:
    """Ping the saved URL and record the outcome. None when none is saved."""
    from core import credentials
    from core.models import Heartbeat

    try:
        url = credentials.get("HEARTBEAT_URL")
    except Exception as exc:  # an unreadable value reads as not set
        logger.warning("heartbeat_ping.unreadable", extra={"exc_type": type(exc).__name__})
        return None
    if not url:
        return None
    try:
        ok, _words = send(str(url))
    except Exception as exc:  # never fail the worker's own heartbeat
        logger.warning("heartbeat_ping.error", extra={"exc_type": type(exc).__name__})
        ok = False
    Heartbeat.objects.update_or_create(
        name=OK if ok else FAILED, defaults={"at": now or timezone.now()}
    )
    return ok


def status(now=None) -> dict:
    """What the Keys and connections page shows: set or not, the last good
    ping and the last failed one (times only)."""
    from core import credentials
    from core.models import Heartbeat

    rows = {h.name: h.at for h in Heartbeat.objects.filter(name__in=(OK, FAILED))}
    last_ok, last_failed = rows.get(OK), rows.get(FAILED)
    now = now or timezone.now()
    failing = bool(last_failed and (not last_ok or last_failed > last_ok))
    stale = bool(last_ok and (now - last_ok).total_seconds() > EVERY_MINUTES * 60 * 3)
    return {
        "configured": credentials.is_set("HEARTBEAT_URL"),
        "last_ok": last_ok,
        "last_failed": last_failed,
        "failing": failing,
        "stale": stale and not failing,
    }
