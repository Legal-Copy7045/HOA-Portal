"""{% vendor_review_notice %} and {% vendor_review_guidelines %} (D140): the one
disclaimer and the one list of guidelines, so they read the same everywhere."""

from django import template
from django.template.loader import render_to_string

register = template.Library()


@register.simple_tag
def vendor_review_notice():
    from community import vendor_reviews

    return render_to_string(
        "partials/vendor_review_notice.html",
        {"association_name": vendor_reviews.association_name()},
    )


@register.simple_tag
def vendor_review_guidelines():
    from community import vendor_reviews

    return render_to_string(
        "partials/vendor_review_guidelines.html", {"guidelines": vendor_reviews.GUIDELINES}
    )


@register.filter
def stars(value) -> str:
    """4 -> "4 of 5"; a float average -> "4.3 of 5" (words, not pictures)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    text = f"{number:.1f}".removesuffix(".0")
    return f"{text} of 5"
