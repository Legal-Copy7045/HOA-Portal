"""{% volunteer_notice %} (D-VOLUNTEER): one wording on every volunteer page."""

from django import template
from django.template.loader import render_to_string

register = template.Library()


@register.simple_tag
def volunteer_notice():
    from community.vendor_reviews import association_name

    return render_to_string(
        "partials/volunteer_notice.html", {"association_name": association_name()}
    )
