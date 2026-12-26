"""Add a document (D-ADD-DOC): upload, what it is, and where it goes. The
form it goes to is the portal's own (documents.add_places)."""

import logging

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render

from audit.services import record_event
from community.forms import PersonChoiceField
from community.home_picker import HomeField
from community.models import Lot, Person
from core import policy
from documents import add_document as adding
from documents import add_places as places
from documents.heic import EXTENSIONS
from documents.models import AddedDocument
from documents.services import DocumentError, scan_allows_download
from documents.validation import download_filename
from operations import bills

logger = logging.getLogger(__name__)


class AddForm(forms.Form):
    file = forms.FileField(
        label="The document",
        help_text=(
            "PDF, photo (JPG, PNG, HEIC or WebP), Word (.docx), Excel (.xlsx), CSV, text, or a "
            "bank's OFX or QFX file. Up to 25 MB."
        ),
        widget=forms.ClearableFileInput(
            attrs={"accept": ",".join(f".{ext}" for ext in sorted(adding.ALLOWED | EXTENSIONS))}
        ),
    )


@login_required
def add_document(request):
    policy.require(request.user, adding.PERMISSION)
    form = AddForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            added = adding.upload(
                form.cleaned_data["file"],
                actor=request.user,
                by_hand=request.POST.get("how") == "hand",
                request=request,
            )
        except DocumentError as exc:
            form.add_error("file", str(exc))
        else:
            return redirect("added_document", pk=added.pk)
    return render(
        request,
        "documents/add/upload.html",
        {
            "form": form,
            "ai_ready": adding.ai_ready(),
            "ai_unconfirmed": bills.ai_unconfirmed(),
            "keep_days": adding.KEEP_DAYS,
            "read_pages": adding.READ_PAGES,
            "waiting": [
                {
                    "added": a,
                    "place": places.current(a, request.user, request),
                    "until": adding.expires_at(a),
                }
                for a in map(adding.settle, adding.open_uploads(request.user))
            ],
        },
    )


def _mine(request, pk) -> AddedDocument:
    added = adding.for_user(pk, request.user)
    if added is None:
        raise Http404
    return added


@login_required
def added_document(request, pk):
    """What it is and where it goes: agree, pick another place, or remove it."""
    added = adding.settle(_mine(request, pk))
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "open":
                # The place the page showed: a reading that ended meanwhile
                # never sends the file somewhere the person didn't agree to.
                shown = request.POST.get("place", "")
                now = places.current(added, request.user, request)
                if now is None or now.key != shown:
                    messages.warning(request, "This page had changed: look at it again.")
                    return redirect("added_document", pk=added.pk)
                # Filed by hand, and AI reading came on after the page was shown without
                # its warning: say it first (#617).
                sends = added.by_hand and places.sent_to_ai(now, added)
                if sends and "warned" not in request.POST:
                    messages.warning(request, "This page had changed: look at it again.")
                    return redirect("added_document", pk=added.pk)
                return redirect(
                    places.open_place(
                        added,
                        request.POST.get("choice", ""),
                        actor=request.user,
                        request=request,
                    )
                )
            if action == "choose":
                place = places.choose(
                    added, request.POST.get("place", ""), actor=request.user, request=request
                )
                if not place.asks and not (added.by_hand and places.sent_to_ai(place, added)):
                    return redirect(places.open_place(added, actor=request.user, request=request))
            elif action == "rescan":
                added = adding.rescan(added, actor=request.user)
                if scan_allows_download(added.scan_result):
                    messages.success(request, "The file passed its malware scan.")
                else:
                    messages.warning(
                        request,
                        "The malware scan still gave no answer. Try again in a few minutes.",
                    )
            elif action == "remove":
                adding.remove(added, actor=request.user, request=request)
                messages.success(request, "Removed. The file is deleted.")
                return redirect("add_document")
            else:
                raise Http404
        except DocumentError as exc:
            messages.error(request, str(exc))
            if adding.for_user(added.pk, request.user) is None:
                return redirect("add_document")
        return redirect("added_document", pk=added.pk)
    from core import background

    reading = added.state == AddedDocument.State.READING
    run = background.latest(adding.READ_RUN, adding.run_key(added)) if reading else None
    place = None if reading else places.current(added, request.user, request)
    choices, chosen = places.options(place, added) if place is not None else ([], "")
    offered = places.places_for(added, request.user, request)
    return render(
        request,
        "documents/add/choose.html",
        {
            "added": added,
            "reading": reading,
            "run": background.context(run) if run is not None else None,
            "place": place,
            "picked": bool(added.place),
            "no_reader": place is not None and places.cannot_read(place, added),
            "warn_ai": place is not None and added.by_hand and places.sent_to_ai(place, added),
            "facts": places.facts(added),
            "choices": choices,
            "chosen": chosen,
            "others": [p for p in offered if p != place],
            "vendor_note": places.vendor_note(added)
            if place is not None and place.key == "certificate"
            else None,
            "scan_waiting": not scan_allows_download(added.scan_result),
            "until": adding.expires_at(added),
        },
    )


@login_required
def added_file(request, pk):
    """The uploaded file, to compare with what was read: its uploader only."""
    added = _mine(request, pk)
    if not scan_allows_download(added.scan_result):
        raise Http404
    try:
        stream = added.file.open("rb")
    except Exception as exc:  # whatever the file store raises
        logger.warning("documents.added_unopened", extra={"exc_type": type(exc).__name__})
        raise Http404 from None
    record_event("document.added_opened", actor=request.user, request=request, target=added)
    inline = added.ext in adding.PICTURES_AND_PDF
    response = FileResponse(
        stream,
        as_attachment=not inline,
        filename=download_filename(added.original_filename, added.content_type),
        content_type=added.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        if inline
        else "default-src 'none'; sandbox"
    )
    return response


# Always kept in front of the details: these are not the owner's own words.
FROM_LETTER = "(Filed by the board or manager from a paper letter, which is attached.)\n\n"


class LetterForm(forms.Form):
    """A paper letter from an owner or resident, as a request in their name."""

    lot = HomeField(label="Home")
    person = PersonChoiceField(queryset=Person.objects.none(), label="Who wrote it")
    request_type = forms.ChoiceField(label="What is it about?")
    subject = forms.CharField(max_length=200)
    description = forms.CharField(
        label="Details",
        max_length=9_000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="What the letter says, in short. The person who wrote can read this.",
    )
    checked = forms.BooleanField(
        label="I checked who wrote the letter and which home it is about",
        help_text="The request is made in their name and says it was filed from a paper letter.",
    )

    def __init__(self, *args, user, **kwargs):
        from operations.models import RequestType

        super().__init__(*args, **kwargs)
        self.fields["lot"].queryset = Lot.objects.for_user(user).order_by(
            "street_address", "number"
        )
        self.fields["person"].queryset = Person.objects.for_user(user).filter(
            merged_into__isnull=True
        )
        self.fields["request_type"].choices = RequestType.choices

    def clean_person(self):
        person = self.cleaned_data["person"]
        if not person.user_id:
            raise forms.ValidationError(
                "This person has no login, so a request can't be made in their name. Go back and "
                "choose An official or legal notice to make it a board task instead, or invite "
                "them first."
            )
        return person


@login_required
def added_letter(request, pk):
    policy.require(request.user, "request.manage")
    policy.require(request.user, "inbox.act")
    from documents.attachments import attach
    from operations import services as operations

    added = _mine(request, pk)
    if added.place != "letter":
        raise Http404
    initial = None
    if request.method != "POST":
        lot = places.match_home(added, request.user)
        person = places.match_person(added, request.user, lot)
        initial = {
            "lot": lot,
            "person": person.pk if person else None,
            "request_type": "general",
            "subject": added.details.get("title", ""),
        }
    form = LetterForm(request.POST or None, user=request.user, initial=initial)
    if request.method != "POST" and added.details:
        for name in ("lot", "person", "subject"):
            if form.initial.get(name):
                form.fields[name].help_text = places.FROM_FILE
    if request.method == "POST" and form.is_valid():
        try:
            data = dict(form.cleaned_data)
            del data["checked"]
            data["description"] = FROM_LETTER + data["description"]
            operations.refuse_own_household(
                request.user,
                data["person"],
                operations.OperationsError,
                what="letter",
                request=request,
            )
            with adding.filing(added, actor=request.user, request=request) as step:
                item = operations.submit_request_for_person(
                    actor=request.user, request=request, **data
                )
                attach(
                    item,
                    step.file,
                    actor=request.user,
                    label="Letter received by mail",
                    allowed=set(places.BY_KEY["letter"].types),
                    request=request,
                )
                step.done(item)
        except (DocumentError, operations.OperationsError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Request made, with the letter attached.")
            return redirect("request_detail", pk=item.pk)
    return render(request, "documents/add/letter.html", {"form": form, "added": added})


class ArcPaperForm(forms.Form):
    """An owner's paper request to change their home, as an ARC request."""

    lot = HomeField(label="Home")
    person = PersonChoiceField(queryset=Person.objects.none(), label="The owner who asked")
    title = forms.CharField(label="Project", max_length=200)
    project_type = forms.ChoiceField(label="Type of project", required=False)
    description = forms.CharField(
        label="Details",
        max_length=9_000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="What the paper asks for, in short. The owner can read this.",
    )
    checked = forms.BooleanField(
        label="I checked who asked and which home it is about",
        help_text="The request is made in their name and says it was filed from a paper.",
    )

    def __init__(self, *args, user, **kwargs):
        from arc.services import active_project_types

        super().__init__(*args, **kwargs)
        self.fields["lot"].queryset = Lot.objects.for_user(user).order_by(
            "street_address", "number"
        )
        self.fields["person"].queryset = Person.objects.for_user(user).filter(
            merged_into__isnull=True
        )
        names = [t.name for t in active_project_types()] or ["Other"]
        self.fields["project_type"].choices = [
            ("", "Not sure: leave it for the review"),
            *((n, n) for n in names),
        ]


FROM_PAPER = "(Filed by the board or manager from the owner's paper, which is attached.)\n\n"


@login_required
def added_arc(request, pk):
    policy.require(request.user, "arc.intake")
    policy.require(request.user, "inbox.act")
    from arc import services as arc
    from documents.attachments import attach
    from operations import services as operations

    added = _mine(request, pk)
    if added.place != "arc":
        raise Http404
    initial = None
    if request.method != "POST":
        lot = places.match_home(added, request.user)
        person = places.match_owner(added.details.get("person", ""), lot)
        initial = {
            "lot": lot,
            "person": person.pk if person else None,
            "title": added.details.get("title", ""),
            "project_type": places.match_project_type(added.details.get("project_type", "")),
        }
    form = ArcPaperForm(request.POST or None, user=request.user, initial=initial)
    if request.method != "POST" and added.details:
        for name in ("lot", "person", "title", "project_type"):
            if form.initial.get(name):
                form.fields[name].help_text = places.FROM_FILE
    if request.method == "POST" and form.is_valid():
        data = dict(form.cleaned_data)
        del data["checked"]
        data["description"] = FROM_PAPER + data["description"]
        try:
            # Before the transaction, so the audit keeps the refusal.
            operations.refuse_own_household(
                request.user, data["person"], arc.ArcError, what="paper", request=request
            )
            with adding.filing(added, actor=request.user, request=request) as step:
                item = arc.create_request_for_owner(actor=request.user, request=request, **data)
                attach(
                    item,
                    step.file,
                    actor=request.user,
                    label="Request received on paper",
                    allowed=set(places.BY_KEY["arc"].types),
                    request=request,
                )
                step.done(item)
        except (DocumentError, arc.ArcError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "ARC request made, with the paper attached.")
            return redirect("arc_detail", pk=item.pk)
    return render(request, "documents/add/arc.html", {"form": form, "added": added})
