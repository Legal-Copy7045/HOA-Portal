"""Microsoft Clarity settings page (community/clarity.py)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from community import clarity, privacy_policy
from core import policy


@login_required
def clarity_settings(request):
    policy.require(request.user, clarity.PERMISSION)
    if request.method == "POST":
        try:
            changed = clarity.save(
                enabled=request.POST.get("enabled") == "on",
                project_id=request.POST.get("project_id", ""),
                actor=request.user,
                request=request,
                masking=request.POST.get("masking") or None,
            )
        except clarity.ClarityError as exc:
            messages.error(request, str(exc))
        else:
            if changed:
                messages.success(request, "Saved. The board has been told by email.")
            else:
                messages.info(request, "Nothing changed.")
        return redirect("clarity_settings")
    on, project_id = clarity.current()
    return render(
        request,
        "community/clarity.html",
        {
            "enabled": on,
            "project_id": project_id,
            "masking": clarity.masking(),
            "masking_choices": clarity.MASKING_CHOICES,
            "own_policy": privacy_policy.body() != privacy_policy.STANDARD,
        },
    )
