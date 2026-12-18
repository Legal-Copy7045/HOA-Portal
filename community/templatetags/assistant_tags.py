"""The help assistant's floating button (D-ASSISTANT): on every signed-in page
while the feature is on, the person may ask and the AI can be used now."""

from django import template

register = template.Library()


@register.inclusion_tag("community/assistant/button.html", takes_context=True)
def assistant_button(context):
    request = context.get("request")
    user = getattr(request, "user", None)
    state = ""
    if user is not None and user.is_authenticated:
        from community import assistant
        from core import features

        match = getattr(request, "resolver_match", None)
        on_page = match is not None and match.url_name == "assistant"
        if features.enabled(assistant.FEATURE, request) and not on_page:
            state = assistant.state(user, request)
    return {"assistant_state": state, "request": request}


@register.simple_tag(takes_context=True)
def acorn_line(context, kind):
    """{% acorn_line "busy" %}: one of Acorn's lines (community.acorn_lines, D-ACORN); on a
    fun day his "busy" line is the day's own (community.acorn_looks, D-ACORN-LOOKS)."""
    from community import acorn_lines, acorn_looks

    if kind == "busy":
        seasonal = acorn_looks.busy_line(context.get("request"))
        if seasonal:
            return seasonal
    return acorn_lines.line(kind)


@register.simple_tag(takes_context=True)
def acorn_look_art(context):
    """{% acorn_look_art as art %}: today's look (D-ACORN-LOOKS): ``art.key`` and ``art.body``,
    the inside of the drawing, empty for his everyday look (drawn in acorn.html)."""
    from django.utils.safestring import mark_safe

    from community import acorn_art, acorn_looks

    look = acorn_looks.today(context.get("request")).look
    return {"key": look, "body": mark_safe(acorn_art.ART.get(look, ""))}  # noqa: S308 - fixed drawings


@register.simple_tag(takes_context=True)
def acorn_greeting(context):
    """{% acorn_greeting as hello %}: ``hello.greeting`` and ``hello.subtitle`` for the panel."""
    from community import acorn_looks

    return acorn_looks.today(context.get("request"))
