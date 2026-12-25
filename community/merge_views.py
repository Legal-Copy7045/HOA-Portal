"""Merge duplicate people (D-MERGE, owner 2026-12-02): the board's pages.
The rules are community.merges'. Board only (``person.merge``); out of
scope is 404 and owners are refused."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from community import merges
from community.models import MergeAction, Person, PersonMerge, PersonMergeProposal
from core import approval_rules, policy

PICKER_LIMIT = 20


def _person(request, pk) -> Person:
    return get_object_or_404(Person.objects.for_user(request.user), pk=pk)


def _fresh_or(request, exc, back):
    from core import fresh_mfa

    messages.info(request, str(exc))
    return fresh_mfa.resume_prompt(request, back)


@login_required
def person_merge(request, pk):
    """ "Merge with another record…": a picker of similar people (same email
    or name) and a name search."""
    policy.require(request.user, merges.PERMISSION)
    person = _person(request, pk)
    if person.merged_into_id:
        return redirect("person_merged", pk=person.pk)
    q = request.GET.get("q", "").strip()[:100]
    similar = merges.candidates(person, request.user)
    found = []
    if q:
        found = list(
            Person.objects.for_user(request.user)
            .filter(merged_into__isnull=True, display_name__icontains=q)
            .exclude(pk=person.pk)
            .order_by("display_name")[:PICKER_LIMIT]
        )
    return render(
        request,
        "community/person_merge_pick.html",
        {
            "person": person,
            "similar": similar,
            "found": found,
            "q": q,
            "refusal": merges.party_refusal(request.user, person, asked=True),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def person_merge_confirm(request, pk):
    """What will move and what stays, and whether it merges now or needs a
    second board member; the button merges or proposes."""
    policy.require(request.user, merges.PERMISSION)
    dup = _person(request, pk)
    into = request.POST.get("into") or request.GET.get("into") or ""
    if not into.isdigit():
        return redirect("person_merge", pk=dup.pk)
    keeper = _person(request, int(into))
    if dup.merged_into_id:
        return redirect("person_merged", pk=dup.pk)
    here = reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}"
    if request.method == "POST":
        try:
            done, row = merges.start(dup, keeper, actor=request.user, request=request)
        except merges.MergeFreshCheckNeeded as exc:
            return _fresh_or(request, exc, here)
        except merges.MergeError as exc:
            messages.error(request, str(exc))
            return redirect(here)
        if done == "merged":
            messages.success(request, f"Merged. {dup.display_name} is now recorded here.")
            return redirect("person_detail", pk=keeper.pk)
        messages.success(request, "Proposed. A second board member approves it from My items.")
        return redirect("person_merge_proposal", pk=row.pk)
    plan = merges.plan(dup, keeper, actor=request.user)
    return render(
        request,
        "community/person_merge_confirm.html",
        {"dup": dup, "keeper": keeper, "plan": plan, "action": "merge"},
    )


def _proposal(request, pk) -> PersonMergeProposal:
    return get_object_or_404(
        PersonMergeProposal.objects.for_user(request.user).select_related(
            "duplicate", "keeper", "proposed_by__person", "decided_by__person"
        ),
        pk=pk,
    )


@login_required
def person_merge_proposal(request, pk):
    policy.require(request.user, merges.PERMISSION)
    proposal = _proposal(request, pk)
    if proposal.action == MergeAction.MERGE:
        plan = merges.plan(proposal.duplicate, proposal.keeper)
    else:
        plan = None
    return render(
        request,
        "community/person_merge_proposal.html",
        {
            "proposal": proposal,
            "plan": plan,
            "mine": proposal.proposed_by_id == request.user.pk,
            "may_approve": approval_rules.decide_offered(
                merges.RULE,
                request.user,
                proposal.proposed_by_id,
                started_at=proposal.proposed_at,
            ),
            "refusal": merges.party_refusal(
                request.user,
                proposal.duplicate,
                proposal.keeper,
                merge=merges.proposal_merge(proposal),
                asked=True,
            ),
        },
    )


@login_required
@require_POST
def person_merge_decide(request, pk):
    policy.require(request.user, merges.PERMISSION)
    proposal = _proposal(request, pk)
    here = reverse("person_merge_proposal", args=[proposal.pk])
    decision = request.POST.get("decision", "")
    try:
        result = merges.decide(proposal, decision=decision, actor=request.user, request=request)
    except merges.MergeFreshCheckNeeded as exc:
        return _fresh_or(request, exc, here)
    except merges.MergeError as exc:
        messages.error(request, str(exc))
        return redirect(here)
    if result is not None:
        messages.success(
            request, "Approved: merged." if result.action == "merge" else "Approved: undone."
        )
        return redirect("person_detail", pk=proposal.keeper_id)
    messages.success(request, "Declined." if decision == "decline" else "Withdrawn.")
    return redirect(here)


@login_required
def person_merged(request, pk):
    """A record merged into another: its own records, read-only, the merge
    and its undo."""
    policy.require(request.user, "person.manage")
    person = _person(request, pk)
    if not person.merged_into_id and not merges.merges_of(person):
        raise Http404
    from community.models import BoardSeat, OfficeHolding, Ownership, RoleAssignment

    user = request.user
    current = merges.open_merge(person)
    return render(
        request,
        "community/person_merged.html",
        {
            "person": person,
            "keeper": person.merged_into,
            "current": current,
            "can_undo": current is not None
            and policy.can(user, merges.PERMISSION)
            and not merges.undo_refusal(current),
            "merges": merges.merges_of(person),
            "history": merges.history(person),
            "ownerships": Ownership.objects.for_user(user)
            .filter(person=person)
            .select_related("lot"),
            "seats": BoardSeat.objects.for_user(user).filter(person=person),
            "offices": OfficeHolding.objects.for_user(user).filter(person=person),
            "roles": RoleAssignment.objects.for_user(user).filter(person=person),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def person_unmerge(request, pk):
    """Undo a merge, by the merge's own rule."""
    policy.require(request.user, merges.PERMISSION)
    merge = get_object_or_404(
        PersonMerge.objects.for_user(request.user).select_related("duplicate", "keeper"),
        pk=pk,
        action=MergeAction.MERGE,
    )
    here = reverse("person_unmerge", args=[merge.pk])
    if request.method == "POST":
        try:
            done, row = merges.start_undo(merge, actor=request.user, request=request)
        except merges.MergeFreshCheckNeeded as exc:
            return _fresh_or(request, exc, here)
        except merges.MergeError as exc:
            messages.error(request, str(exc))
            return redirect(here)
        if done == "undone":
            messages.success(request, "Merge undone.")
            return redirect("person_detail", pk=merge.duplicate_id)
        messages.success(request, "Proposed. A second board member approves it from My items.")
        return redirect("person_merge_proposal", pk=row.pk)
    return render(
        request,
        "community/person_unmerge.html",
        {
            "merge": merge,
            "refusal": merges.undo_refusal(merge)
            or merges.party_refusal(
                request.user, merge.duplicate, merge.keeper, merge=merge, asked=True
            ),
            "moved": _moved_words(merge),
        },
    )


MOVED_WORDS = {
    "ownership": "an ownership",
    "contact": "an account membership",
    "seat": "a board seat",
    "office": "an office",
    "role": "a role",
    "committee": "a committee membership",
    "change_request": "a waiting account change request",
    "person_email": "the email on the record",
    "contact_method": "a phone or email copied to the kept record",
    "mailing": "the mailing address copied to the kept record",
}


def _moved_words(merge) -> list[str]:
    return [MOVED_WORDS.get(m.get("kind"), "an item") for m in merge.moved]
