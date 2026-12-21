"""Change name (owner, 2026-12-02; 0.88.0): "Change my name" on My profile,
where each owner on the deed asks the board to change their own name (and
only their own, owner 2026-12-08), and the board's change from a person's
page. The rules are community.name_changes'."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from community import name_changes, services
from community.models import Person
from core import policy

# Owner 2026-12-08: "Yes, ..." on the different-person prompt carries the
# home, the new name and the panel to open (``transfer`` or ``deed``) to My
# home's requests in the session (never the URL).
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
def my_name_change(request):
    """My profile, Change my name (0.88.0): one's own name only, sent to the
    board. Someone who is not an owner on the deed today sees why and is
    pointed to the board."""
    user = request.user
    person = Person.objects.for_user(user).filter(user=user).first()
    if person is None:
        messages.info(
            request, "Your login isn't linked to a person record yet. Ask a board member."
        )
        return redirect("my_profile")
    back = reverse("my_profile") + "#about"
    ownership = name_changes.own_ownership(person)
    can_ask = ownership is not None and policy.can(user, "account.request_change")
    waiting = name_changes.pending_own_request(person)
    form = _form(request, person)
    context = {
        "person": person,
        "lot": None,
        "mine": True,
        "board_side": False,
        "form": form,
        "waiting": waiting,
        "can_ask": can_ask,
        "history": name_changes.history(person, user),
        "back": back,
    }
    if request.method == "POST" and can_ask and waiting is None and form.is_valid():
        data = form.cleaned_data
        step = request.POST.get("different", "")
        if step in ("transfer", "deed"):
            # "Yes, ...": My home's sale or deed-change request for this
            # home, with the new name typed in; nothing is sent yet.
            _prompted(request, ownership, step)
            request.session[OWNERSHIP_PREFILL] = {
                "account": ownership.account_id,
                "name": data["display_name"],
                "ownership": ownership.pk,
                "panel": step,
            }
            anchor = "transfer" if step == "transfer" else "deed-change"
            return redirect(reverse("my_lot") + f"#{anchor}-{ownership.account_id}")
        if step != "same" and name_changes.shares_no_name(person, data["display_name"]):
            # 0.86.0's prompt (the word rule only, release review E3): "Are
            # you trying to change ownership?" before anything is sent.
            return render(request, "community/name_change.html", {**context, "prompt": True})
        if step == "same":
            _prompted(request, ownership, "rename")
        try:
            name_changes.request_own_name_change(
                person,
                display_name=data["display_name"],
                legal_name=data["legal_name"],
                reason=data["reason"],
                said_same_person=step == "same",
                actor=user,
                request=request,
            )
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request, "Sent to the board for approval. You'll see the result on My profile."
            )
            return redirect(back)
    return render(request, "community/name_change.html", context)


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
