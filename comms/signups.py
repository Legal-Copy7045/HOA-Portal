"""Sign-ups open while the pre-launch message hold is on (G1/G2, go-live plan;
owner 2026-12-21: "open up the production environment for people to be
able to create their accounts and setup their payments, but nothing be done
until the first assessment is posted in April").

While the hold (D173, ``comms/mailhold.py``) is on, nothing reaches owners.
Opening sign-ups lets exactly the mail an owner needs to make an account
through: the sign-in mail ``core.email.signin_mail`` marks (sign-in and
email codes, invitations and co-owner invites, "your account was activated",
"this wasn't me", recovery links), phone sign-in codes and number
confirmations, and the home invitation letters (``accounts.rollout``) through
the print-and-mail service. Statements, notices, announcements, reminders
and every other message stay held.

* Opening: a board member proposes it with a fresh passkey or authenticator
  check, and a different board member agrees (approval rule
  ``mail_hold.signups_open``, ``core.delayed`` kind ``mail_hold.signups_open``);
  the board is emailed at each step and when it opens.
* Closing: one board member or a sysadmin, at once (it holds more, never
  less). Switching the hold back on closes sign-ups too.
* Each change is audited by setting name (``comms.signups_changed``).
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import policy, request_cache

RULE = "mail_hold.signups_open"
KIND = "mail_hold.signups_open"
SETTING = "mail_hold.signups"


class SignupsError(Exception):
    """A refusal; the message is safe to show."""


def _board(actor) -> bool:
    return bool(actor) and policy.roles_for(actor).has(policy.BOARD)


def pending():
    """The waiting proposal to open sign-ups, or None."""
    from core import delayed

    found = delayed.open_actions(KIND)
    return found[0] if found else None


def _audit(actor, request, *, open_: bool, delayed_id=None) -> None:
    from audit.services import record_event
    from comms import mailhold

    metadata = {"setting": SETTING, "on": open_}
    if delayed_id:
        metadata["delayed_id"] = delayed_id
    record_event(
        "comms.signups_changed",
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        target=mailhold.state(),
        metadata=metadata,
    )


def _tell_board(kind: str) -> None:
    from community.tasks import notify_board

    transaction.on_commit(lambda: notify_board.defer(kind=kind))


def propose_open(*, actor, request=None):
    """A board member asks to open sign-ups; it opens when a different board
    member agrees (or as the approval rule's fallbacks allow)."""
    from comms import mailhold
    from core import approval_rules, demo_mode
    from core.locks import lock

    policy.require(actor, mailhold.OPEN)
    if not _board(actor):
        raise SignupsError("Only a board member opens sign-ups.")
    demo_mode.refuse_switched(request, error=SignupsError)
    approval_rules.require_fresh(RULE, request, error=SignupsError)
    with transaction.atomic():
        lock("mail_hold.signups", 1)
        if not mailhold.setting_on():
            raise SignupsError("Mail to the community is already open, so sign-up mail goes out.")
        if mailhold.signups_open():
            raise SignupsError("Sign-ups are already open.")
        if pending() is not None:
            raise SignupsError("Opening sign-ups is already waiting for a second board member.")
        return approval_rules.propose(
            RULE,
            KIND,
            actor=actor,
            request=request,
            summary="Open owner sign-ups while the pre-launch message hold is on",
            delay_hours=0,
        )


def _apply_open(action) -> str:
    """The second board member agreed: sign-ups open."""
    from comms.models import MailHold

    row = MailHold.objects.select_for_update().get(pk=MailHold.get().pk)
    if not row.on:
        return "Mail to the community was already open."
    if row.signups_open:
        return "Sign-ups were already open."
    row.signups_open = True
    row.signups_changed_at = timezone.now()
    row.signups_changed_by_id = action.proposed_by_id
    row.save(update_fields=["signups_open", "signups_changed_at", "signups_changed_by"])
    request_cache.forget("mailhold.")
    _audit(policy.SYSTEM, None, open_=True, delayed_id=action.pk)
    _tell_board("signups_opened")
    return ""


def _url(action) -> str:
    return reverse("mail_hold")


def cancel_waiting(*, actor, request=None) -> bool:
    """End a waiting proposal to open sign-ups; whether there was one.

    Called before the MailHold row is locked: a second board member's
    agreement locks the proposal and then that row, so the same order here
    keeps the two from waiting for each other (#440 SIR-1153)."""
    from core import delayed
    from core.locks import lock
    from core.models import DelayedAction

    waiting = pending()
    if waiting is None:
        return False
    lock(DelayedAction, waiting.pk)
    # Agreed to, canceled or lapsed while waiting for the lock: read it again.
    waiting = pending()
    if waiting is None:
        return False
    try:
        delayed.cancel(waiting, actor=actor, request=request, note="Sign-ups closed", _system=True)
    except delayed.DelayedError:
        return False  # it had already ended
    return True


def close(*, actor, request=None, quiet: bool = False) -> bool:
    """One board member or a sysadmin closes sign-ups at once. Returns
    whether anything changed. ``quiet``: called while switching the hold
    back on, which tells the board itself."""
    from comms import mailhold
    from comms.models import MailHold

    if actor is not policy.SYSTEM:
        policy.require(actor, mailhold.CLOSE)
    with transaction.atomic():
        # A waiting proposal ends too: closing always holds more.
        canceled = cancel_waiting(actor=actor, request=request)
        row = MailHold.objects.select_for_update().get(pk=MailHold.get().pk)
        if not row.signups_open:
            if not quiet and not canceled:
                raise SignupsError("Sign-ups are already closed.")
            return canceled
        row.signups_open = False
        row.signups_changed_at = timezone.now()
        row.signups_changed_by = None if actor is policy.SYSTEM else actor
        row.save(update_fields=["signups_open", "signups_changed_at", "signups_changed_by"])
        request_cache.forget("mailhold.")
        _audit(actor, request, open_=False)
        if not quiet:
            _tell_board("signups_closed")
    return True


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply_open,
            url=_url,
            area="Communications",
            rule_key=RULE,
            refuse_switched=True,
            expires_hours=7 * 24,
        ),
    )
