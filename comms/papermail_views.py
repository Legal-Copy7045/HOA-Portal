"""Paper mail pages (D55): board and manager only (``mail.print``).

Every page checks the permission first and fetches mailings through their
scoped manager (owners' scope is always empty), so anyone else gets 403 or
404 on every URL, downloads included.
"""

from __future__ import annotations

import datetime
from urllib.parse import urlencode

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

from audit.services import record_event
from comms import mail_prices, paper_statements, papermail, statement_autosend
from comms.models import Mailing, MailingAudience, MailingKind, WindowStyle
from community.home_picker import HomeField
from core import policy
from core.money import format_cents
from documents.attachments import pdf_response
from documents.mail_attachment_forms import AttachmentFormMixin, received


class ComposeForm(AttachmentFormMixin):
    subject = forms.CharField(label='Subject (the "RE:" line)', max_length=200)
    body = forms.CharField(
        label="Letter",
        widget=forms.Textarea(attrs={"rows": 12}),
        max_length=papermail.MAX_BODY,
        help_text='"Dear ...:" and the signature are added for you.',
    )
    audience = forms.ChoiceField(
        label="Who gets it",
        choices=[
            ("paper", "Owners who get paper (not agreed to email notices)"),
            ("all", "Every owner, whatever they chose (for mailings that must go to all)"),
        ],
        widget=forms.RadioSelect,
        initial="paper",
    )
    # Picked by street address (D96); empty is every home.
    home = HomeField(
        label="Only one home",
        required=False,
        help_text="Leave empty for every home, or type part of one home's address.",
    )

    def __init__(self, *args, homes=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["home"].queryset = list(homes)


class SettingsForm(forms.Form):
    window = forms.ChoiceField(
        label="Window envelopes", choices=WindowStyle.choices, widget=forms.RadioSelect
    )
    address_left_in = forms.DecimalField(
        label="Recipient block: from the left edge (inches)", decimal_places=2
    )
    address_top_in = forms.DecimalField(
        label="Recipient block: from the top edge (inches)", decimal_places=2
    )
    return_left_in = forms.DecimalField(
        label="Return address (double window): from the left (inches)", decimal_places=2
    )
    return_top_in = forms.DecimalField(
        label="Return address (double window): from the top (inches)", decimal_places=2
    )
    envelope_shift_x_in = forms.DecimalField(
        label="Envelopes: move right by (inches, negative moves left)", decimal_places=2
    )
    envelope_shift_y_in = forms.DecimalField(
        label="Envelopes: move up by (inches, negative moves down)", decimal_places=2
    )
    label_shift_x_in = forms.DecimalField(label="Labels: move right by (inches)", decimal_places=2)
    label_shift_y_in = forms.DecimalField(label="Labels: move down by (inches)", decimal_places=2)
    duplex = forms.BooleanField(
        label="Print on both sides (saves paper)",
        required=False,
        help_text="A print-and-mail service prints both sides of the sheet; letters printed "
        "here each start on a front side.",
    )
    imb_enabled = forms.BooleanField(label="Print the tracking barcode", required=False)
    mailer_id = forms.CharField(label="USPS Mailer ID", max_length=9, required=False)
    barcode_id = forms.CharField(label="Barcode ID", max_length=2)
    service_type = forms.ChoiceField(label="Service Type ID", choices=papermail.SERVICE_TYPES)

    def __init__(self, *args, expense_lines=None, **kwargs):
        from comms import print_mail
        from operations.models import ExpenseCategory

        super().__init__(*args, **kwargs)
        lines = ExpenseCategory.objects.filter(active=True).order_by("code")
        for kind, label in print_mail.MAIL_TYPES.items():
            self.fields[f"line_{kind}"] = forms.ModelChoiceField(
                lines, label=label, required=False, empty_label="The postage line, if there is one"
            )
            self.initial.setdefault(f"line_{kind}", (expense_lines or {}).get(kind))

    def line_fields(self):
        return [self[name] for name in self.fields if name.startswith("line_")]

    def settings(self) -> dict:
        """``cleaned_data`` for ``papermail.save_settings``."""
        out = dict(self.cleaned_data)
        lines = {k: out.pop(k) for k in list(out) if k.startswith("line_")}
        out["expense_lines"] = {k.removeprefix("line_"): c.pk for k, c in lines.items() if c}
        return out


def _require(request):
    policy.require(request.user, "mail.print")


def _homes(user):
    from community.models import Lot, sorted_homes

    return sorted_homes(Lot.objects.for_user(user))


def _source(request, data) -> tuple[dict, object]:
    """(defaults, source object for the page) from meeting / budget /
    template ids, each fetched through its own scoping."""
    from governance.models import Meeting
    from ledger.models import Budget

    meeting_id = _int(data.get("meeting"))
    budget_id = _int(data.get("budget"))
    template = data.get("template") or ""
    if meeting_id:
        meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=meeting_id)
        if not papermail.legacy_meetings([meeting]):
            # 0.83.0: a meeting notice is drafted and approved once and goes
            # out by email and paper together; only a notice sent before
            # then is still prepared here by hand.
            raise papermail.PaperMailError(
                "Meeting notices are drafted on the meeting's page; once a board member "
                "approves, the emails and the paper letters go out together."
            )
        return papermail.source_defaults(meeting=meeting), meeting
    if budget_id:
        if not policy.can(request.user, "finance.view"):
            raise papermail.PaperMailError("Budgets are not open to you.")
        budget = get_object_or_404(Budget, pk=budget_id)
        stage = data.get("stage") or "proposed"
        if (budget, stage) not in papermail.legacy_budget_notices([budget]):
            raise papermail.PaperMailError(
                "Budget notices are drafted on the budget's page; once a board member "
                "approves, the emails and the paper letters go out together."
            )
        return papermail.source_defaults(budget=budget, stage=stage), budget
    if data.get("notice") == "insurance_lapse":
        # D205 (§ 5312(c)): the letter to every owner while the association's
        # required insurance is not in force; a draft to check and change.
        from documents.services import insurance_lapse_letter

        if not policy.can(request.user, "renewals.view"):
            raise papermail.PaperMailError("Insurance is not open to you.")
        letter = insurance_lapse_letter()
        if letter is None:
            raise papermail.PaperMailError("The association's required insurance is in force.")
        return {**papermail.source_defaults(), **letter}, None
    if template:
        # Delinquency notices go only from the home's collection case, one
        # home at a time ("Also prepare a paper copy", WT-006), never to a
        # group of homes from here.
        raise papermail.PaperMailError(
            "Delinquency notices are prepared from the home's collection case "
            "(Finance, Collections), one home at a time."
        )
    return papermail.source_defaults(), None


def _int(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


@login_required
def paper_mail(request):
    """Who gets paper now, the ways to start a mailing, and the mailings."""
    _require(request)
    from governance.models import Meeting
    from ledger.models import Budget

    groups = papermail.who_gets_paper()
    mailings = list(Mailing.objects.for_user(request.user)[:50])
    events = {}
    if mailings:
        from comms.models import MailingEvent

        events = {
            e.mailing_id: e
            for e in MailingEvent.objects.for_user(request.user).filter(
                mailing__in=[m.pk for m in mailings]
            )
        }
    from comms import combine

    carried = combine.holders(mailings)
    for m in mailings:
        m.closing = events.get(m.pk)
        # D-COMBINE: the combined mailing carrying it, and whether it can be ticked.
        m.carried_by = carried.get(m.pk)
        # Certified mail and delinquency notices always go alone (no query);
        # anything else the preview refuses is listed there with the reason.
        m.can_combine = (
            m.closing is None
            and m.carried_by is None
            and not combine.is_combined(m)
            and not papermail.certified(m)
            and not papermail.encloses_statement(m)
        )
    meetings = (
        Meeting.objects.for_user(request.user)
        .exclude(kind="executive")
        .filter(status="scheduled", starts_at__gte=timezone.now() - datetime.timedelta(days=1))
        .order_by("starts_at")
    )
    statements = paper_statements.status()
    return render(
        request,
        "comms/paper_mail.html",
        {
            "groups": groups,
            "counts": papermail.counts(groups),
            "mailings": mailings,
            "can_combine": sum(1 for m in mailings if m.can_combine) >= 2,
            # Only notices sent before 0.83.0 whose paper is still to
            # prepare (owner 2026-12-07); none left, no option.
            "meetings": papermail.legacy_meetings(meetings),
            "budget_notices": (
                papermail.legacy_budget_notices(Budget.objects.all()[:5])
                if policy.can(request.user, "finance.view")
                else []
            ),
            "homes": _homes(request.user),
            "settings": papermail.settings(),
            "bounced": _bounced(),
            "statements": statements,
            "auto": statement_autosend.panel(
                any(m.closing is None and m.kind == "statement" for m in mailings),
                (statements or {}).get("batch"),
            ),
        },
    )


def _bounced() -> list[dict]:
    """Official notices that bounced (D74): one row per home, with the
    letter's link. Only while bounce tracking is on."""
    from comms import bounces

    if not bounces.feature_on():
        return []
    return [{"copy": c, "url": bounces.paper_url(c.lot)} for c in bounces.paper_copies_needed()]


@login_required
@require_POST
def paper_mail_statements(request):
    """Prepare this period's paper statements (0.55)."""
    _require(request)
    try:
        mailing = paper_statements.prepare(actor=request.user, request=request)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("paper_mail") + "#statements")
    messages.success(
        request,
        f"Paper statements prepared: {mailing.letters_count} statement(s). Print them below.",
    )
    return redirect("paper_mail_detail", pk=mailing.pk)


@login_required
def paper_mail_new(request):
    _require(request)
    data = request.POST if request.method == "POST" else request.GET
    try:
        defaults, source = _source(request, data)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail")
    homes = _homes(request.user)
    lapse_notice = data.get("notice") == "insurance_lapse"
    preview = preview_at = None
    takes = papermail.takes_attachment(defaults["kind"])
    if request.method == "POST":
        posted, problem = received(request) if takes else (request.POST, "")
        form = ComposeForm(posted, homes=homes, user=request.user, problem=problem, takes=takes)
        if (
            form.is_valid()
            and lapse_notice
            and (form.cleaned_data["audience"] != "all" or form.cleaned_data["home"])
        ):
            # Owner decision (C-2/E-1 of the 0.91.0 review): the § 5312(c)
            # notice always goes to every owner, whatever they chose.
            form.add_error(
                None,
                "The insurance notice (§ 5312(c)) goes to every owner: choose "
                '"Every owner" and leave "Only one home" empty.',
            )
        if form.is_valid():
            everyone = form.cleaned_data["audience"] == "all"
            home = form.cleaned_data["home"]
            lot_id = home.pk if home else None
            args = {
                "actor": request.user,
                "defaults": defaults,
                "subject": form.cleaned_data["subject"],
                "body": form.cleaned_data["body"],
                "everyone": everyone,
                "lot_id": lot_id,
                "attachment": form.cleaned_data.get("attachment"),
            }
            try:
                if request.POST.get("step") == "create":
                    # One transaction (E-1): the mailing and its record as the
                    # notice land together or not at all.
                    with transaction.atomic():
                        mailing = papermail.create_mailing(request=request, **args)
                        if lapse_notice:
                            # D205 (§ 5312(c)): this mailing is the notice; the
                            # board's task closes once it is marked mailed.
                            from documents.services import record_insurance_lapse_mailing

                            record_insurance_lapse_mailing(
                                mailing.pk, actor=request.user, request=request
                            )
                    messages.success(
                        request,
                        f"Mailing prepared: {mailing.letters_count} letter(s). Print them below.",
                    )
                    return redirect("paper_mail_detail", pk=mailing.pk)
                if request.POST.get("step") == "preview_pdf":
                    # The letters as they would print, to review (owner
                    # 2026-11-30); opens in a new tab, nothing is recorded.
                    data, _pages = papermail.preview_pdf(**args)
                    response = pdf_response(data, "paper-mail-preview.pdf")
                    response["Content-Disposition"] = 'inline; filename="paper-mail-preview.pdf"'
                    return response
                preview = papermail.preview(**args)
                preview_at = timezone.localtime()
            except papermail.PaperMailError as exc:
                form.add_error(None, str(exc))
    else:
        initial = {"subject": defaults.get("subject", ""), "body": defaults.get("body", "")}
        if data.get("everyone") == "1" or lapse_notice:
            initial["audience"] = "all"
        if _int(data.get("home")):
            initial["home"] = _int(data.get("home"))
        form = ComposeForm(initial=initial, homes=homes, user=request.user, takes=takes)
    return render(
        request,
        "comms/paper_mail_new.html",
        {
            "form": form,
            "defaults": defaults,
            "source": source,
            "kind_label": MailingKind(defaults["kind"]).label,
            "placeholders": papermail.placeholders_for(defaults["kind"]),
            "preview": preview,
            "preview_at": preview_at,
            # Preview lands on the preview (owner's report: the page reloaded
            # at the top, so a new preview looked like nothing happened).
            "preview_action": request.get_full_path() + "#preview",
            # Prepare names the address without the fragment, so the mailing's
            # page (which has its own #preview) opens at its top after a preview.
            "create_action": request.get_full_path(),
            "hidden": {
                k: data.get(k)
                for k in ("meeting", "budget", "stage", "template", "notice")
                if data.get(k)
            },
        },
        status=400 if form.errors else 200,
    )


@login_required
def paper_mail_combine(request):
    """D-COMBINE (owner 2026-12-12): the ticked mailings in one envelope per
    home. GET shows which documents go in each envelope and the postage
    before and after; POST prepares the combined mailing, which is then
    printed or sent like any mailing."""
    from comms import combine

    _require(request)
    data = request.POST if request.method == "POST" else request.GET
    ids = sorted({n for n in (_int(x) for x in data.getlist("m")) if n})[:30]
    mailings = list(Mailing.objects.for_user(request.user).filter(pk__in=ids))
    if request.method == "POST":
        try:
            combined = combine.create(mailings, actor=request.user, request=request)
        except (combine.CombineError, papermail.PaperMailError) as exc:
            messages.error(request, str(exc))
            query = "&".join(f"m={m.pk}" for m in mailings)
            return redirect(reverse("paper_mail_combine") + (f"?{query}" if query else ""))
        messages.success(
            request,
            f"Combined mailing prepared: {combined.letters_count} "
            f"envelope{'s' if combined.letters_count != 1 else ''}. Send or print it here.",
        )
        return redirect("paper_mail_detail", pk=combined.pk)
    if len(mailings) < 2:
        messages.error(request, "Check at least two mailings to combine.")
        return redirect(reverse("paper_mail") + "#mailings")
    from comms import print_mail

    try:
        combo = combine.plan(mailings)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("paper_mail") + "#mailings")
    return render(
        request,
        "comms/paper_mail_combine.html",
        {
            "combo": combo,
            "max_sheets": combine.MAX_SHEETS,
            "address_sheet": print_mail.adds_page(),
            "ready": len(combo.mailings) >= 2 and bool(combo.shared),
        },
    )


def _mailing(request, pk) -> Mailing:
    _require(request)
    return get_object_or_404(Mailing.objects.for_user(request.user), pk=pk)


@login_required
def paper_mail_detail(request, pk):
    mailing = _mailing(request, pk)
    from comms import combine
    from comms.models import MailPiece

    closing = papermail.closing_event(mailing)
    attachment = papermail.attachment_of(mailing)
    letters = papermail._letters(mailing)
    statements = mailing.kind == MailingKind.STATEMENT
    combined = None
    if combine.is_combined(mailing):
        found = combine.parts(mailing)
        combined = {
            "parts": [{"m": p, "closing": papermail.closing_event(p)} for p in found],
            "envelopes": combine.envelope_rows(mailing),
            "alone": sum(p.letters_count for p in found),
        }
    first = (
        papermail.rendered_text(mailing, letters[0])
        if letters and not statements and combined is None and not papermail.goes_alone(mailing)
        else None
    )
    # A mailing that goes in a combined mailing is sent and marked there.
    carried_by = combine.holder(mailing)
    meeting_title = (
        papermail.meeting_titles([mailing.meeting_id]).get(mailing.meeting_id)
        if mailing.meeting_id
        else None
    )
    from comms import usps_tracking

    tracking = None
    if usps_tracking.feature_on(request):
        tracking = usps_tracking.mailing_tracking(mailing, letters)
    from comms import owner_comms

    # The owner notice these letters carry (owner 2026-12-07).
    communication = owner_comms.for_mailing(mailing)
    return render(
        request,
        "comms/paper_mail_detail.html",
        {
            "communication": communication,
            "communication_title": owner_comms.title(communication) if communication else "",
            "communication_over": owner_comms.over(communication)
            if communication and closing is None
            else "",
            # D-PAPERFEE: the board's paper fee on these letters (expected
            # before mailing, charged after).
            "paper_fee": _paper_fee_context(mailing, closing),
            "service": None if carried_by else _service_context(request, mailing, closing),
            "carried_by": carried_by,
            # D-RIGHT-HOME: letters whose people sold or left the home they name.
            "wrong_home": [_wrong_home(x) for x in letters if x["left_home"]]
            if not closing
            else [],
            "left_behind": _left_behind(mailing, closing),
            "combined": combined,
            "tracking": tracking,
            "sorted_meaning": usps_tracking.SORTED_MEANING,
            "m": mailing,
            "closing": closing,
            "first": first,
            "meeting_title": meeting_title,
            "audience_label": MailingAudience(mailing.audience).label,
            "kind_label": MailingKind(mailing.kind).label,
            "settings": papermail.settings(),
            "pieces": MailPiece.objects.for_user(request.user).filter(mailing=mailing).count(),
            "today": timezone.localdate().isoformat(),
            # Paper statements (0.55): the homes in the batch, not a letter.
            "statement_letters": letters if statements else None,
            # Owner 2026-12-02: each letter prints with an enclosure after it.
            "attachment": attachment,
            "enclosure": papermail.carries_enclosure(mailing)
            and attachment is None
            and not papermail.statement_alone(mailing)
            and not statements
            and combined is None,
            "statement_period": paper_statements.label_of(mailing.statement_period)
            if statements
            else "",
        },
    )


@login_required
def paper_mail_letters(request, pk):
    mailing = _mailing(request, pk)
    first_only = request.GET.get("first") == "1"
    duplex = request.GET.get("duplex") == "1"
    only = None
    if request.GET.get("skipped") == "1":
        # The letters the print-and-mail service did not take (owner 2026-12-04).
        from comms import print_mail

        skipped = print_mail.skipped_letters(mailing)
        only = {x["index"] for x in skipped if not x["done"]}
        if skipped and not only:
            messages.info(request, "Every letter the service did not take is dealt with.")
            return redirect("paper_mail_detail", pk=mailing.pk)
        if not only:
            messages.info(request, "The service took every letter of this mailing.")
            return redirect("paper_mail_detail", pk=mailing.pk)
    try:
        data, pages = papermail.letters_pdf(
            mailing, duplex=duplex, first_only=first_only, only=only
        )
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail_detail", pk=mailing.pk)
    papermail.audit_printed(
        mailing,
        actor=request.user,
        request=request,
        fmt="letter_preview" if first_only else ("letters_skipped" if only else "letters"),
        pages=pages,
    )
    suffix = "-not-sent" if only else ""
    return pdf_response(data, f"paper-mail-{mailing.pk}-letters{suffix}.pdf")


@login_required
def paper_mail_envelopes(request, pk):
    mailing = _mailing(request, pk)
    try:
        data, pages = papermail.envelopes_pdf(mailing)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail_detail", pk=mailing.pk)
    papermail.audit_printed(
        mailing, actor=request.user, request=request, fmt="envelopes", pages=pages
    )
    return pdf_response(data, f"paper-mail-{mailing.pk}-envelopes.pdf")


@login_required
def paper_mail_labels(request, pk):
    mailing = _mailing(request, pk)
    try:
        data, pages = papermail.labels_pdf(mailing, start=_int(request.GET.get("start")) or 1)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail_detail", pk=mailing.pk)
    papermail.audit_printed(mailing, actor=request.user, request=request, fmt="labels", pages=pages)
    return pdf_response(data, f"paper-mail-{mailing.pk}-labels.pdf")


@login_required
@require_POST
def paper_mail_mark(request, pk):
    mailing = _mailing(request, pk)
    discard = request.POST.get("discard") == "1"
    mailed_on = None
    if not discard:
        try:
            mailed_on = datetime.date.fromisoformat(request.POST.get("mailed_on", ""))
        except ValueError:
            messages.error(request, "Enter the date it was mailed.")
            return redirect("paper_mail_detail", pk=mailing.pk)
    try:
        papermail.record_mailed(
            mailing, actor=request.user, mailed_on=mailed_on, discard=discard, request=request
        )
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, "Marked as not sent." if discard else "Marked as mailed. Thank you."
        )
    return redirect("paper_mail_detail", pk=mailing.pk)


@login_required
@require_POST
def paper_mail_held_mailed(request, pk):
    """A statement held back from its batch (D-ONE-SHEET) was mailed by hand."""
    mailing = _mailing(request, pk)
    from comms import print_mail
    from comms.models import HeldStatement
    from core.scoping import system_access

    with system_access("a statement held back"):
        held = get_object_or_404(
            HeldStatement.objects.filter(provider_mailing__mailing=mailing),
            pk=_int(request.POST.get("held")) or 0,
        )
    try:
        not_needed = request.POST.get("not_needed") == "1"
        not_charged = print_mail.mark_held_mailed(
            held, actor=request.user, request=request, not_needed=not_needed
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Recorded: this statement isn't mailed. It leaves My items."
            if not_needed
            else "Marked as mailed by hand. It leaves My items.",
        )
        if not_charged:
            messages.warning(
                request,
                f"The paper fee this letter to {held.lot.label} names could not be charged. "
                "A board member can add it on the home's account.",
            )
    return redirect(reverse("paper_mail_detail", args=[mailing.pk]) + "#service")


@login_required
@require_POST
def paper_mail_piece_checked(request, pk):
    """USPS tracking (D60): the address of a letter with no scan was checked."""
    mailing = _mailing(request, pk)
    from comms import usps_tracking
    from comms.models import MailPiece

    piece = get_object_or_404(
        MailPiece.objects.for_user(request.user).filter(mailing=mailing),
        pk=_int(request.POST.get("piece")) or 0,
    )
    try:
        usps_tracking.mark_checked(piece, actor=request.user, request=request)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Marked as checked. It leaves My items.")
    return redirect(reverse("paper_mail_detail", args=[mailing.pk]) + "#tracking")


_SETTING_FIELDS = tuple(SettingsForm.base_fields)


@login_required
def paper_mail_settings(request):
    _require(request)
    current = papermail.settings()
    if request.method == "POST":
        form = SettingsForm(request.POST)
        if form.is_valid():
            try:
                papermail.save_settings(actor=request.user, request=request, **form.settings())
            except papermail.PaperMailError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Paper mail settings saved.")
                return redirect("paper_mail_settings")
    else:
        form = SettingsForm(
            initial={f: getattr(current, f) for f in _SETTING_FIELDS},
            expense_lines=current.expense_lines,
        )
    return render(
        request,
        "comms/paper_mail_settings.html",
        {
            "form": form,
            "current": current,
            "service_types": papermail.SERVICE_TYPES,
            "usps": _usps_status(request),
            "stid_url": papermail.STID_URL,
        },
        status=400 if form.errors else 200,
    )


def _usps_status(request) -> dict | None:
    from comms import usps_tracking

    if not usps_tracking.feature_on(request):
        return None
    return usps_tracking.setup_status()


@login_required
def paper_mail_test(request):
    _require(request)
    kind = request.GET.get("kind", "letter")
    try:
        data = papermail.test_pdf(kind)
    except papermail.PaperMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail_settings")
    return pdf_response(
        data, f"alignment-test-{kind if kind in ('envelope', 'labels') else 'letter'}.pdf"
    )


# --- The print-and-mail service (D155) ---------------------------------------------


def _wrong_home(letter: dict) -> str:
    from comms import print_mail

    return print_mail._address_problem(letter)


def _left_behind(mailing, closing) -> dict | None:
    """The failed send that may have left a letter with a service, for the
    page of a board that has since chosen to print, or another service."""
    from comms import service_send

    found = service_send.to_check(mailing) if closing is None else None
    return service_send.status(found["send"]) if found is not None else None


def _service_context(request, mailing, closing) -> dict | None:
    """What the mailing page shows about the service (PostGrid, DocuPost or
    Click2Mail): the send form while the
    mailing is open, the letters' status once sent; None with the feature off."""
    from comms import print_mail, service_send
    from comms.models import ProviderSettlement
    from core.scoping import system_access
    from operations import use_charges

    if not print_mail.feature_on(request):
        return None
    sent = print_mail.provider_mailing(mailing)
    letter = print_mail.case_letter(mailing)
    # A mailing already sent stays with the service that sent it.
    which = sent.provider if sent else print_mail.provider()
    if which == print_mail.SELF:
        return None
    ok, problem = print_mail.configured(which)
    settlement = None
    if sent is not None and sent.provider == print_mail.DOCUPOST:
        with system_access("service settlement"):
            settlement = ProviderSettlement.objects.filter(provider_mailing=sent).first()
    skipped = print_mail.skipped_letters(mailing) if sent else []
    out = {
        "sent": sent,
        "charged": use_charges.outcome(sent.invoice) if sent else None,  # D-USE-CHARGES
        "none_sent": sent is not None and print_mail.none_sent(mailing),
        # Statements DocuPost refused beside ones looked up: the mailing stays open.
        "none_went": settlement is not None
        and print_mail.partial_ok(mailing)
        and print_mail.none_went(sent),
        "settlement": settlement,
        "rows": (rows := print_mail.piece_rows(sent) if sent else []),
        "uncertain": any(r.get("uncertain") and not r["checked"] for r in rows),
        "looked_up": any(r.get("uncertain") and r["checked"] for r in rows),
        # Send pressed: the worker's progress, then its result (owner 2026-12-04).
        "send": service_send.panel(mailing),
        # Letters the service did not take: printed by hand (owner 2026-12-04).
        "skipped": skipped,
        "unmailed": sum(not x["done"] for x in skipped),
        "all_or_nothing": print_mail.ALL_OR_NOTHING,
        "statements": print_mail.carries_statement(mailing),  # each is checked (D-ONE-SHEET)
        # D-COMBINE: the estimate counts each envelope's pages.
        "combined": mailing.kind == MailingKind.COMBINED,
        "provider": which,
        "name": print_mail.provider_name(which),
        "docupost": which == print_mail.DOCUPOST,
        "test_mode": print_mail.test_mode(which),
        "configured": ok,
        "problem": problem,
        "balance": print_mail.balance_summary() if which == print_mail.DOCUPOST else None,
        "case_letter": letter,
        # A text-only service cannot carry what goes with each letter (a
        # statement): said before anyone tries (owner 2026-12-04).
        "refused": ""
        if sent is not None
        or print_mail.takes_enclosures(which)
        or not papermail.carries_enclosure(mailing)
        else print_mail.ENCLOSURE_REFUSED.format(name=print_mail.provider_name(which)),
    }
    if sent is None and closing is None and not out["refused"]:
        from operations import authorize
        from operations.models import ExpenseCategory

        # The return receipt as the sender chose it when preparing (0.71.0).
        asked = "1" if papermail.receipt_wanted(mailing) else "0"
        receipt = request.GET.get("receipt", asked) == "1"
        # Both sides unless the board switched it off (D180).
        both = "1" if print_mail.double_sided_default() else "0"
        double_sided = request.GET.get("double_sided", both) == "1"
        the_plan = print_mail.plan(mailing, receipt=receipt)
        attachment = papermail.attachment_of(mailing)
        out.update(
            {
                "plan": the_plan,
                "attachment_pages": attachment.pages if attachment is not None else 0,
                "enters_invoice": print_mail.enters_invoice(which),
                "authorizes": authorize.would_authorize(request.user, the_plan.total_cents),
                "receipt": receipt,
                "double_sided": double_sided,
                "categories": ExpenseCategory.objects.filter(active=True).order_by("code"),
                "default_category": print_mail.default_category(print_mail.mail_type(mailing)),
            }
        )
        # DocuPost: the exact price, asked only when the person asks for it
        # ("Get DocuPost's price"), never on every page view.
        if which == print_mail.DOCUPOST and ok and request.GET.get("quote") == "1":
            try:
                out["quote"] = print_mail.quote(mailing, receipt=receipt, double_sided=double_sided)
            except print_mail.PrintMailError as exc:
                out["quote_problem"] = str(exc)
        if letter is not None:
            from ledger import collection_costs

            out["charge_note"] = collection_costs.explanation()
    return out


@login_required
@require_POST
def paper_mail_send(request, pk):
    """Send a prepared mailing through the board's service (board or manager).
    The refusals come at once; the letters go from the background worker and
    the page follows them (owner 2026-12-04, comms/service_send.py)."""
    from comms import print_mail, service_send
    from operations.models import ExpenseCategory

    mailing = _mailing(request, pk)
    category = None
    raw = _int(request.POST.get("category"))
    if raw:
        category = ExpenseCategory.objects.filter(active=True, pk=raw).first()
        if category is None:
            messages.error(request, "Choose an expense line from the list.")
            return redirect("paper_mail_detail", pk=mailing.pk)
    try:
        _send, created = service_send.queue(
            mailing,
            actor=request.user,
            category=category,
            receipt=request.POST.get("receipt") == "1",
            double_sided=request.POST.get("double_sided") == "1",
            quoted_cents=_int(request.POST.get("quoted_cents")),
            request=request,
        )
    except print_mail.PrintMailError as exc:
        messages.error(request, str(exc))
        return redirect("paper_mail_detail", pk=mailing.pk)
    if not created:
        messages.info(request, "This mailing is already being sent: follow it below.")
    return redirect(reverse("paper_mail_detail", args=[mailing.pk]) + "#service")


@login_required
def paper_mail_send_status(request, pk):
    """The send's status panel alone, polled by the mailing's page while the
    worker sends (a page reload shows the same without JavaScript)."""
    from comms import service_send

    mailing = _mailing(request, pk)
    from comms import print_mail

    if not print_mail.feature_on(request):
        raise Http404
    send = service_send.panel(mailing)
    if send is None:
        raise Http404
    return render(request, "comms/_service_send.html", {"m": mailing, "send": send})


@login_required
@require_POST
def paper_mail_service_checked(request, pk):
    """A letter USPS returned: the address was checked (ends its My item). Or,
    after a failed send, the service's dashboard was."""
    from comms import print_mail, service_send
    from comms.models import ProviderPiece

    mailing = _mailing(request, pk)
    if request.POST.get("dashboard") == "1":
        try:
            service_send.mark_checked(
                mailing,
                actor=request.user,
                request=request,
                send_id=_int(request.POST.get("send")) or 0,
            )
        except print_mail.PrintMailError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Recorded. The mailing can be sent again.")
        return redirect(reverse("paper_mail_detail", args=[mailing.pk]) + "#service")
    sent = print_mail.provider_mailing(mailing)
    if sent is None:
        raise Http404
    piece = get_object_or_404(
        ProviderPiece.objects.for_user(request.user).filter(provider_mailing=sent),
        pk=_int(request.POST.get("piece")) or 0,
    )
    by_hand = print_mail.completes_notice(piece)
    try:
        print_mail.mark_checked(piece, actor=request.user, request=request)
    except print_mail.PrintMailError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Recorded that you looked this letter up."
            if print_mail.unconfirmed(piece)
            else "Recorded that you mailed this letter yourself."
            if by_hand
            else "Recorded that the address was checked.",
        )
    return redirect(reverse("paper_mail_detail", args=[mailing.pk]) + "#service")


# --- Choosing the print-and-mail service (owner 2026-11-30) ------------------------------


@login_required
def print_mail_choice(request):
    """ "Print and mail service": the board picks print-and-mail-it-yourself,
    PostGrid, DocuPost or Click2Mail from one comparison matrix (a column per
    option, comms/print_mail_providers.py), with each service's set-up state on
    this portal. The manager and the auditor read it; owners never see it."""
    from comms import print_mail
    from comms import print_mail_providers as choices

    user = request.user
    roles = policy.roles_for(user)
    if not (policy.can(user, "mail.print") or policy.AUDITOR in roles.groups):
        raise Http404
    can_choose = policy.can(user, "community.manage_rules")
    if request.method == "POST":
        if not can_choose:
            raise PermissionDenied
        chosen = (request.POST.get("provider") or "").strip()
        if chosen not in choices.SELECTABLE:
            messages.error(request, "Choose one of the services that can be selected.")
            return redirect("print_mail_choice")
        from community import services as community

        try:
            community.set_rule(
                key="print_mail.provider",
                value=chosen,
                notes="Chosen on Print and mail service.",
                actor=user,
                request=request,
            )
        except community.CommunityError as exc:
            messages.error(request, str(exc))
            return redirect("print_mail_choice")
        record_event(
            "mailing.service_chosen", actor=user, request=request, metadata={"provider": chosen}
        )
        how = "printed here" if chosen == "self" else f"through {choices.BY_KEY[chosen].name}"
        messages.success(
            request,
            f"Paper mail is now sent {how}. Letters already sent are still followed with the "
            "service that sent them.",
        )
        return redirect("print_mail_choice")
    current = print_mail.provider()
    can_keys = policy.can(user, "system.manage_keys")
    columns = []
    states = {}
    for c in choices.CHOICES:
        state, words = "", "Nothing to set up"
        if c.credential:
            state, words = _service_state(c.key)
            states[c.key] = state
        columns.append(
            {
                "c": c,
                "current": c.key == current,
                "state": state,
                "state_words": words,
                # A chip is one short line (0.91.0 walk: the long words spilled out of their
                # column); the rest of the words follow it as plain text.
                "state_chip": _STATE_CHIP.get(state, words),
                "state_more": words.split(": ", 1)[1]
                if ": " in words
                else words.partition(" (")[2].rstrip(")"),
                "keys_url": reverse("keys_service", args=[c.credential])
                if (c.credential and can_keys)
                else "",
            }
        )
    now = mail_prices.current()
    prices = {
        "letter": mail_prices.to_cents(now[mail_prices.LETTER]),
        "certified": mail_prices.to_cents(now[mail_prices.CERTIFIED]),
        "receipt": mail_prices.to_cents(now[mail_prices.RECEIPT]),
    }
    rows = choices.matrix(prices)
    # The same cells by column, for the phone layout (one card per option).
    for i, column in enumerate(columns):
        column["cells"] = [{"label": row["label"], **row["cells"][i]} for row in rows]
    return render(
        request,
        "comms/print_mail_choice.html",
        {
            "columns": columns,
            "rows": rows,
            "current": current,
            "current_name": choices.BY_KEY[current].name,
            "recommendation": choices.recommendation(states, current),
            "last_reviewed": choices.LAST_REVIEWED,
            "can_choose": can_choose,
            "feature_on": print_mail.feature_on(request),
            "mail_prices": mail_prices.page(),
        },
    )


@login_required
@require_POST
def mail_prices_set(request):
    """The board says what PostGrid charges, from one of its invoices (D-MAIL-PRICES)."""
    policy.require(request.user, "community.manage_rules")
    try:
        prices = {k: mail_prices.read(request.POST.get(k, "")) for k in mail_prices.KEYS}
        mail_prices.approve(prices, actor=request.user, request=request)
    except mail_prices.MailPriceError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "PostGrid's prices saved. Mailings from now on use them.")
    return redirect(reverse("print_mail_choice") + "#prices")


_STATE_CHIP = {"none": "Not set up", "test": "Test mode", "live": "Live", "set": "Set up"}


def _service_state(which: str) -> tuple[str, str]:
    """(state, words) of a service's sign-in on this portal: "none" (Not set
    up), "test" (Test mode), "live" (Live) or "set" (DocuPost before its
    first letter: Sandbox Mode is switched in DocuPost)."""
    from comms import print_mail

    ok, _problem = print_mail.configured(which)
    if not ok:
        return "none", "Not set up"
    test = print_mail.test_mode(which)
    if test is None:
        return "set", "Set up (Sandbox Mode is shown after the first letter)"
    if test:
        return "test", "Test mode: nothing is mailed"
    return "live", "Live: real letters are mailed"


# --- PostGrid's monthly bill (owner 2026-11-30) ------------------------------------------


@login_required
def postgrid_bill(request):
    """ "PostGrid's monthly bill": enter a bill of PostGrid's (its number, dates
    and total) and the mailings on it; the difference from their estimates is
    one more PostGrid invoice for the normal approval (D-POSTGRID-BILLS,
    comms/postgrid_trueup.py). Board
    and manager; owners, the auditor and the sysadmin never see it."""
    from comms import postgrid_trueup as trueup
    from comms.models import PostGridTrueUp
    from core.money import parse_cents
    from core.scoping import system_access

    user = request.user
    if not (policy.can(user, "mail.print") and policy.can(user, "invoice.enter")):
        raise Http404
    if request.method == "POST":
        action = request.POST.get("action") or "record"
        try:
            if action == "reverse":
                with system_access("postgrid true-up"):
                    row = get_object_or_404(PostGridTrueUp, pk=_int(request.POST.get("row")) or 0)
                trueup.reverse(
                    row, reason=request.POST.get("reason", ""), actor=user, request=request
                )
                messages.success(request, f"The bill for {trueup.label(row)} can be entered again.")
            elif action == "read":
                return _postgrid_read(request)
            elif action == "again":
                _postgrid_again(request)
            else:
                dates = _postgrid_dates(request.POST)
                if dates is None:
                    raise trueup.TrueUpError(
                        "Enter the first and the last day PostGrid's bill covers."
                    )
                try:
                    cents = parse_cents(request.POST.get("bill", ""))
                except ValueError as exc:
                    raise trueup.TrueUpError("Enter PostGrid's bill total, e.g. 41.25.") from exc
                row = _postgrid_record(request, dates, cents)
                if row.invoice_id:
                    messages.success(
                        request,
                        f"The difference, {format_cents(row.difference_cents)}, is entered as "
                        "PostGrid's invoice"
                        + (
                            ", within the board's tolerance."
                            if row.invoice.state == "approved"
                            else " for approval."
                        ),
                    )
                elif row.difference_cents < 0 and row.journal_entry_id:
                    messages.success(
                        request,
                        f"PostGrid billed {format_cents(-row.difference_cents)} less than the "
                        "estimates: an adjusting journal entry for the difference is prepared and "
                        "waits for a second board member. Pay PostGrid's bill amount.",
                    )
                elif row.difference_cents < 0:
                    messages.warning(
                        request,
                        f"PostGrid billed {format_cents(-row.difference_cents)} less than the "
                        f"estimates. {row.journal_problem}",
                    )
                else:
                    messages.success(request, "PostGrid's bill matches the estimates.")
        except trueup.TrueUpError as exc:
            messages.error(request, str(exc))
            if action == "record" and _postgrid_dates(request.POST):
                # What was typed and checked stays, to be corrected.
                return _postgrid_page(request, request.POST, status=400)
        # A bill still open stays on the page.
        kept = _postgrid_reading(request.POST.get("reading"), user)
        if kept:
            shown = {k: request.POST.get(k) or "" for k in ("starts_on", "ends_on")}
            query = urlencode({"reading": kept.pk, **shown})
            return redirect(f"{reverse('postgrid_bill')}?{query}")
        return redirect("postgrid_bill")
    return _postgrid_page(request, request.GET)


def _postgrid_page(request, data, *, status=200):
    """The page for the dates and the uploaded bill in ``data`` (the address);
    a refused form shows its mailings, number and total as they were."""
    from comms import postgrid_trueup as trueup
    from operations import bills

    user, today = request.user, timezone.localdate()
    default_month = trueup.first_of(today.replace(day=1) - datetime.timedelta(days=1))
    # A PDF bill the portal read (D-SERVICE-INVOICES): its month and total to check.
    reading, bill = _postgrid_reading(data.get("reading"), user), None
    if reading:
        bill = bills.bill_of(reading)
    dates = _postgrid_dates(data)
    if dates is None and bill and bill.period_start and bill.period_end:
        dates = (bill.period_start, bill.period_end)
    starts_on, ends_on = dates or trueup.month_dates(default_month)
    pieces = [
        {
            "piece": p,
            "on": p.key in data.getlist("piece")
            if data.get("listed")
            else trueup.on_bill(p, starts_on, ends_on),
        }
        for p in trueup.open_pieces()
    ]
    total = f"{bill.total_cents / 100:.2f}" if bill and bill.total_cents else ""
    return render(
        request,
        "comms/postgrid_bill.html",
        {
            "starts_on": starts_on,
            "ends_on": ends_on,
            "dates": trueup.span(starts_on, ends_on),
            "bill_dates": trueup.span(bill.period_start, bill.period_end)
            if bill and bill.period_start and bill.period_end
            else "",
            "pieces": pieces,
            "estimate_cents": sum(p["piece"].cents for p in pieces if p["on"]),
            "not_billed": trueup.not_billed(),
            "rows": trueup.history(),
            "today": today,
            "reading": reading,
            "bill": bill,
            "total_text": data.get("bill", total),
            "number": data.get("number", bill.invoice_number if bill else ""),
            **_postgrid_context(reading, bill, user),
        },
        status=status,
    )


def _postgrid_dates(data):
    """The bill's first and last day from a form or an address, or a whole
    ``month``; None when they are missing or not dates."""
    from comms import postgrid_trueup as trueup

    first, last, month = (data.get(k) or "" for k in ("starts_on", "ends_on", "month"))
    try:
        if first or last:
            dates = datetime.date.fromisoformat(first), datetime.date.fromisoformat(last)
        else:
            dates = trueup.month_dates(datetime.date.fromisoformat(f"{month}-01"))
    except (ValueError, OverflowError):
        return None
    # A mistyped year: nothing near the ends of the calendar, where days can't be counted.
    return dates if all(2000 <= d.year < 2200 for d in dates) else None


def _postgrid_reading(raw, user):
    """An uploaded bill still open, by its number in the address; else None."""
    from operations import bills

    pk = _int(raw)
    reading = bills.for_user(pk, user) if pk else None
    return reading if reading and not reading.invoice_id and not reading.set_aside_at else None


def _postgrid_read(request):
    """Upload PostGrid's PDF bill and have the shared reader fill in its dates,
    number and total (nothing is entered until the person does)."""
    from comms import postgrid_trueup as trueup
    from documents.services import DocumentError
    from operations import bills

    uploaded = request.FILES.get("bill_file")
    if uploaded is None:
        raise trueup.TrueUpError("Choose PostGrid's PDF bill first.")
    try:
        reading = bills.upload(uploaded, actor=request.user, request=request, allowed={"pdf"})
    except DocumentError as exc:
        raise trueup.TrueUpError(str(exc)) from exc
    return redirect(f"{reverse('postgrid_bill')}?reading={reading.pk}")


def _postgrid_again(request) -> None:
    """Read it once more, after a late malware scan or a failure."""
    from comms import postgrid_trueup as trueup
    from operations import bills

    reading = _postgrid_reading(request.POST.get("reading"), request.user)
    if reading is None:
        raise trueup.TrueUpError("That uploaded bill is already dealt with.")
    try:
        bills.read_again(reading, actor=request.user, request=request)
    except bills.BillError as exc:
        raise trueup.TrueUpError(str(exc)) from exc


def _postgrid_email(reading) -> list:
    """What was odd about the email this bill came in, if it came by email."""
    from comms.print_mail import POSTGRID, PROVIDER_NAMES
    from operations import bills
    from operations.models import Vendor

    vendor = Vendor.objects.filter(name__iexact=PROVIDER_NAMES[POSTGRID]).order_by("id").first()
    return bills.email_warnings(reading, vendor)


def _postgrid_warnings(reading) -> list[str]:
    """What is odd about the bill itself (keys of ``bills.APPROVER_WORDS``)."""
    from comms.print_mail import POSTGRID, PROVIDER_NAMES
    from operations import bills

    found = [caution.key for caution in _postgrid_email(reading)]
    if reading.state in ("failed", "not_scanned"):  # its writer can cause that
        return [*found, "unread"]
    bill = bills.bill_of(reading)
    if bill.payment_change:
        found.append("payment_change")
    if bill.vendor_name and not bills.similar_name(bill.vendor_name, PROVIDER_NAMES[POSTGRID]):
        found.append("vendor_name")
    if bill.pay_to_name and not bills.similar_name(bill.pay_to_name, PROVIDER_NAMES[POSTGRID]):
        found.append("pay_to_name")
    if any(key in bill.unclear for key in bills.PAY_TO):
        found.append("pay_to_unclear")
    return found


def _postgrid_open(user) -> list[dict]:
    """PostGrid's uploaded bills not entered yet, to go on with, and those
    nobody's name was read on: they may be PostGrid's."""
    from comms.print_mail import POSTGRID, PROVIDER_NAMES
    from operations import bills

    return [
        {"reading": reading, "bill": bill}
        for reading in bills.open_for(user)[:50]
        if not (bill := bills.bill_of(reading)).vendor_name
        or bills.similar_name(bill.vendor_name, PROVIDER_NAMES[POSTGRID])
    ]


def _postgrid_context(reading, bill, user=None) -> dict:
    """What the page shows about an uploaded bill."""
    from operations import bills

    ready = bills.ai_ready()
    if reading is None:
        return {"ai_ready": ready, "open_bills": _postgrid_open(user)}
    cautions, found = bills.notes(reading), _postgrid_warnings(reading)
    for key in ("pay_to_unclear", "pay_to_name", "payment_change"):
        if key in found:
            cautions.insert(0, bills.APPROVER_WORDS[key])
    if "vendor_name" in found:
        cautions.insert(0, "The name on this bill isn't PostGrid's.")
    cautions = [caution.text for caution in _postgrid_email(reading)] + cautions
    return {
        "ai_ready": ready,
        "bill_cautions": cautions,
        "bill_opens": bills.can_open(bills.attachment(reading)),
        "can_read_again": ready and reading.state != "read" and reading.message != bills.INFECTED,
    }


def _postgrids_own(bill) -> None:
    """Never another vendor's bill, which would leave the bills to enter (#617). One
    nobody's name was read on is the person's to judge."""
    from comms import postgrid_trueup as trueup
    from comms.print_mail import POSTGRID, PROVIDER_NAMES
    from operations import bills

    if bill.vendor_name and not bills.similar_name(bill.vendor_name, PROVIDER_NAMES[POSTGRID]):
        raise trueup.TrueUpError(
            f"This bill is from {bill.vendor_name}, not PostGrid. Enter it on Invoices."
        )


def _postgrid_record(request, dates, cents):
    """Enter the bill. A bill uploaded to be read is filed on it and leaves
    the bills still to enter, in the same transaction."""
    from comms import postgrid_trueup as trueup
    from operations import bills

    user, bill_file = request.user, request.FILES.get("bill_file")
    reading = _postgrid_reading(request.POST.get("reading"), user)
    if request.POST.get("reading") and reading is None:
        raise trueup.TrueUpError("That uploaded bill is already dealt with.")
    try:
        with transaction.atomic():
            if reading:
                bill_file = bills.file_copy(reading)
                # As it is now: read again meanwhile, it can have new warnings.
                _postgrids_own(bills.bill_of(reading))
                reading = bills.set_aside(reading, actor=user, request=request, filed=True)
            return trueup.record(
                starts_on=dates[0],
                ends_on=dates[1],
                bill_number=request.POST.get("number", ""),
                # Only a page that listed the mailings says which are on the bill.
                pieces=request.POST.getlist("piece") if request.POST.get("listed") else None,
                bill_cents=cents,
                bill_file=bill_file,
                warnings=_postgrid_warnings(reading) if reading else (),
                actor=user,
                request=request,
            )
    except bills.BillError as exc:
        raise trueup.TrueUpError(str(exc)) from exc


def _paper_fee_context(mailing, closing) -> dict | None:
    """D-PAPERFEE (owner 2026-12-17): what the board's paper fee does to this
    mailing: the letters charged once mailed, or those that would be."""
    from comms import paper_fee

    if closing is not None:
        charged = paper_fee.charged_for(mailing)
        return {"charged": charged} if charged["letters"] else None
    expected = paper_fee.expected_for(mailing)
    return {"expected": expected} if expected else None
