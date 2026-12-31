import hmac

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import enrollment, invite_reasons, services
from accounts.models import Invitation
from community import clarity
from core import policy
from core.scoping import system_access

SESSION_KEY = "invitation_id"
SESSION_TOKEN_KEY = "invitation_token_hash"  # noqa: S105  # nosec B105
# A printed letter's sign-up (0.55): the address being confirmed, the keyed
# hash of the emailed check code, its expiry, wrong tries and sends, and the
# address once confirmed. Server-side session only.
SESSION_PAPER = "invitation_paper"
INVALID = "accounts/invite_invalid.html"
EMAIL_CODE_MINUTES = 15
EMAIL_CODE_TRIES = 5
EMAIL_CODE_SENDS = 3
# pay_code_ip: statement pay codes typed or scanned (D-PAY-CODE).
# verify_ip: the public Verify page (D-VERIFY-PUBLIC), files and codes alike.
CODE_LIMITS = {"code_ip": 20, "email_ip": 10, "pay_code_ip": 20, "verify_ip": 20}


def _limited(kind: str, request) -> bool:
    """Count one hit per client and hour; True past the limit (the same
    cache counter as the vendor form's, keyed with an HMAC of the address)."""
    import hashlib

    from django.conf import settings

    from core.net import client_ip, network_of

    client = network_of(client_ip(request) or "-")
    key = hmac.new(settings.SECRET_KEY.encode(), client.encode(), hashlib.sha256).hexdigest()[:40]
    from core import rate_limit

    # One fixed hour from the first hit (catch-up #295 SEC-002: incr reset it every 5 min).
    return rate_limit.over(f"inv-rl:{kind}:{key}", CODE_LIMITS[kind])


SESSION_WHO = "invitation_who"


def _start_session(request, invitation, token: str):
    return _start_session_hashed(request, invitation, services.token_hash(token))


def _start_session_hashed(request, invitation, code_hash: str):
    request.session.cycle_key()
    request.session.pop(SESSION_PAPER, None)
    request.session.pop(SESSION_WHO, None)
    request.session[SESSION_KEY] = invitation.pk
    request.session[SESSION_TOKEN_KEY] = code_hash
    services.mark_opened(invitation, request)
    return redirect("invite_accept")


def _start_letter(request, invitation, code: str):
    """A printed letter's code (D-OWNER-SETUP): one code per home. When it
    covers more than one owner, "Which owner are you?" comes first."""
    from accounts import home_signup

    code_hash = services.token_hash(code)
    owners = home_signup.open_for_hash(code_hash) if invitation.channel == "paper" else []
    if len(owners) <= 1:
        if home_signup.shared_with_a_role(invitation):
            return render(request, INVALID, status=404)
        return _start_session_hashed(request, invitation, code_hash)
    owners = home_signup.pickable(owners)
    if not owners:
        return render(request, INVALID, status=404)
    request.session.cycle_key()
    request.session.pop(SESSION_KEY, None)
    request.session.pop(SESSION_TOKEN_KEY, None)
    request.session[SESSION_WHO] = {"hash": code_hash, "ids": [inv.pk for inv in owners]}
    return redirect("invite_who")


@never_cache
@require_http_methods(["GET", "POST"])
def invite_who(request):
    """ "Which owner are you?" (D-OWNER-SETUP): the owners on record that the
    letter's code covers, by name only. A sign-in step: nothing is shown
    without the code, which lives in this session only."""
    from accounts import home_signup

    if request.user.is_authenticated:
        return render(request, INVALID, {"signed_in": True}, status=400)
    state = request.session.get(SESSION_WHO) or {}
    owners = [
        inv
        for inv in home_signup.open_for_hash(state.get("hash", ""))
        if inv.pk in state.get("ids", [])
    ]
    if not owners:
        request.session.pop(SESSION_WHO, None)
        return render(request, INVALID, invite_reasons.why(state.get("hash", "")), status=404)
    error = ""
    if request.method == "POST":
        chosen = next((inv for inv in owners if str(inv.pk) == request.POST.get("owner", "")), None)
        if chosen is not None:
            return _start_session_hashed(request, chosen, state["hash"])
        error = "Pick your name to go on."
    clarity.allow_signup(request)  # the letter's code stays in the session
    return render(
        request,
        "accounts/invite_who.html",
        {
            "owners": home_signup.choices(owners),
            "home": home_signup.home_label(owners),
            "error": error,
        },
    )


@never_cache
@require_http_methods(["GET", "POST"])
def signup_not_me(request, token):
    """ "This wasn't me" from the set-up email (D-OWNER-SETUP): a sign-in help
    step. GET shows what will happen; only the POST locks the login (mail
    scanners open links)."""
    from accounts import home_signup

    user = home_signup.user_for_not_me(token)
    if user is None:
        return render(request, "accounts/not_me.html", {"invalid": True}, status=404)
    if request.method == "POST":
        if _limited("code_ip", request):
            return render(request, "accounts/not_me.html", {"invalid": True}, status=429)
        locked = home_signup.lock_not_me(token, request=request)
        if locked is None:
            return render(request, "accounts/not_me.html", {"invalid": True}, status=404)
        if request.user.is_authenticated and request.user.pk == user.pk:
            from django.contrib.auth import logout

            logout(request)
        return render(request, "accounts/not_me.html", {"done": True, "locked": locked})
    return render(request, "accounts/not_me.html", {})


@never_cache
@require_GET
def invite_landing(request, token):
    """Swap the emailed token for a session marker, so the link leaves the URL bar."""
    if request.user.is_authenticated:
        return render(request, INVALID, {"signed_in": True}, status=400)
    from accounts.rollout import normalize_code

    # A printed letter's QR code carries its code; typed codes come through
    # invite_code. Either way only the hash is looked up.
    code = normalize_code(token)
    if code and _limited("code_ip", request):
        return render(request, INVALID, status=429)
    invitation = services.find_open_invitation(code or token)
    if invitation is None or not services.matches_record(invitation):
        return render(request, INVALID, invite_reasons.why_token(code or token), status=404)
    if code:
        return _start_letter(request, invitation, code)
    return _start_session(request, invitation, token)


@never_cache
@require_http_methods(["GET", "POST"])
def invite_code(request):
    """Printed invitation letters (feature ``paper_invitations``; off: 404 by
    the feature switch): type the letter's activation code. A sign-in step,
    limited per client. A code that was real says what happened to it (used,
    replaced, expired); every other one gets the same general answer. What was
    typed is shown back on the page only, never logged or audited."""
    from accounts.rollout import code_problem, normalize_code

    if request.user.is_authenticated:
        return render(request, INVALID, {"signed_in": True}, status=400)
    error = typed = ""
    if request.method == "POST":
        if _limited("code_ip", request):
            return render(request, "accounts/invite_code.html", {"limited": True}, status=429)
        typed = request.POST.get("code", "")[:40]
        code = normalize_code(typed)
        invitation = services.find_open_invitation(code) if code else None
        if invitation is not None and services.matches_record(invitation):
            return _start_letter(request, invitation, code)
        reason = invite_reasons.why_token(code)
        if reason:
            return render(request, INVALID, reason, status=404)
        from audit.services import record_event

        record_event("invite.code_refused", request=request, metadata={"reason": "letter_code"})
        error = code_problem(typed) or (
            "That code doesn't work. Check it against your letter, or ask the board for a new one."
        )
    return render(request, "accounts/invite_code.html", {"error": error, "typed": typed})


@never_cache
@require_http_methods(["GET", "POST"])
def invite_accept(request):
    invitation_id = request.session.get(SESSION_KEY)
    token_hash = request.session.get(SESSION_TOKEN_KEY) or ""
    with system_access("invite_accept"):
        invitation = Invitation.objects.filter(pk=invitation_id).pending().first()
    # The link that started this session must still be the current one: a
    # resent or revoked invitation ends any half-finished acceptance.
    if (
        request.user.is_authenticated
        or invitation is None
        or not token_hash
        or not hmac.compare_digest(invitation.token_hash or "", token_hash)
        # The person's email changed since the link was sent (D59): the link
        # is dead before a password is typed, not only when it is saved.
        or not services.matches_record(invitation)
    ):
        request.session.pop(SESSION_KEY, None)
        request.session.pop(SESSION_TOKEN_KEY, None)
        reason = {} if request.user.is_authenticated else invite_reasons.why(token_hash)
        return render(request, INVALID, reason, status=404)

    confirmed_email, just_confirmed = "", False
    if invitation.channel == "paper":
        confirmed_email, response = _paper_email_step(request, invitation)
        if response is not None:
            return response
        just_confirmed = request.POST.get("step") == "code"

    # Two owners on one inbox, the other already activated: said at once, with what to do
    # (D-SHARED-INBOX). Only whoever holds the link emailed to that address sees this.
    if invitation.channel != "paper" and services.email_taken(invitation):
        return render(request, INVALID, {"why": "email_taken", "email": invitation.email})

    # Passwordless for everyone (D-OWNER-SETUP, owner 2026-12-19; owners 2026-12-20;
    # board, staff and the first sysadmin 2026-12-21, "make the initial sign up of the
    # sysadmin passwordless too"): Continue creates the login with no password; the
    # next steps add a passkey or app and recovery codes. A password can be set later
    # on My profile. Only Continue, or the right code from the email (#670: a letter's
    # sign-up has nothing more to confirm), creates the login: any other POST (an older
    # tab's "use a different address", a double tap) shows the page again.
    error = ""
    if request.method == "POST" and (request.POST.get("step") == "passwordless" or just_confirmed):
        try:
            user = services.accept_invitation(
                invitation,
                password=None,
                request=request,
                email=confirmed_email,
                token_hash=token_hash,
            )
        except services.InvitationError as exc:
            error = str(exc)
        else:
            request.session.pop(SESSION_KEY, None)
            request.session.pop(SESSION_TOKEN_KEY, None)
            request.session.pop(SESSION_PAPER, None)
            login(request, user, backend="allauth.account.auth_backends.AuthenticationBackend")
            enrollment.grant(request, via="invite")
            enrollment.mark_passwordless(request)
            return redirect("mfa_index")
    _may_record(request, invitation)
    return render(
        request,
        "accounts/invite_accept.html",
        {
            "error": error,
            "email": confirmed_email or invitation.email,
            "phone_codes": _phone_codes_offered(),
        },
    )


def _may_record(request, invitation) -> None:
    """Microsoft Clarity may load on this sign-up page (D-CLARITY-SIGNUP):
    nothing secret is on it, and the person holds no elevated role."""
    from accounts import phone_signin

    if not phone_signin.elevated_person(invitation.person):
        clarity.allow_signup(request)


def _setting_up_for(invitation) -> str:
    """ "Morgan Lee, 14 Hillcrest Lane": whose account a letter's sign-up is
    making (the code may cover every owner of a home, D-OWNER-SETUP)."""
    from accounts.rollout import homes_of

    with system_access("sign-up: whose account"):
        person = invitation.person
        homes = homes_of(person)
    name = person.display_name
    return f"{name}, {homes[0].label}" if homes else name


def _phone_codes_offered() -> bool:
    """Text codes (D164) are on and usable for homeowners now (the person may
    still be refused if they hold an elevated role)."""
    from accounts import phone_signin

    try:
        return not phone_signin.community_reasons()
    except Exception:  # a page that only words a choice never fails on it
        return False


def _code_hash(code: str) -> str:
    import hashlib

    from django.conf import settings

    return hmac.new(settings.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()


def _signups_closed_for(invitation, email: str) -> bool:
    """Whether the message hold would stop the emailed code (owner sign-ups are closed).
    Only a board member's or sysadmin's own address on record passes; any other address
    gets the same answer, so nobody learns whose it is."""
    from accounts import rollout
    from comms import mailhold

    if not rollout.signups_closed():
        return False
    with system_access("sign-up: address on record"):
        on_record = (invitation.person.email or "").strip().lower()
    return email.lower() != on_record or mailhold.invitation_held(email)


def _paper_email_step(request, invitation):
    """A printed letter's sign-up: the owner gives an email address of their
    own and types the 6-digit number emailed to it, before choosing a
    password. This only proves the mailbox works and is theirs to read; it
    is never a second factor (a passkey or app is still required next).
    Returns (confirmed address, None) when done, else ("", a response)."""
    import secrets

    from django import forms as dj_forms
    from django.core.mail import send_mail
    from django.utils import timezone

    from accounts.models import User, normalize_email_address
    from audit.services import record_event

    state = request.session.get(SESSION_PAPER) or {}
    if state.get("invitation") != invitation.pk:
        state = {"invitation": invitation.pk}
    if state.get("confirmed"):
        return state["confirmed"], None
    error = ""
    step = request.POST.get("step", "") if request.method == "POST" else ""
    now = timezone.now().timestamp()
    # When the codes of the last hour were sent; older ones are forgotten.
    sent = state.get("sends")
    # (A number before 0.190, in a session begun then.)
    sent = [at for at in sent if at > now - 3600] if isinstance(sent, list) else []
    if step == "email":
        field = dj_forms.EmailField(max_length=254)
        try:
            email = normalize_email_address(field.clean(request.POST.get("email", "")))
        except dj_forms.ValidationError:
            email = ""
        if not email:
            error = "Enter a valid email address."
        elif len(sent) >= EMAIL_CODE_SENDS or _limited("email_ip", request):
            error = "Too many codes were sent. Wait an hour, or ask the board for help."
        elif _signups_closed_for(invitation, email):
            error = (
                "Sign-ups aren't open yet, so no code was sent. Keep your letter and try again "
                "once the board says they are open. If the letter's code has expired by then, ask "
                "the board for a new letter."
            )
        else:
            code = f"{secrets.randbelow(10**6):06d}"
            # SEC-003 (0.55.0 full check): the page answers the same whether
            # or not the address already has a login (no account-existence
            # signal before sign-in). An address with a login gets a notice
            # instead of a code, so the step can never be completed with it.
            taken = User.objects.filter(email=email).exists()
            if taken:
                subject = "Someone tried to use this address to activate an account"
                message = (
                    "Someone activating an account from a printed invitation letter entered this "
                    "email address. It already belongs to an account, so we did not send a "
                    "code and it can't be used for another one. If it was you, sign in "
                    "with your existing account instead. If it wasn't you, you can ignore "
                    "this email."
                )
            else:
                subject = "Your email check code"
                message = (
                    f"Your code to confirm this email address is {code}.\n\n"
                    f"It works for {EMAIL_CODE_MINUTES} minutes. It is only for "
                    "checking this address while you activate your account; it is not a password "
                    "and never a way to sign in. If you didn't ask for it, ignore "
                    "this email."
                )
            from core.email import signin_mail

            try:
                with signin_mail():  # EXP-005
                    send_mail(
                        subject=subject,
                        message=message,
                        from_email=None,
                        recipient_list=[email],
                    )
            except Exception:  # the relay's error is not the owner's
                error = "The email could not be sent just now. Try again in a few minutes."
            else:
                state.update(
                    email=email,
                    # A taken address gets a code nobody was told: it never matches.
                    code=_code_hash(code if not taken else secrets.token_hex(16)),
                    expires=now + EMAIL_CODE_MINUTES * 60,
                    tries=0,
                    sends=[*sent, now],
                )
                record_event(
                    "invite.email_code_sent",
                    request=request,
                    target=invitation,
                    metadata={"person_id": invitation.person_id},
                )
    elif step == "code" and state.get("code"):
        typed = "".join(ch for ch in request.POST.get("code", "")[:20] if ch.isdigit())
        if state.get("expires", 0) < now or state.get("tries", 0) >= EMAIL_CODE_TRIES:
            state.pop("code", None)
            error = "That code has expired. Send a new one."
        elif len(typed) == 6 and hmac.compare_digest(_code_hash(typed), state["code"]):
            state["confirmed"] = state["email"]
            state.pop("code", None)
            request.session[SESSION_PAPER] = state
            return state["confirmed"], None
        else:
            state["tries"] = state.get("tries", 0) + 1
            if state["tries"] >= EMAIL_CODE_TRIES:
                state.pop("code", None)
                record_event(
                    "invite.code_refused", request=request, metadata={"reason": "email_code"}
                )
                error = "Too many wrong tries. Send a new code."
            else:
                error = "That code is not right."
    elif step == "change":
        for key in ("email", "code", "expires", "tries"):
            state.pop(key, None)
    request.session[SESSION_PAPER] = state
    if not state.get("code"):  # never while the box for the emailed code shows
        _may_record(request, invitation)
    return "", render(
        request,
        "accounts/invite_paper_email.html",
        {
            "awaiting_code": bool(state.get("code")),
            "email": state.get("email", ""),
            "error": error,
            "setting_up_for": _setting_up_for(invitation),
            "phone_codes": _phone_codes_offered(),
        },
        status=200,
    )


@never_cache
@require_http_methods(["GET", "POST"])
def enroll_with_code(request):
    """After an assisted reset: the code from the approving board member."""
    from accounts import mfa_reset

    if not request.user.is_authenticated:
        return redirect("account_login")
    reset = mfa_reset.open_reset_for(request.user)
    if reset is None:
        return redirect("mfa_index")
    error = None
    if request.method == "POST" and reset.status == "awaiting_code":
        if mfa_reset.redeem_code(
            user=request.user, code=request.POST.get("code", ""), request=request
        ):
            enrollment.grant(request, via="reset")
            messages.success(request, "Code accepted.")
            return redirect("mfa_index")
        reset.refresh_from_db()
        error = "That code is not right."
    return render(request, "accounts/enroll_with_code.html", {"reset": reset, "error": error})


@never_cache
@require_GET
def account_setup_expired(request):
    return render(
        request,
        "accounts/setup_expired.html",
        {"known": bool(enrollment.remembered(request))},
        status=403,
    )


@never_cache
@require_POST
def account_setup_done(request):
    """Step 3's "I've saved them": ends the guided setup in this session.

    Closing the enrollment window early only narrows access; the middleware
    already sends anyone without a passkey or app back to step 2.
    """
    if not request.user.is_authenticated:
        return redirect("account_login")
    from accounts.auth import has_second_factor

    if not has_second_factor(request.user):
        return redirect("mfa_index")
    return finish_setup(request, f"Your sign-in is ready. Next time, {next_sign_in(request.user)}.")


def next_sign_in(user) -> str:
    """How this person signs in next time, by what they really set up (#673)."""
    from allauth.mfa.models import Authenticator

    kinds = set(Authenticator.objects.filter(user=user).values_list("type", flat=True))
    first = "your password" if user.has_usable_password() else "the code we email you"
    if Authenticator.Type.WEBAUTHN in kinds:
        return "sign in with your passkey"
    if Authenticator.Type.TOTP in kinds:
        return f"sign in with {first}, then the code from your authenticator app"
    return f"sign in with {first}, then the code we text you"


SETUP_STEPS_DONE = "setup_steps_done"


def finish_setup(request, done_message: str):
    """Ends the guided setup in this session and sends the person on: the
    notices choice if due, else the welcome page or the dashboard. Callers
    have already checked the person has a second factor."""
    enrollment.clear(request)
    messages.success(request, done_message)
    # D-OWNER-SETUP (owner 2026-12-19): owners on the deed go on to the setup
    # wizard (home, how we reach you, paying, helper); it asks the D44
    # notices question itself.
    from community import owner_setup

    if owner_setup.due(request.user):
        # Their steps count on from the three just done (#670).
        request.session[SETUP_STEPS_DONE] = 3
        return redirect("owner_setup")
    # D44: owners on the deed who have not chosen yet are asked once how they
    # want official notices (only now, with the authenticator in place).
    from community.services import notice_choice_due

    if notice_choice_due(request.user):
        return redirect("notice_choice")
    # D73: the welcome page once, then the dashboard.
    from community.help import after_setup_url

    return redirect(after_setup_url(request.user, request))


# --- Bulk onboarding (Milestone 4) ---------------------------------------------------


@login_required
def onboarding(request):
    """The old Onboarding page: now the sign-ups tab of Homes and owners
    (WT-002); the letters download still lives on the invitations URL."""
    from django.urls import reverse

    from accounts.board_views import signups_url

    policy.require(request.user, "invite.send")
    if request.GET.get("letters") == "1":
        return redirect(reverse("invitations") + "?letters=1")
    return redirect(signups_url())


@never_cache
@require_http_methods(["GET", "POST"])
def console_signin(request, token):
    """The one-time link printed by ``breakglass_signin_link`` (accounts.console_link):
    GET explains, POST signs in once with the setup window open."""
    from accounts import console_link

    if request.user.is_authenticated:
        return render(request, INVALID, status=400)
    try:
        console_link.check(token)
    except console_link.ConsoleLinkError as exc:
        return render(request, "accounts/console_signin.html", {"error": str(exc)}, status=404)
    if request.method == "POST":
        try:
            console_link.use(token, request=request)
        except console_link.ConsoleLinkError as exc:
            return render(request, "accounts/console_signin.html", {"error": str(exc)}, status=404)
        return redirect("mfa_index")
    return render(request, "accounts/console_signin.html", {})


@login_required
@require_POST
def sign_out_others(request):
    """A lost or sold phone (#676): every other device this login is signed in on is
    signed out, and every remembered one is forgotten. This one stays signed in."""
    from django.contrib.auth import update_session_auth_hash
    from django.db.models import F

    from accounts import connector
    from accounts.models import User
    from audit.services import record_event

    user = request.user
    User.objects.filter(pk=user.pk).update(session_generation=F("session_generation") + 1)
    user.refresh_from_db(fields=["session_generation"])
    update_session_auth_hash(request, user)
    connector.end_for_user(user, "signed_out", request=request)  # Claude is one of them
    record_event("auth.other_devices_signed_out", actor=user, request=request, target=user)
    messages.success(
        request,
        "Your other devices are signed out. If a lost phone has a passkey for this portal, "
        "remove that passkey here too.",
    )
    return redirect("mfa_index")


@login_required
@require_POST
def passkey_later(request):
    """ "Not now" on "Sign in faster on this computer next time?" (accounts.passkey_nudge):
    remembered on this browser for a year."""
    from django.utils.http import url_has_allowed_host_and_scheme

    from accounts import passkey_nudge

    back = request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(back, {request.get_host()}, request.is_secure()):
        back = "/"
    response = redirect(back)
    passkey_nudge.later(request, response)
    return response
