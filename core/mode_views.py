"""The Homeowner Mode / Board Mode switch (D116). Presentation only: it stores
which menu and dashboard part to draw in the session and sends the person to
the equivalent page. It never grants or removes a permission."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from core import navigation, policy


@login_required
@require_POST
def set_mode(request):
    groups = policy.roles_for(request.user).groups
    if not navigation.has_toggle(groups):
        raise Http404  # owners and committee members have no such switch
    mode = request.POST.get("mode", "")
    if mode not in (navigation.HOME_MODE, navigation.BOARD_MODE):
        raise Http404
    navigation.note_mode_flip(request, mode, request.POST.get("drawn", ""))
    navigation.store_mode(request, mode)
    target = navigation.switch_target(
        request, mode, request.POST.get("next", ""), request.POST.get("page_side", "")
    )
    return redirect(target)


@login_required
@require_POST
def dismiss_notice(request):
    """Hide the "items waiting on the other side" notice for this session."""
    groups = policy.roles_for(request.user).groups
    if not navigation.has_toggle(groups):
        raise Http404
    side = request.POST.get("side", "")
    if side not in (navigation.HOME_MODE, navigation.BOARD_MODE):
        raise Http404
    navigation.dismiss_cross_side_notice(request, side)
    target = request.POST.get("next", "")
    # The same check as switch_target (EXP-006): "/\\host" is another site.
    if not target.startswith("/") or not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        target = "/"
    return redirect(target)


@login_required
@require_POST
def explain_terms(request):
    """ "Explain finance words" on or off for the signed-in login (D-TERMS),
    then back to the page it was turned on or off from."""
    from accounts.services import set_explain_finance_terms

    value = request.POST.get("on", "")
    if value not in ("0", "1"):
        raise Http404
    set_explain_finance_terms(request.user, value == "1")
    target = request.POST.get("next", "")
    if not target.startswith("/") or not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        target = "/"
    return redirect(target)
