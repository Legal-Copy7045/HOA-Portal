"""The Dashboard's "Join live meeting" (owner 2026-12-13): the live
meetings the signed-in person may join now, for the self-contained
``partials/dash_live_meeting.html`` at the top of the Dashboard."""

from __future__ import annotations

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def live_meetings_now(context) -> list[dict]:
    from governance import live_meeting

    request = context.get("request")
    user = getattr(request, "user", None) if request is not None else context.get("user")
    return live_meeting.joinable_now(user)


@register.simple_tag(takes_context=True)
def motion_ai_on(context) -> bool:
    """The "Word it as a motion" button shows (owner 2026-12-20): for who writes motions,
    while the AI can be used. Presentation only: the request checks again."""
    from core import policy
    from governance import motion_words

    request = context.get("request")
    user = getattr(request, "user", None) if request is not None else context.get("user")
    return bool(user and policy.can(user, "agenda.send") and motion_words.available())
