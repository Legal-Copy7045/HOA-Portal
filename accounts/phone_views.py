"""Pages for phone sign-in codes (D164).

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
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts import phone_signin
from accounts.auth import has_second_factor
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
        {
            "sent": sent,
            "error": error,
            "channel": stage.state.get("channel") or "",
            "test_phone": _signin_test_phone(user),
        },
    )


def _signin_test_phone(user) -> bool:
    from core.scoping import system_access

    with system_access("phone sign-in"):
        row = phone_signin.method_of(user)
    number = row.usable_number() if row is not None else ""
    return bool(number) and phone_signin.goes_to_test_phone(user, number)


def _in_setup(request) -> bool:
    """The guided sign-in setup is under way and the phone is the person's
    chosen second check (no passkey or app)."""
    from accounts import enrollment
    from accounts.auth import has_strong_authenticator

    return enrollment.allowed(request) and not has_strong_authenticator(request.user)


def _ask_fresh(request, next_name: str):
    """EXP-003: a fresh check first (a new code to the current number, or the
    passkey or app); nothing is changed until then."""
    messages.info(request, phone_signin.WORDS["not_fresh"])
    return redirect(phone_signin.reconfirm_url(request, reverse(next_name)))


def _start_change(request, channel: str):
    """A new number to replace the current one: kept, then the first of two
    codes goes to the phone they sign in with now, so the next page has the
    box for it (owner 2026-12-22). A login with a passkey or app confirms
    with that instead. Raises PhoneSignInError for a number that can't be."""
    from allauth.account.internal.flows import reauthentication

    phone_signin.keep_change(request, request.POST.get("number", ""), channel)
    # An earlier form that asked for the re-check and was left never runs
    # in place of this change.
    request.session.pop(reauthentication.STATE_SESSION_KEY, None)
    if not phone_signin._has_strong(request.user) and not phone_signin.reconfirm_sent(request):
        try:
            phone_signin.send_reconfirm_code(request.user, channel, request=request)
        except PhoneSignInError as exc:
            messages.error(request, str(exc))
        else:
            phone_signin.note_reconfirm_sent(request, channel)
    return redirect(phone_signin.reconfirm_url(request, reverse("mfa_phone_setup")))


def _finish_change(request, next_url: str):
    """Confirmed: send the second code, to the new number, and show its box.
    The minute between two codes does not apply here (owner 2026-12-22) unless
    another code went out meanwhile. When it can't go, back to the number, still
    filled in, with the reason."""
    kept = phone_signin.kept_change(request)
    if next_url != reverse("mfa_phone_setup") or not kept:
        return None
    try:
        phone_signin.start_enrolment(
            request.user, kept["number"], kept.get("channel") or SMS, request=request
        )
    except PhoneSignInError as exc:
        words = (
            "Press Send me a code in a minute: there is a short wait between two codes."
            if exc.code == "cooldown"
            else str(exc)
        )
        messages.info(request, f"Thanks, that's confirmed. Your new number is filled in. {words}")
        return None
    return redirect("mfa_phone_confirm")


def _safe_next(request, value: str) -> str:
    from django.utils.http import url_has_allowed_host_and_scheme

    if value and url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return value
    return reverse("mfa_index")


def _resume(request):
    """A form that asked for the re-check (allauth kept its POST): carry it
    out now, as allauth does after its own re-check pages."""
    from allauth.account.internal.flows import reauthentication

    if not request.session.get(reauthentication.STATE_SESSION_KEY):
        return None
    return reauthentication.resume_request(request)


@login_required
@never_cache
@sensitive_post_parameters("code")
def phone_reconfirm(request):
    """EXP-003: confirm it's you with a new code to the CURRENT sign-in number
    before the sign-in phone or an email changes. Shows only its last four digits."""
    from accounts import recovery
    from core.scoping import system_access

    user = request.user
    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next") or "")
    if phone_signin._has_strong(user):
        return redirect(phone_signin.reconfirm_url(request, next_url))
    with system_access("phone sign-in page"):
        row = phone_signin.method_of(user)
    if row is None or not row.usable_number():
        return redirect(next_url)
    error = ""
    channel = phone_signin.reconfirm_sent(request)
    sent = bool(channel)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "send":
                channel = CALL if request.POST.get("channel") == CALL else SMS
                phone_signin.send_reconfirm_code(user, channel, request=request)
                phone_signin.note_reconfirm_sent(request, channel)
                sent = True
            elif request.POST.get("action") == "verify":
                if phone_signin.check_reconfirm_code(
                    user, request.POST.get("code", ""), request=request
                ):
                    request.session.pop(phone_signin.RECONFIRM_SENT_KEY, None)
                    return (
                        _resume(request) or _finish_change(request, next_url) or redirect(next_url)
                    )
                error = phone_signin.WORDS["wrong_code"]
        except PhoneSignInError as exc:
            error = str(exc)
    return render(
        request,
        "accounts/phone_reconfirm.html",
        {
            "sent": sent,
            "error": error,
            "channel": channel,
            "next": next_url,
            "ends": row.usable_number()[-4:],
            "recovery_wait": recovery.wait_hours(),
            # Board and staff logins are refused there: never sign them out to it.
            "can_recover": recovery.eligible(user),
            "changing": next_url == reverse("mfa_phone_setup"),
            "test_phone": phone_signin.goes_to_test_phone(user, row.usable_number()),
        },
    )


@login_required
@never_cache
def phone_setup(request):
    from core import phones
    from core.scoping import system_access

    with system_access("phone sign-in page"):
        refusal = phone_signin.enrol_refusal(request.user)
        row = phone_signin.method_of(request.user)
    if refusal in ("off", "not_eligible"):
        raise Http404
    # Owner 2026-12-02: a FIRST sign-in phone needs no fresh check (the code
    # sent to it, the 24-hour wait when the login could already sign in and
    # the notices protect it); changing an existing number still asks.
    error = ""
    # Also after the second code went out ("No code? Try again").
    kept = phone_signin.kept_change(request) or phone_signin.pending(request)
    channel = request.POST.get("channel") or kept.get("channel")
    channel = CALL if channel == CALL else SMS
    if request.method == "POST" and not refusal:
        try:
            if row is not None and not phone_signin.fresh(request):
                return _start_change(request, channel)
            phone_signin.start_enrolment(
                request.user, request.POST.get("number", ""), channel, request=request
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
            # Owner 2026-12-02: start from the number on the person's own record.
            "suggested": request.POST.get("number", "")
            or (phones.display(kept["number"]) if kept else "")
            or _own_phone(request.user),
            "from_record": not (request.POST.get("number") or kept),
            "channel": channel,
            "strong": phone_signin._has_strong(request.user),
            "ends": row.usable_number()[-4:] if row is not None else "",
            "confirmed": row is not None and phone_signin.fresh(request),
        },
    )


def _own_phone(user) -> str:
    from community import services as community
    from core import phones

    number = community.own_first_phone(user)
    return phones.display(number) if number else ""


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
    if (
        request.method == "POST"
        and phone_signin.method_of(request.user) is not None
        and not phone_signin.fresh(request)
    ):
        return _ask_fresh(request, "mfa_phone_confirm")
    error = ""
    if request.method == "POST":
        try:
            row = phone_signin.confirm_enrolment(
                request.user, request.POST.get("code", ""), request=request
            )
        except PhoneSignInError as exc:
            error = str(exc)
        else:
            if (
                _in_setup(request)
                and row.usable_from <= timezone.now()
                and has_second_factor(request.user)  # review 0.84.0 L9, as account_setup_done
            ):
                # Step 2 of the guided setup done with a phone: there are no
                # recovery codes for phone codes, so the setup ends here (it
                # used to redirect to the POST-only "I've saved them" URL: 405).
                from accounts.views import finish_setup

                first = "your password" if request.user.has_usable_password() else "an emailed code"
                return finish_setup(
                    request,
                    f"Your sign-in is ready. Next time, sign in with {first} and a code "
                    "we send to this phone.",
                )
            if row.usable_from > timezone.now():
                messages.success(
                    request,
                    "Your number is saved. For your safety it can be used to sign in from "
                    "tomorrow at this time; until then, sign in the way you do now.",
                )
            else:
                messages.success(request, "Done: next time, we'll send a code to this phone.")
            return redirect("mfa_index")
    number = phone_signin.pending_number(request)
    return render(
        request,
        "accounts/phone_confirm.html",
        {
            "error": error,
            "ends": number[-4:],
            "test_phone": bool(number) and phone_signin.goes_to_test_phone(request.user, number),
        },
    )


@login_required
@require_POST
def phone_remove(request):
    if not phone_signin.fresh(request):
        return _ask_fresh(request, "mfa_index")
    try:
        phone_signin.remove(request.user, request=request)
    except PhoneSignInError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Codes by phone are turned off for your sign-in.")
    return redirect("mfa_index")


@login_required
@never_cache
@sensitive_post_parameters("code")
def signin_email(request):
    """D-SIGNIN-EMAIL: the person changes the address they sign in with: a
    fresh check first, then a code emailed to the new address."""
    from accounts import signin_email as change

    if not phone_signin.fresh(request):
        return _ask_fresh(request, "signin_email")
    error, typed = "", ""
    if request.method == "POST":
        step = request.POST.get("step", "")
        try:
            if step == "email":
                typed = request.POST.get("email", "")[:254]
                change.send_code(request, typed)
                return redirect("signin_email")
            if step == "code":
                new = change.confirm(request, request.POST.get("code", ""))
                messages.success(
                    request,
                    f"Saved. You sign in with {new} from now on. Your earlier address gets a "
                    "note about it.",
                )
                return redirect(f"{reverse('my_profile')}#contact")
            if step == "again":
                change.forget(request)
                return redirect("signin_email")
        except change.FreshNeeded:
            return _ask_fresh(request, "signin_email")
        except change.SigninEmailError as exc:
            error = str(exc)
    return render(
        request,
        "accounts/signin_email.html",
        {
            "error": error,
            "waiting_for": change.waiting_for(request),
            "typed": typed,
            "minutes": change.MINUTES,
        },
    )


# --- New passkeys and apps from a phone-code session (BUG-001, BUG-002) -------------------


@login_required
@never_cache
def new_method(request):
    """The person's own passkeys and apps still in their 24-hour wait, with
    Cancel. Reachable from a phone-code session (no id in the URL)."""
    from accounts import new_methods

    if request.method == "POST":
        try:
            new_methods.cancel(request.user, int(request.POST.get("hold") or 0), request=request)
        except (new_methods.NewMethodError, ValueError) as exc:
            messages.error(request, str(exc) or "Nothing to cancel.")
        else:
            messages.success(
                request,
                "Canceled: it was removed and can never be used. If you didn't add it, "
                "contact the board.",
            )
        return redirect("mfa_new_method")
    rows = new_methods.pending_for(request.user)
    wait = new_methods.wait_for(request.user)
    return render(
        request,
        "accounts/new_method.html",
        {"rows": rows, "wait": new_methods.hours_words(wait) if wait else ""},
    )


@never_cache
@require_http_methods(["GET", "POST"])
def new_method_not_me(request, token):
    """ "This wasn't me" from the email about a new passkey or app (D-SIMPLER): a
    sign-in help step that needs no sign-in, since the person may be locked out.
    GET shows what will happen; only the POST removes it (mail scanners open
    links)."""
    from accounts import new_methods
    from accounts.views import _limited

    page = "accounts/new_method_not_me.html"
    if request.method == "POST":
        if _limited("code_ip", request):
            return render(request, page, {"limited": True}, status=429)
        if new_methods.remove_not_me(token, request=request):
            return render(request, page, {"done": True})
        return render(request, page, {"invalid": True}, status=404)
    row = new_methods.for_not_me(token)
    if row is None:
        return render(request, page, {"invalid": True}, status=404)
    return render(request, page, {"kind": row.kind})


@login_required
@never_cache
def new_method_confirmations(request):
    """Board: passkeys and apps of people with a role, added from a
    phone-code session, waiting for a second board member to confirm them."""
    from accounts import new_methods
    from core import fresh_mfa, policy
    from core.people import display_name

    policy.require(request.user, "new_method.confirm")
    if request.method == "POST":
        if not fresh_mfa.is_fresh(request):
            messages.info(
                request,
                "Confirm it's you with your passkey or authenticator app to finish: what you "
                "chose is kept for a few minutes.",
            )
            return fresh_mfa.resume_prompt(request, reverse("new_method_confirmations"))
        try:
            new_methods.confirm(request.user, int(request.POST.get("hold") or 0), request=request)
        except (new_methods.NewMethodError, ValueError) as exc:
            messages.error(request, str(exc) or "Nothing to confirm.")
        else:
            messages.success(request, "Confirmed. Their role works once they sign in with it.")
        return redirect("new_method_confirmations")
    return render(
        request,
        "accounts/board/new_method_confirmations.html",
        {
            "rows": [
                {"hold": row, "name": display_name(row.user)}
                for row in new_methods.to_confirm(request.user)
            ],
            "now": timezone.now(),
        },
    )
