"""Several approvals under one confirmation (D124, owner: "if someone has a
list of 10 things to approve, I don't want them to have to add their MFA or
passkey for each item").

A page lists the decisions waiting for the person; they choose each one
explicitly (approve, object with a reason, or skip: nothing is chosen by
default and there is no "approve all"), see a summary and submit, and
``record_all`` records each decision separately through its own service:
one record and one audit event per item, the same rules as a single
decision (own matters, deadlines).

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

Since D134 the page is the one place for every decision waiting on a board
member (``core/decisions.py``): second approvals (board seats, sysadmin
nominations), delayed changes waiting for a second board member, and kinds
that are decided one at a time on their own page or with their own button
(``batch=False``: sign-in resets, which show a one-time code to the
approver; key changes; shorter recovery waits; old-style written consents).
Since D168 (owner, 2026-12-01) the page itself asks for no fresh
second-factor check: only a ``sensitive`` kind does (granting sysadmin or a
board seat, lowering the security level, keeping fewer backups), within the
security level's one window, like on its own page.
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
    # Decided with the others under one confirmation (False: on its own page
    # or with its own button, never in a batch: sign-in resets, D134).
    batch: bool = True
    # Needs a fresh passkey or app check (D168, core.fresh_mfa).
    sensitive: bool = False
    # An objection must give its reason (False: the step takes no reason).
    needs_reason: bool = True
    # ``version(target_id)`` names what the page shows now (a review's newest text): the
    # handler takes it back as ``seen`` and refuses when it has changed since.
    version: Callable[[int], str] | None = None


KINDS: dict[str, Kind] = {}
# Modules that register their kinds when imported (loaded on first use).
MODULES = (
    "governance.agenda",
    "ledger.batch_approvals",
    "operations.batch_approvals",
    "core.decision_kinds",
    "community.batch_vendor_reviews",
)


@dataclass(frozen=True)
class Decision:
    kind: str
    target_id: int
    choice: str  # approve | object
    note: str = ""
    seen: str = ""  # the version on the page when it was chosen (Kind.version)


@dataclass
class Outcome:
    decision: Decision
    ok: bool
    message: str = ""


class BatchError(ValueError):
    pass


def register(
    kind: str,
    handler: Handler | None,
    *,
    label: str = "",
    object_word: str = "Object",
    can_object: bool = True,
    batch: bool = True,
    sensitive: bool = False,
    needs_reason: bool = True,
    version: Callable[[int], str] | None = None,
) -> None:
    """``handler`` None: a kind decided only on its own page (``batch``
    False), listed on the page but never recorded by ``record_all``."""
    if handler is not None and batch:
        HANDLERS[kind] = handler
    KINDS[kind] = Kind(
        kind,
        label or kind.replace("_", " "),
        object_word,
        can_object,
        batch=batch and handler is not None,
        sensitive=sensitive,
        needs_reason=needs_reason,
        version=version,
    )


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
                "batch": spec.batch,
                "sensitive": spec.sensitive,
                "needs_reason": spec.needs_reason,
                # From the same reading as the words beside it, where the item has it.
                "seen": item.seen or (spec.version(int(target)) if spec.version else ""),
                "action_label": item.action_label,
                "action_url": item.action_url,
                # WD-BOARD-008: the due date in each row.
                "due": item.due,
                "overdue": item.overdue,
            }
        )
    return out


def waiting_count(user, *, items=None) -> int:
    """Everything "Decisions waiting for you" lists as waiting (D134): every
    My items entry tagged with a decision, written consents included, so the
    page, the dashboard, the sidebar and ``my_items.side_stats`` read the
    same list. Recused items are not counted (they do not wait on you)."""
    return len(waiting(user, exclude=(), items=items))


def summary(decisions: list[Decision]) -> dict:
    approving = sum(1 for d in decisions if d.choice == APPROVE)
    objecting = sum(1 for d in decisions if d.choice == OBJECT)
    parts = [f"approving {approving}"] if approving else []
    if objecting:
        parts.append(f"objecting to {objecting}")
    return {
        "approving": approving,
        "objecting": objecting,
        "text": f"You are {' and '.join(parts) or 'deciding nothing'}.",
    }


def clean(decisions: list[Decision]) -> list[Decision]:
    """Only explicit choices; an objection needs its reason."""
    _load()
    out = []
    for d in decisions:
        if d.choice == SKIP or not d.choice:
            continue
        if d.kind in KINDS and not KINDS[d.kind].batch:
            raise BatchError("That item is decided on its own, with its own button.")
        if d.choice not in CHOICES or d.kind not in HANDLERS:
            raise BatchError("Choose approve, object or skip for each item.")
        if d.choice == OBJECT and not KINDS[d.kind].can_object:
            raise BatchError("That item can only be approved or skipped here.")
        if d.choice == OBJECT and KINDS[d.kind].needs_reason and not d.note.strip():
            raise BatchError("Give a reason for each objection.")
        out.append(d)
    return out


def needs_sensitive(decisions: list[Decision]) -> bool:
    """Whether any chosen decision needs a fresh passkey or app check."""
    _load()
    return any(d.kind in KINDS and KINDS[d.kind].sensitive for d in decisions)


NO_VERSION_WORDS = (
    "This page was opened before the portal was updated: open it again, look at this item, "
    "then decide."
)
SENSITIVE_WORDS = (
    "This one needs a fresh check with your passkey or authenticator app: confirm it's you, "
    "then try again."
)


def record_all(
    decisions: list[Decision],
    *,
    fresh: bool | None = None,
    actor,
    request=None,
    sensitive_fresh: bool | None = None,
) -> list[Outcome]:
    """Record each decision separately. One item refused (its deadline
    passed, it is one's own matter) does not stop the others. No fresh
    check for the list (D168); ``sensitive_fresh``: whether the session's
    check is fresh for a ``sensitive`` kind (default: read from
    ``request``). ``fresh`` is accepted for older callers and ignored."""
    from audit.services import record_event

    decisions = clean(decisions)
    if not decisions:
        raise BatchError("Choose at least one decision (nothing is approved by default).")
    if sensitive_fresh is None:
        from core import fresh_mfa

        sensitive_fresh = fresh_mfa.is_fresh(request)
    out = []
    for d in decisions:
        if KINDS[d.kind].sensitive and not sensitive_fresh:
            out.append(Outcome(d, False, SENSITIVE_WORDS))
            continue
        if KINDS[d.kind].version and not d.seen:
            out.append(Outcome(d, False, NO_VERSION_WORDS))
            continue
        try:
            with transaction.atomic():
                seen = {"seen": d.seen} if KINDS[d.kind].version else {}
                HANDLERS[d.kind](d.target_id, d.choice, d.note, actor, request, **seen)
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
