"""Owner notice pages (owner 2026-12-07, comms/owner_comms.py): the board
and the manager (``owner_comms.view``) see each notice, its email and its
letter, the approvals and how each home gets it; only a board member
approves (``owner_comms.approve``). Owners get 403 on every URL; the
records are board-side (scoped querysets are empty for owners), so an id
from elsewhere is 404.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from comms import owner_comms
from comms.models import CommunicationDecision, OwnerCommunication
from core import approval_rules, fresh_resume, policy
from core.conflicts import OwnMatterError
from core.scoping import system_access
from documents.attachments import pdf_response


def _comm(request, pk) -> OwnerCommunication:
    policy.require(request.user, owner_comms.VIEW)
    return get_object_or_404(OwnerCommunication.objects.for_user(request.user), pk=pk)


def _facts_shown(comm) -> list[tuple[str, str]]:
    """The facts the notice states, as people read them: the matters a meeting's notice
    names are kept as keys (``vote:12``), shown by their titles (WP-005)."""
    facts = dict(comm.facts or {})
    if "matters" in facts:
        from governance.services import named_matters

        with system_access("titles of what a notice names"):
            facts["matters"] = "; ".join(named_matters(facts["matters"]))
    return [(k, v) for k, v in facts.items() if v]


@login_required
def owner_communications(request):
    policy.require(request.user, owner_comms.VIEW)
    rows = list(OwnerCommunication.objects.for_user(request.user).order_by("-drafted_at")[:100])
    return render(
        request,
        "comms/owner_communications.html",
        {
            "rows": [
                {"comm": c, "title": owner_comms.title(c), "status": owner_comms.status(c)}
                for c in rows
            ]
        },
    )


@login_required
def owner_communication(request, pk):
    comm = _comm(request, pk)
    st = owner_comms.status(comm)
    with system_access("owner communication decisions"):
        decisions = list(
            CommunicationDecision.objects.filter(communication=comm)
            .select_related("decided_by")
            .order_by("decided_at", "id")
        )
    can_approve = policy.can(request.user, owner_comms.APPROVE)
    refusal = None
    if can_approve:
        with fresh_resume.shown_only(request):
            refusal = owner_comms.approval_refusal(comm, request.user, request, shown=True)
    email_subject, email_body = owner_comms.email_text(comm)
    from core import background

    run = background.find(owner_comms.RUN, str(comm.pk))
    deadline = owner_comms.deadline_of(comm)
    writer_may_send = approval_rules.starter_may_approve(owner_comms.rule_of(comm))
    waiting = st.state == owner_comms.WAITING
    cost = owner_comms.sending_cost(comm) if waiting else None
    return render(
        request,
        "comms/owner_communication.html",
        {
            "comm": comm,
            "facts": _facts_shown(comm),
            "title": owner_comms.title(comm),
            "source_url": owner_comms.source_url(comm),
            "status": st,
            "decisions": decisions,
            "can_approve": st.state == owner_comms.WAITING and can_approve and refusal is None,
            "refusal": refusal if st.state == owner_comms.WAITING else None,
            "can_withdraw": st.state == owner_comms.WAITING and bool(st.approvers) and can_approve,
            "can_cancel": st.state == owner_comms.WAITING
            and policy.can(request.user, owner_comms.DRAFT)
            and (comm.drafted_by_id == request.user.pk or can_approve),
            "email_subject": email_subject,
            "email_body": email_body,
            "attachment": owner_comms.attachment_of(comm),
            "homes": owner_comms.deliveries(comm),
            "run": background.shown(run),
            "deadline": deadline,
            "deadline_words": (owner_comms.source_of(comm).deadline_words if deadline else ""),
            "can_print": policy.can(request.user, "mail.print"),
            "max_reminders": owner_comms.MAX_REMINDERS,
            "prelaunch": owner_comms.is_prelaunch(comm),
            # The emails, the letters and their price, before it goes out (D-ASK).
            "cost": cost,
            "one_step": writer_may_send and st.need == 1,
            # This approval is the last one needed: it sends.
            "sends_now": waiting and owner_comms.this_one_sends(st, request.user),
            "ask_title": f"Send “{comm.subject}”?",
            "ask_homes": cost["homes"] if cost else None,
            "preview": (
                owner_comms.prelaunch_preview()
                if owner_comms.is_prelaunch(comm) and st.state == owner_comms.WAITING
                else None
            ),
        },
    )


@login_required
def owner_communication_letter(request, pk):
    """The letter as it would print, before it goes out (nothing recorded)."""
    from comms import papermail

    comm = _comm(request, pk)
    policy.require(request.user, "mail.print")
    subject, body = owner_comms.letter_text(comm)
    try:
        data = owner_comms.preview_letters(
            actor=request.user,
            defaults=owner_comms._mailing_defaults(comm),
            subject=subject,
            body=body,
            attachment=owner_comms.attachment_of(comm),
            prelaunch=owner_comms.is_prelaunch(comm),
        )
    except (owner_comms.CommunicationError, papermail.PaperMailError) as exc:
        messages.error(request, str(exc))
        return redirect("owner_communication", pk=comm.pk)
    return pdf_response(data, f"owner-notice-{comm.pk}-letter-preview.pdf")


def _needs_check_first(comm, request) -> bool:
    from core import fresh_mfa

    return (
        not request.POST.get("waits")
        and not fresh_mfa.is_fresh(request)
        and owner_comms.check_first(comm, request.user, request)
    )


@login_required
@require_POST
def owner_communication_approve(request, pk):
    policy.require(request.user, owner_comms.APPROVE)
    comm = _comm(request, pk)
    if owner_comms.is_prelaunch(comm):
        # D-PRELAUNCH: every approval asks for a fresh check first (then the
        # POST is finished after it, core.fresh_resume).
        from core import fresh_mfa

        if not fresh_mfa.is_fresh(request):
            return fresh_mfa.ask(request)
    elif _needs_check_first(comm, request):
        # The page said it sends now: with the check, one person may finish it (#788).
        from core import fresh_mfa

        return fresh_mfa.ask(request)
    try:
        st = owner_comms.approve(
            comm,
            actor=request.user,
            note=request.POST.get("note", ""),
            waits=bool(request.POST.get("waits")),
            request=request,
        )
    except owner_comms.SendsNow as exc:
        messages.info(request, str(exc))
    except (owner_comms.CommunicationError, OwnMatterError) as exc:
        messages.error(request, str(exc))
    else:
        if st.state == owner_comms.SENT:
            messages.success(
                request,
                "Sent: the emails are going out and the paper letters are queued on Paper mail.",
            )
        else:
            messages.success(
                request,
                f"Your approval is recorded ({len(st.approvers)} of {st.need}); a different "
                "board member gives the second approval.",
            )
    return redirect("owner_communication", pk=comm.pk)


@login_required
@require_POST
def owner_communication_withdraw(request, pk):
    policy.require(request.user, owner_comms.APPROVE)
    comm = _comm(request, pk)
    try:
        owner_comms.withdraw(
            comm, actor=request.user, note=request.POST.get("note", ""), request=request
        )
    except (owner_comms.CommunicationError, OwnMatterError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Approval withdrawn: the notice waits for approval again.")
    return redirect("owner_communication", pk=comm.pk)


@login_required
@require_POST
def owner_communication_cancel(request, pk):
    policy.require(request.user, owner_comms.DRAFT)
    comm = _comm(request, pk)
    try:
        owner_comms.cancel(
            comm, actor=request.user, note=request.POST.get("note", ""), request=request
        )
    except owner_comms.CommunicationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Canceled: nothing was sent. Draft it again from its page.")
    return redirect("owner_communication", pk=comm.pk)
