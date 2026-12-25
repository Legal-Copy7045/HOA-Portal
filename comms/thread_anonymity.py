"""Anonymous mode on a thread (0.73.0, D-MULTI-REPLY, owner 2026-12-04).

The owner's words: "the board should have a 'Turn on Anonymous mode' for
Homeowners to not see who, but what was said only. So instead of a HO's
name, it would say 'Another Homeowner'".

* A board member on the board side of the thread turns it on (never the
  manager, never on their own matter); it takes effect at once.
* While it is on, every homeowner-side message is shown to the owner side
  and to outside recipients as "Another Homeowner" (a homeowner's own
  messages stay "You"); the board side still sees names.
* A message written while it was on stays anonymous after it is turned off
  (people wrote it expecting that), so switching off reveals nothing already
  said. Switching off: one board member at Medium and Low; at the High
  security level a second board member agrees through ``core.delayed``
  (``thread_anonymous_off``: the board is told, it is in their My items, it
  lapses after 7 days); in initial setup mode one board member with a fresh
  second factor completes it (D112).
* Every switch is an append-only ``ThreadAnonymity`` row and an audit event
  (ids only).
"""

from __future__ import annotations

from django.db import transaction

from audit.services import record_event
from comms.models import ThreadAnonymity
from core import policy
from core.scoping import system_access

OFF_KIND = "thread_anonymous_off"  # core.delayed
OFF_EXPIRES_HOURS = 7 * 24
ANON_LABEL = "Another Homeowner"


class Rows:
    """The switches of one thread, oldest first (read once per page)."""

    def __init__(self, rows):
        self.rows = list(rows)

    @property
    def on(self) -> bool:
        return bool(self.rows) and self.rows[-1].on

    def on_at(self, when) -> bool:
        state = False
        for row in self.rows:
            if row.at > when:
                break
            state = row.on
        return state

    def hides(self, message) -> bool:
        """Whether the owner side sees this message's writer as "Another
        Homeowner": the mode is on now, or was on when it was written."""
        return self.on or self.on_at(message.created_at)


def rows_for(kind: str, subject_id: int) -> Rows:
    with system_access("thread anonymity"):
        return Rows(
            ThreadAnonymity.objects.filter(subject_kind=kind, subject_id=subject_id).order_by(
                "at", "id"
            )
        )


def is_on(kind: str, subject_id: int) -> bool:
    return rows_for(kind, subject_id).on


def on_for(kind: str, subject_ids) -> set[int]:
    """The ids among ``subject_ids`` whose thread is in Anonymous mode now, in
    one query (lists: My items, the Inbox, the CSV export)."""
    ids = list(subject_ids)
    if not ids:
        return set()
    with system_access("thread anonymity: list"):
        rows = ThreadAnonymity.objects.filter(subject_kind=kind, subject_id__in=ids).order_by(
            "subject_id", "at", "id"
        )
        last: dict[int, bool] = {}
        for subject_id, on in rows.values_list("subject_id", "on"):
            last[subject_id] = on
    return {subject_id for subject_id, on in last.items() if on}


def may_switch(kind: str, obj, user) -> bool:
    """A board member on the board side of this thread (never the manager,
    never their own matter or a recused reviewer)."""
    from comms import thread_people, threads

    if kind not in thread_people.RECIPIENT_KINDS or not policy.can(user, "thread.anonymous"):
        return False
    return threads.access(kind, obj, user).post_internal


def _check(kind, obj, actor, request):
    from comms.threads import ThreadError

    policy.require(actor, "thread.anonymous", request=request)
    if not may_switch(kind, obj, actor):
        raise ThreadError("Another board member decides this for this item.")


def turn_on(kind: str, obj, *, actor, request=None) -> ThreadAnonymity:
    from comms.threads import ThreadError

    _check(kind, obj, actor, request)
    with transaction.atomic(), system_access("thread anonymity on"):
        if rows_for(kind, obj.pk).on:
            raise ThreadError("Anonymous mode is already on.")
        row = ThreadAnonymity.objects.create(
            subject_kind=kind, subject_id=obj.pk, on=True, actor=actor
        )
    record_event(
        "thread.anonymous_on",
        actor=actor,
        request=request,
        target=obj,
        metadata={"kind": kind, "object_id": obj.pk, "row_id": row.pk},
    )
    return row


RULE = "thread.anonymity_off"  # its approval rule (D181, core.approval_rules)


def pending_off(kind: str, subject_id: int):
    """The open ``core.delayed`` proposal to switch it off, else None."""
    from core import delayed

    for action in delayed.open_actions(OFF_KIND):
        payload = action.payload or {}
        if payload.get("kind") == kind and payload.get("subject_id") == subject_id:
            return action
    return None


def turn_off(kind: str, obj, *, actor, request=None):
    """Returns the new row, or the ``core.delayed`` proposal at High (a
    second board member agrees from My items)."""
    from comms.threads import ThreadError
    from core import approval_rules

    _check(kind, obj, actor, request)
    if not rows_for(kind, obj.pk).on:
        raise ThreadError("Anonymous mode is already off.")
    # Its approval rule (D181): by default a second board member at High,
    # one board member at Medium and Low; a fresh check (agreeing too).
    approval_rules.require_fresh(RULE, request, error=ThreadError)
    alone = approval_rules.fallback(RULE, actor, request)
    if approval_rules.needs_second(RULE) and not alone:
        if pending_off(kind, obj.pk) is not None:
            raise ThreadError("Switching it off already waits for a second board member.")
        from comms.threads import describe

        name, _details = describe(kind, obj)
        proposal = approval_rules.propose(
            RULE,
            OFF_KIND,
            actor=actor,
            request=request,
            target=obj,
            payload={"kind": kind, "subject_id": obj.pk, "proposed_by": actor.pk},
            summary=f"Turn off Anonymous mode on {name}",
            delay_hours=0,
            approvals_needed=1,
        )
        record_event(
            "thread.anonymous_off_proposed",
            actor=actor,
            request=request,
            target=obj,
            metadata={"kind": kind, "object_id": obj.pk, "delayed_id": proposal.pk},
        )
        return proposal
    # One board member by the rule's own value: always with a check, and recorded (#589).
    alone = alone or approval_rules.starter_alone(
        RULE,
        actor,
        request,
        is_starter=True,
        error=ThreadError,
        words="Another board member must turn Anonymous mode off.",
    )
    if alone:
        approval_rules.record_alone(RULE, actor, request, "thread.anonymous_off", obj, basis=alone)
    return _off(kind, obj, actor, alone=bool(alone), request=request)


def _off(kind, obj, actor, *, agreed_by=None, alone=False, request=None) -> ThreadAnonymity:
    with transaction.atomic(), system_access("thread anonymity off"):
        row = ThreadAnonymity.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            on=False,
            actor=actor,
            agreed_by=agreed_by,
            alone=alone,
        )
    record_event(
        "thread.anonymous_off",
        actor=agreed_by or actor,
        request=request,
        target=obj,
        metadata={
            "kind": kind,
            "object_id": obj.pk,
            "row_id": row.pk,
            "second": agreed_by is not None,
            "alone": alone,
        },
    )
    return row


def _apply_off(action) -> str:
    """``core.delayed`` handler: a second board member agreed."""
    from django.contrib.auth import get_user_model

    from comms import threads
    from core import conflicts, delayed
    from core.models import DelayedActionEvent

    st = delayed.state(action, list(DelayedActionEvent.objects.filter(action=action)))
    payload = action.payload or {}
    kind, subject_id = payload.get("kind"), payload.get("subject_id")
    if kind not in threads.KINDS or not subject_id:
        return "The item is no longer there."
    users = get_user_model().objects
    proposer = users.filter(pk=payload.get("proposed_by")).first()
    agreed = users.filter(pk=st.agreed_by_id).first() if st.agreed_by_id else None
    with system_access("thread anonymity apply"):
        obj = threads._model(kind).objects.filter(pk=subject_id).first()
    if obj is None or proposer is None:
        return "The item is no longer there."
    own_kinds = ("request", "arc", "violation")
    if agreed is not None and kind in own_kinds and conflicts.own_matter(agreed, obj):
        return "This is the agreeing board member's own matter."
    if not rows_for(kind, subject_id).on:
        return "Anonymous mode is already off."
    _off(kind, obj, proposer, agreed_by=agreed, alone=st.alone)
    return ""


def _off_url(action) -> str:
    from django.urls import reverse

    from comms import threads

    payload = action.payload or {}
    kind = payload.get("kind")
    if kind not in threads.DETAIL_URLS:
        return reverse("my_items")
    return reverse(threads.DETAIL_URLS[kind], args=[payload.get("subject_id")]) + "#thread"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        OFF_KIND,
        delayed.Handler(
            apply=_apply_off,
            url=_off_url,
            area="Requests and discussions",
            expires_hours=OFF_EXPIRES_HOURS,
            agree_needs_fresh=True,
            rule_key=RULE,
        ),
    )
