"""The Homeowner Mode / Board Mode switch (D116). Presentation only: it stores
which menu and dashboard part to draw in the session and sends the person to
the equivalent page. It never grants or removes a permission."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect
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
    navigation.store_mode(request, mode)
    target = navigation.switch_target(request, mode, request.POST.get("next", ""))
    return redirect(target)
