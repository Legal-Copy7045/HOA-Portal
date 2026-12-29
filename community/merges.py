"""Merge duplicate people (D-MERGE, owner 2026-12-02).

The owner's rule: "if there's no login or history, merge immediately (likely
created a dupe by accident). If it's got history, then second board member."

* **At once**: the duplicate has no sign-in (no login at all, even a locked
  one) and no history (:func:`history`). One board member with a fresh
  passkey or authenticator check merges it. Only its contact details can
  move, since it has nothing else.
* **Second board member**: anything else. One board member proposes, a
  different board member approves (both fresh-checked), by default at every
  security level (its approval rule, ``core.approval_rules``, D181); in
  initial setup mode one board member with a fresh check completes it alone,
  recorded as approved alone
  (D112, ``core.setup_mode``).
* Never on a record the board member is party to (it is them, or they share
  a home with either record: own matters, D65), never two records that both
  have an active sign-in (merging two accounts was never asked for: lock one
  first), and the record with the sign-in is always the one kept.

What moves to the keeper: open ownerships (with their original deed start,
so the keeper's era and own-matter checks match), account memberships,
board seats, offices, roles and committee memberships (ended on the
duplicate, opened on the keeper "merged from a duplicate record"), open
account change requests naming the duplicate, and contact details only where
the keeper has none (the keeper wins; an email address never goes onto a
record with a sign-in). Everything append-only (ledger, votes, signatures,
letters, audit) stays on the duplicate, which becomes "merged into" the
keeper: hidden from lists and pickers, its page opens the keeper's, and its
history page reads its records.

Every merge and undo is an append-only ``PersonMerge`` listing exactly what
moved (ids and field names, no personal data), so an undo moves back exactly
that, by new records. An undo follows the merge's rule. Audited with ids
only.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field

from django.apps import apps
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from community.models import (
    AccountChangeRequest,
    AccountChangeState,
    AccountContact,
    BoardSeat,
    BoardSeatNomination,
    ContactMethod,
    ContactMethodKind,
    ContactProfile,
    MergeAction,
    MergeHow,
    OfficeHolding,
    Ownership,
    Person,
    PersonMerge,
    PersonMergeProposal,
    RoleAssignment,
    SeatEndReason,
    today,
)
from core import conflicts
from core.policy import SYSTEM, invalidate_roles, require, roles_for
from core.scoping import system_access

logger = logging.getLogger(__name__)

PERMISSION = "person.merge"
MERGED_CITATION = "Merged from a duplicate record"
RESTORED_CITATION = "Restored by undoing a merge"
# Contact details, copied (not moved) and never history in themselves; the
# waiting/decided merge proposals are this feature's own bookkeeping.
NOT_HISTORY = frozenset(
    {"community.ContactMethod", "community.ContactProfile", "community.PersonMergeProposal"}
)
# Audit events about a person that are not history: adding the record and
# editing its contact details (and this feature's own refusals/proposals).
AUDIT_NOT_HISTORY = frozenset(
    {
        "person.recorded",
        "person.merge_proposed",
        "person.merge_decided",
        "person.merge_refused",
        "policy.own_matter_refused",
    }
)
MAILING_FIELDS = (
    "mail_street",
    "mail_unit",
    "mail_city",
    "mail_state",
    "mail_zip",
    "mailing_address",
)


class MergeError(ValueError):
    """A refusal; the message is safe to show."""


class MergeFreshCheckNeeded(MergeError):
    """A fresh passkey or authenticator check is needed first."""


# --- Reading ---------------------------------------------------------------------------


def _label(model) -> str:
    return model._meta.label


def _person_models():
    """(model, field name) of every concrete relation to Person outside the
    contact details: each row is history."""
    out = []
    for model in apps.get_models():
        if model.__name__.startswith("Historical") or _label(model) in NOT_HISTORY:
            continue
        for f in model._meta.get_fields():
            if (
                getattr(f, "is_relation", False)
                and getattr(f, "concrete", False)
                and f.related_model is Person
            ):
                out.append((model, f.name))
    return out


def history(person: Person) -> list[tuple[str, int]]:
    """What makes ``person`` a record "with history" (owner's rule), as
    (what, how many). Empty means no history. Concretely, any of:

    * a row in any table that refers to the person (every model with a
      foreign key or many-to-many to Person, found at run time so a new
      table counts by default): ownerships and account memberships past or
      present, board seats, offices, roles, committee memberships, nominations,
      invitations, name changes, ARC requests, owner requests and records
      requests, violation responses, votes, ballots, proxies, signatures and
      acknowledgments, check signatures, autopay and payments, emails sent or
      bounced, letters signed, RSVPs, volunteer sign-ups, reimbursement
      claims, tasks, an earlier merge, and the record being the keeper of
      another merge;
    * a paper mailing that named the person;
    * an audit event about the person other than adding the record or
      editing its contact details.

    Contact details (emails, phones, the mailing address) are not history:
    they are copied to the keeper where it has none.
    """
    found: list[tuple[str, int]] = []
    with system_access("merge: history"):
        for model, name in _person_models():
            count = model._base_manager.filter(**{name: person}).count()
            if count:
                found.append((str(model._meta.verbose_name_plural), count))
        mailing = apps.get_model("comms", "Mailing")
        letters = mailing._base_manager.filter(groups__contains=[{"people": [person.pk]}]).count()
        if letters:
            found.append(("paper mailings", letters))
        event = apps.get_model("audit", "AuditEvent")
        events = (
            event._base_manager.filter(
                Q(target_type="community.person", target_id=str(person.pk))
                | Q(metadata__person_id=person.pk)
            )
            .exclude(action__in=AUDIT_NOT_HISTORY)
            .exclude(action__startswith="contact.")
            .count()
        )
        if events:
            found.append(("audit events", events))
    return found


def _has_active_login(person: Person) -> bool:
    if not person.user_id:
        return False
    with system_access("merge: login"):
        return bool(type(person).objects.filter(pk=person.pk, user__is_active=True).exists())


def _get(pk) -> Person:
    with system_access("merge: person"):
        return Person.objects.select_related("user").get(pk=pk)


def structural_refusal(dup: Person, keeper: Person) -> str:
    """Why these two records cannot be merged (dup into keeper) at all, or ""."""
    if dup.pk == keeper.pk:
        return "Choose a different record: a record cannot be merged into itself."
    if dup.merged_into_id or keeper.merged_into_id:
        return "One of these records is already merged into another. Open the kept record."
    with system_access("merge: chain"):
        if Person.objects.filter(merged_into=dup).exists():
            return (
                "Other records are already merged into this one. Merge the other way: keep "
                "this record and merge the other one into it."
            )
    dup_login, keeper_login = _has_active_login(dup), _has_active_login(keeper)
    if dup_login and keeper_login:
        return (
            "Both records have a sign-in, and merging two accounts is not offered. Ask the "
            "sysadmin to lock the sign-in that should not be kept, then merge."
        )
    if dup_login:
        return (
            "The record with the sign-in must be the one kept. Merge the other way: keep "
            "this record's sign-in and merge the other record into it."
        )
    with system_access("merge: waiting"):
        if PersonMergeProposal.objects.filter(
            Q(duplicate=dup) | Q(keeper=dup) | Q(duplicate=keeper), outcome=""
        ).exists():
            return "A merge of one of these records is already waiting for a second board member."
    return _elected_refusal(dup)


def _elected_refusal(dup: Person) -> str:
    """A candidate keeps their record until the seat is recorded: merged away, the seat would
    go to the hidden record and the person elected would get no board access."""
    from governance import services as governance

    with system_access("merge: election"):
        stands = governance.stands_in_open_election(dup.pk)
        waiting = BoardSeatNomination.objects.filter(person=dup, outcome="").exists()
    if stands or waiting:
        return (
            "The record to merge away is a candidate in an election, or waits for a board seat. "
            "Merge once the results are certified and the seat is recorded, or keep this record "
            "and merge the other one into it."
        )
    return ""


def needs_second(dup: Person) -> bool:
    """A second board member unless the duplicate has no login at all and no
    history (the owner's rule)."""
    return bool(dup.user_id) or bool(history(dup))


def _moved_ties(merge) -> tuple[set[int], set[int]]:
    """(lot ids, account ids) of the ownerships and account memberships a
    merge moved, both the duplicate's ended rows and the keeper's new ones
    (an undo moves them back)."""
    lots: set[int] = set()
    accounts: set[int] = set()
    if merge is None:
        return lots, accounts
    owner_ids, contact_ids = set(), set()
    for item in merge.moved or []:
        ids = {item.get("from"), item.get("to")} - {None}
        if item.get("kind") == "ownership":
            owner_ids |= ids
        elif item.get("kind") == "contact":
            contact_ids |= ids
    with system_access("merge: moved homes"):
        for lot_id, account_id in Ownership.objects.filter(pk__in=owner_ids).values_list(
            "lot_id", "account_id"
        ):
            lots.add(lot_id)
            if account_id:
                accounts.add(account_id)
        for lot_id, account_id in AccountContact.objects.filter(pk__in=contact_ids).values_list(
            "account__lot_id", "account_id"
        ):
            lots.add(lot_id)
            accounts.add(account_id)
    return lots, accounts


def party_refusal(actor, *people: Person, merge=None, asked: bool = False) -> str:
    """Why ``actor`` may not merge these records (one is them, or they share
    a home with one: owner, account contact of any kind, tenant or household,
    own matters D65), or "". ``merge`` is the merge an undo reverses: the
    homes it moved count too. ``asked``: for a page, what a sign-in check can't help
    (the sole board member's own household only waits for one, D177, #556)."""
    from core import sole_board

    if actor is SYSTEM:
        return ""
    mine = roles_for(actor).person_id
    for person in people:
        if mine is not None and mine == person.pk:
            return "This is your own record: another board member merges it."
        if conflicts.own_matter(actor, person) or conflicts.shares_a_home(actor, person):
            if asked and sole_board.applies(actor):
                continue
            return "You share a home with this person, so another board member merges it."
    lots, accounts = _moved_ties(merge)
    if conflicts.party_to_lots(actor, lots) or accounts & conflicts.deed_account_ids(actor):
        return "This merge moved your own home's records, so another board member undoes it."
    return ""


def _refuse_party(actor, request, *people: Person, merge=None) -> None:
    words = party_refusal(actor, *people, merge=merge)
    if words:
        conflicts.audit_refusal(actor, people[0], area="person_merge", request=request)
        if not party_refusal(actor, *people, merge=merge, asked=True):
            from core import fresh_resume, sole_board

            offered = fresh_resume.offer(sole_board.fresh_needed_words(), request=request)
            words = f"{words} {offered}"
        raise MergeError(words)
    if actor is not None and actor is not SYSTEM:
        for person in people:  # the sole board member's own household (D177)
            conflicts.record_own_step(
                actor, person, area="person_merge", action="party", request=request,
                household=True,
            )  # fmt: skip


def _refuse(actor, request, dup, keeper, words: str, reason: str) -> None:
    from audit.services import record_event

    record_event(
        "person.merge_refused",
        actor=None if actor is SYSTEM else actor,
        request=request,
        outcome="denied",
        metadata={"duplicate_id": dup.pk, "keeper_id": keeper.pk, "reason": reason},
    )
    raise MergeError(words)


def _require_fresh(actor, request) -> None:
    """Every merge step needs a fresh passkey or authenticator check (D168,
    as for granting a seat or a role). ``request`` None is trusted server
    code."""
    if actor is SYSTEM:
        return
    from core import approval_rules, fresh_mfa

    if approval_rules.fresh_on(RULE):
        fresh_mfa.require(
            request, error=MergeFreshCheckNeeded, seconds=approval_rules.fresh_seconds(RULE)
        )


RULE = "community.person_merge"  # its approval rule (D181, core.approval_rules)


# --- The plan shown before confirming ---------------------------------------------------


@dataclass
class Plan:
    dup: Person
    keeper: Person
    refusal: str = ""
    needs_second: bool = True
    history: list = field(default_factory=list)
    moves: list = field(default_factory=list)  # sentences
    contacts: list = field(default_factory=list)  # (what, keeper value, duplicate value, copied)
    stays: list = field(default_factory=list)


def _open(qs, end="end_date"):
    return qs.filter(Q(**{f"{end}__isnull": True}) | Q(**{f"{end}__gt": today()}))


def _contact_rows(dup: Person, keeper: Person) -> list[tuple[str, str, str, bool]]:
    keeper_login = bool(keeper.user_id)
    rows = [
        (
            "Email on the record",
            keeper.email,
            dup.email,
            bool(dup.email and not keeper.email and not keeper_login),
        )
    ]
    with system_access("merge: contacts"):
        theirs = list(ContactMethod.objects.filter(person=dup).order_by("pk"))
        mine = {_norm(m.value) for m in ContactMethod.objects.filter(person=keeper)}
        for m in theirs:
            if m.kind == ContactMethodKind.EMAIL and keeper_login:
                copied = False
            else:
                copied = _norm(m.value) not in mine
            rows.append((m.get_kind_display(), "", m.value, copied))
        kp = ContactProfile.objects.filter(person=keeper).first()
        dp = ContactProfile.objects.filter(person=dup).first()
    dup_mail = _mailing(dp)
    keeper_mail = _mailing(kp)
    if dup_mail or keeper_mail:
        rows.append(("Mailing address", keeper_mail, dup_mail, bool(dup_mail and not keeper_mail)))
    return rows


def _mailing(profile) -> str:
    if profile is None:
        return ""
    if profile.mail_street:
        parts = [profile.mail_street, profile.mail_unit, profile.mail_city, profile.mail_state]
        return ", ".join(p for p in parts if p) + (
            f" {profile.mail_zip}" if profile.mail_zip else ""
        )
    return (profile.mailing_address or "").strip()


def _norm(value: str) -> str:
    return "".join((value or "").split()).casefold()


def plan(dup: Person, keeper: Person, actor=None) -> Plan:
    """What a merge of ``dup`` into ``keeper`` would do now (for the confirm
    page; the merge itself works it out again when it runs)."""
    out = Plan(dup=dup, keeper=keeper)
    out.refusal = structural_refusal(dup, keeper) or (
        party_refusal(actor, dup, keeper, asked=True) if actor is not None else ""
    )
    out.history = history(dup)
    out.needs_second = bool(dup.user_id) or bool(out.history)
    with system_access("merge: plan"):
        for o in _open(Ownership.objects.filter(person=dup)).select_related("lot"):
            out.moves.append(
                f"Owner of {o.lot.label} (on the deed since {o.start_date:%b %-d, %Y})"
            )
        for c in _open(AccountContact.objects.filter(person=dup)).select_related("account__lot"):
            out.moves.append(f"{c.get_kind_display()} on the account of {c.account.lot.label}")
        for _s in _open(BoardSeat.objects.filter(person=dup), "ended_on"):
            out.moves.append("Board seat")
        for h in _open(OfficeHolding.objects.filter(person=dup)):
            out.moves.append(f"Office: {h.get_office_display()}")
        for r in _open(RoleAssignment.objects.filter(person=dup)):
            out.moves.append(f"Role: {r.get_role_display()}")
        membership = apps.get_model("governance", "CommitteeMembership")
        for m in membership.objects.filter(person=dup, end_date__isnull=True).select_related(
            "committee"
        ):
            out.moves.append(f"Committee: {m.committee.name}")
        waiting = AccountChangeRequest.objects.filter(
            person=dup, state=AccountChangeState.PENDING
        ).count()
        if waiting:
            out.moves.append(f"{waiting} account change request(s) waiting for the board")
    out.contacts = _contact_rows(dup, keeper)
    out.stays = [
        "Ledger entries, payments and statements",
        "Votes, ballots, proxies, signatures and acknowledgments",
        "Letters, emails and paper mail already sent",
        "Requests already decided, ARC and violation records",
        "Ended ownerships, seats, offices and roles",
        "The audit log",
    ]
    return out


# --- Moving --------------------------------------------------------------------------------


def _iso(day) -> str | None:
    return day.isoformat() if day else None


def _until(item: dict, start) -> datetime.date | None:
    """The ending the duplicate's record already had when it was merged (its own row now
    ends on the merge day); never before the restored record's start."""
    if not item.get("until"):
        return None
    return max(datetime.date.fromisoformat(item["until"]), start)


def _gaps(rows, begins, until, *, first="start_date", last="end_date") -> list[tuple]:
    """When, from ``begins`` to ``until`` (None: open), none of the keeper's own ``rows``
    runs: the duplicate's record goes on there, before one that starts later as well as
    after one that ends sooner (#560)."""
    held = [(max(getattr(r, first), begins), getattr(r, last)) for r in _open(rows, last)]
    out, at = [], begins
    for start, end in sorted(held, key=lambda x: x[0]):
        if until is not None and start >= until:
            break
        if start > at:
            out.append((at, start))
        if end is None:
            return out
        at = max(at, end)
    if until is None or at < until:
        out.append((at, until))
    return out


def _made(rows, last="end_date") -> dict:
    """What the merge notes of the keeper's new ``rows``: their ids, and the ends it gave
    them, so an undo can tell an end recorded since from one the merge itself set."""
    return {
        "to": rows[0].pk if rows else None,
        "more": [r.pk for r in rows[1:]],
        "ends": [_iso(getattr(r, last)) for r in rows],
    }


def _passed(item, on) -> bool:
    return bool(item.get("until")) and item["until"] <= _iso(on)


def _take_back(model, item, on, *, first="start_date", last="end_date", **more):
    """End the keeper's rows of one merge ``item``. Returns the periods to give back, each
    as the row whose end was changed since the merge and closes it (None when it lasts as
    the duplicate's own did) and its first day; none when there is nothing left to give
    back: the board ended them, or their planned end has passed."""
    if not item["to"]:  # the keeper's own record covered it all
        return [] if _passed(item, on) else [(None, on)]
    made = {r.pk: r for r in model.objects.filter(pk__in=[item["to"], *item.get("more", [])])}
    rows = [made[pk] for pk in (item["to"], *item.get("more", [])) if pk in made]
    ends = item.get("ends")
    changed = [r for i, r in enumerate(rows) if ends is None or _iso(getattr(r, last)) != ends[i]]
    going = [r for r in rows if getattr(r, last) is None or getattr(r, last) > on]
    if not going and (changed or _passed(item, on)):
        return []
    for r in going:
        model.objects.filter(pk=r.pk).update(**{last: max(on, getattr(r, first))}, **more)
    if not changed:
        return [(None, on)]
    # The board ended one of two early: the days up to the next stay ended, and the next
    # one goes back as a period of its own.
    # From today, unless the board ended an earlier one: those days stay ended too.
    stopped = any(r in changed and r not in going for r in rows)
    back, begins = [], None if stopped else on
    for n, r in enumerate(going):
        begins = begins or max(on, getattr(r, first))
        if r in changed or n == len(going) - 1:
            back.append((r if r in changed else None, begins))
            begins = None
    return back


def _create(model, **values):
    return model.objects.create(**values)


def _move_items(dup: Person, keeper: Person, actor) -> list[dict]:
    """End what the duplicate holds and open it on the keeper (inside the
    caller's transaction). Returns exactly what moved, by ids."""
    by = None if actor is SYSTEM else actor
    on = today()
    moved: list[dict] = []
    for o in list(_open(Ownership.objects.filter(person=dup)).order_by("pk")):
        end = max(on, o.start_date)
        keeper_rows = Ownership.objects.filter(person=keeper, lot_id=o.lot_id)
        # Aikido #21: only a row the keeper still holds makes a new one
        # needless. An ended row that overlaps the duplicate's period only
        # moves the new row's start to its end (periods never overlap), so
        # the keeper never loses the home's current ownership.
        # One whose own end is already recorded covers only until then: the
        # new row begins there when the duplicate's lasts longer.
        ended = keeper_rows.filter(end_date__gt=o.start_date).order_by("-end_date").first()
        still_holds = keeper_rows.filter(end_date__isnull=True).exists() or (
            ended is not None
            and ended.end_date > end
            and o.end_date is not None
            and o.end_date <= ended.end_date
        )
        new = None
        if not still_holds:
            new = _create(
                Ownership,
                person=keeper,
                lot_id=o.lot_id,
                account_id=o.account_id,
                ownership_type=o.ownership_type,
                start_date=max(o.start_date, ended.end_date) if ended else o.start_date,
                end_date=o.end_date,
                recorded_by=by,
            )
        Ownership.objects.filter(pk=o.pk).update(end_date=end)
        moved.append(
            {
                "kind": "ownership",
                "from": o.pk,
                "to": new.pk if new else None,
                "on": str(end),
                "until": _iso(o.end_date),
            }
        )
    for c in list(_open(AccountContact.objects.filter(person=dup)).order_by("pk")):
        start = max(on, c.start_date)
        AccountContact.objects.filter(pk=c.pk).update(end_date=start)
        theirs = AccountContact.objects.filter(person=keeper, account_id=c.account_id)
        new = [
            _create(
                AccountContact,
                account_id=c.account_id,
                person=keeper,
                kind=c.kind,
                start_date=begins,
                end_date=ends,
                recorded_by=by,
            )
            for begins, ends in _gaps(theirs, start, c.end_date)
        ]
        moved.append(
            {
                "kind": "contact",
                "from": c.pk,
                **_made(new),
                "until": _iso(c.end_date),
            }
        )
    for s in list(_open(BoardSeat.objects.filter(person=dup), "ended_on").order_by("pk")):
        start = max(on, s.term_start)
        BoardSeat.objects.filter(pk=s.pk).update(ended_on=start, end_reason=SeatEndReason.MERGED)
        # Review 0.84.0 L6: audited like any seat's end, so the sole board
        # member's 90-day guard (core.sole_board) sees it; "kept_by" names the
        # person the seat's holder is merged into (one's own duplicate is not
        # a colleague removed).
        _audit(
            "seat.ended",
            actor=by,
            request=None,
            target=s,
            metadata={
                "person_id": dup.pk,
                "kept_by": keeper.pk,
                "ended_on": start.isoformat(),
                "reason": SeatEndReason.MERGED,
            },
        )
        theirs = BoardSeat.objects.filter(person=keeper)
        new = [
            _create(
                BoardSeat,
                person=keeper,
                seat_type=s.seat_type,
                term_start=begins,
                term_end=s.term_end if s.term_end is None or s.term_end >= begins else None,
                # An ending already recorded for a later day stays recorded.
                ended_on=ends,
                end_reason=(s.end_reason if ends == s.ended_on else SeatEndReason.MERGED)
                if ends
                else "",
                citation=MERGED_CITATION,
                recorded_by=by,
            )
            for begins, ends in _gaps(
                theirs, start, s.ended_on, first="term_start", last="ended_on"
            )
        ]
        moved.append(
            {
                "kind": "seat",
                "from": s.pk,
                **_made(new, "ended_on"),
                "until": _iso(s.ended_on),
                "why": s.end_reason,
            }
        )
    for h in list(_open(OfficeHolding.objects.filter(person=dup)).order_by("pk")):
        start = max(on, h.start_date)
        OfficeHolding.objects.filter(pk=h.pk).update(end_date=start)
        new = _create(
            OfficeHolding,
            person=keeper,
            office=h.office,
            start_date=start,
            end_date=h.end_date,
            recorded_by=by,
        )
        moved.append({"kind": "office", "from": h.pk, "to": new.pk})
    for r in list(_open(RoleAssignment.objects.filter(person=dup)).order_by("pk")):
        start = max(on, r.start_date)
        RoleAssignment.objects.filter(pk=r.pk).update(end_date=start)
        theirs = RoleAssignment.objects.filter(person=keeper, role=r.role)
        new = [
            _create(
                RoleAssignment,
                person=keeper,
                role=r.role,
                start_date=begins,
                end_date=ends,
                appointed_by=r.appointed_by,
                citation=MERGED_CITATION,
                granted_by=by,
            )
            for begins, ends in _gaps(theirs, start, r.end_date)
        ]
        moved.append(
            {
                "kind": "role",
                "from": r.pk,
                **_made(new),
                "until": _iso(r.end_date),
            }
        )
    from governance import services as governance

    for old, new in governance.move_memberships_for_merge(
        from_person_id=dup.pk, to_person_id=keeper.pk, on=on, actor=actor
    ):
        moved.append({"kind": "committee", "from": old, "to": new})
    for req in AccountChangeRequest.objects.filter(person=dup, state=AccountChangeState.PENDING):
        AccountChangeRequest.objects.filter(pk=req.pk).update(person=keeper)
        moved.append({"kind": "change_request", "from": req.pk, "to": req.pk})
    moved.extend(_copy_contacts(dup, keeper))
    return moved


def _reset_email_choice(person: Person) -> None:
    """Release review EXP-001 (D-NOLOGIN): a no-login person's email choice
    never carries over to an email on record that changes by a merge or its
    undo; they get mail until the board records a new request."""
    from community.services import _reset_email_choice_on_new_address

    if not person.user_id:
        _reset_email_choice_on_new_address(person)


def _copy_contacts(dup: Person, keeper: Person) -> list[dict]:
    """Contact details only where the keeper has none (the keeper wins). An
    email address never goes onto a record with a sign-in (it would reach
    that login's security notices)."""
    from community.services import _sync_profile_phone

    moved: list[dict] = []
    if dup.email and not keeper.email and not keeper.user_id:
        Person.objects.filter(pk=keeper.pk).update(email=dup.email)
        _reset_email_choice(keeper)
        moved.append({"kind": "person_email"})
    mine = {_norm(m.value) for m in ContactMethod.objects.filter(person=keeper)}
    for m in ContactMethod.objects.filter(person=dup).order_by("pk"):
        if m.kind == ContactMethodKind.EMAIL and keeper.user_id:
            continue
        if _norm(m.value) in mine:
            continue
        new = ContactMethod.objects.create(
            person=keeper, kind=m.kind, label=m.label, value=m.value, phone_type=m.phone_type
        )
        mine.add(_norm(m.value))
        moved.append({"kind": "contact_method", "from": m.pk, "to": new.pk})
    _sync_profile_phone(keeper.pk)
    dp = ContactProfile.objects.filter(person=dup).first()
    kp = ContactProfile.objects.filter(person=keeper).first()
    # "Mail to my home" is a choice of the record kept, as much as a typed address.
    if _mailing(dp) and not _mailing(kp) and not (kp and kp.mail_to_home):
        if kp is None:
            kp = ContactProfile.objects.create(person=keeper)
        before, before_lot = kp.mail_to_home, kp.mail_lot_id
        for name in MAILING_FIELDS:
            setattr(kp, name, getattr(dp, name))
        kp.mail_to_home = dp.mail_to_home
        # The home "Same as my home's address" means goes with it (Aikido #59).
        kp.mail_lot_id = dp.mail_lot_id
        kp.save(update_fields=[*MAILING_FIELDS, "mail_to_home", "mail_lot", "updated_at"])
        moved.append({"kind": "mailing", "before_to_home": before, "before_mail_lot": before_lot})
    return moved


def _refresh_closings(dup: Person, keeper: Person, actor, request) -> None:
    """The closing dates of the homes' accounts follow the moved ownerships."""
    from community.services import refresh_account_closings

    # Held now, or ended by the merge itself (today, or on the day they begin).
    ids = set(
        Ownership.objects.filter(person__in=[dup, keeper])
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today()))
        .values_list("account_id", flat=True)
    )
    refresh_account_closings(ids, actor=actor, request=request)


def _move_back(merge: PersonMerge, actor) -> list[dict]:
    """Undo exactly what ``merge`` moved, by new records: what the keeper
    still holds from the merge goes back to the duplicate; anything since
    ended or changed on the keeper stays as it is."""
    by = None if actor is SYSTEM else actor
    dup, keeper = merge.duplicate, merge.keeper
    on = today()
    back: list[dict] = []
    for item in merge.moved:
        kind, old, new = item.get("kind"), item.get("from"), item.get("to")
        if kind == "ownership":
            o = Ownership.objects.get(pk=old)
            still, planned = True, None
            begins = max(o.end_date or on, o.start_date)  # the day the merge ended it
            if new:
                row = Ownership.objects.get(pk=new)
                still = row.end_date is None or row.end_date > on
                if still:
                    planned = row.end_date  # a sale already recorded ahead stays
                    Ownership.objects.filter(pk=new).update(end_date=max(on, row.start_date))
            else:
                held = _open(Ownership.objects.filter(person=keeper, lot_id=o.lot_id))
                row = held.order_by("-start_date").first()
                still = row is not None
                # Beside the co-owner they were: a sale on record ends both.
                # So does the ending the duplicate's own record already had.
                ends = [row.end_date if row else None, _until(item, begins)]
                planned = min((d for d in ends if d), default=None)
            if still:
                restored = _create(
                    Ownership,
                    person=dup,
                    lot_id=o.lot_id,
                    account_id=o.account_id,
                    ownership_type=o.ownership_type,
                    start_date=begins,
                    end_date=planned,
                    recorded_by=by,
                )
                back.append({"kind": kind, "from": new, "to": restored.pk})
        elif kind == "contact":
            c = AccountContact.objects.get(pk=old)
            for changed, begins in _take_back(AccountContact, item, on):
                start = max(begins, c.end_date or on)
                planned = changed.end_date if changed else _until(item, start)
                restored = _create(
                    AccountContact,
                    account_id=c.account_id,
                    person=dup,
                    kind=c.kind,
                    start_date=start,
                    end_date=planned,
                    recorded_by=by,
                )
                back.append({"kind": kind, "from": new, "to": restored.pk})
        elif kind == "seat":
            s = BoardSeat.objects.get(pk=old)
            seat = {"first": "term_start", "last": "ended_on"}
            last_made = (item.get("more") or [new])[-1]
            why_now = (
                BoardSeat.objects.filter(pk=last_made, ended_on=item.get("until"))
                .values_list("end_reason", flat=True)
                .first()
            )
            for changed, begins in _take_back(
                BoardSeat, item, on, **seat, end_reason=SeatEndReason.MERGED
            ):
                # Never before the seat's own start, and with the ending the keeper's
                # record carries (one recorded since the merge included).
                start = max(begins, s.term_start)
                # So does a reason the board changed since, the day being the same (#590):
                # the reason of another day is not this ending's.
                ended, why = _until(item, start), why_now or item.get("why", "")
                if changed:
                    ended, why = changed.ended_on, changed.end_reason
                restored = _create(
                    BoardSeat,
                    person=dup,
                    seat_type=s.seat_type,
                    term_start=start,
                    term_end=s.term_end if s.term_end is None or s.term_end >= start else None,
                    ended_on=ended,
                    end_reason=(why or SeatEndReason.MERGED) if ended else "",
                    citation=RESTORED_CITATION,
                    recorded_by=by,
                )
                back.append({"kind": kind, "from": new, "to": restored.pk})
        elif kind == "office":
            h = OfficeHolding.objects.get(pk=old)
            if not _open(OfficeHolding.objects.filter(pk=new)).exists():
                continue
            row = OfficeHolding.objects.get(pk=new)
            OfficeHolding.objects.filter(pk=new).update(end_date=max(on, row.start_date))
            restored = _create(
                OfficeHolding,
                person=dup,
                office=h.office,
                start_date=max(on, h.start_date),
                end_date=row.end_date,
                recorded_by=by,
            )
            back.append({"kind": kind, "from": new, "to": restored.pk})
        elif kind == "role":
            r = RoleAssignment.objects.get(pk=old)
            for changed, begins in _take_back(RoleAssignment, item, on):
                start = max(begins, r.start_date)
                restored = _create(
                    RoleAssignment,
                    person=dup,
                    role=r.role,
                    start_date=start,
                    end_date=changed.end_date if changed else _until(item, start),
                    appointed_by=r.appointed_by,
                    citation=RESTORED_CITATION,
                    granted_by=by,
                )
                back.append({"kind": kind, "from": new, "to": restored.pk})
        elif kind == "committee":
            if not new:
                continue
            from governance import services as governance

            for was, now in governance.move_memberships_for_merge(
                from_person_id=keeper.pk,
                to_person_id=dup.pk,
                on=on,
                actor=actor,
                only_ids=[new],
            ):
                back.append({"kind": kind, "from": was, "to": now})
        elif kind == "change_request":
            n = AccountChangeRequest.objects.filter(
                pk=old, person=keeper, state=AccountChangeState.PENDING
            ).update(person=dup)
            if n:
                back.append({"kind": kind, "from": old, "to": old})
        elif kind == "invitation":
            from accounts.services import close_moved_for_unmerge

            if close_moved_for_unmerge(old, keeper, actor=actor):
                back.append({"kind": kind, "from": old})
        elif kind == "person_email":
            n = Person.objects.filter(pk=keeper.pk, email=dup.email).update(email="")
            if n:
                _reset_email_choice(keeper)
                back.append({"kind": kind})
        elif kind == "contact_method":
            row = ContactMethod.objects.filter(pk=new, person=keeper).first()
            if row is not None:
                row.delete()  # through the model: the change history keeps a copy
                back.append({"kind": kind, "from": new})
        elif kind == "mailing":
            dp = ContactProfile.objects.filter(person=dup).first()
            kp = ContactProfile.objects.filter(person=keeper).first()
            if kp is not None and dp is not None and _mailing(kp) == _mailing(dp):
                for name in MAILING_FIELDS:
                    setattr(kp, name, "")
                kp.mail_to_home = item.get("before_to_home")
                kp.mail_lot_id = item.get("before_mail_lot")
                kp.save(update_fields=[*MAILING_FIELDS, "mail_to_home", "mail_lot", "updated_at"])
                back.append({"kind": kind})
    from community.services import _sync_profile_phone

    _sync_profile_phone(keeper.pk)
    return back


# --- Doing ---------------------------------------------------------------------------------


def _audit(action, *, actor, request, target, metadata) -> None:
    from community.services import _audit as community_audit

    community_audit(action, actor=actor, request=request, target=target, metadata=metadata)


def _board_notice(kind: str) -> None:
    from community.services import _board_notice as notice

    notice(kind)


def _tell_keeper(keeper: Person, moved: list[dict], actor, request) -> None:
    """A keeper with a sign-in is told when contact details were added to
    their record (as for any change by someone else, 0.59.0)."""
    if not keeper.user_id or not any(
        m["kind"] in ("contact_method", "mailing", "person_email") for m in moved
    ):
        return
    from community.services import _staff_change_notice

    try:
        _staff_change_notice(keeper, "merge", "changed", actor=actor, request=request)
    except Exception as exc:  # the merge stands; only the notice failed
        logger.warning("merge.keeper_not_told", extra={"exc_type": type(exc).__name__})


def _hold(*pks) -> None:
    """Both people's rows, in the order ``community.retention.run`` takes them, so the two
    wait for each other and neither is stopped half way (#560)."""
    list(Person.objects.select_for_update().filter(pk__in=pks).order_by("pk").values_list("pk"))


def _do_merge(dup_pk, keeper_pk, *, actor, request, how, proposal=None) -> PersonMerge:
    from core.locks import lock

    with transaction.atomic(), system_access("merge people"):
        lock(Person, *sorted([dup_pk, keeper_pk]))
        _hold(dup_pk, keeper_pk)
        dup, keeper = _get(dup_pk), _get(keeper_pk)
        words = (
            structural_refusal(dup, keeper)
            if proposal is None
            else _refusal_for_approval(dup, keeper, proposal)
        )
        if words:
            raise MergeError(words)
        second = needs_second(dup)
        if how == MergeHow.AT_ONCE and second:
            raise MergeError(
                "This record has a sign-in or history now: a second board member must approve "
                "the merge."
            )
        moved = _move_items(dup, keeper, actor)
        # Full review 1228 A1: no open invitation stays on the record merged away.
        from accounts.services import move_or_close_for_merge

        moved.extend(move_or_close_for_merge(dup, keeper, actor=actor, request=request))
        _refresh_closings(dup, keeper, actor, request)
        Person.objects.filter(pk=dup.pk).update(merged_into=keeper, merged_at=timezone.now())
        row = PersonMerge.objects.create(
            action=MergeAction.MERGE,
            duplicate=dup,
            keeper=keeper,
            how=how,
            needs_second=second or how != MergeHow.AT_ONCE,
            moved=moved,
            proposal=proposal,
            proposed_by=proposal.proposed_by if proposal else None,
            done_by=None if actor is SYSTEM else actor,
        )
        _audit(
            "person.merged",
            actor=actor,
            request=request,
            target=dup,
            metadata={
                "merge_id": row.pk,
                "duplicate_id": dup.pk,
                "keeper_id": keeper.pk,
                "how": how,
                "moved": len(moved),
                **({"proposal_id": proposal.pk} if proposal else {}),
            },
        )
        _board_notice("person_merged")
    invalidate_roles()
    _tell_keeper(keeper, moved, actor, request)
    return row


def _refusal_for_approval(dup, keeper, proposal) -> str:
    """At approval the waiting proposal itself is not a reason to refuse."""
    if dup.pk == keeper.pk or dup.merged_into_id or keeper.merged_into_id:
        return "One of these records is already merged into another. Open the kept record."
    with system_access("merge: chain"):
        if Person.objects.filter(merged_into=dup).exists():
            return "Other records were merged into this one since: decline and merge the other way."
    if _has_active_login(dup):
        return "The record merged away now has a sign-in: decline, and merge the other way."
    return _elected_refusal(dup)


def _do_unmerge(merge_pk, *, actor, request, how, proposal=None) -> PersonMerge:
    from core.locks import lock

    with transaction.atomic(), system_access("undo a merge"):
        lock(PersonMerge, merge_pk)
        merge = PersonMerge.objects.select_related("duplicate", "keeper").get(pk=merge_pk)
        words = undo_refusal(merge)
        if words:
            raise MergeError(words)
        lock(Person, *sorted([merge.duplicate_id, merge.keeper_id]))
        _hold(merge.duplicate_id, merge.keeper_id)
        back = _move_back(merge, actor)
        _refresh_closings(merge.duplicate, merge.keeper, actor, request)
        Person.objects.filter(pk=merge.duplicate_id).update(merged_into=None, merged_at=None)
        row = PersonMerge.objects.create(
            action=MergeAction.UNMERGE,
            duplicate=merge.duplicate,
            keeper=merge.keeper,
            undoes=merge,
            how=how,
            needs_second=merge.needs_second,
            moved=back,
            proposal=proposal,
            proposed_by=proposal.proposed_by if proposal else None,
            done_by=None if actor is SYSTEM else actor,
        )
        _audit(
            "person.unmerged",
            actor=actor,
            request=request,
            target=merge.duplicate,
            metadata={
                "merge_id": row.pk,
                "undoes_id": merge.pk,
                "duplicate_id": merge.duplicate_id,
                "keeper_id": merge.keeper_id,
                "how": how,
                "moved": len(back),
                **({"proposal_id": proposal.pk} if proposal else {}),
            },
        )
        _board_notice("person_merged")
    invalidate_roles()
    return row


def undo_refusal(merge: PersonMerge) -> str:
    if merge.action != MergeAction.MERGE:
        return "Only a merge can be undone."
    with system_access("undo: state"):
        if PersonMerge.objects.filter(undoes=merge).exists():
            return "This merge has already been undone."
        dup = Person.objects.get(pk=merge.duplicate_id)
        keeper = Person.objects.get(pk=merge.keeper_id)
        if dup.merged_into_id != keeper.pk:
            return "This record is no longer merged into that one."
        if keeper.merged_into_id:
            return "The kept record has since been merged into another: undo that merge first."
    return ""


def merge_now(dup: Person, keeper: Person, *, actor, request=None) -> PersonMerge:
    """One board member merges a duplicate that has no sign-in and no history."""
    require(actor, PERMISSION, second=False, request=request)
    words = structural_refusal(dup, keeper)
    if words:
        _refuse(actor, request, dup, keeper, words, "structure")
    _refuse_party(actor, request, dup, keeper)
    if needs_second(dup):
        _refuse(
            actor,
            request,
            dup,
            keeper,
            "This record has a sign-in or history: a second board member must approve the merge.",
            "needs_second",
        )
    _require_fresh(actor, request)
    return _do_merge(dup.pk, keeper.pk, actor=actor, request=request, how=MergeHow.AT_ONCE)


def propose(
    action: str, dup: Person, keeper: Person, *, actor, request=None, merge=None
) -> PersonMergeProposal:
    """One board member proposes a merge (or the undo of ``merge``) for a
    second board member."""
    require(actor, PERMISSION, second=False, request=request)
    if action == MergeAction.MERGE:
        words = structural_refusal(dup, keeper)
        if words:
            _refuse(actor, request, dup, keeper, words, "structure")
    else:
        words = undo_refusal(merge)
        if words:
            raise MergeError(words)
        with system_access("undo: waiting"):
            if PersonMergeProposal.objects.filter(duplicate=dup, outcome="").exists():
                raise MergeError(
                    "An undo of this merge is already waiting for a second board member."
                )
    _refuse_party(actor, request, dup, keeper, merge=merge)
    _require_fresh(actor, request)
    with transaction.atomic(), system_access("propose a merge"):
        proposal = PersonMergeProposal.objects.create(
            action=action, duplicate=dup, keeper=keeper, merge=merge, proposed_by=actor
        )
        _audit(
            "person.merge_proposed",
            actor=actor,
            request=request,
            target=proposal,
            metadata={
                "proposal_id": proposal.pk,
                "action": action,
                "duplicate_id": dup.pk,
                "keeper_id": keeper.pk,
            },
        )
        _board_notice("person_merge_proposed")
    return proposal


def start(dup: Person, keeper: Person, *, actor, request=None):
    """The confirm page's button: ("merged", PersonMerge) at once when the
    rule allows, otherwise ("proposed", PersonMergeProposal)."""
    if needs_second(dup):
        return "proposed", propose(MergeAction.MERGE, dup, keeper, actor=actor, request=request)
    return "merged", merge_now(dup, keeper, actor=actor, request=request)


def start_undo(merge: PersonMerge, *, actor, request=None):
    """Undo a merge by the same rule as the merge: at once for a merge made
    at once, otherwise proposed for a second board member."""
    require(actor, PERMISSION, second=False, request=request)
    with system_access("undo: people"):
        dup, keeper = _get(merge.duplicate_id), _get(merge.keeper_id)
    if merge.needs_second:
        return "proposed", propose(
            MergeAction.UNMERGE, dup, keeper, actor=actor, request=request, merge=merge
        )
    words = undo_refusal(merge)
    if words:
        raise MergeError(words)
    _refuse_party(actor, request, dup, keeper, merge=merge)
    _require_fresh(actor, request)
    return "undone", _do_unmerge(merge.pk, actor=actor, request=request, how=MergeHow.AT_ONCE)


def proposal_merge(proposal):
    if proposal.action != MergeAction.UNMERGE or not proposal.merge_id:
        return None
    with system_access("decide merge: the merge undone"):
        return PersonMerge.objects.filter(pk=proposal.merge_id).first()


def decide(proposal: PersonMergeProposal, *, decision: str, actor, request=None):
    """approve (a board member other than the proposer; alone only in
    initial setup mode), decline (any board member) or withdraw (the
    proposer). Returns the PersonMerge for an approval, else None."""
    from audit.services import record_event

    if decision not in ("approve", "decline", "withdraw"):
        raise MergeError("Choose approve, decline or withdraw.")
    require(actor, PERMISSION, second=decision == "approve", request=request)
    with system_access("decide merge: people"):
        dup, keeper = _get(proposal.duplicate_id), _get(proposal.keeper_id)
    if decision == "withdraw" and proposal.proposed_by_id != getattr(actor, "pk", None):
        raise MergeError("Only the board member who proposed it can withdraw it.")
    decided = "This proposal has already been decided."
    with system_access("decide merge"):
        if PersonMergeProposal.objects.filter(pk=proposal.pk).exclude(outcome="").exists():
            raise MergeError(decided)  # before any check that couldn't help (#556)
    if decision != "withdraw":
        _refuse_party(actor, request, dup, keeper, merge=proposal_merge(proposal))
    alone = ""
    if decision == "approve":
        if proposal.proposed_by_id == getattr(actor, "pk", None):
            from core import approval_rules

            alone = approval_rules.alone(RULE, actor, request, started_at=proposal.proposed_at)
            if not alone:
                raise MergeError(
                    approval_rules.refusal(
                        RULE, "A different board member must approve your proposal."
                    )
                )
        _require_fresh(actor, request)
    with transaction.atomic(), system_access("decide merge"):
        row = PersonMergeProposal.objects.select_for_update().get(pk=proposal.pk)
        if row.outcome:
            raise MergeError(decided)
        result = None
        if decision == "approve":
            how = MergeHow.ALONE if alone else MergeHow.SECOND
            if alone:
                from core import approval_rules

                approval_rules.record_alone(RULE, actor, request, "person.merge", row, basis=alone)
            if row.action == MergeAction.MERGE:
                result = _do_merge(
                    row.duplicate_id,
                    row.keeper_id,
                    actor=actor,
                    request=request,
                    how=how,
                    proposal=row,
                )
            else:
                result = _do_unmerge(
                    row.merge_id, actor=actor, request=request, how=how, proposal=row
                )
        outcome = {"approve": "approved", "decline": "declined", "withdraw": "withdrawn"}[decision]
        PersonMergeProposal.objects.filter(pk=row.pk).update(
            outcome=outcome, decided_by=actor, decided_at=timezone.now()
        )
        record_event(
            "person.merge_decided",
            actor=actor,
            request=request,
            target=row,
            metadata={"proposal_id": row.pk, "action": row.action, "decision": outcome},
        )
    return result


# --- For pages ---------------------------------------------------------------------------


def candidates(person: Person, actor) -> list[Person]:
    """Records that may be the same person as ``person`` (the duplicate
    warning's rule: same email or the same name), for the picker."""
    from community.services import similar_people

    found = similar_people(display_name=person.display_name, email=person.email, actor=actor)
    return [p for p in found if p.pk != person.pk]


def waiting_for(user) -> list[PersonMergeProposal]:
    """Proposals waiting for this board member: not their own, not on a
    record they are party to (My items)."""
    if not getattr(user, "is_authenticated", False):
        return []
    from core import policy

    if not policy.can(user, PERMISSION, second=True):
        return []
    out = []
    rows = (
        PersonMergeProposal.objects.for_user(user)
        .filter(outcome="")
        .exclude(proposed_by=user)
        .select_related("duplicate", "keeper")
    )
    for row in rows:
        if not party_refusal(
            user, row.duplicate, row.keeper, merge=proposal_merge(row), asked=True
        ):
            out.append(row)
    return out


def merges_of(person: Person) -> list[PersonMerge]:
    """Merges and undos this record took part in, newest first."""
    with system_access("merge history"):
        return list(
            PersonMerge.objects.filter(Q(duplicate=person) | Q(keeper=person))
            .select_related("duplicate", "keeper", "done_by__person", "undoes")
            .order_by("-done_at", "-id")
        )


def open_merge(dup: Person) -> PersonMerge | None:
    """The merge that made ``dup`` a merged record (not undone)."""
    if not dup.merged_into_id:
        return None
    with system_access("merge: current"):
        return (
            PersonMerge.objects.filter(
                duplicate=dup, keeper_id=dup.merged_into_id, action=MergeAction.MERGE
            )
            .filter(undone_by__isnull=True)
            .order_by("-done_at", "-id")
            .first()
        )
