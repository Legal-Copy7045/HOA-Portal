"""One request builder for the portal's calls to outside services (0.63.0).

Python's own HTTP client says ``User-Agent: Python-urllib/3.x``. Some providers
sit behind bot protection that answers that name with 403 before the key is
ever read, and the portal showed it as "the key was not accepted" (PostGrid:
the owner's key worked from curl, failed from the portal). Every outside call
builds its request here, which names the portal instead (no version of
anything that would help an attacker, no host, no personal data).
"""

from __future__ import annotations

import contextlib
import http.client
import os
import socket
import threading
import time
import urllib.request

USER_AGENT = "OakCreekHOAPortal (association portal)"


def http_request(url, *args, **kwargs) -> urllib.request.Request:
    """``urllib.request.Request`` with the portal's User-Agent unless the
    caller set one."""
    headers = dict(kwargs.pop("headers", None) or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = USER_AGENT
    return urllib.request.Request(url, *args, headers=headers, **kwargs)  # noqa: S310  # nosec B310 - callers check the URL


def _shut_at(response, deadline: float) -> threading.Timer | None:
    """At ``deadline``, end the answer's connection, so that a read waiting on it returns: one
    ``read1`` of a chunked answer waits for as many pieces as its framing takes. None when the
    answer has no connection (one without a body, or a test's)."""
    try:
        number = response.fileno()
    except (AttributeError, OSError, ValueError):
        return None
    line = socket.socket(fileno=os.dup(number))  # out of descriptors: an OSError, no read

    def shut():
        with line, contextlib.suppress(OSError):  # the service may have ended it meanwhile
            line.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(max(0, deadline - time.monotonic()), shut)
    timer.daemon = True
    timer.line = line
    timer.start()
    return timer


def read_within(response, limit: int, deadline: float) -> bytes:
    """At most ``limit`` bytes of an answer's body, all of it by ``deadline``
    (``time.monotonic()``), or TimeoutError. A request's own timeout is for each piece: a service
    that sends a few bytes now and then would hold ``response.read()``, and the job with it,
    for ever. (Headers sent that slowly are left to ``core.worker_watch``.)"""
    parts, left = [], limit
    timer = _shut_at(response, deadline)
    try:
        while left > 0 and time.monotonic() <= deadline:
            part = response.read1(min(left, 65536))
            if not part:
                break
            parts.append(part)
            left -= len(part)
    except (OSError, http.client.HTTPException):
        if time.monotonic() <= deadline:
            raise
    finally:
        if timer is not None:
            timer.cancel()
            timer.line.close()
    if time.monotonic() > deadline:
        raise TimeoutError("The answer took too long.")
    return b"".join(parts)
