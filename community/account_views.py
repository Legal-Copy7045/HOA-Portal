"""Accounts (Milestone 3): people on an account, account numbers, extra
contact details, and read-only history for former owners."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from community import services
from community.models import (
    CONTACT_KIND_HELP,
    Account,
    AccountContact,
    ContactKind,
    ContactMethod,
    ContactMethodKind,
    Ownership,
    Person,
)
from core import conflicts, policy
from core.scoping import system_access


def _flash(request, fn, ok: str):
    try:
        fn()
    except services.CommunityError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ok)


@login_required
@require_POST
def account_number(request, pk):
    policy.require(request.user, "account.manage")
    account = get_object_or_404(Account.objects.for_user(request.user), pk=pk)
    _flash(
        request,
        lambda: services.set_account_number(
            account, request.POST.get("number", ""), actor=request.user, request=request
        ),
        "Account number saved.",
    )
    return redirect("lot_detail", pk=account.lot_id)


@login_required
@require_POST
def account_contact_add(request, pk):
    policy.require(request.user, "account.manage")
    account = get_object_or_404(Account.objects.for_user(request.user), pk=pk)
    person_id = request.POST.get("person")
    name = (request.POST.get("name") or "").strip()

    def add():
        if person_id:
            person = get_object_or_404(Person.objects.for_user(request.user), pk=person_id)
        elif name:
            person = services.record_person(
                display_name=name,
                email=(request.POST.get("email") or "").strip(),
                actor=request.user,
                request=request,
            )
        else:
            raise services.CommunityError("Choose a person or enter a new name.")
        services.add_account_contact(
            account,
            person=person,
            kind=request.POST.get("kind", ""),
            actor=request.user,
            request=request,
        )

    _flash(request, add, "Added to the account.")
    return redirect("lot_detail", pk=account.lot_id)


@login_required
@require_POST
def account_contact_end(request, pk):
    policy.require(request.user, "account.manage")
    contact = get_object_or_404(AccountContact.objects.for_user(request.user), pk=pk)
    _flash(
        request,
        lambda: services.end_account_contact(contact, actor=request.user, request=request),
        "Removed from the account.",
    )
    return redirect("lot_detail", pk=contact.account.lot_id)


@login_required
@require_POST
def contact_method_add(request):
    person = get_object_or_404(Person.objects.for_user(request.user), user=request.user)
    return _fresh_or(
        request,
        lambda: services.add_contact_method(
            person,
            kind=request.POST.get("kind", ""),
            value=request.POST.get("value", ""),
            label=request.POST.get("label", ""),
            notices=request.POST.get("notices") == "on",
            phone_type=request.POST.get("phone_type", ""),
            actor=request.user,
            request=request,
        ),
        "Contact detail added.",
    )


@login_required
@require_POST
def contact_method_remove(request, pk):
    method = get_object_or_404(ContactMethod.objects.for_user(request.user), pk=pk)
    # Someone else's detail (a board member, person.manage): back to their
    # person page, after a fresh passkey or app check of the board member's.
    mine = method.person.user_id == request.user.pk
    back = reverse("my_profile") if mine else reverse("person_detail", args=[method.person_id])
    return _fresh_or(
        request,
        lambda: services.remove_contact_method(method, actor=request.user, request=request),
        "Contact detail removed.",
        back=back,
    )


def _fresh_or(request, fn, ok: str, *, back: str = ""):
    """EXP-003: a phone-code login confirms it's them before its emails
    change; then back to My profile. 0.59.0: a board member changing someone
    else's details confirms with their passkey or app, then back to ``back``."""
    from accounts.services import fresh_check_url
    from core import fresh_mfa

    back = back or reverse("my_profile")
    try:
        fn()
    except services.StaffFreshCheckNeeded as exc:
        messages.info(request, str(exc))
        return fresh_mfa.resume_prompt(request, back)
    except services.FreshCheckNeeded as exc:
        messages.info(request, str(exc))
        return redirect(fresh_check_url(request, back))
    except services.CommunityError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ok)
    return redirect(back)


@login_required
@require_POST
def contact_method_notices(request, pk):
    """ "Also send official notices here" on one of my extra emails (D44)."""
    method = get_object_or_404(
        ContactMethod.objects.for_user(request.user).filter(person__user=request.user), pk=pk
    )
    on = request.POST.get("notices") == "on"
    # 0.118 review BUG-005: a phone-code login confirms it's them first
    # (Aikido #0), then comes back here, not to a dead end.
    return _fresh_or(
        request,
        lambda: services.set_method_notices(
            method, notices=on, actor=request.user, request=request
        ),
        "Official notices will go there too." if on else "No more official notices there.",
        back=reverse("my_profile") + "#email",
    )


def pending_changes_for_lot(user, lot):
    from community.models import AccountChangeRequest

    changes = list(
        AccountChangeRequest.objects.for_user(user)
        .filter(account__lot=lot, state="pending")
        .select_related("contact__person", "ownership__person", "requested_by")
    )
    _add_deed_files(changes)
    from community.services import own_change_refusal

    for change in changes:
        # Shown before any button (D64); the service still refuses it.
        change.own_note = own_change_refusal(change, user, page=True)
    return changes


def account_context(user, lot) -> dict:
    """Current and dormant accounts of a lot, with their people (board view)."""
    with system_access("accounts on the lot page"):
        accounts = list(Account.objects.filter(lot=lot).prefetch_related("ownerships__person"))
        contacts = list(
            AccountContact.objects.filter(account__lot=lot).select_related("person", "account")
        )
        people = list(Person.objects.filter(merged_into__isnull=True).order_by("display_name"))
    for account in accounts:
        account.contact_rows = [c for c in contacts if c.account_id == account.pk]
        account.owner_rows = list(account.ownerships.all())
    return {
        "accounts": accounts,
        "contact_kinds": [(k.value, k.label, CONTACT_KIND_HELP[k]) for k in ContactKind],
        "people_choices": people,
        # Own matters (D65): the people on one's own home's account change
        # through an owner request another board member decides.
        "can_manage_accounts": policy.can(user, "account.manage"),
        "can_edit_accounts": policy.can(user, "account.manage")
        and not conflicts.own_matter(user, lot),
        "pending_changes": pending_changes_for_lot(user, lot),
        "can_approve_changes": policy.can(user, "account.approve_change"),
        **_home_documents_at_a_sale(user, lot),
    }


def _home_documents_at_a_sale(user, lot) -> dict:
    """D194 follow-up: while the owners' transfer request waits, the board
    (who records the sale, ``ownership.manage``) chooses which of the home's
    documents go to the new owner."""
    from community.models import AccountChangeAction, AccountChangeRequest
    from documents.services import may_set_goes_with_home

    if not (policy.can(user, "ownership.manage") and may_set_goes_with_home(user, lot)):
        return {}
    waiting = (
        AccountChangeRequest.objects.for_user(user)
        .filter(account__lot=lot, action=AccountChangeAction.TRANSFER, state="pending")
        .exists()
    )
    if not waiting:
        return {}
    from django.urls import reverse

    from documents.services import home_documents

    return {
        "show_home_docs": True,
        "home_docs": home_documents(lot, user),
        "home_docs_next": reverse("lot_detail", args=[lot.pk]) + "#home-documents",
    }


def my_account_people(user, lot_id) -> dict:
    """What an owner or contact sees about their own account."""
    from ledger.accounts import current_account_id

    with system_access("my account people"):
        # The account open today, never a planned sale's next one (#456).
        account = Account.objects.filter(pk=current_account_id(lot_id)).first()
        if account is None:
            return {}
        owners = [o.person for o in account.ownerships.select_related("person") if o.is_active()]
        contacts = list(
            AccountContact.objects.filter(account=account).active().select_related("person")
        )
    return {"account": account, "owners": owners, "contacts": contacts}


def _owner_ownerships(user, account):
    """Current owners on the account, as the owner may see them."""
    return (
        Ownership.objects.for_user(user)
        .filter(account=account, end_date__isnull=True)
        .select_related("person")
        .order_by("start_date", "id")
    )


def _request_forms(user, account, bound=None, prefill=None) -> dict:
    """The owner's request forms for one account (D41; the sale, 0.88.0),
    with the one just sent bound when it came back with errors. ``prefill``
    (owner 2026-12-08, from a name change that looked like another person):
    {"account", "name", "ownership", "panel"}: ``panel`` "transfer" opens
    Request a transfer to a new owner with the new name as the buyer;
    otherwise the deed-change panel opens with the new name in Add an owner
    and the owner it replaces in Remove an owner."""
    from community import forms

    def auto_id(kind):
        return f"{kind}-{account.pk}-%s"

    ownerships = _owner_ownerships(user, account)
    mine = bool(prefill) and prefill.get("account") == account.pk
    sale = mine and prefill.get("panel") == "transfer"
    deed = mine and not sale
    add_initial = {"name": prefill.get("name", "")} if deed else {}
    remove_initial = {}
    if deed and prefill.get("ownership") in {o.pk for o in ownerships}:
        remove_initial = {"ownership": prefill["ownership"]}
    resale = resale_offered(user, account.lot_id)
    out = {
        "contact_form": forms.ContactAddRequestForm(auto_id=auto_id("contact")),
        "owner_add_form": forms.OwnerAddRequestForm(
            auto_id=auto_id("owner-add"), initial=add_initial
        ),
        "owner_remove_form": forms.OwnerRemoveRequestForm(
            auto_id=auto_id("owner-remove"), ownerships=ownerships, initial=remove_initial
        ),
        "transfer_form": forms.TransferRequestForm(
            auto_id=auto_id("transfer"),
            initial={"name": prefill.get("name", "")} if sale else {},
            resale=resale,
        ),
        "open_panel": "transfer_form" if sale else ("owner_add_form" if deed else ""),
        "ownership_change_prefilled": deed,
        "transfer_prefilled": sale,
    }
    if bound is not None and bound[0] == account.pk:
        _pk, key, form = bound
        out[key] = form
        out["open_panel"] = key
    return out


def resale_offered(user, lot_id: int) -> bool:
    """Request a transfer offers "Also ask for the resale certificate" to an
    owner who may ask for one, while none is open for the home (0.88.0)."""
    from ledger.models import ResaleRequest

    if not policy.can(user, "resale.request"):
        return False
    return (
        not ResaleRequest.objects.for_user(user)
        .filter(lot_id=lot_id, state__in=("submitted", "in_progress"), purpose=ResaleRequest.SALE)
        .exists()
    )


def can_view_deed(user, change) -> bool:
    """The recorded deed on a request: the board, and the owners of that
    account (the change was already fetched through its scoped manager)."""
    if policy.can(user, "account.approve_change"):
        return True
    return change.account.lot_id in policy.roles_for(user).owned_lot_ids and policy.can(
        user, "account.request_change"
    )


@login_required
@require_POST
def account_change_request(request, pk):
    """Owner: ask the board to add or remove someone on their account, or
    (with the recorded deed) an owner on the deed (D41). A form that comes
    back with errors is shown again on My home with what was typed."""
    from community import forms
    from community.models import AccountChangeAction

    policy.require(request.user, "account.request_change")
    account = get_object_or_404(Account.objects.for_user(request.user), pk=pk)
    action = request.POST.get("action", "")
    if action == AccountChangeAction.REMOVE:
        contact = get_object_or_404(
            AccountContact.objects.for_user(request.user), pk=request.POST.get("contact")
        )
        _flash(
            request,
            lambda: services.request_account_change(
                account,
                action=action,
                contact=contact,
                reason=request.POST.get("reason", ""),
                actor=request.user,
                request=request,
            ),
            "Sent to the board for approval. You'll see the result here.",
        )
        return redirect("my_lot")
    if action == AccountChangeAction.ADD:
        key = "contact_form"
        form = forms.ContactAddRequestForm(request.POST, auto_id=f"contact-{account.pk}-%s")
    elif action == AccountChangeAction.ADD_OWNER:
        key = "owner_add_form"
        form = forms.OwnerAddRequestForm(
            request.POST, request.FILES, auto_id=f"owner-add-{account.pk}-%s"
        )
    elif action == AccountChangeAction.TRANSFER:
        return _transfer_request(request, account)
    elif action == AccountChangeAction.REMOVE_OWNER:
        key = "owner_remove_form"
        form = forms.OwnerRemoveRequestForm(
            request.POST,
            request.FILES,
            auto_id=f"owner-remove-{account.pk}-%s",
            ownerships=_owner_ownerships(request.user, account),
        )
    else:
        messages.error(request, "Choose add or remove.")
        return redirect("my_lot")
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.request_account_change(
                account,
                action=action,
                kind=data.get("kind", ""),
                name=data.get("name", ""),
                email=data.get("email", ""),
                no_login=data.get("no_login", False),
                ownership_type=data.get("ownership_type", ""),
                deed_date=data.get("deed_date"),
                ownership=data.get("ownership"),
                deed=data.get("deed"),
                reason=data.get("reason", ""),
                actor=request.user,
                request=request,
            )
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Sent to the board for approval. You'll see the result here.")
            return redirect("my_lot")
    from community.views import render_my_lot

    return render_my_lot(request, bound=(account.pk, key, form))


def _transfer_request(request, account):
    """Request a transfer to a new owner (owner 2026-12-08, 0.88.0): the
    request goes to the board, and with the box ticked the resale
    certificate is asked for as the owner (``ledger.services.request_resale``,
    its own rules and fee). Nobody acts in another's name; the board records
    the sale with Transfer to new owner."""
    from community import forms
    from community.models import AccountChangeAction

    form = forms.TransferRequestForm(
        request.POST,
        auto_id=f"transfer-{account.pk}-%s",
        resale=resale_offered(request.user, account.lot_id),
    )
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.request_account_change(
                account,
                action=AccountChangeAction.TRANSFER,
                settlement_date=data["settlement_date"],
                name=data.get("name", ""),
                reason=data.get("reason", ""),
                actor=request.user,
                request=request,
            )
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Sent to the board. A board member records the sale with you before closing; "
                "you'll see it here.",
            )
            if data.get("resale_certificate"):
                _ask_for_resale(request, account, data["settlement_date"])
            return redirect(reverse("my_lot") + f"#people-{account.lot_id}")
    from community.views import render_my_lot

    return render_my_lot(request, bound=(account.pk, "transfer_form", form))


def _ask_for_resale(request, account, settlement_date) -> None:
    """The resale certificate, asked for by the owner themselves (their name
    and sign-in email, as the Resale certificates page fills in)."""
    from ledger import services as ledger_services

    person = Person.objects.for_user(request.user).filter(user=request.user).first()
    try:
        ledger_services.request_resale(
            lot=account.lot,
            requester_name=person.display_name if person else request.user.email,
            requester_email=request.user.email or "",
            expected_settlement=settlement_date,
            actor=request.user,
            request=request,
        )
    except (ledger_services.LedgerError, PermissionDenied) as exc:
        messages.warning(
            request,
            f"The resale certificate was not asked for: {exc} Ask for it on My account.",
        )
    else:
        messages.success(request, "The resale certificate is asked for too: see My account.")


@login_required
def account_change_deed(request, pk, file_id):
    """The recorded deed attached to a deed-change request: private,
    scan-gated, streamed after the scoped fetch (board and the account's
    owners only)."""
    from community.models import AccountChangeRequest
    from documents import attachments

    change = get_object_or_404(AccountChangeRequest.objects.for_user(request.user), pk=pk)
    if not can_view_deed(request.user, change):
        raise Http404
    return attachments.serve(request, change, file_id)


@login_required
@require_POST
def account_change_withdraw(request, pk):
    from community.models import AccountChangeRequest

    change = get_object_or_404(AccountChangeRequest.objects.for_user(request.user), pk=pk)
    _flash(
        request,
        lambda: services.withdraw_account_change(change, actor=request.user, request=request),
        "Request withdrawn.",
    )
    return redirect("my_lot")


def _approved_message(change) -> tuple[str, str]:
    """(level, text) for the board member who just approved."""
    if change.invitation_sent is True:
        return "success", "Approved: the account is updated and they were emailed an invitation."
    if change.invitation_sent is False:
        return (
            "warning",
            "Approved: the account is updated, but the invitation could not be created"
            " (for example, the email already belongs to a login). Send it from their"
            " record under People.",
        )
    if change.adds_person and change.will_invite:
        # No invitation was needed (services._signs_in_already).
        if change.person is not None and services.needs_sign_in_reset(change.person):
            return (
                "warning",
                "Approved: the account is updated. They have a login but no working way to sign"
                " in to it: start a sign-in reset for them from their record under People.",
            )
        return (
            "success",
            "Approved: the account is updated. They sign in with the login they already have.",
        )
    if change.adds_person:
        return (
            "success",
            "Approved. They are on the account as a record only: they cannot sign in until"
            " the board adds an email to their record and invites them.",
        )
    return "success", "Approved: the account is updated."


@login_required
@require_POST
def account_change_decide(request, pk, decision):
    from community.models import AccountChangeRequest

    policy.require(request.user, "account.approve_change")
    change = get_object_or_404(AccountChangeRequest.objects.for_user(request.user), pk=pk)
    try:
        change = services.decide_account_change(
            change,
            approve=decision == "approve",
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
    except services.CommunityError as exc:
        messages.error(request, str(exc))
    else:
        if decision == "approve":
            level, text = _approved_message(change)
            getattr(messages, level)(request, text)
        else:
            messages.success(request, "Declined.")
    return redirect("lot_detail", pk=change.account.lot_id)


def owner_account_panel(user, lot_id, bound=None, prefill=None) -> dict:
    """My home: who is on the account, the owner's change requests and the
    forms to ask for more."""
    from community.models import AccountChangeRequest

    data = my_account_people(user, lot_id)
    if not data:
        return {}
    changes = list(
        AccountChangeRequest.objects.for_user(user)
        .filter(account=data["account"])
        .select_related("contact__person", "ownership__person")[:10]
    )
    _add_deed_files(changes)
    data["changes"] = changes
    data["can_request"] = lot_id in policy.roles_for(user).owned_lot_ids and policy.can(
        user, "account.request_change"
    )
    if data["can_request"]:
        data.update(_request_forms(user, data["account"], bound, prefill))
    return data


def _add_deed_files(changes) -> None:
    from documents.attachments import attachments_for

    for ch in changes:
        ch.deed_files = list(attachments_for(ch)) if ch.is_owner_change else []


def _period_account(accounts, start, end):
    """Of a former owner's accounts on one lot, the one for the ownership
    period ``start``..``end``."""

    def overlap(a) -> int:
        lo = max(a.opened_on, start)
        hi = min(a.closed_on or end, end)
        return (hi - lo).days

    covering = [
        a for a in accounts if a.opened_on <= start and (a.closed_on is None or a.closed_on > start)
    ]
    if covering:
        return covering[-1]
    return max(accounts, key=overlap, default=None)


def _former_period(roles, lot_id, start, end) -> dict:
    """One former ownership period: its account and statement (shared by
    My history and its statement PDF, so both show the same figures)."""
    from ledger.accounts import ALL
    from ledger.services import period_statement
    from payments import opening_hold

    with system_access("my history"):
        # The account of this period (someone who sold, bought back and
        # sold again has one per period, BUG-010): the one open on the
        # day the period started, else the one overlapping it most.
        mine = list(
            Account.objects.filter(pk__in=roles.former_account_ids, lot_id=lot_id)
            .select_related("lot")
            .order_by("opened_on", "id")
        )
        account = _period_account(mine, start, end)
        lot = account.lot if account else None
    # Their own ownership account only (D33-acctfix-1). Once it is
    # dormant nobody else is on it, so later entries on it (a refund of
    # their credit) are theirs too; the credit still owed is shown.
    # Only for someone on it when it closed (CodeRabbit sweep): a co-owner
    # removed earlier keeps their own end date after the others sell.
    dormant = (
        account is not None
        and not account.is_active
        and account.closed_on is not None
        and (end is None or end >= account.closed_on)
    )
    statement = period_statement(
        lot_id,
        start,
        end,
        account=account.pk if account else ALL,
        include_after_end=dormant,
    )
    sold = (
        period_statement(lot_id, start, end, account=account.pk if account else ALL)
        if dormant
        else statement
    )
    return {
        "lot": lot,
        "account": account,
        "start": start,
        "end": end,
        "statement": statement,
        "sold_balance": sold.balance,
        "credit_owed": -statement.balance if dormant and statement.balance < 0 else 0,
        "dormant": dormant,
        "balance_unknown": opening_hold.balance_unknown(lot_id),
    }


@login_required
def my_history_statement_pdf(request, index):
    """A former owner's statement for one of their own periods (WT-010).
    The period is picked from their own roles, so nobody can ask for
    another's; read-only, and audited like any statement download."""
    policy.require(request.user, "history.view_own")
    from django.utils import timezone

    from audit.services import record_event
    from community.models import Person
    from documents.attachments import pdf_response
    from ledger.letters import former_statement_pdf

    roles = policy.roles_for(request.user)
    if not 0 <= index < len(roles.former_periods):
        raise Http404
    lot_id, start, end = roles.former_periods[index]
    period = _former_period(roles, lot_id, start, end)
    if period["lot"] is None:
        raise Http404
    with system_access("former owner's own name"):
        person = Person.objects.filter(pk=roles.person_id).first()
    if request.GET.get("period"):
        # "Statement for..." (0.55): their own period's account, from their
        # start to the day before the sale; on a dormant account (nobody
        # else on it) later entries such as a refund of their credit too.
        import datetime

        from ledger import period_statements

        dormant = period["dormant"]
        hi = None if dormant or end is None else end - datetime.timedelta(days=1)
        return period_statements.download(
            request,
            period["lot"],
            period["account"].pk,
            lo=start,
            hi=hi,
            back=reverse("my_history"),
            name=person.display_name if person else "",
        )
    record_event(
        "ledger.statement_downloaded",
        request=request,
        actor=request.user,
        target=period["lot"],
        metadata={"lot_id": lot_id},
    )
    return pdf_response(
        former_statement_pdf(
            name=person.display_name if person else "",
            lot=period["lot"],
            account_number=period["account"].number,
            start=start,
            end=end or timezone.localdate(),
            statement=period["statement"],
        ),
        f"statement-{period['account'].number}.pdf",
    )


def former_debts(user) -> list[tuple[str, int]]:
    """(home, what is still owed) on each of a former owner's own old accounts, the
    figure My history shows."""
    roles = policy.roles_for(user)
    out = []
    for lot_id, start, end in roles.former_periods:
        period = _former_period(roles, lot_id, start, end)
        if period["dormant"] and period["statement"].balance > 0:
            out.append((period["lot"].label, period["statement"].balance))
    return out


def _later_lines(statement, end) -> list[str]:
    """The entries on a former owner's dormant account from after the sale,
    each in one plain sentence (0.67.0, WP-HOME-024): "Your $45.00 payment
    of Nov 3 was applied to your old account on Dec 3." No account numbers."""
    from core.dates import short_date
    from core.money import format_cents
    from ledger import owner_words
    from ledger.services import owner_entry_text

    if end is None:
        return []
    later = [e for e in statement.entries if e.posted_on >= end]
    words = owner_entry_text(later)
    out = []
    for e in later:
        amount = format_cents(abs(e.amount_cents))
        what = "payment" if e.amount_cents < 0 else "charge"
        moved = getattr(e, "moved_from_id", None)
        if e.kind == "refund":
            out.append(f"The association refunded {amount} to you on {short_date(e.posted_on)}.")
        elif moved:
            out.append(
                f"Your {amount} {what} of {short_date(e.posted_on)} was applied to your old"
                f" account on {short_date(e.created_at)}."
            )
        else:
            text = words.get(e.pk) or owner_words.everyday(e)  # D-EVERYDAY-TERM
            out.append(
                f"A {amount} {what} ({text}) was recorded on your old account on"
                f" {short_date(e.posted_on)}, after the sale."
            )
    return out


@login_required
def my_history(request):
    """Former owners: their own records from their time, read-only."""
    policy.require(request.user, "history.view_own")
    from django.utils import timezone

    from arc.models import ArcRequest
    from compliance.models import Violation
    from compliance.services import rows_as_read as violations_as_read
    from ledger import period_statements
    from ledger.disbursements import checks_for_account
    from ledger.letters import balance_questions
    from ledger.models import ResaleRequest
    from ledger.services import statement_rows

    def dormant_of(period) -> bool:
        return period["dormant"]

    roles = policy.roles_for(request.user)
    periods = []
    for index, (lot_id, start, end) in enumerate(roles.former_periods):
        period = _former_period(roles, lot_id, start, end)
        period["index"] = index
        period["rows"] = statement_rows(period["statement"])
        # "Statement for..." (0.55): the years of their own time only.
        last = (end or timezone.localdate()).year if not dormant_of(period) else None
        period["period_years"] = [
            y for y in period_statements.years(start) if last is None or y <= last
        ]
        # Refund checks written to them for this period (D52). An account
        # that stays open (a co-owner removed by a deed change) shows only
        # checks from before they left, like its statement (D87).
        account = period["account"]
        dormant = period["dormant"]
        period["checks"] = checks_for_account(
            account.pk if account else None, before=None if dormant else end
        )
        # Three labelled lines and the later entries in words (0.67.0,
        # WD-HOME-015, WP-HOME-024): balance at sale, later changes on the
        # old account, balance now; never another account's number.
        period["balance_now"] = period["statement"].balance
        period["later_cents"] = period["balance_now"] - period["sold_balance"]
        period["later_lines"] = _later_lines(period["statement"], end) if dormant else []
        periods.append(period)
    from core.scoping import former_era_q
    from operations.models import OwnerRequest

    # Requests from their time only (not a home they own or follow now), the morning of
    # the sale included.
    era = former_era_q(roles)
    return render(
        request,
        "community/my_history.html",
        {
            "periods": periods,
            # Where checks go for an old balance (WT-010); no phone number on
            # the page (owner 2026-12-03): questions go to Ask the board.
            "questions": balance_questions(),
            "requests": OwnerRequest.objects.for_user(request.user)
            .filter(era)
            .select_related("lot"),
            "arc": ArcRequest.objects.for_user(request.user).select_related("lot"),
            "violations": violations_as_read(
                request.user, Violation.objects.for_user(request.user).select_related("lot")
            ),
            "resales": ResaleRequest.objects.for_user(request.user).select_related("lot"),
        },
    )


__all__ = ["ContactMethodKind"]
