"""A fresh second factor for the destructive and security-root steps only
(owner's decision D168, 2026-12-01: "we're managing an HOA, not a nuclear
power plant"). Sign-in itself always needs strong authentication; this check
is asked again only for the actions listed in :data:`REGISTRY` (keys and
connections, server secrets, the recovery kit, restoring a backup, disposing
of or deleting records, lowering the security level or lengthening the
confirm window past its preset, changing the board permissions, granting a
role, seat or office, resetting someone's sign-in methods, switching live payments on,
and the D164 sign-in method changes). Everything else (approvals that need a
second person, signing, publishing, voting, autopay, routine server tasks)
asks for nothing more than the signed-in session.

Fresh means allauth recorded a second-factor use in this session within the
last :func:`window_seconds`: one clock, the governing rule
``security.confirm_window_minutes`` (preset by the security level: 5 minutes
at High, 30 at Medium and Low; the board may record 1-30). A passkey
(WebAuthn), or an authenticator-app code for a login that has no passkey yet.
A password alone, an emailed code (allauth's "code" method) and a recovery
code never count. The prompt is allauth's own MFA re-authentication page
(``mfa_reauthenticate_webauthn`` for a passkey, ``mfa_reauthenticate`` for the
app).

Never while demo-switched (D97; review fixes 0.45.0): the session's second
factor is the real user's, not the persona's, so nothing here is fresh while
a board member views the POC as a persona, and :func:`required` refuses
outright instead of asking."""

from __future__ import annotations

import contextlib
import time
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse

WINDOW_SECONDS = 5 * 60  # the High preset, used when no rule can be read (D111)
MIN_MINUTES, MAX_MINUTES = 1, 30  # code floor and ceiling of the setting
_CACHE_ATTR = "_confirm_window_minutes"


def _minutes(request=None) -> int:
    """The governing rule ``security.confirm_window_minutes`` (preset by the
    security level: High 5, Medium 30, Low 30; the board may record its own),
    held between 1 and 30 whatever is stored, read once per request."""
    # Only a value this module stored (a test double's attributes never count).
    cached = getattr(request, "__dict__", {}).get(_CACHE_ATTR) if request is not None else None
    if cached is not None:
        return cached
    try:
        from community.rules import rule

        value = rule("security.confirm_window_minutes")
    except Exception:  # no database yet (checks at start-up): the strictest
        value = None
    minutes = WINDOW_SECONDS // 60 if value is None else int(value)
    minutes = max(MIN_MINUTES, min(MAX_MINUTES, minutes))
    if request is not None:
        with contextlib.suppress(AttributeError):
            setattr(request, _CACHE_ATTR, minutes)
    return minutes


def window_seconds(request=None) -> int:
    """How long a second-factor check stays fresh: one clock for every
    fresh-checked action (D168; no separate shorter cap)."""
    return _minutes(request) * 60


def window_words(request=None) -> str:
    """The window in words, for messages ("15 minutes", "1 minute")."""
    minutes = window_seconds(request) // 60
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


def method_words(user) -> str:
    return "passkey" if has_passkey(user) else "authenticator app"


def confirm_words(request=None) -> str:
    """The refusal a service raises when the check is not fresh."""
    return (
        "This needs a fresh check: confirm it's you with your passkey or authenticator app "
        f"first (the check lasts {window_words(request)}), then try again."
    )


SESSION_KEY = "account_authentication_methods"
PASSKEY, APP = "webauthn", "totp"


def _waiting(user) -> frozenset:
    """Passkeys and apps still in their 24-hour wait never count (BUG-001)."""
    from accounts.new_methods import waiting_ids

    return waiting_ids(user)


def has_passkey(user, exclude: frozenset = frozenset()) -> bool:
    from allauth.mfa.models import Authenticator

    from core import request_cache

    without = _waiting(user) | frozenset(exclude)
    # Asked for each matter on a list (``sole_board``): read once while a page is only read.
    return request_cache.remember(
        f"fresh_mfa.passkey:{user.pk}:{','.join(map(str, sorted(without)))}",
        lambda: (
            Authenticator.objects.filter(user=user, type=Authenticator.Type.WEBAUTHN)
            .exclude(pk__in=list(without))
            .exists()
        ),
    )


def accepted_types(user, exclude: frozenset = frozenset()) -> frozenset[str]:
    """A passkey when the login has one (phishing-resistant); otherwise an
    authenticator-app code until a passkey is added. ``exclude``: passkeys
    that don't count (release 0.132.0 review SEC-003: an unconfirmed passkey
    beside a trusted app must not make the app's code unacceptable)."""
    if has_passkey(user, exclude):
        return frozenset({PASSKEY})
    return frozenset({PASSKEY, APP})


_IDS_ATTR = "_fresh_mfa_current_ids"


def _current_ids(request, user) -> frozenset:
    """The ids of the passkeys and apps ``user`` has now, read once per
    request. A use recorded in the session by a passkey or app since removed
    never counts (0.106.0 review EXP-003, owner 2026-12-13): removing it ends
    the sign-in it gave at once, for the fresh check and for the live
    meeting's 12 hours alike; the next sensitive step asks for one that
    remains."""
    from allauth.mfa.models import Authenticator

    cached = getattr(request, "__dict__", {}).get(_IDS_ATTR)
    if cached is not None and cached[0] == user.pk:
        return cached[1]
    ids = frozenset(
        Authenticator.objects.filter(
            user=user, type__in=(Authenticator.Type.WEBAUTHN, Authenticator.Type.TOTP)
        ).values_list("pk", flat=True)
    )
    with contextlib.suppress(AttributeError):
        setattr(request, _IDS_ATTR, (user.pk, ids))
    return ids


def _counts(entry, wanted, waiting, current) -> bool:
    """A session entry for an accepted, working second factor: a passkey or
    app of the wanted type, not in its 24-hour wait, and (allauth records the
    authenticator's id with every use) not removed since."""
    if not isinstance(entry, dict) or entry.get("method") != "mfa":
        return False
    if entry.get("type") not in wanted or entry.get("id") in waiting:
        return False
    return "id" not in entry or entry.get("id") in current


def last_factor(request, exclude: frozenset = frozenset()) -> tuple[float, str] | None:
    """(when, type) of the newest accepted second factor used in this
    session (a passkey, or an app code for a login without a passkey; the
    sign-in itself counts; never one removed since, EXP-003), or None.
    ``exclude``: authenticator ids that must not count (then a use recorded
    without an id does not count either)."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    wanted = accepted_types(user, exclude) if exclude else accepted_types(user)
    waiting = _waiting(user) | frozenset(exclude)
    current = _current_ids(request, user)
    best = None
    for entry in request.session.get(SESSION_KEY) or []:
        if not _counts(entry, wanted, waiting, current):
            continue
        if exclude and "id" not in entry:
            continue
        try:
            at = float(entry.get("at"))
        except (TypeError, ValueError):
            continue
        if best is None or at > best[0]:
            best = (at, str(entry.get("type")))
    return best


def last_factor_at(request) -> float | None:
    """When an accepted second factor was last used in this session."""
    found = last_factor(request)
    return None if found is None else found[0]


def _switched(request) -> bool:
    from core import demo_mode

    return demo_mode.switched(request)


def is_fresh(
    request,
    now: float | None = None,
    seconds: int | None = None,
    exclude: frozenset = frozenset(),
) -> bool:
    """``seconds``: an approval rule's own window (D181), else the
    community's one clock. ``exclude``: authenticator ids whose use does not
    count (accounts.mfa_views: unconfirmed new methods)."""
    if request is None or _switched(request):
        return False
    found = last_factor(request, exclude) if exclude else last_factor(request)
    at = None if found is None else found[0]
    if at is None:
        return False
    now = time.time() if now is None else now
    window = window_seconds(request) if seconds is None else int(seconds)
    return 0 <= now - at < window


def fresh_type(request, now: float | None = None) -> str | None:
    """Which accepted second factor was used within the window: ``PASSKEY``
    or ``APP`` (the newest), or None when none is fresh (electronic
    signatures, D121, record the method on each signature)."""
    if not is_fresh(request, now):
        return None
    wanted = accepted_types(request.user)
    waiting = _waiting(request.user)
    current = _current_ids(request, request.user)
    best = None
    for entry in request.session.get(SESSION_KEY) or []:
        if not _counts(entry, wanted, waiting, current):
            continue
        try:
            at = float(entry.get("at"))
        except (TypeError, ValueError):
            continue
        if best is None or at > best[0]:
            best = (at, entry.get("type"))
    return best[1] if best else None


def prompt_url(request, next_url: str) -> str:
    name = "mfa_reauthenticate_webauthn" if has_passkey(request.user) else "mfa_reauthenticate"
    return f"{reverse(name)}?{urlencode({'next': next_url})}"


def required(view):
    """Decorator: GET and POST need a fresh second factor (after the view's
    own permission check, which the caller does first). Used by the pages of
    the fresh-checked actions only (:data:`REGISTRY`); the window is the
    security level's (one clock)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_fresh(request):
            return ask(request)
        return view(request, *args, **kwargs)

    return wrapper


def require(request, *, error=PermissionDenied, seconds: int | None = None) -> None:
    """A service's own check (so every route asks, D168): raise
    ``error`` with words that say how long the check lasts unless this
    session's second factor is fresh. ``request`` None is trusted server
    code (a management command, demo seeding, a scheduled job): it has no
    session and no person at a browser, so there is nothing to ask; every
    page passes its request."""
    if request is None:
        return
    if _switched(request):
        from core import demo_mode

        raise error(demo_mode.SWITCHED_MESSAGE)
    if not is_fresh(request, seconds=seconds):
        raise error(refusal(request, seconds=seconds))


def ask(request, next_url: str | None = None):
    """Send the person to the second-factor prompt, then back to
    ``next_url`` (this page by default). A POST is kept and finished after
    the check (:mod:`core.fresh_resume`, owner 2026-12-02). Refused
    outright while demo-switched (no second factor can be fresh)."""
    if _switched(request):
        from core import demo_mode

        raise PermissionDenied(demo_mode.SWITCHED_MESSAGE)
    if request.method == "POST":
        messages.info(
            request,
            f"Confirm it's you again with your {method_words(request.user)} to finish: "
            f"what you entered is kept for a few minutes. The check lasts "
            f"{window_words(request)}.",
        )
    return resume_prompt(request, next_url)


def resume_prompt(request, next_url: str | None = None):
    """The one way to the prompt from a page or a submission: a POST is kept
    (never its secrets or files) and finished after the check; a GET returns
    to ``next_url`` (this page by default). Callers add their own note."""
    if _switched(request):
        from core import demo_mode

        raise PermissionDenied(demo_mode.SWITCHED_MESSAGE)
    if request.method == "POST":
        from core import fresh_resume
        from core.middleware import _safe_back

        # Back to the page the button was on: the button's own address only
        # accepts a submission (owner 2026-12-02, the 405 after a check).
        back = next_url or _safe_back(request, request.META.get("HTTP_REFERER"))
        record = fresh_resume.keep(request, back)
        if record is not None:
            return redirect(prompt_url(request, fresh_resume.resume_url(record)))
        next_url = back
    return redirect(prompt_url(request, next_url or request.get_full_path()))


def refusal(request, words: str | None = None, *, seconds: int | None = None) -> str:
    """The words a service raises when the check is not fresh, noting on the
    request that the change can be kept and finished after the check (the
    middleware asks; :mod:`core.fresh_resume`). ``seconds``: the approval
    rule's own window the check missed."""
    from core import fresh_resume

    words = words or confirm_words(request)
    if request is not None and not _switched(request):
        fresh_resume.mark_refused(request, words, seconds=seconds)
    return words


# --- The registry (D168) ----------------------------------------------------------------
# Every function that asks for a fresh second factor, as "module:function"
# (the top-level function the check sits in). core/tests/test_fresh_registry.py
# reads the code and fails when a check is added or removed without this list
# changing with it, so "Who can do what" (core.role_map.FRESH_MFA_ACTIONS)
# stays true. A page that asks before calling its service is listed with the
# service. ``DISPLAY_ONLY`` reads whether the check is fresh to show a page
# (a "Confirm it's you" link, a key's last four, the setup-mode banner).
REGISTRY: dict[str, str] = {
    # Keys and connections (D93): one check covers opening a form through saving it.
    "core.keys_views:_keys_service": "Save, test or remove a service key; switch live payments "
    "on; Ubuntu Pro",
    "core.keys_views:_keys_bank_connections": "Add, rename or remove a bank connection",
    "core.keys_views:_decide": "Approve, refuse or cancel a key change or a pin move",
    "core.credentials:fresh_mfa_ok": "A Stripe key change confirmed in person",
    # Server secrets and the recovery kit (D136); removing files; restoring a backup (D98).
    "core.browser_ops:_check_person": "Request a server task that changes a server secret, the "
    "recovery kit, Ubuntu Pro, or removes the local copies of files",
    "core.browser_ops:decide": "Approve or refuse such a server task (never to cancel)",
    "core.browser_ops_views:_server_secret": "A server secret's page",  # nosec B105 (a name)
    "core.browser_ops_views:_decide_or_input": "Decide such a task, or paste its token or key",
    "core.browser_ops_views:_file_store_page": "Remove the local copies of files",
    "core.browser_ops_views:_recovery_kit": "Make a recovery kit",
    "core.browser_ops_views:_recovery_kit_download": "Download a recovery kit",
    "core.browser_ops_views:_recovery_kit_restore": "Restore from a recovery kit",
    # Owner 2026-12-24: the typed lines say where the keys to everything are kept.
    "core.browser_ops_views:emergency_sheet_lines": "See where things are kept (the emergency "
    "sheet's typed lines)",
    "core.emergency_sheet:print_sheet": "Print the emergency sheet once lines are typed in",
    "core.browser_ops_views:emergency_sheet_print": "Print the emergency sheet once lines are "
    "typed in",
    "core.recovery_kit:take": "Download a recovery kit",
    "core.server_task_views:_backup_restore": "Restore the live portal from a backup",
    "core.host_tasks:check_restore": "Restore the live portal from a backup",
    # D178 (owner 2026-12-08): the production switch, and opening mail with
    # the held messages reviewed.
    "core.browser_ops_views:make_production_page": "Make this the production site",
    # D198: a preview of the next release on a test system (its approval rule's check).
    "core.browser_ops_views:preview_page": "Use a preview of the next release (a test system only)",
    # D-AUTOINSTALL (0.98.0, owner 2026-12-11): turning on automatic installs (its approval rule).
    "core.views:_auto_install_action": "Turn on automatic installs of new releases (a test "
    "system only)",
    "comms.mailhold:fresh_needed": "Open mail to the community and decide which held "
    "messages are sent",
    "comms.mailhold_views:mail_hold_open": "Open mail to the community (the review of held "
    "messages)",
    # D-PRELAUNCH (0.139.0): each approval of a pre-launch send past the hold.
    "comms.owner_comms:approve": "Approve a pre-launch send past the message hold",
    "comms.owner_comms_views:owner_communication_approve": "Approve a pre-launch send past the "
    "message hold",
    # Setup mode or the only board member: the page said it sends now (#788).
    "comms.owner_comms_views:_needs_check_first": "Approve a notice to owners alone",
    # D-GOLIVE-SIGNUP (G6, owner 2026-12-21): one board member stops every
    # automatic payment at once (release 0.155 review SEC-001).
    "payments.autopay_pause:pause": "Pause every automatic payment",
    # Disposing of records.
    "documents.retention:_require_fresh": "Propose or confirm a disposal of records",
    "documents.retention_views:disposal_propose": "Propose a disposal of records",
    "documents.retention_views:disposal_decide": "Confirm a disposal of records",
    "operations.vendor_onboarding:_require_fresh_dispose": "Propose or confirm a W-9 disposal",
    "operations.onboarding_views:w9_disposal": "Propose or confirm a W-9 disposal",
    "accounts.mfa_views:_fresh_for_elevated": "Add or remove a passkey or authenticator app, "
    "or make new recovery codes (board, staff and sysadmin logins that already have one)",
    # D-SIGNIN-EASY (owner 2026-12-21): removing passwords from System administration.
    "accounts.insights_views:password_remove": "Remove a person's password, or every "
    "password that can go (Sign-in insights)",
    "accounts.password_purge:remove": "Remove a person's password, or every password that "
    "can go (Sign-in insights)",
    "core.backup_schedule:save": "Keep fewer backups than the defaults (old ones are deleted)",
    # The security level and initial setup mode.
    "core.security_level:change": "Propose lowering the security level",
    # Board permissions (D170): proposing a change (agreeing is delayed.agree).
    "core.board_matrix:propose": "Propose a change of the board permissions",
    "core.rule_guard:propose": "Propose loosening a control threshold",
    "community.transfer_views:lot_transfer_review": (
        "Transfer to new owner: Confirm when a seller's forwarding address is kept"
    ),
    "community.transfer_flow:_keep_forwarding": (
        "Transfer to new owner: keep a seller's forwarding address (asked at Confirm)"
    ),
    "core.setup_mode:reenter": "Enter initial setup mode again (test server only)",
    # Approval rules (D181): a row's fresh check, its window, and the
    # fallbacks that stand in for a second person.
    "core.approval_rules:require_fresh": "Any step whose approval rule asks for a fresh check "
    "(propose a looser approval rule, a longer confirm window, start the books from history, "
    "and the rows marked so on Approval rules)",
    "core.approval_rules:is_fresh": "Agree to a notice whose approval rule asks for a fresh check",
    "core.approval_rules:_setup_alone": "Complete a step alone in initial setup mode (its "
    "approval rule's fallback; the check stands in for the second person)",
    "core.delayed:_fresh": "Agree to lowering the security level, a longer confirm window, "
    "keeping fewer backups, a change of the board permissions, a looser approval rule, or "
    "saving an address from the Inbox (as each approval rule asks)",
    "core.sole_board:may_act_alone": "Complete a board step alone as the sole board member (D177)",
    "core.approval_rules:starter_alone": "Complete a step alone because its approval rule is set "
    "to one board member (the one who started it; 0.87.0 security review B4)",
    "core.approval_rules:_fresh_any": "Finish a step one started after the approval rule's "
    "waiting days (the escalation fallback; 0.87.0 security review B5)",
    "core.setup_mode:may_act_alone": "Complete a two-person step alone in initial setup mode "
    "(the check stands in for the second person)",
    "core.features:needs_fresh_check": "Switch phone sign-in codes on or off",
    "core.features:needs_fresh_for_rule": "Switch on a feature whose approval rule asks for "
    "the check",
    # D-CONNECTOR (owner 2026-12-21): a board member's Claude connector client ID and the
    # consent page that lets Claude read the portal as them.
    "accounts.connector:make_client": "Make a Claude connector client ID",
    "accounts.connector:issue_code": "Allow Claude to read the portal as oneself",
    "accounts.connector_renew:renew": "Renew one's own Claude connection",
    "accounts.connector_views:connector_page": "Make a Claude connector client ID or renew a "
    "connection",
    "accounts.connector_views:oauth_authorize": "Allow Claude to read the portal as oneself",
    "comms.testphone:save": "Set a test system's test phone (sign-in codes go to it)",
    # D184 follow-up (0.86.0): who sees a household's private requests.
    "community.views:community_rule_save": "Change who sees a household's private requests "
    "(Community settings)",
    "community.setup_views:_save": "Change who sees a household's private requests "
    "(the setup guide's Owner requests step)",
    # Granting sysadmin or any role, seat or office.
    "community.services:_require_fresh": "Nominate or approve a sysadmin; record, propose or "
    "approve a board seat; record an office; grant a role",
    "community.views:_person_action": "Add a seat, office or role on a person's page",
    # D-MERGE (owner 2026-12-02): merging two records of the same person.
    "community.merges:_require_fresh": "Merge two records of the same person, propose or "
    "approve a merge, or undo one",
    # D-SUSPEND (owner 2026-12-03): suspending, confirming, lifting, and
    # proposing or approving the removal of a login.
    "accounts.suspension:_require_fresh": "Suspend a login, confirm an emergency suspension, "
    "lift a suspension, or propose or approve removing a login",
    # The association inbox (0.70.0, owner 2026-12-03): purging stored originals.
    "comms.inbox_receive:purge_originals": "Purge stored original emails older than a chosen "
    "age (or propose it at High)",
    "comms.inbox_receive:approve_purge": "Approve another board member's purge of stored "
    "original emails (High)",
    # D-INBOX-ADDRESS (owner 2026-12-04): saving an emailed address for a
    # person, one board member or the manager alone.
    "comms.inbox_views:inbox_link": "Save an emailed address for a person, while "
    "its approval rule asks for the check (Link to a person)",
    # D-CONFIG (owner 2026-12-03): the configuration file can carry service keys.
    "community.config_transfer:export": "Export the community's configuration",
    "community.config_transfer:import_file": "Import a configuration into a new, empty portal",
    "community.config_views:_export_page": "Export the community's configuration (its page)",
    "community.config_views:_import_page": "Import a configuration (its page)",
    # D-LIVE (owner 2026-12-04): I'm here at a live board meeting; covers that
    # member's votes in that meeting on that browser session only (6 h at most).
    # D-LIVE-SESSION (owner 2026-12-13): while the meeting is live (6 h from its
    # start at most) a session that used a passkey or app in the last 12 hours
    # stands in for the check; otherwise it asks as before.
    "governance.live_meeting:require_fresh_unless_live": "A live meeting's own steps whose "
    "approval rule asks for a fresh check: asked only when the session's passkey or app use "
    "is older than 12 hours or the meeting is not live",
    # D-ONE-AGENDA (owner 2026-12-17): the open live page is enough to vote;
    # "Confirm it's you" is asked before the start only when the session's
    # sign-in won't last to the planned end plus an hour.
    "governance.live_meeting:confirm_for_meeting": "Confirm it's you before a board meeting "
    "when your sign-in won't last to its planned end plus an hour, so you can vote on this "
    "device",
    "community.views:sysadmin_nominate": "Nominate a sysadmin",
    "community.views:nomination_decide": "Approve a sysadmin nomination",
    "community.views:seat_nomination_decide": "Approve a proposed board seat",
    "core.batch_decisions:record_all": "Decisions waiting: only the sensitive types",
    "core.decisions_views:decisions_page": "Decisions waiting: only when a sensitive type is "
    "chosen",
    # Someone else's sign-in methods.
    # D54 addendum (owner 2026-12-07): the register import's "Use the file's"
    # for an email, phone or mailing address (the contact-change rule).
    "community.register_views:register_import_run": 'Import the register with "Use the '
    "file's\" chosen for someone's email, phone or mailing address",
    # 0.83.0 review R-1: filling in missing emails from the register.
    "community.register_import:_require_fresh_for_emails": "Import the register when it "
    "fills in a missing email, or a phone or mailing address for someone already on record",
    "community.services:_refuse_staff_change_without_fresh": "Add or remove someone else's "
    "email or phone (the person is told), or set the email on record of someone not yet "
    "signed up",
    "accounts.mfa_reset:_require_fresh": "Start or approve a reset of someone's sign-in methods",
    "accounts.board_views:reset_start": "Start a reset of someone's sign-in methods",
    "accounts.board_views:reset_decide": "Approve a reset of someone's sign-in methods",
    "accounts.recovery_shorten:_check_fresh": "Propose or approve a shorter recovery wait",
    "accounts.recovery_views:_recovery_shorten": "Propose a shorter recovery wait",
    "accounts.recovery_views:_recovery_shorten_decide": "Approve a shorter recovery wait",
    # D164 sign-in method changes (as built).
    "accounts.new_methods:confirm": "Confirm a passkey or app added from a phone-code session",
    "accounts.phone_views:new_method_confirmations": "Confirm a passkey or app (its page)",
    "accounts.phone_signin:fresh": "Phone and email changes on a phone-code login",
    # Finishing a change after the check (owner 2026-12-02): asks for any
    # refusal above, then posts the kept change again only after a check.
    "core.fresh_resume:after_refusal": "Any change above a service refused for want of the "
    "check: asked, then finished",
    "core.fresh_resume:checked_since": "Finish a kept change only after a check passed since",
}
DISPLAY_ONLY: dict[str, str] = {
    "core.keys_views:keys_connections": "Keys and connections overview (last four, the link)",
    "core.keys_views:keys_change": "A key change's page (last four, the link)",
    "core.browser_ops_views:host_task_detail": "A server task's page (the link)",
    "core.security_views:security_level_page": "Security level page (the link)",
    "core.security_views:setup_mode_page": "Setup mode page (the link)",
    "core.board_matrix_views:board_permissions_page": "Board permissions page (the link)",
    "core.approval_rules_views:approval_rules_page": "Approval rules page (the link)",
    "core.setup_mode:banner": "The setup-mode banner",
    "core.sole_board:banner": "The sole board member banner",
}
