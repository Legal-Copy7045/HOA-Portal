"""Installable app (manifest, service worker), push and text alert settings,
and the board's urgent text notice page (Milestone 4).

Every page needs sign-in (D24), the manifest and service worker included:
they hold nothing personal, but nothing is served to anonymous visitors
except the sign-in steps.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_POST

from comms import drafts, push, sms, sms_helper
from comms.models import UrgentNotice
from core import features, policy

ICONS = [
    ("img/icon-192.png", "192x192", "any"),
    ("img/icon-512.png", "512x512", "any"),
    ("img/icon-maskable-512.png", "512x512", "maskable"),
]
# Static files the service worker keeps for fast, offline-tolerant loading.
# Pages and downloads are never cached: they can hold personal data.
PRECACHE = [
    "css/site.css",
    "js/ask.js",
    "js/app.js",
    "js/alerts.js",
    "img/icons.svg",
    "img/favicon.svg",
]


def _theme_color() -> str:
    """The site's default scheme's accent (a test or development site's tab tint)."""
    from core import env_appearance, palettes

    return env_appearance.tint() or palettes.BY_KEY[env_appearance.site_default()].swatch


def _site_icon(name: str) -> str:
    """A static icon path in the site's default scheme (D182)."""
    from core import env_appearance, scheme_icons

    return scheme_icons.static_path(env_appearance.site_default(), name)


def _short_name(name: str) -> str:
    if len(name) <= 12:
        return name
    out = ""
    for word in name.split():
        if len(f"{out} {word}".strip()) > 12:
            break
        out = f"{out} {word}".strip()
    return out or name[:12]


def _manifest_icons() -> list[dict]:
    """The home-screen icons: the uploaded logo's (D126) when it has a PNG,
    else the built-in leaf icons."""
    from community import branding

    if branding.has_custom_icons():
        version = branding.logo("mark").url.partition("?")[2]
        suffix = f"?{version}" if version else ""
        return [
            {
                "src": reverse("branding_icon", args=[size]) + suffix,
                "sizes": f"{size}x{size}",
                "type": "image/png",
                "purpose": "any",
            }
            for size in (192, 512)
        ]
    # D182: the installed app's icon follows the site's default scheme.
    from core import env_appearance, scheme_icons

    scheme = env_appearance.site_default()
    return [
        {
            "src": static(scheme_icons.static_path(scheme, Path(path).name)),
            "sizes": sizes,
            "type": "image/png",
            "purpose": purpose,
        }
        for path, sizes, purpose in ICONS
    ]


@login_required
def manifest(request):
    data = {
        "name": settings.SITE_NAME,
        "short_name": _short_name(settings.SITE_NAME),
        "description": "Private portal for owners and the board.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": _theme_color(),
        "icons": _manifest_icons(),
    }
    response = HttpResponse(json.dumps(data), content_type="application/manifest+json")
    response["Cache-Control"] = "private, no-cache"
    return response


@login_required
def service_worker(request):
    precache = [static(p) for p in PRECACHE + [i[0] for i in ICONS]]
    # STATIC_URL, not static(""): with the hashed-name storage used in
    # production an empty name has no manifest entry and raises ValueError.
    static_prefix = settings.STATIC_URL
    config = {
        "cache": "static-" + hashlib.sha256("|".join(precache).encode()).hexdigest()[:12],
        "precache": precache,
        "staticPrefix": static_prefix,
        "siteName": settings.SITE_NAME,
        "icon": static(_site_icon("icon-192.png")),
    }
    response = render(
        request,
        "comms/sw.js",
        {"config": json.dumps(config)},
        content_type="application/javascript; charset=utf-8",
    )
    response["Cache-Control"] = "no-cache"
    return response


# --- Push ------------------------------------------------------------------------------


def _json_body(request) -> dict:
    if len(request.body) > 4096:
        return {}
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@login_required
@require_POST
def push_subscribe(request):
    data = _json_body(request)
    keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
    try:
        push.subscribe(
            user=request.user,
            endpoint=str(data.get("endpoint", "")),
            p256dh=str(keys.get("p256dh", "")),
            auth=str(keys.get("auth", "")),
            request=request,
        )
    except push.PushError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True})


@login_required
@require_POST
def push_unsubscribe(request):
    if request.content_type == "application/json":
        data = _json_body(request)
        removed = push.unsubscribe(
            user=request.user, endpoint=str(data.get("endpoint", "")), request=request
        )
        return JsonResponse({"ok": True, "removed": removed})
    removed = push.unsubscribe(user=request.user, everywhere=True, request=request)
    messages.success(
        request,
        f"Notifications turned off on {removed} device{'s' if removed != 1 else ''}."
        if removed
        else "No devices had notifications on.",
    )
    return redirect("my_profile")


# --- Text messages ---------------------------------------------------------------------


TEXTS_OFF = "Text messages are switched off, so nothing was changed."


def _to_texts(request, level: str, text: str):
    """Back to Text alerts on My profile, with the answer shown right there:
    the section is folded inside "Edit contact details", far below the usual
    message line at the top of the page."""
    if not features.enabled("sms", request):
        # The board switched texts off meanwhile: the section with its message line is gone (#470).
        messages.add_message(
            request, messages.SUCCESS if level == "success" else messages.ERROR, text
        )
        return redirect("my_profile")
    request.session[sms.NOTE_KEY] = {"level": level, "text": text}
    return redirect(reverse("my_profile") + "#texts")


@login_required
@require_POST
def sms_start(request):
    if not features.enabled("sms", request):  # open in the form when the board switched it off
        return _to_texts(request, "danger", TEXTS_OFF)
    # Opt-in only (D44): the box is never pre-ticked, and a number alone
    # (say, one added to the Phone list) never signs anyone up.
    if request.POST.get("opt_in") != "on":
        return _to_texts(
            request, "danger", "Check \u201cReceive text alerts\u201d to sign up for texts."
        )
    try:
        verification = sms.start_verification(
            user=request.user, number=request.POST.get("number", ""), request=request
        )
    except ValidationError as exc:
        return _to_texts(request, "danger", exc.messages[0])
    except sms.SmsError as exc:
        return _to_texts(request, "danger", str(exc))
    return _to_texts(request, "success", sms.sent_words(verification))


@login_required
@require_POST
def sms_verify(request):
    if not features.enabled("sms", request):
        return _to_texts(request, "danger", TEXTS_OFF)
    try:
        number = sms.confirm(user=request.user, code=request.POST.get("code", ""), request=request)
    except sms.SmsError as exc:
        return _to_texts(request, "danger", str(exc))
    from community import checklist
    from community.services import text_choices

    checklist.texts_reviewed(request.user)
    chosen = text_choices(request.user) or {}
    if not any(chosen.values()):
        words = f"Your number {sms.masked(number)} is confirmed. Choose which texts you get."
    else:
        what = "Urgent texts" if chosen.get("urgent") else "The texts you turned on"
        words = f"{what} will go to your number {sms.masked(number)}."
    return _to_texts(request, "success", words)


@login_required
@require_POST
def sms_stop(request):
    # The opted-in form keeps the box ticked: saving it still ticked changes
    # nothing; unticking (or the plain stop button) turns texts off at once.
    if request.POST.get("opt_in") == "on":
        messages.info(request, "Text alerts stay on.")
        return redirect(reverse("my_profile") + "#texts")
    try:
        sms.stop(user=request.user, request=request)
    except sms.SmsError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("my_profile") + "#texts")
    messages.success(request, "All texts are off. We removed your cell number.")
    return redirect("my_profile")


@login_required
@require_POST
def sms_choices(request):
    """My profile's switches: which kinds of text this owner wants
    (D-TEXT-CHOICES). A box left out is off."""
    from community.services import TEXT_CHOICES, CommunityError, set_text_choices

    try:
        after = set_text_choices(
            user=request.user,
            choices={kind: request.POST.get(kind) == "on" for kind in TEXT_CHOICES},
            request=request,
        )
    except (CommunityError, sms.SmsError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Text choices saved."
            if any(after.values())
            else "Text choices saved: all texts are off. Your number stays on file.",
        )
    return redirect(reverse("my_profile") + "#text-choices")


@login_required
@require_POST
def texts_todo_dismiss(request):
    """Dismiss on the "Review your text message settings" to-do (owner 2027-01-02): gone for
    this login for good. No id in the URL; the settings themselves don't change."""
    from community import checklist

    policy.require(request.user, "sms.opt_in")
    checklist.dismiss_texts(request.user)
    messages.success(
        request, "We won't show that again. Your text settings are always on My profile."
    )
    if request.POST.get("from") != "my_items":
        return redirect("home")
    # Back to the same side of My items (the page's own ?side= values only).
    side = request.POST.get("side", "")
    query = f"?side={side}" if side in ("home", "board", "all") else ""
    return redirect(reverse("my_items") + query)


class UrgentNoticeForm(forms.Form):
    message = forms.CharField(
        max_length=sms.MESSAGE_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "maxlength": sms.MESSAGE_MAX}),
        help_text="Up to 300 characters. No names, addresses, amounts or anything "
        "about one home: put details on the portal.",
    )
    link = forms.ChoiceField(label="Link to", help_text="People sign in to open it.")
    again = forms.BooleanField(label="Send it again", required=False)

    def __init__(self, *args, asks_again: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        from comms.models import Announcement, Audience

        if not asks_again:  # only after the page said it was sent already (#687)
            del self.fields["again"]

        choices = [(key, label) for key, (label, _) in sms.LINK_CHOICES.items()]
        recent = Announcement.objects.current().filter(audience=Audience.MEMBERS)[:10]
        choices += [(f"announcement:{a.pk}", f"Announcement: {a.title[:60]}") for a in recent]
        self.fields["link"].choices = choices


@login_required
def urgent_notice(request):
    if not policy.can(request.user, "sms.send_urgent"):
        raise PermissionDenied
    draft = drafts.find(
        request.user, drafts.URGENT_TEXT, (request.POST or request.GET).get("draft")
    )
    form = UrgentNoticeForm(
        request.POST or None,
        asks_again="again" in request.POST,
        initial=draft.data if draft else None,
    )
    if request.method == "GET" and draft is not None:
        from comms.views import _say_what_is_gone

        _say_what_is_gone(request, form, draft)
    if drafts.asked(request):
        from comms.views import _save_draft

        saved = _save_draft(request, drafts.URGENT_TEXT, "urgent_notice")
        if saved is not None:
            return saved
    elif request.method == "POST" and form.is_valid():
        try:
            notice = sms.send_urgent_notice(
                actor=request.user,
                message=form.cleaned_data["message"],
                link=form.cleaned_data["link"],
                again=form.cleaned_data.get("again", False),
                request=request,
            )
        except sms.SmsAlreadySent as exc:
            messages.warning(request, str(exc))
            # The page again, with the box to repeat it on purpose, unchecked.
            form = UrgentNoticeForm(
                initial={k: request.POST.get(k, "") for k in ("message", "link")}, asks_again=True
            )
        except sms.SmsError as exc:
            messages.error(request, str(exc))
        else:
            drafts.done(request.user, drafts.URGENT_TEXT, named=request.POST.get("draft"))
            messages.success(
                request,
                f"Sending to {notice.recipients} "
                f"{'people' if notice.recipients != 1 else 'person'}.",
            )
            return redirect("urgent_notice")
    from comms import texts
    from community.services import sms_recipients, text_choice_counts

    notices = list(UrgentNotice.objects.select_related("sent_by")[:20])
    for n in notices:  # nobody got it: say why (#785)
        n.withdrawn = bool(n.finished_at and not n.sent_count + n.failed_count) and (
            sms.link_withdrawn(n.link_path)
        )
    return render(
        request,
        "comms/urgent_notice.html",
        {
            "form": form,
            "draft": draft,
            "unsaved": request.method == "POST",  # refused: the words are only on this page
            "drafts": drafts.mine(request.user, drafts.URGENT_TEXT),
            "opted_in": len(sms_recipients()),
            "can_send": sms.can_send(),
            "text_need": sms.setup_need(),
            "notices": notices,
            "stop_note": sms.STOP_NOTE,
            "helper_on": sms_helper.available(request),
            "chosen": text_choice_counts(),
            "sent": texts.sent_this_month(),
            "night": not texts.daytime(),
        },
    )
