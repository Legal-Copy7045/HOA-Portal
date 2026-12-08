"""The pre-launch mail hold's pages (D173, comms/mailhold.py): the settings
page (board and staff see it; a board member or a sysadmin switches the hold
back on) and "Open mail to the community" (a board member only, after a
confirm page)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse

from comms import mailhold
from core import fresh_mfa, policy, setup_mode


@login_required
def mail_hold(request):
    policy.require(request.user, mailhold.VIEW)
    if request.method == "POST":
        try:
            mailhold.switch_on(actor=request.user, request=request)
        except mailhold.MailHoldError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "The mail hold is on again: only the board and the sysadmins get messages. "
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
        },
    )


@login_required
def mail_hold_open(request):
    """Open mail to the community: the confirm page, then the switch."""
    policy.require(request.user, mailhold.OPEN)
    hold = mailhold.status()
    if not hold["on"]:
        messages.info(request, "Mail to the community is already open.")
        return redirect("mail_hold")
    fresh_needed = mailhold.fresh_needed(request.user, request)
    if request.method == "POST":
        try:
            held = mailhold.switch_off(actor=request.user, request=request)
        except mailhold.MailHoldError as exc:
            messages.error(request, str(exc))
            return redirect("mail_hold_open")
        messages.success(
            request,
            f"Mail to the community is open. {held} held message"
            f"{' was' if held == 1 else 's were'} not sent. The board has been told by email.",
        )
        return redirect("mail_hold")
    return render(
        request,
        "comms/mail_hold_open.html",
        {
            "hold": hold,
            "fresh_needed": fresh_needed,
            "fresh_words": setup_mode.fresh_needed_words() if fresh_needed else "",
            "fresh_url": fresh_mfa.prompt_url(request, reverse("mail_hold_open"))
            if fresh_needed
            else "",
        },
    )
