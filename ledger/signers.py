"""Bank signers register and two-signature checks (0.55.0).

* **Register**: per association bank account (``BankConnection``), who the
  bank holds as an authorized signer, added and removed on dates with the
  board resolution behind each change. Append-only ``BankSignerEvent`` rows;
  a person's current state on an account is their newest row. Only a person
  holding a board seat on the day is added (the seats data, with their office
  as the capacity); removing is always allowed.
* **Turnover**: a signer whose board seat has ended is a board My item
  ("Update the bank") until the board records their removal here (after
  telling the bank).
* **Two signatures**: rule ``checks.two_signatures_cents`` (with its
  citation; empty = no rule). A check at or above it is printed "Two
  signatures required" and is recorded as issued only with two different
  current signers named (``check_signers``); the names are kept with the
  check as append-only ``CheckSignature`` rows. Signers are the current
  signers of the account checks are drawn on: the books' primary account
  when one is set, otherwise any account. Nobody signs a check paying
  themselves (a refund to their account, their own reimbursement).

Audit: ids, dates and counts only, never names.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

import ledger.controls_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from community.models import BoardSeat, OfficeHolding, Person
from community.rules import rule_with_citation
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger.models import BankConnection
from ledger.models_controls import BankSignerEvent, CheckSignature, SignerChange

TWO_SIGNATURES_RULE = "checks.two_signatures_cents"
MAX_SIGNERS = 2


class SignerError(ValueError):
    """A step the service refuses (shown on the page)."""


def _user(actor):
    return None if actor is SYSTEM else actor


# --- The register ---------------------------------------------------------------------------


@dataclass
class Signer:
    person_id: int
    name: str
    added: BankSignerEvent
    on_board: bool


def accounts() -> list[BankConnection]:
    from core import request_cache

    # Read once per page (0.56.0): the dashboard, My items and the Finance
    # overview each asked. The same for everyone; a write drops it.
    return list(
        request_cache.remember(
            "signers.accounts", lambda: list(BankConnection.objects.order_by("display_name", "id"))
        )
    )


def _newest(events) -> dict[tuple[int, int], BankSignerEvent]:
    out: dict[tuple[int, int], BankSignerEvent] = {}
    for e in events:  # oldest first
        out[(e.connection_id, e.person_id)] = e
    return out


def _board_ids(on: datetime.date | None = None) -> set[int]:
    def read() -> set[int]:
        with system_access("bank signers: board seats"):
            return set(BoardSeat.objects.active(on).values_list("person_id", flat=True))

    if on is not None:
        return read()
    from core import request_cache

    return set(request_cache.remember("signers.board_ids", read))


def current(connection_id: int | None = None) -> dict[int, list[Signer]]:
    """Connection id -> its current signers (name order), read once per page
    (0.56.0); each caller gets its own copy of the lists."""
    from core import request_cache

    cached = request_cache.remember(
        f"signers.current:{connection_id}", lambda: _read_current(connection_id)
    )
    return {conn_id: list(rows) for conn_id, rows in cached.items()}


def _read_current(connection_id: int | None) -> dict[int, list[Signer]]:
    with system_access("bank signers register"):
        qs = BankSignerEvent.objects.unscoped("read current: bank signers").select_related(
            "person", "resolution"
        )
        if connection_id is not None:
            qs = qs.filter(connection_id=connection_id)
        newest = _newest(qs.order_by("on", "created_at", "id"))
        board = _board_ids() if newest else set()
        out: dict[int, list[Signer]] = {}
        for (conn_id, person_id), e in newest.items():
            if e.change == SignerChange.ADDED:
                out.setdefault(conn_id, []).append(
                    Signer(person_id, e.person.display_name, e, person_id in board)
                )
    for rows in out.values():
        rows.sort(key=lambda s: s.name.lower())
    return out


def history(connection_id: int) -> list[BankSignerEvent]:
    """Every change on one account, newest first (names read inside)."""
    with system_access("bank signers history"):
        rows = list(
            BankSignerEvent.objects.unscoped("history: bank signers")
            .filter(connection_id=connection_id)
            .select_related("person", "resolution")
            .order_by("-on", "-created_at", "-id")
        )
        for r in rows:
            r.person_name = r.person.display_name
    return rows


def capacity_of(person_id: int, on: datetime.date | None = None) -> str:
    """The office the person holds on the day, else "Board member"."""
    with system_access("bank signer capacity"):
        office = OfficeHolding.objects.filter(person_id=person_id).active(on).first()
    return office.get_office_display() if office else "Board member"


def eligible_people(on: datetime.date | None = None) -> list[tuple[int, str, str]]:
    """(person id, name, capacity) of everyone holding a board seat."""
    with system_access("bank signer candidates"):
        people = list(Person.objects.filter(pk__in=_board_ids(on)).order_by("display_name", "id"))
        offices = {
            o.person_id: o.get_office_display() for o in OfficeHolding.objects.active(on).all()
        }
    return [(p.pk, p.display_name, offices.get(p.pk, "Board member")) for p in people]


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def _checks(on, resolution, resolution_ref) -> str:
    if not isinstance(on, datetime.date):
        raise SignerError("Give the date the bank made the change.")
    if on > timezone.localdate():
        raise SignerError("The date cannot be in the future.")
    ref = _clean(resolution_ref, 120)
    if resolution is None and not ref:
        raise SignerError("Signers change by board resolution: choose it, or type its reference.")
    return ref


def add(
    connection: BankConnection,
    *,
    person_id: int,
    on: datetime.date,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> BankSignerEvent:
    """Record that the bank added this board member as a signer."""
    require(actor, "signers.manage")
    ref = _checks(on, resolution, resolution_ref)
    if person_id not in _board_ids(on):
        raise SignerError("Only someone holding a board seat on that date can be a signer.")
    with transaction.atomic():
        from core.locks import lock

        lock(BankSignerEvent, connection.pk)
        if any(s.person_id == person_id for s in current(connection.pk).get(connection.pk, [])):
            raise SignerError("This person is already a signer on this account.")
        with system_access("bank signer add"):
            event = BankSignerEvent.objects.unscoped("add: bank signers").create(
                connection=connection,
                person_id=person_id,
                change=SignerChange.ADDED,
                on=on,
                capacity=capacity_of(person_id, on),
                resolution=resolution,
                resolution_ref=ref,
                recorded_by=_user(actor),
            )
    record_event(
        "signers.added",
        actor=_user(actor),
        request=request,
        target=connection,
        metadata={
            "connection_id": connection.pk,
            "person_id": person_id,
            "event_id": event.pk,
            "on": on.isoformat(),
        },
    )
    return event


def remove(
    connection: BankConnection,
    *,
    person_id: int,
    on: datetime.date,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> BankSignerEvent:
    """Record that the bank removed this signer (the added row stays)."""
    require(actor, "signers.manage")
    ref = _checks(on, resolution, resolution_ref)
    with transaction.atomic():
        from core.locks import lock

        lock(BankSignerEvent, connection.pk)
        signer = next(
            (s for s in current(connection.pk).get(connection.pk, []) if s.person_id == person_id),
            None,
        )
        if signer is None:
            raise SignerError("This person is not a signer on this account.")
        if on < signer.added.on:
            raise SignerError("A signer cannot be removed before the date they were added.")
        with system_access("bank signer remove"):
            event = BankSignerEvent.objects.unscoped("remove: bank signers").create(
                connection=connection,
                person_id=person_id,
                change=SignerChange.REMOVED,
                on=on,
                capacity=signer.added.capacity,
                resolution=resolution,
                resolution_ref=ref,
                recorded_by=_user(actor),
            )
    record_event(
        "signers.removed",
        actor=_user(actor),
        request=request,
        target=connection,
        metadata={
            "connection_id": connection.pk,
            "person_id": person_id,
            "event_id": event.pk,
            "on": on.isoformat(),
        },
    )
    return event


def off_board_signers() -> list[tuple[BankConnection, Signer]]:
    """Signers whose board seat has ended: the bank still lets them sign."""
    signers = current()
    if not any(not s.on_board for rows in signers.values() for s in rows):
        return []  # no query for the accounts when nobody has left (0.56.0)
    conns = {c.pk: c for c in accounts()}
    out = []
    for conn_id, rows in signers.items():
        for s in rows:
            if not s.on_board and conn_id in conns:
                out.append((conns[conn_id], s))
    return out


def my_items(user) -> list:
    """Board: update the bank when a signer has left the board (turnover)."""
    from core.my_items import Item
    from core.policy import can

    if not can(user, "signers.manage"):
        return []
    url = reverse("bank_signers")
    return [
        Item(
            "Finance overview",
            f"Update the bank: {s.name} left the board",
            f"Still a signer on {conn.display_name}. Ask the bank to remove them (and add "
            "the new signers), then record the change here with the board resolution",
            url,
            "warning",
            nav="finance_overview",
        )
        for conn, s in off_board_signers()
    ]


# --- Checks ---------------------------------------------------------------------------------


def two_signatures_rule() -> tuple[int | None, str]:
    value, citation = rule_with_citation(TWO_SIGNATURES_RULE)
    return (int(value) if value is not None else None), citation


RULE = "checks.two_signatures"  # its approval rule (D181, core.approval_rules)


def needs_two(amount_cents: int, threshold: int | None = None) -> bool:
    """Two signatures: its approval rule (D181; by default two at or above
    rule checks.two_signatures_cents, none set by default). ``threshold``
    is the amount the caller already read (the same governing rule)."""
    from core import approval_rules

    if threshold is None:
        threshold, _ = two_signatures_rule()
    if threshold is not None and amount_cents >= threshold:
        return approval_rules.value(RULE, approval_rules.APPROVERS_OVER) == approval_rules.TWO
    return approval_rules.value(RULE, approval_rules.APPROVERS) == approval_rules.TWO


def check_account_id() -> int | None:
    """The account checks are drawn on: the books' primary account if set."""
    from ledger.books.models import BankAccountSetup

    setup = BankAccountSetup.objects.filter(is_primary=True).first()
    return setup.connection_id if setup else None


def check_signer_choices() -> list[tuple[int, str]]:
    """(person id, name) of the people who may sign checks today."""
    primary = check_account_id()
    seen: dict[int, str] = {}
    for conn_id, signers in current().items():
        if primary is not None and conn_id != primary:
            continue
        for s in signers:
            seen[s.person_id] = s.name
    return sorted(seen.items(), key=lambda kv: kv[1].lower())


@dataclass
class SignerChoice:
    person_ids: list[int]
    two_required: bool
    citation: str


def check_signers(amounts: list[int], person_ids, *, payee_person_ids=frozenset()) -> SignerChoice:
    """Validate the signers named for a run of checks. With the rule set and
    any check at or above it, two different current signers are required;
    otherwise naming signers is optional. Refuses a signer who is paid by
    one of the checks."""
    ids: list[int] = []
    for raw in person_ids or []:
        if raw in ("", None):
            continue
        try:
            pid = int(raw)
        except (TypeError, ValueError) as exc:
            raise SignerError("Choose the signers from the list.") from exc
        if pid not in ids:
            ids.append(pid)
    threshold, citation = two_signatures_rule()
    two = any(needs_two(a, threshold) for a in amounts)
    allowed = dict(check_signer_choices())
    if len(ids) > MAX_SIGNERS:
        raise SignerError("Name at most two signers.")
    if any(pid not in allowed for pid in ids):
        raise SignerError("Each signer must be a current signer in the bank signers register.")
    if two and len(ids) < 2:
        biggest = max(amounts)
        raise SignerError(
            f"A check of {format_cents(biggest)} needs two signatures (at or above "
            f"{format_cents(threshold)}"
            + (f", {citation}" if citation else "")
            + "): name the two different signers who signed it"
            + ("." if allowed else "; first record the bank's signers on Bank signers.")
        )
    if set(ids) & set(payee_person_ids or ()):
        raise SignerError("Nobody signs a check that pays them: choose another signer.")
    return SignerChoice(ids, two, citation if two else "")


def record(kind: str, check, choice: SignerChoice, *, actor, request=None) -> list:
    """Keep the signers with a check just issued (same transaction)."""
    if not choice.person_ids:
        return []
    rows = [
        CheckSignature.objects.unscoped("record: check signatures").create(
            check_kind=kind,
            check_id=check.pk,
            check_number=check.number,
            amount_cents=check.amount_cents,
            person_id=pid,
            two_required=choice.two_required and needs_two(check.amount_cents),
            rule_citation=choice.citation[:200],
            recorded_by=_user(actor),
        )
        for pid in choice.person_ids
    ]
    record_event(
        "signers.check_signed",
        actor=_user(actor),
        request=request,
        metadata={
            "check_kind": kind,
            "check_id": check.pk,
            "signers": len(rows),
            "two_required": rows[0].two_required,
        },
    )
    return rows


def signed_by(kind: str, check_ids) -> dict[int, list[str]]:
    """Check id -> the names of its signers, for the registers."""
    out: dict[int, list[str]] = {}
    with system_access("check signers"):
        for s in (
            CheckSignature.objects.unscoped("signed by: check signatures")
            .filter(check_kind=kind, check_id__in=list(check_ids))
            .select_related("person")
            .order_by("id")
        ):
            out.setdefault(s.check_id, []).append(s.person.display_name)
    return out
