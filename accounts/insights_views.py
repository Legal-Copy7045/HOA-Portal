"""Sign-in insights and removing passwords on System administration
(D-SIGNIN-EASY, owner 2026-12-21), and the sign-in page's "passkey
canceled" count."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST

from accounts import password_purge, signin_insights
from audit.models import Outcome
from audit.services import record_event
from core import fresh_mfa, policy


@login_required
def signin_insights_page(request):
    policy.require(request.user, signin_insights.PERMISSION)
    try:
        days = int(request.GET.get("days") or 7)
    except ValueError:
        days = 7
    data = signin_insights.insights(days)
    if policy.can(request.user, password_purge.PERMISSION):
        data["passwords"] = password_purge.overview(request.user)
        data["codes_held"] = password_purge.codes_held()
    data["fresh_words"] = fresh_mfa.window_words(request)
    response = render(request, "accounts/signin_insights.html", data)
    patch_cache_control(response, private=True, no_store=True)
    return response


@login_required
@require_POST
def password_remove(request):
    """Remove one login's password (``who`` its id) or every password that
    can go (``who`` "all"). A fresh passkey or app check first; the POST is
    kept and finished after it."""
    policy.require(request.user, password_purge.PERMISSION)
    back = reverse("signin_insights") + "#passwords"
    if not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, back)
    who = request.POST.get("who", "")
    if who == "all":
        ids = None
    elif who.isdigit():
        ids = [int(who)]
    else:
        messages.error(request, "Choose whose password to remove.")
        return redirect(back)
    try:
        result = password_purge.remove(actor=request.user, request=request, user_ids=ids)
    except PermissionDenied as exc:
        messages.error(request, str(exc) or "That password can't be removed.")
        return redirect(back)
    if result.removed:
        messages.success(
            request,
            f"Removed {result.removed} password{'s' if result.removed != 1 else ''}. "
            "Each person was emailed how to sign in now.",
        )
    if result.skipped:
        names = sorted(n for n in set(result.skipped) if n != password_purge.HOMEOWNER)
        owners = result.skipped.count(password_purge.HOMEOWNER)
        if owners:
            names.append(f"{owners} homeowner{'s' if owners != 1 else ''}")
        messages.warning(
            request,
            f"Kept, because they have no other way in yet: {', '.join(names)}. "
            + (
                "While the message hold keeps emailed codes back, only a passkey counts, except "
                "for board members and sysadmins, who need a passkey, an app or text codes."
                if password_purge.codes_held()
                else "They need a passkey, or an authenticator app or text codes, first."
            ),
        )
    return redirect(back)


@require_POST
def passkey_canceled(request):
    """The sign-in page's script reports a passkey prompt that was canceled
    or timed out on the device (the server never sees it otherwise). Counted
    with the country only; a few an hour per client."""
    from allauth.core import ratelimit

    from accounts.signals import country

    if not ratelimit.consume(request, action="passkey_canceled", key="everyone"):
        return HttpResponse(status=429)
    record_event(
        "auth.passkey_canceled",
        request=request,
        outcome=Outcome.FAILURE,
        metadata=country(request),
    )
    return HttpResponse(status=204)
