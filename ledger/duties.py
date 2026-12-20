"""Segregation of duties (0.55.0): a read-only view for the auditor and the
board of who can **enter**, **approve**, **sign** and **reconcile**, and who
holds duties that should be kept apart.

"Can" is read from ``core.policy.PERMISSIONS`` and the people's seats and
roles today (a board seat, the manager or auditor role), never copied; "signs"
is the bank signers register (``ledger.signers``). Offices grant nothing extra
in the policy, so every board member can do every board step: the view says
so, shows each person's office, and adds what each person actually did in
the last twelve months (audit events by action, check signatures), so a
treasurer who both approves invoices and reconciles the bank stands out.
Each conflicting pair names the control the code already enforces, if any.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from core import policy
from core.scoping import system_access


@dataclass(frozen=True)
class Duty:
    key: str
    label: str
    blurb: str
    actions: tuple[str, ...]  # policy actions that grant it
    events: tuple[str, ...]  # audit actions that show it was done


DUTIES: tuple[Duty, ...] = (
    Duty(
        "enter",
        "Enter",
        "Enter invoices, owner payments, deposits and journal entries",
        ("invoice.enter", "invoice.record_payment", "ledger.manage", "books.journal_enter"),
        (
            "invoice.entered",
            "invoice.payment_recorded",
            "ledger.payment_recorded",
            "ledger.payments_batch_recorded",
            "accounting.deposit_created",
            "books.journal_entered",
        ),
    ),
    Duty(
        "approve",
        "Approve",
        "Approve invoices, journal entries, refunds and reimbursements",
        (
            "invoice.approve",
            "books.journal_approve",
            "disbursement.approve",
            "reimbursement.approve",
        ),
        (
            "invoice.approval_given",
            "books.journal_decided",
            "disbursement.approval_given",
            "reimbursement.approval_given",
        ),
    ),
    Duty(
        "sign",
        "Sign",
        "A signer on an association bank account (Bank signers)",
        (),
        (),
    ),
    Duty(
        "reconcile",
        "Reconcile",
        "Reconcile the bank, enter statement balances and close the books",
        ("accounting.manage", "books.reconcile_match", "books.balance", "books.close"),
        ("accounting.reconciled", "books.balance_entered", "books.period_closed"),
    ),
)
BY_KEY = {d.key: d for d in DUTIES}


@dataclass(frozen=True)
class Conflict:
    first: str
    second: str
    why: str
    control: str  # what the code already enforces ("" when nothing)


CONFLICTS: tuple[Conflict, ...] = (
    Conflict(
        "approve",
        "reconcile",
        "approves spending and also checks the bank statements that show it",
        "",
    ),
    Conflict(
        "sign",
        "reconcile",
        "signs checks and also reconciles the account they clear",
        "",
    ),
    Conflict(
        "enter",
        "reconcile",
        "records money in and out and also reconciles the bank that should confirm it",
        "",
    ),
    Conflict(
        "enter",
        "sign",
        "records payments and also signs the checks",
        "",
    ),
    Conflict(
        "enter",
        "approve",
        "enters invoices or entries and also approves them",
        "The portal never lets the person who entered an invoice or journal entry approve it.",
    ),
)

DAYS_BACK = 365


@dataclass
class PersonDuties:
    person_id: int
    name: str
    holds: list[str]  # "Board member", "Treasurer", "Manager", ...
    can: dict[str, bool]
    did: dict[str, int]
    conflicts: list[dict] = field(default_factory=list)

    @property
    def tone(self) -> str:
        if any(c["did_both"] and not c["control"] for c in self.conflicts):
            return "danger"
        if any(not c["control"] for c in self.conflicts):
            return "warning"
        return "info" if self.conflicts else "success"


def _groups_can(groups: set[str], duty: Duty) -> bool:
    return any(groups & policy.PERMISSIONS.get(a, frozenset()) for a in duty.actions)


def build(today: datetime.date | None = None) -> dict:
    """The rows of the view: one per person with a money duty."""
    from audit.models import AuditEvent
    from community.models import BoardSeat, OfficeHolding, Person, RoleAssignment
    from ledger import signers
    from ledger.models_controls import CheckSignature

    today = today or timezone.localdate()
    since = timezone.now() - datetime.timedelta(days=DAYS_BACK)
    signer_ids = {s.person_id for rows in signers.current().values() for s in rows}
    with system_access("segregation of duties"):
        groups: dict[int, set[str]] = {}
        for pid in BoardSeat.objects.active(today).values_list("person_id", flat=True):
            groups.setdefault(pid, set()).add(policy.BOARD)
        for pid, role in RoleAssignment.objects.active(today).values_list("person_id", "role"):
            if role in (policy.MANAGER, policy.AUDITOR):
                groups.setdefault(pid, set()).add(role)
        for pid in signer_ids:
            groups.setdefault(pid, set())
        offices: dict[int, list[str]] = {}
        for o in OfficeHolding.objects.active(today):
            offices.setdefault(o.person_id, []).append(o.get_office_display())
        people = {p.pk: p for p in Person.objects.filter(pk__in=list(groups))}
        user_of = {pid: p.user_id for pid, p in people.items() if p.user_id}
        event_names = {e: d.key for d in DUTIES for e in d.events}
        counts: dict[tuple[int, str], int] = {}
        for actor_id, action in AuditEvent.objects.filter(
            occurred_at__gte=since,
            action__in=list(event_names),
            outcome="success",
            actor_id__in=list(user_of.values()),
        ).values_list("actor_id", "action"):
            key = (actor_id, event_names[action])
            counts[key] = counts.get(key, 0) + 1
        signed: dict[int, int] = {}
        for pid in (
            CheckSignature.objects.unscoped("build: check signatures")
            .filter(created_at__gte=since)
            .values_list("person_id", flat=True)
        ):
            signed[pid] = signed.get(pid, 0) + 1
    rows = []
    for pid, g in groups.items():
        person = people.get(pid)
        if person is None:
            continue
        holds = []
        if policy.BOARD in g:
            holds.append("Board member")
        holds += offices.get(pid, [])
        if policy.MANAGER in g:
            holds.append("Manager")
        if policy.AUDITOR in g:
            holds.append("Auditor")
        can = {d.key: _groups_can(g, d) for d in DUTIES if d.key != "sign"}
        can["sign"] = pid in signer_ids
        uid = user_of.get(pid)
        did = {d.key: counts.get((uid, d.key), 0) if uid else 0 for d in DUTIES}
        did["sign"] = signed.get(pid, 0)
        row = PersonDuties(pid, person.display_name, holds, can, did)
        for c in CONFLICTS:
            if can[c.first] and can[c.second]:
                row.conflicts.append(
                    {
                        "first": BY_KEY[c.first].label,
                        "second": BY_KEY[c.second].label,
                        "why": c.why,
                        "control": c.control,
                        "did_both": bool(did[c.first] and did[c.second]),
                    }
                )
        rows.append(row)
    rows.sort(key=lambda r: ({"danger": 0, "warning": 1, "info": 2}.get(r.tone, 3), r.name.lower()))
    return {
        "duties": DUTIES,
        "rows": rows,
        "flagged": [r for r in rows if r.tone in ("danger", "warning")],
        "did_both": [r for r in rows if r.tone == "danger"],
        "no_signers": not signer_ids,
        "days_back": DAYS_BACK,
        "controls": controls(),
    }


def controls() -> list[str]:
    """The controls the portal already enforces, in plain words."""
    from core import role_map

    out = [
        "The manager enters and reconciles but never approves or decides.",
        "Nobody approves, pays or signs for their own home, claim or refund.",
    ]
    for action in ("invoice.approve", "books.journal_approve", "disbursement.approve"):
        text = role_map.PREVIOUS_STEP.get(action)
        if text:
            out.append(f"{role_map.LABELS.get(action, action)}: {text}.")
    thresholds = role_map.current_thresholds()
    for action in ("invoice.approve", "disbursement.approve", "reimbursement.approve"):
        key, wording = role_map.THRESHOLD_RULES[action]
        if thresholds.get(key):
            out.append(
                f"{role_map.LABELS.get(action, action)}: {wording.format(amount=thresholds[key])}."
            )
    from ledger.signers import two_signatures_rule

    threshold, citation = two_signatures_rule()
    if threshold is not None:
        from core.money import format_cents

        out.append(
            f"Checks of {format_cents(threshold)} or more need two signatures"
            + (f" ({citation})" if citation else "")
            + "."
        )
    return out
