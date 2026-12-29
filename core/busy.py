"""Who is using the portal right now (D-BUSY, owner 2026-12-23: "can you add a
warning to reboots on production if there's a strong indication that someone is
currently using the portal?", and "can it identify what type of member it is
(including myself)?").

* **What is kept**: one row per signed-in browser (``PortalPresence``): when it was last
  used, the login, the type of member and phone or computer. Never a page, an address or a
  history: the same row moves forward with each page, signing out removes it, and rows older
  than ``KEEP`` are deleted (``core.tasks.prune_presence``). The browser's session is stored
  only as a random mark of its own (or a keyed hash), which can't be turned back into a sign-in.
* **What counts as use**: a page opened or a form sent within ``WINDOW``. A tab left open
  that refreshes itself (``live-poll.js`` and the background-run follower say so in
  ``X-Requested-With``) does not count; a live meeting in progress is its own line, since
  the people in it mostly watch.
* **What is shown**: numbers by type of member, never names (System administration holds no
  owner data, D9), with the reader's own browsers told apart.
* **What it does**: Restart the server (now), Restart the portal and Install now ask for one
  more tick while someone else is active. A warning, never a block; the check is made
  again when the form is sent, and more people than the page showed asks again.
"""

from __future__ import annotations

import datetime
import logging
import secrets
from collections import Counter
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone
from django.utils.crypto import salted_hmac

logger = logging.getLogger(__name__)

WINDOW = datetime.timedelta(minutes=10)
KEEP = datetime.timedelta(minutes=30)
FIELD = "busy_ok"  # the tick; its value says how much the page showed

# analytics.recorder's role groups, in the order shown: one, several.
TYPES = (
    ("board", "board member", "board members"),
    ("manager", "manager", "managers"),
    ("sysadmin", "system administrator", "system administrators"),
    ("committee", "committee member", "committee members"),
    ("auditor", "auditor", "auditors"),
    ("owner", "owner", "owners"),
    ("tenant", "tenant", "tenants"),
    ("former_owner", "former owner", "former owners"),
    ("other", "other member", "other members"),
)


# --- Noting use -----------------------------------------------------------------------------


MARK = "_presence"  # this browser's random mark, held in its own session


def _key(session) -> str:
    """This browser's row. The mark is given at sign-in and stays when the session
    key changes (a new password), so one browser never counts as two; a session
    from before has a keyed hash of its session key."""
    if session is None or not session.session_key:
        return ""
    return session.get(MARK) or (
        salted_hmac("core.busy", session.session_key, algorithm="sha256").hexdigest()
    )


@receiver(user_logged_in, dispatch_uid="core.busy.signed_in")
def _signed_in(sender, request=None, **kwargs) -> None:
    session = getattr(request, "session", None)
    if session is not None and settings.PRESENCE_RECORDING:
        session[MARK] = secrets.token_hex(32)


def _counts_as_use(request, response) -> bool:
    if response.status_code >= 500:
        return False
    if request.method == "POST":
        return True
    if request.method != "GET" or request.headers.get("X-Requested-With"):
        return False
    if "prefetch" in request.headers.get("Sec-Purpose", ""):
        return False
    return response.get("Content-Type", "").startswith("text/html")


def observe(request, response) -> None:
    """Move this browser's row forward once the response has been sent (never
    raises, never delays the page)."""
    if not settings.PRESENCE_RECORDING:
        return
    try:
        # While demo-switched (D97) the person at the keyboard is the real login.
        user = getattr(request, "demo_real_user", None) or getattr(request, "user", None)
        key = _key(getattr(request, "session", None))
        if not getattr(user, "is_authenticated", False) or not key:
            return
        if not _counts_as_use(request, response):
            return
        from analytics.recorder import device_of, role_of

        row = {
            "key": key,
            "user_id": user.pk,
            "role": role_of(user),
            "device": device_of(request.headers.get("User-Agent", "")),
            "seen_at": timezone.now(),
        }
    except Exception as exc:
        logger.warning("presence not noted", extra={"error_type": type(exc).__name__})
        return

    session = request.session
    closers = getattr(response, "_resource_closers", None)
    if isinstance(closers, list):
        closers.append(lambda: _write(row, session))
    else:
        _write(row, session)


def _write(row: dict, session) -> None:
    from core.models import PortalPresence

    try:
        with transaction.atomic():
            # A slow page that ends after its browser signed out brings nothing back.
            if not session.exists(session.session_key):
                return
            PortalPresence.objects.bulk_create(
                [PortalPresence(**row)],
                update_conflicts=True,
                unique_fields=["key"],
                update_fields=["user", "role", "device", "seen_at"],
            )
        # Signed out in that very moment: the sign-out may not have seen this row (#640).
        if not session.exists(session.session_key):
            PortalPresence.objects.filter(key=row["key"]).delete()
    except Exception as exc:  # the note is dropped, never the page
        logger.warning("presence not noted", extra={"error_type": type(exc).__name__})


class PresenceMiddleware:
    """Outside the demo and preview middlewares, so the type of member noted is
    the person's own and not the one they are looking through."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        observe(request, response)
        return response


@receiver(user_logged_out, dispatch_uid="core.busy.signed_out")
def _signed_out(sender, request=None, **kwargs) -> None:
    from core.models import PortalPresence

    key = _key(getattr(request, "session", None))
    if not key or not settings.PRESENCE_RECORDING:
        return
    try:
        with transaction.atomic():
            PortalPresence.objects.filter(key=key).delete()
    except Exception as exc:  # signing out always works
        logger.warning("presence not removed", extra={"error_type": type(exc).__name__})


def prune(now=None) -> int:
    from core.models import PortalPresence

    return PortalPresence.objects.filter(seen_at__lt=(now or timezone.now()) - KEEP).delete()[0]


# --- Reading it -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Busy:
    people: int  # others, each counted once however many browsers they use
    types: str  # "1 board member and 2 owners"
    last_minutes: int  # since anyone else's last page or form
    meeting: bool  # a live meeting is running
    you_elsewhere: tuple[str, ...]  # "phone", "computer": the reader's other browsers
    minutes: int = int(WINDOW.total_seconds() // 60)
    unknown: bool = False  # it couldn't be looked up: said, and never in the way

    @property
    def active(self) -> bool:
        return bool(self.people or self.meeting)

    @property
    def token(self) -> str:
        return f"{self.people}-{int(self.meeting)}"

    @property
    def last(self) -> str:
        if self.last_minutes < 1:
            return "less than a minute ago"
        return f"{self.last_minutes} minute{'' if self.last_minutes == 1 else 's'} ago"

    @property
    def headline(self) -> str:
        """The one sentence the page and the refusal both show."""
        parts = []
        if self.meeting:
            parts.append("A live meeting is in progress.")
        if self.people:
            verb = "person is" if self.people == 1 else "people are"
            parts.append(f"{self.people} {verb} using the portal now: {self.types}.")
        return " ".join(parts)


def _words(counts: Counter) -> str:
    parts = [
        f"{counts[key]} {one if counts[key] == 1 else many}"
        for key, one, many in TYPES
        if counts[key]
    ]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def current(request, now=None) -> Busy:
    """Who else is active, as the person asking sees it. A look-up that fails never keeps
    a restart or an update from being asked for (#640)."""
    try:
        with transaction.atomic():
            return _current(request, now)
    except Exception as exc:
        logger.warning("presence not read", extra={"error_type": type(exc).__name__})
        return Busy(0, "", 0, False, (), unknown=True)


def _current(request, now=None) -> Busy:
    from core.models import PortalPresence
    from governance.live_meeting import running_now

    now = now or timezone.now()
    real = getattr(request, "demo_real_user", None) or request.user
    own_key = _key(request.session)
    known = {key for key, _one, _many in TYPES}
    people: dict[int, str] = {}
    newest = None
    elsewhere = []
    rows = PortalPresence.objects.filter(seen_at__gte=now - WINDOW).order_by("-seen_at")
    for row in rows:
        if row.user_id == real.pk:
            if row.key != own_key:
                elsewhere.append("phone" if row.device == "phone" else "computer")
            continue
        newest = newest or row.seen_at
        people.setdefault(row.user_id, row.role if row.role in known else "other")
    counts = Counter(people.values())
    return Busy(
        people=len(people),
        types=_words(counts) if people else "",
        last_minutes=max(0, int((now - newest).total_seconds() // 60)) if newest else 0,
        meeting=running_now(now),
        you_elsewhere=tuple(dict.fromkeys(elsewhere)),
    )


def refusal(request, what: str) -> str:
    """Why ``what`` ("The server was not restarted") needs the tick first, or ""
    to go ahead: nobody else is active, or the box was ticked on a page that
    showed at least as much as is going on now."""
    busy = current(request)
    if not busy.active:
        return ""
    people, _, meeting = request.POST.get(FIELD, "").partition("-")
    if people.isdecimal() and meeting in ("0", "1") and len(people) < 6:
        if busy.people <= int(people) and int(busy.meeting) <= int(meeting):
            return ""
        return (
            f"{what}: more is going on than when you opened the page. {busy.headline} "
            "Check the box again to go ahead."
        )
    return f"{what}. {busy.headline} Check the box to go ahead anyway, or choose a quieter time."
