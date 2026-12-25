"""Two board members shorten a self-service account recovery's wait (D104).

The wait of an account recovery (D58, ``recovery.wait_hours``, at least 48)
is what gives the real owner time to see the alerts and cancel when someone
else controls their mailbox. Shortening it keeps that protection in another
form:

* one board member **proposes** it, with a reason and how they confirmed it
  is really the person (in person with photo ID, a video call, or a call they
  placed to the number on file before the request; a choice and a short
  note, never an ID number);
* a **different** board member **approves** it;
* both pass a fresh passkey or authenticator check (core/fresh_mfa.py) in the
  page and again here; neither may act on their own account or a recovery in
  their own household (core/conflicts.py, own matters); the manager and
  sysadmins hold no such power (core/policy.py);
* once approved the recovery can be finished ``recovery.shortened_wait_hours``
  after the approval (never under 1 hour, a board setting with a floor), not
  at once: every alert channel the start notice used (each email address on
  file, the verified text number) and the other board members are told at
  each step, and the person can still cancel, from the alert or simply by
  signing in with their old passkey or app;
* every step is a new append-only record (RecoveryShortening and its one
  RecoveryShorteningDecision) and an audit event with ids and kinds only.

Finishing is unchanged: the person still asks for a link to their sign-in
email and finishes in that browser session (accounts.recovery.complete), and
the lock after a recovery still applies in full.
"""

from __future__ import annotations

import datetime
import re

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts import recovery as rec
from accounts.models import (
    AccountRecovery,
    IdentityCheck,
    RecoveryShortening,
    RecoveryShorteningDecision,
    ShorteningDecisionKind,
)
from audit.services import record_event
from core import conflicts, policy
from core.locks import lock
from core.scoping import system_access

# The floor and ceiling of the remaining wait after an approval, whatever the
# board's setting says (enforced when the value is saved and when it is read).
MIN_SHORTENED_HOURS = 1
MAX_SHORTENED_HOURS = 24
# A proposal not decided within this long lapses (or when the wait ends).
PROPOSAL_TTL = datetime.timedelta(hours=24)
# At most this many proposals per recovery: each one alerts every address.
MAX_PROPOSALS = 3
# Notes never carry ID, licence, account or phone numbers.
_NUMBER_RUN = re.compile(r"\d[\d\s\-./]{3,}\d")

AREA = "account recovery"


class ShortenError(ValueError):
    """Safe to show."""


def shortened_wait_hours() -> int:
    """The remaining wait after an approval (rule recovery.shortened_wait_hours)."""
    from community.rules import rule

    try:
        value = int(rule("recovery.shortened_wait_hours") or 0)
    except (TypeError, ValueError):
        value = 0
    return min(max(value, MIN_SHORTENED_HOURS), MAX_SHORTENED_HOURS)


def proposals(recovery: AccountRecovery) -> list[RecoveryShortening]:
    """Every proposal on this recovery, newest first, with its decision."""
    return list(
        RecoveryShortening.objects.unscoped("recovery shortenings")
        .filter(recovery=recovery)
        .select_related("proposed_by", "decision", "decision__decided_by")
    )


def _decision(row: RecoveryShortening) -> RecoveryShorteningDecision | None:
    try:
        return row.decision
    except RecoveryShorteningDecision.DoesNotExist:
        return None


def status_of(row: RecoveryShortening) -> str:
    """pending | approved | declined | withdrawn | lapsed"""
    decision = _decision(row)
    if decision is not None:
        return decision.decision
    if row.expires_at <= timezone.now() or row.recovery.status != "waiting":
        return "lapsed"
    return "pending"


def pending(recovery: AccountRecovery) -> RecoveryShortening | None:
    for row in proposals(recovery):
        if status_of(row) == "pending":
            return row
    return None


RULE = "accounts.recovery_shorten"  # its approval rule (D181, core.approval_rules)


def _check_fresh(request) -> None:
    from core import approval_rules, fresh_mfa

    if not approval_rules.fresh_on(RULE):
        return
    if request is None or not fresh_mfa.is_fresh(
        request, seconds=approval_rules.fresh_seconds(RULE)
    ):
        raise ShortenError(
            fresh_mfa.refusal(
                request,
                "Confirm it's you again with your passkey or authenticator app: nothing was "
                f"saved. The check lasts {fresh_mfa.window_words(request)}.",
                seconds=approval_rules.fresh_seconds(RULE),
            )
        )


def _own(actor, recovery: AccountRecovery) -> bool:
    return actor.pk == recovery.subject_id or conflicts.own_matter(actor, recovery)


def _refuse_own(actor, recovery: AccountRecovery, action: str, request) -> None:
    if actor.pk == recovery.subject_id:
        conflicts.audit_refusal(actor, recovery, area=AREA, action=action, request=request)
        raise ShortenError("This is your own account: another board member handles it.")
    conflicts.refuse(actor, recovery, area=AREA, action=action, request=request, error=ShortenError)


def _refuse_real_login(recovery: AccountRecovery) -> None:
    """Demo mode (D97): a persona never changes a real login's recovery."""
    from core.demo_mode import refuse_real_target

    refuse_real_target(user_id=recovery.subject_id, error=ShortenError)


def _clean_text(value: str, what: str, limit: int) -> str:
    value = " ".join((value or "").split())
    if not value:
        raise ShortenError(f"Write {what}.")
    if len(value) > limit:
        raise ShortenError(f"Keep {what} under {limit} characters.")
    if _NUMBER_RUN.search(value):
        raise ShortenError(
            f"Leave numbers out of {what}: never an ID, license, account or phone number."
        )
    return value


def propose_refusal(actor, recovery: AccountRecovery) -> str:
    """Why ``actor`` cannot propose a shorter wait now ("" when they can).
    For the page; the service checks everything again."""
    if not policy.can(actor, "account_recovery.shorten_propose"):
        return "Only board members can shorten a recovery's wait."
    if _own(actor, recovery):
        return conflicts.note_for(recovery, actor)
    if recovery.status != "waiting":
        return "The recovery is not waiting any more."
    if recovery.shortened:
        return "The wait was already shortened."
    if pending(recovery) is not None:
        return "A shorter wait is already waiting for a second board member."
    hours = shortened_wait_hours()
    if recovery.ready_at - timezone.now() <= datetime.timedelta(hours=hours):
        return f"Less than {hours} hours of the wait are left: let it run."
    if len(proposals(recovery)) >= MAX_PROPOSALS:
        return "A shorter wait was asked for too many times on this recovery."
    return ""


def decide_refusal(actor, row: RecoveryShortening) -> str:
    """Why ``actor`` cannot approve or decline ``row`` ("" when they can)."""
    if not policy.can(actor, "account_recovery.shorten_approve"):
        return "Only board members can approve a shorter wait."
    if status_of(row) != "pending":
        return "This proposal is not waiting for a decision."
    from core import approval_rules

    if actor.pk == row.proposed_by_id and not approval_rules.starter_could_finish(
        RULE, actor, started_at=row.proposed_at
    ):
        return "A different board member must approve a shorter wait you proposed."
    if _own(actor, row.recovery):
        return conflicts.note_for(row.recovery, actor)
    return ""


# --- Steps ----------------------------------------------------------------------------


def propose(
    recovery: AccountRecovery,
    *,
    actor,
    reason: str,
    identity_check: str,
    identity_note: str,
    request,
) -> RecoveryShortening:
    """A board member who confirmed it is really the person proposes ending
    the wait early. Nothing changes until it is approved (by a second board
    member unless the Approval rules page lets the proposer approve)."""
    policy.require(actor, "account_recovery.shorten_propose")
    _refuse_real_login(recovery)
    _check_fresh(request)
    _refuse_own(actor, recovery, "shorten_propose", request)
    if identity_check not in IdentityCheck.values:
        raise ShortenError("Choose how you confirmed it is really the person.")
    reason = _clean_text(reason, "the reason", 300)
    identity_note = _clean_text(identity_note, "how you confirmed it", 200)
    with transaction.atomic(), system_access("propose shorter recovery wait"):
        row = AccountRecovery.objects.select_for_update().get(pk=recovery.pk)
        refusal = propose_refusal(actor, row)
        if refusal:
            raise ShortenError(refusal)
        now = timezone.now()
        proposal = RecoveryShortening.objects.create(
            recovery=row,
            proposed_by=actor,
            proposed_at=now,
            reason=reason,
            identity_check=identity_check,
            identity_note=identity_note,
            expires_at=min(now + PROPOSAL_TTL, row.ready_at),
        )
        # Full check 2026-12-17 SEC-004: the notice says what the Approval
        # rules page asks for now (a second board member, or the proposer's
        # own approval when one is enough), never more than is true.
        from core import approval_rules

        if approval_rules.needs_second(RULE):
            who_agrees = "A second board member must agree before anything changes."
            board_who = "A different board member must approve or decline it"
        else:
            who_agrees = (
                "Nothing changes until it is approved; under the board's approval rules "
                "the same board member may approve it."
            )
            board_who = "A board member must approve or decline it"
        emails, sms, board = _notify(
            row,
            actor,
            person_subject="The board was asked to shorten your account recovery",
            person_text=(
                "A board member says they confirmed with you that you asked to recover the "
                "sign-in to your account, and asked to shorten the waiting period. " + who_agrees
            ),
            sms_what="a board member asked to shorten the wait to recover your sign-in",
            board_subject="Approve or decline: shorten an account recovery's wait",
            board_text=(
                "{actor} confirmed who it is ({check}) and asked to shorten the wait of the "
                "account recovery for {who}. " + board_who + ", with a fresh passkey or "
                "authenticator check:"
            ),
            check=IdentityCheck(identity_check).label,
        )
        record_event(
            "account_recovery.shorten_proposed",
            actor=actor,
            request=request,
            target=row.subject,
            metadata={
                "recovery_id": row.pk,
                "user_id": row.subject_id,
                "shortening_id": proposal.pk,
                "identity_check": identity_check,
                "emails": emails,
                "sms": sms,
                "board": board,
            },
        )
    return proposal


def decide(row: RecoveryShortening, *, actor, decision: str, request) -> RecoveryShorteningDecision:
    """approve (a different board member), decline (another board member) or
    withdraw (the proposer). Each is one new append-only decision record."""
    if decision not in ("approve", "decline", "withdraw"):
        raise ShortenError("Choose approve, decline or withdraw.")
    permission = (
        "account_recovery.shorten_propose"
        if decision == "withdraw"
        else "account_recovery.shorten_approve"
    )
    policy.require(actor, permission)
    _refuse_real_login(row.recovery)
    _check_fresh(request)
    if decision == "withdraw" and actor.pk != row.proposed_by_id:
        raise ShortenError("Only the board member who proposed it can withdraw it.")
    alone = ""
    if decision != "withdraw":
        if actor.pk == row.proposed_by_id:
            # Its approval rule (D181): by default a different board member.
            from core import approval_rules

            if decision == "approve":
                alone = approval_rules.alone(RULE, actor, request, started_at=row.proposed_at)
            if not alone:
                raise ShortenError(
                    approval_rules.refusal(
                        RULE,
                        "A different board member must approve or decline a shorter wait you "
                        "proposed.",
                    )
                )
        _refuse_own(actor, row.recovery, f"shorten_{decision}", request)
    with transaction.atomic(), system_access("decide shorter recovery wait"):
        recovery = AccountRecovery.objects.select_for_update().get(pk=row.recovery_id)
        # Proposals are append-only: an advisory lock, never a row lock
        # (the runtime role may not lock their rows), then a fresh read.
        lock(RecoveryShortening, row.pk)
        proposal = RecoveryShortening.objects.unscoped("decide shortening").get(pk=row.pk)
        proposal.recovery = recovery
        if (
            RecoveryShorteningDecision.objects.unscoped("decided?")
            .filter(shortening=proposal)
            .exists()
            or status_of(proposal) != "pending"
        ):
            raise ShortenError("This proposal is not waiting for a decision.")
        now = timezone.now()
        if decision == "approve":
            out = _approve(recovery, proposal, actor, now, request)
            if alone:
                from core import approval_rules

                approval_rules.record_alone(
                    RULE, actor, request, "account_recovery.shorten", proposal, basis=alone
                )
            return out
        kind = (
            ShorteningDecisionKind.WITHDRAWN
            if decision == "withdraw"
            else ShorteningDecisionKind.DECLINED
        )
        out = RecoveryShorteningDecision.objects.create(
            shortening=proposal, decision=kind, decided_by=actor, decided_at=now
        )
        verb = "withdrawn" if decision == "withdraw" else "declined"
        _notify(
            recovery,
            actor,
            person_subject="Your account recovery keeps its full wait",
            person_text=(
                f"The request to shorten the waiting period of your account recovery was "
                f"{verb}. It can be finished from {rec.when(recovery.effective_ready_at)}, "
                "as before."
            ),
            sms_what="",
            board_subject=f"Shorter account recovery wait {verb}",
            board_text=(
                f"{{actor}} {verb} the shorter wait for the account recovery of {{who}}. "
                "It keeps its full wait:"
            ),
        )
        record_event(
            f"account_recovery.shorten_{verb}",
            actor=actor,
            request=request,
            target=recovery.subject,
            metadata={
                "recovery_id": recovery.pk,
                "user_id": recovery.subject_id,
                "shortening_id": proposal.pk,
            },
        )
    return out


def _approve(recovery, proposal, actor, now, request) -> RecoveryShorteningDecision:
    hours = shortened_wait_hours()
    new_ready = now + datetime.timedelta(hours=hours)
    if recovery.shortened:
        raise ShortenError("The wait was already shortened.")
    if new_ready >= recovery.ready_at:
        raise ShortenError(f"Less than {hours} hours of the wait are left: let it run.")
    out = RecoveryShorteningDecision.objects.create(
        shortening=proposal,
        decision=ShorteningDecisionKind.APPROVED,
        decided_by=actor,
        decided_at=now,
        min_hours=hours,
        ready_at=new_ready,
    )
    recovery.shortened_ready_at = new_ready
    recovery.save(update_fields=["shortened_ready_at"])
    ready = rec.when(new_ready)
    who = "A board member" if actor.pk == proposal.proposed_by_id else "Two board members"
    emails, sms, board = _notify(
        recovery,
        actor,
        person_subject="Your account recovery's wait was shortened",
        person_text=(
            f"{who} confirmed that you asked to recover the sign-in to your "
            f"account and shortened the waiting period. If it was you: from {ready} you can "
            "finish it. Ask for a new link on the sign-in help page then.\n\n"
            f"Nothing changes before {ready}."
        ),
        sms_what=f"the board shortened the wait to recover your sign-in; it can finish at {ready}",
        board_subject="Account recovery wait shortened",
        board_text=(
            "{actor} approved the shorter wait for the account recovery of {who}. It can be "
            f"finished from {ready}; the person and every address on file were told and can "
            "still cancel until then. Cancel it here if anything looks wrong:"
        ),
    )
    record_event(
        "account_recovery.shortened",
        actor=actor,
        request=request,
        target=recovery.subject,
        metadata={
            "recovery_id": recovery.pk,
            "user_id": recovery.subject_id,
            "shortening_id": proposal.pk,
            "min_hours": hours,
            "emails": emails,
            "sms": sms,
            "board": board,
        },
    )
    return out


# --- Notices ----------------------------------------------------------------------------


def _notify(
    recovery: AccountRecovery,
    actor,
    *,
    person_subject: str,
    person_text: str,
    sms_what: str,
    board_subject: str,
    board_text: str,
    check: str = "",
) -> tuple[int, bool, int]:
    """Every email address on file and (for the steps that bring the finish
    closer) the verified text number, as the start notice does; and every
    other board member. Returns counts for the audit."""
    from community.services import board_emails, person_and_homes

    emails, number = rec._contacts(recovery.subject)
    rec._mail(
        emails,
        person_subject,
        f"{person_text}\n\nIf this wasn't you, cancel: sign in as usual with your passkey or "
        f"authenticator app (that cancels it at once), or open\n{rec._status_url()}\nor call "
        f"the board.\n\n-- \n{settings.SITE_NAME}",
    )
    sent_sms = rec._text(number, sms_what) if (number and sms_what) else False
    name, homes = person_and_homes(recovery.subject)
    who = f"{name} ({', '.join(homes)})" if homes else name
    actor_name, _homes = person_and_homes(actor)
    others = [e for e in board_emails() if e and e != (actor.email or "").lower()]
    url = rec._absolute(reverse("recovery_board", args=[recovery.pk]))
    rec._mail(
        others,
        board_subject,
        f"{board_text.format(actor=actor_name, who=who, check=check)}\n{url}\n\n"
        f"-- \n{settings.SITE_NAME}",
        board=True,
    )
    return len(emails), sent_sms, len(others)
