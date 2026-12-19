"""The owner setup wizard's pages (D-OWNER-SETUP; ``community.owner_setup``).

Full screen (no sidebar), each step skippable, for owners on the deed only.
Every choice goes through the service that owns it; the wizard records only
which steps were passed."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from community import owner_setup as wiz
from core import policy

PAY_RETURN_KEY = "owner_setup_pay_return"
PAY_RETURN_SECONDS = 2 * 3600  # a set-up started from the wizard comes back to it


def _guard(request) -> None:
    policy.require(request.user, "owner_setup.use")


@login_required
@never_cache
def owner_setup(request):
    """Start or pick up where the owner left off."""
    _guard(request)
    row = wiz.progress(request.user, create=True)
    for step in wiz.steps(request):
        if getattr(row, wiz.FIELDS[step]) is None:
            return redirect("owner_setup_step", step=step)
    return redirect("owner_setup_step", step=wiz.DONE)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def owner_setup_step(request, step):
    _guard(request)
    order = wiz.steps(request)
    if step != wiz.DONE and step not in order:
        raise Http404
    wiz.progress(request.user, create=True)
    if step == wiz.DONE:
        return _done(request)
    if request.method == "POST":
        action = request.POST.get("action", "")
        response = _act(request, step, action)
        if response is not None:
            return response
        if action in ("next", "skip"):
            wiz.mark(request.user, step, request=request)
            return redirect("owner_setup_step", step=wiz.next_step(step, request))
        return redirect("owner_setup_step", step=step)
    context = {
        "step": step,
        "number": order.index(step) + 1,
        "count": len(order),
        "back": wiz.prev_step(step, request),
        "steps": order,
    }
    context.update(_STEP_CONTEXT[step](request))
    return render(request, f"community/owner_setup/{step}.html", context)


# --- Step 1: your home ---------------------------------------------------------------------


def _home_context(request) -> dict:
    from accounts import home_signup

    person = wiz.person_of(request.user)
    return {
        "first_name": (person.display_name.split(" ")[0] if person else ""),
        "homes": wiz.homes(request.user),
        "co_owners": home_signup.co_owners(request.user),
    }


def _act_home(request, action):
    from accounts import home_signup

    if action == "invite":
        try:
            pid = int(request.POST.get("person", "0"))
        except ValueError:
            pid = 0
        from accounts.services import InvitationError

        try:
            home_signup.invite_co_owner(
                request.user, pid, email=request.POST.get("email", ""), request=request
            )
        except (home_signup.HomeSignupError, InvitationError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request, "Invitation sent. They'll get an email to set up their account."
            )
        return redirect("owner_setup_step", step=wiz.HOME)
    if action == "ask_board":
        words = request.POST.get("words", "")
        if not words.strip():
            messages.error(request, "Tell the board who is missing.")
        else:
            try:
                home_signup.ask_board_to_add_owner(request.user, words=words, request=request)
            except home_signup.HomeSignupError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Thanks. The board will check the records and add them.")
        return redirect("owner_setup_step", step=wiz.HOME)
    return None


# --- Step 2: how should we reach you? ---------------------------------------------------


def _reach_context(request) -> dict:
    from comms import sms
    from community.models import ContactProfile
    from community.services import sms_settings

    person = wiz.person_of(request.user)
    profile = (
        ContactProfile.objects.for_user(request.user).filter(person=person).first()
        if person
        else None
    )
    chosen = ""
    if profile and profile.consent_changed_at:
        chosen = "email" if profile.electronic_notice_consent else "post"
    offered = wiz.texts_offered(request)
    number, opted_in = sms_settings(request.user)
    from community import notices

    # D44: the official-notices consent has no preset answer and says what
    # it covers (owner 2026-12-19 kept the wizard's email-or-mail choice; the
    # consent rules stay as on the Official notices page).
    return {
        "chosen": chosen,
        "notice_kinds": notices.NOTICE_KINDS,
        "notice_text": notices.CONSENT_TEXT,
        "texts": offered,
        "text_number": wiz.suggested_text_number(request.user) if offered else "",
        "texts_on": bool(number and opted_in),
        "text_pending": sms.pending(request.user) if offered and not opted_in else None,
        "address_lines": _address_lines(person),
    }


def _address_lines(person) -> list[str]:
    if person is None:
        return []
    from community.services import postal_address

    address, _source = postal_address(person)
    return [x for x in (address or "").splitlines() if x.strip()]


def _act_reach(request, action):
    from comms import sms
    from community import services

    if action == "next":
        delivery = request.POST.get("delivery", "")
        if delivery in ("email", "post"):
            try:
                services.record_notice_choice(
                    user=request.user,
                    consent=delivery == "email",
                    via="signup",
                    request=request,
                )
            except services.CommunityError as exc:
                messages.error(request, str(exc))
                return redirect("owner_setup_step", step=wiz.REACH)
        if request.POST.get("texts") == "on" and wiz.texts_offered(request):
            try:
                sms.start_verification(
                    user=request.user, number=request.POST.get("number", ""), request=request
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("owner_setup_step", step=wiz.REACH)
            except sms.SmsError as exc:
                messages.error(request, str(exc))
                return redirect("owner_setup_step", step=wiz.REACH)
            messages.info(request, "We texted you a 6-digit code. Type it here to turn texts on.")
            return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#texts")
        return None
    if action == "verify_text":
        try:
            number = sms.confirm(
                user=request.user, code=request.POST.get("code", ""), request=request
            )
        except sms.SmsError as exc:
            messages.error(request, str(exc))
            return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#texts")
        # Back to the step, not on: the delivery choice on the page is saved
        # by Continue (the code form carries only the code).
        messages.success(
            request,
            f"Urgent texts will go to your number {sms.masked(number)}. "
            "Check how we reach you, then press Continue.",
        )
        return redirect("owner_setup_step", step=wiz.REACH)
    return None


# --- Step 3: paying ------------------------------------------------------------------------


def _pay_context(request) -> dict:
    from payments.services import autopay_on, checks_accepted, online_payments_enabled

    homes = wiz.homes(request.user)
    lot = homes[0] if homes else None
    covered = wiz.household_autopay(request.user, lot) if lot is not None else None
    can_autopay = bool(lot) and autopay_on(request) and policy.can(request.user, "payments.pay")
    return {
        "lot": lot,
        "covered": covered,
        "can_autopay": can_autopay,
        "cards": wiz.pay_cards(lot) if can_autopay and not covered else [],
        # The board's "show the HOA's costs" setting, as on My account's cards.
        "show_costs": _costs_shown(),
        "online": online_payments_enabled(request),
        "checks": checks_accepted(request),
        "grace": _grace_words(lot),
    }


def _costs_shown() -> bool:
    from payments import costs

    try:
        return costs.shown()
    except Exception:  # a page that only words the costs never fails on them
        return False


def _grace_words(lot) -> str:
    """The go-live grace (no late fees while it runs, PR 275), in words, or ""."""
    if lot is None:
        return ""
    from ledger import go_live

    return go_live.owner_line(lot.pk)


def _act_pay(request, action):
    return None


# --- Step 4: your helper -------------------------------------------------------------------


def _helper_context(request) -> dict:
    from community import helpers  # only once the helpers are in (wiz.helpers_ready)

    choices = helpers.picker(request.user)
    return {
        "helpers": choices,
        "any_chosen": any(h["chosen"] for h in choices),
    }


def _act_helper(request, action):
    from community import helpers

    if action == "skip":
        # The wizard replaces the helper's first-use question: skipping keeps
        # the community's choice and it isn't asked again.
        helpers.keep(request.user)
        return None
    if action != "next":
        return None

    key = request.POST.get("helper", "")
    key = "" if key == "default" else key
    try:
        helpers.set_personal(request.user, key)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("owner_setup_step", step=wiz.HELPER)
    return None


# --- All set -------------------------------------------------------------------------------


def _done(request):
    wiz.mark(request.user, wiz.DONE, request=request)
    row = wiz.progress(request.user)
    helper = None
    if wiz.helpers_ready(request):
        from django.utils.safestring import mark_safe

        from community import helpers

        h = helpers.chosen(request.user)
        arts = h.dogs or ((h.art,) if h.art else ())
        helper = {
            "name": h.name,
            "drawings": [mark_safe(helpers.drawing(a, "everyday")) for a in arts],  # noqa: S308  # nosec B308 B703
        }
    return render(
        request,
        "community/owner_setup/done.html",
        {
            "row": row,
            "helper": helper,
            "reach": _reach_context(request),
            "pay_covered": None,
        },
    )


_STEP_CONTEXT = {
    wiz.HOME: _home_context,
    wiz.REACH: _reach_context,
    wiz.PAY: _pay_context,
    wiz.HELPER: _helper_context,
}
_ACTS = {wiz.HOME: _act_home, wiz.REACH: _act_reach, wiz.PAY: _act_pay, wiz.HELPER: _act_helper}


def _act(request, step, action):
    return _ACTS[step](request, action)
