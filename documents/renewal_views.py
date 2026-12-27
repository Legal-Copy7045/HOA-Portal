"""Renewals pages (D72): board, manager and auditor see; board and manager
record; only the board decides a contract's renewal."""

from __future__ import annotations

import hashlib

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import background, policy
from core.locks import lock
from core.money import MoneyField, format_cents
from documents import add_document, add_places, renewals
from documents.models import (
    AuditType,
    Billing,
    InsurancePolicy,
    LimitBasis,
    LineKind,
    PolicyKind,
    RenewalChoice,
    RenewalType,
    TermKind,
    Terrorism,
    Valuation,
    VendorCertificate,
)
from documents.services import DocumentError, InfectedUpload, record_infected


def _dollars(cents):
    """Cents as the form shows them ("1,000,000.00"); blank for none."""
    return "" if cents is None else format_cents(cents).lstrip("$")


def _date(**kw):
    return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **kw)


def _choices(enum, blank="Not recorded"):
    return [("", blank), *enum.choices]


class _YesNo(forms.NullBooleanSelect):
    def __init__(self, attrs=None):
        super().__init__(attrs)
        self.choices = [("unknown", "Not recorded"), ("true", "Yes"), ("false", "No")]


def _yes_no(label):
    return forms.NullBooleanField(required=False, label=label, widget=_YesNo())


def _text(label, rows=2, **kw):
    return forms.CharField(
        required=False, label=label, widget=forms.Textarea(attrs={"rows": rows}), **kw
    )


class PolicyForm(forms.Form):
    kind = forms.ChoiceField(choices=PolicyKind.choices, label="Policy type")
    carrier = forms.CharField(
        max_length=200,
        label="Insurer",
        help_text="The legal insurance company named on the policy.",
    )
    insurer_group = forms.CharField(
        max_length=200, required=False, label="Insurance group or brand"
    )
    policy_number = forms.CharField(max_length=60, required=False)
    coverage_cents = MoneyField(
        label="Main limit ($)",
        help_text="Per occurrence, or the bond. The coverage lines below give each limit.",
    )
    aggregate_cents = MoneyField(label="Aggregate limit ($)", required=False)
    deductible_cents = MoneyField(label="Deductible ($)", required=False)
    premium_cents = MoneyField(label="Total premium for the term ($)", required=False)
    billing = forms.ChoiceField(choices=_choices(Billing), required=False, label="Billing")
    starts_on = _date(label="Starts")
    ends_on = _date(label="Ends")
    issued_on = _date(label="Issued", required=False)
    term_kind = forms.ChoiceField(
        choices=_choices(TermKind), required=False, label="New or renewal"
    )
    named_insured = forms.CharField(max_length=200, required=False, label="Named insured")
    named_insured_care_of = forms.CharField(
        max_length=200, required=False, label="Named insured, c/o"
    )
    agency_name = forms.CharField(max_length=200, required=False, label="Agency or broker")
    agency_phone = forms.CharField(max_length=30, required=False, label="Agency phone")
    agency_code = forms.CharField(max_length=40, required=False, label="Agency code")
    terrorism = forms.ChoiceField(
        choices=Terrorism.choices,
        initial=Terrorism.UNKNOWN,
        required=False,
        label="Terrorism coverage",
    )
    additional_insureds = _yes_no("Blanket additional insureds")
    additional_insureds_text = _text("Additional insureds: the wording")
    waiver_of_subrogation = _yes_no("Waiver of subrogation")
    waiver_of_subrogation_text = _text("Waiver of subrogation: the wording")
    mortgagees = _text("Mortgagees or secured parties")
    forms_endorsements = _text(
        "Forms and endorsements", rows=3, help_text="Form numbers and titles, one a line."
    )
    coverage_reduced = _yes_no("Coverage reduced at renewal")
    coverage_reduced_note = _text("What was reduced")
    # 68 Pa.C.S. § 5312(d)(1)-(4): the policy terms, as the policy shows them.
    owners_insured = _yes_no(
        "Each owner is an insured for liability arising from membership in the association "
        "(§ 5312(d)(1))"
    )
    waiver_against_owners = _yes_no(
        "Subrogation waived against owners and their households (§ 5312(d)(2))"
    )
    owner_acts_no_void = _yes_no(
        "No owner's act or omission (unless acting for the association within their authority) "
        "voids the policy or is a condition to recovery (§ 5312(d)(3))"
    )
    association_primary = _yes_no(
        "The association's policy is primary, not contributing with an owner's own insurance "
        "on the same risk (§ 5312(d)(4))"
    )
    audit_type = forms.ChoiceField(choices=_choices(AuditType), required=False, label="Audit type")
    am_best_rating = forms.CharField(
        max_length=12, required=False, label="AM Best rating", help_text='e.g. "A+ XV".'
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    file = forms.FileField(
        required=False,
        label="Policy or declarations page",
        help_text="Filed in the document library (Insurance, board only).",
    )
    # D199: the declarations page uploaded above the form, filed on save.
    reading = forms.IntegerField(required=False, widget=forms.HiddenInput)

    # Owner 2026-12-13 ("way too confusing"): the few fields a person checks
    # first; every other declarations detail sits in a collapsed "Edit
    # details" panel (no required field is ever hidden there).
    SHORT = (
        "kind",
        "carrier",
        "policy_number",
        "starts_on",
        "ends_on",
        "coverage_cents",
        "deductible_cents",
        "premium_cents",
        "file",
    )

    def short_fields(self):
        return [self[n] for n in self.SHORT if n in self.fields]

    def more_fields(self):
        return [
            self[n]
            for n, f in self.fields.items()
            if n not in self.SHORT and not f.widget.is_hidden
        ]

    def more_errors(self) -> bool:
        return self.is_bound and any(f.errors for f in self.more_fields())


class DeclarationsForm(forms.Form):
    """D199: upload the declarations page; read by AI when it is on."""

    file = forms.FileField(
        label="Declarations page (PDF or image)",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg,.heic,.heif,.webp"}),
    )
    renews = forms.IntegerField(required=False, widget=forms.HiddenInput)
    policy = forms.IntegerField(required=False, widget=forms.HiddenInput)


class CoveragePartForm(forms.Form):
    """D205: one coverage part of the common policy declarations."""

    name = forms.CharField(max_length=120, required=False, label="Coverage part")
    premium_cents = MoneyField(required=False, label="Premium ($)")


class CoverageLineForm(forms.Form):
    """D205: one coverage line. A named line (its kind) is what the
    requirements check and the resale certificate read."""

    kind = forms.ChoiceField(choices=LineKind.choices, required=False, label="Coverage")
    name = forms.CharField(
        max_length=120,
        required=False,
        label="Name as printed",
        help_text="Optional for a named line.",
    )
    part = forms.CharField(max_length=120, required=False, label="Coverage part")
    limit_cents = MoneyField(required=False, label="Limit ($)")
    limit_text = forms.CharField(
        max_length=40,
        required=False,
        label="Or the limit as printed",
        help_text='e.g. "Included" or "See form".',
    )
    limit_basis = forms.ChoiceField(
        choices=_choices(LimitBasis, "Not stated"), required=False, label="Limit is"
    )
    deductible_cents = MoneyField(required=False, label="Deductible ($)")
    coinsurance_percent = forms.IntegerField(
        min_value=0, max_value=100, required=False, label="Coinsurance (%)"
    )
    premium_cents = MoneyField(required=False, label="Premium ($)")
    valuation = forms.ChoiceField(
        choices=_choices(Valuation, "Not stated"), required=False, label="Valuation"
    )
    agreed_value_expires_on = _date(required=False, label="Agreed value expires")
    location = forms.CharField(max_length=300, required=False, label="Location")


PartFormSet = forms.formset_factory(
    CoveragePartForm, extra=0, max_num=12, validate_max=True, absolute_max=12
)
# Room for every recorded line, the named slots and the blank rows; the
# service allows 40 lines that are not blank.
LineFormSet = forms.formset_factory(
    CoverageLineForm, extra=0, max_num=60, validate_max=True, absolute_max=60
)
EXTRA_PARTS = 2
EXTRA_LINES = 3


def _coverage_initial(policy=None, *, kind=None, reading_rows=None):
    """The rows the coverage forms start with: the recorded ones (or those
    read from the page), each named slot of the policy type not yet there,
    and a few blank ones."""
    from documents import insurance

    if reading_rows is not None:
        parts, lines = reading_rows
    elif policy is not None:
        parts, lines = insurance.coverage_rows(policy)
    else:
        parts, lines = [], []
    room = max(insurance.MAX_PARTS - len(parts), 0)
    parts = [dict(p) for p in parts] + [{} for _ in range(min(EXTRA_PARTS, room))]
    have = {x["kind"] for x in lines}
    lines = [dict(x) for x in lines]
    for slot in insurance.slots_for(kind or (policy.kind if policy else None)):
        if slot not in have:
            lines.append({"kind": slot, "limit_basis": insurance.DEFAULT_BASIS.get(slot, "")})
    lines += [{"kind": LineKind.OTHER} for _ in range(EXTRA_LINES)]
    for row in parts:
        if row.get("premium_cents") is not None:
            row["premium_cents"] = _dollars(row["premium_cents"])
    for row in lines:
        for key in ("limit_cents", "deductible_cents", "premium_cents"):
            if row.get(key) is not None:
                row[key] = _dollars(row[key])
    return parts, lines


def _coverage_forms(request, policy=None, *, kind=None, reading_rows=None):
    parts, lines = _coverage_initial(policy, kind=kind, reading_rows=reading_rows)
    data = request.POST if request.method == "POST" else None
    if data is not None and "lines-TOTAL_FORMS" not in data:
        # A form sent without the coverage rows (an older page, a script):
        # the recorded coverage is left as it is.
        return None, None
    part_set = PartFormSet(data, prefix="parts", initial=None if data else parts)
    line_set = LineFormSet(data, prefix="lines", initial=None if data else lines)
    for f in line_set.forms:
        k = f["kind"].value()
        f.is_other = k not in LineKind.values or k == LineKind.OTHER
        f.slot_label = (f["name"].value() or "Other coverage") if f.is_other else LineKind(k).label
        f.has_values = any(
            f[n].value() not in (None, "")
            for n in ("limit_cents", "limit_text", "deductible_cents")
        )
        if reading_rows is not None and f.has_values and data is None:
            f.from_page = True
    return part_set, line_set


class _GetOnly:
    """The request as a page view (the coverage rows' starting values)."""

    method = "GET"
    POST: dict = {}

    def __init__(self, request):
        self.user = request.user


def _coverage_valid(part_set, line_set) -> bool:
    return part_set is None or (part_set.is_valid() and line_set.is_valid())


def _coverage_data(part_set, line_set):
    """(parts, lines) from valid coverage forms, as the service takes them
    (None, None: not sent)."""
    if part_set is None:
        return None, None
    parts = [f.cleaned_data for f in part_set.forms if f.cleaned_data]
    lines = [f.cleaned_data for f in line_set.forms if f.cleaned_data]
    return parts, lines


FROM_PAGE = "From the declarations page \u2014 check this."
NOT_ON_PAGE = "Not found on the declarations page, or unclear: enter it by hand."
NOT_ON_PAGE_KEPT = "Not found on the declarations page, or unclear: the recorded value is kept."
NOT_ON_PAGE_DETAIL = "Not found on the declarations page, or unclear: check it."


def _reading(request):
    """The declarations reading this page was opened with (D199), only the
    uploader's own; any other id is a 404."""
    from operations import declarations

    raw = request.POST.get("reading") or request.GET.get("reading") or ""
    if not raw:
        return None
    reading = declarations.for_user(raw, request.user)
    if reading is None:
        raise Http404
    return reading


def _apply_reading(form, reading, *, kind=None, coverage=None, notes="", blank_missing=True):
    """Prefill an unbound form from the reading and mark each field: from
    the page (check this) or not found (blank, enter by hand). Returns the
    rest for the page (other coverages on the page)."""
    from operations import declarations

    got = declarations.prefill(reading, kind=kind, coverage=coverage)
    if not form.is_bound:
        for name, value in got["initial"].items():
            form.initial[name] = _dollars(value) if name.endswith("_cents") else value
        if blank_missing:  # a new term; a correction keeps its recorded values
            for name in got["missing"]:
                form.initial[name] = None
        if got["notes_lines"]:
            extra = "\n".join(line for line in got["notes_lines"] if line not in (notes or ""))
            form.initial["notes"] = "\n".join(x for x in (notes, extra) if x)
            got["filled"].add("notes")
    for name in got["filled"]:
        if name in form.fields:
            form.fields[name].help_text = FROM_PAGE
            form.fields[name].widget.attrs["data-from-declarations"] = "1"
    for name in got["missing"]:
        if name in form.fields:
            form.fields[name].help_text = NOT_ON_PAGE if blank_missing else NOT_ON_PAGE_KEPT
    for name in got.get("detail_missing", ()):
        if name in form.fields:
            form.fields[name].help_text = NOT_ON_PAGE_DETAIL
    form.initial["reading"] = reading.pk
    return got


def _declarations_context(request, reading, got, **hidden):
    from documents import insurance
    from operations import declarations

    read = reading is not None and reading.state == "read"
    return {
        # Owner 2026-12-13: what the AI read, in short lines, above the form.
        "reading_summary": insurance.summary_for_reading(got) if read else None,
        "declarations_form": DeclarationsForm(initial=hidden, auto_id="declarations-%s"),
        "ai_ready": declarations.ai_ready(),
        "reading": reading,
        "reading_got": got,
        "reading_file": declarations.attachment(reading) if reading else None,
    }


def declarations_file_upload(reading):
    """The declarations page as the policy's file (a file chosen on the form
    wins): copied into the library, checked and scanned again there."""
    from operations import declarations

    return declarations.file_for_policy(reading)


class CertificateForm(forms.Form):
    expires_on = _date(label="Expires")
    insurer = forms.CharField(max_length=200, required=False, label="Insurance company")
    coverage_cents = MoneyField(label="Liability coverage ($)", required=False)
    file = forms.FileField(required=False, label="Certificate of insurance")


class TermsForm(forms.Form):
    renewal = forms.ChoiceField(choices=RenewalType.choices, label="Renewal")
    notice_days = forms.IntegerField(
        min_value=0,
        max_value=730,
        initial=0,
        label="Days' notice needed to cancel",
        help_text="From the contract's cancellation clause; 0 if none.",
    )
    renews_for_months = forms.IntegerField(
        min_value=1,
        max_value=120,
        required=False,
        label="Each renewal lasts (months)",
        help_text="Only for a contract that renews by itself.",
    )
    file = forms.FileField(required=False, label="Signed contract")


class DecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=RenewalChoice.choices)
    note = forms.CharField(
        max_length=300,
        label="Minutes, resolution or notice sent",
        help_text="e.g. 'Minutes 2027-03-14, item 5' or 'Cancellation letter mailed 2027-02-01'.",
    )


def _insurance_check():
    from documents import insurance

    return insurance.check()


def _requirements_url(user) -> str:
    """The setup wizard's step where the insurance requirements are entered,
    for those who may change them ("" for others)."""
    from django.urls import reverse

    from community import setup

    if not policy.can(user, setup.PERMISSION):
        return ""
    return reverse("setup_step", args=["records"])


@login_required
def renewals_list(request):
    policy.require(request.user, "renewals.view")
    from operations.models import Vendor

    items = renewals.tracked()
    return render(
        request,
        "documents/renewals.html",
        {
            "items": items,
            "expired": sum(1 for r in items if r.expired and not r.snoozed),
            "due": sum(1 for r in items if r.due and not r.expired),
            "snooze_days": renewals.SNOOZE_DAYS,
            "can_decide": policy.can(request.user, "renewals.decide"),
            "no_certificate": [
                v
                for v in Vendor.objects.filter(active=True)
                if renewals.vendor_coi_expiry(v) is None
            ],
            "policies": InsurancePolicy.objects.select_related("renews"),
            "can_record": policy.can(request.user, "renewals.record"),
            "rules": {k: renewals.reminder_days(k) for k in renewals.RULES},
            "insurance_check": _insurance_check(),
            "can_mail": policy.can(request.user, "mail.print"),
            "requirements_url": _requirements_url(request.user),
        },
    )


@login_required
def policy_new(request):
    policy.require(request.user, "renewals.record")
    renews = None
    raw = request.POST.get("renews") or request.GET.get("renews") or ""
    if raw:
        if not raw.isdigit():
            raise Http404
        renews = get_object_or_404(InsurancePolicy, pk=int(raw))
    initial = {}
    if renews is not None:
        initial = {
            "kind": renews.kind,
            "carrier": renews.carrier,
            "policy_number": renews.policy_number,
            "coverage_cents": _dollars(renews.coverage_cents),
            "starts_on": renews.ends_on,
            "term_kind": TermKind.RENEWAL,
            # D205: who and where carry over to the next term.
            **{
                k: getattr(renews, k)
                for k in (
                    "insurer_group",
                    "named_insured",
                    "named_insured_care_of",
                    "agency_name",
                    "agency_phone",
                    "agency_code",
                    "billing",
                    "am_best_rating",
                )
            },
        }
    reading = _reading(request)
    form = PolicyForm(request.POST or None, request.FILES or None, initial=initial)
    if renews is not None:
        form.fields["kind"].disabled = True
    got = None
    if reading is not None:
        got = _apply_reading(
            form,
            reading,
            kind=renews.kind if renews else None,
            coverage=request.GET.get("coverage"),
        )
    part_set, line_set = _coverage_forms(
        request,
        renews,
        kind=(renews.kind if renews else (got or {}).get("initial", {}).get("kind")),
        reading_rows=(got or {}).get("coverage_rows"),
    )
    if request.method == "POST" and form.is_valid() and _coverage_valid(part_set, line_set):
        data = dict(form.cleaned_data)
        data["parts"], data["lines"] = _coverage_data(part_set, line_set)
        data.pop("reading", None)
        from operations import declarations

        file, document = data.pop("file"), None
        from_page = file is None and reading is not None
        if from_page:
            if renews is None and reading.document_id:
                # The page is already in the library: link it, no second copy.
                document = reading.document
            else:
                file = declarations_file_upload(reading)
                from_page = file is not None
        # A second press of the same form with the same values waits for the first, and
        # finds the policy it made (#616). Other values are another policy.
        pressed = f"policy-form:{request.user.pk}:{request.POST.get('run_key', '')[:64]}"
        said = sorted((k, v) for k, v in request.POST.lists() if k != "csrfmiddlewaretoken")
        for name, sent in sorted(request.FILES.items()):
            inside = hashlib.sha256(b"".join(sent.chunks())).hexdigest()
            sent.seek(0)
            said.append((name, sent.name, inside))
        values = hashlib.sha256(repr(said).encode()).hexdigest()
        try:
            with transaction.atomic(), add_document.saving(reading):
                lock("policy_form", request.user.pk)
                if request.POST.get("run_key") and cache.get(pressed) == values:
                    messages.info(request, "This policy was already recorded.")
                    return redirect("renewals")
                created = renewals.record_policy(
                    actor=request.user,
                    request=request,
                    renews=renews,
                    file=file,
                    document=document,
                    **data,
                )
                if from_page:  # another file chosen on the form is not the page read
                    declarations.mark_filed(reading, created.document)
                declarations.mark_saved(reading, actor=request.user, request=request)
                # Kept in the same database: gone with the policy if this fails.
                cache.set(pressed, values, timeout=86_400)
        except (renewals.RenewalError, DocumentError) as exc:
            if isinstance(exc, InfectedUpload):
                record_infected(None, actor=request.user, request=request)
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Policy recorded.")
            if (
                created.kind == PolicyKind.PACKAGE
                and not created.coverage_lines.filter(kind=LineKind.GL_OCCURRENCE).exists()
            ):
                # B-2 of the 0.91.0 review: a warning, never a block.
                messages.warning(
                    request,
                    "This package policy has no general liability each-occurrence line: the "
                    "main limit is counted as its liability limit. Add the line from the "
                    "declarations page if it shows one.",
                )
            return redirect("renewal_policy", pk=created.pk)
    if part_set is None:
        part_set, line_set = _coverage_forms(
            _GetOnly(request), renews, kind=renews.kind if renews else None
        )
    context = {"form": form, "renews": renews, "part_set": part_set, "line_set": line_set}
    context["run_key"] = background.token_from(request)
    context.update(
        _declarations_context(request, reading, got, renews=renews.pk if renews else None)
    )
    return render(request, "documents/renewal_policy_new.html", context)


@login_required
def policy_detail(request, pk):
    policy.require(request.user, "renewals.view")
    obj = get_object_or_404(InsurancePolicy.objects.select_related("document", "renews"), pk=pk)
    can_record = policy.can(request.user, "renewals.record")
    from documents import insurance

    form = PolicyForm(
        request.POST or None,
        request.FILES or None,
        initial={
            f: _dollars(getattr(obj, f)) if f.endswith("_cents") else getattr(obj, f)
            for f in (*renewals.POLICY_FIELDS, *insurance.DETAIL_FIELDS)
        },
    )
    if obj.renews_id:
        form.fields["kind"].disabled = True
    reading = _reading(request) if can_record else None
    got = None
    if reading is not None:
        got = _apply_reading(form, reading, kind=obj.kind, notes=obj.notes, blank_missing=False)
    part_set = line_set = None
    if can_record:
        part_set, line_set = _coverage_forms(
            request, obj, reading_rows=(got or {}).get("coverage_rows")
        )
    if request.method == "POST":
        policy.require(request.user, "renewals.record")
        if form.is_valid() and _coverage_valid(part_set, line_set):
            data = dict(form.cleaned_data)
            data["parts"], data["lines"] = _coverage_data(part_set, line_set)
            data.pop("reading", None)
            file = data.pop("file")
            from_page = False
            if file is None and reading is not None:
                file = declarations_file_upload(reading)
                from_page = file is not None
            from operations import declarations

            try:
                with add_document.saving(reading):
                    renewals.update_policy(
                        obj, actor=request.user, request=request, file=file, **data
                    )
                    if from_page:
                        obj.refresh_from_db()
                        declarations.mark_filed(reading, obj.document)
                    declarations.mark_saved(reading, actor=request.user, request=request)
            except (renewals.RenewalError, DocumentError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Policy saved.")
                return redirect("renewal_policy", pk=obj.pk)
    if can_record and part_set is None:
        part_set, line_set = _coverage_forms(_GetOnly(request), obj)
    chain, earlier = [], obj.renews
    while earlier is not None and len(chain) < 50:
        chain.append(earlier)
        earlier = earlier.renews
    renewed_by = InsurancePolicy.objects.filter(renews=obj).first()
    return render(
        request,
        "documents/renewal_policy.html",
        {
            "obj": obj,
            "form": form,
            "can_record": can_record,
            "earlier": chain,
            "renewed_by": renewed_by,
            "item": next((r for r in renewals.tracked() if r.key == ("policy", obj.pk)), None),
            "history": obj.history.select_related("history_user")[:20],
            "part_set": part_set,
            "line_set": line_set,
            "parts": obj.coverage_parts.all(),
            "lines": obj.coverage_lines.select_related("part"),
            "insurance_check": insurance.check(),
            "can_mail": policy.can(request.user, "mail.print"),
            "requirements_url": _requirements_url(request.user),
            # Owner 2026-12-13: what is covered at a glance, first on the page.
            "summary": insurance.summary_for_policy(obj),
            "summary_file_url": (
                reverse("document_detail", args=[obj.document_id]) if obj.document_id else ""
            ),
            **(_declarations_context(request, reading, got, policy=obj.pk) if can_record else {}),
        },
    )


@login_required
@require_POST
def declarations_read(request):
    """D199: keep the uploaded declarations page and read it when its scan is
    clean and AI is on; then the form again, prefilled for checking. Nothing
    is saved to a policy here."""
    policy.require(request.user, "renewals.record")
    from operations import declarations

    form = DeclarationsForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "Choose the declarations page (a PDF or an image).")
        return redirect(_back(form))
    target = _back(form)
    try:
        reading = declarations.upload(
            form.cleaned_data["file"], actor=request.user, request=request
        )
    except DocumentError as exc:
        messages.error(request, str(exc))
        return redirect(target)
    if reading.state == "read":
        messages.success(request, "Declarations page read. Check every value before you save.")
    else:
        messages.warning(request, reading.message)
    sep = "&" if "?" in target else "?"
    return redirect(f"{target}{sep}reading={reading.pk}")


def _back(form) -> str:
    """The form the upload came from: a policy's correction form, the next
    term of a policy, or a new policy (ids checked, anything else a 404)."""
    from django.urls import reverse

    data = form.cleaned_data if form.is_valid() else {}
    raw_policy = data.get("policy") or form.data.get("policy")
    raw_renews = data.get("renews") or form.data.get("renews")
    if raw_policy:
        if not str(raw_policy).isdigit():
            raise Http404
        obj = get_object_or_404(InsurancePolicy, pk=int(raw_policy))
        return reverse("renewal_policy", args=[obj.pk])
    url = reverse("renewal_policy_new")
    if raw_renews:
        if not str(raw_renews).isdigit():
            raise Http404
        obj = get_object_or_404(InsurancePolicy, pk=int(raw_renews))
        return f"{url}?renews={obj.pk}"
    return url


@login_required
def declarations_file(request, pk):
    """The uploaded declarations page, shown beside the form for checking:
    only to its uploader while they may record policies; else a 404."""
    from documents.attachments import serve
    from operations import declarations

    reading = declarations.for_user(pk, request.user)
    att = declarations.attachment(reading) if reading else None
    if att is None:
        raise Http404
    return serve(request, reading, att.pk, inline=True)


@login_required
def vendor_detail(request, pk):
    policy.require(request.user, "renewals.view")
    from operations.models import Vendor

    vendor = get_object_or_404(Vendor, pk=pk)
    added = add_document.from_request(request, "certificate")
    form = CertificateForm(request.POST or None, request.FILES or None)
    if added is not None:
        add_places.fill(form, added, "certificate")
    if request.method == "POST":
        policy.require(request.user, "renewals.record")
        if form.is_valid():
            data = form.cleaned_data
            try:
                with add_document.filing(added, actor=request.user, request=request) as step:
                    data["file"] = data["file"] or step.file
                    step.done(
                        renewals.record_vendor_certificate(
                            vendor, actor=request.user, request=request, **data
                        )
                    )
            except (renewals.RenewalError, DocumentError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Certificate recorded.")
                return redirect("renewal_vendor", pk=vendor.pk)
    return render(
        request,
        "documents/renewal_vendor.html",
        {
            "vendor": vendor,
            "form": form,
            "added": added,
            "certificates": VendorCertificate.objects.filter(vendor=vendor).select_related(
                "document", "recorded_by"
            ),
            "can_record": policy.can(request.user, "renewals.record"),
            "today": timezone.localdate(),
            "expires": renewals.vendor_coi_expiry(vendor),
            "item": next((r for r in renewals.tracked() if r.key == ("vendor", vendor.pk)), None),
        },
    )


def _terms_form(contract, data=None, files=None):
    terms = getattr(contract, "renewal_terms", None)
    initial = (
        {
            "renewal": terms.renewal,
            "notice_days": terms.notice_days,
            "renews_for_months": terms.renews_for_months,
        }
        if terms
        else {"renewal": RenewalType.MANUAL}
    )
    return TermsForm(data, files, initial=initial)


def _contract_page(request, contract, *, form=None, decision_form=None):
    return render(
        request,
        "documents/renewal_contract.html",
        {
            "contract": contract,
            "terms": getattr(contract, "renewal_terms", None),
            "form": form or _terms_form(contract),
            "decision_form": decision_form or DecisionForm(),
            "term": renewals.current_contract_term(contract),
            "decisions": contract.renewal_decisions.select_related("decided_by"),
            "can_record": policy.can(request.user, "renewals.record"),
            "can_decide": policy.can(request.user, "renewals.decide"),
        },
    )


@login_required
def contract_detail(request, pk):
    policy.require(request.user, "renewals.view")
    from operations.models import Contract

    contract = get_object_or_404(Contract.objects.select_related("vendor"), pk=pk)
    form = None
    if request.method == "POST":
        policy.require(request.user, "renewals.record")
        form = _terms_form(contract, request.POST, request.FILES)
        if form.is_valid():
            try:
                renewals.save_contract_terms(
                    contract, actor=request.user, request=request, **form.cleaned_data
                )
            except (renewals.RenewalError, DocumentError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Renewal terms saved.")
                return redirect("renewal_contract", pk=contract.pk)
    return _contract_page(request, contract, form=form)


@login_required
@require_POST
def contract_decide(request, pk):
    policy.require(request.user, "renewals.decide")
    from operations.models import Contract

    contract = get_object_or_404(Contract.objects.select_related("vendor"), pk=pk)
    form = DecisionForm(request.POST)
    if form.is_valid():
        try:
            renewals.decide_contract(
                contract, actor=request.user, request=request, **form.cleaned_data
            )
        except renewals.RenewalError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Decision recorded.")
            return redirect("renewal_contract", pk=contract.pk)
    return _contract_page(request, contract, decision_form=form)


@login_required
@require_POST
def renewal_set_aside(request):
    """WD-BOARD-001 (0.68.0): mark a due renewal handled, or snooze it."""
    policy.require(request.user, "renewals.record")
    import datetime

    try:
        kind = request.POST.get("kind", "")
        if kind not in (renewals.POLICY, renewals.VENDOR, renewals.CONTRACT):
            raise Http404
        object_id = int(request.POST.get("object_id") or "")
        deadline = datetime.date.fromisoformat(request.POST.get("deadline") or "")
        days = int(request.POST["days"]) if request.POST.get("days") else None
    except (ValueError, KeyError) as exc:
        raise Http404 from exc
    try:
        row = renewals.set_aside(
            kind,
            object_id,
            deadline,
            action=request.POST.get("action", ""),
            note=request.POST.get("note", ""),
            days=days,
            actor=request.user,
            request=request,
        )
    except renewals.RenewalError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Marked handled."
            if row.action == "handled"
            else f"Snoozed until {row.until:%b %-d}: it comes back to My items then.",
        )
    return redirect("renewals")
