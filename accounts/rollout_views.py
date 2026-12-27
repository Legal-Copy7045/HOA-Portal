"""Roll-out pages (0.55): the board's working page for inviting every home's
owners in batches (``invite.send``, board only: D9 keeps the register of
owners from the sysadmin). Every button checks again in the service."""

import contextlib

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts import rollout, services
from accounts.board_views import invitation_rows
from community import welcome_letter
from core import features, policy


def _filters(ov):
    out = []
    for key, label, statuses in rollout.FILTERS:
        n = sum(ov.counts[s] for s in statuses)
        out.append({"key": key, "label": label, "count": n})
    return out


@never_cache
@login_required
def rollout_page(request):
    policy.require(request.user, "invite.send")
    ov = rollout.overview()
    show = (request.GET.get("status") or "").strip()
    valid = {k for k, _l, _s in rollout.FILTERS} | {"stale"}
    if show not in valid:
        show = ""
    stale = rollout.stale_person_ids()
    due = rollout.reminders_due(ov)
    # D59: a person who set a password but no passkey or app gets a new setup
    # link where allowed (this was the Sign-ups tab's button).
    for home in ov.homes:
        for e in home["owners"]:
            if e["status"] == "no_authenticator":
                inv = e["invitation"]
                e["setup_link_open"] = bool(inv and inv.status in ("pending", "queued"))
                e["setup_refusal"] = services.setup_again_refusal(e["person"])
    # Why codes by phone are not offered (owner 2026-12-08): the reasons for
    # everyone once at the top, an elevated role on the owner's row.
    from accounts import phone_signin

    phone = phone_signin.board_reasons_for(e["person"] for e in ov.owners)
    for e in ov.owners:
        e["phone_elevated"] = "elevated" in phone.get(e["person"].pk, ())
    from community import notices, owner_setup
    from community.services import notice_choice_counts

    context = {
        "invitations": invitation_rows(request.user),
        "others_waiting": rollout.others_waiting(ov),
        "setup_links": sum(1 for e in ov.owners if e.get("setup_link_open")),
        "can_open_people": policy.can(request.user, "person.manage"),
        "can_resend": policy.can(request.user, "invite.resend"),
        "can_revoke": policy.can(request.user, "invite.revoke"),
        "notice_counts": notice_choice_counts(),
        "notice_version": notices.CONSENT_VERSION,
        "notice_wording": notices.consent_text(),
        "invite_all_count": sum(1 for e in ov.owners if e["can_email"]),
        "no_email_count": ov.counts["no_email"],
        "ov": ov,
        # D-GOLIVE-FIXES: the hold would stop an owner's invitation, so none is sent.
        "signups_closed": rollout.signups_closed(),
        "phone_note": [phone_signin.BOARD_REASONS[r] for r in phone_signin.community_reasons()],
        "phone_elevated_words": phone_signin.BOARD_REASONS["elevated"],
        "homes": rollout.filter_homes(ov, show),
        "status_filter": show,
        "filters": _filters(ov),
        "stale_count": len(stale),
        "nudge_days": rollout.nudge_days(),
        "cap": rollout.daily_cap(),
        "sent_today": rollout.sent_today(),
        "remaining": rollout.remaining_today(),
        "remind_count": len(due),
        **_today(sum(1 for e in ov.owners if e["can_email"]), len(due)),
        "sendable": sum(1 for e in ov.owners if e["can_email"]),
        "letter_count": sum(1 for e in ov.owners if e["can_letter"]),
        "letters_on": features.enabled("paper_invitations", request),
        # Send the letters by mail (0.71.0): through the print-and-mail
        # service when it is ready, else into Paper mail.
        "can_mail_letters": features.enabled("paper_invitations", request)
        and policy.can(request.user, "mail.print"),
        # Owner 2026-12-12: the letter asking for an email goes by mail too.
        "can_mail_email_requests": policy.can(request.user, "mail.print"),
        "mail_service": _mail_service(),
        "invitation_mail_service": _mail_service(home_letters=True),
        # Owner 2026-12-01: the welcome letter opens every invitation; a link
        # to its wording for whoever may edit it.
        "can_edit_welcome": policy.can(request.user, "letters.manage"),
        "welcome_anchor": welcome_letter.editor_anchor(),
        "to_mail": rollout.letters_to_mail()
        if features.enabled("paper_invitations", request)
        else [],
        "reminder": rollout.preview(reminder=True),
        "next_sizes": rollout.NEXT_SIZES,
        "signed_percent": round(100 * ov.signed / ov.total) if ov.total else 0,
        # D-OWNER-SETUP: which wizard steps each owner passed (never their choices).
        "owner_setup_rows": owner_setup.board_rows(),
        "owner_setup_helper": owner_setup.helpers_ready(request),
        "can_try_owner_setup": owner_setup.may_use(request.user),
    }
    return render(request, "accounts/rollout/page.html", context)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def rollout_send(request):
    """Preview, then send: GET ``?next=10`` chooses the next owners not yet
    invited; POST with ``person`` ids previews, and with ``confirm`` sends."""
    policy.require(request.user, "invite.send")
    ov = rollout.overview()
    if request.method == "POST":
        ids = rollout._ids(request.POST.getlist("person"))
    else:
        raw = request.GET.get("next", "")
        n = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 4 else 10
        ids = set(rollout.next_not_invited(ov, max(1, min(n, rollout.MAX_BATCH))))
    chosen = [e for e in ov.owners if e["person"].pk in ids and e["can_email"]]
    if request.method == "POST" and request.POST.get("confirm") == "yes":
        result = rollout.send_batch(
            [e["person"].pk for e in chosen], actor=request.user, request=request
        )
        if result.closed:
            messages.warning(request, f"{result.closed} not sent. {services.SIGNUPS_CLOSED_WHY}")
            if not result.sent:
                return redirect("rollout")
        text = f"{result.sent} invitation{'' if result.sent == 1 else 's'} on the way."
        if result.capped:
            text += (
                f" {result.capped} wait{'s' if result.capped == 1 else ''} for tomorrow: "
                "today's limit is reached."
            )
        if result.skipped:
            text += f" {result.skipped} skipped (already invited or signed up, or no email)."
        messages.success(request, text)
        return redirect("rollout")
    remaining = rollout.remaining_today()
    return render(
        request,
        "accounts/rollout/send.html",
        {
            "chosen": chosen,
            "signups_closed": rollout.signups_closed(),
            "preview": rollout.preview(),
            "cap": rollout.daily_cap(),
            "remaining": remaining,
            "now_count": min(len(chosen), remaining),
            "later_count": max(0, len(chosen) - remaining),
            "unchosen": len(ids) - len(chosen),
        },
    )


@login_required
@require_POST
def rollout_remind(request):
    policy.require(request.user, "invite.send")
    result = rollout.send_reminders(actor=request.user, request=request)
    if result.closed:
        messages.warning(request, f"{result.closed} not sent. {services.SIGNUPS_CLOSED_WHY}")
        if not result.sent:
            return redirect("rollout")
    text = f"{result.sent} reminder{'' if result.sent == 1 else 's'} on the way."
    if result.capped:
        text += f" {result.capped} wait for tomorrow: today's limit is reached."
    messages.success(request, text)
    return redirect("rollout")


def _held_page(request, held, *, mail: bool):
    """Some chosen letters would reach a tenant (D-LETTER-TENANT, #676): nothing was
    made yet; the board member says for each home whether it goes there anyway."""
    chosen = rollout._ids(request.POST.getlist("person"))
    return render(
        request,
        "accounts/rollout/letters_held.html",
        {
            "held": held.held,
            "held_ids": held.person_ids,
            "person_ids": sorted(chosen),
            "others": held.others,
            "mail": mail,
            "mail_service": _mail_service(home_letters=True) if mail else None,
            "can_open_people": policy.can(request.user, "person.manage"),
        },
    )


@never_cache
@login_required
@require_POST
def rollout_letters(request):
    """Print letters (feature ``paper_invitations``): a PDF made now, never
    stored; each letter's code replaces any earlier one."""
    from documents.attachments import pdf_response

    policy.require(request.user, "invite.send")
    try:
        data, _n = rollout.print_letters(
            request.POST.getlist("person"),
            actor=request.user,
            request=request,
            to_home=request.POST.getlist("to_home"),
            seen=request.POST.getlist("seen"),
        )
    except rollout.HeldLetters as held:
        return _held_page(request, held, mail=False)
    except rollout.RolloutError as exc:
        messages.error(request, str(exc))
        return redirect("rollout")
    return pdf_response(data, "invitation-letters.pdf")


def _today(invite: int, remind: int) -> dict:
    """What today's limit lets out, for the questions before Invite and Remind (D-ASK)."""
    today = rollout.remaining_today()
    left = min(today, rollout.MAX_BATCH)

    def note(count: int, words: str) -> str:
        if count <= left:
            return words
        why = (
            "today's limit is reached"
            if left == today
            else "press it again for them, up to today's limit"
        )
        return f"{words} The other {count - left} wait: {why}."

    return {
        "invite_now": min(invite, left),
        "remind_now": min(remind, left),
        "invite_note": note(
            invite,
            "They go to every owner with an email who hasn't been invited, or whose "
            "invitation expired.",
        ),
        "remind_note": note(remind, "Their old links stop working."),
    }


def _mail_service(*, home_letters: bool = False) -> dict:
    """``home_letters``: for the invitation letters, which go through the service while
    sign-ups are open under the pre-launch message hold (G2)."""
    from comms import mailhold
    from comms import services as comms

    with mailhold.home_letters() if home_letters else contextlib.nullcontext():
        out = comms.print_mail_outlook(1, 2)
    if out["prices"]:
        out["how"] = f"By First-Class mail through {out['name']}"
    return out


@never_cache
@login_required
@require_POST
def rollout_letters_mail(request):
    """Send printed invitations by mail (owner 2026-12-04): each through the
    print-and-mail service when it is ready, else into Paper mail to print.
    Board (``invite.send``) with Paper mail access (``mail.print``)."""
    policy.require(request.user, "invite.send")
    policy.require(request.user, "mail.print")
    try:
        out = rollout.mail_letters(
            request.POST.getlist("person"),
            actor=request.user,
            request=request,
            to_home=request.POST.getlist("to_home"),
            seen=request.POST.getlist("seen"),
        )
    except rollout.HeldLetters as held:
        return _held_page(request, held, mail=True)
    except rollout.RolloutError as exc:
        messages.error(request, str(exc))
        return redirect("rollout")
    recent = "already have a letter in Paper mail or on its way"
    messages.success(request, "Invitation letters: " + _mail_counts(out, recent) + ".")
    return redirect("rollout")


@login_required
@require_POST
def rollout_email_requests_mail(request):
    """Mail the letter asking for an email address to every owner without
    one (owner 2026-12-12: every generated letter can go through the
    print-and-mail service), each through the service when it is ready, else
    into Paper mail. Board (``invite.send``) with ``mail.print``."""
    from accounts import services

    policy.require(request.user, "invite.send")
    policy.require(request.user, "mail.print")
    try:
        out = services.mail_email_requests(actor=request.user, request=request)
    except services.InvitationError as exc:
        messages.error(request, str(exc))
        return redirect("rollout")
    messages.success(request, "Letters asking for an email address: " + _mail_counts(out) + ".")
    return redirect("rollout")


def _mail_counts(out: dict, recent: str = "already mailed in the last 30 days") -> str:
    parts = []
    if out["sent"]:
        parts.append(f"{out['sent']} sent through the print-and-mail service")
    if out["test"]:
        parts.append(f"{out['test']} sent in the service's test mode (nothing mailed)")
    if out["waiting"]:
        parts.append(f"{out['waiting']} waiting in Paper mail to print")
    if out["failed"]:
        parts.append(f"{out['failed']} could not go through the service: Paper mail says why")
    if out["skipped"]:
        parts.append(f"{out['skipped']} skipped (no letter possible now)")
    if out.get("recent"):
        parts.append(f"{out['recent']} {recent}")
    return "; ".join(parts) or "nothing to send"


@login_required
@require_POST
def rollout_letters_mailed(request):
    policy.require(request.user, "invite.send")
    try:
        n = rollout.record_mailed(
            request.POST.getlist("invitation"), actor=request.user, request=request
        )
    except rollout.RolloutError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"{n} letter{'' if n == 1 else 's'} recorded as mailed.")
    return redirect("rollout")
