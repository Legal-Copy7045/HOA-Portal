"""Suspend and remove a login (D-SUSPEND, owner 2026-12-03): the pages.
The rules are ``accounts.suspension``'s. A login is found through the
viewer's scoped people (the board) or the board and staff logins (the
sysadmin, who sees no homeowner); anything else is 404."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts import suspension
from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent
from community.models import Person
from core import policy


def _is_board(user) -> bool:
    return policy.roles_for(user).has(policy.BOARD)


def _subject(request, user_pk: int):
    """(login, person or None) the viewer may act on, else 404."""
    if _is_board(request.user):
        person = (
            Person.objects.for_user(request.user)
            .filter(user_id=user_pk)
            .select_related("user")
            .first()
        )
        if person is not None:
            return person.user, person
    user = suspension.staff_login(user_pk) if policy.is_sysadmin(request.user) else None
    if user is None:
        raise Http404
    return user, None


def _back(request, person) -> str:
    if person is not None and request.POST.get("from") == "person":
        return reverse("person_detail", args=[person.pk]) + "#login"
    return reverse("suspended_logins")


def _event(request, pk, kind) -> LoginStatusEvent:
    return get_object_or_404(
        LoginStatusEvent.objects.for_user(request.user).select_related("subject"),
        pk=pk,
        kind=kind,
    )


def _run(request, back, fn, done):
    """``done``: the success message, or a function of the step's result."""
    try:
        result = fn()
    except suspension.SuspensionFreshCheckNeeded as exc:
        from core import fresh_mfa

        messages.info(request, str(exc))
        return fresh_mfa.resume_prompt(request, back)
    except suspension.SuspensionError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    messages.success(request, done(result) if callable(done) else done)
    return redirect(back)


@login_required
def suspended_logins(request):
    """Suspended logins, removals waiting and removed logins: the board
    sees every login, the sysadmin board and staff logins only."""
    policy.require(request.user, suspension.VIEW)
    data = suspension.listing(request.user)
    board = _is_board(request.user)
    waiting = suspension.waiting_for(request.user) if board else []
    waiting_ids = {e.pk for _step, e, _name in waiting}
    staff = []
    if policy.can(request.user, suspension.SUSPEND):
        suspended_ids = {r.user.pk for r in data["suspended"]} | {
            r.user.pk for r in data["removed"]
        }
        staff = [
            (u, name)
            for u, name in suspension.staff_logins()
            if u.pk != request.user.pk and u.pk not in suspended_ids and u.is_active
        ]
    for r in data["removals"]:
        # The removal's approval rule (D181): who may approve, and whether
        # the proposer may now approve alone (after the notice).
        r.terms = suspension.removal_terms(r.state.proposal.at)
        r.self_approve = (
            board
            and r.state.proposal.by_id == request.user.pk
            and suspension.proposer_may_approve(r.state.proposal, request.user)
        )
    for r in data["suspended"]:
        r.self_confirm = (
            board
            and r.state.waiting_confirmation
            and suspension.suspender_may_confirm(r.state.suspension, request.user)
        )
    if policy.can(request.user, suspension.LIFT):
        for r in data["suspended"]:
            if suspension.party_refusal(request.user, r.user):
                continue
            r.can_lift = True
            r.lift_refusal = suspension.lift_refusal(request.user, r.state.suspension, r.state)
    return render(
        request,
        "accounts/suspended_logins.html",
        {
            **data,
            "board": board,
            "waiting": waiting,
            "waiting_ids": waiting_ids,
            "staff_logins": staff,
            "reasons": LoginReason.choices,
        },
    )


@login_required
@require_POST
def login_suspend(request, pk):
    policy.require(request.user, suspension.SUSPEND)
    user, person = _subject(request, pk)
    back = _back(request, person)
    return _run(
        request,
        back,
        lambda: suspension.suspend(
            user,
            actor=request.user,
            reason=request.POST.get("reason", ""),
            note=request.POST.get("note", "")[:300],
            request=request,
        ),
        "Suspended. They are signed out everywhere and can't sign in.",
    )


@login_required
@require_POST
def login_suspend_staff(request):
    """The Suspended logins form: a board or staff login chosen from the
    list (the sysadmin's way in; the board's too)."""
    policy.require(request.user, suspension.SUSPEND)
    who = request.POST.get("who", "")
    user = suspension.staff_login(int(who)) if who.isdigit() else None
    if user is None:
        messages.error(request, "Choose whose login to suspend.")
        return redirect("suspended_logins")
    return _run(
        request,
        reverse("suspended_logins"),
        lambda: suspension.suspend(
            user,
            actor=request.user,
            reason=request.POST.get("reason", ""),
            note=request.POST.get("note", "")[:300],
            request=request,
        ),
        "Suspended. They are signed out everywhere and can't sign in.",
    )


@login_required
@require_POST
def login_suspension_confirm(request, pk):
    policy.require(request.user, suspension.CONFIRM)
    event = _event(request, pk, LoginEventKind.SUSPENDED)
    return _run(
        request,
        reverse("suspended_logins"),
        lambda: suspension.confirm(event, actor=request.user, request=request),
        lambda row: (
            "Confirmed. The suspension no longer lifts by itself."
            if not suspension.state_of(row.subject).waiting_confirmation
            else "Your confirmation is recorded. A second board member must confirm it too, or "
            "it lifts by itself on time."
        ),
    )


@login_required
@require_POST
def login_suspension_lift(request, pk):
    policy.require(request.user, suspension.LIFT)
    event = _event(request, pk, LoginEventKind.SUSPENDED)
    _user, person = _subject(request, event.subject_id)
    return _run(
        request,
        _back(request, person),
        lambda: suspension.lift(event, actor=request.user, request=request),
        _lifted_words,
    )


def _lifted_words(row) -> str:
    if row.kind == LoginEventKind.LIFT_AGREED:
        return "Your agreement is recorded. A second board member lifts it."
    if not row.subject.is_active:
        return "Lifted. The login stays switched off: it was switched off by other means."
    return "Lifted. They can sign in again."


@login_required
@require_POST
def login_remove_propose(request, pk):
    policy.require(request.user, suspension.PROPOSE)
    user, person = _subject(request, pk)
    return _run(
        request,
        _back(request, person),
        lambda: suspension.propose_removal(
            user,
            actor=request.user,
            reason=request.POST.get("reason", ""),
            note=request.POST.get("note", "")[:300],
            request=request,
        ),
        "Proposed. A different board member approves it from My items.",
    )


@login_required
@require_POST
def login_removal_decide(request, pk):
    decision = request.POST.get("decision", "")
    policy.require(
        request.user, suspension.APPROVE if decision == "approve" else suspension.PROPOSE
    )
    proposal = _event(request, pk, LoginEventKind.REMOVAL_PROPOSED)
    done = (
        "Removed. The login can't sign in again; their record stays."
        if decision == "approve"
        else "Declined. The login stays as it is."
    )
    return _run(
        request,
        reverse("suspended_logins"),
        lambda: suspension.decide_removal(
            proposal, decision=decision, actor=request.user, request=request
        ),
        done,
    )


def person_card(viewer, person) -> dict | None:
    """The person page's Login section (board view): the login's state and
    the steps this board member may take."""
    if not person.user_id or not policy.can(viewer, suspension.VIEW):
        return None
    subject = person.user
    state = suspension.state_of(subject)
    refusal = suspension.party_refusal(viewer, subject)
    # Switched off with no suspension (the server's break-glass lock):
    # "Switched off", and never offered a suspension (BUG-001).
    switched_off = suspension.switched_off_otherwise(subject, state)
    return {
        "state": state,
        "staff": suspension.is_staff_login(subject),
        "refusal": refusal,
        "switched_off": switched_off,
        "can_suspend": not refusal
        and not state.removed
        and not state.suspended
        and not switched_off
        and policy.can(viewer, suspension.SUSPEND),
        "can_lift": not refusal and state.suspended and policy.can(viewer, suspension.LIFT),
        "lift_refusal": suspension.lift_refusal(viewer, state.suspension, state)
        if state.suspended
        else "",
        "can_propose": not refusal
        and not state.removed
        and state.proposal is None
        and policy.can(viewer, suspension.PROPOSE),
        "last_approver": suspension.last_approver_refusal(subject) if not state.removed else "",
        "reasons": LoginReason.choices,
    }
