"""The owner setup wizard's pages (D-OWNER-SETUP; ``community.owner_setup``).

Full screen (no sidebar), each step skippable, for owners on the deed only.
Every choice goes through the service that owns it; the wizard records only
which steps were passed."""

from __future__ import annotations

import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from community import clarity
from community import owner_setup as wiz
from core import policy

PAY_RETURN_KEY = "owner_setup_pay_return"
PAY_RETURN_SECONDS = 2 * 3600  # a set-up started from the wizard comes back to it


def _guard(request) -> None:
    if _practice(request) is None:
        policy.require(request.user, "owner_setup.use")


# --- Practice runs (owner 2026-12-19) -------------------------------------------------------
# "Have the try the owner setup feature start fresh, or allow it to define what is being
# tried (new owner, no contact details, new owner with email address etc)." A practice run
# shows the steps as a new owner in the chosen situation would see them, for whoever may send
# invitations; it lives in the session only and saves nothing (no service is called).

PRACTICE_KEY = "owner_setup_practice"
PRACTICE_HOME = "12 Practice Lane"
SCENARIOS = {
    "email": (
        "A new owner with an email address",
        "The home's only owner. Nothing chosen yet.",
    ),
    "bare": (
        "A new owner with no other contact details",
        "Only the email they activated their account with: no phone number and no mailing "
        "address on record.",
    ),
    "coowner": (
        "Two owners, the other's account not active yet",
        "The board has the other owner's email, so the invitation goes there.",
    ),
    "coowner_noemail": (
        "Two owners, no email for the other",
        "The new owner types the other owner's email address.",
    ),
    "covered": (
        "The household already pays automatically",
        "The other owner set up automatic payments, so the paying step says you're covered.",
    ),
}


def _practice(request):
    p = request.session.get(PRACTICE_KEY)
    if not (isinstance(p, dict) and p.get("s") in SCENARIOS):
        return None
    if not policy.can(request.user, "invite.send"):
        return None
    return p


def _from_another_run(request, p) -> bool:
    """A step form carries the practice run it was drawn in ("" for the real
    steps); one from another run is refused. A form without the field (drawn
    before this check) goes on as before."""
    sent = request.POST.get("practice_run")
    now = p.get("run", "") if p is not None else ""
    if sent is None:
        return False
    return sent != now


def _save_practice(request, p) -> None:
    request.session[PRACTICE_KEY] = p
    request.session.modified = True


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def owner_setup_try(request):
    """The board's "Try the owner setup steps": a practice run as a new owner in a chosen
    situation (nothing saved), or the real steps as yourself from step 1."""
    policy.require(request.user, "invite.send")
    if request.method == "POST":
        choice = request.POST.get("scenario", "")
        if request.POST.get("action") == "end":
            request.session.pop(PRACTICE_KEY, None)
            return redirect("rollout")
        if choice == "self" and wiz.may_use(request.user):
            request.session.pop(PRACTICE_KEY, None)
            return redirect(reverse("owner_setup") + "?restart=1")
        if choice in SCENARIOS:
            _save_practice(
                request,
                {
                    "s": choice,
                    "run": secrets.token_hex(8),
                    "done": [],
                    "delivery": "",
                    "helper": "",
                    "invited": False,
                },
            )
            return redirect("owner_setup_step", step=wiz.steps(request)[0])
        messages.error(request, "Pick what to try.")
    return render(
        request,
        "community/owner_setup/try.html",
        {
            "scenarios": [{"key": k, "title": t, "what": w} for k, (t, w) in SCENARIOS.items()],
            "can_self": wiz.may_use(request.user),
        },
    )


def _practice_tag(request, p) -> dict:
    """The practice tag beside the card: the situation and a one-time note."""
    note = p.pop("note", "")
    if note:
        _save_practice(request, p)
    return {"practice": SCENARIOS[p["s"]][0], "practice_note": note}


def _practice_context(request, step, p) -> dict:
    from payments.services import autopay_on, online_payments_enabled

    kind = p["s"]
    if step == wiz.HOME:
        co = []
        if kind in ("coowner", "coowner_noemail"):
            co = [
                {
                    "name": "Casey",
                    "person_id": 0,
                    "has_login": False,
                    "invited": bool(p.get("invited")),
                    "email_on_file": kind == "coowner",
                    "masked": "c\u2022\u2022\u2022@example.com",
                }
            ]
        return {"first_name": "Morgan", "homes": [{"label": PRACTICE_HOME}], "co_owners": co}
    if step == wiz.REACH:
        from community import notices

        offered = wiz.texts_offered(request, practice=True)
        return {
            "chosen": p.get("delivery", ""),
            "notice_kinds": notices.NOTICE_KINDS,
            "notice_text": notices.CONSENT_TEXT,
            "texts": offered,
            "text_number": "",
            "texts_on": False,
            "text_pending": None,
            "address_lines": [] if kind == "bare" else [PRACTICE_HOME],
        }
    if step == wiz.PAY:
        can_autopay = autopay_on(request)
        covered = None
        if p.get("paying"):  # set up earlier in this run: covered, as in real use
            covered = {"who": "", "kind": _PAY_METHODS[p["paying"]]}
        elif kind == "covered":
            covered = {"who": "Casey", "kind": "bank account"}
        return {
            "lot": {"pk": 0, "label": PRACTICE_HOME},
            "covered": covered,
            "can_autopay": can_autopay,
            "cards": wiz.pay_cards(None) if can_autopay and not covered else [],
            "show_costs": _costs_shown(),
            "online": online_payments_enabled(request),
            "no_checks_line": _no_checks_line(request),
            "check_line": _check_line(request),
            "grace": "",
        }
    ctx = _helper_context(request)
    if p.get("helper"):
        for h in ctx["helpers"]:
            h["chosen"] = h["key"] == p["helper"]
        ctx["any_chosen"] = True
    else:
        for h in ctx["helpers"]:
            h["chosen"] = False
        ctx["any_chosen"] = False
    return ctx


_PRACTICE_SAYS = {
    "invite": "Practice: in real use, Casey gets an email to activate their own account.",
    "ask_board": "Practice: in real use, this goes to the board to check the records.",
    "verify_text": "Practice: in real use, this turns urgent texts on.",
}


# What each card on the Paying step sends, and the kind of method it is.
_PAY_METHODS = {"us_bank_account": "bank account", "card": "card"}


def _practice_payment_page(request, p):
    """What stands in for the secure payment page in a practice run (owner 2026-12-30:
    "it just let me pick an option and continue on"): a run used to come straight back to
    the step, as if owners never reach the payment page."""
    return render(
        request,
        "community/owner_setup/practice_payment.html",
        {
            "method": request.GET["paying"],
            "kind": _PAY_METHODS[request.GET["paying"]],
            "practice_run": p.get("run", ""),
            **_practice_tag(request, p),
        },
    )


def _practice_pay_act(request, action, p):
    """Set up on a card opens the stand-in payment page; finishing there goes on
    to the next step, as the return from the real page does. None where the step has
    nothing to pick: it is passed like any other. Nothing is started or saved."""
    if not _practice_context(request, wiz.PAY, p)["cards"]:
        return None
    here = reverse("owner_setup_step", args=[wiz.PAY])
    method = request.POST.get("method", "")
    if method not in _PAY_METHODS:
        messages.error(request, PICK_A_WAY)
        return redirect(here)
    if action == "next":
        return redirect(f"{here}?paying={method}")
    p["paying"] = method
    p["note"] = "Practice: in real use, automatic payments would now be set up."
    if wiz.PAY not in p["done"]:
        p["done"].append(wiz.PAY)
    _save_practice(request, p)
    return redirect("owner_setup_step", step=wiz.next_step(wiz.PAY, request))


def _practice_act(request, step, action, p):
    if step == wiz.PAY and action in ("next", "paid"):
        response = _practice_pay_act(request, action, p)
        if response is not None:
            return response
    if action in _PRACTICE_SAYS:
        if action == "invite":
            p["invited"] = True
        # Said in the practice tag beside the card, never inside it (owner 2026-12-19:
        # "I want to understand layout as a user would see it").
        p["note"] = _PRACTICE_SAYS[action]
        _save_practice(request, p)
        return redirect("owner_setup_step", step=step)
    if action not in ("next", "skip"):
        return redirect("owner_setup_step", step=step)
    if action == "next" and step == wiz.REACH:
        if request.POST.get("delivery") in ("email", "post"):
            p["delivery"] = request.POST["delivery"]
        if request.POST.get("texts") == "on" and wiz.texts_offered(request, practice=True):
            p["note"] = "Practice: in real use, we'd text a code to that number."
    if action == "next" and step == wiz.HELPER:
        from community import helpers

        key = request.POST.get("helper", "")
        p["helper"] = key if key in helpers.HELPERS else ""
    if step not in p["done"]:
        p["done"].append(step)
    _save_practice(request, p)
    return redirect("owner_setup_step", step=wiz.next_step(step, request))


@login_required
@never_cache
def owner_setup(request):
    """Start or pick up where the owner left off. ``?restart=1`` (the board's
    "Try the owner setup steps yourself", owner 2026-12-19) always starts at
    step 1; every step shows the answers already saved, and nothing changes
    until a step is sent."""
    _guard(request)
    if request.GET.get("restart") == "1":
        request.session.pop(PRACTICE_KEY, None)
        policy.require(request.user, "owner_setup.use")
        wiz.progress(request.user, create=True)
        return redirect("owner_setup_step", step=wiz.steps(request)[0])
    p = _practice(request)
    if p is not None:
        return redirect("owner_setup_step", step=wiz.steps(request)[0])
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
    p = _practice(request)
    if request.method == "POST" and _from_another_run(request, p):
        # A form opened in one run (a practice or the real steps) and sent after
        # the run changed in another tab is never acted on: a practice answer is
        # never saved as the board member's own (catch-up #331).
        messages.error(
            request,
            "That page was from a practice run that has ended, so nothing was saved. "
            "Here is the step again."
            if p is None
            else "That page was from before this practice run, so nothing was saved. "
            "Here is the step again.",
        )
        return redirect("owner_setup_step", step=step)
    if p is not None:
        if step == wiz.DONE:
            return _done(request, practice=p)
        if request.method == "POST":
            return _practice_act(request, step, request.POST.get("action", ""), p)
        if step == wiz.PAY and request.GET.get("paying") in _PAY_METHODS:
            return _practice_payment_page(request, p)
    else:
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
    before = 0 if p is not None else (3 if request.session.get("setup_steps_done") == 3 else 0)
    context = {
        "step": step,
        # Right after activating, the count goes on from its three steps (#670).
        "number": before + order.index(step) + 1,
        "count": before + len(order),
        "before": range(before),
        "own_number": order.index(step) + 1,
        "back": wiz.prev_step(step, request),
        "steps": order,
    }
    context["practice_run"] = p.get("run", "") if p is not None else ""
    if p is not None:
        context.update(_practice_context(request, step, p))
        context.update(_practice_tag(request, p))
    else:
        context.update(_STEP_CONTEXT[step](request))
        from analytics.recorder import note_setup

        note_setup(request, step, passed=False)
    if context.get("text_pending"):  # the box for the texted code shows
        clarity.keep_off(request)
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
                request, "Invitation sent. They'll get an email to activate their account."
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
    from core import phones

    waiting = sms.pending(request.user) if offered and not opted_in else None
    # D44: the official-notices consent has no preset answer and says what
    # it covers (owner 2026-12-19 kept the wizard's email-or-mail choice; the
    # consent rules stay as on the Official notices page).
    return {
        "chosen": chosen,
        "notice_kinds": notices.NOTICE_KINDS,
        "notice_text": notices.CONSENT_TEXT,
        "texts": offered,
        # While a code waits, the number it went to: Continue sends a new one there.
        "text_number": (phones.display(waiting.number) if waiting else "")
        or (wiz.suggested_text_number(request.user) if offered else ""),
        "texts_on": bool(number and opted_in),
        "text_pending": waiting,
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

    code = request.POST.get("code", "").strip()
    if action in ("next", "verify_text"):
        # One form (#667): the choice above is kept whichever button is pressed.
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
    now = _reach_context(request) if action in ("next", "verify_text") else {}
    no_choice = action == "next" and not delivery and not now["chosen"]
    if action == "next" and not code:
        if request.POST.get("texts") == "on" and wiz.texts_offered(request):
            try:
                number = sms.turn_on_with_signin_number(
                    user=request.user, number=request.POST.get("number", ""), request=request
                )
                if number:
                    messages.success(request, f"Urgent texts will go to {sms.masked(number)}.")
                    return _say_later(request) if no_choice else None
                verification = sms.start_verification(
                    user=request.user, number=request.POST.get("number", ""), request=request
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("owner_setup_step", step=wiz.REACH)
            except sms.SmsError as exc:
                messages.error(request, str(exc))
                return redirect("owner_setup_step", step=wiz.REACH)
            messages.info(request, sms.sent_words(verification))
            return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#text-code")
        if now["text_pending"]:
            messages.info(
                request,
                "Urgent texts are off, because the code wasn't entered. You can turn them on "
                "any time on My profile.",
            )
        return _say_later(request) if no_choice else None
    if action == "verify_text" and not code:
        messages.error(request, "Type the code we texted you.")
        return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#text-code")
    if action in ("next", "verify_text"):
        if _another_number(request, now["text_pending"]):
            messages.error(
                request,
                f"That code is for your number {sms.masked(now['text_pending'].number)}. For "
                "another number, type it again, leave the code empty, check the box and press "
                "Continue.",
            )
            return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#text-code")
        try:
            number = sms.confirm(
                user=request.user,
                code=request.POST.get("code", ""),
                request=request,
                urgent=True,  # the button says Turn on urgent texts
            )
        except sms.SmsError as exc:
            messages.error(request, str(exc))
            return redirect(reverse("owner_setup_step", args=[wiz.REACH]) + "#text-code")
        if action == "next":
            messages.success(request, f"Urgent texts will go to {sms.masked(number)}.")
            return _say_later(request) if no_choice else None
        messages.success(
            request,
            f"Urgent texts will go to your number {sms.masked(number)}. "
            "Check how we reach you, then press Continue.",
        )
        return redirect("owner_setup_step", step=wiz.REACH)
    return None


def _another_number(request, waiting) -> bool:
    """Whether the number in the form was changed after the code went out."""
    from comms import sms

    typed = request.POST.get("number", "").strip()
    if waiting is None or not typed:
        return False
    try:
        return sms.normalize_number(typed) != waiting.number
    except ValidationError:
        return True


def _say_later(request) -> None:
    """Continue with neither email nor mail picked (#667): said, never decided for them."""
    messages.info(
        request,
        "You didn't pick email or mail. You can choose this later on My profile.",
    )


# --- Step 3: paying ------------------------------------------------------------------------


def _pay_context(request) -> dict:
    from payments.services import autopay_on, online_payments_enabled

    homes = wiz.homes(request.user)
    lot = homes[0] if homes else None
    covered = wiz.household_autopay(request.user, lot) if lot is not None else None
    can_autopay = bool(lot) and autopay_on(request) and policy.can(request.user, "payments.pay")
    pending = wiz.autopay_pending(request.user, lot) if can_autopay and not covered else ""
    return {
        "lot": lot,
        "covered": covered,
        "pending": pending,
        "can_autopay": can_autopay,
        "cards": wiz.pay_cards(lot) if can_autopay and not covered and pending != "waiting" else [],
        # The board's "show the HOA's costs" setting, as on My account's cards.
        "show_costs": _costs_shown(),
        "online": online_payments_enabled(request),
        "no_checks_line": _no_checks_line(request),
        "check_line": _check_line(request),
        "grace": _grace_words(lot),
        # G3 (owner 2026-12-21): the first automatic payment's date while the
        # portal's first charge is still ahead.
        "first_charge": _first_charge_words(autopay=can_autopay),
    }


def _no_checks_line(request) -> bool:
    """Whether the Paying step says checks are no longer accepted: never while the
    portal's first charge is still ahead, when owners pay the way they do today
    (owner 2026-12-24, #663)."""
    from ledger import go_live
    from payments.services import checks_accepted

    return not checks_accepted(request) and go_live.before_first_charge() is None


def _check_line(request) -> str:
    """Where an owner who pays by check goes instead, with the board's check fee when one is
    set (owner 2026-12-30), or "": never while checks are not accepted or the portal's first
    charge is still ahead (My account shows no check address then either)."""
    from community.models import CommunityProfile
    from ledger import go_live
    from payments.services import check_fee_words, checks_accepted

    if not checks_accepted(request) or go_live.before_first_charge() is not None:
        return ""
    if CommunityProfile.get().remit_to.strip():
        lead = "Paying by check? Press Skip for now. My account shows where to mail it. "
    else:
        lead = "Paying by check? Press Skip for now and ask the board where to mail it. "
    return (lead + check_fee_words()).strip()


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


def _first_charge_words(*, autopay: bool = True) -> str:
    from ledger import go_live

    if go_live.before_first_charge() is None:
        return ""
    if not autopay:  # no automatic payments offered here (release stand-in SIR-508)
        return go_live.nothing_due_words()
    return f"{go_live.autopay_words()} Pay earlier months the way you do today."


PICK_A_WAY = "Press Set up on the way you'd like to pay, or Skip for now."


def _act_pay(request, action):
    """Set up on a card opens the secure payment page. The step's own Continue is grayed out
    while there is a payment to set up, and refused here too, so nobody passes the step
    believing payments are set up (owner 2026-12-30: "it just let me pick an option and
    continue on"). Skip for now always passes. The step is recorded when the payment page
    returns (``payments.views._wizard_back``)."""
    if action != "next":
        return None
    context = _pay_context(request)
    if not context["cards"]:  # nothing to pick: covered, or no automatic payments here
        if "method" not in request.POST:
            return None
        # Set up, pressed on a page opened before that changed: never passed as set up
        # without a word (0.238.0 review, SIR-508).
        if context["covered"] or context["pending"]:  # the step says which
            messages.info(
                request,
                "Your home's automatic payments were already set up, so nothing was started.",
            )
        else:
            messages.error(request, "Automatic payments can't be set up right now.")
        return redirect("owner_setup_step", step=wiz.PAY)
    if request.POST.get("method") not in _PAY_METHODS:
        messages.error(request, PICK_A_WAY)
        return redirect("owner_setup_step", step=wiz.PAY)
    from payments.views import autopay_start

    return autopay_start(request, context["lot"].pk)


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
    # The default is ticked to start with: keeping it is no pick of one's own, so the login
    # goes on following the board's choice (#333 SIR-606).
    if key == "default" or (
        key == str(helpers.community_default().key) and not request.user.helper
    ):
        key = ""
    try:
        helpers.set_personal(request.user, key)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("owner_setup_step", step=wiz.HELPER)
    return None


# --- All set -------------------------------------------------------------------------------


def _done(request, practice=None):
    if practice is None:
        wiz.mark(request.user, wiz.DONE, request=request)
        request.session.pop("setup_steps_done", None)
        row = wiz.progress(request.user)
        reach = _reach_context(request)
        from community import checklist

        # Skipping Paying records the step, but only payments that are set up earn the
        # check mark (owner 2026-12-21: a skipped step showed as done; stand-in SIR-1105:
        # a skipped getting-started step is not automatic payments either).
        autopay = checklist.autopay_on(request.user, request)
        # Paused after a payment that didn't go through is not paying either (#858), at
        # any of their homes.
        paused = next(
            (
                home
                for home in wiz.homes(request.user)
                if wiz.autopay_pending(request.user, home) == "paused"
            ),
            None,
        )
        pay_set = bool(row and row.pay_at) and autopay is not False and paused is None
        # Owner 2026-12-21 ("There needs to be an ability to pay"): Set up payments right here
        # while automatic payments can be set up and aren't, whatever the Paying step said.
        if paused is not None:
            pay_url = reverse("autopay", args=[paused.pk])
        else:
            pay_url = "" if pay_set else checklist.payment_url(request.user, request)
        pay_offered = bool(pay_url)
    else:
        from types import SimpleNamespace

        done = practice["done"]
        row = SimpleNamespace(
            home_at=wiz.HOME in done, reach_at=wiz.REACH in done, pay_at=wiz.PAY in done
        )
        reach = {"chosen": practice.get("delivery", ""), "texts_on": False}
        # As in real use, passing or skipping Paying is not payments set up.
        from payments.services import autopay_on

        pay_url, paused = "", None
        pay_offered = autopay_on(request)
        pay_set = (
            bool(practice.get("paying"))
            or practice["s"] == "covered"
            or (row.pay_at and not pay_offered)
        )
    helper = card_note = None
    if wiz.helpers_ready(request):
        from django.utils.safestring import mark_safe

        from community import helpers

        if practice is None:
            from comms import text_info

            h = helpers.chosen(request.user)
            card_note = text_info.card_note(request)
        else:
            h = helpers.HELPERS.get(practice.get("helper", "")) or helpers.community_default()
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
            # The contact card for our texts shows the helper they picked.
            "card_note": card_note if card_note and card_note["shows"] else None,
            "reach": reach,
            "pay_covered": None,
            "pay_set": pay_set,
            "pay_url": pay_url,
            # Owner 2026-12-30: never "You're all set" while something here is left to do.
            "all_done": bool(reach["chosen"]) and (pay_set or not pay_offered),
            "pay_offered": pay_offered,
            "pay_paused": paused is not None,
            **(_practice_tag(request, practice) if practice else {}),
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
