"""Passkey pages that keep at least one strong authenticator (review SEC-004).

allauth's own passkey removal does not ask the MFA adapter, so an owner with
only a passkey could remove it and be locked out until two board members
reset their sign-in. These subclasses come before allauth's URLs.
"""

from functools import wraps

from allauth.mfa.adapter import get_adapter
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes import views as recovery_views
from allauth.mfa.totp import views as totp_views
from allauth.mfa.webauthn import views as webauthn_views
from allauth.mfa.webauthn.views import ListWebAuthnView, RemoveWebAuthnView
from django.contrib import messages
from django.shortcuts import redirect

from accounts.mfa_adapter import STRONG


def last_one(request) -> str:
    """Why the only method that works cannot be removed, with the wait the board set when a
    new one added from this session would have one (#503)."""
    from accounts import new_methods

    user = request.user
    wait = new_methods.wait_for(user) if new_methods.needs_hold(request, user) else None
    waits = f" (a new one works after {new_methods.hours_words(wait)})" if wait else ""
    return (
        f"This is the only passkey or authenticator app you can sign in with now{waits}, so it "
        "cannot be removed. Add a new passkey (or an authenticator app) first, then remove it."
    )


class ListPasskeysView(ListWebAuthnView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from accounts.new_methods import waiting_ids

        # Only methods that work now count (SIR-508): one in its 24-hour wait
        # is not a second way in yet.
        waiting = waiting_ids(self.request.user)
        strong = (
            Authenticator.objects.filter(user=self.request.user, type__in=STRONG)
            .exclude(pk__in=waiting)
            .count()
        )
        context["can_remove"] = strong > 1
        context["waiting_ids"] = waiting  # a waiting one may always be removed
        # The note explains a passkey listed without Remove (SIR-515).
        context["locked_passkey"] = not context["can_remove"] and any(
            a.pk not in waiting for a in context.get("authenticators") or ()
        )
        return context


class RemovePasskeyView(RemoveWebAuthnView):
    def _refuse_last(self):
        if get_adapter().can_delete_authenticator(self.get_object()):
            return None
        messages.error(self.request, last_one(self.request))
        return redirect("mfa_list_webauthn")

    def get(self, request, *args, **kwargs):
        return self._refuse_last() or super().get(request, *args, **kwargs)

    def form_valid(self, form):
        # The check and the removal under one lock on the login (CodeRabbit sweep
        # signin-security F008): two removals at once can't each see the other's
        # passkey and leave none.
        from django.db import transaction

        from accounts.models import User

        with transaction.atomic():
            User.objects.select_for_update().filter(pk=self.request.user.pk).first()
            return self._refuse_last() or super().form_valid(form)


class DeactivateAppView(totp_views.DeactivateTOTPView):
    def post(self, request, *args, **kwargs):
        # The same lock as removing a passkey: allauth's form checks that
        # another method is left, so check and removal happen under it.
        from django.db import transaction

        from accounts.models import User

        with transaction.atomic():
            User.objects.select_for_update().filter(pk=request.user.pk).first()
            if not Authenticator.objects.filter(pk=self.authenticator.pk).exists():
                return redirect("mfa_index")  # a second click: already off
            return super().post(request, *args, **kwargs)


UNCONFIRMED_ONLY = (
    "Your new passkey or authenticator app is waiting for a second board member to confirm "
    "it, so you can't add another sign-in method or make new recovery codes yet. You can "
    "still remove it."
)


def _fresh_for_elevated(request, *, adding: bool):
    """Whole-codebase review 2026-12-18 M-1: a board, staff or sysadmin login
    that already has a working passkey or app must confirm it with that
    passkey or app (never only the password) before adding or removing one,
    so a session left open cannot plant its own passkey and keep the
    elevated powers it guards. Aikido (PR 222): a method added from a
    phone-code session that no second board member has confirmed never
    counts for that check, so it cannot vouch for another method that would
    then skip the board's confirmation; with only such methods, adding is
    refused (removing stays possible). Returns the prompt, or None to go on."""
    from django.core.exceptions import PermissionDenied

    from accounts.new_methods import guard_excluded_ids, has_active, privileged, strong_rows
    from core import fresh_mfa

    user = request.user
    if not user.is_authenticated or not privileged(user) or not has_active(user):
        return None
    excluded = guard_excluded_ids(user)
    trusted = any(pk not in excluded for pk, *_rest in strong_rows(user))
    if not trusted:
        if adding:
            raise PermissionDenied(UNCONFIRMED_ONLY)
        return None if fresh_mfa.is_fresh(request) else fresh_mfa.ask(request)
    if fresh_mfa.is_fresh(request, exclude=excluded):
        return None
    return fresh_mfa.ask(request)


def _guarded(view, *, adding: bool):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        prompt = _fresh_for_elevated(request, adding=adding)
        if prompt is not None:
            return prompt
        if request.method != "POST" or not request.user.is_authenticated:
            return view(request, *args, **kwargs)
        # Adding and removing take turns on the login, the new method's hold included
        # (``new_methods.on_authenticator_added``; CodeRabbit sweep signin-security F011):
        # a method that was the reason for a hold can't be removed before it is read.
        from django.db import transaction

        from accounts.models import User

        with transaction.atomic():
            now = User.objects.select_for_update().filter(pk=request.user.pk).first()
            if now is None or now.session_generation != request.user.session_generation:
                # Signed out everywhere while this waited ("This wasn't me"): add nothing.
                return redirect("mfa_index")
            return view(request, *args, **kwargs)

    return wrapper


list_passkeys = ListPasskeysView.as_view()
remove_passkey = _guarded(RemovePasskeyView.as_view(), adding=False)
add_passkey = _guarded(webauthn_views.add_webauthn, adding=True)
activate_app = _guarded(totp_views.activate_totp, adding=True)
deactivate_app = _guarded(DeactivateAppView.as_view(), adding=False)
# Release 0.132.0 review SEC-001: a new set of recovery codes is a new way to sign in.
new_recovery_codes = _guarded(recovery_views.generate_recovery_codes, adding=True)
