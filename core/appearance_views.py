"""Color schemes (D182): a person's own choice, this site's default, and the
scheme-colored tab icon."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import appearance, env_appearance, palettes, policy


@login_required
@require_POST
def appearance_save(request):
    """My profile -> Appearance: this login's mode and color scheme."""
    mode = request.POST.get("theme_mode", "")
    scheme = request.POST.get("color_scheme", "")
    if scheme == "default":
        scheme = ""
    try:
        appearance.set_personal(request.user, mode=mode, scheme=scheme)
    except appearance.AppearanceError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Your appearance is saved.")
    return redirect(reverse("my_profile") + "#appearance")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def site_scheme(request):
    """System status -> Site color scheme: what this site shows until a
    person picks their own."""
    policy.require(request.user, env_appearance.PERMISSION)
    if request.method == "POST":
        try:
            changed = env_appearance.save(
                scheme=request.POST.get("color_scheme", ""), actor=request.user, request=request
            )
        except env_appearance.SiteSchemeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved." if changed else "Nothing changed.")
        return redirect("site_scheme")
    return render(
        request,
        "core/site_scheme.html",
        {"view": env_appearance.settings_view(), "palettes": palettes.PALETTES},
    )


@require_GET
def scheme_favicon(request):
    """The tab icon in the viewer's color scheme, with a tint dot on a test or
    development site. Public, like the other icons: it shows colors only."""
    scheme = request.GET.get("s", "")
    if scheme not in palettes.BY_KEY:
        raise Http404
    from core import scheme_icons

    response = HttpResponse(
        scheme_icons.favicon_svg(scheme, env_appearance.tint()), content_type="image/svg+xml"
    )
    response["Cache-Control"] = "public, max-age=300"
    return response


@login_required
@require_POST
def units_save(request):
    """My profile -> Units (D-WEATHER-WIDGET): this login's temperature and wind units, each
    chosen on its own. No id in the URL: only the signed-in login's own choice."""
    from accounts.services import set_units

    try:
        set_units(
            request.user, request.POST.get("temp_unit", ""), request.POST.get("wind_unit", "")
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Your units are saved.")
    return redirect(reverse("my_profile") + "#units")
