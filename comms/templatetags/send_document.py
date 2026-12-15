"""{% send_document kind key %}: "Send by email" and "Send by paper mail" next to an
owner-addressed PDF's download (owner 2026-12-04, 0.71.0;
comms/document_send.py). Shows nothing to someone who may not send it (the
page's own permission, recusal, own matter) or when the document is out of
their scope."""

from django import template
from django.http import Http404

register = template.Library()


@register.inclusion_tag("comms/partials/send_document.html", takes_context=True)
def send_document(context, kind, key, part="", compact=False):
    """``part``: the document within the object ("first" for a collection
    case's first notice); ``compact``: leave out the chosen-way line (shown
    once on a page that offers several documents to the same people)."""
    from comms import document_send

    request = context.get("request")
    key = f"{key}-{part}" if part else str(key)
    out = {
        "offer": None,
        "csrf_token": context.get("csrf_token"),
        "kind": kind,
        "key": key,
        "compact": compact,
    }
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return out
    try:
        doc = document_send.load(kind, str(key), user)
    except Http404:
        return out
    out["offer"] = document_send.offer(user, doc)
    return out
