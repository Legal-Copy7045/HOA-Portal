"""Collections pages of 0.55.0: one click for a home's next collection step,
the referral packet for counsel, and a returned (bounced) check."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from audit.services import record_event
from community.models import Lot
from core import conflicts, features, policy
from documents import attachments
from documents.attachments import pdf_response
from ledger import collection_policy, returned_checks
from ledger.models import CollectionCase, LedgerEntry


def _finance(request):
    if not (policy.can(request.user, "finance.view") or policy.can(request.user, "ledger.manage")):
        policy.require(request.user, "finance.view")


@login_required
@require_POST
def collection_step(request, pk):
    """The home's next step under the collection policy, in one click."""
    _finance(request)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "collections.manage")
    step = request.POST.get("step", "")
    if step not in collection_policy.STEP_RULES:
        raise Http404
    try:
        result = collection_policy.take_step(lot, step, actor=request.user, request=request)
    except collection_policy.CollectionPolicyError as exc:
        messages.error(request, str(exc))
        return redirect("collections")
    if result.kind == "reminder":
        messages.success(request, f"Reminder emailed to {result.emailed} owner(s).")
        return redirect("collections")
    emailed = notice_emailed_message(result.case, result.letter_kind)
    if result.mailing is not None:
        messages.success(
            request,
            "Notice logged on the case and a paper copy prepared. "
            f"{emailed} Print it below and mark it mailed.",
        )
        return redirect("paper_mail_detail", pk=result.mailing.pk)
    messages.success(request, emailed)
    return pdf_response(result.pdf, f"{result.letter_kind}-notice-lot-{lot.number}.pdf")


@login_required
@require_POST
def former_owner_step(request, pk):
    """A former owner's dormant account (owner 2026-12-02): this month's
    paper statement or the next notice, in one click."""
    from community.models import Account
    from ledger import former_owners

    _finance(request)
    policy.require(request.user, "collections.manage")
    account = get_object_or_404(
        Account.objects.for_user(request.user).select_related("lot"),
        pk=pk,
        closed_on__isnull=False,
    )
    step = request.POST.get("step", "")
    try:
        result = former_owners.take_step(account, step, actor=request.user, request=request)
    except former_owners.FormerOwnerError as exc:
        messages.error(request, str(exc))
        return redirect("collections")
    words = []
    if result.emailed:
        words.append(f"Emailed to {result.emailed} address(es).")
    if result.mailing_id:
        words.append(
            {
                "service": "The letter was sent through the print-and-mail service.",
                "service_queued": "The letter is queued at the print-and-mail service.",
                "service_test": "The print-and-mail service is in test mode: nothing is mailed.",
                "service_failed": "The print-and-mail service could not send the letter ("
                + (result.service.get("problem") or "no reason given")
                + "): it waits in Paper mail.",
            }.get(result.outcome, "The letter waits in Paper mail: print and mail it.")
        )
    if result.not_reached:
        words.append(
            "No mailing address for "
            + ", ".join(p.display_name for p in result.not_reached)
            + ": add it on their person page."
        )
    messages.success(request, " ".join(words) or "Done.")
    if result.mailing_id:
        return redirect("paper_mail_detail", pk=result.mailing_id)
    return redirect("collections")


@login_required
def collection_referral_packet(request, pk):
    """The packet for counsel: the copy kept at referral, else as of today."""
    _finance(request)
    policy.require(request.user, "collections.refer")
    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    stored = collection_policy.stored_packet(case)
    if stored is not None:
        return attachments.serve(request, case, stored.pk)
    record_event(
        "collections.packet_downloaded",
        actor=request.user,
        request=request,
        target=case,
        metadata={"case_id": case.pk},
    )
    return pdf_response(
        collection_policy.referral_packet_pdf(case), f"referral-packet-case-{case.pk}.pdf"
    )


@login_required
def returned_check(request, pk):
    """Check returned by the bank: what will happen, then what happened and
    the bank's returned-item line to match."""
    _finance(request)
    policy.require(request.user, "ledger.manage")
    entry = get_object_or_404(
        LedgerEntry.objects.for_user(request.user).select_related("lot"), pk=pk
    )
    record = returned_checks.for_entry(request.user, entry.pk)
    own = conflicts.own_matter(request.user, entry.lot)
    if request.method == "POST":
        action = request.POST.get("do", "record")
        try:
            if action == "record" and record is None:
                returned_checks.record(entry, actor=request.user, request=request)
                messages.success(
                    request, "Recorded: the payment is reversed and the owners are told."
                )
            elif action == "match" and record is not None:
                policy.require(request.user, "bank_feed.match")
                try:
                    line_id = int(request.POST.get("line") or 0)
                except ValueError:
                    line_id = 0
                returned_checks.match(record, line_id, actor=request.user, request=request)
                messages.success(request, "The bank's returned-item line is matched.")
            else:
                raise Http404
        except returned_checks.ReturnedCheckError as exc:
            messages.error(request, str(exc))
        except ValueError as exc:  # the bank feed's own refusals
            messages.error(request, str(exc))
        return redirect("returned_check", pk=entry.pk)
    if record is None and not returned_checks.returnable(entry):
        raise Http404
    fee, citation = returned_checks.fee()
    can_match = features.enabled("bank_feeds", request) and policy.can(
        request.user, "bank_feed.match"
    )
    return render(
        request,
        "ledger/returned_check.html",
        {
            "entry": entry,
            "lot": entry.lot,
            "record": record,
            "own_matter": own,
            "fee_cents": fee,
            "fee_citation": citation,
            "method": returned_checks.method_of(entry),
            "recipient_count": len(returned_checks.recipients(entry)) if record is None else 0,
            "bank_lines": returned_checks.bank_lines(record) if record and can_match else [],
            "matched_line": returned_checks.matched_line(record) if record else None,
            "can_match": can_match,
        },
    )


def notice_emailed_message(case, kind) -> str:
    """What happened to the emailed copy (D153)."""
    from ledger.models import CollectionLetter

    letter = (
        CollectionLetter.objects.unscoped("notice emailed count")
        .filter(case=case, kind=kind)
        .first()
    )
    count = letter.emailed_to if letter else 0
    if count:
        return (
            f"Emailed to {count} owner address(es) that accepted email notice; print and mail "
            "the paper copy, which is the official notice."
        )
    return "No owner of this home accepted email notice: the paper copy is the only one."
