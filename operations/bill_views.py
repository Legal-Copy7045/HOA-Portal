"""Upload a bill and check what was read before it becomes a draft invoice
(D-BILL-READ; ``operations.bills`` holds the rules)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.html import escape
from django.views.decorators.http import require_POST

from core import policy
from documents.services import DocumentError
from operations import bill_auto, bills, services

FROM_BILL = "From the bill \u2014 check this."
UNCLEAR = "Not clear on the bill: enter it by hand."


class BillForm(forms.Form):
    file = forms.FileField(
        label="The bill (PDF or photo)",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg,.heic,.heif,.webp"}),
    )


def list_context(user) -> dict:
    """The upload box and the bills waiting to be checked, on Invoices."""
    if not policy.can(user, "invoice.enter"):
        return {}
    rows = []
    for reading in bills.open_for(user).select_related("created_by")[:50]:
        bill = bills.bill_of(reading)
        rows.append({"reading": reading, "bill": bill, "file": bills.attachment(reading)})
    ready = bills.ai_ready()
    return {
        "bill_form": BillForm(),
        "ai_ready": ready,
        "ai_unconfirmed": not ready and bills.ai_unconfirmed(),
        "open_bills": rows,
        "bills_enter_on": bill_auto.on(),
    }


def _reading(request, pk):
    policy.require(request.user, "invoice.enter")
    reading = bills.for_user(pk, request.user)
    if reading is None:
        raise Http404
    return reading


@login_required
@require_POST
def bill_upload(request):
    """Keep the bill, read it, then the check page. No invoice is made here."""
    policy.require(request.user, "invoice.enter")
    form = BillForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "Choose the bill: a PDF or a photo.")
        return redirect("invoices")
    try:
        reading = bills.upload(form.cleaned_data["file"], actor=request.user, request=request)
    except DocumentError as exc:
        messages.error(request, str(exc))
        return redirect("invoices")
    if reading.invoice_id:
        messages.success(
            request,
            "The bill was clear, so the portal entered it, and it is approved as the board set up."
            if reading.invoice.state == "approved"
            else "The bill was clear, so the portal entered it and sent it for approval.",
        )
        return redirect("invoice_detail", pk=reading.invoice_id)
    return redirect(bills.check_url(reading))


def ticked(request) -> dict:
    """The confirmation boxes a person checked (group -> its token)."""
    return {g: request.POST.get(f"confirm_{g}", "") for g in (bills.PAYMENT, bills.DUPLICATE)}


def _mark(form, got: dict) -> None:
    """Say on each field where its value came from. A field's help text is
    shown as markup (templates/django/forms/field.html), and these sentences
    can hold a name printed on the bill: always escaped."""
    for name, field in form.fields.items():
        if name in got["why"]:
            field.help_text = escape(got["why"][name])
        elif name in got["unclear"]:
            field.help_text = UNCLEAR
        elif name in got["from_bill"]:
            field.help_text = FROM_BILL
            field.widget.attrs["data-from-bill"] = "1"


@login_required
def bill_check(request, pk):
    from operations.finance_views import InvoiceForm, _fund_hint

    reading = _reading(request, pk)
    if reading.invoice_id:
        return redirect("invoice_detail", pk=reading.invoice_id)
    if reading.set_aside_at:
        messages.info(request, "That bill was set aside.")
        return redirect("invoices")
    if policy.can(request.user, "mail.print") and bills.goes_on_postgrids_page(
        bills.bill_of(reading).vendor_name
    ):
        messages.info(
            request,
            "This is PostGrid's bill. The portal already entered an invoice for each mailing, so "
            "here you only check the total.",
        )
        return redirect(f"{reverse('postgrid_bill')}?reading={reading.pk}")
    got = bills.suggest(reading)
    initial = dict(got["initial"])
    if initial.get("amount_cents"):
        initial["amount_cents"] = f"{initial['amount_cents'] / 100:.2f}"
    form = InvoiceForm(request.POST or None, initial=initial)
    _mark(form, got)
    values = _values(form, got)
    found = bills.warnings(reading, user=request.user, **values) if values else []
    if request.method == "POST" and form.is_valid():
        try:
            invoice = bills.confirm(
                reading,
                confirmed=ticked(request),
                actor=request.user,
                request=request,
                **form.cleaned_data,
            )
        except (bills.BillError, services.OperationsError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request, "Draft invoice saved with the bill attached. Submit it for approval next."
            )
            hint = _fund_hint(invoice)
            if hint:
                messages.warning(request, hint)
            return redirect("invoice_detail", pk=invoice.pk)
    bill = bills.bill_of(reading)
    att = bills.attachment(reading)
    return render(
        request,
        "operations/invoice_bill.html",
        {
            "reading": reading,
            "bill": bill,
            "file": att if bills.can_open(att) else None,
            "is_photo": bills.can_open(att) and att.content_type.startswith("image/"),
            "form": form,
            "cautions": bills.grouped(found, ticked(request)),
            "notes": bills.notes(reading),
            "taken": bills.same_number(values["vendor"], values["number"]),
            "vendor_missing": reading.state == "read" and "vendor" not in got["initial"],
            "can_read_again": reading.state != "read" and reading.message != bills.INFECTED,
            "ai_ready": bills.ai_ready(),
        },
    )


def _values(form, got: dict) -> dict | None:
    """What the warnings are worked out from: the submitted form once its
    fields are right, else the suggested values."""
    from operations.models import Vendor

    if form.is_bound:
        form.is_valid()
        data = form.cleaned_data
    else:
        data = dict(got["initial"])
        data["vendor"] = Vendor.objects.filter(pk=data.get("vendor")).first()
    return {
        "vendor": data.get("vendor"),
        "number": data.get("number") or "",
        "amount_cents": data.get("amount_cents"),
        "invoice_date": data.get("invoice_date"),
    }


@login_required
@require_POST
def bill_action(request, pk, action):
    reading = _reading(request, pk)
    try:
        if action == "set_aside":
            bills.set_aside(reading, actor=request.user, request=request)
            messages.success(request, "Bill set aside. No invoice was made; the file is kept.")
            return redirect(reverse("invoices"))
        bills.read_again(reading, actor=request.user, request=request)
    except bills.BillError as exc:
        messages.error(request, str(exc))
    return redirect(bills.check_url(reading))


@login_required
def bill_file(request, pk):
    """The uploaded bill, for checking beside the form."""
    from documents.attachments import serve

    reading = _reading(request, pk)
    att = bills.attachment(reading)
    if att is None:
        raise Http404
    return serve(request, reading, att.pk, inline=True)
