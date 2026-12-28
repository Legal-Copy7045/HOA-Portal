"""Vendors, work orders and invoices (board, manager; auditor read-only)."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import CommonArea
from core import approval_rules, conflicts, features, phones, policy
from core.money import MoneyField, format_cents
from core.workflow import WorkflowError
from documents import add_document, add_places, attachments
from documents.services import DocumentError
from governance import record_sources
from ledger.bankfeeds import settle
from operations import (
    authorize,
    bill_views,
    bills,
    expense_lines,
    routine_bills,
    services,
    spending,
    use_charges,
    vendor_chase,
    vendor_crypto,
)
from operations import vendor_onboarding as vo
from operations.models import (
    Contract,
    ExpenseCategory,
    Invoice,
    OwnerRequest,
    PaymentMethod,
    Priority,
    Schedule,
    Vendor,
    WorkOrder,
)
from operations.onboarding_models import (
    OPEN_ROUND_STATES,
    VENDOR_EDITABLE_STATES,
    ProfileStatus,
    RoundStatus,
    VendorProfile,
    VendorType,
)


def _date(**kw):
    return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **kw)


class VendorForm(forms.Form):
    name = forms.CharField(max_length=200)
    contact_name = forms.CharField(max_length=120, required=False)
    email = forms.EmailField(required=False)
    phone = phones.form_field("Phone")
    services = forms.CharField(max_length=200, required=False)
    insurance_expires_on = _date(required=False)
    w9_on_file = forms.BooleanField(required=False)


def _address_field():
    return forms.CharField(
        label="Mailing address (for checks)",
        max_length=500,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class DirectVendorForm(VendorForm):
    """A vendor approved without the onboarding form: nothing else can add or
    correct the address its checks go to (D-VENDOR-NO-FORM)."""

    address = _address_field()


class AddVendorForm(VendorForm):
    """Add vendor (item 4): by default also sends the onboarding form (D79)."""

    send_onboarding_form = forms.BooleanField(
        label="Send the onboarding form",
        required=False,
        initial=True,
        help_text=(
            "Emails the vendor a link to the vendor information form (type of work, W-9, "
            "insurance certificate). Needs the vendor's email address above. Sent or not, "
            "the vendor stays inactive until the board approves it."
        ),
    )
    vendor_type = forms.ChoiceField(
        label="Work type",
        required=False,
        choices=[("", "Choose..."), *VendorType.choices],
        help_text="Decides which documents the form asks for. Needed to send the form.",
    )
    address = _address_field()

    def __init__(self, *args, offer_onboarding: bool = True, key_ready: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.key_ready = key_ready
        if offer_onboarding and (easy := vo.no_form_types()):
            self.fields["vendor_type"].help_text += (
                " No form is sent, and no insurance or W-9 is needed, for: "
                + "; ".join(label for _value, label in easy)
                + ". The board approves these directly."
            )
        if not offer_onboarding:
            del self.fields["send_onboarding_form"]
            del self.fields["vendor_type"]
        elif not key_ready:
            self.fields["send_onboarding_form"].initial = False
            self.fields["send_onboarding_form"].help_text = (
                "The server's vendor document key is not set up, so the form can't be sent "
                "yet. A sysadmin makes it on Keys and connections; then send the "
                "form from the vendor's page."
            )

    def clean(self):
        data = super().clean()
        if vo.needs_no_documents(data.get("vendor_type") or ""):
            data["send_onboarding_form"] = False  # nothing to ask for: to the board directly
        if data.get("send_onboarding_form"):
            if not data.get("email"):
                self.add_error("email", "Add the vendor's email so the form can be sent.")
            if not data.get("vendor_type"):
                self.add_error("vendor_type", "Choose the type of work to send the form.")
            if not self.key_ready:
                self.add_error(None, vendor_crypto.MISSING_TEXT)
        return data


class WorkOrderForm(forms.Form):
    title = forms.CharField(max_length=200)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    common_area = forms.ModelChoiceField(
        queryset=CommonArea.objects.filter(active=True), required=False
    )
    vendor = forms.ModelChoiceField(queryset=Vendor.objects.filter(active=True), required=False)
    priority = forms.ChoiceField(choices=Priority.choices, initial=Priority.NORMAL)
    due_on = _date(required=False)


class InvoiceForm(forms.Form):
    vendor = forms.ModelChoiceField(queryset=Vendor.objects.filter(active=True))
    number = forms.CharField(max_length=60, label="Invoice number")
    invoice_date = _date(initial=timezone.localdate)
    due_date = _date(required=False)
    amount_cents = MoneyField(label="Amount ($)")
    category = forms.ModelChoiceField(queryset=ExpenseCategory.objects.filter(active=True))
    work_order = forms.ModelChoiceField(
        queryset=WorkOrder.objects.exclude(state__in=["cancelled"]), required=False
    )
    contract = forms.ModelChoiceField(
        queryset=Contract.objects.filter(state="active"),
        required=False,
        help_text="Within the contract's cap, the first for its period and with no warning "
        "confirmed on its bill: pre-approved.",
    )
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    fund = forms.ChoiceField(
        choices=[("operating", "Operating fund"), ("reserve", "Reserve fund")],
        initial="operating",
        help_text="The fund this cost belongs to in the books.",
    )
    covers_from = forms.CharField(
        required=False,
        label="Covers a period from (month)",
        widget=forms.TextInput(attrs={"type": "month"}),
        help_text="Only for a cost paid ahead for a period, such as a year of insurance.",
    )
    covers_months = forms.IntegerField(
        required=False, min_value=1, max_value=60, label="Number of months covered"
    )

    def clean_covers_from(self):
        return _month(self.cleaned_data.get("covers_from"))


def _month(value):
    """A "YYYY-MM" month input as its first day, or None."""
    import datetime

    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(f"{value[:7]}-01")
    except ValueError as exc:
        raise forms.ValidationError("Choose a month.") from exc


class BooksDetailsForm(forms.Form):
    """D138: the fund and period of a cost, before approval."""

    fund = InvoiceForm.base_fields["fund"]
    covers_from = InvoiceForm.base_fields["covers_from"]
    covers_months = InvoiceForm.base_fields["covers_months"]

    def clean_covers_from(self):
        return _month(self.cleaned_data.get("covers_from"))


class ContractForm(forms.Form):
    vendor = forms.ModelChoiceField(queryset=Vendor.objects.filter(active=True))
    title = forms.CharField(max_length=200, help_text="e.g. 'Lawn mowing, April-October'")
    category = forms.ModelChoiceField(queryset=ExpenseCategory.objects.filter(active=True))
    schedule = forms.ChoiceField(choices=Schedule.choices, label="Invoiced")
    amount_cap_cents = MoneyField(label="Most per invoice ($)")
    total_cap_cents = MoneyField(
        label="Contract total, not to exceed ($)",
        required=False,
        help_text=(
            "The most the contract may cost over its whole term. Spend is tracked against "
            "it, with warnings at 80% and 100%; an invoice past it is not pre-approved."
        ),
    )
    starts_on = _date()
    ends_on = _date(required=False)
    citation = forms.CharField(
        max_length=200, label="Approved by", help_text="Board resolution or minutes, e.g. 2027-08"
    )


class EstimateForm(forms.Form):
    amount_cents = MoneyField(label="Quoted amount ($)")
    quote = forms.FileField(label="The vendor's quote (PDF or photo)")
    note = forms.CharField(
        max_length=500,
        required=False,
        label="Quote number or reference (printed on the work order)",
    )
    # The vendor the page showed: the quote is never put on another's name.
    vendor_id = forms.IntegerField(required=False, widget=forms.HiddenInput)


class PaymentForm(forms.Form):
    paid_on = _date(initial=timezone.localdate)
    method = forms.ChoiceField(  # none picked: one press never marks a bill paid (#696)
        choices=[("", "Choose how it was paid")]
        + [
            c
            for c in PaymentMethod.choices
            if c[0] not in (PaymentMethod.CREDIT, PaymentMethod.LESS)
        ]
    )
    amount_cents = MoneyField(label="Amount ($)")
    reference = forms.CharField(
        max_length=40,
        required=False,
        help_text="Check number or short reference. Never account numbers.",
    )


def _view_finance(request):
    if not (policy.can(request.user, "finance.view") or policy.can(request.user, "vendor.manage")):
        policy.require(request.user, "finance.view")


# --- Vendors -----------------------------------------------------------------------------


def _offers_onboarding(request) -> bool:
    from core import features

    return features.enabled("vendor_onboarding", request) and policy.can(
        request.user, "vendor.onboarding_invite"
    )


@login_required
def vendors(request):
    from core import features

    _view_finance(request)
    # D-ADD-DOC: a vendor the added document names, before its own form.
    added = add_places.naming_vendor(request)
    form = AddVendorForm(
        request.POST or None,
        offer_onboarding=_offers_onboarding(request),
        key_ready=vendor_crypto.configured(),
    )
    if request.method == "POST" and form.is_valid():
        data = dict(form.cleaned_data)
        send = data.pop("send_onboarding_form", False)
        vendor_type = data.pop("vendor_type", "")
        try:
            vo.check_vendor_words(data)
            if send:
                vendor = vo.add_vendor_and_invite(
                    fields=data, vendor_type=vendor_type, actor=request.user, request=request
                )
                messages.success(
                    request,
                    f"Vendor added and the onboarding form is on its way to {vendor.email}.",
                )
            elif vo.needs_no_documents(vendor_type) and _offers_onboarding(request):
                vendor = vo.add_vendor_without_form(
                    fields=data, vendor_type=vendor_type, actor=request.user, request=request
                )
                messages.success(
                    request, "Vendor added. It needs no documents, only the board's approval."
                )
                if added is None:
                    review = vendor.onboarding_rounds.get()
                    return redirect("vendor_onboarding_review", pk=review.pk)
            elif features.enabled(vo.FEATURE, request):
                vendor = vo.add_vendor_unapproved(
                    fields=data, vendor_type=vendor_type, actor=request.user, request=request
                )
                messages.success(
                    request,
                    "Vendor added. It can't be paid until the board approves it: send it the "
                    "form, or continue without it if no documents are needed.",
                )
            else:
                vendor = services.save_vendor(actor=request.user, request=request, **data)
            if added is not None:
                if vendor.active:
                    messages.success(request, "Vendor added. Now finish the document.")
                else:
                    until = add_document.expires_at(added)
                    messages.warning(
                        request,
                        "Vendor added, but forms can't choose it until the vendor is approved. The "
                        f"document waits here until {until:%B} {until.day}; after that, add it "
                        "again.",
                    )
                return redirect("added_document", pk=added.pk)
            return redirect("vendor_detail", pk=vendor.pk)
        except (vo.OnboardingError, services.OperationsError) as exc:
            form.add_error(None, str(exc))
    # Invalid: the page is shown again with what was typed and the errors.
    if added is not None and not form.is_bound:
        add_places.fill(form, added, "vendor")
    soon = timezone.localdate() + timezone.timedelta(days=30)
    rows = list(Vendor.objects.all())
    spared = vo.not_needed(VendorProfile.objects.all())
    for v in rows:
        v.not_needed = spared.get(v.pk, ())
    return render(
        request,
        "operations/vendors.html",
        {
            "vendors": rows,
            "form": form,
            "added": added,
            "soon": soon,
            "today": timezone.localdate(),
            "can_manage": policy.can(request.user, "vendor.manage"),
            "chase": vendor_chase.panel() if _offers_onboarding(request) else {},
        },
    )


def _onboarding_card(request, vendor) -> dict:
    """The vendor page's onboarding status with resend, expire and "send the
    form" (item 4); only for those who may review onboarding while the
    feature is on. While it is off, whoever may see it reads why an unapproved
    vendor can't be paid (0.172.2 review SIR-505)."""
    from core import features

    if not policy.can(request.user, "vendor.onboarding_review"):
        return {"onboarding": None}
    profile = vo.profile_of(vendor)
    if not features.enabled("vendor_onboarding", request):
        stranded = profile is not None and profile.approved_at is None and not vendor.active
        # Declined and invited again before 0.173: its form is out, so it waits too.
        waits = stranded and (
            profile.status != ProfileStatus.DECLINED
            or vendor.onboarding_rounds.filter(status__in=OPEN_ROUND_STATES).exists()
        )
        return {
            "onboarding": None,
            "onboarding_off": waits,
            "may_switch_on": policy.can(request.user, "features.manage"),
        }
    open_round = vendor.onboarding_rounds.filter(status__in=OPEN_ROUND_STATES).first()
    return {
        "onboarding": {
            "status": vo.status_text(vendor),
            "round": open_round,
            "link": None
            if open_round
            and open_round.status == RoundStatus.SUBMITTED
            and vo.without_form(vo.latest_submission(open_round))
            else vo.link_state(open_round),
            "can_invite": policy.can(request.user, "vendor.onboarding_invite"),
            "key_ready": vendor_crypto.configured(),
            "may_drop": vo.not_sent_yet(vendor),
            "may_send": open_round is None and not (profile and profile.approved_at),
            "vendor_types": VendorType.choices,
            "current_type": profile.vendor_type if profile else "",
            "no_form_type": profile.vendor_type
            if profile and vo.needs_no_documents(profile.vendor_type)
            else VendorType.ONLINE,
            "no_form_types": vo.no_form_types()
            if not (profile and profile.approved_at)
            and (open_round is None or open_round.status in VENDOR_EDITABLE_STATES)
            else [],
            # Not before approval: its page takes a W-9 only from then on.
            "needs_w9": (profile is None or profile.approved_at is not None)
            and vo.needs_w9(vendor),
        }
    }


@login_required
def vendor_detail(request, pk):
    _view_finance(request)
    vendor = get_object_or_404(Vendor, pk=pk)
    form_class = DirectVendorForm if vo.approved_without_form(vendor) else VendorForm
    typed = request.POST.copy() if request.method == "POST" else None
    if typed is not None and "address" not in typed:  # page opened before the approval
        typed["address"] = vendor.address
    form = form_class(
        typed or None, initial={f: getattr(vendor, f) for f in form_class.base_fields}
    )
    if request.method == "POST" and form.is_valid():
        data = dict(form.cleaned_data)
        try:
            if "address" in data and data["address"] != vendor.address:
                vo.check_address_change(
                    vendor, data["address"], actor=request.user, request=request
                )
            vo.check_vendor_words(data, vendor)
            services.save_vendor(vendor=vendor, actor=request.user, request=request, **data)
        except (vo.OnboardingError, services.OperationsError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Vendor saved.")
            return redirect("vendor_detail", pk=vendor.pk)
    return render(
        request,
        "operations/vendor_detail.html",
        {
            "vendor": vendor,
            "form": form,
            "invoices": vendor.invoices.all()[:100],
            "can_manage": policy.can(request.user, "vendor.manage"),
            **_onboarding_card(request, vendor),
        },
    )


# --- Work orders --------------------------------------------------------------------------


@login_required
def work_orders(request):
    _view_finance(request)
    added = add_document.from_request(request, "quote")
    form = WorkOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        wo = services.create_work_order(actor=request.user, request=request, **form.cleaned_data)
        if added is not None:  # next, the quote itself as its estimate
            messages.success(request, "Work order made. Now check the quote's amount.")
            return redirect(
                add_places.with_added(reverse("work_order_detail", args=[wo.pk]), added)
                + "#estimate"
            )
        return redirect("work_order_detail", pk=wo.pk)
    if added is not None and not form.is_bound:
        add_places.fill(form, added, "work_order")
    from core.lists import csv_response, filter_list, paginate, wants_csv

    rows, tools = filter_list(
        request,
        WorkOrder.objects.select_related("vendor", "common_area"),
        date_field="created_at",
        open_states=("open", "assigned", "in_progress"),
        default_show="open",
    )
    if wants_csv(request):
        return csv_response(
            request,
            "work-orders",
            ["Number", "Title", "Common area", "Vendor", "Priority", "Status", "Due", "Created"],
            (
                [
                    f"WO-{w.pk}",
                    w.title,
                    w.common_area or "",
                    w.vendor or "",
                    w.get_priority_display(),
                    w.state,
                    w.due_on or "",
                    timezone.localdate(w.created_at),
                ]
                for w in rows
            ),
            audit_kind="work_orders",
        )
    page = paginate(request, rows)
    return render(
        request,
        "operations/work_orders.html",
        {
            "rows": page.object_list,
            "page": page,
            "tools": tools,
            "can_export": True,
            "form": form,
            "added": added,
            "vendor_note": add_places.vendor_note(added) if added is not None else None,
            "can_manage": policy.can(request.user, "workorder.manage"),
        },
    )


@login_required
def work_order_detail(request, pk):
    _view_finance(request)
    wo = get_object_or_404(WorkOrder, pk=pk)
    if request.method == "POST":
        vendor = get_object_or_404(Vendor, pk=request.POST.get("vendor"))
        page = reverse("work_order_detail", args=[wo.pk])
        # D-ADD-DOC: a quote opened with the page is still there afterwards.
        added = add_document.for_user(request.POST.get("added") or "", request.user)
        if added is not None and added.place == "quote":
            page += f"?added={added.pk}"
        try:
            services.set_work_order_vendor(wo, vendor, actor=request.user, request=request)
        except services.OperationsError as exc:
            messages.error(request, str(exc))
            return redirect(page)
        # "Assign and send to vendor" (owner 2026-11-30): the send's own form
        # opens next, ready to send.
        if request.POST.get("then") == "send":
            return redirect(page + "#send")
        return redirect(page + ("#estimate" if added is not None else ""))
    from operations import work_order_send as wos

    sends = wos.history(wo)
    send_plan = wos.send_plan(wo) if wo.vendor_id else None
    return render(
        request,
        "operations/work_order_detail.html",
        {
            "sends": sends,
            "send_plan": send_plan,
            "send_checks": wos.send_checks(wo, send_plan) if send_plan else [],
            "send_label": wos.button_label(send_plan, again=bool(sends)) if send_plan else "",
            "may_save_email": wos.may_save_email(request.user, wo.vendor),
            "own_matter": any(conflicts.own_matter(request.user, r) for r in wos._requests(wo)),
            "obj": wo,
            "actions": services.WORK_ORDER.available(wo, request.user),
            "history": services.WORK_ORDER.history(wo),
            "action_url_name": "work_order_action",
            "vendors": Vendor.objects.filter(active=True),
            "invoices": wo.invoices.all(),
            "from_requests": OwnerRequest.objects.for_user(request.user).filter(work_order=wo),
            "can_manage": policy.can(request.user, "workorder.manage"),
            **_estimate_context(request, wo),
        },
    )


def _estimate_context(request, wo) -> dict:
    """The work order's estimate and quote (0.55): the approved estimate is
    the spending authorization (no purchase orders, D150)."""
    from documents.attachments import attachments_for

    view = spending.estimate_view(wo)
    latest = spending.latest_estimate(wo)
    unapproved = latest if latest is not None and latest != view["estimate"] else None
    block = spending.estimate_block_reason(unapproved, request.user) if unapproved else None
    added = add_document.from_request(request, "quote")
    form = EstimateForm(initial={"vendor_id": wo.vendor_id})
    if added is not None:
        add_places.fill(form, added, "estimate")
    return {
        "estimate": view,
        "estimate_pending": unapproved,
        "quotes": attachments_for(wo).filter(label=spending.QUOTE_LABEL),
        "can_estimate": policy.can(request.user, "workorder.manage")
        and wo.state not in ("closed", "cancelled"),
        "can_approve_estimate": unapproved is not None
        and block is None
        and wo.state not in ("closed", "cancelled"),
        "estimate_block": block
        if unapproved is not None and policy.can(request.user, "invoice.approve")
        else "",
        "estimate_form": form,
        "added": added,
    }


@login_required
@require_POST
def work_order_action(request, pk, action):
    wo = get_object_or_404(WorkOrder, pk=pk)
    if action in ("estimate", "approve_estimate"):
        _view_finance(request)
        try:
            if action == "estimate":
                added = add_document.from_request(request, "quote")
                form = EstimateForm(request.POST, request.FILES)
                if added is not None:
                    form.fields["quote"].required = False
                if not form.is_valid():
                    raise spending.SpendingError("Enter the quoted amount and attach the quote.")
                values = dict(form.cleaned_data)
                if "vendor_id" not in request.POST:  # the page always says it, also as none
                    del values["vendor_id"]
                with add_document.filing(added, actor=request.user, request=request) as step:
                    values["quote"] = values["quote"] or step.file
                    step.done(
                        spending.record_estimate(wo, actor=request.user, request=request, **values)
                    )
                messages.success(request, "Estimate recorded. A board member approves it.")
            else:
                estimate = spending.latest_estimate(wo)
                if estimate is None or str(estimate.pk) != request.POST.get("estimate", ""):
                    raise spending.SpendingError("This estimate changed: look at it again.")
                spending.approve_estimate(
                    estimate, note=request.POST.get("note", ""), actor=request.user,
                    request=request,
                )  # fmt: skip
                messages.success(request, "Estimate approved.")
        except (spending.SpendingError, add_document.AddError) as exc:
            messages.error(request, str(exc))
            if action == "estimate" and added is not None:  # still waiting: the form again
                return redirect(
                    add_places.with_added(reverse("work_order_detail", args=[wo.pk]), added)
                    + "#estimate"
                )
        return redirect("work_order_detail", pk=wo.pk)
    try:
        if action not in services.WORK_ORDER.transitions:
            raise WorkflowError("Unknown action.")
        services.WORK_ORDER.apply(
            wo, action, actor=request.user, note=request.POST.get("note", ""), request=request
        )
    except WorkflowError as exc:
        messages.error(request, str(exc))
    return redirect("work_order_detail", pk=wo.pk)


@login_required
@require_POST
def work_order_send(request, pk):
    """Send Work Order to Vendor (owner 2026-11-30)."""
    _view_finance(request)
    wo = get_object_or_404(WorkOrder.objects.select_related("vendor", "common_area"), pk=pk)
    from operations import work_order_send as wos

    try:
        sent = wos.send_to_vendor(
            wo,
            actor=request.user,
            include_owner_contact=request.POST.get("include_owner") == "1",
            to_address=request.POST.get("to_address", ""),
            save_to_vendor=request.POST.get("save_email") == "1",
            request=request,
        )
    except wos.SendError as exc:
        messages.error(request, str(exc))
    else:
        note = " The email is saved on the vendor's record." if sent.saved_to_vendor else ""
        if sent.save_refused:
            note = f" The email was not saved on the vendor's record: {sent.save_refused}"
        what = "Authorized work order" if sent.mode == wos.AUTHORIZED else "Request for quote"
        if sent.held_lost:
            messages.warning(
                request,
                f"{what} WO-{wo.pk} was not sent to {sent.vendor.name}: {wos.HELD_LOST}{note}",
            )
        elif sent.held:
            messages.warning(
                request,
                f"{what} WO-{wo.pk} is waiting: the portal holds messages until launch, so "
                f"{sent.vendor.name} has not got it. Call them if the work can't wait.{note}",
            )
        else:
            messages.success(request, f"{what} WO-{wo.pk} sent to {sent.vendor.name}.{note}")
    added = add_document.for_user(request.POST.get("added") or "", request.user)
    query = f"?added={added.pk}" if added is not None and added.place == "quote" else ""
    return redirect(reverse("work_order_detail", args=[wo.pk]) + query + "#send")


@login_required
def work_order_pdf(request, pk):
    """The work order PDF as the vendor gets it, to check before sending."""
    _view_finance(request)
    policy.require(request.user, "workorder.manage")
    wo = get_object_or_404(WorkOrder.objects.select_related("vendor", "common_area"), pk=pk)
    from documents.attachments import pdf_response
    from operations import work_order_send as wos

    plan = wos.send_plan(wo)
    name = f"{'work-order' if plan.authorized else 'request-for-quote'}-WO-{wo.pk}.pdf"
    response = pdf_response(wos.work_order_pdf(wo, include_owner_contact=False, plan=plan), name)
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return response


# --- Invoices ------------------------------------------------------------------------------


@login_required
def invoices(request):
    _view_finance(request)
    form = InvoiceForm(request.POST or None)
    cautions = []
    if request.method == "POST" and form.is_valid():
        try:
            inv = bills.enter_by_hand(
                confirmed=bill_views.ticked(request),
                actor=request.user,
                request=request,
                **form.cleaned_data,
            )
        except (bills.BillError, services.OperationsError) as exc:
            form.add_error(None, str(exc))
            keys = ("vendor", "number", "amount_cents", "invoice_date")
            values = {k: form.cleaned_data[k] for k in keys}
            found = bills.typed_warnings(user=request.user, **values)
            cautions = bills.grouped(found, bill_views.ticked(request))
        else:
            messages.success(
                request,
                "Invoice entered as a draft. Attach the PDF, then submit it for approval.",
            )
            hint = _fund_hint(inv)
            if hint:
                messages.warning(request, hint)
            return redirect("invoice_detail", pk=inv.pk)
    from core.lists import csv_response, filter_list, paginate, wants_csv

    state = request.GET.get("state", "")
    rows = Invoice.objects.select_related("vendor", "category")
    if state:
        rows = rows.filter(state=state)
    rows, tools = filter_list(request, rows, date_field="invoice_date")
    if wants_csv(request):
        return csv_response(
            request,
            "invoices",
            ["Vendor", "Number", "Date", "Category", "Amount", "Status"],
            (
                [
                    i.vendor.name,
                    i.number,
                    i.invoice_date,
                    i.category.name,
                    format_cents(i.amount_cents),
                    i.state,
                ]
                for i in rows
            ),
            audit_kind="invoices",
        )
    page = paginate(request, rows)
    return render(
        request,
        "operations/invoices.html",
        {
            "rows": page.object_list,
            "page": page,
            "tools": tools,
            "can_export": True,
            "form": form,
            "cautions": cautions,
            "state": state,
            "states": ["draft", "pending_approval", "approved", "paid", "rejected", "void"],
            "can_enter": policy.can(request.user, "invoice.enter"),
            "has_categories": ExpenseCategory.objects.filter(active=True).exists(),
            "reserve_categories": _reserve_categories(),
            # D-BILL-SETTLE: bank lines that may pay a bill, for a person to look at.
            "bank_payments": settle.page(request.user),
            # D-BILL-READ: upload a bill; the bills not entered yet.
            **bill_views.list_context(request.user),
        },
    )


@login_required
def invoice_detail(request, pk):
    _view_finance(request)
    inv = get_object_or_404(Invoice.objects.select_related("vendor", "category"), pk=pk)
    user = request.user
    already = user.pk in services.approvers(inv)
    # Whoever entered, sent in or submitted it never approves it.
    starter_id = user.pk if user.pk in services.submitters(inv) else inv.entered_by_id
    from operations.reimbursements import claim_for_invoice

    claim = claim_for_invoice(inv)
    first_bill = inv.state in ("draft", "pending_approval") and services.first_bill(inv)
    return render(
        request,
        "operations/invoice_detail.html",
        {
            "obj": inv,
            "first_bill": first_bill and claim is None,
            "approvals": inv.approvals.select_related("approver"),
            "payments": _payments(inv, user),
            # D-ROUTINE-BILLS: approved under the board's list, or why it wasn't.
            "routine": routine_bills.shown(inv),
            "authorized": authorize.shown(inv),  # D-SEND-AUTHORIZES
            "charged": use_charges.outcome(inv),  # D-USE-CHARGES
            "paid": services.paid_cents(inv),
            "closed_less": sum(
                p.amount_cents for p in inv.payments.all() if p.method == PaymentMethod.LESS
            ),
            "needed": services.approvals_required(inv),
            "files": attachments.attachments_for(inv),
            "actions": [
                t
                for t in services.INVOICE.available(inv, user)
                if t.action in ("submit", "void", "void_approved")
            ],
            "accrual": _accrual_view(inv),
            # 0.55: budget line, contract and work order estimate before approval.
            "check": spending.approval_view(inv),
            "bill_view": bills.bill_view(inv),
            "w9_warning": vo.invoice_w9_warning(inv),
            "fund_hint": _fund_hint(inv) if inv.state in ("draft", "pending_approval") else "",
            "can_books": policy.can(user, "invoice.enter")
            and inv.state in ("draft", "pending_approval")
            and not services.approval_given(inv),  # BUG-002
            "books_form": BooksDetailsForm(
                initial={
                    "fund": inv.fund,
                    "covers_from": f"{inv.covers_from:%Y-%m}" if inv.covers_from else "",
                    "covers_months": inv.covers_months,
                }
            ),
            "history": services.INVOICE.history(inv),
            "action_url_name": "invoice_action",
            # 0.91.0 (D204): put it on the board agenda, where the board decides it.
            "put_agenda": record_sources.put_offer(user, "invoice", inv),
            # The one who entered it voids it instead, unless the rule lets one person decide.
            "can_reject": starter_id != user.pk
            or approval_rules.starter_may_approve(services.INVOICE_RULE, inv.amount_cents),
            "can_approve": (
                inv.state == "pending_approval"
                and policy.can(user, "invoice.approve")
                and (starter_id != user.pk or services.may_approve_own(user, inv))
                and not services.own_interest(user, inv)
                and not already
            ),
            # Who approves it instead, for one who entered or submitted it (D-OWN-BILL).
            "own_bill": inv.state == "pending_approval" and starter_id == user.pk,
            "others_can": services.who_can_approve(inv) if inv.state == "pending_approval" else [],
            "can_pay": (
                inv.state == "approved"
                and policy.can(user, "invoice.record_payment")
                and claim is None  # an expense reimbursement is paid from its claim (BUG-001)
            ),
            # D-BILL-LESS: what is left of a part-paid invoice the vendor won't be paid.
            "rest": inv.amount_cents - services.paid_cents(inv)
            if policy.can(user, "invoice.approve", second=False)
            and not services.why_not_closed(inv, user)
            else 0,
            "claim": claim,
            # D-EXPENSE-LINE: the approver may put it on another line first.
            "lines": expense_lines.choices()
            if inv.state == "pending_approval" and not services.approval_given(inv)
            else [],
            "line_changes": expense_lines.changes(invoice=inv),
            "can_attach": policy.can(user, "invoice.enter") and inv.state not in ("paid", "void"),
            "payment_form": PaymentForm(
                initial={
                    "amount_cents": f"{(inv.amount_cents - services.paid_cents(inv)) / 100:.2f}"
                }
            ),
        },
    )


@login_required
@require_POST
def invoice_action(request, pk, action):
    inv = get_object_or_404(Invoice, pk=pk)
    note = request.POST.get("note", "")
    try:
        if action == "approve":
            with transaction.atomic():
                # WD-BOARD-032 (0.68.0): the fund and period on screen are
                # saved with Approve (the books rules are the service's own:
                # invoice.enter, and only before any approval, BUG-002); a
                # refused approval saves neither.
                if "fund" in request.POST:
                    _save_books_if_changed(inv, request)
                services.approve(
                    inv,
                    note=note,
                    category_id=_int_or_none(request.POST.get("line_seen")),
                    actor=request.user,
                    request=request,
                )
        elif action == "reject":
            services.reject(inv, note=note, actor=request.user, request=request)
        elif action == "pay":
            form = PaymentForm(request.POST)
            if not form.is_valid():
                raise services.OperationsError(
                    "Nothing was recorded: check the payment's date, amount and how it was paid."
                )
            services.record_payment(inv, actor=request.user, request=request, **form.cleaned_data)
            paid = format_cents(form.cleaned_data["amount_cents"])
            messages.success(request, f"Payment of {paid} recorded.")
        elif action == "undo_payment":
            policy.require(request.user, "invoice.record_payment")
            payment = inv.payments.filter(pk=_int_or_none(request.POST.get("payment"))).first()
            if payment is None:
                raise Http404
            services.undo_payment(payment, actor=request.user, request=request)
            messages.success(request, "Undone. The invoice waits for its payment again.")
        elif action == "close_rest":
            closed = services.close_rest(
                inv,
                rest_cents=_int_or_none(request.POST.get("rest")),
                note=note,
                actor=request.user,
                request=request,
            )
            messages.success(
                request, f"Closed. {format_cents(closed.amount_cents)} is no longer owed."
            )
        elif action == "attach":
            policy.require(request.user, "invoice.enter")
            attachments.attach(inv, request.FILES["file"], actor=request.user, request=request)
        elif action == "books":
            form = BooksDetailsForm(request.POST)
            if not form.is_valid():
                raise services.OperationsError("Check the fund and the period covered.")
            services.set_books_details(
                inv, actor=request.user, request=request, **form.cleaned_data
            )
        elif action == "line":
            services.change_expense_line(
                inv,
                _int_or_none(request.POST.get("category")),
                actor=request.user,
                request=request,
            )
        elif action == "void_approved":
            services.void_approved(inv, note=note, actor=request.user, request=request)
        elif action in ("submit", "void"):
            services.INVOICE.apply(inv, action, actor=request.user, note=note, request=request)
        else:
            raise services.OperationsError("Unknown action.")
    except (services.OperationsError, WorkflowError, DocumentError, KeyError) as exc:
        messages.error(request, str(exc) or "Something was missing.")
    return redirect("invoice_detail", pk=inv.pk)


@login_required
@require_POST
def charge_accept(request):
    """A vendor's bank charge paid the chosen invoices, difference and all (D-USE-CHARGES)."""
    if not policy.can(request.user, "invoice.approve", second=False):
        raise PermissionDenied  # before the line is looked up; ``accept`` checks the matter
    line = settle.line_for(_int_or_none(request.POST.get("line")))
    ids = {_int_or_none(x) for x in request.POST.getlist("invoice")} - {None}
    if line is None:
        raise Http404
    try:
        charge = use_charges.accept(line, ids, actor=request.user, request=request)
        off = charge.difference_cents
        messages.success(
            request,
            "Payment recorded and matched to the bank line."
            + (
                f" The difference of {format_cents(abs(off))} is on the same expense line"
                f"{'' if charge.bills.count() == 1 else 's'}."
                if off
                else ""
            ),
        )
    except use_charges.ChargeError as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('invoices')}#bank-payments")


def _int_or_none(raw) -> int | None:
    return int(raw) if raw and raw.isascii() and raw.isdigit() and len(raw) < 12 else None


def _payments(inv, user) -> list[dict]:
    """The invoice's payments, each with its Undo: one a bank line recorded goes back
    with its match, one typed here by its reversal (D-PAYMENT-UNDO)."""
    settled = settle.settled_payments(inv)
    rows = list(inv.payments.select_related("taken_back"))
    typed = policy.can(user, "invoice.record_payment") and not services.own_interest(user, inv)
    may_owe = policy.can(user, "invoice.approve", second=False)
    gone = settle.undone_payment_ids() if rows else set()
    stays = {
        p.pk: services.why_payment_stays(p, undone=gone)
        for p in rows
        if typed
        and p.pk not in settled
        and p.pk not in gone
        and p.amount_cents > 0
        and (may_owe or p.method != PaymentMethod.LESS)
    }
    may = (
        bool(settled)
        and features.enabled("bank_feeds")  # its address is part of that feature
        and settle.may_settle(user)
        and not conflicts.bars_decision(user, inv)
    )
    return [
        {
            "payment": p,
            "from_bank": p.pk in settled,
            "undo": settled.get(p.pk) if may else None,
            "undo_typed": stays.get(p.pk) == "",
            "stays": stays.get(p.pk, ""),
            "undone": p.pk in gone,
        }
        for p in rows
    ]


def _save_books_if_changed(inv, request) -> None:
    form = BooksDetailsForm(request.POST)
    if not form.is_valid():
        raise services.OperationsError("Check the fund and the period covered.")
    data = form.cleaned_data
    if (data["fund"], data.get("covers_from"), data.get("covers_months")) == (
        inv.fund,
        inv.covers_from,
        inv.covers_months,
    ):
        return
    services.set_books_details(inv, actor=request.user, request=request, **data)
    inv.refresh_from_db()


def _fund_hint(inv) -> str:
    """D138: a hint only; the fund is never changed for the person."""
    from ledger.books import accrual

    return accrual.fund_hint(fund=inv.fund, category_id=inv.category_id, vendor_id=inv.vendor_id)


def _reserve_categories() -> list[str]:
    from ledger.books import accrual

    ids = accrual.reserve_category_ids()
    return [str(c) for c in ExpenseCategory.objects.filter(pk__in=ids, active=True)]


def _accrual_view(inv) -> dict | None:
    """The invoice in the accrual books (D138), for its page."""
    from ledger.books import accrual
    from ledger.books.models import InvoiceAccrual

    rows = list(InvoiceAccrual.objects.filter(invoice_id=inv.pk).order_by("id"))
    if not rows:
        return None
    approved = rows[0]
    return {
        "rows": rows,
        "schedule": accrual.schedule(approved),
        "reversed": len(rows) > 1,
    }


@login_required
def work_order_file(request, pk, file_id):
    """A quote on a work order (board, manager, auditor), after the check."""
    _view_finance(request)
    return attachments.serve(request, get_object_or_404(WorkOrder, pk=pk), file_id)


@login_required
def invoice_file(request, pk, file_id):
    _view_finance(request)
    return attachments.serve(request, get_object_or_404(Invoice, pk=pk), file_id)


# --- Contracts ------------------------------------------------------------------------------


@login_required
def contracts(request):
    from core import features
    from documents import renewals
    from documents import services as documents
    from documents.models import Category, Visibility
    from documents.renewal_views import TermsForm
    from documents.services import DocumentError

    _view_finance(request)
    added = add_document.from_request(request, "contract")
    form = ContractForm(request.POST or None)
    # D-ADD-DOC: with the signed contract at hand, its renewal terms and the
    # file are saved in the same step (Renewals keeps both).
    # With Renewals off, the signed file goes to the library, board only.
    renewals_on = features.url_name_enabled("renewal_contract", request)
    terms = (
        TermsForm(request.POST or None, request.FILES or None)
        if added is not None and renewals_on
        else None
    )
    if added is not None:
        add_places.fill(form, added, "contract")
        if terms is not None:
            add_places.fill(terms, added, "contract")
    if request.method == "POST":
        policy.require(request.user, "contract.manage")
        if form.is_valid() and (terms is None or terms.is_valid()):
            try:
                with add_document.filing(added, actor=request.user, request=request) as step:
                    contract = services.create_contract(
                        actor=request.user, request=request, **form.cleaned_data
                    )
                    if terms is not None:
                        data = terms.cleaned_data
                        data["file"] = data["file"] or step.file
                        renewals.save_contract_terms(
                            contract, actor=request.user, request=request, **data
                        )
                    elif added is not None:
                        documents.create_document(
                            title=f"Contract: {contract.vendor.name}, {contract.title}"[:200],
                            category=Category.CONTRACTS,
                            visibility=Visibility.BOARD,
                            dated_on=contract.starts_on,
                            file=step.file,
                            actor=request.user,
                            request=request,
                        )
                    step.done(contract)
            except (services.OperationsError, renewals.RenewalError, DocumentError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Contract entered. Another board member approves it.")
                return redirect("contract_detail", pk=contract.pk)
    rows = [
        (c, services.contract_status(c), spending.contract_view(c))
        for c in Contract.objects.select_related("vendor").exclude(state="discarded")
    ]
    return render(
        request,
        "operations/contracts.html",
        {
            "rows": rows,
            "form": form,
            "terms": terms,
            "added": added,
            "vendor_note": add_places.vendor_note(added) if added is not None else None,
            "can_manage": policy.can(request.user, "contract.manage"),
        },
    )


@login_required
def contract_detail(request, pk):
    _view_finance(request)
    contract = get_object_or_404(Contract.objects.select_related("vendor", "category"), pk=pk)
    if request.method == "POST":
        policy.require(request.user, "contract.manage")
        import datetime

        try:
            ends_on = datetime.date.fromisoformat(request.POST.get("ends_on", ""))
            services.end_contract(contract, ends_on=ends_on, actor=request.user, request=request)
        except services.OperationsError as exc:  # a ValueError too: named first
            messages.error(request, str(exc))
        except ValueError:
            messages.error(request, "Enter a date.")
        return redirect("contract_detail", pk=contract.pk)
    return render(
        request,
        "operations/contract_detail.html",
        {
            "obj": contract,
            "status": services.contract_status(contract),
            "spend": spending.contract_view(contract),
            "invoices": contract.invoices.order_by("-invoice_date"),
            "actions": [
                t
                for t in services.CONTRACT.available(contract, request.user)
                if t.action != "approve"
            ],
            "history": services.CONTRACT.history(contract),
            "action_url_name": "contract_action",
            "can_manage": policy.can(request.user, "contract.manage"),
            "approvals": contract.approvals.select_related("approver"),
            "needed": services.contract_approvals_required(contract),
            **_contract_approve_context(request.user, contract),
        },
    )


def _contract_approve_context(user, contract) -> dict:
    """Approve for a board member who may approve now; for the one who
    entered it (unless the approval rules let them finish alone) or one who
    has approved, "Waiting for another board member" instead of a button the
    service refuses (owner report 2026-12-12)."""
    from core import approval_rules

    board = contract.state == "draft" and policy.can(user, "invoice.approve")
    approved = board and user.pk in services.contract_approvers(contract)
    entrant = contract.entered_by_id == user.pk
    entrant_alone = (
        board
        and entrant
        and approval_rules.starter_could_finish(
            services.CONTRACT_RULE,
            user,
            started_at=contract.created_at,
            amount_cents=contract.amount_cap_cents,
        )
    )
    return {
        "can_approve": board and not approved and (not entrant or entrant_alone),
        "contract_waiting": (
            "You approved this contract."
            if approved
            else "You entered this contract, so a board member other than you approves it."
            if board and entrant and not entrant_alone
            else ""
        ),
    }


@login_required
@require_POST
def contract_action(request, pk, action):
    contract = get_object_or_404(Contract, pk=pk)
    try:
        note = request.POST.get("note", "")
        if action == "approve":
            # Approvals are records (review SEC-002), so they go through the service.
            services.approve_contract(contract, note=note, actor=request.user, request=request)
        elif action in services.CONTRACT.transitions:
            services.CONTRACT.apply(
                contract, action, actor=request.user, note=note, request=request
            )
        else:
            raise WorkflowError("Unknown action.")
    except (WorkflowError, services.OperationsError) as exc:
        messages.error(request, str(exc))
    return redirect("contract_detail", pk=contract.pk)
