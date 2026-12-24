"""Records retention page (D72): the schedule, what is due, disposals waiting
for a second board member, legal holds and past disposals. Board only."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import fresh_mfa, policy
from documents import retention
from documents.models import (
    Category,
    DisposalCertificate,
    DisposalRequest,
    Document,
    DocumentDisposal,
    LegalHold,
    RetentionScan,
)


def _requests():
    """Waiting requests, each with its notice (D111) when one runs."""
    from core import delayed

    delayed.apply_due()
    out = list(retention.pending_requests())
    for req in out:
        action = delayed.open_for(req, retention.DELAYED_KIND)
        req.notice = delayed.state(action) if action is not None else None
    return out


def _page(request, *, errors=None, reason=""):
    preview, requests = retention.preview(), _requests()
    disposals = list(
        DocumentDisposal.objects.select_related(
            "version", "document", "proposed_by", "confirmed_by"
        )[:50]
    )
    asked = {d.request_id: d.request for d in disposals}
    named = [
        *(d.document for d in preview["ready"]),
        *(i.version.document for r in [*requests, *asked.values()] for i in r.items.all()),
        *(d.document for d in disposals),
    ]
    can_open = retention.openable(request.user, named)
    own = retention.own_matter_ids(request.user)
    for d in preview["ready"]:
        d.own_matter = d.document.pk in own
    for req in requests:
        req.own_matter = any(i.version.document_id in own for i in req.items.all())
        req.reason_shown = retention.reason_shown(req, can_open)
    for d in disposals:
        d.reason_shown = retention.reason_shown(asked[d.request_id], can_open)
    return render(
        request,
        "documents/records_retention.html",
        {
            "schedule": retention.schedule(),
            "keep_forever": retention.keep_forever(),
            "preview": preview,
            "requests": requests,
            # A document this member may not open (their own matter) is listed without its name.
            "openable": can_open,
            "holds": retention.holds_shown(request.user),
            "disposals": disposals,
            "last_scan": RetentionScan.objects.first(),
            "certificates": [
                (c, retention.verify(c))
                for c in DisposalCertificate.objects.select_related("proposed_by", "confirmed_by")[
                    :20
                ]
            ],
            "other_kinds": retention.OTHER_KINDS,
            "categories": Category.choices,
            "errors": errors or [],
            "reason": reason,
        },
    )


@login_required
def records_retention(request):
    policy.require(request.user, retention.PERMISSION)
    return _page(request)


@login_required
@require_POST
def disposal_propose(request):
    policy.require(request.user, retention.PERMISSION)
    if not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, reverse("records_retention"))
    reason = request.POST.get("reason", "")
    try:
        retention.propose(
            request.POST.getlist("version"), reason=reason, actor=request.user, request=request
        )
    except (retention.RetentionError, ValueError) as exc:
        message = str(exc) if isinstance(exc, retention.RetentionError) else "Choose files."
        return _page(request, errors=[message], reason=reason)
    messages.success(request, "Disposal proposed. A different board member must confirm it.")
    return redirect("records_retention")


@login_required
@require_POST
def disposal_decide(request, pk):
    policy.require(request.user, retention.PERMISSION)
    req = get_object_or_404(DisposalRequest, pk=pk)
    approve = request.POST.get("decision") == "confirm"
    if approve and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request, reverse("records_retention"))
    try:
        n = retention.decide(
            req,
            approve=approve,
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
    except retention.RetentionError as exc:
        return _page(request, errors=[str(exc)])
    if approve:
        messages.success(request, f"Disposed of {n} file{'s' if n != 1 else ''}. Records kept.")
    else:
        messages.success(request, "Disposal declined. Nothing was removed.")
    return redirect("records_retention")


@login_required
@require_POST
def disposal_agenda(request, pk):
    """0.90.0 (D195): put a waiting disposal on the board agenda; once the
    board approves it at a meeting, it comes back here to be confirmed."""
    policy.require(request.user, retention.PERMISSION)
    policy.require(request.user, "agenda.prepare")
    req = get_object_or_404(DisposalRequest, pk=pk)
    from governance import agenda

    agenda.propose("records_disposal", req, actor=request.user, request=request)
    messages.success(request, "On the board agenda: put it on a meeting from there.")
    return redirect("records_retention")


@login_required
@require_POST
def hold_place(request):
    policy.require(request.user, retention.PERMISSION)
    document = None
    raw = request.POST.get("document", "")
    if raw:
        if not raw.isdigit():
            raise Http404
        document = get_object_or_404(Document.objects.for_user(request.user), pk=int(raw))
    try:
        retention.place_hold(
            document=document,
            category="" if document else request.POST.get("category", ""),
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except retention.RetentionError as exc:
        if document is not None:
            messages.error(request, str(exc))
            return redirect("document_detail", pk=document.pk)
        return _page(request, errors=[str(exc)])
    messages.success(request, "Legal hold placed. Nothing it covers can be disposed of.")
    if document is not None:
        return redirect("document_detail", pk=document.pk)
    return redirect("records_retention")


@login_required
@require_POST
def hold_release(request, pk):
    policy.require(request.user, retention.PERMISSION)
    hold = get_object_or_404(LegalHold, pk=pk)
    try:
        retention.release_hold(
            hold, reason=request.POST.get("reason", ""), actor=request.user, request=request
        )
    except retention.RetentionError as exc:
        return _page(request, errors=[str(exc)])
    messages.success(request, "Legal hold released.")
    return redirect("records_retention")
