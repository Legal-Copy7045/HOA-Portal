"""Site use counting and the per-page Clarity CSP (owner 2026-12-05).

Listed after ``csp.middleware.CSPMiddleware`` so that its response step runs
first: a page whose template drew the Microsoft Clarity tag (the request flag
``community.clarity.LOADED_FLAG``) has the Content-Security-Policy widened
to Clarity's hosts; every other page keeps the site's own policy, nonces
and all, untouched."""

from __future__ import annotations

import logging

from analytics import recorder

logger = logging.getLogger(__name__)


class SiteUseMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = recorder.start()
        try:
            response = self.get_response(request)
        finally:
            form_errors = recorder.finish(token)
        _widen_csp_for_clarity(request, response)
        recorder.observe(request, response, form_errors)
        return response


def _widen_csp_for_clarity(request, response) -> None:
    from community import clarity

    if not getattr(request, clarity.LOADED_FLAG, False):
        return
    try:
        update = dict(getattr(response, "_csp_update", None) or {})
        for directive, hosts in clarity.CSP_UPDATE.items():
            current = list(update.get(directive) or [])
            update[directive] = current + [h for h in hosts if h not in current]
        response._csp_update = update
    except Exception as exc:  # the page keeps the strict policy
        logger.warning("clarity policy not widened", extra={"error_type": type(exc).__name__})
