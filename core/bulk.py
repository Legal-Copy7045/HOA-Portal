"""Bulk actions for low-risk board items only (D203, owner 2026-12-10).

The owner's words: bulk actions "for low-risk board items ONLY": sending
reminders, acknowledging routine items, assigning Inbox conversations,
marking things read. Never decisions, approvals, votes, write-offs, fines,
refunds, payments, disbursements, anything on the Approval rules page,
anything that is someone's own matter (D65), or anything append-only that
records a decision.

This registry is the allowlist: an action that is not registered here cannot
be done in bulk (the page answers 404). Each :class:`Action` names:

* ``key``: the bulk action's name (``collections.reminder``);
* ``permission``: the policy action the single action needs; the whole
  batch is refused (403) without it;
* ``service``: the dotted path of the single action's own service. The bulk
  path calls exactly that service, item by item, with the same actor, so its
  own checks hold: ``policy.require``, scoping and own-matter refusal;
* ``targets(actor)``: the scoped queryset the items come from (out of
  scope: skipped as "not found", never named);
* ``handler(target, actor, request)``: one item, through the service; a
  refusal (``PermissionDenied`` or one of the action's ``refusals``, the
  service's own error classes) skips that item with its reason; anything
  else is a fault and stops the batch;
* ``sends_email``: the work runs on the worker, on the email queue, one batch
  at a time (``core.background``, ``lock="bulk-email"``), so a batch of
  reminders never sends a burst from the web request.

Every item is audited (``bulk.item``: the action, the batch, the id and done
or skipped; never a name or a reason), plus one ``bulk.batch`` row with the
counts. The guard ``core/tests/test_bulk.py`` fails if an Approval rules
key, a batch decision type or a decision word is ever registered here, and
lists the allowed keys by name: a new bulk action is a reviewed change.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied

MAX_ITEMS = 100  # one page of a list at most; more is refused as a whole
EMAIL_LOCK = "bulk-email"


class BulkError(Exception):
    """A refusal of the whole batch; the message is safe to show."""


@dataclass(frozen=True)
class Action:
    key: str
    permission: str
    service: str  # dotted path of the single action's service
    verb: str  # "Send"
    noun: tuple[str, str]  # ("reminder", "reminders")
    what: str  # one sentence: what happens to each item
    page: str  # URL name of the list it is offered on
    targets: Callable  # actor -> scoped queryset
    handler: Callable  # (target, actor, request) -> None; raises to refuse
    label: Callable = str  # target -> words shown to the person who asked
    field: str = "ids"  # the list's checkbox name
    refusals: tuple = ()  # the service's own refusal classes: that item is skipped
    sends_email: bool = False

    def phrase(self, count: int) -> str:
        """ "Send 12 reminders": exactly what will happen."""
        return f"{self.verb} {count} {self.noun[0] if count == 1 else self.noun[1]}"


REGISTRY: dict[str, Action] = {}


# Words that name a decision, an approval, a vote or money moving: never bulk.
FORBIDDEN_WORDS = frozenset(
    {
        "approve",
        "approval",
        "approvals",
        "decide",
        "decision",
        "decisions",
        "vote",
        "votes",
        "ballot",
        "cast",
        "writeoff",
        "write",
        "fine",
        "fines",
        "refund",
        "refunds",
        "pay",
        "payment",
        "payments",
        "payout",
        "disburse",
        "disbursement",
        "waive",
        "reverse",
        "reversal",
        "charge",
        "consent",
        "adopt",
        "grant",
        "reset",
    }
)


def _words(text: str) -> set[str]:
    import re

    return {w for w in re.split(r"[^a-z]+", text.lower()) if w}


def forbidden(action: Action) -> list[str]:
    """Why ``action`` may never be bulk (empty: it may). D203: never an
    Approval rules row, a batch decision type or service, a decision word,
    or a service that reads an approval rule."""
    import importlib
    import inspect

    from core import approval_rules, batch_decisions

    out = []
    if action.key in approval_rules.REGISTRY or action.permission in approval_rules.REGISTRY:
        out.append("it is an Approval rules row")
    batch_decisions._load()
    if action.key in batch_decisions.KINDS or action.permission in batch_decisions.KINDS:
        out.append("it is a decision type")
    words = _words(action.key) | _words(action.permission) | _words(action.service)
    if words & FORBIDDEN_WORDS:
        out.append(f"it names a decision or money: {sorted(words & FORBIDDEN_WORDS)}")
    module, _, name = action.service.rpartition(".")
    try:
        func = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        return [*out, f"its service {action.service} does not exist"]
    decision_calls = set()
    for handler in batch_decisions.HANDLERS.values():
        decision_calls |= set(getattr(getattr(handler, "__code__", None), "co_names", ()))
        decision_calls.add(getattr(handler, "__name__", ""))
    if name in decision_calls:
        out.append(f"its service {name} is called by a batch decision")
    source = inspect.getsource(func)
    if "approval_rules" in source or "record_alone" in source:
        out.append("its service reads an Approval rules row")
    if name not in inspect.getsource(action.handler):
        out.append("its handler does not call the single action's service")
    return out


def register(action: Action) -> Action:
    if action.key in REGISTRY:
        raise ValueError(f"bulk action {action.key} registered twice")
    REGISTRY[action.key] = action
    return action


def _load() -> None:
    """The actions live with their apps (``<app>/bulk_actions.py``)."""
    if getattr(_load, "done", False):
        return
    from importlib import import_module

    from django.apps import apps

    for config in apps.get_app_configs():
        try:
            import_module(f"{config.name}.bulk_actions")
        except ModuleNotFoundError as exc:
            if exc.name != f"{config.name}.bulk_actions":
                raise
    _load.done = True


def actions() -> dict[str, Action]:
    _load()
    return REGISTRY


def get(key: str) -> Action | None:
    """The registered action, or None: anything else is never done in bulk."""
    return actions().get(key)


def offered(user, key: str) -> bool:
    """Whether a list shows this bulk action to ``user``."""
    from core import policy

    action = get(key)
    return action is not None and policy.can(user, action.permission)


# --- Choosing the items -------------------------------------------------------------------


def chosen_ids(action: Action, data) -> list[int]:
    """The checked ids (and the page's ids under "Select all on this page"),
    each once, in order. Anything not a positive whole number is dropped. A
    value may carry several ids joined by commas: an Inbox conversation's
    checkbox carries its emails as "12,15,19" (B-1 of the 0.91.0 review)."""
    raw = list(data.getlist(action.field)) + list(data.getlist("ids"))
    if data.get("all_on_page") == "1":
        raw += data.getlist("page_ids")
    out = []
    for value in raw:
        for part in str(value or "").split(",")[:200]:
            try:
                pk = int(part)
            except (TypeError, ValueError):
                continue
            if pk > 0:
                out.append(pk)
    return list(dict.fromkeys(out))


def check(action: Action, actor, ids: list[int]) -> None:
    """Refuses the whole batch: no permission (403), nothing or too many chosen."""
    from core import policy

    policy.require(actor, action.permission)
    if not ids:
        raise BulkError("Check at least one first.")
    if len(ids) > MAX_ITEMS:
        raise BulkError(f"{len(ids)} are selected: do at most {MAX_ITEMS} at once.")


def preview(action: Action, actor, ids: list[int]) -> tuple[list[tuple[int, str]], int]:
    """What the confirm step lists: (id, label) of the chosen items the actor
    may see, and how many chosen ids are not among them (never named)."""
    found = {t.pk: t for t in action.targets(actor).filter(pk__in=ids)}
    rows = [(pk, action.label(found[pk])) for pk in ids if pk in found]
    return rows, len(ids) - len(rows)


# --- Doing it -----------------------------------------------------------------------------


@dataclass
class Result:
    batch: str
    done: list[int] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)  # (id, reason)

    def as_params(self) -> dict:
        return {"done": self.done, "skipped": [[pk, why] for pk, why in self.skipped]}


NOT_FOUND = "Not found, or not one you can act on here."
NOT_ALLOWED = "You cannot do this one."


def _reason(exc: Exception) -> str:
    if isinstance(exc, PermissionDenied):
        return NOT_ALLOWED
    text = " ".join(str(exc).split())
    return (text or NOT_ALLOWED)[:200]


def run(
    action: Action, actor, ids: list[int], *, request=None, batch: str = "", progress=None, skip=0
) -> Result:
    """Each item through the single action's own service, as ``actor``;
    refused items are skipped with their reason. One audit row per item and
    one for the batch (ids and counts only)."""
    from audit.services import record_event

    check(action, actor, ids)
    result = Result(batch=batch or secrets.token_hex(6))
    found = {t.pk: t for t in action.targets(actor).filter(pk__in=ids)}
    for n, pk in enumerate(ids):
        if n < skip:
            continue
        target = found.get(pk)
        done = False
        if target is None:
            result.skipped.append((pk, NOT_FOUND))
        else:
            # No savepoint around the item: the service keeps its own
            # transactions, and a refusal's own audit row (an own-matter
            # refusal, D65) must stay, as when the single action is refused.
            try:
                action.handler(target, actor, request)
            except (PermissionDenied, *action.refusals) as exc:
                result.skipped.append((pk, _reason(exc)))
            else:
                result.done.append(pk)
                done = True
        record_event(
            "bulk.item",
            actor=actor,
            request=request,
            metadata={"action": action.key, "batch": result.batch, "target_id": pk, "done": done},
        )
        if progress is not None:
            progress(done=n + 1, step=f"{n + 1} of {len(ids)} done")
    record_event(
        "bulk.batch",
        actor=actor,
        request=request,
        metadata={
            "action": action.key,
            "batch": result.batch,
            "chosen": len(ids),
            "done": len(result.done),
            "skipped": len(result.skipped),
        },
    )
    return result


def start_email_run(action: Action, actor, ids: list[int], *, token: str, page: str):
    """A batch that sends email: on the worker, on the email queue, one batch
    at a time (the whole batch refused while another is waiting or running)."""
    from core import background
    from core.models import BackgroundRun

    check(action, actor, ids)
    if not action.sends_email:
        raise BulkError("This one is done at once.")
    # The run's key carries the requester (E-4 of the 0.91.0 review): a form
    # token posted by someone else never reaches or re-queues their batch.
    key = f"{actor.pk}:{token}"
    running = background.active(BACKGROUND_KIND)
    if running is not None and not running.key.endswith(f":{key}"):
        raise BulkError(
            "Another batch of emails is still being sent. Try again when it has finished."
        )
    earlier = BackgroundRun.objects.filter(key=f"{BACKGROUND_KIND}:{key}"[:200]).first()
    if earlier is not None and earlier.requested_by_id != actor.pk:
        raise BulkError("This batch was asked for by someone else.")
    return background.start(
        BACKGROUND_KIND,
        actor=actor,
        key=key,
        params={"action": action.key, "ids": ids},
        total=len(ids),
        page=page,
    )


BACKGROUND_KIND = "core.bulk_email"
