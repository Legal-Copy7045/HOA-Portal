"""The pre-launch message hold's pages (D173, comms/mailhold.py): the settings
page (board and staff see it; a board member or a sysadmin switches the hold
back on) and "Open mail to the community" (a board member only): since D178
a review of what waits to be sent, Send none, all or selected, then a
confirmation (``comms/mailhold_release.py``)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render

from comms import mailhold, mailhold_release, signups
from core import fresh_mfa, policy


def _panel(request):
    """The latest decision's sending, for the board (counts only)."""
    release = mailhold_release.latest()
    if release is None:
        return None
    return mailhold_release.progress(release)


@login_required
def mail_hold(request):
    policy.require(request.user, mailhold.VIEW)
    action = request.POST.get("action", "") if request.method == "POST" else ""
    if action in ("signups_open", "signups_close"):
        return _signups_post(request, action)
    if request.method == "POST":
        try:
            mailhold.switch_on(actor=request.user, request=request)
        except mailhold.MailHoldError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "The message hold is on again: only the board and the sysadmins get messages. "
                "The board has been told by email.",
            )
        return redirect("mail_hold")
    return render(
        request,
        "comms/mail_hold.html",
        {
            "hold": mailhold.status(),
            "can_open": policy.can(request.user, mailhold.OPEN),
            "can_close": policy.can(request.user, mailhold.CLOSE),
            "sending": _panel(request),
            "expire_days": mailhold_release.EXPIRE_DAYS,
            **_signups_context(request),
        },
    )


def _signups_context(request) -> dict:
    """Sign-ups open (G1/G2): the state, a waiting proposal and who may act."""
    from core import delayed

    waiting = signups.pending()
    roles = policy.roles_for(request.user)
    board = roles.has(policy.BOARD)
    return {
        "signups_waiting": delayed.state(waiting) if waiting is not None else None,
        "signups_can_open": board and policy.can(request.user, mailhold.OPEN),
        "signups_can_agree": bool(
            waiting is not None and board and delayed.could_agree(waiting, request.user)
        ),
        "signups_can_close": policy.can(request.user, mailhold.CLOSE),
    }


def _signups_post(request, action):
    try:
        if action == "signups_open":
            proposal = signups.propose_open(actor=request.user, request=request)
            from core import delayed

            if delayed.state(proposal).state == delayed.APPLIED:
                messages.success(
                    request,
                    "Sign-ups are open: owners now get their sign-in codes, invitations and "
                    "home letters. Everything else stays held. The board has been told.",
                )
            else:
                messages.success(
                    request,
                    "Asked. Sign-ups open when a different board member agrees here; the board "
                    "has been told.",
                )
        else:
            # Release 0.155 stand-in SIR-509: canceling a waiting ask says so.
            was_waiting = signups.pending() is not None
            signups.close(actor=request.user, request=request)
            if was_waiting:
                messages.success(
                    request,
                    "Canceled: sign-ups stay closed. The board has been told.",
                )
            else:
                messages.success(
                    request,
                    "Sign-ups are closed: account mail and home letters are held again. The "
                    "board has been told.",
                )
    except signups.SignupsError as exc:
        messages.error(request, str(exc))
    return redirect("mail_hold")


@login_required
def mail_hold_release_status(request):
    """The sending panel alone, polled while the worker sends."""
    policy.require(request.user, mailhold.VIEW)
    sending = _panel(request)
    if sending is None:
        raise Http404
    return render(request, "comms/_held_release.html", {"sending": sending})


def _board_member(request) -> None:
    policy.require(request.user, mailhold.OPEN)
    if not policy.roles_for(request.user).has(policy.BOARD):
        raise PermissionDenied(mailhold.OPEN)


@login_required
def mail_hold_open(request):
    """Open mail to the community: what waits, grouped by area and kind;
    Send none, all or selected; then a confirmation. A board member with a
    fresh passkey or authenticator check (the page names recipients)."""
    _board_member(request)
    hold = mailhold.status()
    if not hold["on"]:
        messages.info(request, "Mail to the community is already open.")
        return redirect("mail_hold")
    if not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request)
    review = mailhold_release.review()
    if request.method == "POST":
        # The decision is about exactly what the page showed (review 0.85.0
        # finding 4): a message held since then means reviewing again.
        shown = mailhold_release.parse_shown(request.POST.get("shown", ""))
        if shown != set(review["ids"]):
            messages.error(request, mailhold_release.CHANGED)
            return redirect("mail_hold_open")
        choice = request.POST.get("choice", "")
        selected = request.POST.getlist("held")
        # "Select all in this group" works without JavaScript too.
        groups = set(request.POST.getlist("group"))
        for g in review["groups"]:
            if g.key in groups:
                selected += [str(i.id) for i in g.items if i.kept]
        if request.POST.get("step") != "confirm":
            # The confirmation: what will happen, by count.
            ids = {i.id for g in review["groups"] for i in g.items if i.kept}
            picked = [int(v) for v in selected if v.isdigit() and int(v) in ids]
            if choice == "all":
                picked = sorted(ids)
            elif choice != "selected":
                picked = []
            if choice not in ("none", "all", "selected"):
                messages.error(request, "Choose Send none, Send all or Send selected.")
                return redirect("mail_hold_open")
            if choice == "selected" and not picked:
                messages.error(request, "Check at least one message to send, or choose Send none.")
                return redirect("mail_hold_open")
            return render(
                request,
                "comms/mail_hold_confirm.html",
                {
                    "hold": hold,
                    "choice": choice,
                    "picked": picked,
                    "send": len(picked),
                    "discard": review["total"] - len(picked),
                    "review": review,
                },
            )
        try:
            release = mailhold_release.decide(
                actor=request.user,
                request=request,
                choice=choice,
                selected=selected,
                shown=shown,
            )
        except mailhold_release.ReleaseError as exc:
            messages.error(request, str(exc))
            return redirect("mail_hold_open")
        if release.chosen:
            words = (
                f"Mail to the community is open. {release.chosen} held message"
                f"{' is' if release.chosen == 1 else 's are'} being sent after each recipient "
                f"is checked again; {release.discarded} will not be sent. The board has been "
                "told by email."
            )
        else:
            words = (
                f"Mail to the community is open. {release.discarded} held message"
                f"{' was' if release.discarded == 1 else 's were'} not sent. The board has been "
                "told by email."
            )
        messages.success(request, words)
        return redirect("mail_hold")
    return render(request, "comms/mail_hold_open.html", {"hold": hold, "review": review})
