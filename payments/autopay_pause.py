"""Pause every automatic payment at once (G6, go-live plan; owner 2026-12-21).

On April 1 the portal posts its first charge and automatic payments collect
it. If something is wrong (a wrong amount, a wrong opening balance), the
board needs one stop button rather than pausing home by home.

* **Pause all**: one board member, at once, with a fresh passkey or
  authenticator check and a reason. Nothing new is charged while paused:
  ``payments.autopay.run`` skips the monthly and yearly charges, retries and
  approved large payments, and ``sending`` stops a run already under way and
  the resend of one Stripe never received. Payments already sent are still
  followed. Each
  owner's own autopay setting is unchanged, so resuming needs nothing from
  them.
* **Resume**: a board member asks and a different board member agrees
  (approval rule ``payments.autopay_resume``), because it starts charges
  again. A month's charge missed while paused is charged within the usual
  window after the due day (``autopay.CHARGE_WINDOW_DAYS``); after that the
  owners pay it themselves.
* Audited by setting name (``payments.autopay_pause_changed``) and the board
  is emailed each time. Owners on autopay see a line on My account while
  paused.
"""

from __future__ import annotations

import contextlib

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import policy, request_cache

PERMISSION = "payments.manage"  # the board
RULE = "payments.autopay_resume"
KIND = "payments.autopay_resume"
SETTING = "autopay.pause_all"

# Release 0.155 stand-in SIR-503 / review BUG-001: never promise that owners
# need do nothing. A month whose charge window (the due day plus
# ``autopay.CHARGE_WINDOW_DAYS``) closes during the pause is not charged on
# resume, so the line says so.
OWNER_LINE = (
    "Automatic payments are paused by the board for now: nothing is charged automatically "
    "until they resume. A payment that comes due while they are paused is charged when they "
    "resume if that is within a week of its due day; if it is later, pay it here on My account."
)


# Held by the portal itself after a restore from a backup (core/restored.py).
RESTORE_LINE = (
    "Automatic payments are waiting while the portal checks which online payments it already "
    "has: nothing is charged automatically until that is done. If yours is still not taken a "
    "week after its due day, pay it here on My account."
)


RESTORE_BOARD_LINE = (
    "Automatic payments wait after the restore from a backup, until the portal knows which online "
    "payments were made since. System administration → Backups → Restore from a backup shows "
    "what is missing, and a sysadmin can resume them there."
)


def owner_line() -> str:
    """What owners read while nothing is charged automatically."""
    return OWNER_LINE if state().paused or not _restored() else RESTORE_LINE


class PauseError(Exception):
    """A refusal; the message is safe to show."""


def _row():
    from payments.models import AutopayPauseAll

    return AutopayPauseAll.get()


def paused() -> bool:
    """Every automatic payment is paused."""
    try:
        if request_cache.remember("autopay.pause_all", _row).paused:
            return True
    except Exception:  # unreadable (a migration pending): charge nothing
        return True
    return _restored()


def _restored() -> bool:
    """Right after a restore from a backup nothing new is charged until the
    portal knows what was paid since (``core.restored``): the restored
    records have forgotten those payments."""
    from core import restored

    return restored.holding_now()


@contextlib.contextmanager
def sending():
    """Held around each new automatic payment sent to Stripe: yields whether
    it may go. The setting's row stays locked while it is sent, and ``pause``
    takes the same lock, so once a pause has returned nothing new is sent,
    not by a run already under way either (read from the database, never from
    the request's cache)."""
    from payments.models import AutopayPauseAll

    with transaction.atomic():
        row = AutopayPauseAll.objects.select_for_update().get(pk=AutopayPauseAll.get().pk)
        yield not row.paused and not _restored()


def paused_now() -> bool:
    """``paused`` read from the database, for a run already under way."""
    from payments.models import AutopayPauseAll

    return AutopayPauseAll.objects.filter(paused=True).exists() or _restored()


def state():
    return request_cache.remember("autopay.pause_all", _row)


def pending():
    from core import delayed

    found = delayed.open_actions(KIND)
    return found[0] if found else None


def _audit(actor, request, *, on: bool, delayed_id=None) -> None:
    from audit.services import record_event

    metadata = {"setting": SETTING, "on": on}
    if delayed_id:
        metadata["delayed_id"] = delayed_id
    record_event(
        "payments.autopay_pause_changed",
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        target=_row(),
        metadata=metadata,
    )


def _tell_board(subject: str, body: str) -> None:
    from core import delayed

    delayed.tell_board(subject, body, reverse("online_payments") + "#autopay-pause")


def _board(actor) -> bool:
    return bool(actor) and policy.roles_for(actor).has(policy.BOARD)


def pause(*, actor, request=None, reason: str) -> None:
    """One board member pauses every automatic payment, at once."""
    from core import demo_mode, fresh_mfa
    from payments.models import AutopayPauseAll

    policy.require(actor, PERMISSION)
    if not _board(actor):
        raise PauseError("Only a board member pauses automatic payments.")
    demo_mode.refuse_switched(request, error=PauseError)
    reason = " ".join((reason or "").split())[:200]
    if not reason:
        raise PauseError("Say why automatic payments are paused.")
    if request is None or not fresh_mfa.is_fresh(request):
        raise PauseError(fresh_mfa.refusal(request))
    with transaction.atomic():
        row = AutopayPauseAll.objects.select_for_update().get(pk=AutopayPauseAll.get().pk)
        if row.paused:
            raise PauseError("Automatic payments are already paused.")
        row.paused = True
        row.reason = reason
        row.changed_at = timezone.now()
        row.changed_by = actor
        row.save(update_fields=["paused", "reason", "changed_at", "changed_by"])
        request_cache.forget("autopay.pause_all")
        _audit(actor, request, on=True)
        _tell_board(
            "Every automatic payment is paused",
            "A board member paused every automatic payment: nothing new is charged "
            "automatically until the board resumes them (a second board member agrees). "
            "Payments already sent are still followed. The reason is on the Online payments "
            "page.",
        )


def propose_resume(*, actor, request=None):
    """A board member asks to resume automatic payments; a different board
    member agrees (the approval rule's fallbacks may let one finish alone)."""
    from core import approval_rules, demo_mode
    from core.locks import lock

    policy.require(actor, PERMISSION)
    if not _board(actor):
        raise PauseError("Only a board member resumes automatic payments.")
    demo_mode.refuse_switched(request, error=PauseError)
    approval_rules.require_fresh(RULE, request, error=PauseError)
    with transaction.atomic():
        lock("autopay.pause_all", 1)
        if not paused():
            raise PauseError("Automatic payments are not paused.")
        if pending() is not None:
            raise PauseError("Resuming is already waiting for a second board member.")
        return approval_rules.propose(
            RULE,
            KIND,
            actor=actor,
            request=request,
            summary="Resume every automatic payment",
            delay_hours=0,
        )


def _apply_resume(action) -> str:
    from payments.models import AutopayPauseAll

    row = AutopayPauseAll.objects.select_for_update().get(pk=AutopayPauseAll.get().pk)
    if not row.paused:
        return "Automatic payments were not paused."
    row.paused = False
    row.changed_at = timezone.now()
    row.changed_by_id = action.proposed_by_id
    row.save(update_fields=["paused", "changed_at", "changed_by"])
    request_cache.forget("autopay.pause_all")
    _audit(policy.SYSTEM, None, on=False, delayed_id=action.pk)
    return ""


def _url(action) -> str:
    return reverse("online_payments") + "#autopay-pause"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply_resume,
            url=_url,
            area="Money: payments and disbursements",
            rule_key=RULE,
            refuse_switched=True,
            expires_hours=7 * 24,
        ),
    )


def board_context(request) -> dict | None:
    """The Online payments page's card: the state, a waiting resume, who may act."""
    if not policy.can(request.user, PERMISSION):
        return None
    from core import delayed

    waiting = pending()
    board = _board(request.user)
    from payments import opening_hold

    return {
        "opening_wait": RESTORE_BOARD_LINE if _restored() else opening_hold.board_words(),
        "row": state(),
        "waiting": delayed.state(waiting) if waiting is not None else None,
        "can_act": board,
        "can_agree": bool(
            waiting is not None and board and delayed.could_agree(waiting, request.user)
        ),
    }
