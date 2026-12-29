"""Board letters pages (D-LETTERS): the list of every type of board letter
(the Annual Board Letter too, D-LETTER-TYPES; its own pages are
``governance.letter_views``), write and change a letter,
its page (comments, agree the wording, send for signing, mail), the print
preview and the signed copy. Board only (``letters.view``); everyone else
404. The services decide everything (``documents.board_letters``)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from audit.services import record_event
from core import approval_rules, features, pdf, policy
from documents import board_letters as bl
from documents import esign, esign_place, letter_tracking
from documents.mail_attachment_forms import AttachmentFormMixin, received
from documents.models import SigningDraft, SigningOrder

# Where the signatures go on an uploaded letter: clicking first, as nothing else is sure to
# meet its signature lines.
SPOT_CHOICES = ((esign_place.PLACE, "Where I click on the pages (next step)"), *esign.SPOT_PRESETS)

# How one board member agreed the wording alone (core.approval_rules).
ALONE_WORDS = {
    approval_rules.BASIS_RULE: "the approval rule lets one board member agree",
    approval_rules.BASIS_SETUP: "allowed while setting up",
    approval_rules.BASIS_SOLE: "the sole board member",
    approval_rules.BASIS_ESCALATED: "no other board member answered in time",
    approval_rules.BASIS_STANDING: "Automations lets one board member agree",
}


def _board(request, action: str = "letters.view") -> None:
    if not policy.can(request.user, action):
        raise Http404


def _file_words(exc: Exception) -> str:
    return str(exc) if isinstance(exc, bl.LetterError) else "The letter's file can't be read now."


class RecipientForm(AttachmentFormMixin):
    """Who a letter is to: the same for one written here, uploaded, or signed already."""

    owner = forms.ChoiceField(
        required=False,
        label="Is it to an owner?",
        help_text="A letter to an owner can go the way they chose, email or mail. Leave the name "
        "and address blank to use theirs.",
    )
    recipient_name = forms.CharField(
        max_length=120,
        required=False,
        label="To",
        help_text="A person or a company, as it goes on the envelope.",
    )
    recipient_address = forms.CharField(
        max_length=400,
        required=False,
        label="Mailing address",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text='Street lines, then "City, ST 12345".',
    )
    subject = forms.CharField(max_length=200, label="Subject")
    mail_only = forms.BooleanField(
        required=False,
        label="This letter has to go by mail and can't be emailed (a law, a contract or a "
        "governing document says so)",
    )
    field_order = ("owner", "recipient_name", "recipient_address", "subject", "file")

    def __init__(self, *args, kept_owner=("", ""), **kwargs):
        super().__init__(*args, **kwargs)
        owners = bl.owner_choices()
        if kept_owner[0] and kept_owner[0] not in dict(owners):
            owners.append(kept_owner)  # sold since: the letter can still be changed
        self.fields["owner"].choices = owners

    def values(self) -> dict:
        names = ("owner", "recipient_name", "recipient_address", "subject", "mail_only")
        values = {name: self.cleaned_data[name] for name in names}
        return {**values, "attachment": self.cleaned_data.get("attachment")}


class LetterForm(RecipientForm):
    """``uploaded``: the letter is a finished PDF (D-ONE-PATH): "new", or "kept" when it
    has one already and another file replaces it."""

    file = forms.FileField(
        label="The letter (PDF)",
        widget=forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
        help_text="Exactly as it is to be signed, with its date and the recipient's name and "
        "address. Save a Word file as a PDF first.",
    )
    salutation = forms.CharField(
        max_length=120, required=False, label="Greeting", initial="Dear Sir or Madam:"
    )
    body = forms.CharField(
        max_length=12000,
        label="Letter",
        widget=forms.Textarea(attrs={"rows": 14}),
        help_text="Leave a blank line between paragraphs.",
    )
    closing = forms.CharField(max_length=60, label="Closing", initial="Sincerely,")
    certified_note = forms.BooleanField(
        required=False, label='Print "CERTIFIED AND REGULAR MAIL" beside the address'
    )
    WRITTEN = ("salutation", "body", "closing", "certified_note")

    def __init__(self, *args, uploaded: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.WRITTEN if uploaded else ("file",):
            del self.fields[name]
        if uploaded == "kept":
            self.fields["file"].required = False
            self.fields["file"].label = "Another PDF of the letter"
            self.fields["file"].help_text = "Leave empty to keep the one it has."
        choices = bl.signer_choices()
        for i in range(1, bl.MAX_SIGNER_LINES + 1):
            self.fields[f"signer_{i}"] = forms.ChoiceField(
                choices=choices, required=False, label=f"Signer {i}"
            )

    def signer_fields(self):
        return [self[f"signer_{i}"] for i in range(1, bl.MAX_SIGNER_LINES + 1)]

    def values(self) -> dict:
        d = self.cleaned_data
        return {
            **super().values(),
            "file": d.get("file"),
            "salutation": d.get("salutation", ""),
            "body": d.get("body", ""),
            "closing": d.get("closing", ""),
            "certified_note": d.get("certified_note", False),
            "signers": [d.get(f"signer_{i}") or "" for i in range(1, bl.MAX_SIGNER_LINES + 1)],
        }


def _initial(version) -> dict:
    out = {
        "recipient_name": version.recipient_name,
        "recipient_address": version.recipient_address,
        "subject": version.subject,
        "salutation": version.salutation,
        "body": version.body,
        "closing": version.closing,
        "certified_note": version.certified_note,
        "mail_only": version.mail_only,
        "owner": bl.owner_key_now(version),
        "attachment_id": str(version.attachment_id or ""),
    }
    for i, line in enumerate(version.signers, start=1):
        out[f"signer_{i}"] = line
    return out


def _row(st, track=None) -> dict:
    """A letter to a person or company, as a line of the list. ``track``: where it is, when
    PostGrid mailed it; one that came back is not finished until somebody dealt with it."""
    v = st.version
    waiting = bool(track and track.waiting)
    tones = {
        bl.DRAFT: "warning",
        bl.SIGNING: "info",
        bl.FILED: "neutral",
        bl.SET_ASIDE: "neutral",
    }
    return {
        "kind": "To a person or company",
        "title": v.subject,
        "url": reverse("board_letter", args=[st.letter.pk]),
        "to": v.recipient_name,
        "detail": f"{st.letter.ref} · version {v.number}",
        "status": st.words
        if track is None
        else track.words
        if track.trouble
        else f"{st.words}: {track.words}",
        "tone": "danger"
        if waiting
        else "neutral"
        if track and track.trouble
        else tones.get(st.status, "success"),
        "done": st.end is not None and not waiting,
        "at": st.end.at if st.end is not None else st.letter.created_at,
    }


def _annual_row(row) -> dict:
    """A year's Annual Board Letter, as a line of the list."""
    return {
        "kind": "Annual Board Letter",
        "title": row.title,
        "url": row.url,
        "to": "Every owner",
        "detail": f"Fiscal year {row.fiscal_year}" + (f" · {row.detail}" if row.detail else ""),
        "status": row.status,
        "tone": "success" if row.published else "neutral" if row.done else "info",
        "done": row.done,
        "at": row.at,
    }


@login_required
def board_letters(request):
    """Every type of board letter in one list. Each type keeps its own
    permission, and letters to people and companies their feature switch."""
    from governance import presidents_letter

    outside = features.enabled("esign", request)
    annual = policy.can(request.user, "letter.manage")
    if not (annual or (outside and policy.can(request.user, "letters.view"))):
        raise Http404
    rows = [_annual_row(r) for r in presidents_letter.list_rows(request.user)]
    if outside:
        open_ones = bl.open_letters(request.user)
        ended = bl.letters(request.user).exclude(pk__in=open_ones.values("pk"))
        back = ended.filter(letter_tracking.waiting_q())
        ended = ended.exclude(pk__in=back.values("pk"))
        states = [bl.state(x) for x in (*open_ones[:200], *back[:50], *ended[:50])]
        tracks = letter_tracking.of_events([st.end for st in states if st.end is not None])
        rows += [_row(st, tracks.get(st.letter.pk)) for st in states]
    rows.sort(key=lambda r: r["at"], reverse=True)
    new_url = ""
    if outside and policy.can(request.user, "letters.write"):
        new_url = reverse("board_letter_new")
    elif annual:
        new_url = reverse("presidents_letters")
    return render(
        request,
        "documents/letters/list.html",
        {
            "open": [r for r in rows if not r["done"]],
            "done": [r for r in rows if r["done"]],
            "new_url": new_url,
            "outside": outside,
        },
    )


@login_required
def board_letter_new(request):
    _board(request, "letters.write")
    upload = request.GET.get("upload") == "1"  # a finished PDF instead of writing it here
    data, problem = received(request) if request.method == "POST" else (None, "")
    form = LetterForm(
        data,
        request.FILES or None,
        user=request.user,
        problem=problem,
        uploaded="new" if upload else "",
        initial={"signer_1": "office:president"},
    )
    if request.method == "POST" and form.is_valid():
        try:
            letter = bl.create(actor=request.user, request=request, **form.values())
        except bl.LetterError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Letter {letter.ref} saved as a draft for the board.")
            return redirect("board_letter", pk=letter.pk)
    return render(
        request,
        "documents/letters/edit.html",
        {
            "form": form,
            "letter": None,
            "upload": upload,
            "had_file": "file" in request.FILES,
            "other_type": policy.can(request.user, "letter.manage"),
        },
    )


@login_required
def board_letter_edit(request, pk):
    _board(request, "letters.write")
    letter = bl.get(request.user, pk)
    st = bl.state(letter)
    if not st.editable:
        messages.error(request, "This letter can't change now.")
        return redirect("board_letter", pk=letter.pk)
    data, problem = received(request) if request.method == "POST" else (None, "")
    form = LetterForm(
        data,
        request.FILES or None,
        user=request.user,
        uploaded="kept" if st.version.uploaded_id else "",
        kept=st.version.attachment_id,
        problem=problem,
        initial=_initial(st.version),
        # Only used when they are not on the list of today's owners.
        kept_owner=(
            bl.owner_key_now(st.version),
            f"{st.version.recipient_name} (no longer the owner)",
        ),
    )
    if request.method == "POST" and form.is_valid():
        try:
            version = bl.revise(letter, actor=request.user, request=request, **form.values())
        except bl.LetterError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request, f"Saved as version {version.number}. The board agrees the new wording."
            )
            return redirect("board_letter", pk=letter.pk)
    return render(
        request,
        "documents/letters/edit.html",
        {
            "form": form,
            "letter": letter,
            "st": st,
            "upload": bool(st.version.uploaded_id),
            "had_file": "file" in request.FILES,
        },
    )


@login_required
def board_letter(request, pk):
    _board(request)
    letter = bl.get(request.user, pk)
    st = bl.state(letter)
    signers, warnings = ([], [])
    try:
        signers, warnings = bl.resolve_signers(st.version)
    except bl.LetterError as exc:
        warnings = [str(exc)]
    mailable = st.status in bl.MAILABLE
    ready, why = bl.service_status(request) if mailable else (False, "")
    from comms import print_mail
    from operations.models import ExpenseCategory

    envelope = st.envelope if mailable else None
    recipient = bl.recipient_lines(st.version)
    way = bl.owner_way(st.version) if not st.end or st.status == bl.FILED else None
    own = st.status not in (bl.MAILED, bl.SET_ASIDE) and bl.own_letter(st.version, request.user)
    theirs = not own or bl.still_theirs(letter, request.user)
    track = letter_tracking.of_letter(st)
    copy = found = None
    file_problem = ""
    try:
        found = bl.address_found(st) if st.end is None or mailable else None
        copy = bl.mail_copy(st) if mailable else None
    except (bl.LetterError, OSError) as exc:  # the page still opens, to say so
        file_problem = str(exc) if isinstance(exc, bl.LetterError) else "Its file can't be read."
        ready = False
    return render(
        request,
        "documents/letters/detail.html",
        {
            "letter": letter,
            "st": st,
            "track": track,
            "can_deal": track is not None
            and bool(track.waiting)
            and policy.can(request.user, "mail.print")
            and not bl.own_letter(st.version, request.user),
            "versions": list(letter.versions.order_by("-number")),
            "comments": [e for e in st.events if e.kind == "comment"],
            "signed_by": st.signed_by,
            "alone_words": ALONE_WORDS.get(st.agreed.alone, "") if st.agreed else "",
            "test_sends": [e for e in st.events if e.kind == "mailed_service" and not e.live],
            "signers": signers,
            "pages": bl.pages(letter, st, signers),
            "certificate_page": envelope is not None
            and st.final.pages > st.envelope.original_pages,
            "window_fits": pdf.window_in_zone(recipient),
            "address_cut": pdf.address_cut(recipient),
            "own_page": copy is not None and not copy.address_page,
            "copy": copy,
            "address_found": found,
            "file_problem": file_problem,
            "spot_presets": SPOT_CHOICES if st.version.uploaded_id else (),
            "warnings": warnings,
            "can_write": policy.can(request.user, "letters.write"),
            "can_agree": policy.can(request.user, "letters.agree") and not own,
            "can_send": policy.can(request.user, "esign.send") and not own,
            "can_mail": policy.can(request.user, "mail.print") and not own,
            "own_letter": own,
            "own_words": bl.OWN_LETTER,
            "can_change": theirs,
            "can_set_aside": theirs,
            "other_name": way is not None and bl.other_name(st.version, way),
            "owner_way": way,
            "mail_to": ", ".join(recipient),
            "address_doubt": None
            if st.status in (bl.MAILED, bl.SET_ASIDE)
            else bl.address_doubt(st.version),
            "owner_email_held": way is not None and bl.owner_email_held(way),
            "email_problem": bl.email_problem(st),
            "wrote_it": st.version.created_by_id == request.user.pk,
            # The writer gets the button only when the rule lets them agree
            # alone now (setup mode, the sole board member, the row's value).
            "agree_alone": st.version.created_by_id == request.user.pk
            and bl.writer_could_agree(st.version, request.user),
            "to_writer": st.version.created_by_id == request.user.pk
            and bl.to_the_writer(st.version),
            "orders": SigningOrder.choices,
            "mail_classes": bl.MAIL_CLASSES,
            **_costs(st, request.user, ready, copy),
            "service_ready": ready,
            "service_why": why,
            "service_test": bool(print_mail.test_mode()),  # nothing is invoiced
            "categories": ExpenseCategory.objects.filter(active=True).order_by("code")
            if mailable
            else [],
            "default_category": print_mail.default_category("board_letters") if mailable else None,
        },
    )


def _costs(st, user, ready: bool, copy=None) -> dict:
    """What each way of mailing costs, and whether this person's send authorizes it."""
    from operations import authorize, use_charges

    if st.end is not None and st.status not in bl.MAILABLE:
        return {"charged": use_charges.outcome(st.end.invoice)}
    if not ready:
        return {}
    from comms import print_mail

    costs = [(value, label, bl.estimate(st, value, copy)) for value, label in bl.MAIL_CLASSES]
    return {
        "service_classes": costs,
        "enters_invoice": print_mail.enters_invoice("postgrid"),
        "authorizes": authorize.would_authorize(user, max(cents for _v, _l, cents in costs)),
    }


def _int(value) -> int:
    return int(value) if (value or "").isdecimal() and len(value) < 12 else 0


def _date(value: str):
    import datetime

    try:
        return datetime.date.fromisoformat(value) if value else None
    except ValueError:
        raise bl.LetterError("Enter the date as YYYY-MM-DD.") from None


@login_required
@require_POST
def board_letter_action(request, pk):
    _board(request)
    letter = bl.get(request.user, pk)
    action = request.POST.get("action", "")
    try:
        if action == "comment":
            bl.comment(
                letter, actor=request.user, text=request.POST.get("text", ""), request=request
            )
            messages.success(request, "Comment added.")
        elif action == "agree":
            try:
                number = int(request.POST.get("version", ""))
            except ValueError:
                raise bl.LetterError("Open the letter again and agree.") from None
            bl.agree(letter, actor=request.user, version_number=number, request=request)
            messages.success(request, "Wording agreed. It can be sent for signing now.")
        elif action == "send":
            envelope = bl.send_for_signing(
                letter,
                actor=request.user,
                order=request.POST.get("order", "any"),
                due_on=_date(request.POST.get("due_on", "")),
                message=request.POST.get("message", ""),
                send_anyway=request.POST.get("send_anyway") == "on",
                spot_preset=request.POST.get("spot_preset", ""),
                request=request,
            )
            if isinstance(envelope, SigningDraft):  # on to clicking the places
                return redirect("signature_place", pk=envelope.pk)
            messages.success(request, f"Sent for signing (signing {envelope.ref}).")
        elif action == "mail_service":
            from operations.models import ExpenseCategory

            category = ExpenseCategory.objects.filter(
                active=True, pk=_int(request.POST.get("category"))
            ).first()
            event = bl.mail_by_service(
                letter,
                actor=request.user,
                mail_class=request.POST.get("mail_class", ""),
                category=category,
                address_seen=request.POST.get("address_seen", ""),
                address_compared=request.POST.get("address_compared") == "on",
                request=request,
            )
            messages.success(
                request,
                "Sent to PostGrid: it prints and mails it."
                if event.live
                else "PostGrid's test mode accepted it: nothing was mailed, and the letter is "
                "still ready to send. Switch PostGrid to live to mail it, or print it and mail "
                "it by hand.",
            )
        elif action == "checked_dashboard":
            bl.checked_dashboard(
                letter,
                actor=request.user,
                seen=_int(request.POST.get("seen", "")),
                request=request,
            )
            messages.success(
                request,
                "Recorded. The letter can be mailed again."
                if bl.state(letter).status in (bl.EMAILED, bl.FILED)
                else "Recorded. The letter can be sent again or put aside.",
            )
        elif action == "returned_checked":
            left = letter_tracking.dealt_with(
                letter,
                actor=request.user,
                seen=request.POST.get("seen", ""),
                request=request,
            )
            messages.success(
                request,
                "Recorded. Another piece of this letter still needs a look."
                if left
                else "Recorded. The reminder is gone from My items.",
            )
        elif action == "mailed_hand":
            bl.mailed_by_hand(
                letter,
                actor=request.user,
                mailed_on=_date(request.POST.get("mailed_on", "")),
                mail_class=request.POST.get("mail_class", ""),
                request=request,
            )
            messages.success(request, "Marked as mailed by hand.")
        elif action == "email_owner":
            _event, failed = bl.email_to_owner(
                letter,
                actor=request.user,
                address_compared=request.POST.get("address_compared") == "on",
                request=request,
            )
            messages.success(
                request,
                "The signed letter was emailed."
                + (f" {failed} of their addresses could not be reached." if failed else ""),
            )
        elif action == "emailed_hand":
            bl.emailed_by_hand(
                letter,
                actor=request.user,
                sent_on=_date(request.POST.get("sent_on", "")),
                request=request,
            )
            messages.success(request, "Marked as sent by email.")
        elif action == "file":
            bl.file_only(letter, actor=request.user, request=request)
            messages.success(request, "Filed: the signed copy is in the library, nothing is sent.")
        elif action == "set_aside":
            bl.set_aside(
                letter, actor=request.user, reason=request.POST.get("reason", ""), request=request
            )
            messages.success(request, "Put aside: it won't be sent.")
        else:
            raise Http404
    except PermissionDenied:
        raise Http404 from None
    except bl.LetterError as exc:
        messages.error(request, str(exc))
    return redirect("board_letter", pk=letter.pk)


def _pdf(data: bytes, filename: str, *, inline: bool) -> HttpResponse:
    response = HttpResponse(data, content_type="application/pdf")
    disposition = "inline" if inline else "attachment"
    response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@login_required
def board_letter_preview(request, pk):
    """The current wording as it prints, dated today, signature lines empty.
    ``?mailed=1``: the pages PostGrid is sent, once the letter is signed."""
    _board(request)
    letter = bl.get(request.user, pk)
    if request.GET.get("mailed"):
        try:
            data = bl.mailed_copy_pdf(letter, request.user)
        except (bl.LetterError, OSError) as exc:
            messages.error(request, _file_words(exc))
            return redirect("board_letter", pk=letter.pk)
        return _pdf(data, f"letter-{letter.ref}-mailed-copy.pdf", inline=True)
    try:
        data = bl.preview_pdf(letter, request.user)
    except (bl.LetterError, OSError) as exc:
        messages.error(request, _file_words(exc))
        return redirect("board_letter", pk=letter.pk)
    return _pdf(data, f"letter-{letter.ref}-draft.pdf", inline=True)


@login_required
def board_letter_signed(request, pk):
    """The signed copy (the letter with the signatures on it): print it, or keep it."""
    _board(request)
    letter = bl.get(request.user, pk)
    st = bl.state(letter)
    if st.signed is None:
        raise Http404
    try:  # ``?send=1``: to print or email by hand, with its attachment
        data = bl.whole_letter(st) if request.GET.get("send") else bl.signed_bytes(st)
    except (bl.LetterError, OSError) as exc:
        messages.error(request, _file_words(exc))
        return redirect("board_letter", pk=letter.pk)
    record_event(  # every download of a document is audited (as on the signing's page)
        "esign.document_opened",
        actor=request.user,
        request=request,
        target=st.envelope,
        metadata={"envelope_id": st.envelope.pk, "which": "signed"},
    )
    return _pdf(data, f"letter-{letter.ref}-signed.pdf", inline=False)


@login_required
def signature_letter(request, pk):
    """A PDF everybody signed under Signatures, sent on as a letter: who it is to, and
    nobody signs again (D-ONE-PATH)."""
    _board(request, "letters.write")
    envelope = get_object_or_404(esign.envelopes(request.user), pk=pk)
    already = bl.of_signing(envelope)
    if already is not None:
        return redirect("board_letter", pk=already.pk)
    if not bl.may_become_letter(envelope, request.user):
        raise Http404
    form = RecipientForm(request.POST or None, takes=False, initial={"subject": envelope.title})
    if request.method == "POST" and form.is_valid():
        try:
            letter = bl.from_signing(envelope, actor=request.user, request=request, **form.values())
        except bl.LetterError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"This is letter {letter.ref} now: choose how to send it.")
            return redirect(reverse("board_letter", args=[letter.pk]) + "#mail")
    return render(
        request, "documents/letters/from_signing.html", {"form": form, "envelope": envelope}
    )
