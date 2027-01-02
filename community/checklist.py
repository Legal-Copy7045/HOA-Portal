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
from functools import cached_property

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from community.terms import term_text
from core import policy

ALL = "all"  # the HelpMark key that hides the whole checklist
# "Not now" on the dashboard's Finish setting up item (owner 2026-12-21, "as frictionless as
# possible"): a mark keyed by the day hides it for SNOOZE_DAYS, then it comes back.
SNOOZE = "snooze:"
SNOOZE_DAYS = 30
# Owner 2026-12-21 ("delay some of the messages to a later sign-in"): no Finish setting up
# item right after the owner setup wizard was finished: it waits HOLD_HOURS, so it shows on
# a later visit.


HOLD_HOURS = 8


def first_visit(user, now=None) -> bool:
    """Owner 2026-12-21 ("delay some of the messages to a later sign-in"): Finish setting up
    waits while the owner setup steps were finished less than HOLD_HOURS ago, so the visit
    that ran them ends without one more ask. Timed, not by sign-in (stand-in SIR-1101): an
    owner stays signed in for 90 days, so a later visit rarely starts with a sign-in."""
    from community import owner_setup

    if not getattr(user, "is_authenticated", False):
        return False
    finished = owner_setup.finished_at(user)
    if finished is None:
        return False
    now = now or timezone.now()
    return now - finished < datetime.timedelta(hours=HOLD_HOURS)


DISMISSIBLE = frozenset({"texts", "autopay"})
# "Review your text message settings" (owner 2027-01-02): this login's texts mark hides it for
# good, whether they dismissed it, said No thanks on the Getting started step or reviewed them.
TEXTS = "texts"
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
    # Owner 2026-12-21: homeowners are never nagged about sign-in, so for them it is an
    # optional step here (no to-do of its own); board and staff keep the My items reminder.
    owner_side = reminders.may_dismiss(user)
    if strong == 0:
        title, detail = (
            "Add a passkey or authenticator app",
            "Safer and quicker than a code by text: your fingerprint, face or screen lock.",
        )
    else:
        title, detail = (
            "Add a backup sign-in method",
            "A second passkey (on another phone or computer) or an authenticator app, so "
            "losing one device never locks you out.",
        )
    return Step(
        "signin",
        title,
        detail,
        reverse("mfa_index"),
        strong >= 2 or skipped,
        "Sign-in and security",
        in_my_items=strong == 1 and not owner_side,
        optional=owner_side,
        skipped=skipped,
    )


def _profile(roles):
    from community.services import own_profile

    return own_profile(roles.person_id) if roles.person_id else None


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
            reverse("my_profile") + "#contact",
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
                    "Choose how to get notices, statements and letters",
                    "By email or by mail, one choice for everything: meeting, budget and other "
                    "notices the association must send you, your statements and letters.",
                    reverse("notice_choice") if due else reverse("my_profile") + "#notices",
                    # Asked again after becoming an owner (D183, release review B7):
                    # open again even while an earlier mail answer stays in force.
                    bool(profile and profile.consent_changed_at and not profile.delivery_reset_at),
                    "Choose",
                    in_my_items=due,
                )
            )
    if policy.can(user, "lot.view_own") and roles.account_lot_ids:
        # Owner, 2026-11-30: check the home's page (its address, co-owners and
        # contacts) and know how to add a household member.
        out.append(
            Step(
                "home",
                "Check your home's details",
                "Your home's address and the people on its account: co-owners and contacts. "
                "An owner can add someone they trust as a household member on My home.",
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
        from community.services import EMAIL, POST, delivery_choice

        # The statement follows the one delivery choice (0.86.0): by email
        # only with the email choice (0.88.0, owner 2026-12-08). Someone who
        # chose mail has nothing to choose here; never answered still does.
        choice = delivery_choice(profile)
        on = choice == EMAIL
        out.append(
            Step(
                "statements",
                "Choose how the portal emails you",
                term_text(
                    "Updates one by one as they happen, or one weekly summary. The "
                    "monthly statement when the month's {term} is posted follows how "
                    "you get notices, statements and letters (now "
                )
                + ("by email)." if on else "by mail)."),
                reverse("my_profile") + "#choices",
                (K.CONFIRMED, "statements") in marks
                or choice == POST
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
                reverse("my_profile") + "#texts",
                bool(profile and profile.sms_opt_in and profile.sms_verified_at)
                or texts_settled(marks),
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
    if policy.can(user, "request.submit"):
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
    return out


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
        "Every invitation, printed or emailed, opens with the board's letter: one for new owners, "
        "one for owners already here. Read them and adjust the wording before invitations are "
        "sent.",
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
            "Check System administration",
            "The health checks, backups and email delivery at a glance.",
            "sysadmin_home",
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
            "Backups and updates",
            "Backups, restore drills, updates and other server work.",
            # System administration's Backups area (the old Server tasks address only redirects).
            "sysadmin_area:backups",
            "system.view_tasks",
        ),
    ):
        if _holds_role_for(user, perm, request):
            out.append(
                Step(
                    key,
                    title,
                    detail,
                    reverse(name.split(":")[0], args=name.split(":")[1:]),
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


def _autopay_offer(user, roles, request) -> tuple[list, bool] | None:
    """(this owner's payable homes, automatic payments on for one of them), or None where
    the step is not offered."""
    from payments.autopay import OFF, autopay_enabled, state
    from payments.checkout import payable_lot_ids

    if not (roles.owned_lot_ids and autopay_enabled(request)):
        return None
    lots = sorted(payable_lot_ids(user) & roles.owned_lot_ids)
    if not lots:
        return None
    from community.models import Account
    from core.scoping import system_access
    from ledger.accounts import current_account_id
    from payments.models import AutopaySetup, SetupState

    with system_access("own checklist autopay"):
        # The accounts open today, never a planned sale's next one (SIR-1505).
        accounts = list(Account.objects.filter(pk__in=[current_account_id(pk) for pk in lots]))
        # A bank account waiting for its verification counts as set up (stand-in SIR-501:
        # "Autopay: Being set up" elsewhere; asking again would start a second set-up).
        waiting = AutopaySetup.objects.filter(
            account__in=accounts, state=SetupState.WAITING
        ).exists()
    # Link a home that has an open account (stand-in SIR-503: the autopay page 404s without).
    with_account = sorted({a.lot_id for a in accounts}) or lots
    return with_account, waiting or any(state(a.pk).status != OFF for a in accounts)


def _autopay_step(user, roles, marks, request) -> Step | None:
    from community.models import HelpMark

    offer = _autopay_offer(user, roles, request)
    if offer is None:
        return None
    lots, on = offer
    return Step(
        "autopay",
        term_text("Pay {terms} automatically"),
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
    user: object = None

    @cached_property
    def name(self) -> str:
        """Read only where the list is shown: the menu's count on every page isn't."""
        return list_name(self.user) if self.user is not None else "Finish setting up"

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
    return Checklist(found, user=user) if found else None


def for_dashboard(user, request=None) -> Checklist | None:
    """The dashboard card: within the window, not hidden, not complete. Once
    per page: the dashboard and My items both ask (core.request_cache)."""
    from core import request_cache

    key = f"checklist.dashboard.{getattr(user, 'pk', None)}"
    return request_cache.remember(key, lambda: _for_dashboard(user, request))


def _for_dashboard(user, request=None) -> Checklist | None:
    if not enabled_for(user, request) or not in_window(user) or first_visit(user):
        return None
    from community.models import HelpMark

    if (HelpMark.Kind.DISMISSED, ALL) in _marks(user) or snoozed(user):
        return None
    found = for_user(user, request)
    if found is None or found.complete:
        return None
    return found


def snoozed(user, today: datetime.date | None = None) -> bool:
    """ "Not now" was pressed within the last SNOOZE_DAYS days."""
    from community.models import HelpMark

    today = today or timezone.localdate()
    for kind, key in _marks(user):
        if kind == HelpMark.Kind.DISMISSED and key.startswith(SNOOZE):
            try:
                day = datetime.date.fromisoformat(key[len(SNOOZE) :])
            except ValueError:
                continue
            if 0 <= (today - day).days < SNOOZE_DAYS:
                return True
    return False


SHORT = {  # in the order the summary names them
    "contact": "your contact details",
    "notices": "how you get notices",
    "autopay": "automatic payments",
    "signin": "a passkey",
    "home": "your home's details",
}


def autopay_on(user, request) -> bool | None:
    """Automatic payments on for one of this owner's homes (a skipped step does not count),
    or None where the step is not offered (stand-in SIR-1105: the wizard's done page)."""
    from core import policy

    offer = _autopay_offer(user, policy.roles_for(user), request)
    return None if offer is None else offer[1]


PAY_KEY = "autopay"


def payment_url(user, request=None) -> str:
    """Owner 2026-12-21 ("There needs to be an ability to pay, that's the most important
    piece"; "setup payment and not surpress it to future activities"): the Set up payments
    link while automatic payments can be set up for one of this owner's homes and are on for
    none, else "". Never held back: not by the Finish setting up wait (HOLD_HOURS), Not now,
    Don't show again, or a skipped Paying step or getting-started step."""
    offer = _autopay_offer(user, policy.roles_for(user), request)
    if offer is None:
        return ""
    lots, on = offer
    return "" if on else reverse("autopay", args=[lots[0]])


def payment_item(user, request=None):
    """My items' Set up payments entry (a dashboard to-do on every visit, no Not now or
    Don't show again), or None."""
    from core.my_items import HOME, Item

    url = payment_url(user, request)
    if not url:
        return None
    return Item(
        "My home",
        "Set up payments",
        term_text("Each month's {term} paid automatically from a saved bank account or card."),
        url,
        "warning",
        nav="",
        side=HOME,
        action_label="Set up",
        action_url=url,
    )


def setting_up(user, now=None) -> bool:
    """A new login, or someone partway through or just done with the owner setup steps, within
    HOLD_HOURS: ``first_visit`` also for those with no steps (a tenant, the manager) and
    those who leave them midway."""
    from community import owner_setup

    now = now or timezone.now()
    since = [t for t in (user.date_joined, owner_setup.last_step_at(user)) if t]
    return any(now - t < datetime.timedelta(hours=HOLD_HOURS) for t in since)


def texts_settled(marks) -> bool:
    """This login reviewed its text settings or doesn't want to be asked."""
    from community.models import HelpMark

    K = HelpMark.Kind
    return (K.DISMISSED, TEXTS) in marks or (K.CONFIRMED, TEXTS) in marks


def texts_reviewed(user) -> None:
    """They saved, confirmed or stopped texts on their own: the to-do is done, for good."""
    from community.models import HelpMark

    mark(user, HelpMark.Kind.CONFIRMED, TEXTS)


def dismiss_texts(user) -> None:
    from community.models import HelpMark

    mark(user, HelpMark.Kind.DISMISSED, TEXTS)


def texts_item(user, request=None):
    """My items' "Review your text message settings" (owner 2027-01-02: "for each person",
    "not part of the initial sign up", "they can dismiss it and it'll never come back"), or
    None. For everyone who may choose texts, while it can really be done: texts can be sent,
    the message hold lets this login's code through, and no recovery lock refuses the change
    (read last: most people are out before it). Not while they set up (``setting_up``).
    Agreeing to urgent texts in the setup steps does not count as a review: the other kinds
    are chosen on My profile only."""
    from accounts import recovery
    from comms import mailhold, sms
    from core.my_items import HOME, TEXTS_KIND, Item

    if not (policy.can(user, "sms.opt_in") and sms.available(request)):
        return None
    if texts_settled(_marks(user)) or setting_up(user) or not sms.can_send():
        return None
    if mailhold.number_code_held(user):
        return None
    if recovery.lock_floor() and recovery.locked_until(user):
        return None
    url = reverse("my_profile") + "#text-choices"
    return Item(
        "My home",
        "Review your text message settings",
        "Choose which texts you want from the portal, if any",
        url,
        "info",
        icon="message",
        side=HOME,
        kind=TEXTS_KIND,
        action_label="Review",
        action_url=url,
    )


def list_name(user) -> str:
    """What the list is called: "More to set up" for a homeowner who went through the owner
    setup steps and was told they're all set (#670), else "Finish setting up"."""
    from accounts import phone_signin
    from community import owner_setup

    # A role held now answers it without a read (My items has a read budget).
    if policy.roles_for(user).groups & policy.ELEVATED:
        return "Finish setting up"
    if owner_setup.finished_at(user) is not None and not phone_signin.elevated(user):
        return "More to set up"
    return "Finish setting up"


def _finish_left(found: Checklist) -> list[Step]:
    """The steps the Finish setting up item counts: payments have an item of their own."""
    return [s for s in found.waiting if not s.in_my_items and s.key != PAY_KEY]


def finish_shows(found: Checklist | None) -> bool:
    """The Finish setting up item shows: a step that is not optional waits (payments
    aside)."""
    return found is not None and any(not s.optional for s in _finish_left(found))


def summary(found: Checklist) -> tuple[int, str]:
    """(steps left, a short "contact details, automatic payments and a passkey" line) for
    the one Finish setting up item: the steps that set something up first, the reading
    ones after (owner 2026-12-21: one combined, dismissible item). Only steps that are not
    optional count, as in ``finish_shows`` (#431 BUG-004)."""
    left = [s for s in _finish_left(found) if not s.optional]
    keys = {s.key for s in left}
    backup = any(s.key == "signin" and s.title.startswith("Add a backup") for s in left)
    named = [
        "a backup sign-in" if key == "signin" and backup else words
        for key, words in SHORT.items()
        if key in keys
    ][:3]
    if not named:
        named = [s.title[0].lower() + s.title[1:] for s in left[:2]]
    if len(named) > 1:
        line = ", ".join(named[:-1]) + " and " + named[-1]
    else:
        line = named[0] if named else ""
    return len(left), (line[0].upper() + line[1:]) if line else ""


def my_items(user, request=None) -> list:
    """Set up payments while automatic payments can be set up and aren't (never held back
    or hidden, owner 2026-12-21), then one Finish setting up entry while the dashboard card
    shows, counting only the steps My items does not already ask for, payments aside."""
    from core.my_items import HOME, Item

    out = []
    try:
        pay = payment_item(user, request)
    except Exception:  # payments unavailable: the rest of the list still shows
        pay = None
    if pay is not None:
        out.append(pay)
    found = for_dashboard(user, request)
    if not finish_shows(found):
        return out
    _count, line = summary(found)
    return [
        *out,
        Item(
            "My home",
            # The same count as the Getting started page (#670: "6 left" beside "2 of 10").
            f"{found.name} · {found.done} of {found.total} done",
            line,
            reverse("getting_started"),
            "info",
            icon="check-circle",
            nav="",
            side=HOME,
        ),
    ]


def _may_see(key: str) -> bool:
    from community import first_month

    return key in SEEN or key in first_month.MARKS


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
    elif action.startswith("seen_") and _may_see(action[len("seen_") :]):
        mark(user, K.OPENED, action[len("seen_") :])
    elif action == "open_board":
        mark(user, K.OPENED, "board")
        return reverse(OPENABLE["board"])
    elif action.startswith("dismiss_") and action[len("dismiss_") :] in DISMISSIBLE:
        mark(user, K.DISMISSED, action[len("dismiss_") :])
    elif action == "hide_first_month":
        from community import first_month

        mark(user, K.DISMISSED, f"{first_month.HIDDEN}:{policy.roles_for(user).volunteer_since}")
        return reverse("home")
    elif action == "hide_all":
        mark(user, K.DISMISSED, ALL)
        return reverse("home")
    elif action == "snooze":
        mark(user, K.DISMISSED, SNOOZE + timezone.localdate().isoformat())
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
