"""One request builder for the portal's calls to outside services (0.63.0).

Python's own HTTP client says ``User-Agent: Python-urllib/3.x``. Some providers
sit behind bot protection that answers that name with 403 before the key is
ever read, and the portal showed it as "the key was not accepted" (PostGrid:
the owner's key worked from curl, failed from the portal). Every outside call
builds its request here, which names the portal instead (no version of
anything that would help an attacker, no host, no personal data).
"""

from __future__ import annotations

import urllib.request

USER_AGENT = "OakCreekHOAPortal (association portal)"


def http_request(url, *args, **kwargs) -> urllib.request.Request:
    """``urllib.request.Request`` with the portal's User-Agent unless the
    caller set one."""
    headers = dict(kwargs.pop("headers", None) or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = USER_AGENT
    return urllib.request.Request(url, *args, headers=headers, **kwargs)  # noqa: S310  # nosec B310 - callers check the URL
