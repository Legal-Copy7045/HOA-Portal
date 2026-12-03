"""The getting-started checklist for new owners, contacts and tenants (D73).

Every step is worked out from what is really recorded (sign-in methods,
the contact profile, the notices choice, automatic payments, the person's
own actions in the audit log), never from ticks. The only marks the person
sets are ones that are themselves the step: "I've read them" for the
governing documents, "These are right" for contact details already on file,
opening the board's page or Ask the board from here, and hiding an optional
step (or the whole list). Marks are append-only ``HelpMark`` rows of the
signed-in login only; nothing here reads or writes another person's.

Which steps a person gets follows their role: owners on the deed get the
notices choice and (when switched on) automatic payments and text alerts;
account contacts get the statement email; tenants only what applies to
them. The list shows on the dashboard for ``help.welcome_days`` after the
login was created, until every step is done or the person hides it. My
items gets one entry for the steps nothing else there already asks for
(the backup sign-in method and the notices choice are My items' own).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from community.terms import term_text
from core import policy

ALL = "all"  # the HelpMark key that hides the whole checklist
DISMISSIBLE = frozenset({"texts", "autopay"})
# Pages opened from the checklist that count as the step done.
OPENABLE = {"board": "board_and_committees"}


@dataclass
class Step:
    key: str
    title: str
    detail: str
    url: str
    done: bool
    link_label: str = "Open"
    # A button on the Getting started page that is the step itself.
    action: str = ""
    action_label: str = ""
    dismissible: bool = False
    # My items already asks for this step (D58 backup method, D44 notices).
    in_my_items: bool = False
    optional: bool = False
    # Done because the person turned the reminder off (0.60.0), not because
    # it was done: shown as skipped.
    skipped: bool = False


# --- Marks ---------------------------------------------------------------------------------


def _marks(user) -> set[tuple[str, str]]:
    from community.models import HelpMark
    from core import request_cache

    if not getattr(user, "is_authenticated", False):
        return set()
    # This login's marks, read once per page (core.request_cache).
    return set(
        request_cache.remember(
            f"checklist.marks.{user.pk}",
            lambda: frozenset(HelpMark.objects.filter(user=user).values_list("kind", "key")),
        )
    )


def mark(user, kind: str, key: str = "") -> bool:
    """Record one mark for this login (once). True if it was new."""
    from community.models import HelpMark

    if kind not in HelpMark.Kind.values:
        raise ValueError("Unknown mark.")
    if not getattr(user, "is_authenticated", False):
        return False
    if HelpMark.objects.filter(user=user, kind=kind, key=key).exists():
        return False
    try:
        with transaction.atomic():
            HelpMark.objects.create(user=user, kind=kind, key=key)
    except IntegrityError:  # the same mark from two tabs at once
        return False
    return True


def welcome_seen(user) -> bool:
    from community.models import HelpMark

    return HelpMark.objects.filter(user=user, kind=HelpMark.Kind.WELCOME).exists()


# --- The window ------------------------------------------------------------------------------


def window_days() -> int:
    from community.rules import rule

    value = rule("help.welcome_days")
    return 0 if value is None else int(value)


def in_window(user, today: datetime.date | None = None) -> bool:
    days = window_days()
    if days <= 0 or not getattr(user, "date_joined", None):
        return False
    today = today or timezone.localdate()
    return today - timezone.localdate(user.date_joined) <= datetime.timedelta(days=days)


# --- The steps -------------------------------------------------------------------------------


def _audited(user, actions, has_key: str = "") -> bool:
    from audit.models import AuditEvent

    rows = AuditEvent.objects.filter(actor=user, action__in=actions)
    if has_key:
        rows = rows.filter(metadata__has_key=has_key)
    return rows.exists()


def _strong_methods(user) -> int:
    from allauth.mfa.models import Authenticator

    types = list(Authenticator.objects.filter(user=user).values_list("type", flat=True))
    passkeys = sum(1 for t in types if t == Authenticator.Type.WEBAUTHN)
    return passkeys + (1 if Authenticator.Type.TOTP in types else 0)


def _signin_step(user) -> Step:
    """The backup sign-in method step: done with two passkeys or a passkey and
    an app, or skipped once a homeowner-side login turned the reminder off
    (0.60.0; accounts.reminders, ignored for board members and staff)."""
    from accounts import reminders

    strong = _strong_methods(user)
    skipped = strong == 1 and reminders.dismissed(user, reminders.BACKUP_SIGNIN)
    return Step(
        "signin",
        "Add a backup sign-in method",
        "A second passkey (on another phone or computer) or an authenticator app, so "
        "losing one device never locks you out.",
        reverse("mfa_index"),
        strong >= 2 or skipped,
        "Sign-in and security",
        in_my_items=strong == 1,
        skipped=skipped,
    )


def _profile(roles):
    from community.models import ContactProfile
    from core.scoping import system_access

    if not roles.person_id:
        return None
    with system_access("own checklist profile"):
        return ContactProfile.objects.filter(person_id=roles.person_id).first()


def steps(user, request=None) -> list[Step]:
    """This person's steps, in order, each with whether it is done."""
    from community.models import HelpMark
    from core import features

    roles = policy.roles_for(user)
    g = roles.groups
    if not g & policy.RESIDENTS:
        if policy.SYSADMIN in g:
            return _sysadmin_steps(user, _marks(user), request)
        return []
    marks = _marks(user)
    profile = _profile(roles)
    K = HelpMark.Kind
    out: list[Step] = []

    out.append(_signin_step(user))
    out.append(
        Step(
            "contact",
            "Check your contact details",
            "Your email, phone and the mailing address, so the board can reach you.",
            reverse("my_profile") + "#reach",
            (K.CONFIRMED, "contact") in marks
            or _audited(user, ("contact.method_added", "contact.method_changed"))
            or _audited(user, ("profile.updated",), has_key="mailing"),
            "Contact details",
            action="confirm_contact",
            action_label="These are right",
        )
    )
    if roles.owned_lot_ids:
        from community.rules import rule
        from community.services import notice_choice_due

        if rule("notices.electronic_consent_required") is not False:
            due = notice_choice_due(user)
            out.append(
                Step(
                    "notices",
                    "Choose how to get official notices",
                    "By email or by mail: meeting, budget and other notices the association "
                    "must send you.",
                    reverse("notice_choice") if due else reverse("my_profile") + "#notices",
                    bool(profile and profile.consent_changed_at),
                    "Choose",
                    in_my_items=due,
                )
            )
    if policy.can(user, "lot.view_own") and roles.account_lot_ids:
        # Owner, 2026-11-30: check the home's page (its address, co-owners and
        # contacts) and know how to add an authorized contact.
        out.append(
            Step(
                "home",
                "Check your home's details",
                "Your home's address and the people on its account: co-owners and contacts. "
                "An owner can add someone they trust as an authorized contact on My home.",
                reverse("my_lot"),
                (K.CONFIRMED, "home") in marks,
                "My home",
                action="confirm_home",
                action_label="These are right",
            )
        )
    autopay = _autopay_step(user, roles, marks, request)
    if autopay:
        out.append(autopay)
    if g & policy.ACCOUNT_VIEWERS:
        on = profile is None or profile.statement_emails
        out.append(
            Step(
                "statements",
                "Choose how the portal emails you",
                term_text(
                    "Updates one by one as they happen, or one weekly summary; and the "
                    "monthly statement email when the month's {term} is posted (it is "
                )
                + ("on)." if on else "off)."),
                reverse("my_profile") + "#choices",
                (K.CONFIRMED, "statements") in marks
                or not on
                or _audited(user, ("profile.updated",), has_key="in_directory"),
                "Email updates",
                action="confirm_statements",
                action_label="Keep these",
            )
        )
    else:
        # Tenants and others without an account (owner, 2026-11-30): the same
        # choice of updates one by one or a weekly summary, without statements.
        out.append(
            Step(
                "notifications",
                "Choose how the portal emails you",
                "Updates one by one as they happen, or one weekly summary.",
                reverse("my_profile") + "#choices",
                (K.CONFIRMED, "notifications") in marks
                or _audited(user, ("profile.updated",), has_key="in_directory"),
                "Email updates",
                action="confirm_notifications",
                action_label="Keep these",
            )
        )
    if policy.can(user, "sms.opt_in") and features.enabled("sms", request):
        out.append(
            Step(
                "texts",
                "Text alerts for urgent news (optional)",
                "A text when something urgent happens, such as a water shut-off. Only if "
                "you sign up.",
                reverse("my_profile") + "#phone",
                bool(profile and profile.sms_opt_in) or (K.DISMISSED, "texts") in marks,
                "Sign up on My profile",
                dismissible=True,
                optional=True,
            )
        )
    if policy.can(user, "document.view_owner"):
        out.append(
            Step(
                "documents",
                "Read the governing documents",
                "The Declaration, bylaws and rules: what the association may do, and what "
                "every home must do.",
                reverse("documents"),
                (K.DOCS_READ, "governing") in marks,
                "Documents",
                action="docs_read",
                action_label="I've read them",
            )
        )
    if policy.can(user, "board_committees.view"):
        out.append(
            Step(
                "board",
                "See who is on the board",
                "The volunteers who run the association, and their offices.",
                reverse("board_and_committees"),
                (K.OPENED, "board") in marks,
                "Board and committees",
                action="open_board",
                action_label="See the board",
            )
        )
    out.append(
        Step(
            "ask",
            "Know how to ask the board",
            (
                "Questions, billing queries and problems go to the board as a request, with "
                "replies on the portal and by email."
                if g & policy.ACCOUNT_VIEWERS or policy.BOARD in g
                # A tenant has no bill to query (b068, WD-HOME-013).
                else "Questions and problems go to the board as a request, with replies on "
                "the portal and by email."
            ),
            reverse("ask_board"),
            (K.OPENED, "ask") in marks or _has_asked(user),
            "Ask the board",
        )
    )
    if policy.BOARD in g:
        out.extend(_board_steps(user, marks))
        letter = _welcome_letter_step(user, marks)
        if letter:
            out.append(letter)
    out.append(
        Step(
            "tour",
            "Where things are",
            _places(user),
            reverse("help") + "#whats-where",
            (K.OPENED, "tour") in marks,
            "Help",
            action="seen_tour",
            action_label="Got it",
        )
    )
    return out


NUMBER_WORDS = {1: "One place", 2: "Two places", 3: "Three places", 4: "Four places"}


def _places(user) -> str:
    """The tour step's line, naming only the pages this person has (b068,
    WP-HOME-022: a tenant has no My account and answers surveys)."""
    places = []
    if policy.can(user, "ledger.view_own"):
        places.append("My account")
    places.append("requests to the board")
    if policy.can(user, "vote.cast") or policy.can(user, "vote.view"):
        places.append("votes and surveys")
    elif policy.can(user, "survey.respond"):
        places.append("surveys")
    if policy.can(user, "document.view_owner"):
        places.append("documents")
    listed = places[0] if len(places) == 1 else ", ".join(places[:-1]) + " and " + places[-1]
    return f"{NUMBER_WORDS[len(places)]} you will use most: {listed}."


def _board_steps(user, marks) -> list[Step]:
    """A board member's extra steps (owner, 2026-11-30): what the seat lets
    them do, My items, and Decisions waiting for you. Each is done once they
    open it from the flow or say they have seen it."""
    from community.models import HelpMark

    K = HelpMark.Kind
    role_url = reverse("who_can_do_what")  # one page for every role since 0.56.0
    return [
        Step(
            "board_role",
            "Your role on the board",
            "What a board member can do here, and what always needs a second board member.",
            role_url,
            (K.OPENED, "board_role") in marks,
            "Who can do what",
            action="seen_board_role",
            action_label="Got it",
        ),
        Step(
            "board_items",
            "My items",
            "Everything waiting on you, at home and on the board, in one list.",
            reverse("my_items"),
            (K.OPENED, "board_items") in marks,
            "My items",
            action="seen_board_items",
            action_label="Got it",
        ),
        Step(
            "board_decisions",
            "Decisions waiting for you",
            "Approvals and votes of the board in one place, many with one passkey check.",
            reverse("decisions"),
            (K.OPENED, "board_decisions") in marks,
            "Decisions waiting for you",
            action="seen_board_decisions",
            action_label="Got it",
        ),
    ]


def _welcome_letter_step(user, marks) -> Step | None:
    """For whoever edits Letters and certificates (owner 2026-12-01): review
    the welcome letter before invitations go out, since it is the body of
    every printed invitation and the opening of the emailed one. Done once
    the board has saved its own wording or this person said it is reviewed."""
    from community.models import HelpMark, WelcomeLetterVersion
    from core.scoping import system_access

    if not policy.can(user, "letters.manage"):
        return None
    with system_access("welcome letter saved"):
        saved = WelcomeLetterVersion.objects.exists()
    return Step(
        "welcome_letter",
        "Review the welcome letter",
        "Every invitation, printed or emailed, opens with the board's welcome letter. Read it "
        "and adjust the wording before invitations are sent.",
        reverse("letters_settings") + "#welcome-letter",
        saved or (HelpMark.Kind.OPENED, "welcome_letter") in marks,
        "Welcome letter",
        action="seen_welcome_letter",
        action_label="Reviewed",
    )


def _holds_role_for(user, perm, request=None) -> bool:
    """Whether ``user``'s roles carry ``perm``, read from the permission map
    without asking ``policy.can`` for it: these steps are only links (each
    page checks its own permission), so the dashboard, Help and Welcome
    never check an operations permission themselves (D97: they stay
    ordinary pages, also for the switched sysadmin persona, whose links to
    operations pages are left out)."""
    from core import demo_mode

    if policy.refused_while_switched(perm) and demo_mode.switched(request):
        return False
    return bool(policy.PERMISSIONS[perm] & policy.roles_for(user).groups)


def _sysadmin_steps(user, marks, request=None) -> list[Step]:
    """The sysadmin's setup checklist (owner, 2026-11-30), instead of the
    residents' steps: a backup sign-in method (derived), then the pages that
    keep the portal running, each done once opened from here or said seen."""
    from community.models import HelpMark

    K = HelpMark.Kind
    out = [_signin_step(user)]
    for key, title, detail, name, perm in (
        (
            "sys_status",
            "Check System status",
            "The health checks, backups and email delivery at a glance.",
            "system_status",
            "system.view_status",
        ),
        (
            "sys_keys",
            "Keys and connections",
            "Where the email, payment and other service keys are entered, tested and replaced.",
            "keys_connections",
            "system.manage_keys",
        ),
        (
            "sys_tasks",
            "Server tasks",
            "Backups, restore drills, updates and other server work.",
            "server_tasks",
            "system.view_tasks",
        ),
    ):
        if _holds_role_for(user, perm, request):
            out.append(
                Step(
                    key,
                    title,
                    detail,
                    reverse(name),
                    (K.OPENED, key) in marks,
                    title,
                    action=f"seen_{key}",
                    action_label="Got it",
                )
            )
    return out


# Steps whose button only says "seen" (an OPENED mark of this login).
SEEN = frozenset(
    {
        "tour",
        "board_role",
        "board_items",
        "board_decisions",
        "welcome_letter",
        "sys_status",
        "sys_keys",
        "sys_tasks",
    }
)


def _has_asked(user) -> bool:
    from operations.models import OwnerRequest

    return (
        OwnerRequest.objects.unscoped("own checklist: has asked").filter(requested_by=user).exists()
    )


def _autopay_step(user, roles, marks, request) -> Step | None:
    from community.models import HelpMark
    from payments.autopay import OFF, autopay_enabled, state
    from payments.checkout import payable_lot_ids

    if not (roles.owned_lot_ids and autopay_enabled(request)):
        return None
    lots = sorted(payable_lot_ids(user) & roles.owned_lot_ids)
    if not lots:
        return None
    from community.models import Account
    from core.scoping import system_access

    with system_access("own checklist autopay"):
        accounts = list(Account.objects.filter(lot_id__in=lots, closed_on__isnull=True))
    on = any(state(a.pk).status != OFF for a in accounts)
    return Step(
        "autopay",
        term_text("Pay {terms} automatically (optional)"),
        term_text(
            "Each month's {term} paid on its due day from a saved bank account or card, or "
            "twelve months once a year. Turn it off at any time."
        ),
        reverse("autopay", args=[lots[0]]),
        on or (HelpMark.Kind.DISMISSED, "autopay") in marks,
        "Set up",
        dismissible=True,
        optional=True,
    )


# --- What the pages show ---------------------------------------------------------------------


@dataclass
class Checklist:
    steps: list[Step]

    @property
    def done(self) -> int:
        return sum(1 for s in self.steps if s.done)

    @property
    def total(self) -> int:
        return len(self.steps)

    @property
    def complete(self) -> bool:
        return self.done == self.total

    @property
    def waiting(self) -> list[Step]:
        return [s for s in self.steps if not s.done]

    @property
    def next_two(self) -> list[Step]:
        """The dashboard shows the next two waiting steps, the rest behind See
        all steps (0.55.0 walkthrough WT-027: nine cards above Quick actions)."""
        return self.waiting[:2]

    @property
    def more_waiting(self) -> int:
        return max(len(self.waiting) - 2, 0)

    @property
    def percent(self) -> int:
        return round(100 * self.done / self.total) if self.total else 100


def enabled_for(user, request=None) -> bool:
    from core import features

    return features.enabled("owner_help", request) and policy.can(user, "help.checklist")


def for_user(user, request=None) -> Checklist | None:
    """The checklist for the Getting started page (any time), or None for
    someone it is not for."""
    if not enabled_for(user, request):
        return None
    found = steps(user, request)
    return Checklist(found) if found else None


def for_dashboard(user, request=None) -> Checklist | None:
    """The dashboard card: within the window, not hidden, not complete. Once
    per page: the dashboard and My items both ask (core.request_cache)."""
    from core import request_cache

    key = f"checklist.dashboard.{getattr(user, 'pk', None)}"
    return request_cache.remember(key, lambda: _for_dashboard(user, request))


def _for_dashboard(user, request=None) -> Checklist | None:
    if not enabled_for(user, request) or not in_window(user):
        return None
    from community.models import HelpMark

    if (HelpMark.Kind.DISMISSED, ALL) in _marks(user):
        return None
    found = for_user(user, request)
    if found is None or found.complete:
        return None
    return found


def my_items(user, request=None) -> list:
    """One My items entry while the dashboard card shows, counting only the
    steps My items does not already ask for."""
    from core.my_items import HOME, Item

    found = for_dashboard(user, request)
    if found is None:
        return []
    left = [s for s in found.waiting if not s.in_my_items and not s.optional]
    if not left:
        return []
    return [
        Item(
            "My home",
            "Finish getting started",
            f"{found.done} of {found.total} steps done. Next: {left[0].title.lower()}",
            reverse("getting_started"),
            "info",
            icon="check-circle",
            nav="",
            side=HOME,
        )
    ]


def act(user, action: str, request=None) -> str | None:
    """A button on the Getting started page. Returns the page to open next
    (or None to stay). Only this login's own marks change."""
    from community.models import HelpMark

    if not enabled_for(user, request):
        raise PermissionError
    K = HelpMark.Kind
    if action == "docs_read":
        mark(user, K.DOCS_READ, "governing")
    elif action == "confirm_contact":
        mark(user, K.CONFIRMED, "contact")
    elif action == "confirm_statements":
        mark(user, K.CONFIRMED, "statements")
    elif action == "confirm_notifications":
        mark(user, K.CONFIRMED, "notifications")
    elif action == "confirm_home":
        mark(user, K.CONFIRMED, "home")
    elif action.startswith("seen_") and action[len("seen_") :] in SEEN:
        mark(user, K.OPENED, action[len("seen_") :])
    elif action == "open_board":
        mark(user, K.OPENED, "board")
        return reverse(OPENABLE["board"])
    elif action.startswith("dismiss_") and action[len("dismiss_") :] in DISMISSIBLE:
        mark(user, K.DISMISSED, action[len("dismiss_") :])
    elif action == "hide_all":
        mark(user, K.DISMISSED, ALL)
        return reverse("home")
    else:
        raise ValueError("Unknown step.")
    return None


# --- The guided flow (owner, 2026-11-30) -----------------------------------------------------
#
# One step per screen over the same steps: "Step 2 of 6", Back / Skip for now
# / Continue, started once after the first sign-in and resumable from Help and
# the dashboard card. Nothing is stored for the flow itself: what is done is
# the steps' own derived state, a skipped step simply stays waiting (and on
# the card). Opening a step's page from the flow remembers where to come back
# to in the session (a path built here, never typed in); a page that saves
# returns there (``flow_return``).

FLOW_SESSION = "getting_started_return"


def flow_prefix() -> str:
    return reverse("getting_started_flow")


def safe_flow_url(url: str | None, request) -> str | None:
    """``url`` when it is a local address of the flow itself, else None:
    a ``?next=`` never sends anyone off the site or anywhere else."""
    from django.utils.http import url_has_allowed_host_and_scheme

    if not url or not isinstance(url, str) or "\\" in url:
        return None
    if not url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    if not url.startswith(flow_prefix()) or url.startswith("//"):
        return None
    return url


def remember_return(request, url: str) -> None:
    session = getattr(request, "session", None)
    if session is not None:
        session[FLOW_SESSION] = url


def forget_return(request) -> None:
    session = getattr(request, "session", None)
    if session is not None:
        session.pop(FLOW_SESSION, None)


def flow_return(request) -> str | None:
    """Where a saved page goes back to in the flow: a valid ``next`` in the
    form or address, else the step remembered when the page was opened from
    the flow. Used once (the reminder is cleared)."""
    if request is None:
        return None
    nxt = request.POST.get("next") if request.method == "POST" else None
    nxt = safe_flow_url(nxt or request.GET.get("next"), request)
    session = getattr(request, "session", None)
    remembered = safe_flow_url(session.get(FLOW_SESSION) if session is not None else None, request)
    target = nxt or remembered
    if target:
        forget_return(request)
    return target


def with_next(url: str, next_url: str) -> str:
    """``url`` with ``?next=`` added before any #fragment."""
    from django.utils.http import urlencode

    base, sep, fragment = url.partition("#")
    joiner = "&" if "?" in base else "?"
    return f"{base}{joiner}{urlencode({'next': next_url})}{sep}{fragment}"


def step_url(key: str) -> str:
    return reverse("getting_started_step", args=[key])


def position(found: Checklist, key: str) -> int | None:
    for n, s in enumerate(found.steps):
        if s.key == key:
            return n
    return None


def next_waiting(found: Checklist, after: int) -> Step | None:
    """The next step not yet done after index ``after`` (done ones are passed)."""
    return next((s for s in found.steps[after + 1 :] if not s.done), None)


def previous(found: Checklist, before: int) -> Step | None:
    return found.steps[before - 1] if before > 0 else None


def first_waiting(found: Checklist) -> Step | None:
    return next((s for s in found.steps if not s.done), None)
