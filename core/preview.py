"""Preview: a board member or manager sees the portal as someone in the
community sees it, for testing and for helping owners, read-only.

- **View as a person** (owner 2026-11-30): one person's community side, all
  of it: every home they own, are a contact for or rent, their former
  homes' history and their committees. Their board, manager, ARC, auditor or
  sysadmin powers are never previewed (``policy.COMMUNITY_SIDE``); the
  banner says when some were left out.
- **Test systems only** (``person_preview_allowed``): on production the
  button is not shown, its address is 404 and a person in the session is
  ignored. Preview as owner on a home's page views that home's first owner
  on the deed as a person on a test system; on production (and for a home
  with nobody on the deed) it is the one-lot owner view it always was.
- No new data: these roles can already see every lot and person
  (lot.view_all, person pages).
- Read-only: while previewing, anything other than GET/HEAD is refused
  (except leaving the preview and signing out), and nothing is marked read
  or seen.
- The viewer stays the viewer: profile, sign-in, ballots and messages are
  the viewer's own (``roles.person_id`` is the viewer's); only the
  *permissions and scope* become the person's. Access logs and audit name
  the real viewer. In "View as a person" the person's own filed requests
  (owner requests, bookings, ARC and records requests) read as theirs
  (``roles.filer_person_id``/``filer_user_id``), read-only; the viewer's
  own filings never show in the preview.
- Audited when it starts and stops; a banner shows on every page.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.urls import Resolver404, resolve
from django.views.decorators.http import require_POST

from audit.services import record_event

SESSION_KEY = "owner_preview_lot"  # a home with nobody on the deed (and older sessions)
PERSON_KEY = "preview_person"  # {"person": id, "lot": id or None (where it began)}


@dataclass(frozen=True)
class Preview:
    user_id: int
    lot_id: int | None = None
    lot_number: int | None = None
    lot_label: str = ""
    person_id: int | None = None
    person_name: str = ""
    roles_label: str = ""
    staff_left_out: bool = False


_current: contextvars.ContextVar[Preview | None] = contextvars.ContextVar(
    "owner_preview", default=None
)


def current_for(user) -> Preview | None:
    preview = _current.get()
    if preview is not None and getattr(user, "pk", None) == preview.user_id:
        return preview
    return None


# Reachable while previewing even though they change something.
ALLOWED_POST_URL_NAMES = {"owner_preview_stop", "account_logout"}


def person_preview_allowed() -> bool:
    """View as a person, and Preview as owner viewing a person, exist only on
    test systems (owner 2026-11-30: "This feature shouldn't exist in a
    production environment"): the same check as entering initial setup mode
    again (demo data allowed on the POC, the test box or local development;
    never with production settings). On production Preview as owner is the
    one-home owner view it always was."""
    from core.setup_mode import reentry_allowed

    return reentry_allowed()


def _viewer_person_id(user):
    from community.models import Person
    from core.scoping import system_access

    with system_access("preview: viewer"):
        return Person.objects.filter(user=user).values_list("pk", flat=True).first()


def previewable(person, viewer) -> str:
    """Why this person cannot be viewed as ("" when they can)."""
    from core import policy

    if person is None:
        return "Nobody to view as."
    if person.pk == _viewer_person_id(viewer):
        return "You can't view the portal as yourself here: switch to Homeowner Mode instead."
    roles = policy.community_roles_of(person)
    if not roles.groups:
        return "This person has no homeowner side to show: no home, account or past home."
    return ""


def _describe(person) -> tuple[str, bool]:
    """(their community roles in words, whether staff powers were left out)."""
    from core import navigation, policy

    community = policy.community_roles_of(person)
    full = policy._roles_of_person(person, None, user_id=None)
    labels = [navigation.ROLE_LABELS[g] for g in navigation.ROLE_LABELS if g in community.groups]
    if policy.COMMITTEE_MEMBER in community.groups:
        labels.append("Committee member")
    left_out = bool(full.groups - policy.COMMUNITY_SIDE) or bool(full.offices)
    return " · ".join(labels), left_out


def _refuse_changes(request):
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    try:
        name = resolve(request.path_info).url_name
    except Resolver404:
        name = None
    if name in ALLOWED_POST_URL_NAMES:
        return None
    return HttpResponseForbidden(
        "The preview is read-only. Exit the preview to make changes.", content_type="text/plain"
    )


class OwnerPreviewMiddleware:
    """After authentication: switches roles to the previewed person's (or
    lot owner's) view and refuses changes. Must run before anything that
    checks permissions."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        if session is None or user is None or not user.is_authenticated:
            return self.get_response(request)
        wanted = session.get(PERSON_KEY)
        if wanted and not person_preview_allowed():
            session.pop(PERSON_KEY, None)  # never on production, whatever the session holds
            wanted = None
        lot_id = session.get(SESSION_KEY)
        if not wanted and not lot_id:
            return self.get_response(request)
        from community.models import Lot, Person
        from core import policy
        from core.scoping import system_access

        # Re-check the right to preview on every request, as the real user.
        if not policy.can(user, "portal.preview_as_owner"):
            session.pop(SESSION_KEY, None)
            session.pop(PERSON_KEY, None)
            return self.get_response(request)
        from_home = isinstance(wanted, dict) and bool(wanted.get("lot"))
        if wanted and not from_home and not policy.can(user, "person.manage"):
            # A person preview from People also needed person.manage when it
            # started (start_person); losing it ends the preview (Aikido #23).
            # One started from a home's Preview as owner needed only
            # portal.preview_as_owner, checked above.
            session.pop(PERSON_KEY, None)
            wanted = None
            if not lot_id:
                return self.get_response(request)
        preview = None
        if isinstance(wanted, dict) and str(wanted.get("person", "")).isdigit():
            with system_access("preview: person"):
                person = Person.objects.filter(pk=int(wanted["person"])).first()
            if person is None or previewable(person, user):
                session.pop(PERSON_KEY, None)
                return self.get_response(request)
            label, left_out = _describe(person)
            preview = Preview(
                user.pk,
                lot_id=wanted.get("lot"),
                person_id=person.pk,
                person_name=person.display_name,
                roles_label=label,
                staff_left_out=left_out,
            )
        elif lot_id:
            with system_access("owner preview"):
                lot = Lot.objects.filter(pk=lot_id).first()
            if lot is None:
                session.pop(SESSION_KEY, None)
                return self.get_response(request)
            preview = Preview(user.pk, lot.pk, lot.number, lot.label)
        if preview is None:
            session.pop(PERSON_KEY, None)
            return self.get_response(request)
        refused = _refuse_changes(request)
        if refused is not None:
            return refused
        request.owner_preview = preview
        token = _current.set(preview)
        try:
            return self.get_response(request)
        finally:
            _current.reset(token)


def _begin(request, person, *, lot=None) -> None:
    request.session.pop(SESSION_KEY, None)
    request.session[PERSON_KEY] = {"person": person.pk, "lot": lot.pk if lot else None}


@login_required
@require_POST
def start(request):
    """Preview as owner, from a home's page: that home's first owner on the
    deed as a person; a home with nobody on the deed, the one-lot owner view."""
    from community.models import Lot, Ownership
    from core import policy
    from core.scoping import system_access

    policy.require(request.user, "portal.preview_as_owner")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=request.POST.get("lot"))
    with system_access("preview: first owner"):
        first = (
            Ownership.objects.active()
            .filter(lot=lot)
            .select_related("person")
            .order_by("start_date", "pk")
            .first()
        )
    person = first.person if first and person_preview_allowed() else None
    if person is not None and not previewable(person, request.user):
        _begin(request, person, lot=lot)
        record_event(
            "preview.owner_started",
            actor=request.user,
            request=request,
            target=lot,
            metadata={"lot_id": lot.pk, "person_id": person.pk},
        )
    else:
        request.session.pop(PERSON_KEY, None)
        request.session[SESSION_KEY] = lot.pk
        record_event(
            "preview.owner_started",
            actor=request.user,
            request=request,
            target=lot,
            metadata={"lot_id": lot.pk},
        )
    messages.info(request, f"You're seeing the portal as the owner of {lot.label} sees it.")
    return redirect("home")


@login_required
@require_POST
def start_person(request, pk):
    """View as a person (owner 2026-11-30), from People → the person."""
    from community.models import Person
    from core import policy

    if not person_preview_allowed():
        raise Http404  # a testing aid, not present in production
    policy.require(request.user, "portal.preview_as_owner")
    policy.require(request.user, "person.manage")
    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk)
    why = previewable(person, request.user)
    if why:
        messages.error(request, why)
        return redirect("person_detail", pk=person.pk)
    _begin(request, person)
    record_event(
        "preview.person_started",
        actor=request.user,
        request=request,
        metadata={"person_id": person.pk},
    )
    messages.info(request, f"You're seeing the portal as {person.display_name} sees it.")
    return redirect("home")


@login_required
@require_POST
def stop(request):
    person = request.session.pop(PERSON_KEY, None)
    lot_id = request.session.pop(SESSION_KEY, None)
    if isinstance(person, dict) and person.get("person"):
        if person.get("lot"):
            record_event(
                "preview.owner_stopped",
                actor=request.user,
                request=request,
                metadata={"lot_id": person["lot"], "person_id": person["person"]},
            )
            return redirect("lot_detail", person["lot"])  # where it began
        record_event(
            "preview.person_stopped",
            actor=request.user,
            request=request,
            metadata={"person_id": person["person"]},
        )
        return redirect("person_detail", pk=person["person"])
    if not lot_id:
        return redirect("home")
    record_event(
        "preview.owner_stopped",
        actor=request.user,
        request=request,
        metadata={"lot_id": lot_id},
    )
    return redirect("lot_detail", lot_id)  # where "Preview as owner" was started
