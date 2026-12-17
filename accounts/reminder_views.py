"""Turn a reminder off or back on for the signed-in login (0.60.0;
``accounts.reminders``). No id in the URL: only the signed-in login's own
reminders change. Board members and staff get 403 for turning one off."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts import reminders


def _back(request) -> str:
    target = request.POST.get("next", "")
    # The same check as the mode switch (EXP-006): "/\\host" is another site.
    if not target.startswith("/") or not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return reverse("mfa_index")
    return target


@login_required
@require_POST
def reminder_dismiss(request, key):
    if key not in reminders.KEYS:
        raise Http404
    if not reminders.may_dismiss(request.user):
        raise PermissionDenied
    reminders.dismiss(request.user, key, request=request)
    if key == reminders.PAPER_FEE:
        messages.success(
            request, "Hidden. My profile still shows the paper fee until you choose email."
        )
    elif key in reminders.LAPSE:
        days = reminders.LAPSE[key].days
        messages.success(request, f"Hidden for {days} days. My items keeps a reminder.")
    else:
        messages.success(
            request, "We won't remind you again. You can turn it back on in Sign-in and security."
        )
    return redirect(_back(request))


@login_required
@require_POST
def reminder_restore(request, key):
    if key not in reminders.KEYS:
        raise Http404
    reminders.restore(request.user, key, request=request)
    messages.success(request, "The reminder is back on.")
    return redirect(_back(request))
