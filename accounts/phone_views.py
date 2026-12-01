"""Pages for phone sign-in codes (D-PHONE).

* ``mfa_phone_authenticate``: the sign-in step (after the password), for a
  login with phone codes and no passkey or app. Reachable only while that
  sign-in is under way (allauth's stage controller), like allauth's own
  ``mfa_authenticate``; it shows no number and nothing about the account.
* ``mfa_phone_setup`` / ``mfa_phone_confirm`` / ``mfa_phone_remove``: the
  signed-in person's own phone codes (no id in any URL).
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from accounts import phone_signin
from accounts.phone_signin import PhoneSignInError
from accounts.phone_stage import STAGE_KEY
from accounts.twilio_verify import CALL, SMS


@never_cache
@sensitive_post_parameters("code")
def phone_authenticate(request):
    from allauth.account.internal.flows.login import record_authentication
    from allauth.account.stages import LoginStageController

    stage = LoginStageController.enter(request, STAGE_KEY)
    if stage is None:
        return redirect("account_login")
    user = stage.login.user
    error = ""
    sent = bool(stage.state.get("channel"))
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "send":
                channel = CALL if request.POST.get("channel") == CALL else SMS
                phone_signin.send_signin_code(user, channel, request=request)
                stage.state["channel"] = channel
                from allauth.account.internal.stagekit import stash_login

                stash_login(request, stage.login)
                sent = True
                messages.info(
                    request,
                    "We're calling you with a code."
                    if channel == CALL
                    else "We've sent you a text with a code.",
                )
            elif action == "verify":
                code = request.POST.get("code", "")
                if phone_signin.check_signin_code(user, code, request=request):
                    record_authentication(
                        request,
                        user,
                        method="phone",
                        channel=stage.state.get("channel") or SMS,
                    )
                    return stage.exit()
                error = phone_signin.WORDS["wrong_code"]
        except PhoneSignInError as exc:
            error = str(exc)
    return render(
        request,
        "accounts/phone_authenticate.html",
        {"sent": sent, "error": error, "channel": stage.state.get("channel") or ""},
    )


def _back_url(request) -> str:
    from accounts import enrollment
    from accounts.auth import has_strong_authenticator

    if enrollment.allowed(request) and not has_strong_authenticator(request.user):
        return "account_setup_done"
    return "mfa_index"


@login_required
@never_cache
def phone_setup(request):
    from core.scoping import system_access

    with system_access("phone sign-in page"):
        refusal = phone_signin.enrol_refusal(request.user)
        row = phone_signin.method_of(request.user)
    if refusal in ("off", "not_eligible"):
        raise Http404
    error = ""
    if request.method == "POST" and not refusal:
        channel = CALL if request.POST.get("channel") == CALL else SMS
        try:
            phone_signin.start_enrolment(
                request.user, request.POST.get("number", ""), channel, request=request
            )
            messages.info(
                request,
                "We're calling you with a code." if channel == CALL else "We've sent you a text.",
            )
            return redirect("mfa_phone_confirm")
        except PhoneSignInError as exc:
            error = str(exc)
    return render(
        request,
        "accounts/phone_setup.html",
        {
            "refusal": phone_signin.WORDS.get(refusal, "") if refusal else "",
            "error": error,
            "row": row,
            "waiting": bool(row and row.usable_from > timezone.now()),
        },
    )


@login_required
@never_cache
@sensitive_post_parameters("code")
def phone_confirm(request):
    refusal = phone_signin.enrol_refusal(request.user)
    if refusal in ("off", "not_eligible"):
        raise Http404
    if not phone_signin.pending_number(request):
        messages.info(request, phone_signin.WORDS["pending_missing"])
        return redirect("mfa_phone_setup")
    error = ""
    if request.method == "POST":
        try:
            row = phone_signin.confirm_enrolment(
                request.user, request.POST.get("code", ""), request=request
            )
        except PhoneSignInError as exc:
            error = str(exc)
        else:
            if row.usable_from > timezone.now():
                messages.success(
                    request,
                    "Your number is saved. For your safety it can be used to sign in from "
                    "tomorrow at this time; until then, sign in the way you do now.",
                )
            else:
                messages.success(request, "Done: next time, we'll send a code to this phone.")
            return redirect(_back_url(request))
    return render(request, "accounts/phone_confirm.html", {"error": error})


@login_required
@require_POST
def phone_remove(request):
    try:
        phone_signin.remove(request.user, request=request)
    except PhoneSignInError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Codes by phone are turned off for your sign-in.")
    return redirect("mfa_index")
