"""Pages of amendment ballots (governance/amendments.py, owner 2026-12-18).

Everyone who may see votes reads an open ballot and the owners on the deed
cast it; drafts exist only for the board (anyone else gets a 404). Every
POST goes through the service, which checks the permission again.
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_POST

from community.models import Person
from core import policy
from core.scoping import system_access
from governance import amendment_booklet as booklet
from governance import amendments, redline
from governance.models import Meeting
from governance.models_amendments import (
    AmendDocument,
    AmendKind,
    Amendment,
    AmendmentBallot,
    AmendmentBallotStatus,
)


class BallotForm(forms.Form):
    title = forms.CharField(max_length=200, label="Title")
    purpose = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 5}),
        max_length=amendments.TEXT_LIMIT,
        label="What the amendments are for",
        help_text="The cover letter and the ballot email open with this, in your words.",
    )
    meeting = forms.ModelChoiceField(
        queryset=Meeting.objects.none(),
        label="Owners' meeting",
        help_text="Ballots before the meeting are absentee ballots and close when it starts.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["meeting"].queryset = Meeting.objects.filter(
            pk__in=[m.pk for m in amendments.coming_meetings()]
        ).order_by("starts_at")
        self.fields["meeting"].label_from_instance = lambda m: (
            f"{m.title} ({m.starts_at:%b %-d, %Y})"
        )


class AmendmentForm(forms.Form):
    document = forms.ChoiceField(choices=AmendDocument.choices, label="Document")
    kind = forms.ChoiceField(choices=AmendKind.choices, label="Type of change")
    section = forms.CharField(max_length=20, label="Section", help_text="For example 5.1.")
    heading = forms.CharField(max_length=200, required=False, label="Heading (optional)")
    summary = forms.CharField(
        max_length=160,
        required=False,
        label="In one line, what changes for owners (optional)",
    )
    current_text = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        required=False,
        max_length=amendments.TEXT_LIMIT,
        label="What it says today",
        help_text="Leave empty for a new section.",
    )
    proposed_text = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        required=False,
        max_length=amendments.TEXT_LIMIT,
        label="Proposed text",
        help_text="The whole section as it would read. Leave empty to strike it.",
    )
    applies_instead = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 2}),
        required=False,
        max_length=amendments.TEXT_LIMIT,
        label="Once struck, what applies instead",
        help_text="Strike only: the Act, another section, or nothing.",
    )
    moves_to_document = forms.ChoiceField(
        choices=[("", "-"), *AmendDocument.choices],
        required=False,
        label="Moves to",
        help_text="Move only.",
    )
    moves_to_section = forms.CharField(
        max_length=20, required=False, label="Section there", help_text="Move only."
    )
    reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=amendments.TEXT_LIMIT,
        label="Reason",
    )
    impact = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=amendments.TEXT_LIMIT,
        label="Impact on owners",
    )
    special_matter = forms.ChoiceField(
        choices=[("no", "No"), ("yes", "Yes")],
        widget=forms.RadioSelect,
        label="Does this change a use of a home, an allocated interest, a boundary or a "
        "Declarant right?",
        help_text=f"Such a change needs every affected owner and the Declarant "
        f"({amendments.DECLARANT_CITATION}), so the ballot can't open with it. If you are "
        "not sure, ask the association's attorney before answering No.",
    )


def _ballot(request, pk) -> AmendmentBallot:
    policy.require(request.user, "vote.view")
    ballot = get_object_or_404(amendments.visible_ballots(request.user), pk=pk)
    return ballot


def _managed(request, pk) -> AmendmentBallot:
    ballot = _ballot(request, pk)
    if not policy.can(request.user, "vote.manage"):
        raise Http404
    return ballot


def _run(request, fn, ok: str):
    try:
        result = fn()
    except amendments.AmendmentNotYet as exc:
        messages.info(request, str(exc))
        return None
    except amendments.AmendmentError as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, ok)
    return result


def _is_teller(user, ballot) -> bool:
    from governance import amendment_paper, statute_rules

    # A teller who is no longer independent (became a director, manager or an
    # owner on the ballot) loses the teller's view too, not only the actions.
    return amendment_paper.is_teller(user, ballot) and not statute_rules._not_independent(
        amendment_paper._person(user)
    )


def _shown(a: Amendment) -> dict:
    """An amendment with its redline ready for the page."""
    return {
        "a": a,
        "note": amendments.KIND_NOTES.get(a.kind, ""),
        "redline": redline.html(a.current_text, a.proposed_text)
        if a.kind == AmendKind.CHANGE or a.reworded
        else "",
        "current": redline.paragraphs(a.current_text),
        "proposed": redline.paragraphs(a.proposed_text),
        "moves_to": AmendDocument(a.moves_to_document).label if a.moves_to_document else "",
        # Easier to read (owner 2026-12-21): the same words as the booklet.
        "tag": booklet.tag_of(a),
        "where": booklet.where_of(a),
        "brief": booklet.in_brief(a),
    }


@login_required
def amendment_new(request):
    policy.require(request.user, "vote.manage")
    form = BallotForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            ballot = amendments.create_ballot(
                actor=request.user, request=request, **form.cleaned_data
            )
        except amendments.AmendmentError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Ballot created as a draft. Now add the amendments.")
            return redirect("amendment_ballot", pk=ballot.pk)
    return render(
        request,
        "governance/amendment_new.html",
        {"form": form, "meetings": amendments.coming_meetings()},
    )


@login_required
def amendment_ballot(request, pk):
    ballot = _ballot(request, pk)
    user = request.user
    manage = policy.can(user, "vote.manage")
    state = amendments.state(ballot)
    rows = [_shown(a) for a in amendments.amendments(ballot)]
    page = (
        amendments.ballot_page(ballot, user)
        if state == "open"
        else {"rows": [], "lots": [], "can_vote": False}
    )
    by_id = {r["amendment"].pk: r for r in page["rows"]}
    for row in rows:
        mine = by_id.get(row["a"].pk)
        row["mine"] = mine["mine"] if mine else []
        row["can_vote"] = bool(mine and mine["can_vote"])
        row["lot_ids"] = mine.get("lot_ids", set()) if mine else set()
    is_teller = _is_teller(user, ballot)
    results = (
        amendments.results(ballot)
        if state == "certified" or (state == "counting" and is_teller)
        else []
    )
    context = {
        "ballot": ballot,
        "state": state,
        "state_label": amendments.STATE_LABELS[state],
        "rows": rows,
        "page": page,
        "manage": manage,
        "is_teller": is_teller,
        "results": results,
        "turnout": amendments.turnout(ballot)
        if state in ("open", "counting") and policy.can(user, "vote.turnout")
        else None,
        "kind_notes": amendments.KIND_NOTES,
    }
    if state != "draft":
        from governance import amendment_copies, amendment_paper

        # The home's signed copies of its online ballots (owner 2026-12-19).
        context["copies"] = [
            {"copy": c, "file": amendment_copies.file_of(c)}
            for c in amendment_copies.visible(ballot, user)
        ]
        context["copies_missing"] = amendment_copies.missing_lots(ballot, user)

        if is_teller:
            context["paper_scans"] = amendment_paper.scans(ballot)
        elif policy.can(user, "vote.turnout"):
            context["paper_counts"] = amendment_paper.counts(ballot)
    if manage and state == "draft":
        context.update(
            {
                "ballot_form": BallotForm(
                    initial={
                        "title": ballot.title,
                        "purpose": ballot.purpose,
                        "meeting": ballot.meeting_id,
                    }
                ),
                "amendment_form": AmendmentForm(),
                # The status first: it rebuilds the library the sections are read from.
                "section_status": {
                    doc: amendments.library_status(doc) for doc in AmendDocument.values
                },
                "sections": {doc: amendments.library_sections(doc) for doc in AmendDocument.values},
                "documents": AmendDocument.choices,
                "teller_choices": amendments.teller_choices(),
                "closes_default": amendments.default_closes_at(ballot),
                "notice": _notice_state(ballot),
            }
        )
    if state == "certified":
        from governance import amendment_record

        record = amendment_record.status(ballot)
        context["record"] = record
        if manage and record["to_record"]:
            context["signed_form"] = SignedForm()
            context["recorded_form"] = RecordedForm()
    if manage and state in ("open", "counting"):
        # The teller can't finish the count: the board names another.
        context["teller_problem"] = amendments.teller_problem(ballot)
        if context["teller_problem"]:
            context["teller_choices"] = amendments.teller_choices()
    if state == "counting":
        from governance import statute_rules

        context["meeting_problem"] = statute_rules.meeting_problem(ballot.meeting)
        teller_login = None
        if ballot.teller_id:
            with system_access("teller login"):
                teller = Person.objects.select_related("user").get(pk=ballot.teller_id)
            teller_login = teller.user is not None and teller.user.is_active
        context["certify"] = not context["meeting_problem"] and (
            is_teller or (manage and teller_login is False)
        )
        context["certify_on_paper"] = not is_teller
    return render(request, "governance/amendment_ballot.html", context)


@login_required
@require_POST
def amendment_ballot_edit(request, pk):
    ballot = _managed(request, pk)
    form = BallotForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Give the ballot a title, its purpose and the meeting.")
        return redirect("amendment_ballot", pk=ballot.pk)
    _run(
        request,
        lambda: amendments.update_ballot(
            ballot, actor=request.user, request=request, **form.cleaned_data
        ),
        "Ballot saved.",
    )
    return redirect("amendment_ballot", pk=ballot.pk)


@login_required
@require_POST
def amendment_sections(request, pk):
    ballot = _managed(request, pk)
    _run(
        request,
        lambda: amendments.add_sections(
            ballot,
            document=request.POST.get("document", ""),
            sections=request.POST.getlist("sections"),
            actor=request.user,
            request=request,
        ),
        "Sections added with today's text. Write each change, its reason and its impact.",
    )
    return redirect(reverse("amendment_ballot", args=[ballot.pk]) + "#amendments")


def _notice_state(ballot) -> dict:
    """Where the meeting's notice stands, for the "Open the ballot" steps (owner 2026-12-20:
    a step still to do reads as one, never as an error)."""
    from django.utils import timezone

    from governance import services, statute_rules

    meeting = ballot.meeting
    matters = {f"amendment:{a.pk}" for a in amendments.amendments(ballot)}
    unnamed = bool(
        matters & set(services.notice_unnamed(meeting))
    ) or services.notice_letters_dropped(meeting)
    by = statute_rules.notice_deadline(meeting)
    sent = meeting.notice_sent_at
    given = None if unnamed else services.notice_given_at(meeting, matters)
    return {
        "sent": sent,
        "given": given,
        "by": by,
        "in_time": given is not None and given <= by,
        "late": (given is not None and given > by) or (given is None and timezone.now() > by),
        # Sent, but its letters are not marked mailed: not yet notice to everyone.
        "letters": sent is not None and given is None and not unnamed,
        # Sent before these amendments were added: a second notice names them.
        "unnamed": unnamed,
    }


def _amendment_page(request, ballot, form, amendment=None, status=200):
    amendments.refresh_library()
    return render(
        request,
        "governance/amendment_edit.html",
        {
            "ballot": ballot,
            "form": form,
            "amendment": amendment,
            "kind_notes": amendments.KIND_NOTES,
            "kinds": [
                {"value": k, "label": label, "note": amendments.KIND_NOTES.get(k, "")}
                for k, label in AmendKind.choices
            ],
            "documents": AmendDocument.choices,
            # Today's text of each section the portal can read, filled in as the board picks a
            # section (owner 2026-12-20: a guided form). Board-only page; governing documents.
            "today_text": {
                doc: {s["section"]: s["text"] for s in amendments.library_sections(doc)}
                for doc in AmendDocument.values
            },
            "preview": _shown(amendment) if amendment is not None else None,
        },
        status=status,
    )


@login_required
def amendment_add(request, pk):
    ballot = _managed(request, pk)
    if ballot.status != AmendmentBallotStatus.DRAFT:
        raise Http404
    form = AmendmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            amendments.save_amendment(
                ballot, form.cleaned_data, actor=request.user, request=request
            )
        except amendments.AmendmentError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Amendment added.")
            return redirect(reverse("amendment_ballot", args=[ballot.pk]) + "#amendments")
    return _amendment_page(request, ballot, form)


@login_required
def amendment_edit(request, pk, aid):
    ballot = _managed(request, pk)
    if ballot.status != AmendmentBallotStatus.DRAFT:
        raise Http404
    amendment = get_object_or_404(Amendment, pk=aid, ballot=ballot)
    if request.method == "POST":
        form = AmendmentForm(request.POST)
        if form.is_valid():
            try:
                amendments.save_amendment(
                    ballot,
                    form.cleaned_data,
                    amendment=amendment,
                    actor=request.user,
                    request=request,
                )
            except amendments.AmendmentError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Amendment saved.")
                return redirect(
                    reverse("amendment_ballot", args=[ballot.pk])
                    + f"#amendment-{amendment.position}"
                )
    else:
        form = AmendmentForm(initial={k: getattr(amendment, k) for k in amendments.FIELDS})
    return _amendment_page(request, ballot, form, amendment)


@login_required
@require_POST
def amendment_remove(request, pk, aid):
    ballot = _managed(request, pk)
    amendment = get_object_or_404(Amendment, pk=aid, ballot=ballot)
    _run(
        request,
        lambda: amendments.remove_amendment(amendment, actor=request.user, request=request),
        "Amendment taken off the ballot.",
    )
    return redirect(reverse("amendment_ballot", args=[ballot.pk]) + "#amendments")


@login_required
@require_POST
def amendment_teller(request, pk):
    ballot = _managed(request, pk)
    try:
        person_id = int(request.POST.get("person", ""))
    except ValueError:
        messages.error(request, "Choose the teller.")
        return redirect("amendment_ballot", pk=ballot.pk)
    with system_access("teller"):
        person = Person.objects.filter(pk=person_id).first()
    if person is None:
        messages.error(
            request, "Choose a current owner who is neither on the board nor the manager."
        )
        return redirect("amendment_ballot", pk=ballot.pk)
    _run(
        request,
        lambda: amendments.name_teller(ballot, person=person, actor=request.user, request=request),
        "Teller named.",
    )
    return redirect(reverse("amendment_ballot", args=[ballot.pk]) + "#teller")


@login_required
@require_POST
def amendment_open(request, pk):
    from governance import statute_rules

    ballot = _managed(request, pk)
    closes = statute_rules.parse_local(request.POST.get("closes_at", ""))
    result = _run(
        request,
        lambda: amendments.open_ballot(
            ballot, closes_at=closes, actor=request.user, request=request
        ),
        "Ballot open. Owners are emailed a personal link; homes no email reaches get the "
        "cover letter through Paper mail.",
    )
    del result
    return redirect("amendment_ballot", pk=ballot.pk)


@login_required
@require_POST
def amendment_cast(request, pk):
    ballot = _ballot(request, pk)
    try:
        lot_id = int(request.POST.get("lot", ""))
    except ValueError:
        messages.error(request, "Choose which of your homes this ballot is for.")
        return redirect("amendment_ballot", pk=ballot.pk)
    choices = {}
    for a in amendments.amendments(ballot):
        choices[a.pk] = request.POST.get(f"q{a.pk}", "")
    _run(
        request,
        lambda: amendments.cast(
            ballot, lot_id=lot_id, choices=choices, actor=request.user, request=request
        ),
        "Ballot recorded. Ballots cannot be changed.",
    )
    return redirect("amendment_ballot", pk=ballot.pk)


@login_required
@require_POST
def amendment_certify(request, pk):
    ballot = _ballot(request, pk)
    on_paper = not _is_teller(request.user, ballot)
    _run(
        request,
        lambda: amendments.certify(ballot, actor=request.user, on_paper=on_paper, request=request),
        "Count certified. The results are now shown to owners.",
    )
    return redirect("amendment_ballot", pk=ballot.pk)


# --- Recording and the documents as amended (release 3, D-AMEND-RECORD) --------------------


class SignedForm(forms.Form):
    on = forms.DateField(label="Date signed", widget=forms.DateInput(attrs={"type": "date"}))
    office = forms.CharField(
        max_length=60, label="Office of the officer who signed", initial="President"
    )
    note = forms.CharField(
        max_length=300, required=False, label="Why this replaces the date already recorded"
    )


class RecordedForm(forms.Form):
    on = forms.DateField(label="Date recorded", widget=forms.DateInput(attrs={"type": "date"}))
    instrument = forms.CharField(
        max_length=80,
        label="Instrument number",
        help_text="As stamped by the Recorder of Deeds (add the book and page, if given).",
    )
    note = forms.CharField(
        max_length=300, required=False, label="Why this replaces the date already recorded"
    )


@login_required
def amendment_instrument(request, pk):
    """The instrument to sign and record (board): every amendment that passed."""
    from django.http import HttpResponse

    from governance import amendment_record

    ballot = _managed(request, pk)
    try:
        data = amendment_record.instrument_pdf(ballot, actor=request.user)
    except amendments.AmendmentError as exc:
        messages.error(request, str(exc))
        return redirect(amendments.page_url(ballot) + "#recording")
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="amendment-{ballot.pk}-to-record.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def amendment_signed(request, pk):
    from governance import amendment_record

    ballot = _managed(request, pk)
    form = SignedForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Give the date it was signed and the officer's office.")
    else:
        _run(
            request,
            lambda: amendment_record.record_signed(
                ballot,
                on=form.cleaned_data["on"],
                office=form.cleaned_data["office"],
                note=form.cleaned_data["note"],
                actor=request.user,
                request=request,
            ),
            "Signing date recorded. Next, record it in the county and add the recorded copy.",
        )
    return redirect(amendments.page_url(ballot) + "#recording")


@csrf_exempt
@login_required
@require_POST
def amendment_recorded(request, pk):
    """The county recorded the instrument (its date, number and the copy)."""
    from core.uploads import limit_uploads

    ok = limit_uploads(request, RECORDED_COPY_BYTES)
    return _amendment_recorded(request, pk, ok)


RECORDED_COPY_BYTES = 25 * 1024 * 1024


@csrf_protect
def _amendment_recorded(request, pk, ok):
    from governance import amendment_record

    ballot = _managed(request, pk)
    if not ok or getattr(request, "upload_too_large", False):
        messages.error(request, "The recorded copy must be 25 MB or smaller.")
        return redirect(amendments.page_url(ballot) + "#recording")
    form = RecordedForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Give the date it was recorded and the instrument number.")
    else:
        _run(
            request,
            lambda: amendment_record.record_recorded(
                ballot,
                on=form.cleaned_data["on"],
                instrument=form.cleaned_data["instrument"],
                uploaded=request.FILES.get("file"),
                note=form.cleaned_data["note"],
                actor=request.user,
                request=request,
            ),
            "Recorded. The Declaration amendments are in effect from the recorded date, and the "
            "documents now read as amended.",
        )
    return redirect(amendments.page_url(ballot) + "#recording")


@login_required
def amendment_as_amended(request, document):
    """A governing document as it reads today, every amendment in effect applied."""
    from governance import amendment_record

    policy.require(request.user, "vote.view")
    if document not in AmendDocument.values:
        raise Http404
    sections = amendment_record.as_amended(document)
    return render(
        request,
        "governance/amendment_as_amended.html",
        {
            "document": document,
            "document_label": AmendDocument(document).label,
            "sections": sections,
            "amended": sum(1 for s in sections if s["amended_on"]),
            "others": [(v, label) for v, label in AmendDocument.choices if v != document],
        },
    )


@login_required
@require_GET
def amendment_copy_file(request, pk, copy_id):
    """A home's signed copy of its ballot: its owners only (through scoping;
    anyone else, the board side included, gets a 404), streamed after the
    check, never cached."""
    from documents.attachments import serve
    from governance import amendment_copies
    from governance.models_amendment_copy import AmendmentBallotCopy

    ballot = _ballot(request, pk)
    copy = get_object_or_404(
        AmendmentBallotCopy.objects.for_user(request.user).filter(ballot=ballot), pk=copy_id
    )
    if not amendment_copies.may_open(copy, request.user):
        raise Http404
    found = amendment_copies.file_of(copy)
    if found is None:
        raise Http404
    return serve(request, copy, found.pk)


@login_required
def amendment_booklet(request, pk):
    """The changes booklet in color (owner 2026-12-21: "a color version if
    everyone can get a color version through email/the portal"): anyone who
    can see the ballot; a draft only the board (``visible_ballots``)."""
    from django.http import HttpResponse

    ballot = _ballot(request, pk)
    if not amendments.amendments(ballot):
        raise Http404
    data = booklet.pdf_bytes(ballot, color=True)
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="amendments-{ballot.pk}-booklet.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def amendment_copy_make(request, pk):
    """An owner asks for a copy the portal could not make when they voted."""
    from governance import amendment_copies

    ballot = _ballot(request, pk)
    try:
        lot_id = int(request.POST.get("lot", ""))
    except ValueError:
        raise Http404 from None
    if lot_id not in {lot.pk for lot in amendment_copies.missing_lots(ballot, request.user)}:
        raise Http404
    try:
        amendment_copies.make(ballot, lot_id=lot_id, actor=request.user, request=request)
    except amendment_copies.CopyError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Your signed copy is ready below, and on its way by email.")
    return redirect(reverse("amendment_ballot", args=[ballot.pk]) + "#copies")
