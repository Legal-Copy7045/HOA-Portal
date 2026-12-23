"""Change an owner's name (owner, 2026-12-02): a marriage, a correction.

Two ways, one record each in the append-only ``PersonNameChange`` (the
names before and after, the reason and when):

* ``request_own_name_change`` (owner 2026-12-08, 0.88.0: "Put Change my name
  on the My Profile page and only allow individuals to request a change to
  their own name"): an owner on the deed asks for their own name only, from
  My profile; an account change request (``rename_owner``) through
  ``community.services.request_account_change``; a board member who is not
  the requester, the person renamed or an owner of that home approves it
  (``decide_account_change`` calls ``apply``). A new name that shares no
  first or last name with the current one asks "Are you trying to change
  ownership?" first (0.86.0's prompt). Nobody asks for someone else's name,
  and nobody's own name changes without the board (until 0.88.0 one's own
  name changed at once).
* ``board_change_name``: a board member (``person.manage``) from the person's
  page, with a reason and a fresh passkey or app check (as for someone
  else's contact details); never their own name or a co-owner's (own
  matters, D65); the person is told by email.

Letters, statements and the directory read ``Person.display_name`` when they
are made, so they show the current name; what was already made keeps what it
showed. The audit carries ids only.
"""

from __future__ import annotations

from django.db import transaction

from community.models import (
    NameChangeHow,
    Ownership,
    Person,
    PersonNameChange,
    open_account_q,
)
from core import conflicts
from core.policy import SYSTEM, roles_for
from core.scoping import system_access

DISPLAY_MAX = 150
LEGAL_MAX = 200
REASON_MAX = 300


def clean(display_name: str, legal_name: str, reason: str) -> tuple[str, str, str]:
    """The names and reason as stored: whitespace collapsed, plain text."""
    from community.services import CommunityError

    display = " ".join((display_name or "").split())
    legal = " ".join((legal_name or "").split())
    why = " ".join((reason or "").split())
    if not display:
        raise CommunityError("Enter the name to show.")
    if len(display) > DISPLAY_MAX:
        raise CommunityError(f"The name to show is at most {DISPLAY_MAX} characters.")
    if len(legal) > LEGAL_MAX:
        raise CommunityError(f"The legal name is at most {LEGAL_MAX} characters.")
    if not why:
        raise CommunityError("Say why the name changes (for example: married name).")
    if len(why) > REASON_MAX:
        raise CommunityError(f"The reason is at most {REASON_MAX} characters.")
    if any(c in display + legal for c in "<>"):
        raise CommunityError("A name cannot contain < or >.")
    return display, legal, why


# Words a name may carry that say nothing about who it is.
_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "mr", "mrs", "ms", "dr"})


def _words(name: str) -> list[str]:
    from community.services import name_key

    return [w for w in name_key(name).split() if w not in _SUFFIXES]


def _similar(a: str, b: str) -> bool:
    """The same word, or a spelling of it (Jon/John, Ann/Anne, Smyth/Smith)."""
    import difflib

    if a == b:
        return True
    if min(len(a), len(b)) < 3:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def _same_person_words(old: list[str], new: list[str]) -> bool:
    """A correction or a new last name keeps the first or the last name (or
    a spelling of it): "Jon Smith" to "John Smith", "Jane Doe" to "Jane Roe"."""
    if not old or not new:
        return False
    return _similar(old[0], new[0]) or _similar(old[-1], new[-1])


def shares_no_name(person: Person, display_name: str) -> bool:
    """The word rule alone: the new name shares neither the first nor the last
    name (nor a spelling of them) with any name the person has now. What the
    owner-side prompt uses (0.86.0 release review, E3): it never reveals
    whether a name belongs to someone else in the portal."""
    new = _words(display_name)
    if not new:
        return False
    olds = [_words(n) for n in (person.display_name, person.legal_name or "") if _words(n)]
    return not any(_same_person_words(old, new) for old in olds)


def looks_like_another_person(person: Person, display_name: str, legal_name: str = "") -> bool:
    """Owner 2026-12-08: a requested rename that reads as a different person
    rather than a correction: the new name is already another person's in the
    portal, or it shares neither the first nor the last name (nor a spelling
    of them) with any name the person has now. Spelling fixes and married
    last names stay ordinary renames. For the board's flag only (it reads
    other people's names); the owner-side prompt uses ``shares_no_name``
    (release review E3). Internal: the caller checked the requester may
    change this name."""
    from community.services import name_key

    wanted = {name_key(n) for n in (display_name, legal_name) if name_key(n)}
    if not wanted:
        return False
    with system_access("rename: is this another person"):
        others = (
            Person.objects.filter(merged_into__isnull=True)
            .exclude(pk=person.pk)
            .values_list("display_name", "legal_name")
        )
        for display, legal in others:
            if wanted & {name_key(display), name_key(legal or "")}:
                return True
    new = _words(display_name)
    olds = [_words(n) for n in (person.display_name, person.legal_name or "") if _words(n)]
    return not any(_same_person_words(old, new) for old in olds)


def history(person: Person, user) -> list[PersonNameChange]:
    """The person's name changes, newest first, as ``user`` may see them."""
    return list(
        PersonNameChange.objects.for_user(user)
        .filter(person=person)
        .select_related("changed_by__person")
    )


def apply(
    person: Person,
    *,
    display_name: str,
    legal_name: str,
    reason: str,
    how: str,
    actor,
    change_request=None,
    request=None,
) -> PersonNameChange:
    """Record the change and set the new name (call inside the caller's
    checks). The old name stays in the history row."""
    from community.services import CommunityError, _audit, _user
    from core.locks import lock

    display, legal, why = clean(display_name, legal_name, reason)
    with transaction.atomic(), system_access("change a name"):
        lock(Person, person.pk)
        current = Person.objects.get(pk=person.pk)
        if current.display_name == display and current.legal_name == legal:
            raise CommunityError("That is already the name on record.")
        row = PersonNameChange.objects.create(
            person=current,
            old_display_name=current.display_name,
            old_legal_name=current.legal_name,
            new_display_name=display,
            new_legal_name=legal,
            reason=why,
            how=how,
            change_request=change_request,
            changed_by=_user(actor),
        )
        current.display_name, current.legal_name = display, legal
        current.save(update_fields=["display_name", "legal_name"])
        _audit(
            "person.name_changed",
            actor=actor,
            request=request,
            target=current,
            metadata={
                "person_id": current.pk,
                "how": how,
                "name_change_id": row.pk,
                **({"change_request_id": change_request.pk} if change_request else {}),
            },
        )
    person.display_name, person.legal_name = display, legal
    return row


def own_ownership(person: Person) -> Ownership | None:
    """The person's current ownership on an active account (the earliest), the
    one their own name change request is filed on; None when they are not an
    owner on the deed today."""
    with system_access("own name: the person's ownership"):
        return (
            Ownership.objects.active()
            .filter(open_account_q(), person=person)
            .select_related("account", "lot", "person")
            .order_by("start_date", "pk")
            .first()
        )


def pending_own_request(person: Person):
    """The person's own name change waiting for the board, or None."""
    from community.models import AccountChangeAction, AccountChangeRequest

    with system_access("own name: waiting request"):
        return (
            AccountChangeRequest.objects.filter(
                action=AccountChangeAction.RENAME_OWNER,
                ownership__person=person,
                state="pending",
            )
            .order_by("-created_at")
            .first()
        )


def request_own_name_change(
    person: Person,
    *,
    display_name: str,
    legal_name: str = "",
    reason: str,
    said_same_person: bool = False,
    actor,
    request=None,
):
    """The person asks the board to change their own name (0.88.0). Only
    their own: the actor's person is ``person``; only an owner on the deed
    today (household members and contacts ask the board). ``said_same_person``:
    they answered the "different person" prompt with "No, it's my name"."""
    from django.core.exceptions import PermissionDenied

    from community import services
    from community.models import AccountChangeAction

    if actor is SYSTEM or person.user_id is None or person.user_id != getattr(actor, "pk", None):
        raise PermissionDenied("name_change")
    ownership = own_ownership(person)
    if ownership is None:
        raise services.CommunityError(
            "Only an owner on the deed asks here. Send the board a message to correct your name."
        )
    if pending_own_request(person) is not None:
        raise services.CommunityError("A change to your name is already waiting for the board.")
    return services.request_account_change(
        ownership.account,
        action=AccountChangeAction.RENAME_OWNER,
        ownership=ownership,
        name=display_name,
        legal_name=legal_name,
        reason=reason,
        name_looks_different=said_same_person,
        actor=actor,
        request=request,
    )


def shares_a_home(actor, person: Person) -> bool:
    """Whether ``actor`` owns (or is on the account of) a home ``person``
    owns today: a co-owner's name is the actor's own matter."""
    with system_access("co-owner check"):
        lots = set(
            Ownership.objects.active().filter(person=person).values_list("lot_id", flat=True)
        )
    return bool(lots) and conflicts.party_to_lots(actor, lots)


def own_name_refusal(actor, person: Person) -> str:
    """Why this board member may not change ``person``'s name from the board
    side, or "" (shown on the page before the form)."""
    if actor is SYSTEM:
        return ""
    if roles_for(actor).person_id == person.pk:
        return "This is your own name: ask from My profile (Change my name)."
    if conflicts.own_matter(actor, person) or shares_a_home(actor, person):
        return "You share a home with this person, so another board member changes their name."
    return ""


def board_change_name(
    person: Person,
    *,
    display_name: str,
    legal_name: str = "",
    reason: str,
    actor,
    request=None,
) -> PersonNameChange:
    """A board member changes someone's name from the person's page: with a
    reason and a fresh passkey or app check; never on their own matter. The
    person and the board are told."""
    from community.services import (
        CommunityError,
        _authorize,
        _board_notice,
        _refuse_read_only,
        _refuse_staff_change_without_fresh,
        _staff_change_notice,
    )

    _authorize(actor, "person.manage")
    _refuse_read_only(actor)
    refusal = own_name_refusal(actor, person)
    if refusal:
        conflicts.refuse(
            actor,
            person,
            area="person_name",
            action="change",
            request=request,
            error=CommunityError,
            message=refusal,
        )
    by_staff = _refuse_staff_change_without_fresh(actor, person.pk, request)
    with transaction.atomic():
        row = apply(
            person,
            display_name=display_name,
            legal_name=legal_name,
            reason=reason,
            how=NameChangeHow.BOARD,
            actor=actor,
            request=request,
        )
        _board_notice("owner_name_changed")
    if by_staff:
        _staff_change_notice(person, "name", "changed", actor=actor, request=request)
    return row
