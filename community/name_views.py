"""Change name (owner, 2026-12-02): from My home for an owner on the deed
(one's own name directly, a co-owner's as a request to the board), and from
a person's page for the board. The rules are community.name_changes'."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from community import name_changes, services
from community.models import AccountChangeAction, Ownership, Person
from core import policy

# Owner 2026-12-08: "Yes, start an ownership change" carries the home and the
# new name to My home's deed-change request in the session (never the URL).
OWNERSHIP_PREFILL = "ownership_change_prefill"


class NameChangeForm(forms.Form):
    display_name = forms.CharField(
        label="Name to show",
        max_length=name_changes.DISPLAY_MAX,
        help_text="How the name reads on letters, statements and the directory.",
    )
    legal_name = forms.CharField(
        label="Full legal name (optional)",
        max_length=name_changes.LEGAL_MAX,
        required=False,
        help_text="Only if it differs from the name to show.",
    )
    reason = forms.CharField(
        label="Why it changes",
        max_length=name_changes.REASON_MAX,
        help_text="For example: married name, or a spelling correction.",
    )


def _form(request, person):
    if request.method == "POST":
        return NameChangeForm(request.POST)
    return NameChangeForm(
        initial={"display_name": person.display_name, "legal_name": person.legal_name}
    )


@login_required
@require_http_methods(["GET", "POST"])
def owner_name_change(request, pk):
    """My home: one's own name, changed directly; a co-owner's, sent to the
    board. Out of scope (another home's owner) is 404."""
    policy.require(request.user, "account.request_change")
    roles = policy.roles_for(request.user)
    ownership = get_object_or_404(
        Ownership.objects.for_user(request.user)
        .active()
        .filter(lot_id__in=roles.owned_lot_ids)
        .select_related("person", "lot", "account"),
        pk=pk,
    )
    person = ownership.person
    mine = person.pk == roles.person_id
    form = _form(request, person)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        step = request.POST.get("different", "")
        if not mine and step == "ownership":
            # "Yes, start an ownership change": the existing deed-change
            # request on My home, for this home only; nothing is sent yet.
            _prompted(request, ownership, "ownership")
            request.session[OWNERSHIP_PREFILL] = {
                "account": ownership.account_id,
                "name": data["display_name"],
                "ownership": ownership.pk,
            }
            return redirect(reverse("my_lot") + f"#deed-change-{ownership.account_id}")
        if (
            not mine
            and step != "same"
            # The word rule only (release review E3): the prompt never says
            # whether a name is someone else's in the portal.
            and name_changes.shares_no_name(person, data["display_name"])
        ):
            # "Are you trying to change ownership?" before anything is sent.
            return render(
                request,
                "community/name_change.html",
                {
                    "person": person,
                    "lot": ownership.lot,
                    "mine": False,
                    "board_side": False,
                    "form": form,
                    "prompt": True,
                    "back": reverse("my_lot"),
                },
            )
        if not mine and step == "same":
            _prompted(request, ownership, "rename")
        try:
            if mine:
                name_changes.change_own_name(
                    person,
                    display_name=data["display_name"],
                    legal_name=data["legal_name"],
                    reason=data["reason"],
                    actor=request.user,
                    request=request,
                )
            else:
                services.request_account_change(
                    ownership.account,
                    action=AccountChangeAction.RENAME_OWNER,
                    ownership=ownership,
                    name=data["display_name"],
                    legal_name=data["legal_name"],
                    reason=data["reason"],
                    actor=request.user,
                    request=request,
                )
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Your name is changed. The board has been told."
                if mine
                else "Sent to the board for approval. You'll see the result on My home.",
            )
            return redirect("my_lot")
    return render(
        request,
        "community/name_change.html",
        {
            "person": person,
            "lot": ownership.lot,
            "mine": mine,
            "board_side": False,
            "form": form,
            "history": name_changes.history(person, request.user) if mine else [],
            "back": reverse("my_lot"),
        },
    )


def _prompted(request, ownership, choice: str) -> None:
    from audit.services import record_event

    record_event(
        "account.rename_prompted",
        actor=request.user,
        request=request,
        target=ownership,
        metadata={"choice": choice},
    )


@login_required
@require_http_methods(["GET", "POST"])
def person_name_change(request, pk):
    """The board changes someone's name from their page, with a reason and a
    fresh passkey or app check; never their own or a co-owner's."""
    from core import fresh_mfa

    policy.require(request.user, "person.manage")
    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk)
    back = reverse("person_detail", args=[person.pk])
    refusal = name_changes.own_name_refusal(request.user, person)
    form = _form(request, person)
    if request.method == "POST" and not refusal and form.is_valid():
        data = form.cleaned_data
        try:
            name_changes.board_change_name(
                person,
                display_name=data["display_name"],
                legal_name=data["legal_name"],
                reason=data["reason"],
                actor=request.user,
                request=request,
            )
        except services.StaffFreshCheckNeeded as exc:
            messages.info(request, str(exc))
            return fresh_mfa.resume_prompt(request, request.path)
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Name changed. The person and the board have been told.")
            return redirect(back)
    return render(
        request,
        "community/name_change.html",
        {
            "person": person,
            "mine": False,
            "board_side": True,
            "refusal": refusal,
            "form": form,
            "history": name_changes.history(person, request.user),
            "back": back,
        },
    )
