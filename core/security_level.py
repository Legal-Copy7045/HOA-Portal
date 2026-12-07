"""The security level (owner's decision, D111): one governing setting,
``security.level`` = high | medium | low (default **medium**), each a preset of
existing settings.

Presets (High is the portal's behaviour before D111):

=============================================  ========  =========  =========
setting                                        High      Medium     Low
=============================================  ========  =========  =========
invoice.dual_approval_cents (also contracts)   $500      $2,500     $5,000
disbursement.second_approval_cents             $500      $1,000     $2,500
reimbursement.second_approval_cents            $500      $1,000     $2,500
capital. / insurance.second_approval_cents     $5,000    $10,000    $25,000
payments.autopay_review_cents                  $500      $1,000     $2,500
vendor activation                              2 board   1 board    1 board
W-9 and records disposal                       2 board   1 + 7-day notice
month-end close exception (money)              2nd agrees  the closer's note
email and Gemini key changes                   2nd within 48 h  24 h notice
fresh second factor (one clock, D168)       5 min     15 min     15 min
=============================================  ========  =========  =========

The money thresholds are governing rules: the preset is what applies until
the board records its own value on Community settings, which then shows
"differs from the Medium preset". The rest are read here.

Never relaxed at any level (code floors, :data:`ALWAYS_TWO`): granting
sysadmin; seating a board member outside an election; an MFA reset of
another person and any board-accelerated account recovery; SimpleFIN key
changes, a change of Stripe keys already in use (D135: the first keys and
switching live payments on are one sysadmin's) and moving the pinned payment
account (with its 72-hour wait);
any payment, check, refund, disbursement or reimbursement that benefits a
board member or their own home (D66 own matters); reopening a closed
accounting period; changing the official reporting basis (D138); starting
the books where the historic import ends (owner, 2026-11-29); buying an
investment with reserve money (0.54.0); lowering
the security level itself; keeping fewer backups than the defaults (``core/backup_schedule.py``).

Changing the level: raising is one board member, at once. Lowering needs the
proposer and a different board member, both with a fresh second factor, then
a 7-day notice to the board during which any board member may cancel it
(``core/delayed.py``). Every step is audited; the level shows on System
status and Community settings.
"""

from __future__ import annotations

from django.db import transaction

from core import policy

HIGH, MEDIUM, LOW = "high", "medium", "low"
LEVELS = (HIGH, MEDIUM, LOW)
DEFAULT = MEDIUM
LABELS = {HIGH: "High", MEDIUM: "Medium", LOW: "Low"}
RANK = {LOW: 0, MEDIUM: 1, HIGH: 2}
LOWER_KIND = "security.lower"
# The confirm window set above the level's preset (EXP-001, D168 addendum):
# the same path as lowering the level.
WINDOW_KEY = "security.confirm_window_minutes"
WINDOW_KIND = "security.window_longer"
LOWER_DELAY_HOURS = 7 * 24
DISPOSAL_DELAY_HOURS = 7 * 24
CREDENTIAL_DELAY_HOURS = 24

# Governing rules whose default is the level's preset (cents, except the
# confirmation window, in minutes).
RULE_PRESETS: dict[str, dict[str, int]] = {
    "security.confirm_window_minutes": {HIGH: 5, MEDIUM: 15, LOW: 15},
    "invoice.dual_approval_cents": {HIGH: 50_000, MEDIUM: 250_000, LOW: 500_000},
    "disbursement.second_approval_cents": {HIGH: 50_000, MEDIUM: 100_000, LOW: 250_000},
    "reimbursement.second_approval_cents": {HIGH: 50_000, MEDIUM: 100_000, LOW: 250_000},
    "capital.second_approval_cents": {HIGH: 500_000, MEDIUM: 1_000_000, LOW: 2_500_000},
    "insurance.second_approval_cents": {HIGH: 500_000, MEDIUM: 1_000_000, LOW: 2_500_000},
    "payments.autopay_review_cents": {HIGH: 50_000, MEDIUM: 100_000, LOW: 250_000},
}
FRESH_MFA_SECONDS = {HIGH: 5 * 60, MEDIUM: 15 * 60, LOW: 15 * 60}

# What each level means, in words for the settings page.
PRESET_WORDS: tuple[tuple[str, dict[str, str]], ...] = (
    (
        "Invoices and contracts needing two approvals",
        {HIGH: "$500", MEDIUM: "$2,500", LOW: "$5,000"},
    ),
    ("Disbursements needing a second approval", {HIGH: "$500", MEDIUM: "$1,000", LOW: "$2,500"}),
    ("Reimbursements needing a second approval", {HIGH: "$500", MEDIUM: "$1,000", LOW: "$2,500"}),
    (
        "Capital projects and insurance settlements needing two approvals",
        {HIGH: "$5,000", MEDIUM: "$10,000", LOW: "$25,000"},
    ),
    (
        "Automatic payments reviewed by the board above",
        {HIGH: "$500", MEDIUM: "$1,000", LOW: "$2,500"},
    ),
    (
        "Activating a vendor",
        {
            HIGH: "two board members",
            MEDIUM: "one board member (never the one who sent the link or anyone in the "
            "conflict disclosure)",
            LOW: "as Medium",
        },
    ),
    (
        "Approving an owner notice (email and paper go out together)",
        {
            HIGH: "two board members (never the one who drafted it)",
            MEDIUM: "one board member (never the one who drafted it)",
            LOW: "as Medium",
        },
    ),
    (
        "Disposing of W-9s and records past retention",
        {
            HIGH: "two board members",
            MEDIUM: "one board member, taking effect after 7 days' notice to the board "
            "(any board member may cancel)",
            LOW: "as Medium",
        },
    ),
    (
        "Month-end close: a money difference explained",
        {
            HIGH: "a different board member agrees",
            MEDIUM: "the closer's own note",
            LOW: "as Medium",
        },
    ),
    (
        "Email and Gemini key changes",
        {
            HIGH: "a second board member within 48 hours",
            MEDIUM: "take effect after 24 hours' notice to the board (any board member may refuse)",
            LOW: "as Medium",
        },
    ),
    (
        "A fresh passkey or app check lasts",
        {HIGH: "5 minutes", MEDIUM: "15 minutes", LOW: "15 minutes"},
    ),
)

# Always two people, at every level (code floors, not settings). In initial
# setup mode (D112) one board member with a fresh second factor completes them.
# WP-BOARD-008: the page shows these to volunteers, so plain words only; the
# code that enforces each line is named in the comment beside it.
ALWAYS_TWO: tuple[str, ...] = (
    # community.services.approve_sysadmin
    "Granting the sysadmin role",
    # community.services.propose_board_seat
    "Seating a board member outside an election",
    # accounts.mfa_reset
    "Resetting another person's two-step sign-in",
    # D58: owner recoveries always wait
    "Any account recovery the board speeds up (an owner's own recovery always waits)",
    # D135, core.credentials
    "Changing the bank connection's key, changing Stripe keys already in use (confirmed in "
    "person; the first keys and switching live payments on are one sysadmin's), and moving "
    "the pinned payment account, with its 72-hour wait",
    # D66, core.conflicts
    "Any payment, check, refund, disbursement or reimbursement that benefits a board member or "
    "their own home",
    # ledger.books.periods.decide_reopen
    "Reopening a closed accounting period",
    # D138, ledger.books.basis
    "Changing the official reporting basis, from the next fiscal year only",
    # owner, 2026-11-29, ledger.books.start_history
    "Starting the books where the historic import ends: the start and opening balances past "
    "their lock",
    # ledger.books.adjustments
    "Adjusting journal entries in the books and their reversals, approved by a board member "
    "other than the one who entered them",
    # ledger.chargebacks
    "Charging an association cost to an owner's account (a charge-back), approved by a second "
    "board member",
    # payments.differences (D-STRIPE-CLOSE)
    "Closing an explained difference between the portal and Stripe, confirmed by a board member "
    "other than the one who proposed it",
    # ledger.interfund
    "A loan between funds (usually the operating fund borrowing from the reserve), approved by "
    "a board member other than the one who proposed it",
    "Lowering the security level itself",
    # D-MERGE, community.merges
    "Merging a person record that has a sign-in or any history, and undoing such a merge, "
    "approved by a board member other than the proposer",
    # D-SUSPEND, accounts.suspension
    "Removing a login for good, approved by a board member other than the proposer; an "
    "emergency suspension of a board or staff login lifts by itself after 24 hours unless a "
    "second board member confirms it",
    # ledger.investments.decide_purchase
    "Buying an investment (a CD, Treasury, money market or brokerage holding) with reserve money",
    # core.backup_schedule
    "Keeping fewer backups than the defaults (7 daily, 4 weekly, 12 monthly), then a 48-hour "
    "notice; never below 7 daily, 4 weekly and 3 monthly",
)
# Unchanged at every level and in setup mode.
UNCHANGED: tuple[str, ...] = (
    # core.conflicts
    "Nobody approves their own work or their own home's matter",
    "The manager never decides",
    # D58
    "An owner's own account recovery always waits",
    # D98
    "Restoring from a backup",
    # A legal citation people use: kept on the page.
    "The owners' vote on a special assessment (Declaration section 8.6)",
)


class SecurityLevelError(Exception):
    """A refusal; the message is safe to show."""


def current() -> str:
    from core import request_cache

    return request_cache.remember("security_level", _read_current)


def _read_current() -> str:
    from core.models import SecurityLevelChange

    row = SecurityLevelChange.objects.order_by("-at", "-id").values_list("level", flat=True).first()
    return row if row in LEVELS else DEFAULT


def label(level: str | None = None) -> str:
    return LABELS[level or current()]


def is_high(level: str | None = None) -> bool:
    return (level or current()) == HIGH


def preset(key: str, level: str | None = None) -> int | None:
    values = RULE_PRESETS.get(key)
    return None if values is None else values[level or current()]


def fresh_mfa_seconds(level: str | None = None) -> int:
    """The level's preset window (the governing rule
    ``security.confirm_window_minutes`` may differ; ``core.fresh_mfa`` reads
    the rule)."""
    try:
        return FRESH_MFA_SECONDS[level or current()]
    except Exception:  # no database yet (checks at start-up): the strictest
        return FRESH_MFA_SECONDS[HIGH]


def vendor_approvals_needed(level: str | None = None) -> int:
    return 2 if is_high(level) else 1


def communication_approvals_needed(level: str | None = None) -> int:
    """Owner communications (comms/owner_comms.py, owner 2026-12-07): two
    board members at High, one at Medium and Low; never the person who
    drafted it."""
    return 2 if is_high(level) else 1


def disposal_two_people(level: str | None = None) -> bool:
    """High: a second board member confirms. Medium and Low: one board
    member, effective after the 7-day notice."""
    return is_high(level)


def close_note_needs_agreement(level: str | None = None) -> bool:
    """A board member's money-difference note needs another's agreement."""
    return is_high(level)


def credential_needs_second(level: str | None = None) -> bool:
    """Email and Gemini changes: a second board member (High) or a 24-hour
    notice any board member may refuse (Medium, Low). Stripe and SimpleFIN
    always need a second board member."""
    return is_high(level)


def history(limit: int = 20) -> list:
    from core.models import SecurityLevelChange

    return list(SecurityLevelChange.objects.select_related("by").order_by("-at", "-id")[:limit])


# --- Changing the level -----------------------------------------------------------------


def _audit(action, actor=None, request=None, outcome="success", **metadata):
    from audit.services import record_event

    record_event(
        action,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        outcome=outcome,
        metadata=metadata,
    )


def _record(level: str, previous: str, *, by=None, delayed=None):
    from core.models import SecurityLevelChange

    return SecurityLevelChange.objects.create(
        level=level, previous=previous, by=None if by is policy.SYSTEM else by, delayed=delayed
    )


def set_initial(level: str) -> None:
    """Trusted set-up code (demo datasets): record a level without the flow."""
    if level not in LEVELS:
        raise SecurityLevelError("Unknown security level.")
    with transaction.atomic():
        _record(level, current())
        _audit("security.level_changed", level=level, previous="", how="seed")


def pending_lowering():
    from core import delayed

    for action in delayed.open_actions(LOWER_KIND):
        return action
    return None


def change(*, level: str, actor, request=None):
    """A board member raises (at once) or proposes lowering (a second board
    member, both with a fresh second factor, then 7 days' notice). Returns
    ("raised", record) or ("proposed", delayed action)."""
    from core import delayed, fresh_mfa

    policy.require(actor, "security.change_level")
    if level not in LEVELS:
        raise SecurityLevelError("Choose High, Medium or Low.")
    now_level = current()
    if level == now_level:
        raise SecurityLevelError(f"The security level is already {LABELS[level]}.")
    if RANK[level] > RANK[now_level]:
        with transaction.atomic():
            row = _record(level, now_level, by=actor)
            _audit(
                "security.level_changed",
                actor,
                request,
                level=level,
                previous=now_level,
                how="raised",
            )
            for action in delayed.open_actions(LOWER_KIND):
                delayed.cancel(
                    action, actor=actor, request=request, note="The level was raised.", _system=True
                )
            delayed.tell_board(
                f"Security level raised to {LABELS[level]}",
                f"{delayed.name(actor)} raised the security level from {LABELS[now_level]} to "
                f"{LABELS[level]}. It applies at once.",
            )
        return "raised", row
    if request is None or not fresh_mfa.is_fresh(request):
        raise SecurityLevelError(
            fresh_mfa.refusal(
                request,
                "Lowering the security level n" + fresh_mfa.confirm_words(request)[len("This n") :],
            )
        )
    if pending_lowering() is not None:
        raise SecurityLevelError("A lowering of the security level is already waiting.")
    action = delayed.propose(
        LOWER_KIND,
        actor=actor,
        request=request,
        payload={"level": level, "from": now_level},
        summary=f"Lower the security level from {LABELS[now_level]} to {LABELS[level]}",
        delay_hours=LOWER_DELAY_HOURS,
        approvals_needed=1,
    )
    _audit(
        "security.level_lowering_proposed",
        actor,
        request,
        level=level,
        previous=now_level,
        delayed_id=action.pk,
    )
    return "proposed", action


# --- The confirm window (EXP-001, owner 2026-12-02, D168 addendum) ------------------------


def window_needs_agreement(value, level: str | None = None) -> bool:
    """Whether recording ``value`` minutes for the confirm window lengthens it
    past the level's preset: allowed only through the lowering path (a second
    board member, the 7-day notice, a fresh check). A blank value (the
    preset), any value at or below the preset, and any shortening of the
    window in force are one board member's, at once."""
    from core import fresh_mfa

    if value in (None, ""):
        return False
    minutes = int(value)
    if minutes <= RULE_PRESETS[WINDOW_KEY][level or current()]:
        return False
    return minutes > fresh_mfa.window_seconds() // 60


def pending_window():
    from core import delayed

    for action in delayed.open_actions(WINDOW_KIND):
        return action
    return None


def propose_window(*, value, citation: str = "", notes: str = "", actor, request=None):
    """Propose a confirm window above the level's preset: the proposer and a
    different board member, both with a fresh second factor, then 7 days'
    notice any board member may cancel (as lowering the level)."""
    from core import delayed, fresh_mfa

    policy.require(actor, "community.manage_rules")
    fresh_mfa.require(request, error=SecurityLevelError)
    if pending_window() is not None:
        raise SecurityLevelError("A longer confirm window is already waiting for agreement.")
    preset_minutes = RULE_PRESETS[WINDOW_KEY][current()]
    action = delayed.propose(
        WINDOW_KIND,
        actor=actor,
        request=request,
        payload={"value": str(int(value)), "citation": citation[:200], "notes": notes[:500]},
        summary=(
            f"Keep a passkey or app check valid for {int(value)} minutes (the {label()} "
            f"preset is {preset_minutes})"
        ),
        delay_hours=LOWER_DELAY_HOURS,
        approvals_needed=1,
    )
    _audit(
        "security.window_lengthening_proposed",
        actor,
        request,
        minutes=int(value),
        preset=preset_minutes,
        delayed_id=action.pk,
    )
    return action


def cancel_window_proposals(*, actor, request=None) -> None:
    """A window recorded directly (a shortening) ends a waiting lengthening."""
    from core import delayed

    for action in delayed.open_actions(WINDOW_KIND):
        delayed.cancel(
            action,
            actor=actor,
            request=request,
            note="The window was changed directly.",
            _system=True,
        )


def _apply_window(action) -> str:
    from community import services as community

    try:
        community.set_rule(
            key=WINDOW_KEY,
            value=str(action.payload.get("value") or ""),
            citation=action.payload.get("citation") or "",
            notes=action.payload.get("notes") or "",
            actor=policy.SYSTEM,
            _agreed=True,
        )
    except community.CommunityError as exc:
        return str(exc)
    return ""


def _apply_lowering(action) -> str:
    level = action.payload.get("level")
    now_level = current()
    if level not in LEVELS or RANK[level] >= RANK[now_level]:
        return "The level is already this low or lower: nothing changed."
    _record(level, now_level, by=action.proposed_by, delayed=action)
    _audit(
        "security.level_changed",
        level=level,
        previous=now_level,
        how="lowered",
        delayed_id=action.pk,
    )
    return ""


def _describe_lowering(action) -> str:
    return action.summary


def _url_lowering(action) -> str:
    from django.urls import reverse

    return reverse("security_level")


def register() -> None:
    from core import delayed

    delayed.register(
        LOWER_KIND,
        delayed.Handler(
            apply=_apply_lowering,
            url=_url_lowering,
            area="Security",
            agree_needs_fresh=True,
        ),
    )
    delayed.register(
        WINDOW_KIND,
        delayed.Handler(
            apply=_apply_window,
            url=_url_lowering,
            area="Security",
            agree_needs_fresh=True,
        ),
    )
