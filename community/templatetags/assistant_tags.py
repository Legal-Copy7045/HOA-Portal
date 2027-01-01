"""The help assistant's floating button (D-ASSISTANT): on every signed-in page
while the feature is on, the person may ask and the AI can be used now."""

import re
import secrets

from django import template

register = template.Library()

# The AI-only follow-up form inside a rendered exchange (community/assistant/exchange.html).
AI_ONLY_FORM = re.compile(r"<form\b[^>]*\bdata-assistant-more\b.*?</form>", re.S)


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
    # The panel's inside comes with the page (owner 2026-12-18: "Ask Acorn takes a second to
    # load on cell"), so opening him needs no trip to the server.
    out = {"assistant_state": state, "request": request, "csrf_token": context.get("csrf_token")}
    out["user"] = user  # the panel offers "Ask the board" only to who can ask
    if state == "used_up":
        from community import assistant

        out["used_up_words"] = assistant.used_up_words(user)
    if state in ("ready", "used_up", "portal_only"):
        # The conversation so far follows them from page to page (D-ASSISTANT-CARRY): the
        # portal's own rendered fragments from their own session.
        from django.utils.safestring import mark_safe

        from community.assistant_views import carried

        fragments = carried(request)
        if state != "ready":
            # A fragment drawn while the AI was usable may carry its AI-only follow-up
            # ("See more from the governing documents"): not offered while the AI is down
            # or the person's own limit is used up (catch-up #325, stand-in SIR-518).
            fragments = [AI_ONLY_FORM.sub("", f) for f in fragments]
        out["carried"] = [mark_safe(f) for f in fragments]  # noqa: S308  # nosec B308 B703: fragments this portal rendered (autoescaped), kept server-side in the session
    if state == "ready":
        # Questions to tap for the page he was opened on (D-ACORN-PAGE-TIPS): only the page's
        # address name is used, never what's on it.
        from community import acorn_lines, acorn_looks

        match = getattr(request, "resolver_match", None)
        quiet = acorn_looks.today(request).occasion.quiet
        out["tips"] = acorn_lines.page_tips(match.url_name if match else None, quiet)
    return out


@register.simple_tag(takes_context=True)
def acorn_line(context, kind):
    """{% acorn_line "busy" %}: one of Acorn's lines (community.acorn_lines, D-ACORN); on a
    fun day his "busy" line is the day's own (community.acorn_looks, D-ACORN-LOOKS)."""
    from community import acorn_lines, acorn_looks, helpers

    request = context.get("request")
    v = helpers.visit(request)
    helper = v.helper
    if kind == "unavailable":
        return acorn_lines.unavailable(helper)
    if kind.startswith("source:"):
        return acorn_lines.source(kind.split(":", 1)[1])
    if kind in ("cant_see", "thinking"):
        return secrets.choice(acorn_lines.CANT_SEE if kind == "cant_see" else acorn_lines.THINKING)
    if kind.startswith("found:"):
        return acorn_lines.found(kind.split(":", 1)[1])
    if kind == "busy":
        seasonal = acorn_looks.busy_line(request)
        if seasonal:
            return seasonal
    quiet = kind in acorn_lines.PLAIN_CANT and acorn_looks.today(request).occasion.quiet
    return acorn_lines.line(kind, helper, request, v.other, plain=quiet)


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


@register.simple_tag(takes_context=True)
def acorn_welcome(context):
    """{% acorn_welcome as w %}: Acorn's first message (owner 2026-12-18): ``w.hello`` greets
    the signed-in person by first name (escaped; none for a login with no name), ``w.ask``
    and ``w.careful`` are picked at random (community.acorn_lines.welcome), plain on a day of
    remembrance. The name is only built into this page: it is never sent to the AI."""
    from django.utils.html import format_html

    from community import acorn_lines, acorn_looks
    from core.people import NO_NAME, display_name
    from core.templatetags.portal import first_name

    request = context.get("request")
    user = getattr(request, "user", None)
    name = ""
    if user is not None and getattr(user, "is_authenticated", False):
        full = display_name(user)
        name = "" if full == NO_NAME else first_name(full)
    from community import helpers

    quiet = acorn_looks.today(request).occasion.quiet
    hv = helpers.visit(request)
    (with_name, without_name), ask, careful = acorn_lines.welcome(quiet, hv.helper)
    hello = format_html(with_name, name=name) if name else without_name
    # First use (D-HELPERS, owner 2026-12-18: "on first use, ask if the person wants to pick a
    # different friend"): asked until they answer, either way.
    ask_pick = helpers.should_ask(user) if user is not None else False
    # Duncan and Lilly: the one visiting says where the other one is (D-HELPERS).
    away = helpers.away_line(hv, quiet)
    # Snow, a storm or strong wind (D-ACORN-WEATHER, owner 2026-12-19): one short remark in the
    # helper's own voice, from the cached reading only. For Duncan and Lilly it takes the place
    # of where the other one is, so a snowy day never has someone sunbathing on the deck.
    from community import acorn_weather

    weather = acorn_weather.line(hv.helper, hv.other, quiet)
    if weather and away:
        away = ""
    return {
        "hello": hello,
        "away": away,
        "weather": weather,
        "ask": ask,
        "careful": careful,
        "ask_pick": ask_pick,
        "helper": hv,
    }


@register.simple_tag
def acorn_thinking_lines():
    """{% acorn_thinking_lines as lines %}: all his "thinking" lines, for the panel's script
    to pick one each time a question is asked."""
    from community import acorn_lines

    return list(acorn_lines.THINKING)


@register.simple_tag(takes_context=True)
def acorn_newcomer(context):
    """{% acorn_newcomer as n %}: Acorn's welcome card for someone new to the portal
    (D-ACORN-NEWCOMER), or None: ``n.name`` (first name, escaped by the template),
    ``n.places`` (words, link) they may open, ``n.pay``, the Set up payments link while their
    payments aren't set up (owner 2026-12-21: never held back), and ``n.finish``, the Finish
    setting up link while that dashboard item shows (``n.finish_name``: what it is called)."""
    from community import checklist, newcomer
    from core.people import NO_NAME, display_name
    from core.templatetags.portal import first_name

    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not newcomer.shows_welcome(user, request):
        return None
    places = newcomer.places(user)
    if not places:  # nothing of the community's they can open (a sysadmin with no home)
        return None
    full = display_name(user)
    return {
        "name": "" if full == NO_NAME else first_name(full),
        "places": places,
        "pay": newcomer.payment_link(user, request),
        "finish": newcomer.finish_link(user, request),
        "finish_name": checklist.list_name(user),
    }


@register.simple_tag(takes_context=True)
def helper_visit(context):
    """{% helper_visit as hv %}: who is helping on this page (D-HELPERS): ``hv.name`` (Lilly or
    Duncan for the pair), ``hv.is_acorn``, ``hv.art`` and ``hv.motion`` for the drawing."""
    from community import helpers

    return helpers.visit(context.get("request"))


@register.simple_tag
def helper_drawing(art, look):
    """{% helper_drawing hv.art look %}: the inside of a helper's drawing in today's look.
    Fixed drawings from community/helper_art.json; nothing a person typed goes into it."""
    from django.utils.safestring import mark_safe

    from community import helpers

    if art not in helpers._art()["art"]:
        return ""
    return mark_safe(helpers.drawing(art, look))  # noqa: S308  # nosec B308 B703: fixed drawings stored in the repository


@register.simple_tag
def helper_defs():
    """{% helper_defs %}: the helpers' colours, inside acorn_defs.html's <defs>."""
    from django.utils.safestring import mark_safe

    from community import helpers

    return mark_safe(helpers.defs())  # noqa: S308  # nosec B308 B703: fixed drawings stored in the repository
