"""Passkey pages that keep at least one strong authenticator (review SEC-004).

allauth's own passkey removal does not ask the MFA adapter, so an owner with
only a passkey could remove it and be locked out until two board members
reset their sign-in. These subclasses come before allauth's URLs.
"""

from functools import wraps

from allauth.mfa.adapter import get_adapter
from allauth.mfa.models import Authenticator
from allauth.mfa.totp import views as totp_views
from allauth.mfa.webauthn import views as webauthn_views
from allauth.mfa.webauthn.views import ListWebAuthnView, RemoveWebAuthnView
from django.contrib import messages
from django.shortcuts import redirect

from accounts.mfa_adapter import STRONG

LAST_ONE = (
    "This is your only passkey or authenticator app, so it cannot be removed. "
    "Add a new passkey (or an authenticator app) first, then remove this one."
)


class ListPasskeysView(ListWebAuthnView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        strong = Authenticator.objects.filter(user=self.request.user, type__in=STRONG).count()
        context["can_remove"] = strong > 1
        return context


class RemovePasskeyView(RemoveWebAuthnView):
    def _refuse_last(self):
        if get_adapter().can_delete_authenticator(self.get_object()):
            return None
        messages.error(self.request, LAST_ONE)
        return redirect("mfa_list_webauthn")

    def get(self, request, *args, **kwargs):
        return self._refuse_last() or super().get(request, *args, **kwargs)

    def form_valid(self, form):
        return self._refuse_last() or super().form_valid(form)


def _fresh_for_elevated(request):
    """Whole-codebase review 2026-12-18 M-1: a board, staff or sysadmin login
    that already has a working passkey or app must confirm it with that
    passkey or app (never only the password) before adding or removing one,
    so a session left open cannot plant its own passkey and keep the
    elevated powers it guards. Returns the prompt, or None to go on."""
    from accounts.new_methods import has_active, privileged
    from core import fresh_mfa

    user = request.user
    if not user.is_authenticated or not privileged(user) or not has_active(user):
        return None
    if fresh_mfa.is_fresh(request):
        return None
    return fresh_mfa.ask(request)


def _guarded(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        return _fresh_for_elevated(request) or view(request, *args, **kwargs)

    return wrapper


list_passkeys = ListPasskeysView.as_view()
remove_passkey = _guarded(RemovePasskeyView.as_view())
add_passkey = _guarded(webauthn_views.add_webauthn)
activate_app = _guarded(totp_views.activate_totp)
deactivate_app = _guarded(totp_views.deactivate_totp)
