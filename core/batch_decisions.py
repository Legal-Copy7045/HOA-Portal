"""Several approvals under one confirmation (D124, owner: "if someone has a
list of 10 things to approve, I don't want them to have to add their MFA or
passkey for each item").

A page lists the decisions waiting for the person; they choose each one
explicitly (approve, object with a reason, or skip: nothing is chosen by
default and there is no "approve all"), see a summary, confirm it is them
once (core/fresh_mfa.py, the most secure method they have: their passkey,
else their authenticator app), and ``record_all`` records each decision
separately through its own service: one record and one audit event per
item, the same rules as a single decision (own matters, deadlines).

Areas register a handler per kind (``register("board_consent", fn)``).
Since 0.48.0 every approval step in My items is registered too: invoices,
disbursements, reimbursements, payment plans, vendor activations, capital
projects and contracts (``ledger/batch_approvals.py``,
``operations/batch_approvals.py``). Their My items entry carries
``decision=(kind, id)``, which is how ``waiting`` finds them; each is
recorded through that area's own approve or decline service, so its own
rules hold item by item (own matters, the previous step, the approvals the
amount and the security level need). A kind that has no refusal step
(``can_object=False``) offers only approve or skip.

A handler takes (target_id, choice, note, actor, request) and raises
ValueError (any area's error) or PermissionDenied to refuse that one item.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction

APPROVE, OBJECT, SKIP = "approve", "object", "skip"
CHOICES = (APPROVE, OBJECT)

Handler = Callable[..., None]
HANDLERS: dict[str, Handler] = {}


@dataclass(frozen=True)
class Kind:
    key: str
    label: str = ""
    object_word: str = "Object"  # "Decline", "Reject"
    can_object: bool = True


KINDS: dict[str, Kind] = {}
# Modules that register their kinds when imported (loaded on first use).
MODULES = ("governance.agenda", "ledger.batch_approvals", "operations.batch_approvals")


@dataclass(frozen=True)
class Decision:
    kind: str
    target_id: int
    choice: str  # approve | object
    note: str = ""


@dataclass
class Outcome:
    decision: Decision
    ok: bool
    message: str = ""


class BatchError(ValueError):
    pass


def register(
    kind: str,
    handler: Handler,
    *,
    label: str = "",
    object_word: str = "Object",
    can_object: bool = True,
) -> None:
    HANDLERS[kind] = handler
    KINDS[kind] = Kind(kind, label or kind.replace("_", " "), object_word, can_object)


def _load() -> None:
    import importlib

    for name in MODULES:
        importlib.import_module(name)


def waiting(user, *, exclude=("board_consent",), items=None) -> list[dict]:
    """The approvals in this person's My items that can be decided here:
    one row per item (kind, id, title, detail, its page, the words)."""
    from core import my_items

    _load()
    out, seen = [], set()
    for item in my_items.items_for(user) if items is None else items:
        if not item.decision:
            continue
        kind, target = item.decision
        if kind in exclude or kind not in KINDS or (kind, target) in seen:
            continue
        seen.add((kind, target))
        spec = KINDS[kind]
        out.append(
            {
                "kind": kind,
                "target_id": int(target),
                "key": f"{kind}_{target}",
                "title": item.title,
                "detail": item.detail,
                "url": item.url,
                "label": spec.label,
                "object_word": spec.object_word,
                "can_object": spec.can_object,
            }
        )
    return out


def waiting_count(user, *, items=None) -> int:
    """Everything "Decisions waiting for you" lists: open written consents
    this board member has not answered and the approvals above."""
    from core import policy

    if not policy.can(user, "agenda.decide"):
        return 0
    from governance import agenda

    return len(agenda.awaiting_signature(user)) + len(waiting(user, items=items))


def summary(decisions: list[Decision]) -> dict:
    approving = sum(1 for d in decisions if d.choice == APPROVE)
    objecting = sum(1 for d in decisions if d.choice == OBJECT)
    return {
        "approving": approving,
        "objecting": objecting,
        "text": f"You are approving {approving} and objecting to {objecting}.",
    }


def clean(decisions: list[Decision]) -> list[Decision]:
    """Only explicit choices; an objection needs its reason."""
    _load()
    out = []
    for d in decisions:
        if d.choice == SKIP or not d.choice:
            continue
        if d.choice not in CHOICES or d.kind not in HANDLERS:
            raise BatchError("Choose approve, object or skip for each item.")
        if d.choice == OBJECT and not KINDS[d.kind].can_object:
            raise BatchError("That item can only be approved or skipped here.")
        if d.choice == OBJECT and not d.note.strip():
            raise BatchError("Give a reason for each objection.")
        out.append(d)
    return out


def record_all(decisions: list[Decision], *, fresh: bool, actor, request=None) -> list[Outcome]:
    """Record each decision separately after one fresh confirmation. One
    item refused (its deadline passed, it is one's own matter) does not stop
    the others."""
    from audit.services import record_event

    if not fresh:
        raise BatchError("Confirm it's you first.")
    decisions = clean(decisions)
    if not decisions:
        raise BatchError("Choose at least one decision (nothing is approved by default).")
    out = []
    for d in decisions:
        try:
            with transaction.atomic():
                HANDLERS[d.kind](d.target_id, d.choice, d.note, actor, request)
        except (ValueError, PermissionDenied, PermissionError) as exc:
            out.append(Outcome(d, False, str(exc) or "Not allowed."))
        else:
            out.append(Outcome(d, True))
    s = summary(decisions)
    record_event(
        "decisions.batch_submitted",
        actor=actor,
        request=request,
        metadata={
            "count": len(decisions),
            "approvals": s["approving"],
            "objections": s["objecting"],
            "recorded": sum(1 for o in out if o.ok),
            "kinds": ",".join(sorted({d.kind for d in decisions}))[:200],
        },
    )
    return out
