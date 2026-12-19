"""About the weather (D-WEATHER-WIDGET, owner 2026-12-19: "Can we put a ? For help, and then
credit on a help page?"): where the dashboard's weather comes from, how often it is read, how to
change units, and the Open-Meteo credit and licence. The same page for everyone signed in."""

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
            "every": weather_now.every_minutes(),
            "dashboard_on": weather_now.dashboard_on(),
            "located": weather.location() is not None,
            "helper_remark": features.enabled("help_assistant", request) and acorn_weather.on(),
            "temp_unit": dict(weather_now.TEMP_UNITS).get(user.temp_unit, "°F"),
            "wind_unit": dict(weather_now.WIND_UNITS).get(user.wind_unit, "mph"),
            "credit_url": weather.CREDIT_URL,
            "licence_url": "https://creativecommons.org/licenses/by/4.0/",
        },
    )
