"""{% app_alerts_panel %}: the push settings on My profile (Milestone 4;
"Install the app" left the page in 0.88.0, owner 2026-12-08);
{% text_alerts_panel %}: the opt-in urgent texts, in "Contact
details" (D44). Only the signed-in login's own state."""

from django import template

register = template.Library()


@register.inclusion_tag("comms/partials/app_alerts.html", takes_context=True)
def app_alerts_panel(context):

    from comms import push

    request = context["request"]
    user = request.user
    out = {"request": request, "csrf_token": context.get("csrf_token")}
    out["push_on"] = push.available(request)
    out["push_devices"] = push.device_count(user)
    if out["push_on"]:
        out["vapid_public_key"] = push.public_key()
        out["push_marks"] = " ".join(push.device_marks(user))
    return out


@register.inclusion_tag("comms/partials/text_alerts.html", takes_context=True)
def text_alerts_panel(context):
    """Off by default and never pre-ticked: ticking "Receive text alerts"
    shows the number field, and the number must be proved with a texted code
    (comms.sms). Nothing about texts shows while the "sms" feature is off,
    except a number still stored, which can always be removed (R2-008)."""
    from comms import sms, sms_helper, text_info
    from community.services import sms_settings, text_choices, text_kinds
    from core import policy
    from core.needs import Need

    request = context["request"]
    user = request.user
    out = {"request": request, "csrf_token": context.get("csrf_token")}
    out["texts_on"] = sms.available(request)
    out["sms_on"] = out["texts_on"] and policy.can(user, "sms.opt_in")
    number, _urgent = sms_settings(user)
    out["sms_number"] = sms.masked(number) if number else ""
    out["texts_wanted"] = any((text_choices(user) or {}).values())
    if out["sms_on"]:
        # Also while texts are on: the code for a changed number.
        out["sms_pending"] = sms.pending(user)
        out["pays"] = "dues" in text_kinds(user)
        note = out["note"] = request.session.pop(sms.NOTE_KEY, None)
        if note and note.get("text") == sms.REFUSED_WORDS["no_test_phone"]:
            # A sysadmin gets the link to where it is set (owner 2027-01-02).
            out["note_need"] = Need(note["text"], "testers")
        out["sms_ready"] = sms.can_send()
        out["helper_on"] = sms_helper.available(request)
        out["text_from"] = text_info.shown_number() if out["sms_ready"] else ""
    return out


@register.inclusion_tag("comms/partials/helper_status.html", takes_context=True)
def helper_status_panel(context):
    """Is Text the helper ready here, what is missing, and what became of the last texts
    (owner 2027-01-02): for the board and sysadmins, without numbers or words."""
    from comms import sms_helper

    request = context["request"]
    if not sms_helper.may_see_status(request.user):
        return {"helper": None}
    return {"request": request, "helper": sms_helper.status(request.user, request)}


@register.simple_tag(takes_context=True)
def text_choices_panel(context):
    """My profile's Text messages card: a switch per kind of text for the
    signed-in person, only while texts are on. When there is nothing to switch
    the card says why (owner 2026-12-24): what is still missing, to those who
    can set it up, and that this login has no choices, to someone who sets the
    portal up but has no home here and isn't on the board."""
    from comms import sms, sms_helper, text_info, texts
    from community.services import sms_settings, text_choices, text_kinds
    from core import policy

    user = context["request"].user
    if not sms.available(context["request"]):
        return {"show_text_choices": False}
    sets_up = policy.can(user, "features.manage") or policy.can(user, "system.manage_keys")
    ready = sms.can_send()
    need = sms.setup_need() if sets_up and not ready else None
    if not policy.can(user, "sms.opt_in"):
        return {"show_text_choices": sets_up, "text_nobody": True, "text_need": need}
    chosen = text_choices(user)
    kinds = text_kinds(user)
    return {
        "show_text_choices": True,
        "texts_ready": ready,
        "text_from": text_info.shown_number() if ready else "",
        "sms_number": sms.masked(sms_settings(user)[0]),
        "text_choices": texts.switches(chosen, kinds) if chosen is not None else None,
        "text_kinds": [row["label"] for row in texts.switches({}, kinds)],
        "text_need": need,
        "text_helper": (
            {"number": text_info.shown_number(), "name": sms_helper.name_for(user)}
            if ready and chosen is not None and sms_helper.available(context["request"])
            else None
        ),
    }
