"""The ARC decision email and whether it reached the applicant (0.43.0).

When a decision (or an appeal decision, or a deemed approval) is recorded,
the worker emails the applicant that it is ready, with a link to the request
(sign-in needed: the letter itself stays behind the sign-in). It is sent as
an official notice (a bounce asks the board for a paper copy, D74) and
tagged ``arc_decision:<id>``, so the board sees on the ARC request whether it
was delivered, bounced or is still pending (SMTP2Go's or Amazon SES's delivery reports,
comms/delivery.py). A retry never emails an address that already got it.

An approval (D-ARC-ACK, owner 2026-12-04) also goes to every owner of the
home who owned it at the decision, with the decision letter attached (PDF)
and "About this approval" in the text, asking them to acknowledge it on the
request's page (arc/approval_notice.py); a denial stays link-only.

A denial (D-APPEAL-CLEAR, owner 2026-12-24) goes to the applicant and to the
other owners of the home who chose notices by email, says by when and how to
appeal, and is followed by one reminder a week before the appeal deadline
(arc/appeals.py), which also tells the board when an owner appeals.
"""

from __future__ import annotations

from django.conf import settings
from django.core.mail import EmailMessage, send_mail
from django.db import transaction
from django.urls import reverse

from core.scoping import system_access
from core.site_name import short_name

ABOUT = "arc_decision"


def about(decision) -> str:
    return f"{ABOUT}:{decision.pk}"


def queue_decision_email(decision) -> None:
    """After the decision's transaction commits, the worker sends it."""
    from comms.tasks import send_arc_decision_email

    decision_id = decision.pk
    transaction.on_commit(lambda: send_arc_decision_email.defer(decision_id=decision_id))


def _addresses(person) -> list[str]:
    from community import services as community

    out = []
    login = person.user.email if person.user_id else ""
    for address in [login or person.email, *community.notice_emails(person)]:
        if address and address.lower() not in [a.lower() for a in out]:
            out.append(address)
    return out


def _recipients(decision, req) -> tuple:
    """(the approval notice or None, [(person id, address)]) the decision
    email goes to. The caller holds system access."""
    from arc import approval_notice

    notice = approval_notice.notice_for(decision)
    if notice is None:
        return notice, denial_recipients(decision, req)
    # D-ARC-ACK (owner 2026-12-04): an approval is an official notice
    # to every owner of the home then and now, by email only to those
    # who chose it (D44, review H1) and never to a bounced address;
    # the others get the letter once by Paper mail.
    owners = approval_notice.owners_still(req, decision)
    targets = approval_notice.email_targets(owners)
    return notice, [(pid, a) for pid in owners for a in targets.get(pid, [])]


def denial_recipients(decision, req) -> list[tuple[int, str]]:
    """[(person id, address)] of a decision sent without the approval wording:
    the applicant and, for a denial (D-APPEAL-CLEAR), every other owner of the
    home then and now who chose notices by email (D44), never at a bounced
    address. The caller holds system access."""
    from arc import approval_notice
    from arc.models import ArcState

    out = [(req.applicant_id, a) for a in _addresses(req.applicant)]
    if decision.outcome == ArcState.DENIED:
        others = [p for p in approval_notice.owners_still(req, decision) if p != req.applicant_id]
        targets = approval_notice.email_targets(others)
        out += [(pid, a) for pid in others for a in targets.get(pid, [])]
    return out


def send_decision_email(decision_id: int) -> int:
    """Email the applicant (one message per address). Returns how many were
    sent now."""
    from arc.models import Decision
    from comms import bounces
    from comms.models import OutgoingEmail
    from core.email import NOTICE, mail_about, mail_kind

    decision = Decision.objects.filter(pk=decision_id).select_related("request").first()
    if decision is None:
        return 0
    from arc import approval_notice

    with system_access("ARC decision email"):
        req = decision.request
        notice, recipients = _recipients(decision, req)
        done = set(
            OutgoingEmail.objects.filter(about=about(decision)).values_list(
                "address_hash", flat=True
            )
        )
        covered = notice is not None and approval_notice.covered_earlier(decision)
    letters = approval_notice.Letters(req, decision) if notice is not None else None
    sent, failed = 0, None
    seen: set[str] = set()
    for person_id, address in recipients:
        if address.lower() in seen or bounces.address_hash(address) in done:
            continue  # this address already got it (a retry, or twice listed)
        seen.add(address.lower())
        data = letters.for_person(person_id) if letters is not None else None
        subject, body = decision_email(
            decision, req, attached=data is not None, applicant=person_id == req.applicant_id
        )
        with mail_kind(NOTICE), mail_about(ABOUT, decision.pk):
            if notice is None:
                message = EmailMessage(subject, body, None, [address])
                button = _denial_button(decision)
                if button:
                    message.portal_buttons = {page_link(req): button}
                try:
                    sent += message.send()
                except Exception as exc:  # one refused address never stops the rest
                    failed = exc
                continue
            message = EmailMessage(subject, body, None, [address])
            if not covered:
                # Owner 2026-12-12: the link's button says what it is for.
                message.portal_buttons = {ack_link(req): ACK_BUTTON}
            if data is not None:
                message.attach(
                    approval_notice.letter_filename(req, decision), data, "application/pdf"
                )
            # A failure raises, as send_mail does: the worker retries, and an
            # address that already got it is skipped then.
            sent += message.send()
    if failed is not None:
        raise failed  # the worker tries again, only where it did not go
    return sent


# What the applicant does next, by outcome (0.60.0: every email says it).
NEXT_STEP = {
    "approved": "You may start the work as approved. Keep the decision letter.",
    "approved_with_conditions": (
        "You may start the work once you meet the conditions in the decision letter."
    ),
    "approved_pending_permit": (
        "Get the township permit, then upload it on the request's page; the committee "
        "confirms it and gives the full approval."
    ),
    "denied": (
        "Do not start this work. It has not been approved. The decision letter gives the reasons."
    ),
}

# D-ARC-LOOK: the review time ran out with the permit uploaded and not yet looked at.
PERMIT_CHECK_STEP = (
    "Do not start the work yet: a committee member checks the permit you uploaded and then gives "
    "the full approval. You don't need to upload it again. Keep the decision letter."
)

# D-APPEAL-CLEAR (owner 2026-12-24): a denial's button says what it is for.
DENIAL_BUTTON = "Read the decision or appeal"
APPEAL_DENIED_BUTTON = "Read the board's decision"


# Owner 2026-12-12: an approval's email asks for the acknowledgment first.
ACK_BUTTON = "Acknowledge Approval"  # = approval_notice.ACK_BUTTON (a test checks)
ACK_STEP = {
    "approved": (
        "Acknowledge the approval. Once you acknowledge, you may start the work as approved. "
        "Keep the decision letter."
    ),
    "approved_with_conditions": (
        "Acknowledge the approval. Once you acknowledge, you may start the work as approved, "
        "meeting the conditions in the decision letter. Keep the decision letter."
    ),
    "approved_pending_permit": (
        "Acknowledge the approval. Do not start the work yet: get the township permit and "
        "upload it on the request's page; the committee confirms it and gives the full "
        "approval. Keep the decision letter."
    ),
}


def page_link(req) -> str:
    return settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])


def ack_link(req) -> str:
    return page_link(req) + "#approval-notice"


def _denial_button(decision) -> str:
    from arc.models import ArcState

    if decision.outcome != ArcState.DENIED:
        return ""
    return APPEAL_DENIED_BUTTON if decision.is_appeal else DENIAL_BUTTON


def _letter_holds(decision) -> str:
    """What the decision letter holds beyond the outcome, for the email."""
    from arc.models import APPEALABLE, ArcState

    if decision.is_appeal:
        return "the reasons and any conditions"
    if decision.outcome == ArcState.DENIED:
        return "the reasons and how to appeal"
    if decision.outcome in APPEALABLE:
        return "the conditions and how to appeal"
    if decision.outcome == ArcState.APPROVED_PENDING_PERMIT:
        return "the conditions, if any"
    return ""


def _home(req) -> str:
    lot = getattr(req, "lot", None)
    return lot.street_address if lot is not None and lot.street_address else ""


def _denial_body(decision, req, happened: str) -> str:
    """A denial's email (D-APPEAL-CLEAR): the outcome and the appeal deadline
    first, then the link, then how to appeal in steps. The reasons stay in the
    letter, behind the sign-in. With no deadline set (``arc.appeal_days``
    blank) it names none, as the letter does."""
    from arc.services import long_date

    due = decision.appeal_by or req.appeal_due_on
    by = f"Appeal by: {long_date(due)}\n" if due else ""
    send = f"Send it by {long_date(due)}. " if due else ""
    return (
        f"{happened}\n\nOutcome: Denied\n{by}\n{NEXT_STEP['denied']}\n\n"
        f"Sign in to read the letter or to appeal:\n{page_link(req)}\n\n"
        "If you disagree\n\n"
        "- Open the request with the link above.\n"
        "- Say why you disagree and press Appeal to the board.\n"
        f"- {send}You can appeal once: the board's decision on your appeal is final.\n\n"
        f"-- \n{settings.SITE_NAME}"
    )


def decision_email(
    decision, req, *, attached: bool = True, applicant: bool = True
) -> tuple[str, str]:
    """The decision email: the project and home, who decided and when, the
    outcome, what to do next and the link (the letter itself, with the reasons
    and conditions, stays behind the sign-in). ``applicant``: False words a
    denial for another owner of the home."""
    from django.utils import timezone

    from arc.models import ArcState
    from core.text import single_line

    outcome = dict(ArcState.choices).get(decision.outcome, decision.outcome)
    who = "The board" if decision.is_appeal else "The architectural committee"
    title = single_line(req.title)
    home = _home(req)
    at = f" at {home}" if home else ""
    day = timezone.localtime(decision.decided_at)
    if applicant or decision.outcome != ArcState.DENIED:
        how = "decided your appeal on" if decision.is_appeal else "decided your request on"
    else:
        what = "the appeal" if decision.is_appeal else "the request"
        how = f"decided {what} for your home on"
    happened = f"{who} {how} {day:%B} {day.day}, {day.year}: \u201c{title}\u201d{at}."
    if decision.deemed:
        happened = (
            f"Your request \u201c{title}\u201d{at} is approved because the review period "
            f"ended on {day:%B} {day.day}, {day.year} without a decision (deemed approval)."
        )
    from arc.services import permit_to_check

    # Sent back meanwhile (a queued or retried email): the owner does have to upload it.
    waits = permit_to_check(decision) and req.state != ArcState.APPROVED_PENDING_PERMIT
    todo = NEXT_STEP.get(decision.outcome, "Read the decision letter.")
    if waits:
        todo = PERMIT_CHECK_STEP
    if decision.is_appeal:
        todo = "Read the board's decision letter on the request's page."
        if decision.outcome == ArcState.DENIED:
            todo = (
                "Do not start this work. It has not been approved. The board's decision letter "
                "gives the reasons. This is the final decision on this request; it cannot be "
                "appealed again."
            )
    link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "\u2026"
    subject = f"[{short_name()}] Architectural request \u201c{short_title}\u201d: {outcome.lower()}"
    if decision.is_appeal:
        subject = f"[{short_name()}] Appeal of \u201c{short_title}\u201d: {outcome.lower()}"
    from arc import approval_notice

    with system_access("ARC decision email: approval wording"):
        notice = approval_notice.notice_for(decision)
        covered = notice is not None and approval_notice.covered_earlier(decision)
    # D-ARC-APPEAL (owner 2026-12-12): only a denial or an approval with
    # conditions may be appealed; a plain approval never mentions an appeal.
    inside = _letter_holds(decision)
    inside_colon = f": {inside}" if inside else ""
    inside_paren = f" ({inside})" if inside else ""
    if notice is not None:
        # D-ARC-ACK: the letter is attached; the owner acknowledges the
        # wording on the request's page (sign-in needed, no one-click link).
        # Owner 2026-12-12: "What to do" starts with the acknowledgment, and
        # the button reads Acknowledge Approval (send_decision_email names it).
        # ``covered``: an earlier approval with the same wording was already
        # acknowledged, so this one asks for nothing, as its letter
        # (approval_notice.covered_earlier).
        if not covered:
            todo = ACK_STEP.get(decision.outcome, f"Acknowledge the approval. {todo}")
            if waits:
                todo = f"Acknowledge the approval. {PERMIT_CHECK_STEP}"
        if decision.is_appeal and decision.outcome == ArcState.APPROVED_WITH_CONDITIONS:
            from arc.services import APPEAL_FINAL

            todo = f"{todo} {APPEAL_FINAL}"
        body = (
            f"{happened}\n\nOutcome: {outcome}.\n\nWhat to do: {todo}\n\n"
            + (
                "Your home already acknowledged this approval's wording: there is nothing more "
                f"to acknowledge. The request's page:\n{link}\n\n"
                if covered
                else "Please acknowledge this approval: sign in, read \u201cAbout this "
                f"approval\u201d on the request's page, check \u201c{approval_notice.CHECKBOX}"
                f"\u201d and press {ACK_BUTTON}:\n{ack_link(req)}\n\n"
            )
            + f"{approval_notice.HEADING}\n\n{notice.text}\n\n"
            + (
                f"The decision letter is attached (PDF){inside_colon}. "
                if attached
                else f"The decision letter{inside_paren} is on the request's page. "
            )
            + (
                ""
                if covered
                else "Until someone from your home acknowledges the approval, we will remind you "
                f"now and then, {approval_notice.MAX_REMINDERS} times at most."
            )
        ).rstrip() + f"\n\n-- \n{settings.SITE_NAME}"
        return subject[:200], body
    if decision.outcome == ArcState.DENIED and not decision.is_appeal:
        return subject[:200], _denial_body(decision, req, happened)
    body = (
        f"{happened}\n\nOutcome: {outcome}.\n\nWhat to do: {todo}\n\n"
        f"Sign in to read the decision letter{inside_paren}:\n"
        f"{link}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject[:200], body


def delivery_for(req, user) -> dict:
    """Decision id -> delivery rows, for the board on the ARC request page.
    Only for those who can see every ARC request and are not on the
    homeowner's side of this one (the caller already got the request through
    its scoped lookup). No addresses."""
    from arc import services
    from comms import delivery
    from core import policy

    if not policy.can(user, "arc.view_all") or services.is_recused(user, req):
        return {}
    out = {}
    for d in req.decisions.all():
        rows = delivery.status_for(about(d))
        for r in rows:
            # Owner 2026-12-12: "Pending" read as never sent. The email was
            # handed to the email service; only the delivery report waits
            # (or never comes, with plain SMTP).
            if r["status"] == delivery.PENDING:
                r["label"] = "Sent" if not r["tracked"] else "Sent, not yet confirmed"
                r["tone"] = "success" if not r["tracked"] else "neutral"
        out[d.pk] = rows
    return out


# How long after a decision its email should have gone (owner 2026-12-12:
# past this, the page says so instead of "within minutes" for ever).
EMAIL_DUE_MINUTES = 15


def unsent_for(req, user) -> dict:
    """Owner 2026-12-12: decision id -> what the board reads when no email
    about the decision has been recorded yet, in plain words (never an
    internal term): {"label", "tone", "text"}. Nobody to email (every owner
    chose paper, or no address): no email goes, the letter goes by mail.
    Otherwise it is on its way, or, past EMAIL_DUE_MINUTES, late, with
    whether the portal's background sending is running (System status)."""
    import datetime

    from django.utils import timezone

    from arc import approval_notice
    from arc.models import ArcState
    from comms import bounces
    from comms.models import OutgoingEmail

    if not delivery_for(req, user):
        return {}
    out = {}
    with system_access("ARC decision email: who"):
        decisions = list(req.decisions.all())
        sent: dict[str, list] = {}
        for name, person_id, address_hash in OutgoingEmail.objects.filter(
            about__in=[about(d) for d in decisions]
        ).values_list("about", "person_id", "address_hash"):
            sent.setdefault(name, []).append((person_id, address_hash))
        for d in decisions:
            rows = sent.get(about(d), [])
            if d.outcome != ArcState.DENIED and rows:
                continue
            notice, recipients = _recipients(d, req)
            # A denial also goes to the home's other owners: the applicant
            # still needs their own email or the letter, whoever else got one.
            own = {bounces.address_hash(a) for pid, a in recipients if pid == req.applicant_id}
            # A receipt that names nobody at another owner's address is theirs.
            others = {bounces.address_hash(a) for pid, a in recipients} - own
            if any(
                pid == req.applicant_id or h in own or (pid is None and h not in others)
                for pid, h in rows
            ):
                continue
            missed = notice is None and not own
            if missed or not recipients:
                out[d.pk] = {
                    "label": "Not emailed",
                    "tone": "neutral",
                    "text": (
                        "no email goes out, because the home was sold while the request was in "
                        "review or since."
                        if notice is not None and approval_notice.sold(req, d)
                        else "no email goes out, because the owners of the home get official "
                        "notices on paper. Mail the letter once: it waits in My items for "
                        "whoever sends Paper mail (or use Send by paper mail here)."
                        if notice is not None
                        else "no email goes out, because the applicant has no email address "
                        "on record. Mail or hand over the letter instead."
                    ),
                }
                continue
            late = timezone.now() - d.decided_at > datetime.timedelta(minutes=EMAIL_DUE_MINUTES)
            if not late:
                out[d.pk] = {
                    "label": "Sending",
                    "tone": "neutral",
                    "text": "the portal emails it on its own within a few minutes. "
                    "Nothing for you to do.",
                }
                continue
            from core import health

            running, _ = health._worker()
            out[d.pk] = {
                "label": "Not sent yet",
                "tone": "warning",
                "text": (
                    "it should have gone by now. The portal's background sending is running, "
                    "so it may be waiting on the email service: see System administration."
                    if running
                    else "it should have gone by now, and the portal's background sending "
                    "has stopped (System administration shows it). Ask your system "
                    "administrator to restart it; meanwhile use Send by email or the Letter."
                ),
            }
    return out


def notify_permit_submitted(req, *, time_ran_out: bool = False) -> None:
    """D119: the owner sent the township permit; the committee (not recused)
    is told through the usual update email (comms.notify.send_update).
    ``time_ran_out``: nobody sent it now, the review ended with it on file (#756)."""
    from comms import threads

    threads.notify_staff(
        "arc", req, event="permit_to_check" if time_ran_out else "permit_submitted"
    )


def notify_permit_returned(req) -> None:
    """D119: the committee returned the permit (it does not match): the
    owner side is told to read the reasons and upload another."""
    from comms import threads

    threads.notify_owner_side("arc", req, event="permit_returned")


def notify_permit_requested(req) -> None:
    """Owner 2026-12-14: the committee needs the township permit(s) before
    it approves. The applicant is emailed after commit (a link only), and
    again later if the email could not go (``comms.after_commit``)."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    after_commit.record(AfterCommitSend.ARC_PERMIT, target=req)


def deliver_permit_requested(send) -> None:
    from arc.models import ArcState

    if _still_wanted(send, ArcState.APPROVED_PENDING_PERMIT):
        send_permit_requested_email(send.target_id, about_id=send.pk)


def deliver_changes_requested(send) -> None:
    from arc.models import ArcState

    if _still_wanted(send, ArcState.CHANGES_REQUESTED):
        send_changes_requested_email(send.target_id, about_id=send.pk)


def _still_wanted(send, state) -> bool:
    """The owner has not sent the request back since, and was not asked again
    (that has its own email)."""
    from arc.models import ArcRequest
    from comms.models import AfterCommitSend

    newer = AfterCommitSend.objects.filter(
        kind=send.kind, target_type=send.target_type, target_id=send.target_id, pk__gt=send.pk
    )
    with system_access("ARC return email: still wanted"):
        waiting = ArcRequest.objects.filter(pk=send.target_id, state=state).exists()
    return waiting and not newer.exists()


RETURN_ABOUT = "arc_return"


def _send_return(subject: str, body: str, addresses, about_id) -> int:
    """One message per address. A failure at one address does not stop the
    others; it raises at the end, so the send is tried again, and an address
    that already got it is skipped then."""
    from comms import bounces
    from comms.models import OutgoingEmail
    from core.email import mail_about

    done = set()
    if about_id is not None:
        with system_access("ARC return email: addresses already told"):
            done = set(
                OutgoingEmail.objects.filter(about=f"{RETURN_ABOUT}:{about_id}").values_list(
                    "address_hash", flat=True
                )
            )
    sent, failed = 0, None
    for address in addresses:
        if bounces.address_hash(address) in done:
            continue
        try:
            if about_id is None:
                sent += send_mail(subject, body, None, [address])
                continue
            with mail_about(RETURN_ABOUT, about_id):
                sent += send_mail(subject, body, None, [address])
        except Exception as exc:
            failed = exc
    if failed is not None:
        raise failed
    return sent


def send_permit_requested_email(request_id: int, about_id: int | None = None) -> int:
    from arc.models import ArcRequest
    from core.text import single_line

    with system_access("ARC permit requested email"):
        req = ArcRequest.objects.filter(pk=request_id).select_related("applicant").first()
        if req is None:
            return 0
    # 0.108 review EXP-002: only while the applicant still owns the home.
    from arc.completion import _addresses as owner_addresses

    addresses = owner_addresses(req)
    link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])
    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "\u2026"
    home = _home(req)
    at = f" at {home}" if home else ""
    subject = f"[{short_name()}] Township permit needed: \u201c{short_title}\u201d"[:200]
    body = (
        f"The architectural committee needs the township permit(s) for your request "
        f"\u201c{title}\u201d{at} before it can approve it.\n\nNothing has been approved yet: "
        "please do not start the work.\n\nWhat to do: sign in, upload the permit(s) the "
        f"committee asked for and press Submit all Permits:\n{link}\n\n-- \n{settings.SITE_NAME}"
    )
    return _send_return(subject, body, addresses, about_id)


def late_acknowledgement(req, *, objects: bool = False, late: bool = True) -> None:
    """0.48.0: a neighbor answered after the deadline, once the request had
    gone to the committee: the committee (not recused) is told, and the
    request shows the late answer before it decides. ``objects``: the email
    says that the neighbor objects. ``late`` False: an objection that came
    before the deadline but after the request went to the committee."""
    from comms import threads

    event = "late_acknowledgement"
    if objects:
        event = "late_objection" if late else "new_objection"
    threads.notify_staff("arc", req, event=event)


def notify_changes_requested(req) -> None:
    """Owner 2026-12-01: the committee sent the request back for changes.
    The applicant is emailed after commit (a link only; the comments are on
    the request page), and again later if the email could not go; the owner
    side's thread is told."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    after_commit.record(AfterCommitSend.ARC_CHANGES, target=req)


def send_changes_requested_email(request_id: int, about_id: int | None = None) -> int:
    from arc.models import ArcRequest
    from core.text import single_line

    with system_access("ARC changes requested email"):
        req = ArcRequest.objects.filter(pk=request_id).select_related("applicant").first()
        if req is None:
            return 0
    # Never to the seller once the home is sold (#684).
    from arc.completion import _addresses as owner_addresses

    addresses = owner_addresses(req)
    link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])
    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "\u2026"
    home = _home(req)
    at = f" at {home}" if home else ""
    subject = f"[{short_name()}] Changes requested: \u201c{short_title}\u201d"[:200]
    body = (
        f"The architectural committee asked for changes to your request \u201c{title}\u201d{at} "
        "before it decides.\n\nNothing has been decided yet, and the review period is paused until "
        "you resubmit.\n\nWhat to do: sign in, read the committee's comments, update the "
        f"request and send it back:\n{link}\n\n-- \n{settings.SITE_NAME}"
    )
    return _send_return(subject, body, addresses, about_id)
