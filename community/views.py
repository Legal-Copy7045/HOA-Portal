"""Owner and board pages for lots, people, ownership, seats, offices, roles.

Every object is fetched through ``Model.objects.for_user(request.user)``, so an
object outside the user's scope is a 404. Every change goes through
community.services, which re-checks permission and writes the audit event.
"""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community import forms, office_handover, services, setup, site_time
from community.models import (
    BoardSeat,
    GoverningRule,
    Lot,
    OfficeHolding,
    Ownership,
    Person,
    Role,
    RoleAssignment,
    SysadminNomination,
)
from community.services import CommunityError
from core import fresh_mfa, policy


def _scoped(model, request, pk):
    return get_object_or_404(model.objects.for_user(request.user), pk=pk)


def _done(request, message: str, to: str) -> object:
    messages.success(request, message)
    return redirect(to)


def _failed(request, exc: Exception, to: str) -> object:
    messages.error(request, str(exc))
    return redirect(to)


def _invalid(request, form, to: str) -> object:
    for errors in form.errors.values():
        for error in errors:
            messages.error(request, error)
    return redirect(to)


# --- Owners -----------------------------------------------------------------------


@login_required
def my_lot(request):
    return render_my_lot(request)


def render_my_lot(request, bound=None):
    """My home. ``bound``: (account pk, form key, form) of a request form that
    came back with errors, shown again open with what was typed."""
    policy.require(request.user, "lot.view_own")
    roles = policy.roles_for(request.user)
    from community.account_views import owner_account_panel
    from community.models import CONTACT_KIND_HELP, ContactKind

    lots = Lot.objects.for_user(request.user).filter(pk__in=roles.account_lot_ids)
    owners = Ownership.objects.for_user(request.user).active().select_related("person")
    # Owner 2026-12-08: "Yes, start an ownership change" from Change name.
    from community.name_views import OWNERSHIP_PREFILL

    prefill = request.session.pop(OWNERSHIP_PREFILL, None) if bound is None else None
    from documents.home_documents import for_home

    return render(
        request,
        "community/my_lot.html",
        {
            "lots": [
                (
                    lot,
                    [o for o in owners if o.lot_id == lot.pk],
                    owner_account_panel(request.user, lot.pk, bound, prefill),
                    # D-HOME-DOCS: the documents of this owner's own time.
                    for_home(lot, request.user),
                )
                for lot in lots
            ],
            "contact_kinds": [(k.value, k.label, CONTACT_KIND_HELP[k]) for k in ContactKind],
        },
    )


@login_required
def board_and_committees(request):
    """Who serves: board members with their offices, and the committees with
    their members, for every resident (streamlining). Since 0.89.0 each board
    member's photo (else initials) and contact details too, but only as the
    neighbor directory shows them to this viewer (owner 2026-12-09)."""
    from core import features

    policy.require(request.user, "board_committees.view")
    committees = []
    if features.enabled("committees", request):
        from governance import services as governance

        committees = governance.committees_public(actor=request.user)
    return render(
        request,
        "community/board_and_committees.html",
        {
            "board": services.board_members_public(actor=request.user),
            "committees": committees,
            "show_committees": features.enabled("committees", request),
        },
    )


# --- Lots (board, auditor; owners only their own via the detail page) -------------


@login_required
def lot_list(request):
    """Homes and owners: every lot with its current owners; the roster view
    adds each account's other people, contact details and balance (and the
    CSV export). The old Roster page redirects here."""
    policy.require(request.user, "lot.view_all")
    view = request.GET.get("view")
    roster_view = view == "roster" and policy.can(request.user, "roster.view")
    if roster_view:
        return _roster(request)
    can_signups = policy.can(request.user, "invite.send")
    if view == "signups" and can_signups:
        # The old Sign-ups tab: one page, Invitations, since 0.69.0.
        return redirect("rollout")
    lots = sorted(Lot.objects.for_user(request.user), key=lambda lot: lot.sort_key)
    current = Ownership.objects.for_user(request.user).active().select_related("person")
    owners: dict[int, list] = {}
    for ownership in current:
        owners.setdefault(ownership.lot_id, []).append(ownership.person)
    # Roles against the owners (owner 2026-11-30): short tags, BM for a board
    # member, ARC for an ARC reviewer, with the full name on hover.
    from community.models import BoardSeat, RoleAssignment
    from community.models import Role as StaffRole

    board_ids = set(
        BoardSeat.objects.for_user(request.user).active().values_list("person_id", flat=True)
    )
    arc_ids = set(
        RoleAssignment.objects.for_user(request.user)
        .active()
        .filter(role=StaffRole.ARC_REVIEWER)
        .values_list("person_id", flat=True)
    )
    for people in owners.values():
        for person in people:
            person.role_tags = [
                tag
                for tag, ids in (
                    (("BM", "Board member"), board_ids),
                    (("ARC", "ARC reviewer"), arc_ids),
                )
                if person.pk in ids
            ]
    rows = [(lot, owners.get(lot.pk, [])) for lot in lots]
    # Find one home without scrolling every row (WT-029): number, address or
    # an owner's name. Never logged or audited, like portal search.
    q = request.GET.get("q", "").strip()[:100]
    if q:
        needle = q.casefold().removeprefix("lot ").strip()
        rows = [
            (lot, people)
            for lot, people in rows
            if needle == str(lot.number)
            or needle in lot.label.casefold()
            or any(needle in p.display_name.casefold() for p in people)
        ]
    return render(
        request,
        "community/lot_list.html",
        {
            "rows": rows,
            "q": q,
            "total": len(lots),
            "roster_view": False,
            "can_roster": policy.can(request.user, "roster.view"),
            "can_signups": can_signups,
            "can_import": policy.can(request.user, "ownership.manage"),
        },
    )


@login_required
def lot_detail(request, pk):
    lot = _scoped(Lot, request, pk)
    ownerships = Ownership.objects.for_user(request.user).filter(lot=lot).select_related("person")
    can_manage = policy.can(request.user, "ownership.manage")
    from community.account_views import account_context
    from core import conflicts

    # Own matters (D65): one's own home reads as the homeowner's page here;
    # its ownership changes are another board member's to record.
    own = conflicts.page_context(request.user, lot)

    accounts = (
        account_context(request.user, lot) if policy.can(request.user, "account.manage") else {}
    )
    current = [o for o in ownerships if o.is_active()]
    from community import sale_change
    from documents.home_documents import for_home

    return render(
        request,
        "community/lot_detail.html",
        {
            # D-HOME-DOCS (owner 2026-12-13): every document about the home.
            "all_home_docs": for_home(lot, request.user),
            **accounts,
            **own,
            "lot": lot,
            "current": current,
            "type_mismatch": ownership_type_mismatch(current) if can_manage else "",
            "history": [o for o in ownerships if not o.is_active()] if can_manage else [],
            "can_manage": can_manage,
            "can_change": can_manage and not own["own_matter"],
            "sale": sale_change.for_page(request.user, lot)
            if can_manage and not own["own_matter"]
            else None,
            "uncharged": _uncharged(request.user, lot),
            **_sale_money(request.user, lot),
        },
    )


def ownership_type_mismatch(current) -> str:
    """A plain-words warning for the board when the current owners' recorded
    ownership types disagree with how many owners there are (owner
    2026-12-07): a "Sole owner" beside another current owner, or a lone
    "Joint owner". Only a warning: nothing is changed, and no permission or
    household depends on the type. "" when consistent."""
    from community.models import OwnershipType

    if len(current) > 1:
        sole = [o.person.display_name for o in current if o.ownership_type == OwnershipType.SOLE]
        if sole:
            return (
                f"{', '.join(sole)} {'is' if len(sole) == 1 else 'are'} recorded as Sole owner, "
                f"but this home has {len(current)} current owners. Check the deed."
            )
    elif len(current) == 1 and current[0].ownership_type == OwnershipType.JOINT:
        return (
            f"{current[0].person.display_name} is recorded as Joint owner, but is this home's "
            "only current owner. Check the deed."
        )
    return ""


def _uncharged(user, lot) -> dict | None:
    """D175 (owner 2026-12-07): an owner assigned to a home that had none,
    with a deed date before the charges began: earlier months were not
    charged (never back-charged automatically); the board adds any owed."""
    if not policy.can(user, "ledger.manage"):
        return None
    from ledger.services import uncharged_since_owner

    note = uncharged_since_owner(lot)
    if note is not None:
        note["can_charge"] = policy.can(user, "chargeback.propose")
    return note


def _sale_money(user, lot) -> dict:
    """Money around a sale on the home's page (0.55.0): the capital
    contributions recorded with its transfers, and each dormant (sellers')
    account left with a credit, with a link to refund it through the owner
    refund disbursement (D52)."""
    from core import features

    out: dict = {"contributions": [], "seller_credits": []}
    if policy.can(user, "capital_contribution.view"):
        from ledger.capital_contribution import for_lot

        out["contributions"] = for_lot(lot.pk)
    if policy.can(user, "disbursement.propose") and features.enabled("disbursements"):
        from community.models import Account
        from core.scoping import system_access
        from ledger.disbursements import account_credit, reserved_cents

        with system_access("sellers' credits on the home page"):
            dormant = list(Account.objects.filter(lot=lot, closed_on__isnull=False))
            for account in dormant:
                available = account_credit(account) - reserved_cents(account.pk)
                if available > 0:
                    out["seller_credits"].append({"account": account, "cents": available})
    return out


@login_required
@require_POST
def lot_transfer(request, pk):
    policy.require(request.user, "ownership.manage")
    lot = _scoped(Lot, request, pk)
    back = reverse("lot_detail", args=[lot.pk])
    form = forms.TransferForm(request.POST, user=request.user)
    if not form.is_valid():
        return _invalid(request, form, back)
    try:
        services.transfer_lot(
            lot,
            new_owners=list(form.cleaned_data["new_owners"]),
            transfer_date=form.cleaned_data["transfer_date"],
            ownership_type=form.cleaned_data["ownership_type"] or None,
            contribution=form.contribution(),
            actor=request.user,
            request=request,
        )
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, f"{lot.label}: transfer recorded.", back)


@login_required
@require_POST
def ownership_end(request, pk):
    policy.require(request.user, "ownership.manage")
    ownership = _scoped(Ownership, request, pk)
    back = (
        request.POST.get("back") == "person"
        and reverse("person_detail", args=[ownership.person_id])
    ) or reverse("lot_detail", args=[ownership.lot_id])
    form = forms.EndDateForm(request.POST)
    if not form.is_valid():
        return _invalid(request, form, back)
    try:
        services.end_ownership(
            ownership, end_date=form.cleaned_data["end_date"], actor=request.user, request=request
        )
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, "Ownership ended.", back)


# --- Board dashboard and people ----------------------------------------------------


@login_required
def board_home(request):
    """The old Board overview: its alerts are at the top of My items now, so
    bookmarks and emailed links land there."""
    if not policy.can(request.user, "task.manage"):  # board and manager
        policy.require(request.user, "person.manage")
    return redirect("my_items")


PEOPLE_PAGE_SIZE = 25


@login_required
def people(request):
    policy.require(request.user, "person.manage")
    form = forms.PersonForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Owner 2026-12-02: warn before adding someone who may already be
        # recorded (same email, or the same name); "Add anyway" goes on.
        if request.POST.get("confirm_duplicate") != "1":
            matches = services.similar_people(actor=request.user, **form.cleaned_data)
            if matches:
                return render(
                    request,
                    "community/person_duplicate.html",
                    {
                        "matches": matches,
                        "data": form.cleaned_data,
                        "merge_pairs": _merge_pairs(request.user, matches),
                    },
                )
        try:
            person = services.record_person(
                actor=request.user, request=request, **form.cleaned_data
            )
        except CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            return _done(request, "Person added.", reverse("person_detail", args=[person.pk]))
        # Not saved: the page again below, the form open with what was typed.
    # A record merged into another is hidden from the list (D-MERGE).
    people_ = (
        Person.objects.for_user(request.user)
        .filter(merged_into__isnull=True)
        .select_related("user")
    )
    total = people_.count()
    # Find a person without scrolling every row (WT-037): name, email or the
    # address of a home they own now. Never logged or audited, like portal search.
    q = request.GET.get("q", "").strip()[:100]
    if q:
        from django.db.models import Q

        by_home = (
            Ownership.objects.for_user(request.user)
            .active()
            .filter(
                Q(lot__street_address__icontains=q) | Q(lot__number=int(q) if q.isdigit() else -1)
            )
        )
        home_people = list(by_home.values_list("person_id", flat=True))
        people_ = people_.filter(
            Q(display_name__icontains=q) | Q(email__icontains=q) | Q(pk__in=home_people)
        )
    # No sign-up filters here: Homes and owners' Sign-ups view is the one
    # place that answers who has not signed up (WT-001, D88).
    # Homes and roles of every person, and the role filter (?role=), in a
    # fixed number of scoped queries whatever the number of people.
    from community import people_list

    by_person = people_list.summaries(request.user)
    found = list(people_)
    role = request.GET.get("role", "")
    if role not in people_list.FILTER_KEYS:
        role = ""
    counts = people_list.counts(found, by_person)
    empty = people_list.Summary()
    rows = [
        {"person": p, "summary": by_person.get(p.pk, empty)}
        for p in found
        if not role or role in by_person.get(p.pk, empty).groups
    ]
    filters = [{"key": k, "label": label, "count": counts[k]} for k, label in people_list.FILTERS]
    # WT-023 (0.54.0): 25 people a page, after the search and the role filter
    # (both server-side); the pager keeps ?q= and ?role=.
    from core import lists

    page = lists.paginate(request, rows, PEOPLE_PAGE_SIZE)
    rows = list(page.object_list)
    context = {
        "rows": rows,
        "page": page,
        "matched": page.paginator.count,
        "people": [r["person"] for r in rows],
        "filters": filters,
        "role": role,
        "form": form,
        "q": q,
        "total": total,
    }
    if policy.can(request.user, "access_review.record"):
        # Sign-in methods (owner 2026-12-07): each login's method types and
        # counts, for the page's people only (two queries).
        from accounts import signin_methods

        found = signin_methods.methods_for(request.user, [r["person"].user_id for r in rows])
        for r in rows:
            if r["person"].user_id:
                r["methods"] = found.get(r["person"].user_id, signin_methods.Methods())
        context["show_methods"] = True
        # Encourage stronger sign-in (owner 2026-12-07): counts only, read
        # while phone codes or the nudge are switched on.
        from accounts import stronger_signin
        from core import features as feature_switches

        if feature_switches.enabled("phone_signin", request) or feature_switches.enabled(
            stronger_signin.FEATURE, request
        ):
            context["stronger"] = stronger_signin.counts(request.user)
        # The quarterly access review lives here, not in Settings (streamlining).
        from accounts import access_review

        last = access_review.latest()
        context["access_review"] = {
            "last_on": last.reviewed_at if last else None,
            "due": access_review.is_due(),
        }
    return render(request, "community/people.html", context)


def _merge_pairs(user, matches) -> list[tuple]:
    """D-MERGE: when the records already found are themselves duplicates of
    each other, offer to merge each into one kept record (the one with a
    sign-in, else the oldest)."""
    if len(matches) < 2 or not policy.can(user, "person.merge"):
        return []
    keeper = min(matches, key=lambda p: (p.user_id is None, p.pk))
    return [(p, keeper) for p in matches if p.pk != keeper.pk and not p.user_id]


def _phone_note(person) -> list[str]:
    from accounts import phone_signin

    return phone_signin.board_note(person)


@login_required
def person_detail(request, pk):
    policy.require(request.user, "person.manage")
    from accounts.auth import has_strong_authenticator
    from accounts.board_forms import StartResetForm
    from accounts.mfa_reset import household_bars
    from accounts.models import Invitation
    from accounts.suspension_views import person_card
    from core.preview import person_preview_allowed
    from core.preview import previewable as preview_refusal

    person = _scoped(Person, request, pk)
    user = request.user
    if person.merged_into_id:
        # D-MERGE: a merged record's page is the kept record's; its own
        # records stay readable from "Also recorded as".
        messages.info(request, f"{person.display_name} is merged into this record.")
        return redirect("person_detail", pk=person.merged_into_id)
    has_mfa = bool(person.user_id and has_strong_authenticator(person.user))
    # D164: a homeowner-side login whose codes by phone work has its second
    # factor (never a board or staff login: those need a passkey or app).
    mfa_by_phone = False
    if person.user_id and not has_mfa:
        from accounts import phone_signin

        mfa_by_phone = phone_signin.works_for(person.user)
    setup_again = None
    if person.user_id and not has_mfa and policy.can(user, "invite.send"):
        # D59: a login that never finished setting up gets a new setup link;
        # any other login without an authenticator needs the reset.
        from accounts.services import setup_again_refusal

        setup_again = {"refusal": setup_again_refusal(person)}
    offices = OfficeHolding.objects.for_user(user).filter(person=person)
    return render(
        request,
        "community/person_detail.html",
        {
            "person": person,
            "is_me": person.user_id == user.pk,
            # Never offer "Nominate as sysadmin" for a sysadmin (0.91.0 walk fix;
            # the service refuses it too).
            "is_sysadmin": RoleAssignment.objects.for_user(user)
            .filter(person=person, role=Role.SYSADMIN)
            .active()
            .exists(),
            # The person's Communication tab (0.70.0, feature "inbox").
            "inbox_on": _inbox_on(request),
            # View as this person (owner 2026-11-30): those who may preview,
            # for someone with a homeowner side who is not themselves.
            "can_view_as": person_preview_allowed()
            and policy.can(user, "portal.preview_as_owner")
            and not preview_refusal(person, user),
            "has_mfa": has_mfa,
            "mfa_by_phone": mfa_by_phone,
            # Why codes by phone would not be offered (owner 2026-12-08), for
            # someone not yet signed up with a passkey or app; never a number.
            "phone_note": [] if has_mfa else _phone_note(person),
            "setup_again": setup_again,
            "summary": _person_summary(user, person),
            "ownerships": Ownership.objects.for_user(user)
            .filter(person=person)
            .select_related("lot"),
            "seats": BoardSeat.objects.for_user(user).filter(person=person),
            "offices": offices,
            # What to change outside the portal, for 60 days (D-HANDOVER).
            "handovers": office_handover.lists_for(offices, user),
            "roles": RoleAssignment.objects.for_user(user).filter(person=person),
            "invitations": Invitation.objects.for_user(user).filter(person=person)[:5],
            "ownership_form": forms.LotOwnershipForm(user=user),
            # Ids of their own: the page has several forms with a "Start date" and a "Citation" box,
            # and one "End seat" per seat, and a label only reaches the first box with its id.
            "seat_form": forms.SeatForm(auto_id="seat-%s"),
            "end_seat_form": forms.EndSeatForm(auto_id=False),
            "end_seat_after": timezone.localdate(),
            "office_form": forms.OfficeForm(auto_id="office-%s"),
            "role_form": forms.RoleForm(auto_id="role-%s"),
            "end_form": forms.EndDateForm(),
            "reset_form": StartResetForm(),
            "reset_barred": person.user is not None
            and household_bars(user, person.user, page=True),
            "contact": _person_contact(user, person),
            "bouncing": _bouncing(person),
            "mailing_form": _board_mailing_form(person),
            "email_card": _email_card(user, person),
            "delivery_card": _delivery_card(user, person),
            "tester": _tester_card(user, person),
            # D-MERGE: records merged into this one, and the merge action.
            "also_recorded": Person.objects.for_user(user)
            .filter(merged_into=person)
            .order_by("display_name"),
            "can_merge": policy.can(user, "person.merge"),
            "can_sends": policy.can(user, "comms.view_deliveries"),
            # D-SUSPEND: suspend, lift or remove the login.
            "login_card": person_card(user, person),
        },
    )


def _delivery_card(user, person) -> dict:
    """D-NOLOGIN: the board records an owner's request for email or mail."""
    from community import delivery_requests

    out = delivery_requests.card(user, person)
    out["form"] = forms.DeliveryRequestForm(
        initial={"choice": "post" if _consented(person) else "email"}
    )
    out["decide_form"] = forms.DeliveryDecideForm()
    return out


def _consented(person) -> bool:
    from community.models import ContactProfile
    from core.scoping import system_access

    with system_access("person page: delivery choice"):
        return ContactProfile.objects.filter(person=person, electronic_notice_consent=True).exists()


def _tester_card(user, person) -> dict | None:
    """Add as tester (D163 addendum, owner 2026-12-02): test systems only,
    for a board member; whether they are on the list (the template links
    Testers only for whoever may open it)."""
    from comms import testmail

    if not testmail.active() or not policy.can(user, "testers.add_person"):
        return None
    row = testmail.tester_for(person)
    phone = row.phone if row is not None else testmail.phone_of(user, person)
    return {
        "on_list": row is not None,
        "has_email": bool(testmail.person_address(person)),
        "phone_end": phone[-4:],
    }


def _email_card(user, person) -> dict:
    """The "Email on record" box (D54 addendum, owner 2026-12-07): a form for
    someone with no login, or for an owner who signed up and lost their mailbox
    (D-SIGNIN-EMAIL); read-only for board and staff, and for one's own household
    (D65)."""
    from core import conflicts

    if person.user_id:
        why = services.signin_email_refusal(user, person)
        if why:
            return {"locked": why}
        return {
            "form": forms.PersonEmailForm(initial={"email": person.user.email}),
            "signin": True,
        }
    if conflicts.own_matter(user, person) or conflicts.shares_a_home(user, person):
        return {
            "locked": "This person shares a home with you: another board member records "
            "their email."
        }
    from accounts.models import Invitation, InvitationChannel

    open_links = (
        Invitation.objects.for_user(user)
        .filter(person=person, channel=InvitationChannel.EMAIL)
        .pending()
        .exists()
    )
    return {
        "form": forms.PersonEmailForm(initial={"email": person.email}),
        "open_links": open_links,
    }


@login_required
@require_POST
def person_email(request, pk):
    """The board sets or changes the email on record of someone who has not
    signed up (D54 addendum, owner 2026-12-07). Board only (``person.manage``),
    with a fresh passkey or app check (the 0.59.0 contact-change rule);
    the service refuses one's own record and household, a login, and an
    email someone else in the portal has."""
    policy.require(request.user, "person.manage")
    person = _scoped(Person, request, pk)
    back = reverse("person_detail", args=[person.pk]) + "#email"
    form = forms.PersonEmailForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid email address.")
        return redirect(back)
    change = services.set_signin_email_by_board if person.user_id else services.set_email_by_board
    try:
        done = change(person, form.cleaned_data["email"], actor=request.user, request=request)
    except services.StaffFreshCheckNeeded as exc:
        messages.info(request, str(exc))
        return redirect(fresh_mfa.prompt_url(request, back))
    except CommunityError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if not done["changed"]:
        messages.info(request, "No change: that email is already on record.")
    elif person.user_id:
        messages.success(
            request,
            "Sign-in email changed. They and the board were told. They sign in with the new "
            "address and their own passkey, app or phone code. If they lost that too, another "
            "board member resets it.",
        )
    elif done.get("email_choice_reset"):
        messages.warning(
            request,
            "Email saved. They had chosen email, so notices, statements and letters go by mail "
            "until you record their request for email at the new address under Asked for "
            "email or mail. The earlier address was told.",
        )
    elif done["invitations_cancelled"]:
        messages.success(
            request,
            "Email saved. The invitation sent to the earlier address no longer works: send "
            "a new one.",
        )
    else:
        messages.success(request, "Email saved. You can now send them an invitation.")
    return redirect(back)


@login_required
@require_POST
def person_delivery(request, pk):
    """The board records an owner's request for notices, statements and
    letters by email (or by mail again), for an owner without a login
    (D-NOLOGIN, owner 2026-12-17). The approval rule
    ``community.delivery_request`` decides whether it applies at once."""
    from community import delivery_requests

    policy.require(request.user, "person.manage")
    person = _scoped(Person, request, pk)
    back = reverse("person_detail", args=[person.pk]) + "#delivery"
    form = forms.DeliveryRequestForm(request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
        return redirect(back)
    data = form.cleaned_data
    try:
        req = delivery_requests.record(
            person,
            choice=data["choice"],
            asked_on=data["asked_on"],
            how=data["how"],
            note=data["note"],
            actor=request.user,
            request=request,
        )
    except services.StaffFreshCheckNeeded as exc:
        messages.info(request, str(exc))
        return redirect(fresh_mfa.prompt_url(request, back))
    except CommunityError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if delivery_requests.hasattr_decision(req):
        messages.success(request, "Recorded and applied. They are emailed a confirmation.")
    else:
        messages.success(request, "Recorded. Another board member approves it from My items.")
    return redirect(back)


@login_required
@require_POST
def person_delivery_decide(request, pk):
    """Approve, refuse or withdraw a recorded request (D-NOLOGIN)."""
    from community import delivery_requests
    from community.models import DeliveryRequest

    policy.require(request.user, "person.manage")
    req = _scoped(DeliveryRequest, request, pk)
    back = reverse("person_detail", args=[req.person_id]) + "#delivery"
    form = forms.DeliveryDecideForm(request.POST)
    note = form.cleaned_data["note"] if form.is_valid() else ""
    try:
        if request.POST.get("action") == "approve":
            delivery_requests.approve(req, actor=request.user, request=request)
            messages.success(request, "Approved and applied. They are emailed a confirmation.")
        else:
            delivery_requests.refuse(req, note=note, actor=request.user, request=request)
            messages.success(request, "Request closed.")
    except services.StaffFreshCheckNeeded as exc:
        messages.info(request, str(exc))
        return redirect(fresh_mfa.prompt_url(request, back))
    except CommunityError as exc:
        messages.error(request, str(exc))
    return redirect(back)


def _board_mailing_form(person, data=None):
    """The board's "Change mailing address" form (owner 2026-12-02), filled
    from their record."""
    from community.models import ContactProfile
    from community.profile_views import MailingForm
    from core.scoping import system_access

    with system_access("person page: mailing address"):
        profile = ContactProfile.objects.filter(person=person).first()
    initial = {"where": "home"}
    if profile is not None and profile.mail_to_home is False and profile.mail_street:
        initial = {
            "where": "other",
            "street": profile.mail_street,
            "unit": profile.mail_unit,
            "city": profile.mail_city,
            "state": profile.mail_state or "PA",
            "zip_code": profile.mail_zip,
        }
    form = MailingForm(data, initial=initial, prefix="mail")
    form.fields["where"].choices = [
        ("home", "Their home's address (only while they own a home here)"),
        ("other", "A different address"),
    ]
    return form


@login_required
@require_POST
def person_mailing_address(request, pk):
    """The board changes a person's mailing address for post (owner
    2026-12-02): a former owner's forwarding address, for example. Board
    only, never one's own record; the change history keeps the old one."""
    policy.require(request.user, "person.manage")
    person = _scoped(Person, request, pk)
    back = reverse("person_detail", args=[person.pk]) + "#contact"
    form = _board_mailing_form(person, request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
        return redirect(back)
    data = form.cleaned_data
    try:
        done = services.record_mailing_address(
            person,
            to_home=data["where"] == "home",
            street=data["street"],
            unit=data["unit"],
            city=data["city"],
            state=data["state"],
            zip_code=data["zip_code"],
            actor=request.user,
            request=request,
        )
    except services.StaffFreshCheckNeeded as exc:
        from core import fresh_mfa

        messages.info(request, str(exc))
        return redirect(fresh_mfa.prompt_url(request, back))
    except CommunityError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if done["changed"]:
        messages.success(
            request,
            "Mailing address saved. The earlier one stays in the history, and they are told "
            "it was changed.",
        )
    else:
        messages.info(request, "No change: that address is already on file.")
    return redirect(back)


def _person_summary(user, person):
    """The homes and roles a person holds now, labelled as on People."""
    from community import people_list

    return people_list.summaries(user, person_ids=[person.pk]).get(person.pk, people_list.Summary())


def _bouncing(person) -> list[dict]:
    """Addresses of this person that bounce (D74), while the feature is on."""
    from comms import bounces

    return bounces.bouncing(person) if bounces.feature_on() else []


def _person_contact(user, person) -> dict:
    """How the association reaches this person (D44): notices choice, the
    address paper goes to, extra emails and phones. Board pages only."""
    from community.models import ContactMethod, ContactMethodKind, ContactProfile

    profile = ContactProfile.objects.for_user(user).filter(person=person).first()
    methods = list(ContactMethod.objects.for_user(user).filter(person=person))
    address, source = services.postal_address(person)
    return {
        "profile": profile,
        "answered": bool(profile and profile.consent_changed_at),
        "consent": bool(profile and profile.electronic_notice_consent),
        "address": address,
        "source": source,
        "emails": [m for m in methods if m.kind == ContactMethodKind.EMAIL],
        "phones": [m for m in methods if m.kind == ContactMethodKind.PHONE],
        "needs_check": services.needs_address_check(person.pk),
    }


def _person_action(form_class, do, success, *, fresh: bool = False):
    """Build a POST view: validate form, call a service, report the result.
    ``fresh``: granting a seat, office or role asks for a fresh passkey or
    app check first (D168; the service checks too)."""

    @login_required
    @require_POST
    def view(request, pk):
        policy.require(request.user, "person.manage")
        person = _scoped(Person, request, pk)
        back = reverse("person_detail", args=[person.pk])
        if fresh and not fresh_mfa.is_fresh(request):
            return fresh_mfa.ask(request, back)
        form = form_class(
            request.POST, **({"user": request.user} if form_class is forms.LotOwnershipForm else {})
        )
        if not form.is_valid():
            return _invalid(request, form, back)
        try:
            do(request, person, form.cleaned_data)
        except CommunityError as exc:
            return _failed(request, exc, back)
        return _done(request, success, back)

    return view


person_add_ownership = _person_action(
    forms.LotOwnershipForm,
    lambda r, p, d: services.record_ownership(person=p, actor=r.user, request=r, **d),
    "Ownership recorded.",
)
person_add_seat = _person_action(
    forms.SeatForm,
    lambda r, p, d: services.propose_board_seat(person=p, actor=r.user, request=r, **d),
    "Done. If a second board member's approval is needed, it is waiting on Approvals.",
    fresh=True,
)
person_add_office = _person_action(
    forms.OfficeForm,
    lambda r, p, d: services.record_office(person=p, actor=r.user, request=r, **d),
    "Office recorded.",
    fresh=True,
)
person_add_role = _person_action(
    forms.RoleForm,
    lambda r, p, d: services.grant_role(person=p, actor=r.user, request=r, **d),
    "Role granted.",
    fresh=True,
)


def _end_action(model, form_class, do, success):
    @login_required
    @require_POST
    def view(request, pk):
        policy.require(request.user, "person.manage")
        record = _scoped(model, request, pk)
        back = reverse("person_detail", args=[record.person_id])
        form = form_class(request.POST)
        if not form.is_valid():
            return _invalid(request, form, back)
        try:
            do(request, record, form.cleaned_data)
        except CommunityError as exc:
            return _failed(request, exc, back)
        return _done(request, success, back)

    return view


seat_end = _end_action(
    BoardSeat,
    forms.EndSeatForm,
    lambda r, s, d: services.end_board_seat(s, actor=r.user, request=r, **d),
    "Board seat ended.",
)
office_end = _end_action(
    OfficeHolding,
    forms.EndDateForm,
    lambda r, o, d: services.end_office(o, end_date=d["end_date"], actor=r.user, request=r),
    "Office ended.",
)
role_end = _end_action(
    RoleAssignment,
    forms.EndDateForm,
    lambda r, a, d: services.end_role(a, end_date=d["end_date"], actor=r.user, request=r),
    "Role ended.",
)


# --- Sysadmin nominations -----------------------------------------------------------


@login_required
@require_POST
def sysadmin_nominate(request, pk):
    policy.require(request.user, "role.sysadmin.nominate")
    person = _scoped(Person, request, pk)
    back = reverse("person_detail", args=[person.pk])
    if not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, back)
    try:
        services.nominate_sysadmin(person=person, actor=request.user, request=request)
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, "Nominated. A different board member must approve it.", back)


@login_required
@require_POST
def nomination_decide(request, pk, decision):
    pk = int(pk)
    policy.require(request.user, "role.sysadmin.approve")
    nomination = _scoped(SysadminNomination, request, pk)
    back = reverse("decisions") + "?kind=second"
    if decision == "approve" and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, back)
    try:
        if decision == "approve":
            services.approve_sysadmin(nomination, actor=request.user, request=request)
            message = "Approved. The sysadmin role is now active."
        else:
            services.decline_sysadmin(nomination, actor=request.user, request=request)
            message = "Nomination closed."
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, message, back)


@login_required
def approvals(request):
    """Second approvals moved into Decisions waiting for you (D134): old
    bookmarks and links open it filtered to board seats, sysadmin
    nominations and sign-in resets."""
    policy.require(request.user, "role.sysadmin.approve")
    return redirect(reverse("decisions") + "?kind=second")


# --- Community definition ------------------------------------------------------------


# The summary bar's filters on Community settings (owner 2026-12-02): each
# keeps only the rules it names; "" shows every rule.
RULE_FILTERS = {
    "attention": "need a value or citation",
    "pa_law": "use PA law fallback",
    "preset": "differ from the security level's preset",
    "waiting": "with a change waiting",
}


def _inbox_on(request) -> bool:
    from core import features

    return features.enabled("inbox", request) and policy.can(request.user, "inbox.view")


def _inbox_settings(request):
    """The Association inbox section (0.70.0): while the feature is on."""
    from comms import inbox_ui
    from core import features

    if not features.enabled("inbox", request) or not policy.can(request.user, "inbox.view"):
        return None
    return inbox_ui.settings_context(request.user)


@login_required
def community_settings(request):
    policy.require(request.user, "lot.view_all")
    from community import pa_law
    from community.models import CommonArea, CommunityProfile, GoverningRule
    from community.rule_input import citation_example, example_value
    from community.rules import (
        REGISTRY,
        choice_values,
        default_of,
        group_title,
        preset_note,
        rule_origin,
        rules_needing_attention,
        unit_suffix,
        value_display,
    )
    from community.terms import charge_term, term_text
    from core import security_level

    rows = {r.key: r for r in GoverningRule.objects.all()}
    needing = {s.key for s in setup.open_rules()}
    # Missing too, but of a feature that is off: not counted, and said as it is.
    unused = {s.key for s in rules_needing_attention()} - needing
    waiting = _waiting_changes(request)
    term = charge_term()
    level = security_level.label()
    show = request.GET.get("show", "")
    if show not in RULE_FILTERS:
        show = ""
    groups: dict[str, list] = {}
    group_notes: dict[str, str] = {}
    counts = dict.fromkeys(RULE_FILTERS, 0)
    total = 0
    for spec in REGISTRY.values():
        row = rows.get(spec.key)
        guide = pa_law.guide(spec.key)
        origin = rule_origin(spec.key)
        raw = row.value if row and row.value != "" else (default_of(spec) or "")
        effective = raw or (guide.fallback if guide and origin == "pa_law" else "")
        # As people read it everywhere: "$75.00", "51%", "3%" (value_display).
        shown = value_display(spec, effective)
        # The "Dues" group is headed with the board's word (D42).
        title = group_title(spec.group, term)
        if spec.group in pa_law.GROUP_NOTES:
            group_notes[title] = pa_law.GROUP_NOTES[spec.group]
        note = preset_note(spec.key, row.value if row else None)
        tags = {
            "attention": spec.key in needing,
            "pa_law": origin == "pa_law",
            "preset": bool(note),
            "waiting": spec.key in waiting,
        }
        total += 1
        for name, on in tags.items():
            counts[name] += on
        if show and not tags[show]:
            continue
        # Where the value comes from, in one tag (owner 2026-12-02).
        if tags["attention"]:
            source, tone = "Needs attention", "warning"
        elif spec.key in unused:
            source, tone = "Its feature is off", "neutral"
        elif origin == "pa_law":
            source, tone = "PA law fallback", "info"
        elif origin == "recorded":
            source, tone = "Recorded", "success"
        elif security_level.preset(spec.key) is not None:
            source, tone = f"Preset for {level}", "neutral"
        else:
            source, tone = "Default", "neutral"
        label = term_text(spec.label, term)
        groups.setdefault(title, []).append(
            {
                "spec": spec,
                "label": label,
                "help": term_text(spec.help, term),
                "row": row,
                # Money is typed in dollars, like every other money field.
                "raw": _typed(spec, raw),
                "shown": shown,
                "suffix": unit_suffix(spec),
                "fallback_shown": value_display(spec, guide.fallback) if guide else "",
                "example": example_value(spec),
                "citation_example": citation_example(spec),
                "guide": guide,
                "origin": origin,
                "source": source,
                "tone": tone,
                # The citation the value in force carries, if any.
                "cited": (
                    guide.fallback_citation
                    if origin == "pa_law" and guide
                    else (row.citation if row else "")
                ),
                "needs_attention": tags["attention"],
                "unit": MONEY_UNITS.get(spec.key, ""),
                "preset_note": note,
                "waiting": waiting.get(spec.key),
                # Searched as typed (label and key), lower case.
                "search": f"{label} {spec.key}".lower(),
                # D149: the amount in effect and the changes scheduled.
                "dues": _dues_panel() if spec.key == "dues.monthly_cents" else None,
                # D124: choice rules show a list or tick boxes.
                "choices": [
                    {"key": k, "label": text, "on": k in chosen}
                    for chosen in [set(choice_values(spec, effective))]
                    for k, text in spec.choices
                ],
            }
        )
    # Rules that need attention come first: their groups first, and first
    # within each group (UX review).
    for rules in groups.values():
        rules.sort(key=lambda r: not r["needs_attention"])
    groups = dict(
        sorted(groups.items(), key=lambda item: not any(r["needs_attention"] for r in item[1]))
    )
    attention = [r for rules in groups.values() for r in rules if r["needs_attention"]]
    # Each group is a closed panel unless it holds a setting needing attention (WT-030).
    group_attention = {
        title: sum(1 for r in rules if r["needs_attention"]) for title, rules in groups.items()
    }
    profile = CommunityProfile.get()
    return render(
        request,
        "community/settings.html",
        {
            "inbox": _inbox_settings(request),
            "groups": groups,
            "attention": attention,
            "group_attention": group_attention,
            # Only the first section needing attention starts open; the rest
            # show their count on the closed summary (WT-027). A filter opens
            # every section it leaves.
            "first_attention": next((g for g, n in group_attention.items() if n), None),
            "show": show,
            "show_words": RULE_FILTERS.get(show, ""),
            "counts": counts,
            "total": total,
            "group_notes": group_notes,
            "pa_disclaimer": pa_law.DISCLAIMER,
            "profile_form": forms.ProfileForm(
                initial={
                    "legal_name": profile.legal_name,
                    "fiscal_year_start_month": profile.fiscal_year_start_month,
                    "welcome_message": profile.welcome_message,
                    "arc_form_return_to": profile.arc_form_return_to,
                    "arc_form_conditions": profile.arc_form_conditions,
                    "signin_help_contact": profile.signin_help_contact,
                    "time_zone": site_time.name(),
                    "short_name": profile.short_name,
                    "home_town_line": profile.home_town_line,
                }
            ),
            "areas": CommonArea.objects.all(),
            # Areas are edited with their booking rules (streamlining).
            "booking_rules_on": _booking_rules_on(request),
            "area_form": forms.CommonAreaForm(),
            "can_edit": policy.can(request.user, "community.manage_rules"),
            "can_decide_waiting": policy.can(request.user, "delayed.cancel"),
            "security_level": level,
        },
    )


def _waiting_changes(request) -> dict:
    """Loosenings of a control waiting for a second board member or the
    notice (0.60, core.rule_guard), and a longer confirm window waiting
    (D111), by rule key: shown on the rule's row with Agree and Cancel."""
    from community.rules import REGISTRY, value_display
    from core import delayed, rule_guard, security_level

    found = {}
    for action in delayed.open_actions(rule_guard.KIND) + delayed.open_actions(
        security_level.WINDOW_KIND
    ):
        key = action.payload.get("key") or (
            rule_guard.WINDOW_KEY if action.kind == security_level.WINDOW_KIND else ""
        )
        spec = REGISTRY.get(key)
        if spec is None or key in found:
            continue
        st = delayed.state(action)
        value = str(action.payload.get("value") or "")
        found[key] = {
            "state": st,
            "shown": value_display(spec, value) if value else "the default",
            "can_agree": st.state == delayed.WAITING_AGREEMENT
            and delayed.could_agree(action, request.user),
        }
    # Approval amounts are approval rules (D181): a waiting loosening of one
    # shows on its governing rule's row too.
    from core import approval_rules

    for action in approval_rules.pending():
        for change in action.payload.get("changes", []):
            if change.get("setting") != approval_rules.THRESHOLD:
                continue
            entry = approval_rules.REGISTRY.get(change.get("key"))
            key = entry.threshold_rule if entry else ""
            spec = REGISTRY.get(key)
            if spec is None or key in found:
                continue
            value = approval_rules.decode(change.get("value"))
            st = delayed.state(action)
            found[key] = {
                "state": st,
                "shown": value_display(spec, str(value))
                if value not in (None, "")
                else "the default",
                "can_agree": st.state == delayed.WAITING_AGREEMENT
                and delayed.could_agree(action, request.user),
            }
    return found


def _booking_rules_on(request) -> bool:
    from core import features

    return features.enabled("reservations", request) and policy.can(
        request.user, "reservation.configure"
    )


def _typed(spec, raw: str) -> str:
    """The stored value as people type it: dollars for money, a percent for
    basis points (WT-007)."""
    from community.rules import BASIS_POINTS, bp_display

    if spec.kind == "cents" and raw.lstrip("-").isdigit():
        return _dollars(raw)
    if spec.kind == BASIS_POINTS and raw.isdigit():
        return bp_display(raw)
    return raw


def _dollars(cents_text: str) -> str:
    cents = int(cents_text)
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100:,}.{abs(cents) % 100:02d}"


@login_required
@require_POST
def community_rule_save(request):
    policy.require(request.user, "community.manage_rules")
    # "key" names the rule, never a secret: kept while the person confirms
    # it's them for a loosening that needs it (core.fresh_resume).
    request.fresh_safe_fields = {"key"}
    from community.rule_input import to_stored
    from community.rules import REGISTRY

    data = request.POST.copy()
    spec = REGISTRY.get(data.get("key", ""))
    if spec is not None and spec.choices and spec.multiple:
        # Tick boxes (D124): nothing ticked is "none".
        data["value"] = ",".join(request.POST.getlist("value")) or "none"
    if spec is not None:
        # Shared with the community setup wizard (D51).
        try:
            data["value"] = to_stored(spec, data.get("value", ""))
        except ValueError as exc:
            return _failed(request, CommunityError(str(exc)), reverse("community_settings"))
    form = forms.RuleForm(data)
    back = reverse("community_settings")
    if not form.is_valid():
        return _invalid(request, form, back)
    if form.cleaned_data.get("key") in services.FRESH_CHECK_RULES and not fresh_mfa.is_fresh(
        request
    ):
        # D184 follow-up: a privacy setting; the POST is kept and finished
        # after the check (core.fresh_resume).
        return fresh_mfa.ask(request, back)
    starts = None
    if form.cleaned_data.get("key") == "dues.monthly_cents":
        # D149: the new amount starts next month unless the board picks this
        # month (or none is in effect yet).
        starts = _dues_starts(request.POST.get("starts", ""))
    big = _big_dues_change(form.cleaned_data)
    if big and request.POST.get("confirm") != "yes":
        # Dues changing by more than a quarter is asked about first (UX review).
        return render(
            request,
            "community/settings_confirm.html",
            {
                "change": big,
                "post": form.cleaned_data,
                "typed": request.POST.get("value", ""),
                "starts": starts,
                "starts_value": request.POST.get("starts", ""),
            },
        )
    try:
        result = services.set_rule(
            actor=request.user,
            request=request,
            effective_month=starts,
            **form.cleaned_data,
        )
    except CommunityError as exc:
        return _failed(request, exc, back)
    if not isinstance(result, GoverningRule):
        # A loosened control or a longer confirm window waits (core.rule_guard).
        from core import rule_guard

        messages.info(request, rule_guard.proposal_words(result))
        return redirect(back + f"#rule-{spec.key}" if spec else back)
    saved = "Rule saved."
    if spec is not None and spec.kind == "cents" and form.cleaned_data["value"]:
        unit = f" {MONEY_UNITS[spec.key]}" if spec.key in MONEY_UNITS else ""
        saved = f"Saved: {spec.shown_label} = {_money(form.cleaned_data['value'])}{unit}."
        if starts is not None:
            saved = saved[:-1] + f", from {starts:%B %Y}."
    if note := getattr(result, "auto_post_note", ""):
        saved += " " + note
    return _done(request, saved, back + f"#rule-{spec.key}" if spec else back)


# Shown after a dollar amount ("= $75.00 per month").
MONEY_UNITS = {"dues.monthly_cents": "per month"}
# Ask before dues change by more than this share of the current amount.
DUES_CONFIRM_RATIO = 0.25


def _dues_starts(choice: str):
    """The month a typed monthly {term} starts (D149): "this" or "next";
    blank is the default (next month, or this month when none is in effect)."""
    from ledger.services import dues_default_effective

    today = timezone.localdate().replace(day=1)
    if choice == "this":
        return today
    if choice == "next":
        return (today + datetime.timedelta(days=32)).replace(day=1)
    return dues_default_effective()


def _dues_panel() -> dict:
    """Community settings, monthly {term} row (D149): the amount in effect
    and the changes scheduled, each with Cancel."""
    from ledger.dues import held, in_setup, scheduled
    from ledger.services import dues_current_with_citation, dues_default_effective

    amount, citation = dues_current_with_citation()
    today = timezone.localdate().replace(day=1)
    return {
        "current": amount,
        "citation": citation,
        "scheduled": [r for r in scheduled() if r["applies"]],
        "this_month": today,
        "next_month": (today + datetime.timedelta(days=32)).replace(day=1),
        "default_next": dues_default_effective() > today,
        "held": held(),
        "restate": dues_restate_url(),
        "setup": in_setup(),
    }


@login_required
@require_POST
def dues_schedule_cancel(request, pk):
    """Cancel a held monthly {term} change before it starts (owner
    2026-12-15): one board member with the rule-change permission, with a
    reason. Any other change is made by restating the budget."""
    from ledger.dues import DuesError, cancel
    from ledger.models import AssessmentRate

    policy.require(request.user, "community.manage_rules")
    rate = get_object_or_404(AssessmentRate, pk=pk)
    back = _dues_back(request)
    try:
        cancel(
            rate,
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except DuesError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    messages.success(
        request, f"Canceled: {_money(str(rate.amount_cents))} from {rate.effective_month:%B %Y}."
    )
    return redirect(back)


def _dues_back(request) -> str:
    """Community settings' monthly amount row, or the budget page's Monthly
    assessment card when the form came from there (a budget's own address
    only, never a typed one)."""
    back = reverse("community_settings") + "#rule-dues.monthly_cents"
    budget_pk = request.POST.get("budget", "")
    if budget_pk.isdigit():
        from ledger.models import Budget

        if Budget.objects.filter(pk=int(budget_pk)).exists():
            back = reverse("budget_detail", args=[int(budget_pk)]) + "#monthly-assessment"
    return back


def dues_restate_url() -> dict:
    """Where the monthly {term} changes (owner 2026-12-15): Restate budget on
    this fiscal year's adopted budget, else the Budgets list (adopt next
    year's budget)."""
    from ledger.models import Budget
    from ledger.services import fiscal_months

    today = timezone.localdate()
    for budget in Budget.objects.filter(
        status="adopted", fiscal_year__in=(today.year - 1, today.year)
    ).order_by("fiscal_year", "-id"):
        if (today.year, today.month) in fiscal_months(budget.fiscal_year):
            return {
                "url": reverse("budget_detail", args=[budget.pk]) + "#restate",
                "label": f"Restate the FY{budget.fiscal_year} budget",
            }
    return {"url": reverse("budgets"), "label": "Budgets"}


def _money(cents_text: str) -> str:
    from core.money import format_cents

    return format_cents(int(cents_text))


def _big_dues_change(cleaned: dict) -> dict | None:
    """Old and new dues when the change is more than DUES_CONFIRM_RATIO."""

    if cleaned.get("key") != "dues.monthly_cents" or not (cleaned.get("value") or "").strip():
        return None
    try:
        new = int(cleaned["value"])
    except ValueError:
        return None
    from ledger.services import dues_current_amount

    old = int(dues_current_amount() or 0)  # the amount in effect today (D149)
    if old <= 0 or abs(new - old) <= old * DUES_CONFIRM_RATIO:
        return None
    return {
        "old": old,
        "new": new,
        "percent": round(abs(new - old) * 100 / old),
        "up": new > old,
    }


@login_required
@require_POST
def community_profile_save(request):
    policy.require(request.user, "community.manage_rules")
    form = forms.ProfileForm(request.POST)
    back = reverse("community_settings")
    if not form.is_valid():
        return _invalid(request, form, back)
    before = site_time.name()
    try:
        services.update_profile(actor=request.user, request=request, **form.cleaned_data)
    except CommunityError as exc:
        return _failed(request, exc, back)
    notice = site_time.change_notice(before, site_time.name())
    if notice:
        messages.warning(request, notice)
    return _done(request, "Community profile saved.", back)


@login_required
@require_POST
def common_area_save(request):
    policy.require(request.user, "community.manage_rules")
    form = forms.CommonAreaForm(request.POST)
    back = reverse("community_settings")
    if request.POST.get("back") == "booking_rules" and _booking_rules_on(request):
        back = reverse("reservation_settings")
    if not form.is_valid():
        return _invalid(request, form, back)
    try:
        services.save_common_area(actor=request.user, request=request, **form.cleaned_data)
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, "Common area saved.", back)


@login_required
def roster(request):
    """The old Roster page: now the roster view of Homes and owners."""
    policy.require(request.user, "roster.view")
    query = request.GET.copy()
    query["view"] = "roster"
    return redirect(reverse("lot_list") + "?" + query.urlencode())


def _roster(request):
    """Roster view: every account with its people, contact details and balance."""
    from core.lists import csv_response, wants_csv
    from core.money import format_cents

    policy.require(request.user, "roster.view")
    include_dormant = request.GET.get("previous") == "1"
    rows = services.roster_rows(actor=request.user, include_dormant=include_dormant)
    if wants_csv(request):
        return csv_response(
            request,
            "roster",
            [
                "Address",
                "Account",
                "Status",
                "Owners",
                "Other people",
                "Emails",
                "Phones",
                "Balance",
                "Lot number",
            ],
            (
                [
                    r["lot"].label,
                    r["account"].number,
                    r["account"].status_label,
                    "; ".join(p.display_name for p in r["owners"]),
                    "; ".join(
                        f"{c.person.display_name} ({c.get_kind_display()})" for c in r["contacts"]
                    ),
                    "; ".join(r["emails"]),
                    "; ".join(r["phones"]),
                    "" if r["balance_cents"] is None else format_cents(r["balance_cents"]),
                    r["lot"].number,
                ]
                for r in rows
            ),
            audit_kind="roster",
        )
    return render(
        request,
        "community/lot_list.html",
        {
            "roster": rows,
            "include_dormant": include_dormant,
            "roster_view": True,
            "can_roster": True,
            "can_signups": policy.can(request.user, "invite.send"),
        },
    )


@login_required
@require_POST
def seat_nomination_decide(request, pk, decision):
    from community.models import BoardSeatNomination

    policy.require(request.user, "seat.manage")
    nomination = get_object_or_404(BoardSeatNomination.objects.for_user(request.user), pk=pk)
    back = reverse("decisions") + "?kind=second"
    if decision == "approve" and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, back)
    try:
        services.decide_seat_nomination(
            nomination, approve=decision == "approve", actor=request.user, request=request
        )
    except CommunityError as exc:
        return _failed(request, exc, back)
    return _done(request, "Board seat recorded." if decision == "approve" else "Declined.", back)
