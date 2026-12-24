"""Who emailed a paper ARC form (D-ARC-SENDER, owner 2026-12-24): "sent in by
the requester, a homeowner or an unknown email address", shown to the person
who checks the form.

Every kind is a legitimate way to send a form in: an owner often collects the
signatures, and a neighbor may have no address on file. So this only words a
note; it never blocks, accepts or counts anything, and nothing is stored or
logged (the address stays on the email). It is worked out when the page is
shown, from the records of that day, and only while the form waits.

A From address can be written by anyone. One the receiving mail server did not
confirm (``InboundEmail.auth``) is matched to nobody and reads as unknown.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from core import policy
from core.scoping import system_access

REQUESTER = "requester"
HOMEOWNER = "homeowner"
KNOWN = "known"  # on the association's records, not a homeowner
UNKNOWN = "unknown"

MAX_PEOPLE = 4  # people sharing one address, named on the note

# What the address's person is when they own no home, the closest first.
_STAFF = (
    (policy.BOARD, "a board member"),
    (policy.MANAGER, "the community manager"),
    (policy.ARC_REVIEWER, "an ARC reviewer"),
    (policy.AUDITOR, "an auditor"),
    (policy.SYSADMIN, "a system administrator"),
)

LOOK_FORM = {
    REQUESTER: "Owners often collect their neighbors' signatures. Check that each name and "
    "signature is the neighbor's own.",
    HOMEOWNER: "Check that the name and signature on the form match the neighbor.",
    KNOWN: "Check that the name and signature on the form match the neighbor.",
    UNKNOWN: "A neighbor may have no email address on file, or someone may have sent it for "
    "them. Check that the name and signature on the form match the neighbor.",
}
LOOK_APPLICATION = "Check that an owner of the home filled in and signed the application."


@dataclass(frozen=True)
class SenderNote:
    kind: str
    headline: str  # "Sent in by the requester"
    who: str  # who that is, or why it is not known
    look: str  # what to look at

    @property
    def stands_out(self) -> bool:
        return self.kind in (REQUESTER, UNKNOWN)


def for_request(email, req, asked_lot_ids: Collection[int]) -> SenderNote:
    """The note for a form filed on ``req``; ``asked_lot_ids``: the homes
    on its list of neighbors to acknowledge it."""
    return _note(
        email,
        home_id=req.lot_id,
        applicant_id=req.applicant_id,
        asked=frozenset(asked_lot_ids),
        home_words="the home making the request",
        look=LOOK_FORM,
    )


def for_application(email, lot_id: int) -> SenderNote:
    """The note for a blank paper application printed for the home ``lot_id``."""
    return _note(
        email,
        home_id=lot_id,
        applicant_id=None,
        asked=None,
        home_words="the home it was printed for",
        look=dict.fromkeys(LOOK_FORM, LOOK_APPLICATION),
    )


def _note(email, *, home_id, applicant_id, asked, home_words, look) -> SenderNote:
    from comms import inbox
    from comms.models import InboxAuth

    if email.auth != InboxAuth.CHECKED:
        return SenderNote(
            UNKNOWN,
            "Sent in from an unknown email address",
            f"The email gives {email.sender_address or 'no address'}, but the mail server could "
            f"not confirm it really came from there. {email.auth_reason}.",
            look[UNKNOWN],
        )
    people = inbox.people_for_address(email.sender_address)
    if not people:
        return SenderNote(
            UNKNOWN,
            "Sent in from an unknown email address",
            f"{email.sender_address or 'The sender'} is not on file for anyone in the community.",
            look[UNKNOWN],
        )
    found = [_describe(p, home_id, applicant_id, asked, home_words) for p in people]
    # An address may be shared: the kind that asks for the closest look leads.
    found.sort(key=lambda row: (REQUESTER, HOMEOWNER, KNOWN).index(row[0]))
    kind, role, _words = found[0]
    headline = {
        REQUESTER: "Sent in by the requester",
        HOMEOWNER: "Sent in by a homeowner",
    }.get(kind, f"Sent in by {role}")
    who = " or ".join(words for _kind, _role, words in found[:MAX_PEOPLE])
    if len(found) > MAX_PEOPLE:
        who += " or someone else"
    if len(found) > 1:
        who += " (they share this address)"
    return SenderNote(kind, headline, f"{who}.", look[kind])


def _describe(person, home_id, applicant_id, asked, home_words) -> tuple[str, str, str]:
    """``(kind, role, words)`` for one person the address belongs to today."""
    # The records, not the login's powers: a held-back board member is still one.
    roles = policy._roles_of_person(person, None, user_id=None)
    name = person.display_name
    owned = roles.owned_lot_ids
    if home_id in owned:
        return REQUESTER, "", f"{name}, owner of {_home(home_id)}, {home_words}"
    if applicant_id is not None and person.pk == applicant_id:
        return REQUESTER, "", f"{name}, who made the request"
    contacts = (
        (roles.authorized_lot_ids, "a household member"),
        (roles.tenant_lot_ids, "a tenant"),
        (roles.account_lot_ids, "an account contact"),
    )
    # Someone who lives at the requesting home, whatever else they own.
    for lots, role in contacts:
        if home_id in lots:
            return KNOWN, role, f"{name}, {role} at {_home(home_id)}, {home_words}"
    if owned:
        listed = sorted(owned & asked) if asked else []
        homes = " and ".join(_home(lot_id) for lot_id in listed or [min(owned)])
        words = f"{name}, owner of {homes}"
        if listed:
            words += ", on this request's list of neighbors"
        elif asked is not None:
            words += ", not on this request's list of neighbors"
        else:
            words += f", not an owner of {home_words}"
        return HOMEOWNER, "", words
    for lots, role in contacts:
        if lots:
            return KNOWN, role, f"{name}, {role} at {_home(min(lots))}"
    for group, role in _STAFF:
        if group in roles.groups:
            return KNOWN, role, f"{name}, {role}"
    if roles.former_periods:
        lots = {lot_id for lot_id, _start, _end in roles.former_periods}
        at = home_id if home_id in lots else min(lots)
        words = f"{name}, a previous owner of {_home(at)}"
        return KNOWN, "a previous owner", f"{words}, {home_words}" if at == home_id else words
    role = "someone on the association's records"
    return KNOWN, role, f"{name}, who owns no home here today"


def _home(lot_id: int) -> str:
    from community.models import Lot

    with system_access("arc paper sender home"):
        return Lot.objects.get(pk=lot_id).label
