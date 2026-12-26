"""Finish a change after the fresh second-factor check (owner 2026-12-02:
"If I change something and it asks me to passkey in, it should save what I
set it to be, and not make me set it again").

A POST that needs a fresh check (:mod:`core.fresh_mfa`, D168) keeps what was
typed in the session while the person confirms, then a small page posts it
again to the same address with a new CSRF token. The view authorizes the
resubmission as it would any other: nothing here grants anything.

* At most one waiting submission per session, kept for the confirm window or
  10 minutes, whichever is shorter; it is used once and never logged or
  audited.
* Never kept: the CSRF token, any uploaded file, and any field that may hold
  a secret (a name like password, key, token or code, a field the view lists
  in ``request.fresh_secret_fields``, or every field of a view marked
  ``sensitive_post_parameters()`` that lists none). When a secret or a file
  had been typed, nothing is posted again: the person is sent back to the
  page, with the other fields filled in where the page offers that, to enter
  it again.
* Only for the fresh-check flow, never after the sign-in ended, never while
  demo-switched (D97), and only after a check passed in this session after
  the change was made.
"""

from __future__ import annotations

import contextlib
import hmac
import re
import secrets
import time
from html import unescape

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse

SESSION_KEY = "fresh_resume"
PREFILL_KEY = "fresh_resume_prefill"
MAX_SECONDS = 10 * 60
MAX_FIELDS = 300
MAX_CHARS = 64 * 1024
SECRET_NAME = re.compile(
    r"password|secret|token|key|code|otp|passphrase|(?<!dis)card|account_number|routing",
    re.IGNORECASE,
)
# Named like a secret, but only a one-time mark that a run is sent once.
SAFE_NAMES = {"run_key"}
NEVER_KEPT = {"csrfmiddlewaretoken"}
# Form plumbing, kept and posted again but not listed on the page.
UNLISTED = {
    *("action", "check", "next", "confirm", "decision", "all", "step", "reviewed_list"),
    *("send_check", "send_asked", "send_word", "wf_step", "waits"),  # core.send_confirm
}
REENTER = (
    "Confirmed. Enter the key again and save: for your safety it isn't kept while you confirm."
)
FILE_AGAIN = (
    "Confirmed. Nothing was saved yet: choose the file and send it again, because a file isn't "
    "kept while you confirm."
)
AGAIN = "Confirmed. Nothing was saved yet: make the change again, because it was too long to keep."
GONE = "That change wasn't kept (it is kept for a few minutes only, once): make it again."
_REFUSED_ATTR = "_fresh_check_refused"
_SECONDS_ATTR = "_fresh_check_seconds"
_SENT_ATTR = "_fresh_resume_sent"
_OFFERED_ATTR = "_fresh_check_offered"
_DENIED_ATTR = "_fresh_check_denied"


def lifetime(request) -> int:
    from core import fresh_mfa

    return min(fresh_mfa.window_seconds(request), MAX_SECONDS)


def _secret_names(request) -> set[str] | None:
    """Fields never kept: None means every field."""
    declared = getattr(request, "fresh_secret_fields", None)
    if declared is not None:
        return set(declared)
    sensitive = getattr(request, "sensitive_post_parameters", None)
    if sensitive == "__ALL__":
        return None
    return set(sensitive or ())


def _is_secret(name: str, secret_names: set[str] | None, safe: set[str]) -> bool:
    if secret_names is None or name in secret_names:
        return True
    return name not in safe and name not in SAFE_NAMES and bool(SECRET_NAME.search(name))


def keep(request, back: str | None) -> dict | None:
    """Keep this POST's safe fields for after the check (replacing any
    other waiting one); None when nothing can be kept."""
    from core import fresh_mfa

    user = getattr(request, "user", None)
    if (
        request.method != "POST"
        or user is None
        or not user.is_authenticated
        or fresh_mfa._switched(request)
    ):
        return None
    secret_names = _secret_names(request)
    safe = set(getattr(request, "fresh_safe_fields", ()) or ())
    fields: list[list] = []
    has_file = any(f for f in request.FILES.values())
    secret = False
    size = 0
    for name in request.POST:
        if name in NEVER_KEPT:
            continue
        values = [str(v) for v in request.POST.getlist(name)]
        if _is_secret(name, secret_names, safe):
            secret = secret or any(v.strip() for v in values)
            continue
        size += len(name) + sum(len(v) for v in values)
        fields.append([name, values])
    too_big = len(fields) > MAX_FIELDS or size > MAX_CHARS
    record = {
        "id": secrets.token_urlsafe(18),
        "user": user.pk,
        "path": request.get_full_path(),
        "back": back or "",
        "fields": [] if too_big else fields,
        "stripped": bool(secret or has_file or too_big),
        "why": "secret" if secret else "file" if has_file else "long" if too_big else "",
        "created": time.time(),
        "ttl": lifetime(request),
    }
    request.session[SESSION_KEY] = record
    setattr(request, _SENT_ATTR, True)
    return record


def resume_url(record: dict) -> str:
    return reverse("fresh_resume", args=[record["id"]])


def mark_refused(request, words: str, *, seconds: int | None = None) -> str:
    """A service refused for want of a fresh check: the middleware asks for
    it and keeps the change (the view's own refusal note is dropped).
    ``seconds``: the window the check missed, when a rule sets its own."""
    if request is not None:
        with contextlib.suppress(AttributeError):
            setattr(request, _REFUSED_ATTR, words)
            setattr(request, _SECONDS_ATTR, seconds)
    return words


def reenter_note(record: dict) -> str:
    """What to do again after the check, by what could not be kept."""
    return {"file": FILE_AGAIN, "long": AGAIN}.get(record.get("why"), REENTER)


def refused(request) -> str | None:
    return getattr(request, "__dict__", {}).get(_REFUSED_ATTR)


def clear_refused(request) -> None:
    """The step went through without the part that asked for the check (it is
    finished on its own later): the POST is not kept to be sent again."""
    getattr(request, "__dict__", {}).pop(_REFUSED_ATTR, None)


def offer(words: str, *, request=None, seconds: int | None = None, denied: bool = False) -> str:
    """A step was refused for want of a second person, and ``words`` say that a
    fresh check lets this person complete it alone (setup mode, the sole board
    member, a rule set to one board member). When those words are what the page
    would show, the middleware asks for the check and finishes the step instead
    (:func:`after_refusal`): nobody is told to confirm with no way to do it.
    ``denied``: the refusal ends in the "no access" page unless a view catches it."""
    from core import sole_board

    request = request if request is not None else sole_board.current_request()
    if request is not None:
        with contextlib.suppress(AttributeError):
            offers = [*getattr(request, "__dict__", {}).get(_OFFERED_ATTR, []), (words, seconds)]
            setattr(request, _OFFERED_ATTR, offers)
            if denied:
                setattr(request, _DENIED_ATTR, True)
    return words


@contextlib.contextmanager
def shown_only(request):
    """The words are drawn on a page (why a button is missing), not the answer
    to what was sent: no check is asked for them."""
    before = list(getattr(request, "__dict__", {}).get(_OFFERED_ATTR, []))
    try:
        yield
    finally:
        with contextlib.suppress(AttributeError):
            setattr(request, _OFFERED_ATTR, before)


def _message_list(request) -> list:
    """This request's notes, also once a page has shown them."""
    store = getattr(request, "_messages", None)
    loaded = getattr(store, "_loaded_data", None) if getattr(store, "used", False) else None
    return [*(loaded or []), *(getattr(store, "_queued_messages", None) or [])]


def _offer_shown(request, response) -> tuple[str, int | None] | None:
    """The offer the person is about to read as the refusal of a page's own
    form, or None: a submission that did something (a success note), or one a
    script sent, is left as it is."""
    offers = getattr(request, "__dict__", {}).get(_OFFERED_ATTR)
    if not offers or request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate":
        return None
    if request.headers.get("HX-Request"):
        return None
    notes = _message_list(request)
    if any(getattr(m, "level", 0) == messages.SUCCESS for m in notes):
        return None
    if response.status_code == 403 and getattr(request, _DENIED_ATTR, False):
        return offers[-1]  # the refusal page has no room for the words
    page = ""
    if not response.streaming and response.get("Content-Type", "").startswith("text/html"):
        page = unescape(response.content.decode(response.charset, "replace"))
    for words, seconds in offers:
        if words in page or any(words in str(getattr(m, "message", "")) for m in notes):
            return words, seconds
    return None


def already_sent(request) -> bool:
    return bool(getattr(request, "__dict__", {}).get(_SENT_ATTR))


def _drop_message(request, words: str) -> None:
    store = getattr(request, "_messages", None)
    queued = getattr(store, "_queued_messages", None)
    if isinstance(queued, list):
        queued[:] = [m for m in queued if words not in str(getattr(m, "message", ""))]


def after_refusal(request, response):
    """The middleware's step: a signed-in POST a service refused for want of a
    fresh check goes to the check instead, the change kept."""
    from core import fresh_mfa
    from core.middleware import _safe_back

    words, seconds = refused(request), getattr(request, _SECONDS_ATTR, None)
    if not words and request.method == "POST":
        words, seconds = _offer_shown(request, response) or (None, None)
    if (
        not words
        or request.method != "POST"
        or already_sent(request)
        or response.status_code >= 500
        or not getattr(getattr(request, "user", None), "is_authenticated", False)
        or fresh_mfa._switched(request)
        # Refused for another reason: leave it.
        or fresh_mfa.is_fresh(request, seconds=seconds)
    ):
        return response
    _drop_message(request, words)
    return fresh_mfa.ask(request, _safe_back(request, request.META.get("HTTP_REFERER")))


def allowed_path(request, path: str) -> bool:
    from core.middleware import _safe_back

    if not path or _safe_back(request, path) != path:
        return False
    try:
        match = resolve(path.split("?", 1)[0])
    except Resolver404:
        return False
    return match.url_name != "fresh_resume"


def find(request, rid: str) -> tuple[dict | None, str]:
    """This session's waiting change with that id, for this login: (record,
    "") or (None, why): "gone" or "expired"."""
    record = request.session.get(SESSION_KEY)
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("id"), str)
        or not hmac.compare_digest(record["id"].encode(), str(rid).encode())
        or record.get("user") != request.user.pk
    ):
        return None, "gone"
    try:
        age = time.time() - float(record.get("created"))
        ttl = min(int(record.get("ttl") or MAX_SECONDS), MAX_SECONDS)
    except (TypeError, ValueError):
        return None, "gone"
    if not 0 <= age < ttl:
        return None, "expired"
    return record, ""


def discard(request) -> None:
    request.session.pop(SESSION_KEY, None)


def checked_since(request, record: dict) -> bool:
    """A check passed in this session after the change was made."""
    from core import fresh_mfa

    at = fresh_mfa.last_factor_at(request)
    return bool(fresh_mfa.is_fresh(request) and at is not None and at >= record["created"])


def label(name: str) -> str:
    base = re.split(r"__|-", name)[-1]
    words = " ".join(re.sub(r"[._]+", " ", base).split())
    return (words[:1].upper() + words[1:]) or name


def labels(record: dict, limit: int = 12) -> tuple[list[str], int]:
    seen: list[str] = []
    for name, _values in record["fields"]:
        if name in UNLISTED:
            continue
        text = label(name)
        if text not in seen:
            seen.append(text)
    return seen[:limit], max(0, len(seen) - limit)


def hidden_fields(record: dict) -> list[tuple[str, str]]:
    return [(name, value) for name, values in record["fields"] for value in values]


def keep_prefill(request, record: dict) -> None:
    """The safe fields of a change that had a secret, for the page to show
    again once (pages that offer it read :func:`take_prefill`)."""
    request.session[PREFILL_KEY] = {
        "user": request.user.pk,
        "path": record["path"].split("?", 1)[0],
        "fields": record["fields"],
        "until": time.time() + MAX_SECONDS,
    }


def take_prefill(request) -> dict[str, list[str]]:
    """The fields kept for this page, once ({} when none)."""
    data = request.session.get(PREFILL_KEY)
    if not isinstance(data, dict) or data.get("path") != request.path:
        return {}
    request.session.pop(PREFILL_KEY, None)
    try:
        if data.get("user") != request.user.pk or float(data.get("until")) < time.time():
            return {}
    except (TypeError, ValueError):
        return {}
    return dict(data.get("fields") or [])


def back_to_page(request, record: dict | None, note: str):
    messages.info(request, note)
    target = (record or {}).get("back") or (record or {}).get("path") or "/"
    return redirect(target if allowed_path(request, target) else "/")
