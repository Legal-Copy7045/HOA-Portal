"""Paper ARC forms emailed to the association inbox (0.71.0 part D): the
reviewer's check on the ARC request page, the scan's files, and the blank
paper application staff print for a home (``arc.paper``)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from arc import paper, paper_sender, signoffs
from arc.models import ArcPaperScan, ArcRequest
from audit.services import record_event
from core import policy
from documents import attachments


def _request_and_scan(request, pk, scan_id) -> tuple[ArcRequest, ArcPaperScan]:
    """The request through its own scoping (404 out of scope), then the scan
    through the paper scoping (only ``arc.paper_confirm`` sees any; 404)."""
    req = get_object_or_404(ArcRequest.objects.for_user(request.user), pk=pk)
    scan = get_object_or_404(
        ArcPaperScan.objects.for_user(request.user).select_related("email"),
        pk=scan_id,
        arc_request=req,
    )
    return req, scan


def panel_context(user, req: ArcRequest) -> dict:
    """For the ARC request page: the status everyone who sees the request
    sees, and the scans with their check form for those who may check."""
    data = {"paper_waiting": paper.waiting_count(req)}
    if paper.may_check(user, req):
        scans = paper.scans_for(req)
        rows = signoffs.summary(req)["rows"]
        asked = {row.lot_id for row in rows if row.lot_id}
        for scan in scans:
            scan.files = paper.email_files(scan) if scan.state == "received" else []
            scan.own_email = scan.state == "received" and paper.sent_it(user, scan)
            if scan.state == "received" and not scan.own_email:
                scan.sender = paper_sender.for_request(scan.email, req, asked)
        data["paper_scans"] = scans
        data["paper_rows"] = rows
    return data


@login_required
@require_POST
def arc_paper_check(request, pk, scan_id, action):
    req, scan = _request_and_scan(request, pk, scan_id)
    user = request.user
    if not paper.may_check(user, req):
        raise PermissionDenied
    try:
        if action == "confirm":
            rows = []
            for value in request.POST.getlist("signoff")[: paper.MAX_ROWS]:
                if not value.isdigit():
                    continue
                sid = int(value)
                rows.append(
                    paper.Row(
                        signoff_id=sid,
                        signer_name=request.POST.get(f"name_{sid}", ""),
                        signed_on=request.POST.get(f"signed_on_{sid}", ""),
                        objection=request.POST.get(f"objection_{sid}") == "1",
                        comment=request.POST.get(f"comment_{sid}", ""),
                    )
                )
            check = paper.confirm(scan, user, rows, request=request)
            messages.success(request, "Checked. The acknowledgments are recorded from the form.")
            for words in paper.old_form_words(check):
                messages.warning(request, words)
        elif action == "keep":
            paper.keep_only(scan, user, note=request.POST.get("note", ""), request=request)
            messages.success(request, "Kept with the request. Nothing was recorded from it.")
        elif action == "return":
            paper.return_to_inbox(scan, user, note=request.POST.get("note", ""), request=request)
            messages.success(request, "Returned to the Inbox for sorting.")
        else:
            raise Http404
    except paper.PaperError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("arc_detail", args=[req.pk]) + "#paper-forms")


@login_required
def arc_paper_file(request, pk, scan_id, file_id):
    """A file of an emailed paper form, for the people who check it: streamed
    only after both scoped checks, only while it waits for its check, and
    only while released (never quarantined, never before a clean scan)."""
    req, scan = _request_and_scan(request, pk, scan_id)
    if not paper.may_check(request.user, req):
        raise Http404
    if not paper.waiting(scan):
        # Checked: a form returned to the Inbox was not for this request, and a
        # kept or confirmed one is on the request as its signed form.
        raise Http404
    att = next((a for a in paper.email_files(scan) if a.pk == file_id), None)
    if att is None:
        raise Http404
    from documents.validation import download_filename

    try:
        stream = att.file.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404 from None
    record_event(
        "attachment.downloaded",
        request=request,
        actor=request.user,
        target=req,
        metadata={"owner_type": "comms.inboundattachment", "scan": att.scan_result, "view": "file"},
    )
    response = FileResponse(
        stream,
        as_attachment=True,
        filename=download_filename(att.original_filename, att.content_type),
        content_type=att.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


@login_required
def arc_paper_application(request):
    """Staff print a blank paper application for a home that has no request
    yet (an owner without a login): the home's address and, when chosen, the
    owner's name, with its own reference so the filled-in scan emailed to the
    inbox is matched to it. Nothing is filed until staff save it from the
    Inbox, confirming the owner."""
    policy.require(request.user, "arc.intake")
    from community import home_picker
    from community.models import Person

    # Owner 2026-12-08: only those who read the register (the board and the
    # manager: lot.view_all) may name an owner; an ARC reviewer prints a truly
    # blank form (no owner picker, no register data; addresses are public, D96).
    names_owner = policy.can(request.user, "lot.view_all")
    error = ""
    if request.method == "POST":
        try:
            lot = home_picker.resolve(request.POST.get("lot", ""), home_picker.all_homes())
        except home_picker.HomeNotFound as exc:
            lot, error = None, exc.message
        if lot is None and not error:
            error = "Choose a home: type part of its address."
        person = None
        if lot is not None and names_owner and request.POST.get("person"):
            person = (
                Person.objects.for_user(request.user)
                .filter(pk=request.POST.get("person") if request.POST["person"].isdigit() else 0)
                .first()
            )
            if person is None:
                error = "Choose one of the home's owners, or leave it blank."
        if lot is not None and not error:
            try:
                ref = paper.issue_application_reference(lot, person, request.user, request=request)
            except paper.PaperError as exc:
                error = str(exc)
            else:
                pdf_bytes = signoffs.application_form_pdf(
                    ref,
                    owner_name=person.display_name if person else "",
                    neighbor_names=names_owner,
                )
                return attachments.pdf_response(pdf_bytes, f"{ref.text}-application.pdf")
    return render(
        request,
        "arc/paper_application.html",
        {
            "error": error,
            "names_owner": names_owner,
            "people": _owners(request.user) if names_owner else [],
            "inbox_address": _inbox_address(),
            "says_inbox_off": policy.roles_for(request.user).has(policy.BOARD),
        },
    )


def _owners(user):
    from community.models import Ownership

    return (
        Ownership.objects.for_user(user)
        .active()
        .select_related("person", "lot")
        .order_by("lot__street_address", "person__display_name")
    )


def _inbox_address() -> str:
    from comms import inbox

    return inbox.paper_forms_address()
