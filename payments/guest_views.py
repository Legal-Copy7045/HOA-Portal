"""Paying with a statement's pay code, without signing in (D-PAY-CODE, owner
2026-12-19). Anonymous pages, built as tightly as the sign-in steps: the
feature switch (404 while off), a per-client limit on every code typed, the
code swapped for a 30-minute session marker and taken off the address bar,
neutral answers, nothing shown but the home's street address and the amount
due. ``payments/pay_codes.py`` holds the rules."""

from __future__ import annotations

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from payments import autopay, pay_codes
from payments.models import CheckoutState

ENTRY = "payments/guest/code.html"
PAGE = "payments/guest/pay.html"


def _on_or_404(request) -> None:
    if not pay_codes.enabled(request):
        raise Http404


def _limited(request) -> bool:
    from accounts.views import _limited as limited

    return limited("pay_code_ip", request)


@never_cache
@require_http_methods(["GET", "POST"])
def pay_code(request):
    """The pay page (/pay/, printed on the statement): type the pay code from a
    paper statement."""
    _on_or_404(request)
    error = ""
    signed_up = pay_codes.signed_up_meanwhile(request)
    if request.method == "POST":
        if _limited(request):
            return render(request, ENTRY, {"limited": True}, status=429)
        typed = request.POST.get("code", "")
        row = pay_codes.find(typed)
        if row is not None:
            pay_codes.remember(request, row)
            return redirect("pay_guest")
        from audit.services import record_event

        record_event("invite.code_refused", request=request, metadata={"reason": "pay_code"})
        signed_up = pay_codes.signed_up_instead(typed)
        if not signed_up:
            error = "That code doesn't work. Check it against your latest statement."
    return render(request, ENTRY, {"error": error, "signed_up": signed_up})


@never_cache
@require_GET
def pay_code_open(request, code):
    """The statement's QR code: swap the code for a session marker and take
    it off the address bar."""
    _on_or_404(request)
    if _limited(request):
        return render(request, ENTRY, {"limited": True}, status=429)
    row = pay_codes.find(code)
    if row is None:
        error = "That code doesn't work any more. Check it against your latest statement."
        if request.GET.get("next") == "account":
            # Also when another owner of the home signed up since (SIR-2554).
            error = (
                "This link doesn't work any more. To activate your account, ask the association "
                "for an invitation, or ask an owner of your home whose account is active."
            )
        elif pay_codes.signed_up_instead(code):
            return render(request, ENTRY, {"signed_up": True}, status=404)
        return render(request, ENTRY, {"error": error}, status=404)
    pay_codes.remember(request, row)
    # The statement email's "Activate my account" link (owner 2026-12-22).
    if request.GET.get("next") == "account":
        return redirect("pay_guest_account")
    return redirect("pay_guest")


@never_cache
@require_http_methods(["GET", "POST"])
def pay_guest(request):
    """The home and its amount due, the three ways to pay, and the nudge to
    make an account."""
    _on_or_404(request)
    row = pay_codes.from_session(request)
    if row is None:
        return redirect("pay_code")
    if request.method == "POST":
        try:
            url = pay_codes.start(
                row,
                request.POST.get("method", ""),
                shown=request.POST.get("shown"),
                request=request,
            )
        except pay_codes.PayCodeError as exc:
            messages.error(request, str(exc))
            return redirect("pay_guest")
        from payments.views import _to_stripe

        # A hand-over page, never a redirect from the POST (the CSP's form-action).
        return _to_stripe(request, url)
    base, _ids = pay_codes.amount_due(row)
    return render(
        request,
        PAGE,
        {
            "home": pay_codes.home_words(row),
            "due_cents": base,
            "options": pay_codes.options(row),
            "can_sign_up": bool(pay_codes.signup_owners(row.lot_id)),
            "autopay_offered": autopay.autopay_enabled(request),
            # Release 0.155 stand-in SIR-505: before the first portal charge
            # the page says so, never "nothing is due, thank you".
            "first_charge_words": _first_charge_words(),
        },
    )


def _first_charge_words() -> str:
    from ledger import go_live

    return go_live.nothing_due_words()


@never_cache
@require_GET
def pay_guest_return(request, pk):
    """Where the payment page sends the payer back: only a hint to check
    now, for a checkout started from the pay code held in this session."""
    _on_or_404(request)
    checkout = pay_codes.own_checkout(request, pk)
    if checkout is None:
        raise Http404
    from payments.views import _went_through

    if request.GET.get("cancelled") and not _went_through(checkout):
        messages.info(request, "Payment canceled. Nothing was charged.")
        return redirect("pay_guest")
    session_id = request.GET.get("session_id", "")
    if session_id and session_id != checkout.session_id:
        raise Http404
    if checkout.state in (CheckoutState.OPEN, CheckoutState.PROCESSING):
        from payments import checkout as flow

        flow.check(checkout)
        checkout.refresh_from_db()
    return render(
        request,
        "payments/guest/return.html",
        {
            "checkout": checkout,
            "paid": checkout.state == CheckoutState.PAID,
            "processing": checkout.state == CheckoutState.PROCESSING,
            "home": pay_codes.home_words(checkout.pay_code),
            "test_mode": not checkout.livemode,
            # The links back need the pay-code marker, which the return page outlives
            # (stand-in SIR-529): without it they are left off.
            "has_code": pay_codes.from_session(request, tell=False) is not None,
            "can_sign_up": bool(pay_codes.signup_owners(checkout.lot_id)),
            "autopay_offered": autopay.autopay_enabled(request),
        },
    )


@never_cache
@require_http_methods(["GET", "POST"])
def pay_guest_account(request):
    """ "Activate my account": the home is known from the pay code, so "Which
    owner are you?" lists its owners on record who have no login yet."""
    _on_or_404(request)
    row = pay_codes.from_session(request)
    if row is None:
        return redirect("pay_code")
    owners = pay_codes.signup_owners(row.lot_id)
    error = ""
    if request.method == "POST":
        from accounts import home_signup

        if _limited(request):
            return render(request, ENTRY, {"limited": True}, status=429)
        try:
            started = home_signup.start_from_pay_code(
                row.lot_id,
                request.POST.get("owner", "0") or "0",
                [p.pk for p in owners],
                request=request,
            )
        except (home_signup.HomeSignupError, ValueError) as exc:
            error = str(exc) if isinstance(exc, home_signup.HomeSignupError) else "Pick your name."
        else:
            pay_codes.forget(request)
            return render(
                request, "payments/guest/account_emailed.html", {"masked": started.emailed}
            )
    names = pay_codes.short_names(owners)
    return render(
        request,
        "payments/guest/account.html",
        {
            "home": pay_codes.home_words(row),
            "owners": [{"id": pk, "name": name} for pk, name in names.items()],
            "error": error,
        },
    )
