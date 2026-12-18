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
