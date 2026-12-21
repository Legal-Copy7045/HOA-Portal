"""About the weather (D-WEATHER-WIDGET, owner 2026-12-19: "Can we put a ? For help, and then
credit on a help page?"): where the dashboard's weather comes from (Pirate Weather, with its
credit), how often it is read and how to change units. The same page for everyone signed in."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_GET


@login_required
@require_GET
def weather_help(request):
    from community import acorn_weather, weather_now
    from core import features, weather

    user = request.user
    return render(
        request,
        "community/weather_help.html",
        {
            "every": weather_now.effective_minutes(),
            "dashboard_on": weather_now.dashboard_on(),
            "located": weather.location() is not None,
            "helper_remark": features.enabled("help_assistant", request) and acorn_weather.on(),
            "temp_unit": dict(weather_now.TEMP_UNITS).get(user.temp_unit, "°F"),
            "wind_unit": dict(weather_now.WIND_UNITS).get(user.wind_unit, "mph"),
        },
    )


@login_required
@require_GET
def weather_page(request):
    """The weather page (D-WEATHER-PAGE): the forecast from the worker's last read, in the
    person's own units. Off with the dashboard card (``weather.dashboard``): a 404 then."""
    from django.http import Http404

    from community import weather_now
    from community import weather_page as wp

    if not weather_now.dashboard_on():
        raise Http404
    context = wp.page(request.user)
    context["every"] = weather_now.effective_minutes()
    return render(request, "community/weather_page.html", context)


@login_required
@require_GET
def weather_radar(request):
    """The weather page's radar loop (D-WEATHER-RADAR): the National Weather Service's local
    radar GIF as the worker last read it, served from the portal so a visitor's browser never
    contacts the weather service. 404 when the weather page is off or there is no recent loop."""
    from django.http import Http404, HttpResponse

    from community import weather_now
    from community import weather_radar as radar

    if not weather_now.dashboard_on():
        raise Http404
    kept = radar.current()
    if kept is None:
        raise Http404
    response = HttpResponse(kept["gif"], content_type="image/gif")
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    return response
