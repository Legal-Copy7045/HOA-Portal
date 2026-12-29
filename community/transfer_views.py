"""Transfer to new owner: the guided steps (owner request 2026-12-01).

Board only (``ownership.manage``); the home is fetched through its scoping
(out of scope: 404); one's own home is refused before any step (D65).
Nothing is recorded until Confirm; the steps live in the session.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from community import forms, sale_change, transfer_flow
from community.models import Lot
from community.services import CommunityError
from core import features, policy

STEPS = (
    ("sale", "Sale details", "lot_transfer_sale"),
    ("owners", "New owners", "lot_transfer_owners"),
    ("review", "Review and confirm", "lot_transfer_review"),
)


def _lot(request, pk):
    """(lot, None) or (None, a redirect) for one's own home."""
    policy.require(request.user, "ownership.manage")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    try:
        transfer_flow.guard(request.user, lot, request)
    except CommunityError as exc:
        messages.error(request, str(exc))
        return None, redirect("lot_detail", pk=lot.pk)
    return lot, None


def _page(request, lot, step: str, context: dict):
    number = next(i for i, s in enumerate(STEPS, 1) if s[0] == step)
    return render(
        request,
        "community/transfer_flow.html",
        {
            "lot": lot,
            "step": step,
            "number": number,
            "steps": [
                {"key": k, "label": label, "url": reverse(name, args=[lot.pk]), "n": i}
                for i, (k, label, name) in enumerate(STEPS, 1)
            ],
            **context,
        },
    )


def _cancel(request, lot):
    transfer_flow.clear(request, lot)
    messages.info(request, "Transfer canceled: nothing was recorded.")
    return redirect("lot_detail", pk=lot.pk)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lot_transfer_sale(request, pk):
    lot, refused = _lot(request, pk)
    if refused:
        return refused
    data = transfer_flow.draft(request, lot)
    if request.method == "POST":
        if request.POST.get("action") == "cancel":
            return _cancel(request, lot)
        form = forms.TransferSaleForm(request.POST, user=request.user)
        if form.is_valid():
            data["sale"] = form.stored()
            transfer_flow.out_of_date(data)
            transfer_flow.save_draft(request, lot, data)
            contribution = data["sale"]["contribution"] or {}
            transfer_flow.audit_step(
                "sale_details",
                actor=request.user,
                lot=lot,
                request=request,
                metadata={
                    "kind": data["sale"]["kind"],
                    "method": contribution.get("method", ""),
                    "transfer_date": data["sale"]["transfer_date"],
                },
            )
            return redirect("lot_transfer_owners", pk=lot.pk)
    else:
        initial = {}
        if data["sale"]:
            sale = data["sale"]
            contribution = sale.get("contribution") or {}
            initial = {
                "transfer_date": sale["transfer_date"],
                "kind": sale.get("kind"),
                "ownership_type": sale.get("ownership_type"),
                "contribution_method": contribution.get("method"),
                "check_reference": contribution.get("check_reference"),
                "exemption": contribution.get("exemption"),
                "exemption_reason": contribution.get("exemption_reason"),
                "agent_name": sale.get("agent_name"),
                "agent_email": sale.get("agent_email"),
            }
        else:
            initial = _from_owner_request(request, lot)
        form = forms.TransferSaleForm(initial=initial, user=request.user)
    from community.models import Ownership, today

    current = Ownership.objects.for_user(request.user).filter(lot=lot).active(today())
    return _page(request, lot, "sale", {"form": form, "current": current.select_related("person")})


def _from_owner_request(request, lot) -> dict:
    """ "Start the transfer" from the owners' "Sale to a new owner" request
    (0.88.0): the expected closing date as the transfer date. The request is
    read through its scoped manager and must be this home's and waiting;
    anything else starts empty."""
    from community.models import AccountChangeAction, AccountChangeRequest

    pk = request.GET.get("from_request", "")
    if not pk.isdigit():
        return {}
    change = (
        AccountChangeRequest.objects.for_user(request.user)
        .filter(
            pk=int(pk),
            account__lot=lot,
            action=AccountChangeAction.TRANSFER,
            state="pending",
        )
        .first()
    )
    if change is None or change.settlement_date is None:
        return {}
    return {"transfer_date": change.settlement_date.isoformat()}


def _chosen(user, data) -> list[dict]:
    from community.models import Person

    people = {p.pk: p for p in Person.objects.for_user(user).filter(pk__in=data["existing"])}
    rows = [
        {
            "key": f"e{pid}",
            "name": people[pid].display_name,
            "email": people[pid].email,
            "existing": True,
        }
        for pid in data["existing"]
        if pid in people
    ]
    rows += [
        {
            "key": f"n{i}",
            "name": n["name"],
            "email": n["email"],
            "existing": False,
            "address": n["street"] and f"{n['street']}, {n['city']}, {n['state']} {n['zip']}",
        }
        for i, n in enumerate(data["new"])
    ]
    return rows


STAY_FIRST = (
    "Say who stays: add each of today's owners who keeps the home, or check that the others leave."
)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lot_transfer_owners(request, pk):
    lot, refused = _lot(request, pk)
    if refused:
        return refused
    data = transfer_flow.draft(request, lot)
    if not data["sale"]:
        return redirect("lot_transfer_sale", pk=lot.pk)
    pick = forms.TransferPickForm(user=request.user)
    new = forms.TransferNewOwnerForm()
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "cancel":
            return _cancel(request, lot)
        if action == "add_existing":
            pick = forms.TransferPickForm(request.POST, user=request.user)
            if pick.is_valid():
                pid = pick.cleaned_data["person"].pk
                if pid in data["existing"]:
                    messages.error(request, "That person is already on the list.")
                else:
                    data["existing"].append(pid)
                    transfer_flow.out_of_date(data)
                    transfer_flow.save_draft(request, lot, data)
                return redirect("lot_transfer_owners", pk=lot.pk)
        elif action == "add_new":
            new = forms.TransferNewOwnerForm(request.POST)
            if new.is_valid():
                row = new.stored()
                if transfer_flow.email_taken(row["email"], data):
                    new.add_error(
                        "email",
                        "Someone in the portal already has this email: choose them from the "
                        "list above instead.",
                    )
                else:
                    data["new"].append(row)
                    transfer_flow.out_of_date(data)
                    transfer_flow.save_draft(request, lot, data)
                    return redirect("lot_transfer_owners", pk=lot.pk)
        elif action.startswith("stay:"):
            pid = action.removeprefix("stay:")
            if pid in {str(p.pk) for p in transfer_flow.may_stay(lot, data)}:
                data["existing"].append(int(pid))
                transfer_flow.out_of_date(data)
                transfer_flow.save_draft(request, lot, data)
            return redirect("lot_transfer_owners", pk=lot.pk)
        elif action.startswith("remove:"):
            key = action.removeprefix("remove:")
            if key[:1] == "e" and key[1:].isdigit():
                data["existing"] = [p for p in data["existing"] if p != int(key[1:])]
            elif key[:1] == "n" and key[1:].isdigit() and int(key[1:]) < len(data["new"]):
                data["new"].pop(int(key[1:]))
            transfer_flow.out_of_date(data)
            transfer_flow.save_draft(request, lot, data)
            return redirect("lot_transfer_owners", pk=lot.pk)
        elif action == "continue":
            if not data["existing"] and not data["new"]:
                messages.error(request, "Add at least one new owner.")
                return redirect("lot_transfer_owners", pk=lot.pk)
            data["nobody_stays"] = request.POST.get("nobody_stays") == "1"
            if transfer_flow.may_stay(lot, data) and not data["nobody_stays"]:
                messages.error(request, STAY_FIRST)
                return redirect("lot_transfer_owners", pk=lot.pk)
            transfer_flow.save_draft(request, lot, data)
            transfer_flow.audit_step(
                "owners_chosen",
                actor=request.user,
                lot=lot,
                request=request,
                metadata={
                    "existing_ids": ",".join(str(p) for p in data["existing"]),
                    "new_count": len(data["new"]),
                },
            )
            return redirect("lot_transfer_review", pk=lot.pk)
    return _page(
        request,
        lot,
        "owners",
        {
            "chosen": _chosen(request.user, data),
            "may_stay": transfer_flow.may_stay(lot, data),
            "chosen_stay": transfer_flow.stays(lot, data),
            "pick": pick,
            "new": new,
            "paper_on": features.enabled("paper_invitations", request),
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lot_transfer_review(request, pk):
    request.fresh_safe_fields = {"confirm_token"}  # kept through a fresh check, also _lot's (#537)
    lot, refused = _lot(request, pk)
    if refused:
        return refused
    token = request.POST.get("confirm_token", "") if request.method == "POST" else ""
    if token and request.POST.get("action") == "confirm":
        # A second post of a Confirm already recorded (BUG-005): the finish
        # page of the first, with nothing recorded again.
        done = request.session.get(transfer_flow.DONE_PREFIX + str(lot.pk)) or {}
        if done.get("confirm_ref") and done["confirm_ref"] == transfer_flow.token_ref(token):
            return redirect("lot_transfer_done", pk=lot.pk)
    data = transfer_flow.draft(request, lot)
    if not data["sale"]:
        return redirect("lot_transfer_sale", pk=lot.pk)
    if not data.get("nobody_stays") and transfer_flow.may_stay(lot, data):
        return redirect("lot_transfer_owners", pk=lot.pk)
    if not data["existing"] and not data["new"]:
        return redirect("lot_transfer_owners", pk=lot.pk)
    if request.method == "POST":
        if request.POST.get("action") == "cancel":
            return _cancel(request, lot)
        tell = request.POST.get("tell") == "1"
        sellers = transfer_flow.plan(lot, data)["sellers"]
        choices, problems = transfer_flow.read_choices(request.POST, sellers, lot, tell=tell)
        if transfer_flow.already_confirmed(token):
            # A second press: with the sale recorded, its buyers would read as the sellers.
            return redirect("lot_transfer_done", pk=lot.pk)

        def show_as_ticked():
            """For the review shown again when this is refused (plain values, nothing
            recorded). Never for one recorded: its draft is gone (0.174 review)."""
            data["seller_choices"] = {
                str(pid): {k: c[k] for k in ("email", "post", "skip", "forward")}
                for pid, c in choices.items()
            }
            data["no_invite"] = request.POST.get("invite") != "1"
            data["no_tell"] = bool(sellers) and not tell  # nobody to tell: no box
            data["agent_copy"] = request.POST.get("agent_copy") == "1"
            transfer_flow.save_draft(request, lot, data)

        if problems:
            show_as_ticked()
            for problem in problems:
                messages.error(request, problem)
            return redirect("lot_transfer_review", pk=lot.pk)
        if any((c or {}).get("address") for c in choices.values()):
            # A leaving owner's forwarding address becomes their mailing
            # address: a staff change of someone's contact details, so a fresh
            # passkey or app check first (0.60.0 review EXP-001). The Confirm
            # is kept and finished after the check (the one-time token too).
            from core import fresh_mfa

            if not fresh_mfa.is_fresh(request):
                show_as_ticked()
                messages.info(
                    request,
                    "Keeping a forwarding address changes someone's mailing address: confirm "
                    "it's you first.",
                )
                return fresh_mfa.resume_prompt(
                    request, reverse("lot_transfer_review", args=[lot.pk])
                )
        try:
            result = transfer_flow.complete(
                lot,
                data,
                invite=request.POST.get("invite") == "1",
                tell=tell,
                agent_copy=request.POST.get("agent_copy") == "1",
                actor=request.user,
                request=request,
                token=token,
                choices=choices,
            )
        except transfer_flow.AlreadyConfirmed:
            # Recorded by a request that raced this one: leave the session to it.
            return redirect("lot_transfer_done", pk=lot.pk)
        except (CommunityError, transfer_flow.TransferFlowError) as exc:
            show_as_ticked()
            messages.error(request, str(exc))
            return redirect("lot_transfer_review", pk=lot.pk)
        transfer_flow.clear(request, lot)
        request.session[transfer_flow.DONE_PREFIX + str(lot.pk)] = result
        return redirect("lot_transfer_done", pk=lot.pk)
    plan = transfer_flow.plan(lot, data)
    # A fresh one-time Confirm token and the owners this review shows (BUG-005).
    data["token"] = transfer_flow.new_token()
    data["owners_seen"] = sorted(
        {s["person"].pk for s in plan["sellers"]} | {p.pk for p in plan["continuing"]}
    )
    # ... and the amount it says the buyer pays: Confirm never posts another one.
    data["contribution_seen"] = plan["terms"].amount_cents if plan["terms"] else None
    transfer_flow.save_draft(request, lot, data)
    from documents.services import home_documents, may_set_goes_with_home

    can_docs = may_set_goes_with_home(request.user, lot)
    return _page(
        request,
        lot,
        "review",
        {
            "plan": plan,
            "invite_ticked": not data.get("no_invite") and policy.can(request.user, "invite.send"),
            "tell_ticked": not data.get("no_tell"),
            "agent_copy_ticked": bool(data.get("agent_copy")),
            "confirm_token": data["token"],
            # D194 follow-up: choose which home documents go to the new owner.
            "show_home_docs": can_docs,
            "home_docs": home_documents(lot, request.user) if can_docs else [],
            "home_docs_next": reverse("lot_transfer_review", args=[lot.pk]),
        },
    )


@never_cache
@login_required
def lot_transfer_done(request, pk):
    policy.require(request.user, "ownership.manage")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    result = request.session.get(transfer_flow.DONE_PREFIX + str(lot.pk))
    if not result:
        return redirect("lot_detail", pk=lot.pk)
    summary = transfer_flow.summary(result, actor=request.user)
    return render(
        request,
        "community/transfer_done.html",
        {
            **summary,
            "lot": lot,
            "paper_on": features.enabled("paper_invitations", request),
        },
    )


@never_cache
@login_required
def lot_transfer_statement(request, pk):
    """The sellers' settlement statement from the finish page, to print with
    the Paper mail letter: board only, never one's own home, only for the
    transfer this session just recorded. Audited (ids only)."""
    from django.http import Http404

    from community.models import Person
    from community.services import _names
    from documents.attachments import pdf_response

    lot, refused = _lot(request, pk)
    if refused:
        return refused
    result = request.session.get(transfer_flow.DONE_PREFIX + str(lot.pk)) or {}
    # The statement through the day the notice states (today for a future
    # transfer, BUG-004).
    on = result.get("as_of") or result.get("transfer_date")
    if not result.get("seller_account_id") or not on or result.get("balance_unknown"):
        raise Http404
    import datetime

    day = datetime.date.fromisoformat(on)
    transfer_on = datetime.date.fromisoformat(result["transfer_date"])
    account, statement = transfer_flow.settlement(lot, result["seller_account_id"], day)
    if account is None:
        raise Http404
    ids = [r["person_id"] for r in result["sellers"]]
    names = _names(
        list(
            Person.objects.for_user(request.user)
            .filter(pk__in=ids)
            .values_list("display_name", flat=True)
        )
    )
    transfer_flow.audit_step(
        "statement_downloaded", actor=request.user, lot=lot, request=request, metadata={}
    )
    return pdf_response(
        transfer_flow.settlement_pdf(lot, account, statement, day, names, transfer_on=transfer_on),
        f"settlement-statement-{account.number}.pdf",
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lot_transfer_forward(request, pk, person_id):
    """A previous owner's notice waiting for a forwarding address (BUG-001):
    the board adds the address (a Paper mail letter is prepared) or
    dismisses the reminder. Board with Paper mail, never one's own home;
    only for a notice that waits (else 404)."""
    from django.http import Http404

    from community.models import Person

    policy.require(request.user, "mail.print")
    lot, refused = _lot(request, pk)
    if refused:
        return refused
    meta = transfer_flow.waiting_forwarding(lot.pk).get((lot.pk, int(person_id)))
    person = Person.objects.for_user(request.user).filter(pk=person_id).first()
    changed = sale_change.untold(lot.pk)
    if person is not None and (lot.pk, person.pk) in changed:
        return _tell_of_change(request, lot, person, changed[(lot.pk, person.pk)])
    if meta is None or person is None:
        raise Http404
    address = transfer_flow.forwarding_prefill(person, lot)
    if request.method == "POST":
        if request.POST.get("action") == "dismiss":
            transfer_flow.dismiss_forwarding(lot, person, actor=request.user, request=request)
            messages.info(request, "Dismissed: no letter is sent. Tell them another way.")
            return redirect("lot_detail", pk=lot.pk)
        address, problem = transfer_flow.clean_forwarding(request.POST.get("address", ""))
        if not address and not problem:
            problem = "Enter the forwarding address."
        if not problem:
            try:
                mailing_id, outcome, posted = transfer_flow.send_forwarded(
                    lot, person, address, meta, actor=request.user, request=request
                )
            except transfer_flow.TransferFlowError as exc:
                problem = str(exc)
            else:
                words = transfer_flow.HOW_SELLER[outcome].format(
                    email="", service=posted.get("name") or "the print-and-mail service"
                )
                if outcome == "service_failed" and posted.get("problem"):
                    messages.warning(request, f"{words}. {posted['problem']}")
                else:
                    messages.success(request, f"{words}.")
                return redirect("paper_mail_detail", pk=mailing_id)
        messages.error(request, problem)
        address = request.POST.get("address", "")
    return render(
        request,
        "community/transfer_forward.html",
        {"lot": lot, "person": person, "address": address},
    )


def _tell_of_change(request, lot, person, day):
    """Someone whose email about a changed sale was kept by the message hold and
    never went: the board tells them another way and says so."""
    if request.method == "POST":
        if not sale_change.told_by_hand(
            lot, person, news=request.POST.get("news", ""), actor=request.user, request=request
        ):
            messages.warning(request, "The sale was changed again since: tell them this instead.")
            return redirect("lot_transfer_forward", lot.pk, person.pk)
        messages.success(request, f"Noted: {person.display_name} has been told.")
        return redirect("lot_detail", pk=lot.pk)
    return render(
        request,
        "community/sale_change_tell.html",
        {"lot": lot, "person": person, "day": day, "news": sale_change.news_mark(day)},
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def lot_sale_change(request, pk):
    """A recorded sale moves to another day or is called off (D-SALE-MOVED)."""
    import datetime

    policy.require(request.user, "ownership.manage")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    sale = sale_change.latest(lot)
    if sale is None:
        messages.info(request, "This home has no recent sale to change.")
        return redirect("lot_detail", pk=lot.pk)
    try:
        sale_change.guard(request.user, lot, sale, request)
    except CommunityError as exc:
        messages.error(request, str(exc))
        return redirect("lot_detail", pk=lot.pk)
    form = forms.SaleChangeForm()
    tell = True
    if request.method == "POST":
        call_off = request.POST.get("action") == "call_off"
        tell = request.POST.get("tell") == "1"
        form = forms.SaleChangeForm(None if call_off else request.POST)
        if call_off or form.is_valid():
            shown = request.POST.get("account", "")[:18]
            to = None if call_off else form.cleaned_data["new_date"]
            try:
                expected = datetime.date.fromisoformat(request.POST.get("expected", ""))
            except ValueError:
                expected = datetime.date.min
            try:
                done = sale_change.change(
                    lot,
                    to=to,
                    expected=expected,
                    account_id=int(shown) if shown.isdecimal() else 0,
                    tell=tell,
                    actor=request.user,
                    request=request,
                )
            except CommunityError as exc:
                messages.error(request, str(exc))
            else:
                _say_changed(request, done)
                return redirect("lot_detail", pk=lot.pk)
    return render(
        request,
        "community/sale_change.html",
        {"lot": lot, "sale": sale, "form": form, "tell": tell},
    )


def _say_changed(request, done: dict) -> None:
    from django.utils.formats import date_format

    sale, to = done["sale"], done["to"]
    if to is None:
        words = "The sale is called off."
        if sale.sellers:
            words += f" {sale.seller_names} carry on as owners, on the same account."
    else:
        words = f"The sale is now recorded for {date_format(to, 'F j, Y')}."
    if done["told"]:
        words += f" Emailed: {', '.join(done['told'])}."
    messages.success(request, words)
    if done["held"]:
        messages.warning(
            request,
            f"Not sent yet: the email to {', '.join(done['held'])}. The pre-launch message hold "
            "keeps it until a board member opens mail to the community and sends the held "
            "messages.",
        )
    if done["not_told"]:
        messages.warning(
            request, f"Not emailed: {', '.join(done['not_told'])}. Tell them another way."
        )
    if done["letter"]:
        messages.info(
            request,
            "The letter with the old date was still waiting in Paper mail, so it was taken out. "
            "Write to the previous owners if they need the news on paper.",
        )
    note = sale_change.amount_note(sale, to) if to is not None else ""
    if note:
        messages.warning(request, note)
