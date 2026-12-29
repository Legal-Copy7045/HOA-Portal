"""Failed work (D-FAILED-WORK): what the portal could not finish by itself."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from core import failed_work as work
from core import policy


@login_required
def failed_work(request):
    """The board and the sysadmins: run it again, or take it off the list."""
    policy.require(request.user, "failed_work.handle")
    if request.method == "POST":
        pk = request.POST.get("row", "")
        pk = int(pk) if pk.isascii() and pk.isdigit() and len(pk) < 16 else 0
        try:
            if request.POST.get("do") == "close":
                work.close(request.user, pk, request=request)
                messages.success(request, "Off the list. If it fails again, it comes back.")
            else:
                work.press(request.user, pk, request=request)
                messages.success(request, "It runs again now. Look here in a few minutes.")
        except work.CannotRun as exc:
            messages.error(request, str(exc))
        return redirect("failed_work")
    return render(
        request,
        "core/failed_work.html",
        {
            **work.shown(request.user),
            "technical": policy.can(request.user, "system.view_status"),
        },
    )
