"""The other decisions in "Decisions waiting for you" (D134, core/decisions.py).

Batch kinds (decided together, each recorded through its own service with
all its rules; only the sensitive ones ask for a fresh check, D168):

* ``seat_nomination``: a proposed board seat (a second board member, never
  the proposer or the nominee; sensitive: a fresh check;
  ``community.services.decide_seat_nomination``);
* ``sysadmin_nomination``: granting sysadmin (sensitive: a fresh check;
  ``approve_sysadmin`` / ``decline_sysadmin``);
* ``delayed_agree`` / ``delayed_agree_sensitive``: a delayed change waiting
  for a second board member to agree, or to be cancelled (``core.delayed``;
  lowering the security level and keeping fewer backups are sensitive).

Kinds decided one at a time (``batch=False``), listed with their own button
or link and never recorded by ``record_all``:

* ``mfa_reset``: a sign-in reset; approving it shows a one-time enrollment
  code to that approver only, so it cannot go into a batch (owner, D134);
* ``key_change``: a Keys and connections change, confirmed on its own page
  (a fresh check; a Stripe key change also a tick that it was confirmed
  in person, D135);
* ``recovery_shorten``: a shorter account recovery wait (D104), decided on
  its page after reading the identity check;
* ``resolution_consent``: an older written consent on Resolutions;
* ``agenda_reply``: an owner's topic closed with a reply, which a second
  board member must agree on its agenda item;
* ``presidents_letter``: an Annual Board Letter another board member sent for
  approval (D128), approved or sent back on its page after reading it;
* ``write_off``: a bad-debt write-off another board member or the manager
  proposed (owner report 2026-12-12), approved or declined on its page.
"""

from __future__ import annotations

from core import batch_decisions
from core.scoping import system_access


class DecisionError(ValueError):
    pass


def _seat(target_id, choice, note, actor, request) -> None:
    from community import services
    from community.models import BoardSeatNomination

    with system_access("batch decision: board seat"):
        nomination = BoardSeatNomination.objects.select_related("person").filter(pk=target_id)
        nomination = nomination.first()
    if nomination is None:
        raise DecisionError("This board seat proposal no longer exists.")
    if nomination.person.user_id == getattr(actor, "pk", None):
        raise DecisionError("This proposal is about you: another board member decides it.")
    services.decide_seat_nomination(
        nomination, approve=choice == batch_decisions.APPROVE, actor=actor, request=request
    )


def _sysadmin(target_id, choice, note, actor, request) -> None:
    from community import services
    from community.models import SysadminNomination

    with system_access("batch decision: sysadmin nomination"):
        nomination = SysadminNomination.objects.select_related("person").filter(pk=target_id)
        nomination = nomination.first()
    if nomination is None:
        raise DecisionError("This nomination no longer exists.")
    if nomination.person.user_id == getattr(actor, "pk", None):
        raise DecisionError("This nomination is about you: another board member decides it.")
    if choice == batch_decisions.APPROVE:
        services.approve_sysadmin(nomination, actor=actor, request=request)
    else:
        services.decline_sysadmin(nomination, actor=actor, request=request)


def _delayed(target_id, choice, note, actor, request) -> None:
    from core import delayed
    from core.models import DelayedAction

    action = DelayedAction.objects.filter(pk=target_id).first()
    if action is None:
        raise DecisionError("This change no longer exists.")
    try:
        if choice == batch_decisions.APPROVE:
            delayed.agree(action, actor=actor, request=request)
        else:
            delayed.cancel(action, actor=actor, request=request, note=note)
    except delayed.DelayedError as exc:
        raise DecisionError(str(exc)) from exc


batch_decisions.register(
    "seat_nomination",
    _seat,
    label="Proposed board seats",
    object_word="Decline",
    sensitive=True,
    needs_reason=False,
)
batch_decisions.register(
    "sysadmin_nomination",
    _sysadmin,
    label="Sysadmin nominations",
    object_word="Decline",
    sensitive=True,
    needs_reason=False,
)
batch_decisions.register(
    "delayed_agree",
    _delayed,
    label="Changes waiting for a second board member",
    object_word="Cancel",
    needs_reason=False,
)
batch_decisions.register(
    "delayed_agree_sensitive",
    _delayed,
    label="Changes waiting for a second board member",
    object_word="Cancel",
    sensitive=True,
    needs_reason=False,
)
# Decided one at a time (never in a batch).
batch_decisions.register("mfa_reset", None, label="Sign-in resets", batch=False)
batch_decisions.register("key_change", None, label="Key changes", batch=False)
batch_decisions.register(
    "recovery_shorten", None, label="Shorter account recovery waits", batch=False
)
batch_decisions.register(
    "resolution_consent", None, label="Written consents on Resolutions", batch=False
)
# Issue 693: each is read and approved on its own page, never in a batch.
batch_decisions.register("live_minutes", None, label="Meeting minutes to approve", batch=False)
batch_decisions.register("owner_notice", None, label="Notices to owners to approve", batch=False)
batch_decisions.register("agenda_reply", None, label="Replies to owners' topics", batch=False)
batch_decisions.register(
    "presidents_letter", None, label="Annual Board Letters to approve", batch=False
)
# Owner report 2026-12-12: a proposed write-off waited unseen; decided on its
# own page (never in a batch: D203 keeps write-offs one at a time).
batch_decisions.register("write_off", None, label="Write-offs to approve", batch=False)
# 0.105.0 review EXP-006: reopening initial setup mode is agreed on its own
# page (with its confirmation), never in a batch.
batch_decisions.register(
    "setup_reopen", None, label="Requests to reopen initial setup mode", batch=False
)
