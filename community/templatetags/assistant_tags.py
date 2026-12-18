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

    if kind == "unavailable":
        return acorn_lines.unavailable()
    if kind == "busy":
        seasonal = acorn_looks.busy_line(context.get("request"))
        if seasonal:
            return seasonal
    return acorn_lines.line(kind)


@register.simple_tag(takes_context=True)
def acorn_look(context):
    """{% acorn_look as look %}: today's look (D-ACORN-LOOKS): "everyday", drawn in acorn.html,
    or one of the looks drawn in acorn_looks.html."""
    from community import acorn_looks

    return acorn_looks.today(context.get("request")).look


@register.simple_tag(takes_context=True)
def acorn_greeting(context):
    """{% acorn_greeting as hello %}: ``hello.greeting`` and ``hello.subtitle`` for the panel."""
    from community import acorn_looks

    return acorn_looks.today(context.get("request"))
