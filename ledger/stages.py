"""Stage tracker paths (D99) for the finance state machines that are not
core.workflow Workflows (their state derives from append-only decisions):
payment plans, disbursements and special assessments. States only."""

from core.workflow import outcome, stage, track


def _plan_state(plan) -> str:
    from ledger import payment_plans

    return payment_plans.status(plan)


def _plan_visited(plan) -> list[str]:
    from ledger import payment_plans
    from ledger.models_finance_gaps import PlanEventKind

    events = payment_plans._events(plan)
    out = ["proposed"]
    if PlanEventKind.APPROVED in events:
        out.append("active")
    return [*out, payment_plans.status(plan, events)]


PAYMENT_PLAN = track(
    "ledger.paymentplan",
    [
        stage("Proposed", "proposed", who="The board: approve or decline"),
        stage("Current", "active", who="The owner: pay each installment"),
        stage("Completed", "completed"),
    ],
    [
        outcome("Declined", "declined"),
        outcome("Defaulted", "defaulted"),
        outcome("Canceled", "cancelled"),
    ],
    state=_plan_state,
    visited=_plan_visited,
)


def _batch_state(batch) -> str:
    from ledger import disbursements as disb
    from ledger.models import DisbursementLine

    state = disb.batch_state(batch)
    if state.status != "approved":
        return state.status
    lines = DisbursementLine.objects.unscoped("stage tracker").filter(batch=batch)
    statuses = {disb.line_status(line, state) for line in lines}
    if "to_issue" in statuses:
        return "approved"
    if "issued" in statuses:
        return "issued"
    return "paid"


def _batch_visited(batch) -> list[str]:
    now = _batch_state(batch)
    path = ["awaiting", "approved", "issued", "paid"]
    if now in path:
        return path[: path.index(now) + 1]
    return ["awaiting", now]


DISBURSEMENT = track(
    "ledger.disbursementbatch",
    [
        stage("Proposed", "awaiting", who="The board: approve or decline"),
        stage("Approved", "approved", who="The manager or a board member: write the checks"),
        stage(
            "Checks issued",
            "issued",
            who="The manager or a board member: mark each check cleared",
        ),
        stage("Paid out", "paid"),
    ],
    [outcome("Declined", "declined")],
    state=_batch_state,
    visited=_batch_visited,
)


def _assessment_state(sa) -> str:
    from ledger import special_assessments as sas

    if sas.cancelled_from(sa) is not None:
        return "cancelled"
    posted = len(sas._posted_numbers(sa))
    if posted == 0:
        return "levied"
    return "billed" if posted >= sa.installments else "billing"


def _next_installment(sa):
    from ledger import special_assessments as sas
    from ledger.models_finance_gaps import SpecialAssessmentInstallment

    posted = sas._posted_numbers(sa)
    nxt = (
        SpecialAssessmentInstallment.objects.filter(assessment=sa)
        .exclude(number__in=posted)
        .order_by("number")
        .first()
    )
    return nxt.due_on if nxt else None


SPECIAL_ASSESSMENT = track(
    "ledger.specialassessment",
    [
        stage("Levied", "levied", who="Automatic: the first installment is charged"),
        stage("Installments charged", "billing", who="Automatic: the next installment is charged"),
        stage("All installments charged", "billed"),
    ],
    [outcome("Canceled", "cancelled")],
    state=_assessment_state,
    due=_next_installment,
)


# WD-BOARD-038: a budget from draft to the owners' notice, with what comes next.
# The status is Draft or Adopted; the stage between comes from the board
# agenda (an open item for this budget) and the adopted notice's date.
def _budget_state(budget) -> str:
    if budget.status == "adopted":
        return "notified" if budget.adopted_notice_sent_at else "adopted"
    from governance.models_agenda import OPEN_STATES, AgendaItem

    on_agenda = (
        AgendaItem.objects.unscoped("budget stage")
        .filter(source_key="budget", source_id=budget.pk, state__in=OPEN_STATES)
        .exists()
    )
    return "board" if on_agenda else "draft"


def _budget_visited(budget) -> list[str]:
    path = ["draft", "board", "adopted", "notified"]
    return path[: path.index(_budget_state(budget)) + 1]


BUDGET = track(
    "ledger.budget",
    [
        stage(
            "Draft",
            "draft",
            who=(
                "The treasurer or manager: finish the lines, send the proposed budget to "
                "owners, then send it for board approval"
            ),
        ),
        stage("Board approval", "board", who="The board: approve it on the board agenda"),
        stage(
            "Adopted",
            "adopted",
            who="The treasurer or manager: send owners the adopted budget and dues notice",
        ),
        stage("Owners notified", "notified"),
    ],
    state=_budget_state,
    visited=_budget_visited,
)
