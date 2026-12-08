"""Color schemes (D182): a person's own choice, the community default and the
environment colors."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import appearance, env_appearance, palettes, policy


def _choices() -> dict:
    return {
        "palettes": palettes.PALETTES,
        "modes": palettes.MODES,
        "default_scheme": palettes.DEFAULT_SCHEME,
    }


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
def color_settings(request):
    """Settings -> Look and features: the color scheme new and unset logins see."""
    policy.require(request.user, appearance.COMMUNITY_PERMISSION)
    if request.method == "POST":
        try:
            changed = appearance.set_community_default(
                scheme=request.POST.get("color_scheme", ""), actor=request.user, request=request
            )
        except appearance.AppearanceError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved." if changed else "Nothing changed.")
        return redirect("color_settings")
    return render(
        request,
        "core/color_settings.html",
        {**_choices(), "current": appearance.community_default()},
    )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def environment_colors(request):
    """Server -> Environment colors: this site's bar color and label."""
    policy.require(request.user, env_appearance.PERMISSION)
    if request.method == "POST":
        try:
            changed = env_appearance.save(
                color=request.POST.get("color", ""),
                label=request.POST.get("label", ""),
                actor=request.user,
                request=request,
            )
        except env_appearance.EnvironmentColorError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved." if changed else "Nothing changed.")
        return redirect("environment_colors")
    view = env_appearance.settings_view()
    colors = [("none", "No bar", "", "")] if view["can_be_none"] else []
    colors += [(k, n, bg, fg) for k, (n, bg, fg) in palettes.BAR_COLORS.items()]
    return render(
        request,
        "core/environment_colors.html",
        {"view": view, "colors": colors, "bar": env_appearance.bar()},
    )


@require_GET
def environment_favicon(request):
    """The tab icon tinted with this environment's color (public, like the
    other icons: it shows a color only)."""
    from community import branding
    from core.site_name import short_name

    b = env_appearance.bar()
    if b is None:
        raise Http404
    svg = env_appearance.favicon_svg(
        default_logo=branding.logo("lockup").is_default, initial=short_name()
    )
    response = HttpResponse(svg, content_type="image/svg+xml")
    response["Cache-Control"] = "public, max-age=300"
    return response
