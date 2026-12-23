"""Finish saving a change after the fresh passkey or app check
(``core.fresh_resume``; owner 2026-12-02)."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

from core import demo_mode, fresh_resume


@never_cache
@login_required
def resume(request, rid):
    """The change kept while the person confirmed: posted again to its own
    address with a new CSRF token (the view there authorizes it as always),
    once, by this login in this session, after a check passed since."""
    if demo_mode.switched(request):
        raise PermissionDenied(demo_mode.SWITCHED_MESSAGE)
    record, why = fresh_resume.find(request, rid)
    if record is None:
        if why == "expired":
            stale = request.session.get(fresh_resume.SESSION_KEY)
            fresh_resume.discard(request)
            return fresh_resume.back_to_page(request, stale, fresh_resume.GONE)
        return fresh_resume.back_to_page(request, None, fresh_resume.GONE)
    if not fresh_resume.checked_since(request, record):
        # Not confirmed since the change was made: ask (the change stays kept).
        from core import fresh_mfa

        return redirect(fresh_mfa.prompt_url(request, request.path))
    fresh_resume.discard(request)  # used once
    if not fresh_resume.allowed_path(request, record["path"]):
        return fresh_resume.back_to_page(request, None, fresh_resume.GONE)
    if record["stripped"]:
        fresh_resume.keep_prefill(request, record)
        return fresh_resume.back_to_page(request, record, fresh_resume.reenter_note(record))
    shown, more = fresh_resume.labels(record)
    return render(
        request,
        "core/fresh_resume.html",
        {
            "action": record["path"],
            "fields": fresh_resume.hidden_fields(record),
            "labels": shown,
            "more": more,
            "back": record["back"] if fresh_resume.allowed_path(request, record["back"]) else "",
        },
    )
