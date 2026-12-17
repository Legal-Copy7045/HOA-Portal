"""Headers on the site's own static files (weekly scan 2026-12-17, D-SCAN-HEADERS).

WhiteNoise answers every file under /static/ with
``Access-Control-Allow-Origin: *`` by default. The portal never serves its
scripts, styles, fonts or pictures to another site, so that header is taken
off, and every file says it is for this site only
(``Cross-Origin-Resource-Policy: same-origin``). Pages get the same policy and
their embedder policy from ``core.middleware.RequestIDMiddleware``.
"""

from __future__ import annotations

CORP = "same-origin"


def add_headers(headers, path: str, url: str) -> None:
    """WHITENOISE_ADD_HEADERS_FUNCTION: no cross-site reading of static files."""
    del headers["Access-Control-Allow-Origin"]
    headers["Cross-Origin-Resource-Policy"] = CORP
