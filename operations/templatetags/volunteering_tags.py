"""{% volunteer_notice %} (D-VOLUNTEER): one wording on every volunteer page."""

import datetime

from django import template
from django.template.loader import render_to_string
from django.utils import timezone

register = template.Library()


@register.simple_tag
def volunteer_notice():
    from community.vendor_reviews import association_name

    return render_to_string(
        "partials/volunteer_notice.html", {"association_name": association_name()}
    )


@register.filter
def deadline(value) -> str:
    """A deadline in words (#722). Most fall at midnight, and "Wed Dec 30,
    12:00 AM" reads as the end of Wednesday: "the end of Tue Dec 29"."""
    if not value:
        return ""
    at = timezone.localtime(value)
    if (at.hour, at.minute) == (0, 0):
        day = at.date() - datetime.timedelta(days=1)
        return f"the end of {day:%a %b} {day.day}"
    return f"{at:%a %b} {at.day}, {at:%-I:%M %p}"
