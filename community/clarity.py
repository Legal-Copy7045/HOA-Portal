"""Microsoft Clarity on the site (owner 2026-12-05, Monday list item 15).

The owner: "I want to be able to add microsoft clarity to the site as well"
and "build it into the portal - it doesn't need all the sign-offs". The
trade-off was explained and approved: Clarity is third-party JavaScript that
records how pages are used and sends it to Microsoft.

* A Community setting: on/off and the Clarity project ID (not a secret: it is
  in the page's script tag). One board member or the sysadmin changes it
  (``clarity.manage``), with no second person, no fresh check and no notice
  period; every change is audited by setting name and the board is emailed,
  as for other setting changes.
* Masking: every page that loads Clarity carries ``data-clarity-mask="True"``
  on ``<body>`` in every mode. "Strict" (the default) stops there: all text and
  every input masked. "Show the portal's own wording" (0.79.0, owner
  2026-12-05: "dial down the security level for clarity, or at least give me
  options to set") adds ``data-clarity-unmask="True"`` only on allow-listed
  elements that hold fixed template wording (menus, the Board/Owner switch,
  form labels and help text the form class declares, fixed headings and
  buttons), through the ``{% clarity_unmask %}`` tag and the
  ``clarity_label`` / ``clarity_help`` filters. Never on a container that also
  holds record data, never on an input, select or textarea, never on a page
  title or breadcrumb. There is no "show everything" choice.
* Never loaded for a signed-out visitor, nor on the excluded pages below: sign-in, account and
  security pages, payments and Stripe, ballots, votes, elections, proxies and
  surveys, documents, files and uploads, the Association inbox and paper
  mail, Keys and connections, and the sysadmin and server pages.
* The one exception (D-CLARITY-SIGNUP, owner 2026-12-22: "Can we have clarity
  pick up the onboarding pages?"): the sign-up pages in ``SIGNUP_PAGES``, for a
  homeowner, each only in the state that holds no code, password, passkey, app
  key or recovery code and only at an address that carries none. The view says
  so itself with ``allow_signup`` (or, for the page that is not ours, a check
  here); a new page or state stays off until someone does.
* A page the view marks with ``keep_off`` (a box for a texted code is on it)
  never loads it, whatever its address.
* Clarity also sends the page's title, the address of the page before this one
  and a short fingerprint of what is typed, which its masking leaves out:
  ``static/js/clarity.js`` hides all three first.
* The Content-Security-Policy is widened to Clarity's hosts only on a page
  that actually loaded the script (``base.html`` sets the flag through the
  ``clarity_project`` tag; ``analytics.middleware`` adds the hosts). Off, or
  on an excluded page, the policy is exactly the site's own.
"""

from __future__ import annotations

import re

from django.db import transaction

from core import policy, request_cache

PERMISSION = "clarity.manage"
# Clarity's project ID: a short run of lowercase letters and digits (10 today).
ID_PATTERN = re.compile(r"^[a-z0-9]{8,12}$")

# Clarity's own hosts (Microsoft's CSP guidance for Clarity): the tag loader
# and the recorder script; the upload endpoint (a lettered *.clarity.ms host
# Clarity picks per project) and c.bing.com for its cookie sync.
SCRIPT_HOSTS = ("https://www.clarity.ms", "https://scripts.clarity.ms")
CONNECT_HOSTS = ("https://*.clarity.ms", "https://c.bing.com")
IMG_HOSTS = ("https://*.clarity.ms", "https://c.bing.com")
CSP_UPDATE = {
    "script-src": list(SCRIPT_HOSTS),
    "connect-src": list(CONNECT_HOSTS),
    "img-src": list(IMG_HOSTS),
}

# The request flag base.html sets when it drew the script tag.
LOADED_FLAG = "_clarity_loaded"
# ... and when this page shows the portal's own wording (the "wording" mode).
UNMASK_FLAG = "_clarity_unmask"

# D-CLARITY-SIGNUP: the only sign-up pages it may load on (URL names), and the
# marks a view puts on the request for the state it is about to draw.
SIGNUP_PAGES = frozenset({"invite_who", "invite_accept", "mfa_index"})
SIGNUP_FLAG = "_clarity_signup"
KEEP_OFF_FLAG = "_clarity_keep_off"

# Masking choices (CommunityProfile.clarity_masking).
STRICT = "strict"
WORDING = "wording"
MASKING_CHOICES = (
    (STRICT, "Strict: all text and everything typed masked"),
    (WORDING, "Show the portal's own wording: menus, labels and headings shown; records masked"),
)
UNMASK_ATTR = ' data-clarity-unmask="True"'

# Never loaded on these pages. By the view's module (whole areas) ...
EXCLUDED_MODULES = (
    "allauth.",  # sign-in, passkeys, authenticator, recovery codes
    "accounts.",  # sign-in help, recovery, invitations, phone codes, account pages
    "payments.",  # Make a payment, auto-pay, Stripe pages
    "documents.",  # the document library, e-signatures, renewals, retention
    "comms.inbox_views",  # the Association inbox
    "comms.papermail_views",  # scanned paper mail
    "comms.document_send_views",
    "community.config_views",  # the passphrase that locks an exported configuration
    "core.keys_views",  # Keys and connections
    "core.server_task_views",
    "core.browser_ops_views",
    "core.security_views",
    "core.incident_views",
    "core.testcopy_views",
    "core.background_views",
    "core.demo_mode",
    "audit.",  # Sysadmin activity
    "governance.voting_views",
    "governance.election_views",
    "governance.live_views",
    "governance.vote_document_views",
    "governance.survey_views",
    "operations.onboarding_views",  # the vendor onboarding form (anonymous)
    "ledger.bankfeeds.",
)
# ... by URL name ...
EXCLUDED_NAMES = frozenset(
    {
        "healthz",
        "system_status",
        "sysadmin_home",  # D-SYSADMIN: System status's figures moved here
        "sysadmin_area",
        "emergency_sheet",
        "emergency_sheet_lines",
        "failed_work",
        "scheduled_jobs",
        "job_time",
        "autoschedule",
        "restart_window",
        "system_update_review",
        "provider_checks",
        "ops_timeline",
        "vote_detail",
        "vote_action",
        "ballot_link",
        "export_my_data",
        "my_account",  # My account holds the Make a payment buttons
        "clarity_settings",
        "my_profile",  # the box for a texted code
    }
)
# ... and by a word in the URL name, wherever the page lives.
EXCLUDED_WORDS = (
    # 0.77.0 review R-2: pages whose address or query names people.
    "search",
    "people",
    "person",
    "directory",
    "contact",
    "resume",
    "vote",
    "voting",
    "ballot",
    "proxy",
    "proxies",
    "election",
    "survey",
    "payment",
    "autopay",
    "stripe",
    "checkout",
    "bank",
    "signin",
    "login",
    "logout",
    "mfa",
    "passkey",
    "recovery",
    "password",
    "invite",
    "invitation",
    "upload",
    "document",
    "attachment",
    "download",
    "file",
    "scan",
    "pdf",
    "csv",
    "inbox",
    "keys",
    "credential",
    "server",
    "sysadmin",
    "backup",
    "host_task",
    "signoff_link",
)


class ClarityError(ValueError):
    pass


def current() -> tuple[bool, str]:
    """(switched on, project ID), from the profile read once per page."""
    from core.site_name import community_profile

    profile = community_profile()
    return bool(profile.clarity_enabled), profile.clarity_project_id or ""


def masking() -> str:
    """The masking choice; anything unknown reads as Strict (fails closed)."""
    from core.site_name import community_profile

    value = getattr(community_profile(), "clarity_masking", STRICT)
    return value if value in (STRICT, WORDING) else STRICT


def mark_unmask(request) -> None:
    """base.html drew Clarity on this page in the wording mode: note it on the
    request and in this request's own cache (forms render without the
    request, core.request_cache). Nothing outlives the request."""
    setattr(request, UNMASK_FLAG, True)
    request_cache.pin(UNMASK_FLAG, True)


def unmask_on(request=None) -> bool:
    """True when this page loaded Clarity and shows the portal's wording
    (fails closed: anything unsure is masked)."""
    if request is not None:
        return bool(getattr(request, UNMASK_FLAG, False))
    # Read only: never stores a False that a later mark_unmask could not
    # replace, and a write in the request does not drop it (0.79.0 R-2).
    return request_cache.pinned(UNMASK_FLAG, False) is True


def active_project_id() -> str:
    """The project ID when Clarity is on and the ID is valid; "" otherwise."""
    on, project = current()
    return project if on and ID_PATTERN.match(project or "") else ""


def on_since():
    """The day Clarity was last switched on, from the audit log; None when it
    is off or that isn't known."""
    from django.utils import timezone

    from audit.models import AuditEvent

    if not active_project_id():
        return None
    event = (
        AuditEvent.objects.filter(
            action="community.clarity_changed",
            metadata__setting="clarity_enabled",
            metadata__enabled=True,
        )
        .order_by("-occurred_at")
        .first()
    )
    return timezone.localdate(event.occurred_at) if event is not None else None


def page_excluded(request) -> bool:
    """True on every page Clarity must never load on (fails closed)."""
    match = getattr(request, "resolver_match", None)
    if match is None or not match.url_name:
        return True
    # Clarity records the page address; strict masking hides text, not the
    # URL. A query string can carry a search for a name (R-2).
    if getattr(request, "META", {}).get("QUERY_STRING"):
        return True
    name = match.url_name.lower()
    if name in EXCLUDED_NAMES or any(word in name for word in EXCLUDED_WORDS):
        return True
    module = getattr(match.func, "__module__", "") or ""
    view_class = getattr(match.func, "view_class", None)
    if view_class is not None:
        module = view_class.__module__
    return module.startswith(EXCLUDED_MODULES)


def allow_signup(request) -> None:
    """The view is about to draw a sign-up page with nothing secret on it, for
    someone without an elevated role. Counts only on ``SIGNUP_PAGES``."""
    setattr(request, SIGNUP_FLAG, True)


def keep_off(request) -> None:
    """The view is about to draw a page with a box for a code."""
    setattr(request, KEEP_OFF_FLAG, True)


def _signup_page(request) -> bool:
    """True on an allowed sign-up page in an allowed state (fails closed)."""
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", None)
    if name not in SIGNUP_PAGES or match.kwargs or match.args:
        return False
    if getattr(request, "META", {}).get("QUERY_STRING"):
        return False
    if name == "mfa_index":
        return _choosing_how_to_sign_in(request)
    return getattr(request, SIGNUP_FLAG, False) is True and not request.user.is_authenticated


def _sign_in_unfinished(request) -> bool:
    """No passkey, app or phone codes yet, or the window for adding one is still
    open (a sign-up, a reset or a recovery): then only the sign-up pages count,
    not Help or the privacy policy opened half-way through."""
    from accounts import enrollment
    from accounts.auth import has_second_factor

    return enrollment.allowed(request) or not has_second_factor(request.user)


def _choosing_how_to_sign_in(request) -> bool:
    """Step 2 of a homeowner's own sign-up: links to the ways to sign in, with
    nothing typed or shown. Never the Sign-in and security page, a reset or a
    recovery, or a login that holds an elevated role."""
    from accounts import enrollment, phone_signin, setup

    if not (request.user.is_authenticated and enrollment.passwordless_setup(request)):
        return False
    state = setup.state(request)
    return (
        state is not None
        and state["step"] == 2
        and enrollment.via(request) == "invite"
        and not phone_signin.elevated(request.user)
    )


def project_for(request) -> str:
    """The project ID to load on this page, or "" (never raises: a fault
    leaves Clarity off for the page)."""
    try:
        if request is None or request.method not in ("GET", "HEAD"):
            return ""
        user = getattr(request, "user", None)
        if user is None or request.headers.get("HX-Request"):
            return ""
        if getattr(request, KEEP_OFF_FLAG, False):
            return ""
        project = active_project_id()
        if not project:
            return ""
        if user.is_authenticated and not _sign_in_unfinished(request):
            return "" if page_excluded(request) else project
        return project if _signup_page(request) else ""
    except Exception:  # Clarity must never break a page
        return ""


def clean_project_id(value: str) -> str:
    value = (value or "").strip().lower()
    if value and not ID_PATTERN.match(value):
        raise ClarityError(
            "Enter the Clarity project ID: 8 to 12 letters and numbers, as shown in Clarity "
            "under Settings, Overview (for example abcd1234ef)."
        )
    return value


def save(
    *, enabled: bool, project_id: str, actor, request=None, masking: str | None = None
) -> list[str]:
    """Save the switch and the project ID; returns the settings changed.
    One board member or the sysadmin (no second person, no fresh check, no
    notice period: owner 2026-12-05). Audited by setting name; the board is
    emailed."""
    from audit.services import record_event
    from community.models import CommunityProfile

    policy.require(actor, PERMISSION)
    project_id = clean_project_id(project_id)
    if enabled and not project_id:
        raise ClarityError("Enter the Clarity project ID before switching Clarity on.")
    if masking is not None and masking not in (STRICT, WORDING):
        raise ClarityError("Choose one of the masking options.")
    changed: list[str] = []
    with transaction.atomic():
        profile = CommunityProfile.objects.select_for_update().get(pk=CommunityProfile.get().pk)
        if project_id != (profile.clarity_project_id or ""):
            profile.clarity_project_id = project_id
            changed.append("clarity_project_id")
        if bool(enabled) != bool(profile.clarity_enabled):
            profile.clarity_enabled = bool(enabled)
            changed.append("clarity_enabled")
        if masking is not None and masking != (profile.clarity_masking or STRICT):
            profile.clarity_masking = masking
            changed.append("clarity_masking")
        if not changed:
            return []
        profile.save(update_fields=[*changed, "updated_at"])
        for setting in changed:
            record_event(
                "community.clarity_changed",
                actor=actor,
                request=request,
                target=profile,
                metadata={
                    "setting": setting,
                    **(
                        {"enabled": profile.clarity_enabled} if setting == "clarity_enabled" else {}
                    ),
                    **(
                        {"masking": profile.clarity_masking} if setting == "clarity_masking" else {}
                    ),
                },
            )
        from community.tasks import notify_board

        kinds = []
        if set(changed) - {"clarity_masking"}:
            kinds.append("clarity_changed")
        if "clarity_masking" in changed:
            kinds.append("clarity_masking_changed")
        for kind in kinds:
            transaction.on_commit(lambda kind=kind: notify_board.defer(kind=kind))
    request_cache.forget("community.profile")
    return changed
