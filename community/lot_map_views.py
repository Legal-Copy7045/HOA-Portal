from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from community import lot_map
from community.models import LotMapSettings
from core import features, policy


@login_required
def lot_map_settings(request):
    """The lot map's street names (a board member), and which home each drawn
    lot shows."""
    policy.require(request.user, "lot_map.manage")
    if request.method == "POST":
        try:
            lot_map.save_street_names(
                {k: request.POST.get(f"street__{k}", "") for k in lot_map.STREET_KEYS},
                actor=request.user,
                request=request,
            )
        except lot_map.LotMapError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Street names saved.")
        return redirect("lot_map_settings")
    names = lot_map.street_names()
    return render(
        request,
        "community/lot_map_settings.html",
        {
            "streets": [
                {"key": k, "name": names[k], "hint": lot_map.STREET_HINTS[k]}
                for k in lot_map.STREET_KEYS
            ],
            "max_name": lot_map.MAX_NAME,
            "placement": lot_map.placement(),
            "drawn": len(lot_map.layout()["lots"]),
            "history": LotMapSettings.objects.select_related("saved_by")[:8],
            "problem": lot_map.placement_problem(),
            # The preview only while the directory itself is on (0.92.0 review).
            "map": lot_map.map_for(request.user)
            if policy.can(request.user, "directory.view") and features.enabled("directory")
            else None,
        },
    )
