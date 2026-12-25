"""Control thresholds and the confirm window (owner 2026-12-02, D168 addendum):
loosening a money or control threshold goes the way of lowering the
security level; tightening stays one board member's, at once.

:data:`GUARDED` is the explicit table of guarded governing rules and the
direction that loosens each ("up": a larger value is looser, e.g. an approval
limit; "down": a smaller value is looser, e.g. how many days the anomaly
checks look back). :data:`NOT_CONTROLS` and :data:`NOT_CONTROL_GROUPS` say,
for every other numeric rule, that it is not a control threshold;
``core/tests/test_rule_guard.py`` fails when a numeric rule is added without
being classified.

Loosening (``community.services.set_rule`` asks :func:`check`):

* at **High**: a second board member must agree (never the proposer outside
  initial setup mode); it takes effect on that agreement;
* at **Medium and Low**: it takes effect after a 24-hour notice to the board,
  any board member may cancel (refuse) it before then;
* the confirm window (``security.confirm_window_minutes``) above the level's
  preset keeps its own path at every level (``security_level.propose_window``:
  fresh checks, a second board member, then the notice of its approval rule).

Built on ``core.delayed`` (kind ``rules.loosen``): the board is told at each
step, the records are append-only, and it is audited
(``rules.loosening_proposed``; the change itself ``community.rule_changed``).
A direct tightening of a rule cancels a loosening of it that is waiting.
"""

from __future__ import annotations

from core import policy

UP, DOWN = "up", "down"
# A choice rule (0.103.0 review BUG-001/SEC-002/EXP-001): its choices from the
# tightest to the loosest in CHOICE_ORDER; a move towards the end loosens.
CHOICE = "choice"
KIND = "rules.loosen"
RULE_KEY = "rules.loosen"  # its approval rule (D181)
# Who sees their own household's private requests (D184 follow-up, 0.86.0):
# a privacy setting with its own approval rule; either direction is guarded.
PRIVACY_KEY = "requests.household_staff_see_private"
PRIVACY_RULE = "requests.household_private"
PRIVACY_KIND = "rules.household_private"
NOTICE_HOURS = 24

GUARDED: dict[str, str] = {
    # Approval limits and reviews: a higher amount needs fewer people.
    "invoice.dual_approval_cents": UP,
    "disbursement.second_approval_cents": UP,
    "reimbursement.second_approval_cents": UP,
    "capital.second_approval_cents": UP,
    "insurance.second_approval_cents": UP,
    "payments.autopay_review_cents": UP,
    "checks.two_signatures_cents": UP,
    "special_assessment.vote_required_cents": UP,
    "special_assessment.vote_percent": DOWN,
    # G-02: each type of formal vote's threshold (a lower share passes more easily).
    "vote.declaration_amendment_percent": DOWN,
    "vote.bylaws_amendment_percent": DOWN,
    "vote.capital_improvement_percent": DOWN,
    "vote.termination_percent": DOWN,
    "vote.director_removal_percent": DOWN,
    "vote.budget_rejection_percent": DOWN,
    # ... and what each share is measured against: "cast" (the ballots cast)
    # passes far more easily than "all" (every home that can vote).
    "vote.declaration_amendment_basis": CHOICE,
    "vote.bylaws_amendment_basis": CHOICE,
    "vote.capital_improvement_basis": CHOICE,
    "vote.termination_basis": CHOICE,
    "vote.director_removal_basis": CHOICE,
    "vote.budget_rejection_basis": CHOICE,
    "assessment.max_increase_bp": UP,
    "arc.approvals_required": DOWN,
    "arc.appeal_approvals_required": DOWN,
    # Flags the board relies on to notice mistakes and fraud.
    "workorder.estimate_over_percent": UP,
    "contract.missing_invoice_grace_days": UP,
    "books.undeposited_days": UP,
    "books.stale_check_days": UP,
    "vendor.min_general_liability_cents": DOWN,
    "vendor.min_auto_liability_cents": DOWN,
    # Anomaly checks (D106): every threshold, in its less sensitive direction.
    "anomaly.lookback_days": DOWN,
    "anomaly.duplicate_window_days": DOWN,
    "anomaly.payee_change_days": DOWN,
    "anomaly.new_vendor_days": DOWN,  # fewer days (0 = off) flags fewer new vendors
    "anomaly.history_multiple": UP,
    "anomaly.history_min_count": UP,
    "anomaly.large_min_cents": UP,
    "anomaly.round_amount_cents": UP,
    "anomaly.just_under_percent": DOWN,
    "anomaly.owner_credit_cents": UP,
    "anomaly.split_window_days": DOWN,
    "anomaly.business_hours_start": DOWN,
    "anomaly.business_hours_end": UP,
    "anomaly.unusual_actor_days": UP,
    "anomaly.reversal_cluster_count": UP,
    "anomaly.reversal_cluster_days": DOWN,
    # A gap is flagged when 0 < missing <= this: larger flags more (0.60.0
    # review BUG-001), so lowering it is the loosening.
    "anomaly.check_gap_max": DOWN,
    # Security waits.
    "recovery.wait_hours": DOWN,
    "recovery.lock_hours": DOWN,
    "recovery.shortened_wait_hours": DOWN,
    "releases.require_test_soak_hours": DOWN,
    "board.permission_fallback_days": DOWN,
    # The confirm window: above the level's preset, its own (lowering) path.
    "security.confirm_window_minutes": UP,
    # Owner 2026-12-21: longer is the loosening.
    "security.owner_session_days": UP,
    "security.owner_device_days": UP,
}
WINDOW_KEY = "security.confirm_window_minutes"
VOTE_BASIS_ORDER = ("all", "cast")
CHOICE_ORDER: dict[str, tuple[str, ...]] = {
    key: VOTE_BASIS_ORDER for key, direction in GUARDED.items() if direction == CHOICE
}

# Numeric rules that are not control thresholds: groups wholly about dates,
# amounts owners owe, notice periods or reminders ...
NOT_CONTROL_GROUPS = frozenset(
    {
        "Board decisions",
        "Cash-flow forecast",
        "Collection policy",
        "Document retention",
        "Dues",
        "Governance calendar",
        # 0.94.0: the base operational calendar's timing proposes dates the
        # board reviews and confirms; nothing is approved by it.
        "Operational calendar",
        # D205: what the Declaration requires, recorded with its citation;
        # a check that flags gaps, not a control limit on anyone's action.
        "Insurance requirements",
        "Interest on overdue balances",
        "Invitations",
        "Meetings",
        "Owner requests",
        "Payment plans",
        "Print and mail service",
        "Privacy",
        "Records",
        "Renewals",
        "Resale",
        "Server warnings",
        "Vendor reviews",
        "Violations",
        "Voting",
    }
)
# ... and single rules in groups that also hold guarded ones.
NOT_CONTROLS = frozenset(
    {
        # D-PAY-CODE: how long a paper statement's pay code works (14-120 days),
        # like a printed invitation's letter_days; not a limit on anyone's action.
        "statements.pay_code_days",
        # D-ASSISTANT: each person's question allowance and how long the
        # nameless questions are kept; the AI bill's cap is ai.monthly_limit_cents.
        "assistant.per_day",
        "assistant.per_month",
        "assistant.keep_days",
        # D-AI-CHECKS: how often the AI service is checked and how long a failure hides
        # Ask Acorn; operational timings, not controls.
        "ai.check_minutes",
        "ai.recheck_minutes",
        "ai.hide_minutes",
        # D-ACORN-WEATHER: a look-and-feel remark.
        "assistant.weather",
        # D-WEATHER-WIDGET: how often the weather is read; no control loosens.
        "weather.read_minutes",
        "arc.completeness_days",
        "arc.review_days",
        "arc.appeal_days",
        "arc.resubmit_days",
        # 0.108 (D-ARC-RETURN): how many matching votes return a request to the
        # owner (send back, or ask for the permit); a return decides nothing.
        "arc.return_votes_required",
        "arc.signoff_respond_days",
        "arc.signoff_first_reminder_days",
        "arc.signoff_last_reminder_days",
        "arc.approval_reminder_days",
        "arc.approval_unacknowledged_days",
        # 0.88.0: when a review still short of reviewers goes to the board
        # meeting; a scheduling choice, not a control (the votes required
        # and who may vote stay the same either way).
        "arc.refer_days_before_deadline",
        "payments.credit_card_surcharge_bp",
        # D-B076-COSTS: the processor's prices. The credit card ones also cap
        # the surcharge (owner 2026-12-04, PC-1), but only downwards: the
        # cited surcharge rule (at most 3%) stays the ceiling, so raising a
        # cost never raises a charge above it, and lowering one only lowers
        # what payers are charged. No approval limit or check depends on
        # them (0.76.0).
        "payments.cost_bank_bp",
        "payments.cost_bank_fixed_cents",
        "payments.cost_bank_cap_cents",
        "payments.cost_debit_bp",
        "payments.cost_debit_fixed_cents",
        "payments.cost_debit_cap_cents",
        "payments.cost_credit_bp",
        "payments.cost_credit_fixed_cents",
        "payments.cost_credit_cap_cents",
        "books.close_day",
        "books.reserve_monthly_cents",
        "books.rule_suggest_after",
        "tax.hoa_rate_bp",
        "budget.assessment_rounding_cents",
        "finance.operating_cash_floor_cents",
        "reserves.sweep_month",
        "vendor.onboarding_link_days",
        "vendor.w9_retention_years",
        # D-PAPERFEE: a charge owners on paper pay, set by board resolution
        # with a citation; it limits nobody's action.
        "notices.paper_fee_cents",
        # D-TEXT-CHOICES: how many days ahead a dues reminder text goes.
        "texts.dues_reminder_days",
        # D-FEES: the check convenience fee, set by board resolution with a
        # citation; it limits nobody's action.
        "payments.check_fee_cents",
    }
)
NUMERIC_KINDS = frozenset({"cents", "percent", "int", "days", "bp"})


class RuleGuardError(Exception):
    """A refusal; the message is safe to show."""


# Rules whose 0 switches the check off (their help says "Blank or 0: off"):
# 0 is as loose as no value (0.60.0 review BUG-002).
OFF_AT_ZERO = frozenset({"anomaly.round_amount_cents"})


def _looseness(direction: str, value, key: str = ""):
    """Larger is looser; no value (no limit, no check) is the loosest."""
    if value is None or (key in OFF_AT_ZERO and not value):
        return float("inf")
    if direction == CHOICE:
        order = CHOICE_ORDER[key]
        value = str(value).strip().lower()
        return order.index(value) if value in order else float("inf")
    return value if direction == UP else -value


def _effective(key: str, raw: str):
    """The value a recorded ``raw`` gives (blank: the default or preset)."""
    from community.pa_law import guide
    from community.rules import REGISTRY, _parse, default_of

    spec = REGISTRY[key]
    if raw in (None, ""):
        raw = default_of(spec)
        if raw is None:
            found = guide(key)
            raw = found.fallback if found is not None else None
    return _parse(spec, raw)


def loosens(key: str, raw: str) -> bool:
    """Whether recording ``raw`` for ``key`` loosens the control in force."""
    from community.rules import rule

    direction = GUARDED.get(key)
    if direction is None:
        return False
    return _looseness(direction, _effective(key, raw), key) > _looseness(direction, rule(key), key)


def _open_for(key: str) -> list:
    from core import delayed

    return [
        a
        for kind in (KIND, PRIVACY_KIND)
        for a in delayed.open_actions(kind)
        if a.payload.get("key") == key
    ]


def pending(key: str):
    found = _open_for(key)
    return found[0] if found else None


def check(*, key: str, value: str, citation: str, notes: str, actor, request=None):
    """Called by ``set_rule`` before recording a guarded rule. Returns the
    waiting proposal when the change loosens a control (nothing recorded),
    else None (record it now; a waiting loosening of the rule is cancelled)."""
    from core import security_level

    if key == PRIVACY_KEY and actor is not policy.SYSTEM:
        return _check_privacy(
            key=key, value=value, citation=citation, notes=notes, actor=actor, request=request
        )
    if key not in GUARDED or actor is policy.SYSTEM:
        return None
    from core import approval_rules

    if key in approval_rules.THRESHOLD_ENTRY:
        # Approval amounts are approval rules (D181): their loosening goes the
        # way of "Loosen an approval rule".
        try:
            return approval_rules.guard_threshold(key, value, actor=actor, request=request)
        except approval_rules.ApprovalRuleError as exc:
            raise RuleGuardError(str(exc)) from exc
    if key == WINDOW_KEY:
        if security_level.window_needs_agreement(value):
            try:
                return security_level.propose_window(
                    value=value, citation=citation, notes=notes, actor=actor, request=request
                )
            except security_level.SecurityLevelError as exc:
                raise RuleGuardError(str(exc)) from exc
        security_level.cancel_window_proposals(actor=actor, request=request)
        return None
    if loosens(key, value):
        return propose(
            key=key, value=value, citation=citation, notes=notes, actor=actor, request=request
        )
    _cancel_waiting(key, actor=actor, request=request)
    return None


def _check_privacy(*, key, value, citation, notes, actor, request=None):
    """Its approval rule (D181): one board member at once by default (the
    fresh check is ``community.set_rule``'s); a second board member or a
    notice when the board sets them on Approval rules."""
    from community.rules import rule, validate_value
    from core import approval_rules

    if validate_value(key, value) == validate_value(key, str(rule(key)).lower()):
        return None
    if approval_rules.needs_second(PRIVACY_RULE) or approval_rules.wait_hours(PRIVACY_RULE):
        return propose(
            key=key,
            value=value,
            citation=citation,
            notes=notes,
            actor=actor,
            request=request,
            kind=PRIVACY_KIND,
            rule_key=PRIVACY_RULE,
        )
    _cancel_waiting(key, actor=actor, request=request)
    return None


def _cancel_waiting(key, *, actor, request=None) -> None:
    from core import delayed

    for action in _open_for(key):
        delayed.cancel(
            action,
            actor=actor,
            request=request,
            note="The rule was changed directly.",
            _system=True,
        )


def propose(
    *,
    key: str,
    value: str,
    citation: str = "",
    notes: str = "",
    actor,
    request=None,
    kind: str = KIND,
    rule_key: str = RULE_KEY,
):
    """Loosening: a second board member at High; a 24-hour notice any board
    member may cancel at Medium and Low (alone at once in setup mode)."""
    from audit.services import record_event
    from community.rules import REGISTRY
    from core import approval_rules, fresh_mfa, security_level

    policy.require(actor, "community.manage_rules")
    # Like lowering the security level (0.60.0 review BUG-005): a fresh
    # passkey or app check to propose, and to agree at High (D181: the row
    # "rules.loosen" says).
    if approval_rules.fresh_on(rule_key):
        fresh_mfa.require(
            request, error=RuleGuardError, seconds=approval_rules.fresh_seconds(rule_key)
        )
    if pending(key) is not None:
        raise RuleGuardError(
            f"{REGISTRY[key].shown_label}: a loosening is already waiting; cancel it first."
        )
    high = approval_rules.needs_second(rule_key)
    shown = value if value not in (None, "") else "the default"
    verb = "Change" if kind == PRIVACY_KIND else "Loosen a control"
    action = approval_rules.propose(
        rule_key,
        kind,
        actor=actor,
        request=request,
        payload={
            "key": key,
            "value": value or "",
            "citation": (citation or "")[:200],
            "notes": (notes or "")[:500],
        },
        summary=f"{verb}: {REGISTRY[key].shown_label} to {shown}",
    )
    record_event(
        "rules.loosening_proposed",
        actor=actor,
        request=request,
        metadata={
            "key": key,
            "delayed_id": action.pk,
            "level": security_level.current(),
            "how": "second_board_member" if high else f"notice_{action.delay_hours}h",
        },
    )
    return action


def proposal_words(action) -> str:
    """What the settings pages say after a loosening was proposed."""
    from core import delayed

    st = delayed.state(action)
    if st.state == delayed.APPLIED:
        return f"Done alone in initial setup mode: {action.summary}."
    if action.kind == "approval_rules.loosen":
        from core import approval_rules

        return approval_rules.proposal_words(action)
    if action.kind not in (KIND, PRIVACY_KIND):
        return (
            "Proposed: a check window above the security level's preset needs a second board "
            "member to agree (with a fresh passkey or app check), then takes effect after "
            f"{delayed.notice_words(action)} of notice to the board."
        )
    if action.approvals_needed:
        return (
            f"Proposed: {action.summary}. A second board member must agree before it takes "
            "effect; the board has been told."
        )
    return (
        f"Proposed: {action.summary}. It takes effect after {action.delay_hours} hours' notice "
        "to the board, "
        "unless a board member cancels it."
    )


def _apply(action) -> str:
    from community import services as community

    try:
        community.set_rule(
            key=action.payload.get("key"),
            value=str(action.payload.get("value") or ""),
            citation=action.payload.get("citation") or "",
            notes=action.payload.get("notes") or "",
            actor=policy.SYSTEM,
            _agreed=True,
        )
    except community.CommunityError as exc:
        return str(exc)
    return ""


def _url(action) -> str:
    from django.urls import reverse

    return reverse("community_settings")


def register() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply, url=_url, area="Security", agree_needs_fresh=True, rule_key=RULE_KEY
        ),
    )
    delayed.register(
        PRIVACY_KIND,
        delayed.Handler(
            apply=_apply, url=_url, area="Privacy", agree_needs_fresh=True, rule_key=PRIVACY_RULE
        ),
    )
