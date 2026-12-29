"""Approval rules (owner 2026-12-08, D181): one registry of every action that
needs more than one person (or a wait), each with its own settings, read by
every enforcement site through this module.

The owner's words: "the ability to define the security level for each
feature that requires an elevation (one board member, 2 board members, wait
period, fallbacks etc)" ... "each elevated item can be managed by the
sysadmin / board".

Each :class:`Entry` names the action (``key``), its area, a plain name, what
it guards against (one sentence) and the settings that apply to it:

* ``approvers`` (and ``approvers_over``, at or above a money threshold):
  ``one`` (one board member: the one who started it may complete it),
  ``other`` (one board member who did not start it) or ``two`` (two board
  members, neither the one who started it), only where the action's records
  hold two approvals;
* ``threshold``: the money amount (cents) from which ``approvers_over``
  applies. Stored where it always was, as the cited governing rule
  (``community.rules``; the security level's preset until the board records
  one), so citations and history stay; changing it follows the rules here;
* ``wait_hours``: a notice (any board member may cancel until then) or a
  wait before the step may be taken, as the entry says;
* fallbacks when there are not enough eligible people: ``fallback_setup``
  (initial setup mode, D112), ``fallback_sole`` (the sole board member,
  D177), ``escalate_days`` (after N days, the board member who started it
  may complete it);
* ``fresh`` and ``fresh_minutes``: a fresh passkey or app check (D168), its
  window (blank: the community's confirm window).

The value in force is the newest :class:`core.models.ApprovalRuleChange` row
for (key, setting), else the entry's default at the current security level
(D111: High, Medium and Low are presets). Nothing changes on upgrade: every
default equals the behaviour before D181 at each level
(``core/tests/test_approval_rules.py``).

Changing a setting (pages Settings → Approval rules and Server → Approval
rules): a tightening is one board member's or the sysadmin's, at once; a
loosening goes the way its own row says (``approval_rules.loosen``: by
default the proposer plus a different board member, both with a fresh
check, then a 7-day notice any board member may cancel). A sysadmin who is
not on the board may propose a loosening; a board member must agree. Every
change is append-only, audited by key and setting name only, and the board
is emailed.

The one fixed rule: own matters (D65, ``core/conflicts.py``). Nobody
approves their own matter, payment or reset (the sole board member excepted,
D177, but not for their own expense claim, D-CLAIM-DUTIES). It is shown on the
page and cannot be edited.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from core import policy

HIGH, MEDIUM, LOW = "high", "medium", "low"
LEVELS = (HIGH, MEDIUM, LOW)

# Approver values, least to most strict.
ONE, OTHER, TWO = "one", "other", "two"
APPROVER_ORDER = {ONE: 0, OTHER: 1, TWO: 2}

# Setting names.
APPROVERS = "approvers"
APPROVERS_OVER = "approvers_over"
THRESHOLD = "threshold"
OWN_UP_TO = "own_up_to"  # D-OWN-BILL: the starter may approve up to this amount
WAIT = "wait_hours"
FALLBACK_SETUP = "fallback_setup"
FALLBACK_SOLE = "fallback_sole"
ESCALATE = "escalate_days"
FRESH = "fresh"
FRESH_MINUTES = "fresh_minutes"
WINDOW = "window_days"  # 0.89.0: how far back a related change counts (days)
SETTINGS = (
    APPROVERS,
    APPROVERS_OVER,
    THRESHOLD,
    OWN_UP_TO,
    WAIT,
    FALLBACK_SETUP,
    FALLBACK_SOLE,
    ESCALATE,
    FRESH,
    FRESH_MINUTES,
    WINDOW,
)
SETTING_WORDS = {
    APPROVERS: "Who approves",
    APPROVERS_OVER: "Who approves at or above the amount",
    THRESHOLD: "Amount from which more approvals are needed",
    OWN_UP_TO: "May approve a bill they entered, up to",
    WAIT: "Wait or notice",
    FALLBACK_SETUP: "Alone in initial setup mode",
    FALLBACK_SOLE: "Alone as the sole board member",
    ESCALATE: "Starter may finish it after",
    FRESH: "Fresh passkey or app check",
    FRESH_MINUTES: "Check lasts (minutes)",
    WINDOW: "Counts a change made in the last (days)",
}
MAX_WAIT_HOURS = 30 * 24
MAX_ESCALATE_DAYS = 90
FRESH_MIN, FRESH_MAX = 1, 30
MAX_WINDOW_DAYS = 90

LOOSEN_KEY = "approval_rules.loosen"
LOOSEN_KIND = "approval_rules.loosen"

# The fixed rule, shown on the page, never a setting.
OWN_MATTER = (
    "Nobody approves their own matter, payment or reset: their own home, account, claim, "
    "payout or sign-in. The only exception is a board's only member, "
    "and never for a bill of a vendor they are or have an interest in."
)


class ApprovalRuleError(Exception):
    """A refusal; the message is safe to show."""


@dataclass(frozen=True)
class Entry:
    key: str
    area: str
    name: str
    guards: str
    defaults: dict  # level -> {setting: value}
    allowed: tuple = (ONE, OTHER)  # approver values this action's records support
    threshold_rule: str = ""  # the governing rule holding the amount
    wait_words: str = "notice"  # notice | wait | none
    was_always_two: bool = False  # a code floor before D181 ("always two")
    before: dict = field(default_factory=dict)  # level -> {setting: value} before 0.87.0
    started: tuple = ()  # settings whose default is the owner's starting value
    start_levels: tuple = ("high", "medium", "low")  # the levels it applies at
    notice_from_start: bool = False  # the wait runs from the start of the matter
    decision: str = ""
    role: str = "board member"  # who the approvers are
    note: str = ""  # a sentence shown under the row
    # One person finishes it with the signed-in session alone, unless the board
    # switches the row's fresh check on (D-SIMPLER: small steps that can be undone).
    no_check: bool = False
    # The row this one was split from: what the board recorded there applies here
    # too, until it records a value of its own here.
    follows: str = ""

    @property
    def settings(self) -> tuple[str, ...]:
        return tuple(s for s in SETTINGS if s in self.defaults[HIGH])

    def default(self, setting: str, level: str):
        return self.defaults[level][setting]


def _vals(v):
    """A value for (High, Medium, Low): one value for all, or a 3-tuple."""
    if isinstance(v, tuple) and len(v) == 3:
        return dict(zip(LEVELS, v, strict=True))
    return dict.fromkeys(LEVELS, v)


def _entry(
    key,
    area,
    name,
    guards,
    *,
    approvers=None,
    over=None,
    threshold="",
    wait=None,
    setup=True,
    sole=None,
    escalate=True,
    fresh=False,
    allowed=(ONE, OTHER),
    start=None,
    high_before=False,
    window=None,
    own_up_to=False,
    **extra,
) -> Entry:
    """``start``: the owner's starting values (2026-12-08,
    docs/reviews/approval-rules-owner-choices-2026-12-08.md), the default
    at every level, or at Medium and Low only with ``high_before`` (owner
    2026-12-08: the High preset restores two people on the rows that touch
    money, keys or server secrets); what applied before is kept in
    ``before`` for the warnings."""
    per = {}
    if approvers is not None:
        per[APPROVERS] = _vals(approvers)
    if threshold:
        per[APPROVERS_OVER] = _vals(over)
        per[THRESHOLD] = dict.fromkeys(LEVELS, None)  # read from the governing rule
    if own_up_to:
        per[OWN_UP_TO] = _vals(None)  # off until the board sets it
    if wait is not None:
        per[WAIT] = _vals(wait)
    if setup is not None:  # None: no fallbacks (nobody approves; a wait only)
        per[FALLBACK_SETUP] = _vals(setup)
        per[FALLBACK_SOLE] = _vals(setup if sole is None else sole)
    if escalate:
        per[ESCALATE] = _vals(None)
    if fresh is not None:  # None: no setting (Keys and connections and server tasks
        # always ask, D93, D136)
        per[FRESH] = _vals(fresh)
        per[FRESH_MINUTES] = _vals(None)
    if window is not None:
        per[WINDOW] = _vals(window)
    before = {lvl: {s: per[s][lvl] for s in SETTINGS if s in per} for lvl in LEVELS}
    start_levels = (MEDIUM, LOW) if high_before else LEVELS
    for setting, v in (start or {}).items():
        old = per.get(setting)
        # A fresh check switched on is never dropped at High (stricter there).
        keep = setting == FRESH and v is True
        by_level = _vals(v)  # one value, or High's own where only High keeps its old one
        per[setting] = {
            lvl: (by_level[lvl] if lvl in start_levels or old is None or keep else old[lvl])
            for lvl in LEVELS
        }
        if high_before and old is None:
            # A setting the row did not have before (a notice): none at High.
            per[setting][HIGH] = 0 if setting == WAIT else (False if setting == FRESH else v)
        if setting == FRESH:
            per.setdefault(FRESH_MINUTES, _vals(None))
    defaults = {lvl: {s: per[s][lvl] for s in SETTINGS if s in per} for lvl in LEVELS}
    return Entry(
        before=before,
        started=tuple(s for s in SETTINGS if s in (start or {})),
        start_levels=start_levels,
        key=key,
        area=area,
        name=name,
        guards=guards,
        defaults=defaults,
        allowed=allowed,
        threshold_rule=threshold,
        **extra,
    )


A_ACCOUNTS = "Accounts and sign-in"
A_PEOPLE = "People and roles"
A_KEYS = "Keys, server and data"
A_MONEY = "Money: payments and disbursements"
A_BOOKS = "Books"
A_COMMS = "Communications"
A_OPS = "Vendors and operations"
A_GOV = "Governance"
A_RULES = "Approval rules and controls"
AREAS = (A_ACCOUNTS, A_PEOPLE, A_KEYS, A_MONEY, A_BOOKS, A_COMMS, A_OPS, A_GOV, A_RULES)

HML = (HIGH, MEDIUM, LOW)
# Row notes (0.87.0 security review B2, C5).
_ONE_IS_BOARD = (
    " 'One board member' means a board member: a sysadmin who is not on the board needs "
    "one board member to approve."
)
_SOLE_IS_NOBODY_ELSE = (
    " 'Alone as the sole board member' here means: while no other board member has signed "
    "up with a second factor, not only while the board has one member."
)
_ENTRIES: tuple[Entry, ...] = (
    # --- Accounts and sign-in ---------------------------------------------------------------
    _entry(
        "accounts.mfa_reset",
        A_ACCOUNTS,
        "Reset someone's two-step sign-in (lost every factor)",
        "One insider or a social engineer taking over a login by enrolling their own device.",
        approvers=OTHER,
        fresh=True,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D5, D111",
    ),
    # 0.89.0 (owner 2026-12-09, "Put it in the rules matrix. Start with accepting
    # the risk."): the adversarial simulation's email-then-reset takeover.
    _entry(
        "accounts.mfa_reset_contact",
        A_ACCOUNTS,
        "Reset someone's two-step sign-in after you changed their email or contact details",
        "One board member taking over an owner's login by adding their own email to the "
        "owner's record and then resetting the owner's sign-in.",
        approvers=ONE,
        # Reviewer Q4 (2026-12-10): alone in initial setup mode or as the
        # sole board member (D177), recorded and told, as other rows.
        setup=True,
        escalate=False,
        fresh=None,
        window=7,
        start={APPROVERS: ONE},
        decision="D193",
        note="It applies when the board member approving the reset changed that person's "
        "email, phone or mailing address within the days set here. 'One board member' "
        "accepts the risk (the person is emailed about both steps and both are audited); "
        "'a board member who did not start it' means a different board member must approve.",
    ),
    _entry(
        "accounts.recovery_shorten",
        A_ACCOUNTS,
        "Shorten an account recovery's wait",
        "Someone who controls an owner's mailbox skipping the wait in which the real owner "
        "can cancel.",
        approvers=OTHER,
        setup=False,
        fresh=True,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D58, D104",
    ),
    _entry(
        "accounts.recovery_lock",
        A_ACCOUNTS,
        "Lock after a self-service recovery",
        "A recovered login (perhaps a hijacked one) voting, changing contacts or setting up "
        "payments before the real owner notices.",
        wait=24,
        setup=None,
        fresh=None,
        escalate=False,
        wait_words="wait",
        was_always_two=True,
        decision="D58",
        note="The hours are the least the lock lasts; the board's recovery lock rule may set "
        "more. 0 switches the lock off.",
    ),
    _entry(
        "accounts.new_method_confirm",
        A_ACCOUNTS,
        "Confirm a passkey or app added from a phone-code session (board and staff)",
        "A SIM swap turned into a strong sign-in method that unlocks board or staff powers.",
        escalate=False,
        approvers=OTHER,
        wait=24,
        setup=False,
        fresh=True,
        allowed=(OTHER,),
        wait_words="wait",
        decision="D164",
        note="The wait applies to logins with a board or staff role now or in the last 30 days. "
        "While they hold one, another board member's confirmation is needed too and ends the "
        "wait. "
        "An owner's new passkey or "
        "app works at once; every email on file is told, with a link that removes it.",
    ),
    _entry(
        "accounts.suspension_confirm",
        A_ACCOUNTS,
        "Keep an emergency suspension of a board or staff login past 24 hours",
        "One person locking a board member or staff out indefinitely.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        was_always_two=True,
        decision="D-SUSPEND",
        note="With 'one board member', the one who suspended it may confirm it themselves.",
    ),
    _entry(
        "accounts.suspension_lift",
        A_ACCOUNTS,
        "Lift a board or staff suspension",
        "The one who suspended a login quietly reversing their own emergency action.",
        approvers=(OTHER, ONE, ONE),
        fresh=True,
        escalate=False,
        decision="D-SUSPEND, BUG-004",
        note="'One who did not start it' means never the board member who suspended or "
        "confirmed it.",
    ),
    _entry(
        "accounts.login_remove",
        A_ACCOUNTS,
        "Remove a login for good",
        "One board member permanently cutting someone out.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        was_always_two=True,
        start={APPROVERS: ONE, WAIT: (168, 24, 24)},
        notice_from_start=True,
        decision="D-SUSPEND",
    ),
    # --- People and roles ------------------------------------------------------------------
    _entry(
        "community.sysadmin_grant",
        A_PEOPLE,
        "Grant the sysadmin role",
        "One board member giving someone (or themselves) server and key powers.",
        approvers=OTHER,
        fresh=True,
        was_always_two=True,
        decision="D4, D111",
    ),
    _entry(
        "community.board_seat",
        A_PEOPLE,
        "Seat a board member outside an election",
        "One board member creating a second board login or packing the board.",
        approvers=OTHER,
        fresh=True,
        was_always_two=True,
        decision="D21, D66, D111",
    ),
    _entry(
        "community.person_merge",
        A_PEOPLE,
        "Merge a person record with a sign-in or history (or undo it)",
        "Hijacking a person's identity, homes or roles by merging records.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D-MERGE",
    ),
    # D-NOLOGIN (owner 2026-12-17): "the board should be able to elect to move
    # them to email if they ask the board, but don't want an account".
    _entry(
        "community.delivery_request",
        A_PEOPLE,
        "Record an owner's request for email or mail (owner without a login)",
        "One board member moving an owner's official notices to email (or back to paper) "
        "without the owner's consent.",
        approvers=(OTHER, ONE, ONE),
        setup=True,
        fresh=True,
        escalate=False,
        high_before=True,
        start={FRESH: False},
        no_check=True,
        decision="D-NOLOGIN, D-SIMPLER",
        note="The board records when and how the owner asked; the owner is emailed a "
        "confirmation. An owner with a login chooses on My profile.",
    ),
    _entry(
        "community.account_change",
        A_PEOPLE,
        "Decide an owner or account change request (deed or contacts)",
        "A board member changing their own home's ownership or contacts.",
        escalate=False,
        approvers=OTHER,
        setup=True,  # owner 2026-12-16: a single setup member does it alone
        decision="D41, D65",
    ),
    _entry(
        "core.board_matrix",
        A_PEOPLE,
        "Change the board permissions",
        "One officer narrowing powers to lock the others out.",
        approvers=OTHER,
        wait=0,
        fresh=True,
        escalate=False,
        decision="D170",
    ),
    # --- Keys, server and data -------------------------------------------------------------
    _entry(
        "keys.bank_connection",
        A_KEYS,
        "Change a bank connection's key (SimpleFIN and others)",
        "A changed bank login silently redirecting the bank feed.",
        approvers=OTHER,
        fresh=None,
        wait=0,
        allowed=(ONE, OTHER, TWO),
        escalate=False,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D93, D148",
        note="With no other board member able to approve, it completes alone (as Stripe)."
        + _ONE_IS_BOARD
        + _SOLE_IS_NOBODY_ELSE,
    ),
    _entry(
        "keys.stripe_change",
        A_KEYS,
        "Change Stripe keys already in use",
        "Owners' payments redirected to another Stripe account.",
        approvers=OTHER,
        fresh=None,
        wait=0,
        allowed=(ONE, OTHER, TWO),
        escalate=False,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D135",
        note="The second board member confirms in person. The first keys and switching live "
        "payments on stay one sysadmin's, the board told." + _ONE_IS_BOARD + _SOLE_IS_NOBODY_ELSE,
    ),
    _entry(
        "keys.pin_move",
        A_KEYS,
        "Move the pinned payment account or bank login",
        "Moving the association's money destination to another account.",
        approvers=TWO,
        wait=72,
        fresh=None,
        escalate=False,
        allowed=(ONE, OTHER, TWO),
        wait_words="wait",
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D93, D135, D148",
        note=_ONE_IS_BOARD.strip(),
    ),
    _entry(
        "keys.service_change",
        A_KEYS,
        "Change other service keys (email, AI, seal, paper mail, texts, backups, file store)",
        "A key swap that sends the association's mail or data through someone else's account.",
        approvers=(OTHER, ONE, ONE),
        wait=(0, 24, 24),
        fresh=None,
        allowed=(ONE, OTHER, TWO),
        escalate=False,
        high_before=True,
        start={APPROVERS: ONE, WAIT: 24},
        decision="D93, D111, D171",
        note="'One board member' here means the sysadmin's change takes effect after the "
        "notice, which any board member may refuse.",
    ),
    _entry(
        "server.guarded_task",
        A_KEYS,
        "Server tasks on secrets, the recovery kit, Ubuntu Pro, removing local file copies or "
        "a new records integrity run",
        "One sysadmin making irreversible or secret-exposing server changes.",
        approvers=OTHER,
        fresh=None,
        allowed=(ONE, OTHER),
        escalate=False,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D136",
        note=_ONE_IS_BOARD.strip() + _SOLE_IS_NOBODY_ELSE,
    ),
    # D198 (0.90.0): System status -> Use preview, off the production stage only.
    _entry(
        "server.release_preview",
        A_KEYS,
        "Use a preview of the next release on a test system",
        "Unreleased code replacing the release on a test system without anyone else knowing.",
        approvers=ONE,
        fresh=True,
        setup=None,
        escalate=False,
        allowed=(ONE, OTHER),
        role="sysadmin",
        decision="D198",
        note="Never offered on the production site. Set to a second person, another sysadmin "
        "or a board member who did not ask approves it; the board is emailed either way.",
    ),
    # D-AUTOINSTALL (0.98.0, owner 2026-12-11): turning on automatic installs on a
    # test system asks for a fresh check; the board is told.
    _entry(
        "server.auto_install",
        A_KEYS,
        "Turn on automatic installs of new releases on a test system",
        "Every later release installing on a test system with nobody reading its notes first.",
        approvers=ONE,
        fresh=True,
        setup=None,
        escalate=False,
        allowed=(ONE,),
        role="sysadmin",
        decision="D-AUTOINSTALL",
        note="Never offered on the production site. Turning it off never asks. The board is "
        "emailed when a sysadmin turns it on.",
    ),
    # D-ASSISTANT (owner 2026-12-17, plan choice 3): switching the AI help
    # assistant on needs a second board member; switching it off never asks.
    _entry(
        "assistant.turn_on",
        A_KEYS,
        "Turn on the AI help assistant",
        "One board member sending residents' questions to an AI service without the board "
        "agreeing.",
        approvers=OTHER,
        fresh=False,
        escalate=False,
        decision="D-ASSISTANT",
        note="Switching it off is one board member's, at once.",
    ),
    # D-CONNECTOR (owner 2026-12-21): board members connecting Claude to the portal sends
    # what their pages show to an AI service; switching it on is a board-level choice.
    _entry(
        "connector.turn_on",
        A_KEYS,
        "Turn on the Claude connector",
        "One board member letting board accounts send owners' records to an AI service "
        "without the board agreeing.",
        approvers=OTHER,
        fresh=False,
        escalate=False,
        decision="D-CONNECTOR",
        note="Switching it off is one board member's, at once, and ends every connection.",
    ),
    _entry(
        "server.backups_fewer",
        A_KEYS,
        "Keep fewer backups than the defaults",
        "Quiet deletion of the history needed to recover from tampering.",
        approvers=OTHER,
        wait=48,
        fresh=True,
        escalate=False,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE, WAIT: 168},
        decision="D118",
    ),
    _entry(
        "records.dispose",
        A_KEYS,
        "Dispose of records past retention",
        "Destroying records someone may need as evidence.",
        approvers=(OTHER, ONE, ONE),
        wait=(0, 168, 168),
        fresh=True,
        escalate=False,
        decision="D72, D109, D111",
    ),
    _entry(
        "vendor.w9_dispose",
        A_KEYS,
        "Dispose of a vendor W-9 or document past retention",
        "Destroying tax evidence.",
        approvers=(OTHER, ONE, ONE),
        wait=(0, 168, 168),
        fresh=True,
        escalate=False,
        decision="D79, D111",
    ),
    # --- Money -----------------------------------------------------------------------------
    _entry(
        "invoice.approve",
        A_MONEY,
        "Approve a vendor invoice",
        "One person entering and paying a fake or inflated bill.",
        approvers=OTHER,
        over=TWO,
        threshold="invoice.dual_approval_cents",
        allowed=(ONE, OTHER, TWO),
        own_up_to=True,
        decision="D150, D170, D-OWN-BILL",
        note="'May approve a bill they entered, up to' includes that amount ($500 is suggested; "
        "blank is off) and never replaces a second approval where two are needed. Setup mode "
        "never lets anyone approve their own; being the only board member does. Nobody approves "
        "a bill of a vendor they are or have an interest in.",
    ),
    _entry(
        "automation.turn_on",
        A_MONEY,
        "Turn on an automation or raise its limit",
        "One person letting the portal approve, record or send things without anyone looking.",
        approvers=OTHER,
        decision="D-AUTOMATIONS",
        note="Any board member turns one off at once; lowering a limit counts at once too. "
        "A tolerance within the approved limit is set by the offices on Board permissions.",
    ),
    # D-ONE-APPROVER (owner 2026-12-24): operations.one_approver.
    _entry(
        "automation.one_approver",
        A_MONEY,
        "Let one board member finish small things, or a standard payment plan take effect",
        "One person quietly taking the second approval away.",
        approvers=OTHER,
        fresh=True,
        decision="D-ONE-APPROVER",
        note="Journal entries, charge-backs, board letters and payment plans, each with its own "
        "switch and limits on Automations. Any board member turns one off at once.",
    ),
    _entry(
        "service.topup",
        A_MONEY,
        "Approve a service's top-up rule and its limits",
        "One person letting any payment to a service through as an expense.",
        approvers=OTHER,
        decision="D-SERVICE-TOPUPS",
        note="It covers each top-up within the limits: those are booked without another approval.",
    ),
    _entry(
        "contract.approve",
        A_MONEY,
        "Approve a contract",
        "A contract that then pre-approves every invoice under it.",
        approvers=OTHER,
        over=TWO,
        threshold="invoice.dual_approval_cents",
        allowed=(ONE, OTHER, TWO),
        decision="SEC-002",
        note="Shares its amount with invoices.",
    ),
    _entry(
        "workorder.estimate",
        A_MONEY,
        "Approve a work-order estimate",
        "Authorizing work one entered oneself.",
        approvers=OTHER,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D150, D-SIMPLER",
    ),
    _entry(
        "disbursement.approve",
        A_MONEY,
        "Approve a disbursement (owner refund or surplus)",
        "Paying money out to oneself or a friend.",
        approvers=OTHER,
        over=TWO,
        threshold="disbursement.second_approval_cents",
        allowed=(ONE, OTHER, TWO),
        decision="D52, D66, D67",
    ),
    _entry(
        "reimbursement.approve",
        A_MONEY,
        "Approve an expense reimbursement",
        "Paying oneself for fake or inflated expenses.",
        approvers=OTHER,
        over=TWO,
        threshold="reimbursement.second_approval_cents",
        allowed=(OTHER, TWO),
        decision="D66, D77",
        note="The claimant, and whoever entered the claim, never approve, credit or pay it: not "
        "in setup mode, and not as the only board member. Their claim waits for another one.",
    ),
    _entry(
        "capital.approve",
        A_MONEY,
        "Approve a capital project",
        "A large commitment of reserve money by one person.",
        approvers=(OTHER, OTHER, OTHER),
        over=TWO,
        threshold="capital.second_approval_cents",
        allowed=(ONE, OTHER, TWO),
        decision="D83",
    ),
    _entry(
        "capital.change_order",
        A_MONEY,
        "Approve a capital-project change order",
        "Growing a budget one approved oneself.",
        approvers=OTHER,
        over=TWO,
        threshold="capital.second_approval_cents",
        allowed=(ONE, OTHER, TWO),
        decision="D83",
    ),
    _entry(
        "insurance.settlement",
        A_MONEY,
        "Accept an insurance settlement",
        "Accepting a low or collusive settlement alone.",
        approvers=OTHER,
        over=TWO,
        threshold="insurance.second_approval_cents",
        allowed=(ONE, OTHER, TWO),
        decision="D85",
    ),
    _entry(
        "checks.two_signatures",
        A_MONEY,
        "Two signatures on a check",
        "One signer writing large checks.",
        approvers=ONE,
        over=TWO,
        threshold="checks.two_signatures_cents",
        setup=False,
        escalate=False,
        allowed=(ONE, TWO),
        role="bank signer",
        fresh=None,  # no fresh-check setting: signers, the review and the count ask none
        decision="0.55.0",
        note="Signers come from the bank signers register; nobody signs a check that pays them.",
    ),
    _entry(
        "autopay.review",
        A_MONEY,
        "Board review of a large automatic payment",
        "A wrong or excessive automatic charge to an owner's bank.",
        approvers=ONE,
        over=ONE,
        threshold="payments.autopay_review_cents",
        setup=False,
        escalate=False,
        allowed=(ONE,),
        fresh=None,  # no fresh-check setting: signers, the review and the count ask none
        decision="D47",
        note="Charges at or above the amount are held for a board member; below it they go "
        "through on their own.",
    ),
    _entry(
        "stripe.difference_close",
        A_MONEY,
        "Close an explained Stripe difference",
        "Hiding a missing or diverted payment.",
        escalate=False,
        approvers=OTHER,
        was_always_two=True,
        decision="D-STRIPE-CLOSE",
    ),
    _entry(
        "payments.refund_request",
        A_MONEY,
        "Approve a refund of an online payment",
        "One person sending association money back to themselves or a friend.",
        approvers=OTHER,
        decision="D-REFUND-REQUEST",
        note="The refund itself is made in the Stripe Dashboard once approved; the portal's "
        "key cannot refund. Nobody acts on their own home.",
    ),
    _entry(
        "payments.autopay_resume",
        A_MONEY,
        "Resume automatic payments after the board paused them all",
        "One person restarting charges the board stopped, before the problem is fixed.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        decision="G6 (go-live plan, owner 2026-12-21)",
        note="Pausing every automatic payment is one board member's, at once, with a fresh "
        "check (it charges less, never more). Resuming them waits for a second board member.",
    ),
    _entry(
        "vendor.activate",
        A_MONEY,
        "Activate a vendor (onboarding)",
        "A fake vendor set up and paid by one person.",
        approvers=(TWO, OTHER, OTHER),
        allowed=(ONE, OTHER, TWO),
        high_before=True,
        start={APPROVERS: ONE},
        decision="D79, D111, D-SIMPLER",
        note="With 'one board member', the one who added the vendor or sent its form may "
        "approve it alone, after confirming it's them; the board is emailed. Every vendor's "
        "first bill still needs a second person, whatever is chosen here.",
    ),
    # --- Books -----------------------------------------------------------------------------
    _entry(
        "books.reopen",
        A_BOOKS,
        "Reopen a closed month",
        "Rewriting closed books.",
        approvers=OTHER,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE, WAIT: 0, FRESH: True},
        notice_from_start=True,
        decision="D70, D111",
    ),
    _entry(
        "books.close_note",
        A_BOOKS,
        "Month-end close: explain a money difference",
        "Explaining away missing money alone.",
        approvers=(OTHER, ONE, ONE),
        decision="D70, D111",
        note="A manager's note always needs a board member's agreement (the manager never "
        "decides).",
    ),
    _entry(
        "books.basis",
        A_BOOKS,
        "Change the official reporting basis",
        "Switching basis to flatter the statements.",
        escalate=False,
        approvers=OTHER,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE, WAIT: 24, FRESH: True},
        notice_from_start=True,
        decision="D138",
    ),
    _entry(
        "books.start_history",
        A_BOOKS,
        "Start the books where the historic import ends",
        "Bypassing the opening-balance lock.",
        approvers=OTHER,
        fresh=True,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE},
        decision="D123",
    ),
    _entry(
        "books.close_history",
        A_BOOKS,
        "Close every month and year of the imported history at once",
        "One board member locking the books, unchecked, for years at a time.",
        approvers=OTHER,
        allowed=(OTHER,),
        fresh=True,
        decision="D-HISTORY-CLOSE",
        note="Owner 2026-12-15: the history's books were kept and closed outside the portal; "
        "a board member asks and a different board member confirms.",
    ),
    _entry(
        "books.opening_correction",
        A_BOOKS,
        "Correct an opening balance after the lock",
        "Changing opening balances alone.",
        approvers=OTHER,
        setup=True,  # owner 2026-12-16: a single setup member does it alone
        high_before=True,
        start={APPROVERS: ONE, WAIT: 24, FRESH: True},
        notice_from_start=True,
        decision="D123",
    ),
    _entry(
        "books.adjustment",
        A_BOOKS,
        "Approve an adjusting journal entry or its reversal",
        "Posting arbitrary entries alone.",
        escalate=False,
        approvers=OTHER,
        was_always_two=True,
        decision="0.54.0",
        note="One board member may finish a small one while Automations allows it.",
    ),
    _entry(
        "ledger.chargeback",
        A_BOOKS,
        "Charge an association cost to an owner (charge-back)",
        "One board member billing an owner they dislike.",
        escalate=False,
        approvers=OTHER,
        was_always_two=True,
        decision="0.54.0",
        note="One board member may finish a small one while Automations allows it.",
    ),
    _entry(
        "ledger.interfund",
        A_BOOKS,
        "Loan between funds",
        "Draining the reserve into operating alone.",
        escalate=False,
        approvers=OTHER,
        was_always_two=True,
        high_before=True,
        start={APPROVERS: ONE, WAIT: 24, FRESH: True},
        notice_from_start=True,
        decision="0.55.0",
    ),
    _entry(
        "ledger.investment",
        A_BOOKS,
        "Buy an investment",
        "Moving reserve or operating money alone.",
        approvers=OTHER,
        over=OTHER,
        threshold="disbursement.second_approval_cents",
        was_always_two=True,
        decision="D111, 0.54.0",
        note="'Who approves' is for reserve money (any amount). Operating money below the "
        "amount: the recorder's entry stands; at or above it, the setting beside the amount.",
    ),
    _entry(
        "ledger.writeoff",
        A_BOOKS,
        "Write off bad debt",
        "Forgiving a friend's debt.",
        approvers=OTHER,
        decision="0.55.0",
    ),
    _entry(
        "ledger.charge_reversal",
        A_BOOKS,
        "Approve the manager's charge reversal or credit",
        "The manager forgiving charges.",
        approvers=OTHER,
        decision="D146",
        note="Board members reverse or credit alone; this row is the manager's proposals.",
    ),
    _entry(
        "ledger.payment_plan",
        A_BOOKS,
        "Approve a payment plan",
        "Lenient terms for oneself or a friend.",
        approvers=OTHER,
        decision="D76",
        note="A plan within the standard terms starts without this while Automations allows it.",
    ),
    _entry(
        "ledger.opening_import",
        A_BOOKS,
        "Post opening balances",
        "One person loading wrong balances onto every home's account.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        decision="G4 (go-live plan, owner 2026-12-21)",
        note="A board member checks the file in a dry run and sends it; a different board "
        "member posts it. Each home's balance becomes a charge or a credit on its account.",
    ),
    _entry(
        "ledger.capital_contribution",
        A_BOOKS,
        "Exempt a sale from the capital contribution",
        "Waiving a fee for a friend's sale.",
        approvers=OTHER,
        decision="0.55.0",
    ),
    _entry(
        "ledger.petty_cash_count",
        A_BOOKS,
        "Count the petty cash box",
        "The custodian hiding a shortfall.",
        approvers=OTHER,
        setup=True,  # owner 2026-12-16: a single setup member does it alone
        escalate=False,
        role="person",
        fresh=None,  # no fresh-check setting: signers, the review and the count ask none
        decision="0.55.0",
        note="'One who did not start it' means someone other than the custodian.",
    ),
    # --- Communications --------------------------------------------------------------------
    _entry(
        "owner_comms.approve",
        A_COMMS,
        "Send a notice to owners (meetings, budget, special assessments)",
        "A legally binding notice going out with one person's wording.",
        approvers=(TWO, OTHER, OTHER),
        allowed=(ONE, OTHER, TWO),
        high_before=True,
        start={APPROVERS: ONE},
        decision="owner 2026-12-07, D111, D-ASK",
        note="With 'one board member', the writer sends it after reading who gets it and how, "
        "and typing SEND. Announcements have their own rule below.",
    ),
    # D-SIMPLER (owner 2026-12-25): an announcement binds nobody, so its writer
    # sends it, with the number of letters and their price shown first.
    _entry(
        "owner_comms.announcement",
        A_COMMS,
        "Send an announcement by mail and email",
        "One person's wording, and the postage, going out to every owner.",
        approvers=(TWO, OTHER, OTHER),
        allowed=(ONE, OTHER, TWO),
        high_before=True,
        start={APPROVERS: ONE},
        decision="D-SIMPLER",
        follows="owner_comms.approve",
        note="What the board set for notices above applies here too, until it sets this rule. "
        "With 'one board member', the writer sends it after seeing how many letters go "
        "out and what they cost, and confirming it's them. The manager still needs a board "
        "member. Before the portal opens, the pre-launch rule below applies instead.",
    ),
    _entry(
        "owner_comms.prelaunch",
        A_COMMS,
        "Send an announcement past the pre-launch message hold",
        "One person, or a mistake, reaching every owner before the portal opens.",
        approvers=TWO,
        allowed=(ONE, OTHER, TWO),
        high_before=True,
        start={APPROVERS: ONE},
        setup=None,
        escalate=False,
        fresh=None,
        decision="D-PRELAUNCH, D-ASK",
        note="With 'one board member', the writer sends it after reading who gets it and how, "
        "and typing SEND. A fresh check is always asked (not a setting). Everything else stays "
        "held.",
    ),
    _entry(
        "mail_hold.signups_open",
        A_COMMS,
        "Open owner sign-ups while the pre-launch message hold is on",
        "One person letting account mail and home letters reach owners before the board is ready.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        decision="G1 (go-live plan, owner 2026-12-21)",
        note="Only account mail passes (sign-in codes, invitations, account notices) and the "
        "home invitation letters; statements, notices and everything else stay held. Closing "
        "sign-ups is one board member's or a sysadmin's, at once.",
    ),
    _entry(
        "inbox.purge",
        A_COMMS,
        "Purge stored original emails",
        "Destroying inbound evidence alone.",
        approvers=(OTHER, ONE, ONE),
        fresh=True,
        escalate=False,
        decision="D111, 0.70.0",
    ),
    _entry(
        "thread.anonymity_off",
        A_COMMS,
        "Turn off Anonymous mode on a thread",
        "Unmasking homeowners alone.",
        approvers=(OTHER, ONE, ONE),
        fresh=True,
        escalate=False,
        decision="D-MULTI-REPLY",
        note="The fresh check (switching it off, and agreeing at High) is new with approval "
        "rules: before, the agreement asked for none.",
    ),
    _entry(
        "inbox.address",
        A_COMMS,
        "Save an emailed address for a person",
        "Linking an attacker's address to a person.",
        approvers=OTHER,
        fresh=True,
        escalate=False,
        start={APPROVERS: ONE, FRESH: (True, False, False)},
        no_check=True,
        decision="D-INBOX-ADDRESS, D-SIMPLER",
        note="One board member or the manager saves an address at once; the person is emailed "
        "at the addresses already on file and the board is told. The fresh check here applies to "
        "saving one, and the whole row to the older waiting proposals.",
    ),
    _entry(
        "requests.household_private",
        A_COMMS,
        "Change whether board members and staff see their own household's private requests",
        "A board or staff member quietly reading a co-owner's private requests, or hiding "
        "them from themselves without the board knowing.",
        approvers=ONE,
        wait=0,
        fresh=True,
        escalate=False,
        decision="D184 follow-up (0.86.0)",
        note='The rule "Board members and staff see their own household\'s private requests" '
        "on Community settings; either direction is a change of who sees private requests.",
    ),
    # --- Vendors and operations ------------------------------------------------------------
    _entry(
        "committee.sender_name",
        A_OPS,
        "Approve a committee's sender name",
        "Self-approved impersonating sender names.",
        approvers=OTHER,
        setup=True,  # owner 2026-12-16: a single setup member does it alone
        decision="0.72.0",
    ),
    # --- Governance ------------------------------------------------------------------------
    _entry(
        "agenda.reply",
        A_GOV,
        "Close an owner's agenda topic with a reply",
        "One board member brushing off an owner.",
        approvers=OTHER,
        setup=False,
        start={APPROVERS: ONE, FRESH: (True, False, False)},
        no_check=True,
        decision="D124, D-SIMPLER",
    ),
    _entry(
        "board_letter.approve",
        A_GOV,
        "Approve the Annual Board Letter",
        "One person publishing the board's letter.",
        approvers=OTHER,
        high_before=True,
        start={APPROVERS: ONE},
        setup=True,  # owner 2026-12-16: a single setup member does it alone
        decision="D128, D-ASK",
        note="With 'one board member', the one who wrote it approves it too; the signer still "
        "signs it before it is published.",
    ),
    # D-LETTERS (owner 2026-12-21): "don't send it for signing until the
    # wording is agreed". Waiting steps: documents.board_letters.my_items.
    _entry(
        "board_letters.agree",
        A_GOV,
        "Agree the wording of a board letter",
        "One board member sending a letter in the board's name that nobody else read.",
        approvers=OTHER,
        high_before=True,
        start={APPROVERS: ONE},
        setup=True,
        decision="D-LETTERS, D-ASK",
        note="With 'one board member', the writer agrees the wording too; the signers still sign "
        "it. Otherwise the writer may agree it alone while Automations allows it.",
    ),
    _entry(
        "live.dispute",
        A_GOV,
        "Settle a disputed phone vote",
        "The disputer settling their own dispute.",
        approvers=OTHER,
        allowed=(OTHER,),
        setup=False,
        escalate=False,
        decision="D-LIVE",
        note="The member whose vote is disputed never settles it: that is their own matter "
        "(fixed). Only the fresh check is a setting here.",
    ),
    _entry(
        "live.owner_vote",
        A_GOV,
        "Send a meeting's question to an owner vote",
        "One board member putting a question to every owner without the board's approval.",
        approvers=OTHER,
        allowed=(OTHER,),
        setup=False,
        escalate=False,
        decision="D195",
        note="The board approves sending it by its vote at the meeting (a majority of the "
        "members present, with a quorum), then the owner vote opens with the governing rules' "
        "notice and voting period. Only the fresh check is a setting here. While the meeting "
        "is live (at most 6 hours from its start), a session that used a passkey or app in the "
        "last 12 hours stands in for the fresh check.",
    ),
    _entry(
        "live.minutes_publish",
        A_GOV,
        "Approve and publish a live meeting's minutes",
        "One board member publishing minutes the board has not approved.",
        approvers=OTHER,
        allowed=(OTHER,),
        setup=False,
        escalate=False,
        decision="D195",
        note="Each board member approves on their own device; the minutes are published when "
        "a majority of the serving board has approved the same text. Only the fresh check is a "
        "setting here.",
    ),
    # --- Rules and controls ----------------------------------------------------------------
    _entry(
        "security.lower",
        A_RULES,
        "Lower the security level",
        "One person switching off the other controls.",
        approvers=OTHER,
        wait=168,
        fresh=True,
        escalate=False,
        was_always_two=True,
        start={APPROVERS: ONE, WAIT: (168, 24, 24)},
        decision="D111",
    ),
    _entry(
        "security.window_longer",
        A_RULES,
        "Keep a fresh check valid longer than the level's preset",
        "Weakening the fresh-check defense.",
        approvers=OTHER,
        wait=168,
        fresh=True,
        escalate=False,
        start={APPROVERS: ONE, WAIT: (168, 24, 24)},
        decision="D168",
    ),
    _entry(
        "rules.loosen",
        A_RULES,
        "Loosen a control threshold (ARC votes, anomaly checks, recovery waits)",
        "Raising a limit to slip something past the board.",
        approvers=(OTHER, ONE, ONE),
        wait=(0, 24, 24),
        fresh=True,
        escalate=False,
        decision="D111, D168",
    ),
    _entry(
        "setup_mode.reopen",
        A_RULES,
        "Reopen initial setup mode",
        "One board member giving themselves every two-person power by reopening setup mode.",
        approvers=OTHER,
        allowed=(OTHER,),
        setup=None,
        escalate=False,
        fresh=True,
        decision="D-SETUPREOPEN",
        note="Owner 2026-12-13: one board member asks and a different board member agrees, "
        "always (fixed: no setup-mode, sole-board-member or after-N-days fallback). Only the "
        "fresh check is a setting here.",
    ),
    _entry(
        LOOSEN_KEY,
        A_RULES,
        "Loosen an approval rule (this page)",
        "One person quietly weakening any of the rules above.",
        approvers=OTHER,
        wait=168,
        fresh=True,
        escalate=False,
        start={APPROVERS: ONE, WAIT: (168, 24, 24)},
        decision="D181",
        note="A sysadmin who is not on the board may propose a loosening; a board member "
        "must agree. Tightening is one person's, at once.",
    ),
)
REGISTRY: dict[str, Entry] = {e.key: e for e in _ENTRIES}


def entry(key: str) -> Entry:
    return REGISTRY[key]


# --- Reading the values in force -------------------------------------------------------------


def _level() -> str:
    from core import security_level

    try:
        return security_level.current()
    except Exception:  # no database yet: the strictest
        return HIGH


def _rows() -> dict[tuple[str, str], object]:
    from core import request_cache

    def load():
        from core.models import ApprovalRuleChange

        out = {}
        for row in ApprovalRuleChange.objects.order_by("at", "id"):
            out[(row.key, row.setting)] = row
        return out

    try:
        return request_cache.remember("approval_rules", load)
    except Exception:  # no table yet (start-up checks): the defaults
        return {}


def forget() -> None:
    from core import request_cache

    request_cache.forget("approval_rules")


def decode(raw: str):
    return json.loads(raw) if raw not in (None, "") else None


def encode(value) -> str:
    return json.dumps(value)


def preset(key: str, setting: str, level: str | None = None):
    """The level's value (thresholds: the governing rule's preset)."""
    e = REGISTRY[key]
    level = level or _level()
    if setting == THRESHOLD:
        from core import security_level

        return security_level.preset(e.threshold_rule, level)
    return e.default(setting, level)


def _row(key: str, setting: str):
    """What the board recorded for the row, or for the one it was split from."""
    rows = _rows()
    return rows.get((key, setting)) or rows.get((REGISTRY[key].follows, setting))


def _moves_along(key: str, setting: str, level: str | None) -> bool:
    """Applying the level would change this row only because the row it was split from
    changes: its own value has to be recorded, also when it is the one in force."""
    parent = REGISTRY[key].follows
    if level is None or not parent or (key, setting) in _rows():
        return False
    return (parent, setting) in _rows() and not same(
        parent, setting, preset(parent, setting, level)
    )


def value(key: str, setting: str):
    """The value in force: the newest recorded change, else the level's
    default. A threshold is the governing rule's value (recorded or preset)."""
    e = REGISTRY[key]
    if setting not in e.settings:
        raise KeyError(f"{key} has no setting {setting}")
    if setting == THRESHOLD:
        from community.rules import rule

        found = rule(e.threshold_rule)
        return None if found in (None, "") else int(found)
    row = _row(key, setting)
    if row is not None:
        return decode(row.value)
    return e.default(setting, _level())


def recorded(key: str, setting: str) -> bool:
    if setting == THRESHOLD:
        from community.rules import rule_origin

        return rule_origin(REGISTRY[key].threshold_rule) == "recorded"
    return _row(key, setting) is not None


def threshold(key: str) -> int | None:
    return value(key, THRESHOLD)


def wants_another(*keys: str) -> bool:
    """The board has asked for another person at these steps: it chose the High level, or
    recorded a stricter rule than one person for one of them. What the portal starts by
    itself never spares anyone then (``operations.standing_start``)."""
    from core import security_level

    return _level() == security_level.HIGH or any(
        recorded(key, APPROVERS) and approvers(key) != ONE for key in keys
    )


def approvers(key: str, amount_cents: int | None = None) -> str:
    """``one``, ``other`` or ``two`` for this action (at ``amount_cents``)."""
    e = REGISTRY[key]
    if e.threshold_rule and amount_cents is not None:
        limit = threshold(key)
        if limit is not None and amount_cents >= limit:
            return value(key, APPROVERS_OVER)
    return value(key, APPROVERS)


def approvals_needed(key: str, amount_cents: int | None = None) -> int:
    """How many approvals the action's records must hold (1 or 2)."""
    return 2 if approvers(key, amount_cents) == TWO else 1


def starter_may_approve(key: str, amount_cents: int | None = None) -> bool:
    """The setting is ``one``, or the amount is within the row's own limit for the
    starter (D-OWN-BILL; never where two approve): they may complete it."""
    who = approvers(key, amount_cents)
    if who == ONE:
        return True
    if who == TWO or amount_cents is None or OWN_UP_TO not in REGISTRY[key].settings:
        return False
    limit = value(key, OWN_UP_TO)
    return limit is not None and amount_cents <= limit


def needs_second(key: str, amount_cents: int | None = None) -> bool:
    """Someone other than the starter must act (``other`` or ``two``)."""
    return not starter_may_approve(key, amount_cents)


def window_days(key: str) -> int:
    """How many days back a related change counts for the row (0: never)."""
    if WINDOW not in REGISTRY[key].settings:
        return 0
    return int(value(key, WINDOW) or 0)


def wait_hours(key: str) -> int:
    if WAIT not in REGISTRY[key].settings:
        return 0
    found = value(key, WAIT)
    return int(found or 0)


def fresh_on(key: str) -> bool:
    """The row asks for a fresh check (rows without the setting: no; their
    pages ask on their own, D93, D136)."""
    if FRESH not in REGISTRY[key].settings:
        return False
    return bool(value(key, FRESH))


def fresh_seconds(key: str, request=None) -> int | None:
    """The row's own window in seconds, or None (the community's window)."""
    if FRESH_MINUTES not in REGISTRY[key].settings:
        return None
    minutes = value(key, FRESH_MINUTES)
    return None if minutes in (None, "") else int(minutes) * 60


def is_fresh(key: str, request) -> bool:
    from core import fresh_mfa

    return fresh_mfa.is_fresh(request, seconds=fresh_seconds(key, request))


def require_fresh(key: str, request, *, error=ApprovalRuleError) -> None:
    """The row's fresh check, when it is on (``request`` None is trusted
    server code, as ``fresh_mfa.require``)."""
    from core import fresh_mfa

    if fresh_on(key):
        fresh_mfa.require(request, error=error, seconds=fresh_seconds(key, request))


# --- Fallbacks and completing a step alone ------------------------------------------------


def _board(actor) -> bool:
    if actor is None or actor is policy.SYSTEM or not getattr(actor, "pk", None):
        return False
    return policy.roles_for(actor).has(policy.BOARD)


def _setup_alone(actor, request) -> bool:
    from core import fresh_mfa, setup_mode

    if actor is None or actor is policy.SYSTEM or request is None:
        return False
    # Reopened setup mode: only the two who reopened it (owner 2026-12-13).
    return setup_mode.may_use_alone(actor) and fresh_mfa.is_fresh(request)


def _fresh_any(request) -> bool:
    from core import fresh_mfa

    return fresh_mfa.is_fresh(request)


def _sole_alone(actor, request) -> bool:
    """The sole board member (D177), when that rule is in this release."""
    try:
        from core import sole_board  # type: ignore[attr-defined]
    except ImportError:
        return False
    if actor is None or actor is policy.SYSTEM or request is None:
        return False
    return bool(sole_board.may_act_alone(actor, request))


# The rule whose waiting days are over for this request's actor, who only lacks
# the fresh check: said of one step, by the ``fallback`` that has just looked at it.
_WAITED_ATTR = "_approval_rule_waited"
# ``refusal`` without its ``actor`` (None there means the step is decided).
_NOT_SAID = object()
BASIS_RULE, BASIS_SETUP, BASIS_SOLE, BASIS_ESCALATED = "rule", "setup_mode", "sole_board", "after"
BASIS_STANDING = "standing"  # small enough, as the board approved (operations.one_approver)


def _escalated(key: str, started_at) -> bool:
    """The row's days for somebody else to decide have passed."""
    if ESCALATE not in REGISTRY[key].settings or started_at is None:
        return False
    days = value(key, ESCALATE)
    return bool(days) and timezone.now() - started_at >= datetime.timedelta(days=int(days))


def fallback(key: str, actor, request, *, started_at=None, setup=True) -> str:
    """Why ``actor`` may complete a step that needs another person alone,
    by the row's fallbacks: "setup_mode", "sole_board", "after" (escalated
    after N days) or "" (not alone). ``setup`` False: not by setup mode."""
    e = REGISTRY[key]
    if getattr(request, _WAITED_ATTR, None) is not None:
        setattr(request, _WAITED_ATTR, None)  # it was another step's (a batch, #556)
    if (
        setup
        and FALLBACK_SETUP in e.settings
        and value(key, FALLBACK_SETUP)
        and _setup_alone(actor, request)
    ):
        return BASIS_SETUP
    if FALLBACK_SOLE in e.settings and value(key, FALLBACK_SOLE) and _sole_alone(actor, request):
        return BASIS_SOLE
    if _board(actor) and request is not None and _escalated(key, started_at):
        # Like setup mode and the sole board member: a fresh second factor in
        # this request (0.87.0 security review B5).
        if _fresh_any(request):
            return BASIS_ESCALATED
        # Only the check is missing: ``refusal`` asks for it, also for the
        # callers that don't pass it when the step started (D-CHECK-ASKED).
        setattr(request, _WAITED_ATTR, key)
    return ""


def fallback_setup_only(actor, request) -> str:
    """Setup mode (D112) or the sole board member (D177), for a step with no
    approval rule of its own (none is left in the code; kept for safety)."""
    if _setup_alone(actor, request):
        return BASIS_SETUP
    if _sole_alone(actor, request):
        return BASIS_SOLE
    return ""


def notice_ends(key: str, started_at):
    """When the starter may complete a "one board member + notice" step
    alone (the notice runs from the start of the matter; any other board
    member may decline it meanwhile), or None when the row has no such
    notice."""
    e = REGISTRY[key]
    hours = wait_hours(key) if e.notice_from_start else 0
    if not hours or started_at is None:
        return None
    return started_at + datetime.timedelta(hours=hours)


def notice_waiting(key: str, started_at, amount_cents=None) -> bool:
    """The row lets the starter finish alone, but only after its notice."""
    if not starter_may_approve(key, amount_cents):
        return False
    e = REGISTRY[key]
    if not (e.notice_from_start and wait_hours(key)):
        return False
    ends = notice_ends(key, started_at)
    return ends is None or timezone.now() < ends


def _rule_fresh_missing(key: str, request) -> bool:
    """Completing alone by the row's own value always asks a fresh second factor,
    also with the row's own check off (owner 2026-12-08: every "one board member"
    row needs one; #556), and also at once when it is proposed: without it the
    step waits. A ``no_check`` row asks only while its own check is on (D-SIMPLER).
    ``request`` None is trusted server code."""
    if REGISTRY[key].no_check and not fresh_on(key):
        return False
    return request is not None and not is_fresh(key, request)


def alone(
    key: str, actor, request, *, amount_cents=None, started_at=None, within_limit=False
) -> str:
    """Whether ``actor`` may complete this step without a second person:
    the row lets the starter approve ("rule": after the row's notice when it
    runs from the start, and with a fresh check), or a fallback
    applies. Own matters (D65) are refused by the callers before this, at
    every value. ``within_limit``: the board lets one board member finish one this
    small (``operations.one_approver``), always with a fresh check."""
    if (
        starter_may_approve(key, amount_cents)
        and actor is not None
        and actor is not policy.SYSTEM
        and not notice_waiting(key, started_at, amount_cents)
        and not _rule_fresh_missing(key, request)
    ):
        return BASIS_RULE
    basis = fallback(key, actor, request, started_at=started_at)
    if not basis and within_limit and _board(actor) and request is not None:
        return BASIS_STANDING if _fresh_any(request) else ""
    return basis


def finish_alone(
    key: str, actor, request, *, words: str, error, started_at=None, within_limit=False
) -> str:
    """The starter presses Approve on their own waiting step: the basis on which
    the row lets them finish it alone, or ``error`` with ``refusal``'s words. The
    check is always asked, also where the row says "one board member" with its own
    check off (D181, as ``starter_alone``)."""
    basis = alone(key, actor, request, started_at=started_at, within_limit=within_limit)
    if not basis:
        raise error(
            refusal(key, words, request=request, started_at=started_at, within_limit=within_limit)
        )
    return basis


def starter_could_finish(
    key: str, actor, *, started_at=None, amount_cents=None, within_limit=False
) -> bool:
    """For a page: whether the one who started this step could complete it
    alone now, so it offers them the button (a fresh check, when needed, is
    asked on the click). False shows "Waiting for another board member"
    instead of a button the service would refuse (owner report 2026-12-12)."""
    if actor is None or actor is policy.SYSTEM or not getattr(actor, "pk", None):
        return False
    if starter_may_approve(key, amount_cents) and not notice_waiting(key, started_at, amount_cents):
        return True
    if within_limit and _board(actor):
        return True
    return could_fall_back(key, actor, started_at=started_at)


def decide_offered(
    key: str, user, starter_id, *, started_at=None, amount_cents=None, within_limit=False
) -> bool:
    """For a page: whether to show ``user`` the button that decides a step
    ``starter_id`` started: always for anybody else (the page has checked the
    permission and own matters), and for the starter when they could finish it
    alone. A missing check never hides the button: pressing it asks for the
    check and then finishes the step (D-CHECK-ASKED)."""
    return starter_id != getattr(user, "pk", None) or starter_could_finish(
        key, user, started_at=started_at, amount_cents=amount_cents, within_limit=within_limit
    )


def could_fall_back(key: str, actor, *, started_at=None, setup=True) -> bool:
    """For a page: whether ``fallback`` would let ``actor`` finish alone once
    any check it asks for is done, whoever started the step (also someone who
    approved it already, when it needed a second approval)."""
    from core import setup_mode

    e = REGISTRY[key]
    if not _board(actor):
        return False
    if (
        setup
        and FALLBACK_SETUP in e.settings
        and value(key, FALLBACK_SETUP)
        and setup_mode.may_use_alone(actor)
    ):
        return True
    if FALLBACK_SOLE in e.settings and value(key, FALLBACK_SOLE):
        try:
            from core import sole_board
        except ImportError:  # pragma: no cover - before D177
            sole_board = None
        if sole_board is not None and sole_board.applies(actor):
            return True
    return _escalated(key, started_at)


def starter_alone(
    key: str,
    actor,
    request,
    *,
    is_starter: bool,
    amount_cents=None,
    started_at=None,
    error=ApprovalRuleError,
    words: str = "Another board member must approve this.",
) -> str:
    """The one who started it completes it alone because its row is set to
    "one board member" (0.87.0 security review B4). Returns ``BASIS_RULE``
    (the caller records it with ``record_alone``, which audits it by name and
    emails the board) or "" when this is not such a completion. The row's
    notice must have ended and a fresh second factor is asked (the owner,
    2026-12-08: every "one board member" step needs one; ``request`` None is
    trusted server code); otherwise ``error`` with the refusal's words."""
    if not is_starter or actor is None or actor is policy.SYSTEM:
        return ""
    if not starter_may_approve(key, amount_cents):
        return ""
    if request is not None and not (REGISTRY[key].no_check and not fresh_on(key)):
        from core import fresh_mfa, fresh_resume

        seconds = fresh_seconds(key, request)
        if not fresh_mfa.is_fresh(request, seconds=seconds):
            raise error(
                fresh_resume.offer(
                    f"{words.rstrip('.')}, or confirm it's you (passkey or authenticator app) to "
                    "complete it alone.",
                    request=request,
                    seconds=seconds,
                )
            )
    basis = alone(key, actor, request, amount_cents=amount_cents, started_at=started_at)
    if basis != BASIS_RULE:
        raise error(refusal(key, words, request=request, started_at=started_at))
    return basis


def announce_notice(key: str, actor, *, what: str, url: str = "", started_at=None) -> None:
    """Tell the board a "one board member + notice" step was started: the
    starter may complete it alone when the notice ends unless another board
    member declines it first. Nothing when the row has no such notice."""
    if not starter_may_approve(key):
        return
    from core import delayed

    ends = notice_ends(key, started_at or timezone.now())
    if ends is None:
        return
    delayed.tell_board(
        f"Notice: {REGISTRY[key].name}",
        f"{_name(actor)} started this: {what}. Under the approval rule "
        f'"{REGISTRY[key].name}" they may complete it alone from {delayed.when(ends)}, unless '
        "another board member declines it first. Another board member may also decide it now.",
        url or _rules_url(),
    )


def record_alone(key: str, actor, request, action: str, obj, *, basis: str | None = None):
    """Record a step completed by one person: setup mode and the sole board
    member keep their own records (``core.setup_mode.record_alone``);
    completing it by the row's own value or after the escalation wait is
    audited here (key and basis only)."""
    from core import setup_mode

    if basis is None:
        basis = alone(key, actor, request) or BASIS_SETUP
    if basis in (BASIS_SETUP, BASIS_SOLE):
        return setup_mode.record_alone(actor, request, action, obj)
    from audit.services import record_event
    from core.models import ApprovalRuleUse

    use = ApprovalRuleUse.objects.create(
        key=key[:60],
        basis=basis[:12],
        action=action[:60],
        target_type=obj._meta.label_lower[:60],
        target_id=str(obj.pk)[:32],
        by=actor,
    )
    record_event(
        "approval_rules.completed_alone",
        actor=actor,
        request=request,
        metadata={
            "key": key,
            "basis": basis,
            "target_type": obj._meta.label_lower[:60],
            "target_id": str(obj.pk)[:32],
        },
    )
    _tell_alone(key, actor, basis)
    return use


def _rules_url() -> str:
    from django.urls import reverse

    return reverse("approval_rules")


def _tell_alone(key: str, actor, basis: str) -> None:
    """Shown to the board (owner 2026-12-08): every step completed by one
    person under an approval rule is emailed to the board, by name. The
    notice is kept in the step's own transaction, so neither is saved without the other
    (``comms.board_notice``), and goes once that commits."""
    from core import delayed

    how = {
        BASIS_RULE: "as the approval rule allows (one board member)",
        BASIS_STANDING: "within the limit on Automations",
    }.get(basis, "after the approval rule's waiting days")
    subject = f"Done by one person: {REGISTRY[key].name}"
    done = f'{_name(actor)} completed "{REGISTRY[key].name}" alone, {how}'
    link = _rules_url()
    body = f"{done}. It is recorded and audited. The rule can be tightened on Approval rules."
    if basis == BASIS_STANDING:
        from django.urls import reverse

        link = reverse("automations")
        body = (
            f"{done}. It is recorded and audited. Automations lists it, and any board "
            "member can turn this off there."
        )

    delayed.tell_board(subject, body, link)


def approved_alone(obj, action: str | None = None) -> bool:
    """Completed by one person: in setup mode or as the sole board member
    (``SoloApproval``), or as an approval rule allows (``ApprovalRuleUse``)."""
    from core import setup_mode
    from core.models import ApprovalRuleUse

    if setup_mode.approved_alone(obj, action):
        return True
    if obj is None or getattr(obj, "pk", None) is None:
        return False
    qs = ApprovalRuleUse.objects.filter(
        target_type=obj._meta.label_lower[:60], target_id=str(obj.pk)[:32]
    )
    if action:
        qs = qs.filter(action=action[:60])
    return qs.exists()


def alone_ids(model, action: str | None = None) -> set[str]:
    from core import setup_mode
    from core.models import ApprovalRuleUse

    found = set(setup_mode.alone_ids(model, action))
    qs = ApprovalRuleUse.objects.filter(target_type=model._meta.label_lower[:60])
    if action:
        qs = qs.filter(action=action[:60])
    return found | set(qs.values_list("target_id", flat=True))


def refusal(
    key: str,
    words: str,
    *,
    request=None,
    started_at=None,
    amount_cents=None,
    starter=True,
    actor=_NOT_SAID,
    within_limit=False,
) -> str:
    """``words`` (why another person is needed), plus how the row's
    own value or fallbacks help when one could apply: the notice's end, the
    fresh check, setup mode. ``amount_cents``: the one the caller decided
    with. ``starter``: False for somebody the row's own value never lets
    finish alone (they approved already). ``actor``: offer them the check when
    the row's escalation lets them finish alone after it (#547); None says the
    step is decided, so no check could help."""
    from core import delayed, fresh_resume, setup_mode, sole_board

    if actor is None:
        return words
    # Many services call this without their request: the one being served.
    request = request or sole_board.current_request()
    if starter and starter_may_approve(key, amount_cents):
        if notice_waiting(key, started_at, amount_cents):
            ends = notice_ends(key, started_at)
            # Setup mode and the sole board member don't wait for the notice:
            # they are asked for the check below (D-CHECK-ASKED).
            now = could_fall_back(key, getattr(request, "user", None), started_at=started_at)
            if ends is not None and not now:
                return (
                    f"{words.rstrip('.')} now, or you can complete it yourself from "
                    f"{delayed.when(ends)} unless another board member declines it first."
                )
        elif _rule_fresh_missing(key, request):
            return fresh_resume.offer(
                f"{words.rstrip('.')}, or confirm it's you (passkey or authenticator app) to "
                "complete it alone.",
                request=request,
                seconds=fresh_seconds(key, request),
            )
    if within_limit and _board(getattr(request, "user", None)) and not _fresh_any(request):
        return fresh_resume.offer(
            f"{words.rstrip('.')}, or confirm it's you (passkey or authenticator app) to finish "
            "it alone: it is within the limit on Automations.",
            request=request,
        )
    e = REGISTRY[key]
    waited = getattr(request, _WAITED_ATTR, None) == key
    if waited or (
        actor is not _NOT_SAID
        and request is not None
        and _board(actor)
        and _escalated(key, started_at)
        and not _fresh_any(request)
    ):
        return fresh_resume.offer(
            f"{words.rstrip('.')}, or confirm it's you (passkey or authenticator app) to "
            "complete it alone: nobody else decided it in time.",
            request=request,
        )
    if (
        FALLBACK_SOLE in e.settings
        and value(key, FALLBACK_SOLE)
        and sole_board.asked_without_check(getattr(request, "user", None))
    ):
        offered = fresh_resume.offer(sole_board.fresh_needed_words(), request=request)
        return f"{words} {offered}"
    if FALLBACK_SETUP in e.settings and value(key, FALLBACK_SETUP) and setup_mode.on():
        return setup_mode.refusal(words)
    return words


# --- Delayed actions (notice periods) ---------------------------------------------------


def propose(key: str, kind: str, *, actor, request=None, **kwargs):
    """``core.delayed.propose`` with the row's notice and agreement:
    ``approvals_needed`` 1 unless the row lets the starter act alone,
    ``delay_hours`` from the row unless the caller passes its own (the pin
    move keeps its own clock)."""
    from core import delayed

    if "delay_hours" not in kwargs:
        kwargs["delay_hours"] = wait_hours(key)
    if "approvals_needed" not in kwargs:
        kwargs["approvals_needed"] = 1 if needs_second(key) else 0
    return delayed.propose(kind, actor=actor, request=request, rule_key=key, **kwargs)


# --- Changing a setting ------------------------------------------------------------------


def _strictness(key: str, setting: str, v):
    """A number: larger is stricter."""
    if setting in (APPROVERS, APPROVERS_OVER):
        return APPROVER_ORDER.get(v, 0)
    if setting == THRESHOLD:
        v = threshold_effective(key, v)
        return float("-inf") if v is None else -int(v)
    if setting == OWN_UP_TO:
        return float("inf") if v is None else -int(v)
    if setting == WAIT:
        return int(v or 0)
    if setting in (FALLBACK_SETUP, FALLBACK_SOLE):
        return 0 if v else 1
    if setting == ESCALATE:
        return float("inf") if not v else int(v)
    if setting == FRESH:
        return 1 if v else 0
    if setting == FRESH_MINUTES:
        from core import fresh_mfa

        minutes = fresh_mfa.window_seconds() // 60 if v in (None, "") else int(v)
        return -minutes
    if setting == WINDOW:
        return int(v or 0)  # a longer window catches more changes: stricter
    raise KeyError(setting)


def threshold_effective(key: str, v):
    """A recorded blank threshold is the security level's preset (or none)."""
    if v == "":
        return preset(key, THRESHOLD)
    return None if v is None else int(v)


def same(key: str, setting: str, new) -> bool:
    if setting == THRESHOLD:
        return threshold_effective(key, new) == value(key, setting)
    return new == value(key, setting)


# Each governing rule holding an amount, and the first row that uses it.
THRESHOLD_ENTRY: dict[str, str] = {}
for _e in _ENTRIES:
    if _e.threshold_rule:
        THRESHOLD_ENTRY.setdefault(_e.threshold_rule, _e.key)


def guard_threshold(rule_key: str, raw, *, actor, request=None):
    """Community settings records an approval amount (``core.rule_guard``):
    a loosening goes the way of this page (returns the proposal); a
    tightening is recorded by the caller, noted here."""
    key = THRESHOLD_ENTRY[rule_key]
    new = clean(key, THRESHOLD, raw)
    if same(key, THRESHOLD, new):
        return None
    if loosens(key, THRESHOLD, new):
        action = propose_loosening([(key, THRESHOLD, new)], actor=actor, request=request)
        # Community settings' own trail for the governing rule (0.88.0 review:
        # the proposal named its approval row, never the rule the board member
        # changed): the same event core.rule_guard records for other rules.
        from core import security_level

        _audit(
            "rules.loosening_proposed",
            actor,
            request,
            key=rule_key,
            delayed_id=action.pk,
            level=security_level.current(),
            how="approval_rules",
        )
        return action
    from core import delayed

    with transaction.atomic():
        _record(key, THRESHOLD, new, actor=actor, how="tightened", request=request, write=False)
        for action in _pending_for(key, THRESHOLD):
            delayed.cancel(
                action,
                actor=actor,
                request=request,
                note="The amount was tightened directly.",
                _system=True,
            )
    return None


def loosens(key: str, setting: str, new) -> bool:
    return _strictness(key, setting, new) < _strictness(key, setting, value(key, setting))


def looser_than(key: str, setting: str, v, reference) -> bool:
    return _strictness(key, setting, v) < _strictness(key, setting, reference)


def clean(key: str, setting: str, raw):
    """Validate a value typed on the page (or passed by code)."""
    e = REGISTRY.get(key)
    if e is None or setting not in e.settings:
        raise ApprovalRuleError("Unknown approval rule.")
    if setting in (APPROVERS, APPROVERS_OVER):
        if raw not in e.allowed:
            raise ApprovalRuleError(f"{e.name}: choose one of the offered approvers.")
        return raw
    if setting in (FALLBACK_SETUP, FALLBACK_SOLE, FRESH):
        if isinstance(raw, bool):
            return raw
        return str(raw).lower() in ("1", "true", "on", "yes")
    if setting in (THRESHOLD, OWN_UP_TO):
        if raw in (None, ""):
            # A threshold: the security level's preset (no amount where there is none).
            return "" if setting == THRESHOLD else None
        try:
            cents = int(raw)
        except (TypeError, ValueError):
            raise ApprovalRuleError(f"{e.name}: enter an amount in whole cents.") from None
        if cents < 0:
            raise ApprovalRuleError(f"{e.name}: the amount cannot be negative.")
        return (cents or None) if setting == OWN_UP_TO else cents
    if raw in (None, ""):
        if setting in (ESCALATE, FRESH_MINUTES):
            return None
        return 0
    try:
        number = int(raw)
    except (TypeError, ValueError):
        raise ApprovalRuleError(f"{e.name}: enter a whole number.") from None
    if setting == WAIT and not 0 <= number <= MAX_WAIT_HOURS:
        raise ApprovalRuleError(f"{e.name}: a wait from 0 to {MAX_WAIT_HOURS} hours.")
    if setting == ESCALATE:
        if not 0 <= number <= MAX_ESCALATE_DAYS:
            raise ApprovalRuleError(f"{e.name}: from 1 to {MAX_ESCALATE_DAYS} days, or blank.")
        return number or None
    if setting == WINDOW and not 0 <= number <= MAX_WINDOW_DAYS:
        raise ApprovalRuleError(f"{e.name}: from 0 to {MAX_WINDOW_DAYS} days.")
    if setting == FRESH_MINUTES and not FRESH_MIN <= number <= FRESH_MAX:
        raise ApprovalRuleError(f"{e.name}: a check lasts {FRESH_MIN} to {FRESH_MAX} minutes.")
    return number


def _audit(action, actor=None, request=None, **metadata):
    from audit.services import record_event

    record_event(
        action,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        metadata=metadata,
    )


def _record(key, setting, new, *, actor, how, delayed=None, request=None, write=True):
    """Write one change (append-only); a threshold is the governing rule."""
    from core.models import ApprovalRuleChange

    previous = value(key, setting)
    if setting == THRESHOLD and write:
        from community import services as community
        from community.models import GoverningRule

        rule_key = REGISTRY[key].threshold_rule
        found = GoverningRule.objects.filter(key=rule_key).first()
        # The change was authorised as an Approval rules change (board or
        # sysadmin) when made or proposed; the amount itself is written as
        # the system when that person can't manage rules (a sysadmin, or a
        # proposer who has left the board by the time a loosening applies),
        # so applying it never fails on a permission (CodeRabbit sweep).
        # ApprovalRuleChange.by keeps who made it.
        writer = actor
        if actor is None or (
            actor is not policy.SYSTEM and not policy.can(actor, "community.manage_rules")
        ):
            writer = policy.SYSTEM
        try:
            community.set_rule(
                key=rule_key,
                value="" if new is None else str(new),
                citation=(found.citation if found else "") or "Approval rules (D181)",
                notes=found.notes if found else "",
                actor=writer,
                request=request if writer is actor else None,
                _agreed=True,
            )
        except community.CommunityError as exc:
            raise ApprovalRuleError(str(exc)) from exc
        from core import request_cache

        request_cache.forget("rules")
    row = ApprovalRuleChange.objects.create(
        key=key,
        setting=setting,
        value=encode(new),
        previous=encode(previous),
        how=how,
        by=None if actor in (None, policy.SYSTEM) else actor,
        delayed=delayed,
    )
    forget()
    _audit("approval_rules.changed", actor, request, key=key, setting=setting, how=how)
    return row


def _tell(subject: str, body: str) -> None:
    from django.urls import reverse

    from core import delayed

    delayed.tell_board(subject, body, reverse("approval_rules"))


def _shown(key: str, setting: str, v) -> str:
    return show_value(REGISTRY[key], setting, v)


def _pending_for(key: str, setting: str) -> list:
    from core import delayed

    return [
        a
        for a in delayed.open_actions(LOOSEN_KIND)
        if any(c.get("key") == key and c.get("setting") == setting for c in a.payload["changes"])
    ]


def pending() -> list:
    from core import delayed

    return delayed.open_actions(LOOSEN_KIND)


def _may_view(actor) -> bool:
    return policy.can(actor, "approval_rules.view")


# Rows whose notice or wait is never dropped together with a stricter
# approver, not even by a preset (0.87.0 security review B1).
NOTICE_ALWAYS_LOOSENS = frozenset({LOOSEN_KEY, "security.lower", "security.window_longer"})


def _preset_drops_notice(key: str, level: str | None, cleaned) -> bool:
    """Only ``apply_preset``: a row may drop its notice in the same change
    that makes its approvers stricter when the resulting (approvers, wait)
    pair is exactly the row's preset at the target level, the row's wait is
    a notice (not a wait before the step) and the row is not one that guards
    the rules themselves."""
    e = REGISTRY[key]
    if level is None or key in NOTICE_ALWAYS_LOOSENS or e.wait_words == "wait":
        return False
    if APPROVERS not in e.settings or WAIT not in e.settings:
        return False
    new = {s: v for k, s, v in cleaned if k == key}
    approvers = new.get(APPROVERS, value(key, APPROVERS))
    wait = new.get(WAIT, value(key, WAIT))
    return approvers == preset(key, APPROVERS, level) and wait == preset(key, WAIT, level)


def change(
    *,
    changes: list[tuple[str, str, object]],
    actor,
    request=None,
    how: str = "",
    _preset_level: str | None = None,
):
    """Record what tightens at once; propose what loosens (one proposal for
    all of them). Returns (applied rows, the proposal or None). A shorter
    wait or notice is always a loosening (0.87.0 security review B1), except
    in a preset as ``_preset_drops_notice`` allows."""
    policy.require(actor, "approval_rules.change")
    cleaned = []
    for key, setting, raw in changes:
        new = clean(key, setting, raw)
        if same(key, setting, new) and not _moves_along(key, setting, _preset_level):
            continue
        cleaned.append((key, setting, new))
    if not cleaned:
        raise ApprovalRuleError("Nothing changed.")
    # Only a preset may drop a row's notice together with a stricter
    # approver (the High preset: a second board member instead of a notice),
    # and only to exactly that level's pair.
    stricter = {
        k
        for k, s, v in cleaned
        if s == APPROVERS
        and _strictness(k, s, v) > _strictness(k, s, value(k, s))
        and _preset_drops_notice(k, _preset_level, cleaned)
    }

    def looser(k, s, v):
        if s == WAIT and k in stricter:
            return False
        return loosens(k, s, v)

    tighten = [(k, s, v) for k, s, v in cleaned if not looser(k, s, v)]
    loosen = [(k, s, v) for k, s, v in cleaned if looser(k, s, v)]
    applied = []
    proposal = None
    with transaction.atomic():
        for key, setting, new in tighten:
            applied.append(_record(key, setting, new, actor=actor, how=how or "tightened"))
            for action in _pending_for(key, setting):
                from core import delayed

                delayed.cancel(
                    action,
                    actor=actor,
                    request=request,
                    note="The rule was tightened directly.",
                    _system=True,
                )
        if tighten:
            lines = "\n".join(
                f"- {REGISTRY[k].name}: {SETTING_WORDS[s]} now {_shown(k, s, v)}"
                for k, s, v in tighten
            )
            _tell(
                "Approval rules tightened",
                f"{_name(actor)} tightened approval rules. They apply at once.\n\n{lines}",
            )
        if loosen:
            proposal = propose_loosening(loosen, actor=actor, request=request)
    return applied, proposal


def propose_loosening(changes, *, actor, request=None):
    """A loosening: as its own row says (``approval_rules.loosen``). A
    sysadmin who is not on the board always needs a board member to agree."""
    from core import delayed

    policy.require(actor, "approval_rules.change")
    require_fresh(LOOSEN_KEY, request)
    for key, setting, _new in changes:
        if _pending_for(key, setting):
            raise ApprovalRuleError(
                f"{REGISTRY[key].name}: a loosening of {SETTING_WORDS[setting].lower()} is "
                "already waiting; cancel it first."
            )
    on_board = _board(actor)
    approvals = 1 if (needs_second(LOOSEN_KEY) or not on_board) else 0
    summary = "Loosen approval rules: " + "; ".join(
        f"{REGISTRY[k].name}: {SETTING_WORDS[s].lower()} {_shown(k, s, v)}" for k, s, v in changes
    )
    action = delayed.propose(
        LOOSEN_KIND,
        actor=actor,
        request=request,
        payload={"changes": [{"key": k, "setting": s, "value": encode(v)} for k, s, v in changes]},
        summary=summary[:200],
        delay_hours=wait_hours(LOOSEN_KEY),
        approvals_needed=approvals,
        rule_key=LOOSEN_KEY,
    )
    _audit(
        "approval_rules.loosening_proposed",
        actor,
        request,
        delayed_id=action.pk,
        changes=len(changes),
        keys=",".join(sorted({k for k, _s, _v in changes}))[:200],
        settings=",".join(sorted({s for _k, s, _v in changes}))[:200],
    )
    return action


def _apply_loosening(action) -> str:
    done = 0
    for change_ in action.payload.get("changes", []):
        key, setting = change_.get("key"), change_.get("setting")
        if key not in REGISTRY or setting not in REGISTRY[key].settings:
            continue
        new = decode(change_.get("value"))
        if same(key, setting, new):
            continue
        try:
            _record(key, setting, new, actor=action.proposed_by, how="loosened", delayed=action)
        except ApprovalRuleError as exc:
            return str(exc)
        done += 1
    return "" if done else "The rules already have these values: nothing changed."


def _url(action) -> str:
    from django.urls import reverse

    return reverse("approval_rules")


def register() -> None:
    from core import delayed

    delayed.register(
        LOOSEN_KIND,
        delayed.Handler(
            apply=_apply_loosening,
            url=_url,
            area="Security",
            agree_needs_fresh=True,
            rule_key=LOOSEN_KEY,
        ),
    )


def apply_preset(level: str, *, actor, request=None):
    """Every row to the level's values: tightenings at once, loosenings in
    one proposal (the same rule as one change at a time)."""
    if level not in LEVELS:
        raise ApprovalRuleError("Choose High, Medium or Low.")
    changes = []
    for e in REGISTRY.values():
        for setting in e.settings:
            target = preset(e.key, setting, level)
            if setting == THRESHOLD and target is None:
                continue
            if not same(e.key, setting, target) or _moves_along(e.key, setting, level):
                changes.append((e.key, setting, target))
    if not changes:
        raise ApprovalRuleError("Every rule already has these values.")
    from core import security_level

    return change(
        changes=changes,
        actor=actor,
        request=request,
        how=f"preset_{level}" if level in security_level.LEVELS else "preset",
        _preset_level=level,
    )


def _name(user) -> str:
    from core import delayed

    return delayed.name(user)


# --- The page -------------------------------------------------------------------------------


def show_value(e: Entry, setting: str, v) -> str:
    if setting in (APPROVERS, APPROVERS_OVER):
        role = e.role
        return {
            ONE: f"one {role}",
            OTHER: f"one {role} who did not start it",
            TWO: f"two {role}s, neither the one who started it",
        }.get(v, str(v))
    if setting == OWN_UP_TO and v is None:
        return "off"
    if setting in (THRESHOLD, OWN_UP_TO):
        if v == "":
            return "the security level's amount"
        if v is None:
            return "no amount (never)"
        from core.money import format_cents

        return format_cents(int(v))
    if setting == WAIT:
        hours = int(v or 0)
        if not hours:
            return "none"
        if hours % 24 == 0:
            days = hours // 24
            return f"{days} day" + ("" if days == 1 else "s")
        return f"{hours} hours"
    if setting in (FALLBACK_SETUP, FALLBACK_SOLE, FRESH):
        return "on" if v else "off"
    if setting == ESCALATE:
        return "off" if not v else f"{v} day" + ("" if v == 1 else "s")
    if setting == FRESH_MINUTES:
        return "the community's window" if v in (None, "") else f"{v} minutes"
    if setting == WINDOW:
        days = int(v or 0)
        return "off (never applies)" if not days else f"{days} day" + ("" if days == 1 else "s")
    return str(v)


@dataclass
class Shown:
    setting: str
    words: str
    value: object
    shown: str
    preset_shown: str
    recorded: bool
    differs: bool
    below_floor: bool
    below_preset: bool
    starting: bool = False  # the owner's starting value (2026-12-08), not yet changed
    choices: tuple = ()


@dataclass
class Row:
    entry: Entry
    settings: list = field(default_factory=list)

    @property
    def warning(self) -> str:
        if any(s.below_floor for s in self.settings):
            return (
                "Below the rule that applied before (it was always two people): "
                + self.entry.guards
            )
        if any(s.below_preset for s in self.settings):
            return "Looser than the security level's preset: " + self.entry.guards
        return ""


def rows() -> list[Row]:
    level = _level()
    out = []
    for e in REGISTRY.values():
        row = Row(e)
        for setting in e.settings:
            v = value(e.key, setting)
            p = preset(e.key, setting, level)
            floor = e.before.get(HIGH, {}).get(setting) if e.was_always_two else None
            if setting == THRESHOLD:
                floor = None
            row.settings.append(
                Shown(
                    setting=setting,
                    words=SETTING_WORDS[setting],
                    value=v,
                    shown=show_value(e, setting, v),
                    preset_shown=show_value(e, setting, p),
                    recorded=recorded(e.key, setting),
                    differs=v != p,
                    below_floor=(
                        e.was_always_two
                        and floor is not None
                        and setting not in (FRESH_MINUTES,)
                        and looser_than(e.key, setting, v, floor)
                    ),
                    starting=setting in e.started
                    and level in e.start_levels
                    and not recorded(e.key, setting),
                    below_preset=looser_than(e.key, setting, v, p),
                    choices=tuple(e.allowed) if setting in (APPROVERS, APPROVERS_OVER) else (),
                )
            )
        out.append(row)
    return out


def grouped() -> list[tuple[str, list[Row]]]:
    found = rows()
    return [(area, [r for r in found if r.entry.area == area]) for area in AREAS]


def history(limit: int = 30) -> list:
    from core.models import ApprovalRuleChange

    return list(ApprovalRuleChange.objects.select_related("by").order_by("-at", "-id")[:limit])


def proposal_words(action) -> str:
    """What a page says after a loosening was proposed."""
    from core import delayed

    st = delayed.state(action)
    if st.state == delayed.APPLIED:
        return f"Done: {action.summary}."
    if st.state == delayed.WAITING_AGREEMENT:
        notice = show_value(REGISTRY[LOOSEN_KEY], WAIT, action.delay_hours)
        tail = f", then takes effect after {notice} of notice" if action.delay_hours else ""
        return (
            f"Proposed: {action.summary}. A second board member must agree{tail}; the board "
            "has been told."
        )
    return (
        f"Proposed: {action.summary}. It takes effect on {delayed.when(st.effective_at)} unless "
        "a board member cancels it."
    )


def summary() -> dict:
    """For the Security level page and the setup wizard's security step:
    how many rules there are, how many differ from the level's preset, how
    many are looser than it or than the old floors."""
    found = rows()
    return {
        "total": len(found),
        "differs": sum(1 for r in found if any(s.differs for s in r.settings)),
        "looser": sum(1 for r in found if r.warning),
        "was_always_two": sum(1 for r in found if r.entry.was_always_two),
        "own_matter": OWN_MATTER,
    }
