"""Saved replies in a thread's message box (0.74.0, ``comms.inbox_speed``).

The thread partial is an inclusion template; its context keeps the page's
request, so the chosen reply (``?saved_reply=<id>``) is read here and the
thread view itself does not change."""

from __future__ import annotations

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def saved_reply_box(context, kind, obj):
    """``{"replies", "chosen", "body"}`` for staff who post on this thread
    with the Inbox on; ``{}`` for everyone else."""
    from comms import inbox_speed

    request = getattr(context, "request", None)
    user = context.get("user")
    if request is None or user is None or not getattr(user, "is_authenticated", False):
        return {}
    # The chosen reply fills only its own thread's box (review N2).
    chosen = request.GET.get("saved_reply")
    if request.GET.get("for") != f"{kind}-{obj.pk}":
        chosen = None
    return inbox_speed.saved_reply_box(kind, obj, user, chosen, request)
