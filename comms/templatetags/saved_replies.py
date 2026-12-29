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


@register.simple_tag(takes_context=True)
def draft_reply(context, kind, obj, acc, saved_reply):
    """The reader's own unsent message on this thread (D-DRAFTS): ``draft``, and whether
    it fills the box. Not while a saved reply does, and never an internal note where its
    writer can't post one any more: sent from there it would be public. Without a box
    (a closed topic) it is still shown, to copy or delete. Never in a preview as an owner."""
    from comms import drafts
    from core import preview

    user = context.get("user")
    if user is None or not getattr(user, "is_authenticated", False):
        return {}
    if preview.current_for(user) is not None:
        return {}
    draft = drafts.mine(user, drafts.REPLY, f"{kind}-{obj.pk}").first()
    if draft is None:
        return {}
    note_only = bool(draft.data.get("internal")) and not acc.post_internal
    return {"draft": draft, "note_only": note_only, "fills": not note_only and not saved_reply}


@register.simple_tag(takes_context=True)
def draft_ref(context, draft):
    """The form's hidden ``draft``: the one filled in now, or, on a page that came back from
    a refused send, the one the words in it came from."""
    from comms import drafts

    request = getattr(context, "request", None) or context.get("request")
    if request is not None and request.method == "POST":
        return request.POST.get("draft", "")
    return drafts.ref(draft)


@register.simple_tag
def saved_ref(draft):
    """A Delete form's hidden ``draft``: this one as the page shows it, so words saved into it
    since aren't deleted unseen (#789)."""
    from comms import drafts

    return drafts.ref(draft)
