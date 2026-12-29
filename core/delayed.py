"""Delayed with notice (D111): an action one board member takes that comes
into effect after a notice period, unless another board member cancels it.

Built once and used where the security level asks for it: disposing of
records and W-9s past retention at Medium and Low (7 days), and lowering the
security level (a second board member agrees first, then 7 days). Email and
Gemini key changes at Medium and Low use the same idea inside Keys and
connections' own records (24 hours, refusable), which already carry a wait.

* Records are append-only: ``core.DelayedAction`` (what, by whom, the delay)
  and ``core.DelayedActionEvent`` (agreed, cancelled, applied, failed).
* Every board member is told when it is proposed, agreed, cancelled and when
  it takes effect; open ones are in the board's My items.
* Any board member may cancel it until it takes effect (the proposer too, as
  a withdrawal). Cancelling needs ``delayed.cancel`` (board).
* The worker applies due actions every 15 minutes (``core.tasks``);
  :func:`apply_due` is also called when a page about one is shown.
* In initial setup mode (D112) one board member with a fresh second factor
  completes it at once (agreement and notice period included), recorded as
  done alone in setup mode.

A kind registers a :class:`Handler`; ``apply`` does the work and returns ""
or a sentence saying why nothing was done (recorded as failed).
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from core import policy
from core.locks import lock

logger = logging.getLogger(__name__)

WAITING_AGREEMENT, WAITING, APPLIED, CANCELLED, FAILED = (
    "waiting_agreement",
    "waiting",
    "applied",
    "cancelled",
    "failed",
)
WORDS = {
    WAITING_AGREEMENT: "Waiting for a second board member",
    WAITING: "Takes effect after the notice period",
    APPLIED: "Took effect",
    CANCELLED: "Canceled",
    FAILED: "Did not take effect",
}
OPEN = (WAITING_AGREEMENT, WAITING)


class DelayedError(Exception):
    """A refusal; the message is safe to show."""


@dataclass(frozen=True)
class Handler:
    apply: Callable  # (action) -> "" or why nothing was done
    url: Callable  # (action) -> the page about it
    area: str = "Security"
    on_cancel: Callable | None = None  # (action, actor) -> None
    # (action) -> a sentence added to the board's "Took effect" email, or "".
    applied_note: Callable | None = None
    agree_needs_fresh: bool = False
    # A proposal nobody agreed to within this many hours ends by itself
    # (recorded as cancelled, the board told); 0: it waits until decided.
    expires_hours: int = 0
    # The approval rule (D181, ``core.approval_rules``) whose fallbacks and
    # fresh check govern this kind; "" keeps initial setup mode's own rule.
    rule_key: str = ""
    # Refuse agreeing while viewing as someone else (0.105.0 review EXP-005:
    # a persona has another id, so the proposer could agree to their own).
    refuse_switched: bool = False
    # The decision kind on Decisions waiting ("" : delayed_agree(_sensitive),
    # which may be decided in a batch).
    decision_kind: str = ""
    # The kind's own approval permission, checked by agree() besides
    # "delayed.cancel", so the generic page enforces what the kind's own
    # page does (CodeRabbit sweep); "" for none.
    agree_permission: str = ""


HANDLERS: dict[str, Handler] = {}


def register(kind: str, handler: Handler) -> None:
    HANDLERS[kind] = handler


def _handlers() -> dict[str, Handler]:
    if not HANDLERS:
        from core import security_level

        security_level.register()
        from core import backup_schedule, board_matrix
        from documents import retention
        from operations import vendor_onboarding

        retention.register_delayed()
        vendor_onboarding.register_delayed()
        backup_schedule.register_delayed()
        board_matrix.register()
        from core import rule_guard

        rule_guard.register()
        from comms import inbox_ui

        inbox_ui.register_delayed()
        from comms import thread_anonymity

        thread_anonymity.register_delayed()
        from core import approval_rules

        approval_rules.register()
        from core import setup_mode

        setup_mode.register_delayed()
        from core import features

        features.register_delayed()
        from comms import signups

        signups.register_delayed()
        from payments import autopay_pause

        autopay_pause.register_delayed()
        from ledger import opening_import

        opening_import.register_delayed()
    return HANDLERS


def handler(kind: str) -> Handler:
    return _handlers()[kind]


def _known(kind: str) -> bool:
    """False for a kind no release registers any more (a retired feature):
    such a notice can still be shown and canceled, and ends as "not done"
    when its time comes, without holding up the others."""
    return kind in _handlers()


RETIRED_NOTE = "This feature is no longer part of the portal, so nothing was changed."
ERROR_NOTE = "The portal ran into an error carrying this out, so nothing was changed."


def _sensitive(kind: str) -> bool:
    """A kind whose agreement needs a fresh passkey or app check (lowering
    the security level, keeping fewer backups; D168, one window), or whose
    approval rule (D181) asks for one."""
    if not _known(kind):
        return False
    h = handler(kind)
    if h.rule_key:
        from core import approval_rules

        return approval_rules.fresh_on(h.rule_key)
    return h.agree_needs_fresh


def _alone(kind: str, actor, request, started_at=None) -> bool:
    """One board member completes it alone: the kind's approval rule's
    fallbacks (D181), else initial setup mode (D112)."""
    from core import approval_rules

    key = handler(kind).rule_key or None
    if key:
        return bool(approval_rules.fallback(key, actor, request, started_at=started_at))
    return bool(approval_rules.fallback_setup_only(actor, request))


def could_agree(action, user) -> bool:
    """For a page: whether to show ``user`` Agree on a proposal waiting for
    agreement (the page has checked the permission): anybody but its proposer,
    and the proposer when they could finish it alone. The check is asked on the
    click (D-CHECK-ASKED), so a lapsed one never hides the button."""
    from core import approval_rules, setup_mode, sole_board

    if not _known(action.kind):
        return False  # a retired feature: it can only be canceled
    if action.proposed_by_id != getattr(user, "pk", None):
        return True
    key = handler(action.kind).rule_key or None
    if key:
        return approval_rules.could_fall_back(key, user, started_at=action.proposed_at)
    return setup_mode.may_use_alone(user) or sole_board.applies(user)


def may_agree(action, user) -> bool:
    """``could_agree`` with the permissions ``agree`` asks, for a page that
    lists proposals of every kind."""
    if not _known(action.kind):
        return False
    own = handler(action.kind).agree_permission
    return (
        policy.can(user, "delayed.cancel")
        and (not own or policy.can(user, own))
        and could_agree(action, user)
    )


def _fresh(kind: str, request) -> bool:
    from core import approval_rules, fresh_mfa

    key = handler(kind).rule_key
    if key:
        return approval_rules.is_fresh(key, request)
    return fresh_mfa.is_fresh(request)


@dataclass
class State:
    action: object
    state: str
    effective_at: datetime.datetime | None
    agreed_by_id: int | None = None
    ended: object = None
    alone: bool = False

    @property
    def words(self) -> str:
        return WORDS[self.state]

    @property
    def is_open(self) -> bool:
        return self.state in OPEN


def state(action, events=None) -> State:
    from core.models import DelayedActionEvent

    K = DelayedActionEvent.Kind
    events = list(action.events.all()) if events is None else events
    end = next((e for e in events if e.kind in (K.CANCELLED, K.APPLIED, K.FAILED)), None)
    agreed = next((e for e in events if e.kind == K.APPROVED), None)
    alone = any(e.alone_in_setup_mode for e in events)
    start = action.proposed_at
    if action.approvals_needed:
        start = agreed.at if agreed is not None else None
    effective = start + datetime.timedelta(hours=action.delay_hours) if start is not None else None
    if end is not None:
        kind = {K.CANCELLED: CANCELLED, K.APPLIED: APPLIED, K.FAILED: FAILED}[end.kind]
        return State(action, kind, end.at, getattr(agreed, "by_id", None), end, alone)
    if start is None:
        return State(action, WAITING_AGREEMENT, None, None, None, alone)
    return State(action, WAITING, effective, getattr(agreed, "by_id", None), None, alone)


def _actions(kind: str | None = None, target=None):
    from core.models import DelayedAction

    qs = DelayedAction.objects.prefetch_related("events").select_related("proposed_by")
    if kind:
        qs = qs.filter(kind=kind)
    if target is not None:
        qs = qs.filter(target_type=target._meta.label_lower, target_id=str(target.pk))
    return qs


def open_actions(kind: str | None = None, target=None) -> list:
    return [a for a in _actions(kind, target) if state(a).is_open]


def open_for(target, kind: str | None = None):
    found = open_actions(kind, target)
    return found[0] if found else None


def recent(days: int = 30, limit: int = 20) -> list[State]:
    since = timezone.now() - datetime.timedelta(days=days)
    rows = list(_actions().order_by("-proposed_at", "-id")[: limit * 2])
    out = [state(a) for a in rows]
    return [s for s in out if s.is_open or s.action.proposed_at >= since][:limit]


def _audit(action_name, actor=None, request=None, outcome="success", **metadata):
    from audit.services import record_event

    record_event(
        action_name,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        outcome=outcome,
        metadata=metadata,
    )


def name(user) -> str:
    if user is None or user is policy.SYSTEM:
        return "The system"
    try:
        from core.people import display_name

        return display_name(user)
    except Exception:  # a name is only a courtesy here
        return "A board member"


def notice_words(action) -> str:
    """ "24 hours", "7 days": the notice this action was given."""
    hours = action.delay_hours
    return f"{hours // 24} days" if hours > 24 and hours % 24 == 0 else f"{hours} hours"


def when(at) -> str:
    return timezone.localtime(at).strftime("%b %-d, %Y at %-I:%M %p")


def tell_board(subject: str, body: str, link: str = "", *, reminder: str = "") -> None:
    """Email every board member once the transaction commits, kept and tried again until
    it has gone (``comms.board_notice``, catch-up #290). ``reminder``: a reminder's
    reference (``core.reminders``)."""
    from comms import board_notice

    text = body + (f"\n\n{settings.PORTAL_BASE_URL}{link}" if link else "")
    board_notice.record(subject, text, link=link, area="Approvals", reminder=reminder)


def _url(action) -> str:
    try:
        return handler(action.kind).url(action)
    except Exception:
        return ""


def propose(
    kind: str,
    *,
    actor,
    request=None,
    target=None,
    payload: dict | None = None,
    summary: str,
    delay_hours: int,
    approvals_needed: int = 0,
    rule_key: str = "",
):
    """Record the action and tell the board. In setup mode, one board member
    with a fresh second factor completes it at once (the kind's approval
    rule's fallbacks, D181). Callers go through ``approval_rules.propose``."""
    from core import approval_rules, fresh_resume
    from core.models import DelayedAction

    h = handler(kind)  # unknown kinds are refused before anything is written
    if rule_key and h.rule_key and rule_key != h.rule_key:
        raise DelayedError("This notice belongs to another approval rule.")
    with transaction.atomic():
        action = DelayedAction.objects.create(
            kind=kind,
            target_type=target._meta.label_lower if target is not None else "",
            target_id=str(target.pk) if target is not None else "",
            payload=payload or {},
            summary=summary[:200],
            proposed_by=None if actor is policy.SYSTEM else actor,
            approvals_needed=1 if approvals_needed else 0,
            delay_hours=int(delay_hours),
        )
        _audit(
            "delayed.proposed",
            actor,
            request,
            kind=kind,
            delayed_id=action.pk,
            delay_hours=action.delay_hours,
            approvals_needed=action.approvals_needed,
        )
        key = rule_key or h.rule_key
        basis = (
            approval_rules.fallback(key, actor, request)
            if key
            else approval_rules.fallback_setup_only(actor, request)
        )
        if basis:
            if action.approvals_needed:
                _event(action, "approved", actor, alone=True)
            approval_rules.record_alone(
                key or approval_rules.LOOSEN_KEY,
                actor,
                request,
                f"delayed.{kind}",
                action,
                basis=basis,
            )
            _apply(action, actor=actor, request=request, alone=True)
            return action
        if not action.approvals_needed and not action.delay_hours:
            # Neither a second person nor a notice (an approval rule set to
            # one board member and no wait): it takes effect at once, recorded
            # by name and emailed to the board (0.87.0 security review B4).
            if key and actor is not None and actor is not policy.SYSTEM:
                # Always with a check, also with the rule's own check off (#589).
                if request is not None and not approval_rules.is_fresh(key, request):
                    raise PermissionDenied(
                        fresh_resume.offer(
                            "This takes effect at once: confirm it's you with your passkey or "
                            "authenticator app first, then try again.",
                            request=request,
                            seconds=approval_rules.fresh_seconds(key, request),
                            denied=True,
                        )
                    )
                approval_rules.record_alone(
                    key,
                    actor,
                    request,
                    f"delayed.{kind}",
                    action,
                    basis=approval_rules.BASIS_RULE,
                )
            _apply(action, actor=actor, request=request)
            return action
        st = state(action)
        if st.state == WAITING_AGREEMENT and not action.delay_hours:
            body = (
                f"{name(actor)} proposed: {action.summary}. It takes effect as soon as a second "
                "board member agrees; any board member may cancel it until then."
            )
        elif st.state == WAITING_AGREEMENT:
            body = (
                f"{name(actor)} proposed: {action.summary}. It needs a second board member to "
                f"agree, then takes effect {notice_words(action)} later unless a board "
                "member cancels it."
            )
        else:
            body = (
                f"{name(actor)} proposed: {action.summary}. It takes effect on "
                f"{when(st.effective_at)} unless a board member cancels it before then."
            )
        tell_board(f"Notice: {action.summary}", body, _url(action))
    return action


def _event(action, kind, actor, *, note: str = "", alone: bool = False):
    from core.models import DelayedAction, DelayedActionEvent

    # Every event on an action under the action's advisory lock (it is
    # append-only, so never a row lock): agreeing, cancelling and applying
    # the same action take turns (core.locks).
    lock(DelayedAction, action.pk)
    return DelayedActionEvent.objects.create(
        action=action,
        kind=kind,
        by=None if actor is None or actor is policy.SYSTEM else actor,
        note=note[:300],
        alone_in_setup_mode=alone,
    )


def agree(action, *, actor, request=None):
    """A second board member (not the proposer) agrees; the notice period
    starts now."""
    from core import approval_rules, fresh_mfa, setup_mode

    policy.require(actor, "delayed.cancel")
    if not _known(action.kind):
        raise DelayedError(RETIRED_NOTE)
    own = handler(action.kind).agree_permission
    if own:
        policy.require(actor, own)
    st = state(action)
    if st.state != WAITING_AGREEMENT:
        raise DelayedError(f"This is not waiting for agreement ({st.words.lower()}).")
    end = expires_at(action)
    if end is not None and end <= timezone.now():
        # 0.105.0 review SEC-001: lapsed, even if the worker has not yet
        # recorded it (it ends it at its next run).
        raise DelayedError("This proposal lapsed: nobody agreed in time. It can be proposed again.")
    if handler(action.kind).refuse_switched:
        from core import demo_mode

        if demo_mode.switched(request):
            raise DelayedError("Stop viewing as someone else first.")
    from core import demo_mode

    # A persona never agrees to what the real user behind the switch
    # proposed as themselves (D97, Aikido #13).
    demo_mode.refuse_own_proposal(action.proposed_by_id, error=DelayedError)
    alone = False
    key = handler(action.kind).rule_key
    if action.proposed_by_id == getattr(actor, "pk", None):
        if not _alone(action.kind, actor, request, started_at=action.proposed_at):
            words = "A different board member must agree to what you proposed."
            raise DelayedError(
                approval_rules.refusal(key, words) if key else setup_mode.refusal(words)
            )
        alone = True
    if _sensitive(action.kind) and (request is None or not _fresh(action.kind, request)):
        seconds = approval_rules.fresh_seconds(key, request) if key else None
        raise DelayedError(fresh_mfa.refusal(request, seconds=seconds))
    alone = alone or _alone(action.kind, actor, request)
    try:
        with transaction.atomic():
            _event(action, "approved", actor, alone=alone)
            _audit("delayed.agreed", actor, request, kind=action.kind, delayed_id=action.pk)
            st = state(action, list(action.events.all()))
            if alone:
                approval_rules.record_alone(
                    key or approval_rules.LOOSEN_KEY,
                    actor,
                    request,
                    f"delayed.{action.kind}",
                    action,
                    basis=(
                        approval_rules.fallback(key, actor, request, started_at=action.proposed_at)
                        if key
                        else approval_rules.BASIS_SETUP
                    )
                    or approval_rules.BASIS_SETUP,
                )
                _apply(action, actor=actor, request=request, alone=True)
            elif not action.delay_hours:
                # No notice period (board permissions, D170): the second
                # board member's agreement is what makes it take effect.
                _apply(action, actor=actor, request=request)
            else:
                tell_board(
                    f"Agreed: {action.summary}",
                    f"{name(actor)} agreed to: {action.summary} (proposed by "
                    f"{name(action.proposed_by)}). It takes effect on {when(st.effective_at)} "
                    "unless a board member cancels it before then.",
                    _url(action),
                )
    except IntegrityError as exc:
        raise DelayedError("This has already been agreed.") from exc
    return state(action)


def cancel(action, *, actor, request=None, note: str = "", _system: bool = False):
    """Any board member cancels it before it takes effect."""
    if not _system:
        policy.require(actor, "delayed.cancel")
    st = state(action)
    if not st.is_open:
        raise DelayedError(f"This can no longer be canceled ({st.words.lower()}).")
    note = " ".join((note or "").split())[:300]
    try:
        with transaction.atomic():
            _event(action, "cancelled", actor, note=note)
            hook = handler(action.kind).on_cancel if _known(action.kind) else None
            if hook is not None:
                hook(action, actor)
            _audit("delayed.cancelled", actor, request, kind=action.kind, delayed_id=action.pk)
            tell_board(
                f"Canceled: {action.summary}",
                f"{name(actor)} canceled: {action.summary} (proposed by "
                f"{name(action.proposed_by)}). Nothing was changed."
                + (f" Reason: {note}" if note else ""),
                _url(action),
            )
    except IntegrityError as exc:
        raise DelayedError("This has already ended.") from exc
    return state(action)


def settle(action, *, actor, request=None, note: str) -> bool:
    """What an open action asks for was done another way: it ends as carried out, without
    running it. False when it had already ended."""
    from core.models import DelayedAction, DelayedActionEvent

    try:
        with transaction.atomic():
            lock(DelayedAction, action.pk)
            # Read again under the lock: a caller's action may hold the events of before it.
            if not state(action, list(DelayedActionEvent.objects.filter(action=action))).is_open:
                return False
            _event(action, "applied", actor, note=note)
            _audit("delayed.applied", actor, request, kind=action.kind, delayed_id=action.pk)
    except IntegrityError:  # canceled at the same moment (one ending each, by constraint)
        return False
    return True


def _apply(action, *, actor=None, request=None, alone: bool = False) -> State:
    """Carry the action out now (inside the caller's transaction)."""
    h = handler(action.kind) if _known(action.kind) else None
    why = h.apply(action) if h is not None else RETIRED_NOTE
    kind = "failed" if why else "applied"
    _event(action, kind, actor, note=why or "", alone=alone)
    _audit(
        "delayed.applied" if not why else "delayed.failed",
        actor,
        request,
        kind=action.kind,
        delayed_id=action.pk,
        alone_in_setup_mode=alone,
    )
    words = (
        f"Took effect: {action.summary} (proposed by {name(action.proposed_by)})."
        if not why
        else f"Did not take effect: {action.summary}. {why}"
    )
    if not why and h is not None and h.applied_note is not None:
        note = h.applied_note(action)
        words += f" {note}" if note else ""
    if alone:
        words += " Done at once by one board member in initial setup mode."
    tell_board(("Took effect: " if not why else "Not done: ") + action.summary, words, _url(action))
    return state(action)


def expires_at(action) -> datetime.datetime | None:
    """When a proposal still waiting for agreement ends by itself, if its
    kind expires."""
    hours = handler(action.kind).expires_hours if _known(action.kind) else 0
    if not hours:
        return None
    return action.proposed_at + datetime.timedelta(hours=hours)


def expire_due(now=None) -> int:
    """End every proposal whose kind expires and that waited for a second
    board member past its time: nothing is done, the board is told."""
    from core.models import DelayedAction

    now = now or timezone.now()
    done = 0
    for action in _actions().order_by("proposed_at", "id"):
        if action.kind not in _handlers():
            continue
        end = expires_at(action)
        if end is None or end > now or state(action).state != WAITING_AGREEMENT:
            continue
        try:
            with transaction.atomic():
                lock(DelayedAction, action.pk)
                if state(action, list(action.events.all())).state != WAITING_AGREEMENT:
                    continue
                days = handler(action.kind).expires_hours // 24
                _event(action, "cancelled", None, note="Expired: no second board member agreed")
                hook = handler(action.kind).on_cancel
                if hook is not None:
                    hook(action, None)
                _audit("delayed.expired", None, None, kind=action.kind, delayed_id=action.pk)
                tell_board(
                    f"Expired: {action.summary}",
                    f"No second board member agreed within {days} days to: {action.summary} "
                    f"(proposed by {name(action.proposed_by)}). Nothing was changed; it can be "
                    "proposed again.",
                    _url(action),
                )
                done += 1
        except IntegrityError:
            continue  # ended by another process a moment ago
    return done


def apply_due(now=None) -> int:
    """Carry out every open action whose notice period has passed (and end
    the proposals that expired)."""
    now = now or timezone.now()
    done = 0
    expire_due(now)
    from core import setup_mode

    # D-SETUPREOPEN: a reopening's 72 hours are up.
    setup_mode.end_lapsed_reopen(now)
    for action in _actions().order_by("proposed_at", "id"):
        st = state(action)
        if st.state != WAITING or st.effective_at is None or st.effective_at > now:
            continue
        try:
            with transaction.atomic():
                from core.models import DelayedAction

                # Append-only: an advisory lock, never a row lock (core.locks).
                lock(DelayedAction, action.pk)
                if state(action, list(action.events.all())).state != WAITING:
                    continue
                _apply(action)
                done += 1
        except IntegrityError:
            continue  # applied by another process a moment ago
        except Exception as exc:
            # One notice that cannot be carried out never holds up the later
            # ones: its own changes are rolled back, it ends as "not done"
            # and the board is told. The error's class only, never its text.
            logger.error(
                "delayed.apply_failed",
                extra={"kind": action.kind, "delayed_id": action.pk, "error": type(exc).__name__},
            )
            _fail(action)
    return done


def _fail(action) -> None:
    """End a notice whose handler raised as "failed", in its own transaction."""
    from core.models import DelayedAction

    try:
        with transaction.atomic():
            lock(DelayedAction, action.pk)
            if state(action, list(action.events.all())).state != WAITING:
                return
            _event(action, "failed", None, note=ERROR_NOTE)
            _audit(
                "delayed.failed",
                None,
                None,
                outcome="failure",
                kind=action.kind,
                delayed_id=action.pk,
            )
            tell_board(
                "Not done: " + action.summary,
                f"Did not take effect: {action.summary}. {ERROR_NOTE} It can be proposed again.",
                _url(action),
            )
    except Exception as exc:  # the next run tries again; later notices go on
        logger.error(
            "delayed.fail_record_failed",
            extra={"kind": action.kind, "delayed_id": action.pk, "error": type(exc).__name__},
        )


def board_items(user) -> list:
    """My items: open notices a board member may cancel or agree to."""
    if not policy.can(user, "delayed.cancel"):
        return []
    from core.my_items import Item

    items = []
    for action in open_actions():
        st = state(action)
        mine = action.proposed_by_id == user.pk
        decision = ()
        if st.state == WAITING_AGREEMENT:
            if mine:
                continue
            title, detail, due = action.summary, "Needs a second board member to agree", None
            end = expires_at(action)
            if end is not None:
                detail += f" by {when(end)}, or it lapses"
                due = timezone.localdate(end)
            # Decisions waiting for you (D134): agree or cancel with the others.
            if _known(action.kind):
                kind = handler(action.kind).decision_kind or (
                    "delayed_agree_sensitive" if _sensitive(action.kind) else "delayed_agree"
                )
                decision = (kind, action.pk)
            else:  # a retired feature: it can only be canceled, on its page
                detail = "This feature is no longer part of the portal: cancel it"
        else:
            title = action.summary
            detail = f"Takes effect {when(st.effective_at)} unless a board member cancels it"
            due = timezone.localdate(st.effective_at)
        items.append(
            Item(
                "Security",
                title,
                detail,
                _url(action) or "",
                "warning",
                due,
                nav="",
                icon="lock",
                decision=decision,
            )
        )
    return items
