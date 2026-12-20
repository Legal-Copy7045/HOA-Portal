"""The Declaration's cap on a yearly increase of the monthly assessment
(0.55.0, rule ``assessment.max_increase_bp`` with its citation; empty = no cap).

``check(old_cents, new_cents)`` is the one test, used by budget adoption
(``ledger.services.adopt_budget``) and by a scheduled change of the monthly
charge. Over the cap, the change is made only after the owners approve it
in a vote (68 Pa.C.S. § 5302(a) gives the board the power to adopt budgets
and assessments subject to the Declaration; the Act sets no cap itself, so
the cap and the vote that lifts it are the Declaration's): a closed formal
owners' vote that reached quorum, with an approving option leading at the
vote's own pass percent, whose question names the new monthly amount
(``vote_problem``). For a budget the vote is linked on the budget page
before adoption (append-only ``AssessmentIncreaseApproval``) and holds only
for the old and new amounts it was linked for.

The budget's new amount is its {term} income lines divided by the homes and
twelve months (rounded up to the cent); the old amount is the monthly
charge owners pay today (rule ``dues.monthly_cents``). Integer cents and
basis points throughout.
"""

from __future__ import annotations

from dataclasses import dataclass

import ledger.controls_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from community.rules import rule_with_citation
from community.terms import term_text
from core.money import format_cents
from core.policy import require
from ledger.models import Budget, BudgetStatus, IncomeSource, LineKind
from ledger.models_controls import AssessmentIncreaseApproval

CAP_RULE = "assessment.max_increase_bp"


class CapError(ValueError):
    """A step the service refuses (shown on the page)."""


def _percent(bp: int) -> str:
    whole, rest = divmod(bp, 100)
    return f"{whole}%" if not rest else f"{whole}.{rest:02d}".rstrip("0") + "%"


@dataclass(frozen=True)
class CapCheck:
    old_cents: int | None
    new_cents: int | None
    cap_bp: int | None
    citation: str
    max_cents: int | None  # the largest amount allowed without a vote
    increase_bp: int | None  # the increase, in basis points (rounded down)

    @property
    def over(self) -> bool:
        return (
            self.max_cents is not None
            and self.new_cents is not None
            and self.new_cents > self.max_cents
        )

    @property
    def message(self) -> str:
        if not self.over:
            return ""
        return term_text(
            f"The monthly {{term}} would rise from {format_cents(self.old_cents)} to "
            f"{format_cents(self.new_cents)} (+{_percent(self.increase_bp or 0)}), above the "
            f"{_percent(self.cap_bp or 0)} a year allowed without the owners' approval"
            + (f" ({self.citation})" if self.citation else "")
            + f": the most without a vote is {format_cents(self.max_cents)}."
        )


def check(old_cents: int | None, new_cents: int | None) -> CapCheck:
    """Whether going from ``old_cents`` to ``new_cents`` a month is within
    the cap. No cap, no old amount or no new amount: never over."""
    cap, citation = rule_with_citation(CAP_RULE)
    cap = int(cap) if cap is not None else None
    if cap is None or not old_cents or old_cents <= 0 or new_cents is None:
        return CapCheck(old_cents, new_cents, cap, citation or "", None, None)
    max_cents = old_cents + (old_cents * cap) // 10_000
    increase = ((new_cents - old_cents) * 10_000) // old_cents
    return CapCheck(old_cents, new_cents, cap, citation or "", max_cents, increase)


# --- Budgets --------------------------------------------------------------------------------


def budget_monthly_cents(budget: Budget) -> int | None:
    """The budget's monthly {term} per home: its {term} income lines over
    the homes and twelve months, rounded up to the cent."""
    from ledger.budget_prep import paying_homes

    total = sum(
        line.annual_cents
        for line in budget.lines.all()
        if line.kind == LineKind.INCOME and line.income_source == IncomeSource.ASSESSMENTS
    )
    count = paying_homes(budget)
    if not total or not count:
        return None
    return -(-total // (count * 12))


def budget_check(budget: Budget) -> CapCheck:
    """Against the amount in effect in the budget's first month (the dues
    schedule, D149), not the rule's value alone."""
    from ledger import dues

    start = dues.budget_start(budget)
    # The amount adoption actually schedules (rounded to the rounding step,
    # BUG-003), measured from the lowest amount of the year before (BUG-002).
    new = dues.budget_amount(budget) or budget_monthly_cents(budget)
    return check(dues.cap_baseline(start), new)


def approval_for(budget: Budget, cap: CapCheck | None = None):
    """The linked owners' vote that holds for this budget's amounts now."""
    cap = cap or budget_check(budget)
    if not cap.over:
        return None
    return (
        AssessmentIncreaseApproval.objects.filter(
            budget=budget, old_cents=cap.old_cents, new_cents=cap.new_cents
        )
        .select_related("vote")
        .first()
    )


def adoption_problem(budget: Budget) -> str:
    """Why this budget may not be adopted under the cap ("" when it may)."""
    cap = budget_check(budget)
    if not cap.over or approval_for(budget, cap) is not None:
        return ""
    return cap.message + " Link the owners' vote approving it on the budget page first."


def refuse_over_cap(budget: Budget, *, actor, request=None) -> None:
    """Called by adoption: raises CapError (audited) over the cap without a vote."""
    problem = adoption_problem(budget)
    if problem:
        cap = budget_check(budget)
        record_event(
            "budget.increase_over_cap_refused",
            actor=actor,
            request=request,
            target=budget,
            outcome="denied",
            metadata={
                "budget_id": budget.pk,
                "old_cents": cap.old_cents,
                "new_cents": cap.new_cents,
                "cap_bp": cap.cap_bp,
            },
        )
        raise CapError(problem)


def _amount_named(text: str, cents: int) -> bool:
    from ledger.special_assessments import _amount_named as named

    return named(text, cents)


def vote_problem(vote, cap: CapCheck) -> str:
    """Why the owners' vote does not approve this increase ("" when it does)."""
    from governance import services as governance
    from ledger.special_assessments import _approving

    if vote.status != "closed":
        return "Link the owners' vote once it has closed."
    if vote.kind != "formal":
        return "Link a formal owners' vote (one per home); a poll approves nothing."
    question = " ".join(f"{vote.title} {vote.description}".split())
    if not _amount_named(question, cap.new_cents):
        return term_text(
            f"The linked vote must be on this increase: its question names the new monthly "
            f"{{term}} of {format_cents(cap.new_cents)}."
        )
    res = governance.results(vote)
    outcome = res["outcome"]
    if not outcome or not outcome["quorum_met"]:
        return "The linked vote did not reach its quorum, so it approves nothing."
    leader = max(res["rows"], key=lambda r: r["count"], default=None)
    if (
        not outcome["meets_threshold"]
        or leader is None
        or outcome["leading"] != leader["option"].label
        or not _approving(leader["option"].label)
    ):
        return "The owners did not approve this increase in the linked vote."
    return ""


def link_vote(budget: Budget, vote, *, actor, request=None) -> AssessmentIncreaseApproval:
    """Board: link the owners' vote approving this draft budget's increase."""
    require(actor, "budget.adopt")
    if budget.status != BudgetStatus.DRAFT:
        raise CapError("Link the owners' vote while the budget is a draft.")
    cap = budget_check(budget)
    if not cap.over:
        raise CapError("This budget is within the cap: no owners' vote is needed.")
    problem = vote_problem(vote, cap)
    if problem:
        raise CapError(problem)
    return record_approval(budget, vote, cap, actor=actor, request=request)


def record_approval(budget: Budget, vote, cap: CapCheck, *, actor, request=None):
    """Link the owners' approving vote for these amounts (append-only)."""
    approval = AssessmentIncreaseApproval.objects.create(
        budget=budget,
        vote=vote,
        old_cents=cap.old_cents,
        new_cents=cap.new_cents,
        cap_bp=cap.cap_bp,
        rule_citation=cap.citation[:200],
        recorded_by=actor,
    )
    record_event(
        "budget.increase_vote_linked",
        actor=actor,
        request=request,
        target=budget,
        metadata={
            "budget_id": budget.pk,
            "vote_id": vote.pk,
            "approval_id": approval.pk,
            "old_cents": cap.old_cents,
            "new_cents": cap.new_cents,
            "cap_bp": cap.cap_bp,
        },
    )
    return approval


def vote_choices() -> list:
    from governance.models import Vote

    return list(Vote.objects.filter(status="closed", kind="formal").order_by("-id")[:50])
