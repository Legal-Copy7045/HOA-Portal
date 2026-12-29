"""Electronic signatures pages (D121). Board pages answer 404 to everyone
else (owners and the manager included); a signing page opens only for the
login named on that slot; the verification page is for anyone signed in with
a role. Signing needs the signer's own signed-in session (D168)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_POST

from audit.services import record_event
from core import fresh_mfa, policy
from documents import board_letters, esign, esign_place, esign_seal, services, signature_art
from documents.models import (
    Category,
    Document,
    EnvelopeKind,
    SignatureEnvelope,
    SignedDocument,
    SignerSlot,
    SigningOrder,
    StandingAcknowledgement,
    Visibility,
)


def _board(request, action: str = "esign.view") -> None:
    if not policy.can(request.user, action):
        raise Http404


def _date(**kw):
    return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **kw)


class SendForm(forms.Form):
    title = forms.CharField(max_length=200, required=False, help_text="Blank: the document's.")
    kind = forms.ChoiceField(choices=EnvelopeKind.choices, label="What it is")
    document = forms.ModelChoiceField(
        queryset=Document.objects.none(), required=False, label="Document from the library"
    )
    file = forms.FileField(required=False, label="Or upload a PDF")
    category = forms.ChoiceField(
        choices=[c for c in Category.choices if c[0] != "lot"],
        initial="other",
        label="Library category for an upload",
    )
    order = forms.ChoiceField(choices=SigningOrder.choices, initial="any", label="Signing order")
    due_on = _date(required=False, label="Due")
    message = forms.CharField(
        required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3})
    )
    share_with_owners = forms.BooleanField(
        required=False, label="File the signed copy where owners can see it (otherwise board only)"
    )
    spot_preset = forms.ChoiceField(
        choices=(
            *esign.SPOT_PRESETS,
            (esign_place.PLACE, "Where I click on the pages (next step)"),
        ),
        required=False,
        label="Where the signatures appear",
        help_text="When every signature is on the document's own pages, the signed PDF gets no "
        "extra page: the foot of each page says where to check it online. Otherwise a "
        "certificate page is added at the end. So it is for a typed name too long for its place, "
        "a very narrow page, a document signed here before and one from an executive session.",
    )
    send_anyway = forms.BooleanField(required=False, label="Send anyway despite the warnings")

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["document"].queryset = esign.pdf_documents(user)
        choices = esign.signer_choices()
        for i in range(1, 7):
            self.fields[f"signer_{i}"] = forms.ChoiceField(
                choices=choices, required=False, label=f"Signer {i}"
            )

    def lines(self) -> list[str]:
        return [self.cleaned_data.get(f"signer_{i}") or "" for i in range(1, 7)]


@login_required
def signatures(request):
    _board(request)
    rows = []
    for envelope in esign.envelopes(request.user)[:200]:
        st = esign.state(envelope)
        rows.append({"envelope": envelope, "st": st})
    return render(
        request,
        "documents/esign/list.html",
        {
            "open": [r for r in rows if r["st"].is_open],
            "ended": [r for r in rows if not r["st"].is_open][:50],
            "can_send": policy.can(request.user, "esign.send"),
            "can_file": policy.can(request.user, "document.manage"),
            "drafts": esign_place.drafts(request.user),
            "seal": esign_seal.configured(),
            # Not the titles of documents this person may not open.
            "standing": StandingAcknowledgement.objects.select_related("document").filter(
                document__in=Document.objects.for_user(request.user)
            ),
            "pdfs": esign.pdf_documents(request.user),
            "kinds": EnvelopeKind.choices,
        },
    )


@login_required
def signature_new(request):
    _board(request, "esign.send")
    warnings: list[str] = []
    form = SendForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            lines = esign.parse_lines(form.lines())
            signers, warnings = esign.resolve(lines)
            if warnings and not data["send_anyway"]:
                raise esign.EsignError("")
            if data.get("spot_preset") == esign_place.PLACE:
                draft = esign_place.start(
                    actor=request.user,
                    title=data["title"],
                    kind=data["kind"],
                    lines=form.lines(),
                    document=data["document"],
                    file=data["file"],
                    category=data["category"],
                    order=data["order"],
                    due_on=data["due_on"],
                    message=data["message"],
                    share_with_owners=data["share_with_owners"],
                    request=request,
                )
                return redirect("signature_place", pk=draft.pk)
            envelope = esign.send(
                actor=request.user,
                title=data["title"],
                kind=data["kind"],
                signers=signers,
                document=data["document"],
                file=data["file"],
                category=data["category"],
                order=data["order"],
                due_on=data["due_on"],
                message=data["message"],
                share_with_owners=data["share_with_owners"],
                send_anyway=data["send_anyway"],
                spot_preset=data.get("spot_preset") or "",
                request=request,
            )
        except esign.EsignError as exc:
            if str(exc):
                messages.error(request, str(exc))
        else:
            messages.success(request, f"Sent for signature (signing {envelope.ref}).")
            return redirect("signature_detail", pk=envelope.pk)
    return render(
        request,
        "documents/esign/new.html",
        {"form": form, "warnings": warnings, "had_file": bool(request.FILES)},
    )


class FileSignedForm(forms.Form):
    """A PDF signed on paper or by another service: only kept (D-ONE-PATH)."""

    title = forms.CharField(max_length=200, label="What it is")
    file = forms.FileField(
        label="The signed PDF",
        widget=forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
    )
    signed_by = forms.CharField(
        max_length=300, label="Who signed it", help_text="Names, as on the document."
    )
    signed_on = _date(label="Signed on")
    category = forms.ChoiceField(
        choices=[c for c in Category.choices if c[0] != "lot"],
        initial="other",
        label="Library category",
    )

    def clean_signed_on(self):
        day = self.cleaned_data["signed_on"]
        if day > timezone.localdate():
            raise forms.ValidationError("The date it was signed is in the future.")
        return day


@login_required
def signature_file(request):
    """File a document that was signed elsewhere: nobody is asked to sign, nothing is sent."""
    _board(request, "esign.send")
    _board(request, "document.manage")
    form = FileSignedForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            esign.check_file(data["file"])
            document = services.create_document(
                title=data["title"],
                category=data["category"],
                visibility=Visibility.BOARD,
                file=data["file"],
                description=f"Signed outside the portal by {data['signed_by']}.",
                dated_on=data["signed_on"],
                actor=request.user,
                request=request,
            )
        except (esign.EsignError, services.DocumentError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Filed in the library, board only. Nothing was sent.")
            return redirect("document_detail", pk=document.pk)
    return render(
        request,
        "documents/esign/file.html",
        {"form": form, "had_file": bool(request.FILES)},
    )


# --- Placing the signatures before sending (D-ESIGN-PLACE) ---------------------------------


def _draft(request, pk):
    """The sender's own draft; anyone else's is not found."""
    _board(request, "esign.send")
    return get_object_or_404(esign_place.drafts(request.user), pk=pk)


@login_required
def signature_place(request, pk):
    """The PDF's pages: click where each signature goes, then send."""
    if request.method == "POST":
        # Sent or put away in another tab: said, whoever's draft it was.
        _board(request, "esign.send")
        if not esign_place.drafts(request.user).filter(pk=pk).exists():
            messages.warning(request, "This was already sent or put away.")
            return redirect("signatures")
    draft = _draft(request, pk)
    places = refused = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "discard":
            if esign_place.discard(draft, actor=request.user, request=request):
                messages.success(
                    request, "Put away: nobody was asked to sign. The PDF is still in the library."
                )
            else:
                messages.warning(request, "This was already sent or put away.")
            return redirect("signatures")
        if action != "send":
            raise Http404
        places = request.POST.get("places", "")
        try:
            envelope = esign_place.send(
                draft,
                actor=request.user,
                places=places,
                seen=request.POST.get("seen", ""),
                request=request,
            )
        except esign.EsignError as exc:
            refused = str(exc)
            messages.error(request, refused)
        else:
            messages.success(request, f"Sent for signature (signing {envelope.ref}).")
            letter = board_letters.of_signing(envelope)
            if letter is not None:
                return redirect("board_letter", pk=letter.pk)
            return redirect("signature_detail", pk=envelope.pk)
    if not esign_place.drafts(request.user).filter(pk=draft.pk).exists():
        return redirect("signatures")  # sent by another press of the button
    try:
        signers, warnings, seen = esign_place.signers_now(draft)
    except esign.EsignError as exc:  # a chosen person left the board, say
        if str(exc) != refused:
            messages.error(request, str(exc))
        signers, warnings, seen = [], [], ""
    if request.method == "GET":  # its pages are read here
        record_event("document.viewed", request=request, actor=request.user, target=draft.document)
    return render(
        request,
        "documents/esign/place.html",
        {
            "draft": draft,
            "signers": signers,
            "warnings": warnings,
            "seen": seen,
            "places": places[: esign_place.MAX_JSON],
            "sequential": draft.order == SigningOrder.SEQUENTIAL,
            "box": {"width": esign.SPOT_W, "height": esign.SPOT_H, "foot": esign_place.FOOT},
        },
    )


@login_required
@require_POST
def signature_place_page(request, pk, number):
    """Ask for one page's picture; answers where it is once it is drawn."""
    draft = _draft(request, pk)
    try:
        page = esign_place.ask_page(draft, number)
    except esign.EsignError:
        raise Http404 from None
    if page.problem:
        answer = {"state": "problem", "words": esign_place.PROBLEMS[page.problem]}
    elif page.png:
        answer = {
            "state": "ready",
            "src": reverse("signature_place_picture", args=[draft.pk, number]),
            "width": page.width,
            "height": page.height,
        }
    else:
        answer = {"state": "waiting"}
        if not services.downloadable(draft.version):
            answer["words"] = (
                "This file is waiting for its malware scan. You can come back to it later: it is "
                "on Signatures, under Not sent yet."
            )
    response = JsonResponse(answer)
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
def signature_place_picture(request, pk, number):
    """One drawn page of the sender's own draft."""
    draft = _draft(request, pk)
    page = get_object_or_404(draft.page_rows, number=number)
    if not page.png or not services.downloadable(draft.version):
        raise Http404
    return _png(bytes(page.png))


@login_required
def signature_detail(request, pk):
    _board(request)
    envelope = get_object_or_404(esign.envelopes(request.user), pk=pk)
    st = esign.state(envelope)
    signed = SignedDocument.objects.filter(envelope=envelope).first()
    can_send = policy.can(request.user, "esign.send")
    return render(
        request,
        "documents/esign/detail.html",
        {
            "short": esign.short_copy(signed),
            "can_shorten": can_send and esign.may_shorten(signed),
            "certificate_page": esign.on_certificate(envelope, st, signed),
            "envelope": envelope,
            "st": st,
            # D-LETTERS: a board letter changes on its own page, never here.
            "letter": board_letters.of_signing(envelope),
            "may_become_letter": board_letters.may_become_letter(envelope, request.user),
            "signed": signed,
            "letter_next": board_letters.next_step(envelope, request.user),
            "can_send": can_send,
            "choices": [c for c in esign.signer_choices() if c[0].startswith("person:")],
            "successor": SignatureEnvelope.objects.filter(supersedes=envelope).first(),
        },
    )


@login_required
@require_POST
def signature_action(request, pk):
    _board(request, "esign.send")
    envelope = get_object_or_404(esign.envelopes(request.user), pk=pk)
    action = request.POST.get("action", "")
    try:
        if action == "remind":
            n = esign.remind(envelope, actor=request.user, request=request)
            messages.success(
                request, f"Reminder sent to {n} signer(s)." if n else "Nobody to remind."
            )
        elif action == "cancel":
            esign.cancel(
                envelope, actor=request.user, reason=request.POST.get("reason", ""), request=request
            )
            messages.success(request, "Canceled. The signers who had not signed were told.")
        elif action == "replace":
            slot = get_object_or_404(
                SignerSlot.objects.unscoped("signature action: signer slots"),
                pk=request.POST.get("slot") or 0,
                envelope=envelope,
            )
            person = None
            use_office = request.POST.get("signer") == "office"
            raw = request.POST.get("signer", "")
            if raw.startswith("person:") and raw[7:].isdigit():
                from community.models import Person
                from core.scoping import system_access

                with system_access("esign: replacement person"):
                    person = Person.objects.filter(pk=int(raw[7:])).first()
            esign.replace_signer(
                slot,
                actor=request.user,
                person=person,
                use_office=use_office,
                reason=request.POST.get("reason", ""),
                request=request,
            )
            messages.success(request, "Signer replaced. Signatures already given stay valid.")
        elif action == "short_copy":
            esign.make_short_copy(envelope, actor=request.user, request=request)
            messages.success(
                request,
                "The signed PDF is now without the certificate page. The first one is kept in the "
                "library, and Verify accepts both.",
            )
        elif action == "new_version":
            new = esign.new_version(
                envelope, actor=request.user, file=request.FILES.get("file"), request=request
            )
            messages.success(
                request,
                f"The changed document was sent as signing {new.ref}. Check below where each "
                "signature goes on it.",
            )
            return redirect("signature_detail", pk=new.pk)
        else:
            raise Http404
    except esign.EsignError as exc:
        messages.error(request, str(exc))
    return redirect("signature_detail", pk=envelope.pk)


@login_required
@require_POST
def signature_standing(request):
    _board(request, "esign.send")
    action = request.POST.get("action", "")
    try:
        if action == "add":
            document = get_object_or_404(
                esign.pdf_documents(request.user), pk=request.POST.get("document") or 0
            )
            esign.add_standing(
                document=document,
                kind=request.POST.get("kind", ""),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Added: every newly seated board member is asked to sign it.")
        elif action in ("on", "off"):
            item = get_object_or_404(StandingAcknowledgement, pk=request.POST.get("item") or 0)
            esign.set_standing_active(
                item, active=action == "on", actor=request.user, request=request
            )
            messages.success(request, "Saved.")
        else:
            raise Http404
    except esign.EsignError as exc:
        messages.error(request, str(exc))
    return redirect("signatures")


def _stream(request, version, filename: str, *, inline: bool):
    if not services.downloadable(version):
        raise Http404
    response = FileResponse(
        version.file.open("rb"),
        as_attachment=not inline,
        filename=filename,
        content_type="application/pdf",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    # Shown in the browser's PDF viewer (a sandboxed page would not render
    # it): nothing else may load, and no page may frame it.
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@login_required
def signature_original(request, pk):
    """The exact bytes the signers sign (the board, and the envelope's signers)."""
    envelope = get_object_or_404(SignatureEnvelope, pk=pk)
    if not esign.may_open(request.user, envelope):
        raise Http404
    record_event(
        "esign.document_opened",
        actor=request.user,
        request=request,
        target=envelope,
        metadata={"envelope_id": envelope.pk, "which": "original"},
    )
    return _stream(request, envelope.version, f"{envelope.ref}.pdf", inline=True)


@login_required
def signature_signed(request, pk):
    """The signed copy (the board, and the envelope's signers): the one without
    the certificate page when there is one, unless ``?certificate=1``."""
    envelope = get_object_or_404(SignatureEnvelope, pk=pk)
    if not esign.may_open(request.user, envelope):
        raise Http404
    signed = get_object_or_404(SignedDocument, envelope=envelope)
    record_event(
        "esign.document_opened",
        actor=request.user,
        request=request,
        target=envelope,
        metadata={"envelope_id": envelope.pk, "which": "signed"},
    )
    short = None if request.GET.get("certificate") else esign.short_copy(signed)
    if short is not None and not services.downloadable(short.version):
        short = None  # a later malware scan refused it: the first signed file stands
    return _stream(request, (short or signed).version, f"{envelope.ref}-signed.pdf", inline=False)


@login_required
def signature_record(request, pk):
    """The full signing record of a completed signing (the board, and the
    envelope's signers), made when asked for (D-ONE-SHEET)."""
    envelope = get_object_or_404(SignatureEnvelope, pk=pk)
    if not esign.may_open(request.user, envelope):
        raise Http404
    signed = get_object_or_404(SignedDocument, envelope=envelope)
    record_event(
        "esign.document_opened",
        actor=request.user,
        request=request,
        target=envelope,
        metadata={"envelope_id": envelope.pk, "which": "record"},
    )
    response = HttpResponse(esign.record_pdf(signed), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{envelope.ref}-record.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def signature_sign(request, pk):
    """The signer's own page: read, consent, type the name and sign (the
    signed-in session is enough, D168); or decline."""
    try:
        slot = esign.slot_for(request.user, pk)
    except Http404:
        # Not this login's signature (another person's, or one sent to another
        # login): say so and list this person's own waiting signatures, never
        # anything about the slot asked for (owner, 0.52.0).
        return render(
            request,
            "documents/esign/not_yours.html",
            {"waiting": [i for i in esign.my_items(request.user) if i.title.startswith("Sign: ")]},
            status=404,
        )
    envelope = slot.envelope
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "sign":
                # One transaction: a refused signature (a mistyped name, no
                # consent, not their turn) also undoes the picture it made,
                # so a saved signature only changes when the person signs.
                with transaction.atomic():
                    adopted = _picture_for_signing(request)
                    esign.sign(
                        slot,
                        actor=request.user,
                        typed_name=request.POST.get("typed_name", ""),
                        consent=request.POST.get("consent") == "on",
                        factor=fresh_mfa.fresh_type(request),
                        fingerprint=request.POST.get("fingerprint", ""),
                        adopted=adopted,
                        consent_version=request.POST.get("consent_version", ""),
                        finish=False,
                        request=request,
                    )
                esign.finish_if_signed(envelope)
                messages.success(request, "Signed. Thank you.")
            elif action == "decline":
                esign.decline(
                    slot, actor=request.user, reason=request.POST.get("reason", ""), request=request
                )
                messages.success(request, "Declined. The board was told.")
            else:
                raise Http404
        except PermissionDenied:
            raise Http404 from None
        except esign.EsignError as exc:
            messages.error(request, str(exc))
        return redirect("signature_sign", pk=slot.pk)
    st = esign.state(envelope)
    mine = st.slot_state(slot)
    prior = (
        [s for s in st.slots if s.status == esign.SIGNED and s.slot.position < slot.position]
        if envelope.order == SigningOrder.SEQUENTIAL
        else [s for s in st.slots if s.status == esign.SIGNED]
    )
    return render(
        request,
        "documents/esign/sign.html",
        {
            "envelope": envelope,
            "slot": slot,
            "st": st,
            "mine": mine,
            "prior": prior,
            "consent_label": esign.CONSENT_LABEL,
            "consent_text": esign.CONSENT_TEXT,
            "consent_version": esign.CONSENT_VERSION,
            "signed": SignedDocument.objects.filter(envelope=envelope).first(),
            "letter_next": board_letters.next_step(envelope, request.user),
            "can_sign": policy.can(request.user, "esign.sign"),
            "today": timezone.localdate(),
            # D142: the capacity this signature will record, shown before
            # the signer confirms.
            "signing_as": esign.signing_as(slot).line
            if mine is not None and mine.status == esign.READY
            else "",
            **_picture_context(request.user, slot),
        },
    )


@csrf_exempt  # checked inside, once the upload limits are set (core.uploads.limit_uploads)
@login_required
def signature_verify(request):
    """Verify a signed document: upload a copy (hashed in memory, never
    stored), or look a signing up by its ID."""
    if not policy.can(request.user, "esign.verify"):
        raise Http404
    if request.method == "POST":
        from core.uploads import limit_uploads

        if not limit_uploads(request, esign.VERIFY_MAX_BYTES):
            # Answered before anything reads the body.
            messages.error(request, "That file is too large to be a signed document from here.")
            return redirect("signature_verify")
    return _signature_verify(request)


@csrf_protect
def _signature_verify(request):
    result = None
    by_ref = None
    ref = (request.GET.get("ref") or "").strip()
    looked_up = False
    try:
        if request.method == "POST":
            upload = request.FILES.get("copy")
            if getattr(request, "upload_too_large", False):
                messages.error(request, "That file is too large to be a signed document from here.")
            elif upload is None:
                messages.error(request, "Choose the PDF to check.")
            elif upload.size > esign.VERIFY_MAX_BYTES:
                messages.error(request, "That file is too large to be a signed document from here.")
            else:
                data = upload.read(esign.VERIFY_MAX_BYTES + 1)
                result = esign.verify_copy(data, actor=request.user, request=request)
        elif ref:
            looked_up = True
            by_ref = esign.verify_ref(ref, actor=request.user, request=request)
    except esign.EsignError as exc:
        messages.error(request, str(exc))
    envelope = (result.envelope if result else None) or by_ref
    details = bool(envelope) and (
        (result is not None and result.outcome == "genuine")
        or esign.show_details(request.user, envelope)
        # D-VERIFY-PUBLIC: a completed signing's title and signers are
        # shown to anyone holding its code (as on the public page).
        or (by_ref is not None and SignedDocument.objects.filter(envelope=by_ref).exists())
    )
    return render(
        request,
        "documents/esign/verify.html",
        {
            "result": result,
            "by_ref": by_ref,
            "looked_up": looked_up,
            "ref": ref[:20],
            "details": details,
            "by_ref_state": esign.state(by_ref) if by_ref else None,
            "by_ref_signed": SignedDocument.objects.filter(envelope=by_ref).first()
            if by_ref
            else None,
            "by_ref_short": esign.short_copy(SignedDocument.objects.filter(envelope=by_ref).first())
            if by_ref
            else None,
            "replaced": esign.replaced_words(envelope) if details else "",
            "result_state": esign.state(result.envelope) if result and result.envelope else None,
            "max_mb": esign.VERIFY_MAX_BYTES // (1024 * 1024),
        },
    )


# --- Signature pictures (D-ESIGN-ART) ------------------------------------------------------

PICK = "picture"  # the signing form's choice: "saved", a style key, "drawn" or "none"


def _picture_for_signing(request):
    """The picture the signer chose on the signing form, made (and saved
    when ticked) first; None for "typed name only"."""
    choice = request.POST.get(PICK, "none")
    if choice in ("", "none"):
        return None
    if choice == "saved":
        adopted = esign.adopted_for(request.user)
        if adopted is None:
            raise esign.EsignError("You have no saved signature: choose a style or draw one.")
        return adopted
    return esign.adopt(
        actor=request.user,
        style=choice,
        strokes=request.POST.get("strokes", ""),
        saved=request.POST.get("save_picture") == "on",
        request=request,
    )


def _picture_context(user, slot=None) -> dict:
    saved = esign.adopted_for(user)
    return {
        "saved_picture": saved,
        "picture_styles": signature_art.style_choices(),
        "picture_default": "saved" if saved else next(iter(signature_art.STYLES)),
        "picture_spot": bool(slot is not None and slot.spot is not None),
    }


@login_required
def my_signature(request):
    """My signature (My profile): the saved signature picture, adopt a style
    or draw one, or remove it. Board and committee members (who sign)."""
    if not policy.can(request.user, "esign.sign"):
        raise Http404
    if request.method == "POST":
        try:
            if request.POST.get("action") == "remove":
                esign.remove_adopted(actor=request.user, request=request)
                messages.success(request, "Your saved signature was removed.")
            else:
                esign.adopt(
                    actor=request.user,
                    style=request.POST.get(PICK, ""),
                    strokes=request.POST.get("strokes", ""),
                    saved=True,
                    request=request,
                )
                messages.success(request, "Saved. This is your signature from now on.")
        except esign.EsignError as exc:
            messages.error(request, str(exc))
        return redirect("my_signature")
    return render(
        request,
        "documents/esign/my_signature.html",
        {
            **_picture_context(request.user),
            "first_style": next(iter(signature_art.STYLES)),
            "person": getattr(request.user, "person", None),
        },
    )


def _png(data: bytes) -> HttpResponse:
    response = HttpResponse(data, content_type="image/png")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def signature_style_preview(request, style):
    """The signer's own name in one style (nothing stored)."""
    if not policy.can(request.user, "esign.sign"):
        raise Http404
    try:
        return _png(esign.style_preview(request.user, style))
    except (esign.EsignError, signature_art.ArtError):
        raise Http404 from None


@login_required
def signature_picture(request, pk):
    """One of the signer's own signature pictures (anyone else: 404)."""
    if not policy.can(request.user, "esign.sign"):
        raise Http404
    adopted = esign.own_adopted(request.user, pk)
    if adopted is None:
        raise Http404
    return _png(bytes(adopted.png))
