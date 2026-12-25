"""The one question before a formal communication goes out (D-ASK, owner
2026-12-25: "an 'are you sure, clicking yes will send this XYZ via ABC methods'",
and "a type SEND type of confirmation to stop fat fingers").

``{% confirm_send %}`` inside a form says what goes out, to whom, how and what
the postage is. ``static/js/app.js`` asks it in the portal's own box
(``static/js/ask.js``); if those scripts did not load, the form still carries the
question, signed, and :class:`SendConfirmMiddleware` asks it on a page before the
view runs. It guards against a slip, not against a person: permissions, own
matters and the approval rules are the services', as before.

Not for the Inbox, threads or automations the board switched on, which never
pass through a form."""

from __future__ import annotations

from django.core import signing
from django.shortcuts import render
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme

from core.money import format_cents

FIELD = "send_check"
TYPED = "send_word"
ASKED = "send_asked"
YES = "yes"
WORD = "SEND"
SALT = "core.send_confirm"

# The one setting for the typed word: "formal" (every formal communication and
# anything to several homes or printed and mailed), "always" (every send that
# asks), or "never" (the box asks with a button only).
TYPE_THE_WORD = "formal"


def count(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def ways(*, email=0, letters=0, texts=0) -> str:
    """ "38 by email, 6 by printed mail"."""
    parts = ((email, "by email"), (letters, "by printed mail"), (texts, "by text"))
    return ", ".join(f"{n:,} {words}" for n, words in parts if n)


def question(
    what: str = "",
    *,
    says: str = "",
    title: str = "",
    to: str = "",
    homes: int | None = None,
    unit: str = "home",
    of: str = "",
    how: str = "",
    email: int = 0,
    letters: int = 0,
    texts: int = 0,
    cents: int | None = None,
    service: str = "",
    note: str = "",
    yes: str = "",
    formal: bool = True,
) -> dict:
    """The question's words. ``title`` may hold ``{}`` for ``of`` (a home, a document).
    ``homes`` counts what ``unit`` names ("home", "account", "person/people").
    ``cents`` None: no price is known, so none is shown. ``says`` is a whole
    "Uphold the notice? The owners are emailed." (a workflow step's own words)."""
    if says:
        title, mark, rest = says.partition("?")
        title, note = title + (mark or "?"), rest.strip()
    if not to and homes is not None:
        to = count(homes, *unit.split("/"))
    title = title.replace("{}", of)
    cost = ""
    if cents:
        cost = f"About {format_cents(cents)}" + (f" through {service}" if service else "")
    return {
        "title": title or f"Send {what}?",
        "to": to,
        "how": how or ways(email=email, letters=letters, texts=texts),
        "cost": cost,
        "note": note,
        "yes": yes or (f"Send to {to}" if homes is not None else "Send"),
        "word": typed_word(formal),
    }


def typed_word(formal: bool = True) -> str:
    """The word to type, or "" where the button alone is enough."""
    return WORD if TYPE_THE_WORD == "always" or (TYPE_THE_WORD == "formal" and formal) else ""


def field(q: dict, on: str = "", unless: str = "") -> str:
    """The hidden field a form carries. ``on``: ask only when the form is sent with
    one of these, e.g. ``action=send|action=publish`` (a form with other buttons);
    ``unless``: not with one of these, e.g. ``step=preview_pdf|also_mail`` (a name
    alone: a ticked box or any value)."""
    signed = signing.dumps({**q, "on": on, "unless": unless}, salt=SALT, compress=True)
    return format_html(
        '<input type="hidden" name="{}" value="{}" data-send-check data-send-title="{}"'
        ' data-send-to="{}" data-send-how="{}" data-send-cost="{}" data-send-note="{}"'
        ' data-send-yes="{}" data-send-word="{}"{}{}>',
        FIELD,
        signed,
        *(q[k] for k in ("title", "to", "how", "cost", "note", "yes", "word")),
        format_html(' data-send-on="{}"', on) if on else "",
        format_html(' data-send-unless="{}"', unless) if unless else "",
    )


def _sent_with(post, pairs: str) -> bool:
    for pair in pairs.split("|"):
        name, eq, value = pair.partition("=")
        if value in post.getlist(name) if eq else any(post.getlist(name)):
            return True
    return False


def _asked(request) -> dict | None:
    """The question this post still has to answer, or None."""
    values = request.POST.getlist(FIELD)
    if not values or YES in values:
        return None
    for value in values:
        try:
            q = signing.loads(value, salt=SALT)
        except signing.BadSignature:
            # Not ours (a changed or very old page): ask without its words.
            return {"title": "Send this?", "yes": "Send", "word": WORD, "bad": True}
        if q["on"] and not _sent_with(request.POST, q["on"]):
            continue
        if not (q["unless"] and _sent_with(request.POST, q["unless"])):
            return q
    return None


class SendConfirmMiddleware:
    """Asks on a page of its own when the form came without the box's answer."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        # The body is read only for a plain or multipart form (an API or webhook
        # post keeps its own stream).
        if request.method != "POST" or request.content_type not in (
            "application/x-www-form-urlencoded",
            "multipart/form-data",
        ):
            return None
        # A view that sets its own upload limit first (core.uploads) is exempt from the token
        # check before it for the same reason: reading the body here would break it. None of
        # them sends anything formal (tested).
        if getattr(view, "csrf_exempt", False):
            return None
        if not getattr(request, "user", None) or not request.user.is_authenticated:
            return None
        q = _asked(request)
        if q is None:
            return None
        typed = request.POST.get(TYPED, "")
        answered = ASKED in request.POST
        if answered and (not q["word"] or typed.strip().upper() == q["word"]):
            return None
        back = request.META.get("HTTP_REFERER", "")
        if not url_has_allowed_host_and_scheme(
            back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            back = ""
        skip = {"csrfmiddlewaretoken", TYPED, ASKED}
        return render(
            request,
            "core/send_confirm.html",
            {
                "q": q,
                "kept": [(k, v) for k, vs in request.POST.lists() if k not in skip for v in vs],
                "files": bool(request.FILES),
                "back": back,
                "wrong": answered,
            },
        )
