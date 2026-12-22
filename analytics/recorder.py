"""Counting how the site is used (owner 2026-12-05, Monday list item 16).

What one page request adds, as daily totals only (``analytics.models``):

* ``view``: a page (HTML, status 200, GET) opened, by URL name;
* ``entry``: the first page of a visit (no same-site Referer);
* ``continued``: a signed-in visitor went on from that first page (the URL
  name of the first page is held in their own session until the next page,
  then dropped; quick exits = entries - continued);
* ``step``: page to page, from the same-site Referer resolved to a URL name;
* ``not_found`` and ``refused``: 404 and 403 answers, by URL name;
* ``form_error``: a form sent back with an error (a Django form that did not
  validate, by its class name, or an error message after a POST, by the
  page's URL name);
* ``search``, ``search_empty``: a search run on the search page, and one that
  found nothing; its cleaned words go to ``SearchWord`` (no role, device or
  person with them; analytics.services.search_words);
* ``search_opened``, ``search_result``: a result opened from the search page
  (the first one per search, and each one by its area). The result paths of
  the last search are held in the person's own session until their next
  search, then replaced;
* ``setup_opened``, ``setup_passed``: an owner setup step opened, and passed
  (done or skipped, never which), once per step and visit (the steps this
  visit has counted are held in the person's own session).

Never an id, a query string, a user id, an IP address or a per-person trail.
Counted by role group and device class (phone or desktop, from the user
agent). Recording never slows or breaks a page: the counts are written after
the response has been sent (a response closer), in their own savepoint, and
any fault is dropped with a log line that names only the error's type.
"""

from __future__ import annotations

import contextvars
import logging
from collections import Counter
from urllib.parse import urlsplit

from django.db import connection, transaction
from django.urls import Resolver404, resolve
from django.utils import timezone

logger = logging.getLogger(__name__)

UNKNOWN = "(unknown address)"
SIGNED_OUT = "signed_out"
PHONE, DESKTOP = "phone", "desktop"
DEVICES = (PHONE, DESKTOP)
# Role groups, most specific first: a person is counted once, under the first
# group they hold (owner 2026-12-05: owner, tenant, board, manager,
# committee, sysadmin).
ROLE_ORDER = (
    ("board", "board"),
    ("manager", "manager"),
    ("sysadmin", "sysadmin"),
    ("auditor", "auditor"),
    ("arc_reviewer", "committee"),
    ("committee_member", "committee"),
    ("owner", "owner"),
    ("authorized_contact", "owner"),
    ("view_only_contact", "owner"),
    ("tenant", "tenant"),
    ("former_owner", "former_owner"),
)
ROLES = (
    "board",
    "manager",
    "sysadmin",
    "auditor",
    "committee",
    "owner",
    "tenant",
    "former_owner",
    "other",
    SIGNED_OUT,
)
ROLE_LABELS = {
    "board": "Board",
    "manager": "Manager",
    "sysadmin": "Sysadmin",
    "auditor": "Auditor",
    "committee": "ARC and committees",
    "owner": "Owners and account contacts",
    "tenant": "Tenants",
    "former_owner": "Former owners",
    "other": "Other signed-in",
    SIGNED_OUT: "Not signed in",
}
# The session key holding the first page's URL name until the next page.
ENTRY_KEY = "_site_use_entry"
# The session key holding the last search's result paths (path -> area key)
# and whether a result has been opened from it yet.
SEARCH_KEY = "_site_use_search"
# The request attribute the search page leaves (analytics.services.note_search).
SEARCH_NOTE = "_site_use_search_note"
SEARCH_PAGE = "search"
# The owner setup steps this visit has counted, and the request attribute the
# wizard leaves (note_setup).
SETUP_KEY = "_site_use_setup"
SETUP_NOTE = "_site_use_setup_note"
SETUP_STEPS = frozenset({"home", "reach", "pay", "helper"})
MAX_NAME = 100
SKIP_PREFIXES = ("/static/", "/media/", "/healthz")

_form_errors: contextvars.ContextVar[set | None] = contextvars.ContextVar(
    "site_use_form_errors", default=None
)


# --- Form errors --------------------------------------------------------------------------


def watch_forms() -> None:
    """Count a Django form that did not validate, by its class name, while a
    request is being counted (patched once, at start-up)."""
    from django.forms import BaseForm

    if getattr(BaseForm.is_valid, "_site_use", False):
        return
    original = BaseForm.is_valid

    def is_valid(self):
        ok = original(self)
        if not ok:
            note_form_error(type(self).__name__)
        return ok

    is_valid._site_use = True
    BaseForm.is_valid = is_valid


def note_form_error(form_name: str) -> None:
    try:
        names = _form_errors.get()
        if names is not None and form_name:
            names.add(str(form_name)[:MAX_NAME])
    except Exception:  # never break a form
        return


def start() -> contextvars.Token:
    return _form_errors.set(set())


def finish(token) -> set:
    names = _form_errors.get() or set()
    _form_errors.reset(token)
    return names


# --- Classifying one request ---------------------------------------------------------------


def device_of(user_agent: str) -> str:
    """Coarse: a phone or anything else (tablets and computers count as desktop)."""
    ua = user_agent or ""
    if "iPad" in ua or "Tablet" in ua:
        return DESKTOP
    if "Mobi" in ua or "iPhone" in ua or ("Android" in ua and "Mobile" in ua):
        return PHONE
    return DESKTOP


def role_of(user) -> str:
    if user is None or not getattr(user, "is_authenticated", False):
        return SIGNED_OUT
    from core import policy

    groups = policy.roles_for(user).groups
    for group, label in ROLE_ORDER:
        if group in groups:
            return label
    return "other"


def _url_name(match) -> str:
    if match is None or not match.url_name:
        return ""
    return match.url_name[:MAX_NAME]


def referer_name(request) -> str | None:
    """The same-site Referer's URL name; "" for an outside or missing one (an
    entry); None for a same-site address that names no page."""
    referer = request.headers.get("Referer", "")
    if not referer:
        return ""
    parts = urlsplit(referer)
    if parts.netloc.lower() != request.get_host().lower():
        return ""
    try:
        return _url_name(resolve(parts.path or "/")) or None
    except Resolver404:
        return None


def _is_html(response) -> bool:
    if getattr(response, "streaming", False):
        return False
    return response.get("Content-Type", "").startswith("text/html")


def _queued_errors(request) -> bool:
    from django.contrib.messages import constants

    storage = getattr(request, "_messages", None)
    queued = getattr(storage, "_queued_messages", None) or []
    return any(getattr(m, "level", 0) >= constants.ERROR for m in queued)


def _skipped(request) -> bool:
    if request.path.startswith(SKIP_PREFIXES):
        return True
    if request.headers.get("HX-Request"):
        return True
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        # The board viewing the portal as an owner, or a demo persona: not
        # real use.
        from core.demo_mode import current as demo_switch
        from core.preview import current_for

        if current_for(user) is not None or demo_switch() is not None:
            return True
    return False


def events_for(request, response, form_errors: set) -> Counter:
    """(kind, name, to_name) -> count for this request."""
    events: Counter = Counter()
    if _skipped(request):
        return events
    _setup_events(request, response, events)
    match = getattr(request, "resolver_match", None)
    name = _url_name(match)
    status = response.status_code
    signed_in = getattr(getattr(request, "user", None), "is_authenticated", False)
    if request.method == "GET":
        if status == 404:
            events[("not_found", name or UNKNOWN, "")] += 1
        elif status == 403:
            events[("refused", name or UNKNOWN, "")] += 1
        elif status == 200 and name and _is_html(response):
            events[("view", name, "")] += 1
            note = getattr(request, SEARCH_NOTE, None)
            if name == SEARCH_PAGE and note is not None:
                _search_events(request, note, events, signed_in)
            ref = referer_name(request)
            if ref == SEARCH_PAGE and name != SEARCH_PAGE and signed_in:
                _opened_events(request, events)
            if ref == "":
                events[("entry", name, "")] += 1
                if signed_in:
                    request.session[ENTRY_KEY] = name
            elif ref is not None:
                if ref != name:
                    events[("step", ref, name)] += 1
                if signed_in:
                    first = request.session.pop(ENTRY_KEY, None)
                    if first and ref != name:
                        events[("continued", str(first)[:MAX_NAME], "")] += 1
                    elif first:
                        request.session[ENTRY_KEY] = first
    elif request.method == "POST":
        for form in sorted(form_errors):
            events[("form_error", form, "")] += 1
        if not form_errors and name and _queued_errors(request):
            events[("form_error", name, "")] += 1
    return events


def note_setup(request, step: str, *, passed: bool) -> None:
    """Called by the owner setup wizard when a step is shown or passed; never
    for a practice run (never raises)."""
    if request is None or step not in SETUP_STEPS:
        return
    try:
        setattr(request, SETUP_NOTE, (step, passed))
    except Exception:  # the wizard never fails over its counts
        return


def _setup_events(request, response, events: Counter) -> None:
    note = getattr(request, SETUP_NOTE, None)
    if note is None or response.status_code >= 400:
        return
    step, passed = note
    state = request.session.get(SETUP_KEY)
    state = state if isinstance(state, dict) else {}
    opened, done = list(state.get("opened") or []), list(state.get("passed") or [])
    if passed and step in opened and step not in done:
        done.append(step)
        events[("setup_passed", step, "")] += 1
    elif not passed and step not in opened:
        opened.append(step)
        events[("setup_opened", step, "")] += 1
    else:
        return
    request.session[SETUP_KEY] = {"opened": opened, "passed": done}


def _search_events(request, note, events: Counter, signed_in: bool) -> None:
    events[("search", SEARCH_PAGE, "")] += 1
    if not note.found:
        events[("search_empty", SEARCH_PAGE, "")] += 1
    if signed_in:
        if note.found:
            request.session[SEARCH_KEY] = {"paths": dict(note.paths), "open": True}
        else:
            request.session.pop(SEARCH_KEY, None)


def _opened_events(request, events: Counter) -> None:
    state = request.session.get(SEARCH_KEY)
    if not isinstance(state, dict):
        return
    area = (state.get("paths") or {}).get(request.path)
    if not area:
        return  # left the search page some other way (a menu, a link)
    events[("search_result", str(area)[:MAX_NAME], "")] += 1
    if state.get("open"):
        events[("search_opened", SEARCH_PAGE, "")] += 1
        request.session[SEARCH_KEY] = {**state, "open": False}


# --- Writing --------------------------------------------------------------------------------

UPSERT = (
    # us-english: keep (SQL column)
    "INSERT INTO analytics_dailycount (day, kind, name, to_name, role, device, count) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (day, kind, name, to_name, role, device) "  # us-english: keep (SQL column)
    "DO UPDATE SET count = analytics_dailycount.count + EXCLUDED.count"
)


def write(day, role: str, device: str, events: Counter) -> None:
    """Add the counts (never raises)."""
    if not events:
        return
    rows = [
        (day, kind, name, to_name, role, device, n)
        for (kind, name, to_name), n in sorted(events.items())
    ]
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.executemany(UPSERT, rows)
    except Exception as exc:  # counts are dropped, never the page
        logger.warning("site use counts dropped", extra={"error_type": type(exc).__name__})


WORD_UPSERT = (
    "INSERT INTO analytics_searchword (day, word, found, count) VALUES (%s, %s, %s, 1) "
    "ON CONFLICT (day, word, found) DO UPDATE SET count = analytics_searchword.count + 1"
)


def write_words(day, words, found: bool) -> None:
    """Add one search's words (never raises)."""
    if not words:
        return
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.executemany(WORD_UPSERT, [(day, w, bool(found)) for w in sorted(set(words))])
    except Exception as exc:  # the words are dropped, never the page
        logger.warning("search words dropped", extra={"error_type": type(exc).__name__})


def observe(request, response, form_errors: set) -> None:
    """Work out this request's counts and write them once the response has
    been sent (never raises, never delays the page)."""
    from django.conf import settings

    if not getattr(settings, "SITE_USE_RECORDING", True):
        return
    try:
        events = events_for(request, response, form_errors)
        if not events:
            return
        day = timezone.localdate()
        role = role_of(getattr(request, "user", None))
        device = device_of(request.headers.get("User-Agent", ""))
        note = getattr(request, SEARCH_NOTE, None)
        searched = ("search", SEARCH_PAGE, "") in events and note is not None
        words = tuple(note.words) if searched else ()
        found = bool(note.found) if searched else False
    except Exception as exc:
        logger.warning("site use counts dropped", extra={"error_type": type(exc).__name__})
        return

    def closer():
        write(day, role, device, events)
        write_words(day, words, found)

    closers = getattr(response, "_resource_closers", None)
    if isinstance(closers, list):
        closers.append(closer)
    else:
        closer()
