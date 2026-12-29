"""Finance overview (D89): one card per finance component the person may
open, with its feature on, each with a one-line status, its own waiting
count and a link.

In plain words (0.54.0): the page reads as four questions first, each with a
short sentence and figures that link to their detail page: In the bank (the
bank-account tiles, ``ledger.bank_position``), What owners owe us, What we
owe and How the year is going (the adopted budget so far, ``owner_finance.
budget_vs_actual_ytd``, with the working of the result). The other cards
follow under Keeping the books and Plans, year end and tax. Every card of
0.53.0 is still on the page (the Annual Board Letter moved to Board tools).

The counts are the same My items counts that make up the menu bubbles
(core.my_items.nav_counts), so the overview's bubble always equals the sum
of its cards' numbers. Figures come from cheap existing queries, one or two
per card at most, never one per home. Read-only: nothing here changes a
record.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils import timezone

from core import features, policy


def _n(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


# --- Figures: one line each, from existing models and services -----------------------


def _owner_accounts(ctx) -> str:
    from core.templatetags.portal import cents

    bal = ctx.balances()
    owed = sum(v for v in bal.values() if v > 0)
    behind = sum(1 for v in bal.values() if v > 0)
    if not owed:
        return "Every home is paid up."
    return f"{cents(owed)} owed by {_n(behind, 'home')}."


def _collections(ctx) -> str:
    from ledger.models import CollectionCase

    n = CollectionCase.objects.for_user(ctx.user).exclude(state="closed").count()
    return f"{_n(n, 'open case')}." if n else "No open collection cases."


def _opening_import(ctx) -> str:
    """G4: whether the opening balances are loaded."""
    from ledger import opening_import

    if opening_import.pending() is not None:
        return "Waiting for a second board member to post them."
    homes = len(opening_import.loaded_lot_ids())  # not reversed (release stand-in SIR-507)
    if not homes:
        return "Not loaded yet: check the opening balances file, then send it."
    return f"Loaded for {homes} home{'s' if homes != 1 else ''}."


def _opening_statements(ctx) -> str:
    """Go-live (D169): how many accounts have their opening statement."""
    from ledger import opening_statements

    st = opening_statements.status()
    if not st["sent"]:
        return "Not sent yet: preview and send each owner's first statement."
    text = f"Sent for {st['sent']} of {st['total']} accounts."
    if st["email_failed"]:
        n = st["email_failed"]
        text += f" Email failed for {n} account{'s' if n != 1 else ''}: send again."
    return text


def _double_payments(ctx) -> str:
    """Go-live (D169): owners who may have paid twice in the first 60 days."""
    from ledger import double_payments

    if double_payments.window() is None:
        return "Checked for the 60 days after the books start."
    n = len(double_payments.flags())
    return f"Possible double payments ({n})." if n else "No possible double payments."


def _invoices(ctx) -> str:
    from operations.models import Invoice

    waiting = Invoice.objects.filter(state="pending_approval").count()
    unpaid = Invoice.objects.filter(state="approved").count()
    return f"{waiting} awaiting approval · {unpaid} approved, not yet paid."


def _online_payments(ctx) -> str:
    from payments.services import online_payments_enabled

    if online_payments_enabled(ctx.request):
        return "Owners can pay online."
    return "Not taking payments yet: the Stripe key is set on the server."


def _disbursements(ctx) -> str:
    from ledger.models import DisbursementBatch

    n = DisbursementBatch.objects.count()
    return f"{_n(n, 'disbursement')} recorded." if n else "No disbursements yet."


def _resales(ctx) -> str:
    from ledger.models import ResaleRequest

    n = (
        ResaleRequest.objects.for_user(ctx.user)
        .filter(state__in=["submitted", "in_progress"])
        .count()
    )
    return f"{_n(n, 'request')} being prepared." if n else "No requests in progress."


def _accounting(ctx) -> str:
    from ledger.models import BankReconciliation

    last = BankReconciliation.objects.order_by("-statement_date", "-id").first()
    if last is None:
        return "No bank reconciliation recorded yet."
    return f"Last reconciled to the statement of {last.statement_date:%b %-d, %Y}."


def _bank_counts() -> tuple[int, int]:
    """(bank feed connections, bank accounts set up in the books): one bank
    status for every card, so the feed and the books never contradict each
    other on the same page (WT-004)."""
    from ledger.books.models import BankAccountSetup
    from ledger.models import BankConnection

    return (
        BankConnection.objects.filter(status="active").count(),
        BankAccountSetup.objects.count(),
    )


def _bank_feed(ctx) -> str:
    feed, books = _bank_counts()
    if not feed:
        return "No bank account connected."
    if not books:
        return (
            f"{_n(feed, 'bank account')} connected, not yet set up in the books: "
            "add it on Bank accounts and funds."
        )
    return f"{_n(feed, 'bank account')} connected; {_n(books, 'bank account')} in the books."


def _budgets(ctx) -> str:
    from ledger.models import Budget

    budget = Budget.objects.order_by("-fiscal_year").first()
    if budget is None:
        return "No budget yet."
    return f"FY{budget.fiscal_year}: {budget.get_status_display().lower()}."


def _reserve_plan(ctx) -> str:
    from ledger.models import ReserveStudySnapshot

    snap = ReserveStudySnapshot.objects.order_by("-adopted_on", "-id").first()
    if snap is None:
        return "No plan adopted yet."
    # D147: the plan's figure at adoption, named so; today's is on the plan.
    funded = "" if snap.percent_funded is None else f", {snap.percent_funded}% funded at adoption"
    return f"Adopted {snap.adopted_on:%b %-d, %Y}{funded}."


def _investments(ctx) -> str:
    from core.money import format_cents
    from ledger import investments

    held = [r for r in investments.rows(ctx.today) if r.open]
    if not held:
        return "None held."
    soon = investments.maturing(ctx.today)
    total = format_cents(sum(r.principal for r in held))
    text = f"{_n(len(held), 'holding')}, {total}"
    if soon:
        text += f"; {_n(len(soon), 'maturity', 'maturities')} soon"
    return text + "."


def _historic(ctx) -> str:
    from ledger.historic import services
    from ledger.historic.models import HistoricBatch

    last = services.last_month()
    pending = services.pending_corrections().count()
    batch = HistoricBatch.objects.order_by("-committed_at", "-id").first()
    if last is None and batch is None:
        return "Bring in the figures from before the portal (management company reports)."
    parts = [f"History to {last:%B %Y}, unaudited" if last else "No monthly figures yet"]
    if batch is not None:
        new = int((batch.counts or {}).get("new") or 0)
        parts.append(
            f"last import {timezone.localtime(batch.committed_at):%b %-d, %Y} "
            f"({batch.period_start} to {batch.period_end}, {_n(new, 'new row')})"
        )
    if pending:
        parts.append(f"{_n(pending, 'correction')} to decide")
    return "; ".join(parts) + "."


def _insights(ctx) -> str:
    return "Trends: budget through the year, collections, reserve path, year over year."


def _reports(ctx) -> str:
    from reports.registry import REPORTS

    return f"{_n(len(REPORTS), 'report')}, each as a page, CSV or PDF."


def _month(key: str) -> str:
    year, month = key.split("-")[:2]
    return datetime.date(int(year), int(month), 1).strftime("%B %Y")


def _books_close(ctx) -> str:
    from ledger.books import close, periods

    if not close.books_in_use():
        return "The books are not set up yet: add the bank account on Bank accounts and funds."
    last = periods.last_closed_month()
    closed = f"Closed through {_month(last)}" if last else "No month closed yet"
    exceptions = sum(r.blocking for r in close.open_runs())
    return f"{closed} · {_n(exceptions, 'open exception')}."


def _financial_statements(ctx) -> str:
    from ledger.books import close, periods

    last = periods.last_closed_month() if close.books_in_use() else None
    if last:
        return f"Final figures through {_month(last)}; later months are marked not closed."
    return "Balance sheet by fund, income and expenses, budget against actual."


def _books_accounts(ctx) -> str:
    feed, books = _bank_counts()
    if books:
        return f"{_n(books, 'bank account')} in the books."
    if feed:
        return (
            f"The bank feed has {_n(feed, 'account')} connected; set it up here so the books "
            "and the close use it."
        )
    return "No bank account in the books yet."


def _books_coding(ctx) -> str:
    from ledger.books import coding

    n = len(coding.active_rules())
    return f"{_n(n, 'rule')} coding bank lines by themselves." if n else "No coding rules yet."


def _year_end(ctx) -> str:
    from ledger.books.models import YearEndPackage

    pkg = YearEndPackage.objects.order_by("-fiscal_year", "-id").first()
    if pkg is None:
        return "No year-end package built yet."
    return f"Latest: fiscal year {pkg.fiscal_year}{' (year closed)' if pkg.year_closed else ''}."


def _tax(ctx) -> str:
    """Finance review U12: the next 1120-H due date, never a passed one. From
    Recurring deadlines when the filing is there (filed, overdue or due);
    otherwise the first due date still ahead."""
    from ledger.books import periods, tax
    from operations.models import ComplianceItem

    form = tax.chosen_form()  # Aikido PR 186: the board's recorded form
    item = (
        ComplianceItem.objects.unscoped("tax: compliance items")
        .filter(title=tax.DEADLINES[0][0], active=True)
        .first()
    )
    if item is not None:
        if item.due_on < ctx.today:
            return f"{form} was due {item.due_on:%b %-d, %Y}: not marked filed."
        if item.last_done_on:
            return (
                f"{form} filed {item.last_done_on:%b %-d, %Y}; next due {item.due_on:%b %-d, %Y}."
            )
        return f"{form} due {item.due_on:%b %-d, %Y}."
    year = periods.fiscal_year_of(ctx.today) - 1
    if tax.filing_due(year) < ctx.today:
        year += 1
    return f"{form} for fiscal year {year} due {tax.filing_due(year):%b %-d, %Y}."


def _special_assessments(ctx) -> str:
    from ledger.models import SpecialAssessment

    n = SpecialAssessment.objects.count()
    return f"{_n(n, 'special assessment')} levied." if n else "None levied."


def _payment_plans(ctx) -> str:
    from ledger.models import PaymentPlan

    n = PaymentPlan.objects.for_user(ctx.user).count()
    return f"{_n(n, 'plan')} on record." if n else "No payment plans yet."


def _interest(ctx) -> str:
    from ledger import interest

    policy = interest.current_policy()
    if not policy.rate_bp:
        return "No rate recorded: nothing is charged."
    if policy.problem:
        return f"Nothing is charged. {policy.problem}"
    return f"{interest.monthly_rate_text(policy.rate_bp)}% a month on balances past due."


def _fees(ctx) -> str:
    # No count here: the schedule reads a dozen settings, too many for a
    # card (test_overview_queries_are_bounded); the page itself counts them.
    return "Every charge an owner can be asked to pay, each with its rule and account."


def _cashflow(ctx) -> str:
    return "The next 12 months of operating and reserve cash, with what-ifs."


def _reimbursements(ctx) -> str:
    from operations.models_payouts import ReimbursementClaim

    n = ReimbursementClaim.objects.for_user(ctx.user).count()
    return f"{_n(n, 'claim')} on record." if n else "No claims yet."


def _vendor_checks(ctx) -> str:
    from operations.models_payouts import VendorCheck

    n = VendorCheck.objects.count()
    return f"{_n(n, 'check')} in the register." if n else "No checks written yet."


def _capital_projects(ctx) -> str:
    from operations.models_options import CapitalProject

    n = CapitalProject.objects.exclude(state__in=["completed", "cancelled"]).count()
    return f"{_n(n, 'project')} planned or under way." if n else "No open projects."


def _insurance_claims(ctx) -> str:
    from operations.models_options import InsuranceClaim

    n = InsuranceClaim.objects.exclude(state__in=["closed", "denied", "paid"]).count()
    return f"{_n(n, 'open claim')}." if n else "No open claims."


def _anomalies(ctx) -> str:
    from ledger.anomalies import overview_line

    return overview_line(ctx.user)


def _audit_export(ctx) -> str:
    from ledger.models import AuditExport

    last = AuditExport.objects.first()
    if last is None:
        return "Any period, for the accountant or auditor."
    return f"Last asked for {last.label}."


def _bank_signers(ctx) -> str:
    from ledger import signers

    left = signers.off_board_signers()
    if left:
        return f"{_n(len(left), 'signer')} left the board: update the bank."
    n = sum(len(v) for v in signers.current().values())
    return f"{_n(n, 'signer')} on the bank accounts." if n else "No signers recorded yet."


def _service_costs(ctx) -> str:
    return "Texts, email, hosting and the rest, by month."


def _duties(ctx) -> str:
    return "Who can enter, approve, sign and reconcile."


@dataclass(frozen=True)
class Card:
    group: str
    label: str  # the page's <h1> (or the section's heading, with an anchor)
    url_name: str
    icon: str
    permission: str
    figure: object  # callable(ctx) -> str
    # My items sidebar keys whose items wait on this page.
    counts: tuple[str, ...] = field(default=())
    # A section of a page rather than a page of its own (Year-end package).
    anchor: str = ""


# The page's sections, in this order (0.54.0): the four plain questions,
# then the rest of the finance pages.
IN_BANK, OWED_TO_US, WE_OWE, YEAR, BOOKS, PLANS = (
    "In the bank",
    "What owners owe us",
    "What we owe",
    "How the year is going",
    "Keeping the books",
    "Plans, year end and tax",
)
GROUPS = (IN_BANK, OWED_TO_US, WE_OWE, YEAR, BOOKS, PLANS)
# One plain sentence under each heading.
INTROS = {
    IN_BANK: "What the bank last told us, next to our own books.",
    OWED_TO_US: "Dues and charges owners have not paid yet, and money they paid ahead.",
    WE_OWE: "Bills and pay-backs the association still has to pay.",
    YEAR: "Money in and money out so far this year, against the budget.",
    BOOKS: "The monthly close, how bank lines are sorted, and the daily checks.",
    PLANS: "Saving for the future, projects, insurance, and the year-end papers.",
}

# The accounting word for a section, in brackets after its plain heading
# (b068, WD-BOARD-005: plain words first, the term the accountant uses second).
TERMS = {
    OWED_TO_US: "receivables",
    WE_OWE: "payables",
    YEAR: "budget against actual",
    BOOKS: "bookkeeping",
}
# One plain line per card on when a volunteer needs the page (b068,
# WD-BOARD-005, WP-BOARD-019), keyed by URL name and anchor; a new card adds
# its line (ledger/tests test_every_finance_card_says_when_it_is_needed).
WHEN = {
    "books_accounts": "When you want each bank account's balance and which fund it belongs to.",
    "bank_feed": "When the bank's own lines need checking or sorting.",
    "accounting": "When the books and the bank statement must agree (reconciling).",
    "ledger_home": "When one home's charges or payments need a look or a correction.",
    "collections": "When a home is far behind and letters or next steps are due.",
    "payment_plans": "When an owner asks to pay what they owe in installments.",
    "special_assessments": "When the owners must pay a one-time extra charge.",
    "online_payments": "When an online or automatic payment failed or needs a review.",
    "interest": "When overdue balances should be charged interest.",
    "fees_and_fines": "When you want every fee owners can be charged, its rule and its account.",
    "opening_statements": "Once, when the portal starts: the first statement to every home.",
    "ledger_opening_import": "Once, at hand-over: each home's opening balance.",
    "double_payments": "When an owner may have paid the same charge twice.",
    "resales": "When a home is being sold and the buyer needs a certificate.",
    "invoices": "When a vendor's bill comes in and must be approved before it is paid.",
    "reimbursements": "When a volunteer paid for something and should be paid back.",
    "vendor_checks": "When a paper check to a vendor is written, signed or mailed.",
    "service_costs": "When you want to see what texts, email, hosting and mailing cost.",
    "disbursements": "When money goes out to many homes at once, such as refunds.",
    "budgets": "When next year's budget is drafted, or this year's is checked.",
    "financial_statements": "When the board or owners need the official monthly reports.",
    "cashflow": "When you want to know if there is enough cash for the coming months.",
    "finance_insights": "When you want trends: spending by category and year by year.",
    "reports": "When someone asks for a list or a total: who owes, what was paid.",
    "books_close": "Once a month: check the month and lock it so it stays as reported.",
    "books_coding": "When bank lines need a category, or a rule to sort them.",
    "anomalies": "When the daily checks found something unusual to look at.",
    "bank_signers": "When someone joins or leaves the bank's list of signers.",
    "finance_duties": "When you want to know who may enter, approve, sign or check money.",
    "historic_import": "When older years' figures are brought in from the old system.",
    "reserve_plan": "When planning how much to save for big repairs (the reserves).",
    "investments": "When reserve money is put in CDs or other savings.",
    "capital_projects": "When a big repair or project is planned and paid for.",
    "insurance_claims": "When something is damaged and a claim is made.",
    "financial_statements#package": "Once a year: the papers for the accountant or auditor.",
    "tax_worksheet": "Once a year: the association's tax return figures.",
    "audit_exports": "When the auditor asks for the books in one download.",
}

# Every finance component. A later component adds a card here (and, without a
# menu entry of its own, its URL name to navigation.SUBPAGES["finance_overview"]).
CARDS: tuple[Card, ...] = (
    # In the bank
    Card(
        IN_BANK,
        "Bank accounts and funds",
        "books_accounts",
        "wallet",
        "books.view",
        _books_accounts,
        ("books_accounts",),
    ),
    Card(
        IN_BANK, "Bank feed", "bank_feed", "activity", "bank_feed.view", _bank_feed, ("bank_feed",)
    ),
    Card(
        IN_BANK,
        "Accounting",
        "accounting",
        "calculator",
        "finance.view",
        _accounting,
        ("accounting",),
    ),
    # What owners owe us
    Card(
        OWED_TO_US,
        "Owner accounts",
        "ledger_home",
        "wallet",
        "finance.view",
        _owner_accounts,
        ("ledger_home",),
    ),
    Card(
        OWED_TO_US,
        "Collections",
        "collections",
        "coins",
        "finance.view",
        _collections,
        ("collections",),
    ),
    Card(
        OWED_TO_US,
        "Payment plans",
        "payment_plans",
        "clock",
        "finance.view",
        _payment_plans,
        ("payment_plans",),
    ),
    Card(
        OWED_TO_US,
        "Special assessments",
        "special_assessments",
        "dollar",
        "special_assessment.view",
        _special_assessments,
        ("special_assessments",),
    ),
    # Online payments holds the automatic payment reviews and failures (D47, D74).
    Card(
        OWED_TO_US,
        "Online payments",
        "online_payments",
        "wallet",
        "payments.manage",
        _online_payments,
        ("online_payments",),
    ),
    # D-FEES (owner 2026-12-17): every owner charge in one schedule.
    Card(OWED_TO_US, "Fees and fines", "fees_and_fines", "coins", "finance.view", _fees),
    Card(
        OWED_TO_US,
        "Interest on overdue balances",
        "interest",
        "dollar",
        "finance.view",
        _interest,
        ("interest",),
    ),
    # G4 (go-live plan): each home's opening balance.
    Card(
        OWED_TO_US,
        "Opening balances",
        "ledger_opening_import",
        "download",
        "ledger.credit_owner",
        _opening_import,
    ),
    # Go-live (D169): the opening statement run and the double-payment check.
    Card(
        OWED_TO_US,
        "Opening statements",
        "opening_statements",
        "send",
        "statements.opening_send",
        _opening_statements,
        ("opening_statements",),
    ),
    Card(
        OWED_TO_US,
        "Possible double payments",
        "double_payments",
        "alert",
        "payments.double_check",
        _double_payments,
        ("double_payments",),
    ),
    Card(
        OWED_TO_US,
        "Resale certificates",
        "resales",
        "file",
        "resale.manage",
        _resales,
        ("resales",),
    ),
    # What we owe
    Card(WE_OWE, "Invoices", "invoices", "receipt", "finance.view", _invoices, ("invoices",)),
    Card(
        WE_OWE,
        "Reimbursements",
        "reimbursements",
        "receipt",
        "reimbursement.view_all",
        _reimbursements,
        ("reimbursements",),
    ),
    Card(
        WE_OWE,
        "Checks",
        "vendor_checks",
        "receipt",
        "vendor_check.view",
        _vendor_checks,
        ("vendor_checks",),
    ),
    Card(
        WE_OWE,
        "Disbursements",
        "disbursements",
        "dollar",
        "disbursement.view",
        _disbursements,
        ("disbursements",),
    ),
    # D-SERVICE-COSTS (owner 2026-12-22): figures only, never an entry in the books.
    Card(
        WE_OWE,
        "Outside service costs",
        "service_costs",
        "chart",
        "system.service_costs",
        _service_costs,
        (),
    ),
    # Vendors is under Property & vendors, not here too (owner 2026-12-02: one
    # menu place per page).
    # How the year is going
    Card(YEAR, "Budgets", "budgets", "chart", "finance.view", _budgets, ("budgets",)),
    Card(
        YEAR,
        "Financial statements",
        "financial_statements",
        "chart",
        "statements.view",
        _financial_statements,
        ("financial_statements",),
    ),
    Card(
        YEAR,
        "Cash-flow forecast",
        "cashflow",
        "chart",
        "finance.view",
        _cashflow,
        ("cashflow",),
    ),
    Card(
        YEAR,
        "Finance insights",
        "finance_insights",
        "chart",
        "insights.view",
        _insights,
        (),
    ),
    Card(YEAR, "Reports", "reports", "chart", "reports.view", _reports, ("reports",)),
    # Keeping the books
    Card(
        BOOKS,
        "Month and year close",
        "books_close",
        "check-circle",
        "books.view",
        _books_close,
        ("books_close",),
    ),
    Card(
        BOOKS,
        "Bank categories and rules",
        "books_coding",
        "list",
        "books.view",
        _books_coding,
        ("books_coding",),
    ),
    # D106: the daily financial checks.
    Card(
        BOOKS,
        "Anomaly checks",
        "anomalies",
        "alert",
        "anomaly.view",
        _anomalies,
        ("anomalies",),
    ),
    # 0.55.0: financial controls.
    Card(
        BOOKS,
        "Bank signers",
        "bank_signers",
        "shield",
        "signers.view",
        _bank_signers,
        (),
    ),
    Card(
        BOOKS,
        "Duties and controls",
        "finance_duties",
        "users",
        "controls.view",
        _duties,
        (),
    ),
    Card(
        BOOKS,
        "Historic data",
        "historic_import",
        "clock",
        "historic.view",
        _historic,
        ("historic_import",),
    ),
    # Plans, year end and tax
    Card(
        PLANS,
        "Reserve plan",
        "reserve_plan",
        "chart",
        "reserves.view",
        _reserve_plan,
        ("reserve_plan",),
    ),
    # Investments (0.54.0): the association's CDs, Treasuries, money market
    # and brokerage holdings, each in a fund.
    Card(
        PLANS,
        "Investments",
        "investments",
        "chart",
        "investments.view",
        _investments,
        ("investments",),
    ),
    Card(
        PLANS,
        "Capital projects",
        "capital_projects",
        "layers",
        "capital_project.view",
        _capital_projects,
        ("capital_projects",),
    ),
    Card(
        PLANS,
        "Insurance claims",
        "insurance_claims",
        "shield",
        "insurance.view",
        _insurance_claims,
        ("insurance_claims",),
    ),
    Card(
        PLANS,
        "Year-end package",
        "financial_statements",
        "file",
        "books.package",
        _year_end,
        (),
        anchor="#package",
    ),
    Card(PLANS, "Tax worksheet", "tax_worksheet", "file", "tax.view", _tax, ("tax_worksheet",)),
    # D105: the on-demand audit export.
    Card(
        PLANS,
        "Audit export",
        "audit_exports",
        "download",
        "books.audit_export",
        _audit_export,
        (),
    ),
)
URL_NAMES = tuple(dict.fromkeys(c.url_name for c in CARDS))


def open_cards(groups: frozenset[str], request=None) -> list[Card]:
    """The cards this person may open, with their features on."""
    return [
        c
        for c in CARDS
        if policy.PERMISSIONS[c.permission] & groups
        and features.url_name_enabled(c.url_name, request)
    ]


def menu_sections() -> dict[str, str]:
    """URL name -> the menu section holding its own entry (Finance's own
    entries other than the overview read "Finance")."""
    from core import navigation

    return {
        name: title
        for title, items in navigation.SECTIONS
        for _label, name, _icon, _perm in items
        if title and name != "finance_overview"
    }


def card_count(card: Card, counts: dict[str, int]) -> int:
    return sum(counts.get(name, 0) for name in card.counts)


class _Context:
    def __init__(self, request):
        self.request = request
        self.user = request.user
        self.today = timezone.localdate()
        self._balances = None
        self._account_balances = None

    def balances(self):
        if self._balances is None:
            self._balances = {}
            for home, cents_ in self.account_balances():
                self._balances[home] = self._balances.get(home, 0) + cents_
        return self._balances

    def account_balances(self) -> list[tuple[int, int]]:
        """(home, balance) of every ownership account, and of what is on no account."""
        if self._account_balances is None:
            from ledger.services import balances_by_account

            self._account_balances = balances_by_account()
        return self._account_balances


def build(request) -> dict:
    """The overview page's data: the sections in order, each with its plain
    sentence, its figures (each linking to its detail page) and its cards."""
    from core.my_items import nav_counts

    groups = policy.roles_for(request.user).groups
    counts = nav_counts(request.user, request)
    ctx = _Context(request)
    cards = open_cards(groups, request)
    in_menu = menu_sections()
    rows = []
    for card in cards:
        rows.append(
            {
                "group": card.group,
                "label": card.label,
                "url": reverse(card.url_name) + card.anchor,
                "icon": card.icon,
                "status": card.figure(ctx),
                "when": WHEN.get(card.url_name + card.anchor, ""),
                "count": card_count(card, counts),
                # A card whose page has its own menu entry says so: it is a
                # shortcut, not a second place (WT-002, WT-003, D100).
                "menu_section": in_menu.get(card.url_name, ""),
            }
        )
    from ledger import bank_position

    bank = bank_position.accounts(request)
    fund = _fund_strip(request)
    reserve_tile = _reserve_minimum_tile(request)
    summaries = {
        IN_BANK: _in_bank_summary(bank, fund, reserve_tile, request),
        OWED_TO_US: _owed_to_us(ctx),
        WE_OWE: _we_owe(ctx),
        YEAR: _year_so_far(ctx),
    }
    sections = []
    for g in GROUPS:
        mine = [r for r in rows if r["group"] == g]
        summary = summaries.get(g) or {}
        if not mine and not summary.get("tiles") and g != IN_BANK:
            continue
        if g == IN_BANK and not (mine or bank or fund["funds"] or reserve_tile):
            continue
        sections.append(
            {
                "title": g,
                "key": g.lower().replace(",", "").replace(" ", "-"),
                "intro": INTROS[g],
                "term": TERMS.get(g, ""),
                "sentence": summary.get("sentence", ""),
                "tiles": summary.get("tiles", []),
                "working": summary.get("working"),
                "cards": mine,
                "is_bank": g == IN_BANK,
            }
        )
    # The layout (owner 2026-11-30, "all over the place"): every section's
    # figures share one row of equal columns (1-4 across, three per row past
    # four), so no figure sits alone at a third of the width.
    for sec in sections:
        n = len(sec["tiles"]) + (1 if sec["working"] else 0)
        if sec["is_bank"]:
            n += len(fund_cards(fund, bank)["cards"])
        sec["figure_count"] = n
        sec["fig_cols"] = n if n <= 4 else (4 if n % 4 == 0 else 3)
    for sec in sections:
        sec["waiting"] = sum(c["count"] for c in sec["cards"])
    # "Find a page" (issue 695): each page once, by name.
    found = {c["label"]: c for sec in sections for c in sec["cards"]}
    return {
        "find_pages": [found[label] for label in sorted(found, key=str.lower)],
        "decide": decide_this_month(request, cards),
        "we_owe_shown": any(sec["title"] == WE_OWE for sec in sections),
        **fund,
        # The owner: "show the amount in the bank accounts here" (0.53); by
        # purpose, one card per fund (2026-12-02).
        "bank": bank,
        "in_bank": fund_cards(fund, bank),
        # Investments under the bank tiles (0.54.0): totals per fund.
        "invested": _invested_tile(request),
        "groups": sections,
        "tiles": [t for sec in sections for t in sec["tiles"]],
        "waiting": sum(r["count"] for r in rows),
        "today": timezone.localdate(),
    }


# WD-BOARD-006 (0.68.0): the page leads with what needs a decision this month.
DECIDE_LIMIT = 5


def decide_this_month(request, cards) -> dict:
    """The finance items waiting on this person (the same My items that make
    up the cards' counts) that are overdue, due by the end of this month or
    waiting with no date, most urgent first (core.my_items.priority); at most
    DECIDE_LIMIT of them, with how many there are in all."""
    import calendar

    from core import my_items

    navs = {name for card in cards for name in card.counts}
    items = my_items.on_side(my_items.items_for_request(request), my_items.view_side(request))
    today = timezone.localdate()
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    due = [i for i in items if i.nav in navs and (i.due is None or i.due <= month_end)]
    due.sort(key=my_items.priority)
    return {
        "items": due[:DECIDE_LIMIT],
        "total": len(due),
        "more": max(len(due) - DECIDE_LIMIT, 0),
        "month": today.strftime("%B"),
    }


def _in_bank_summary(bank, fund, reserve_tile, request) -> dict:
    """In the bank: the tiles of ``bank_position`` (drawn by the template),
    the fund strip and the reserve against its minimum; one sentence."""
    from core.templatetags.portal import cents

    rows = (bank or {}).get("accounts") or []
    known = [a for a in rows if a["bank"]]
    every_from_bank = bool(known) and all(a["from_bank"] for a in known)
    if bank and bank.get("total"):
        total = cents(bank["total"]["cents"])
        sentence = (
            f"The bank reports {total} across our accounts."
            if every_from_bank
            else f"{total} across our accounts, each from its newest figure."
        )
    elif rows:
        if known and every_from_bank:
            sentence = f"The bank reports {cents(known[0]['bank'].cents)} in {known[0]['name']}."
        elif known:
            sentence = (
                f"{cents(known[0]['bank'].cents)} in {known[0]['name']}: {known[0]['bank_label']}."
            )
        else:
            sentence = "No balance from the bank yet: connect the feed or import a statement."
    elif policy.can(request.user, "books.view") and features.enabled("books", request):
        sentence = "No bank account is set up in the books yet."
    else:
        sentence = ""
    return {"sentence": sentence, "tiles": reserve_tile}


def _owed_to_us(ctx) -> dict:
    """What owners owe us: unpaid balances, money paid ahead, collections."""
    from core.templatetags.portal import cents

    if not policy.can(ctx.user, "finance.view"):
        return {}
    from ledger.models import CollectionCase

    # By account: a former owner's credit never hides what the buyers owe.
    bal = ctx.account_balances()
    owed = sum(cents_ for _home, cents_ in bal if cents_ > 0)
    behind = len({home for home, cents_ in bal if cents_ > 0})
    ahead = -sum(cents_ for _home, cents_ in bal if cents_ < 0)
    ahead_homes = len({home for home, cents_ in bal if cents_ < 0})
    cases = CollectionCase.objects.for_user(ctx.user).exclude(state="closed").count()
    if owed:
        sentence = f"Owners owe {cents(owed)} across {_n(behind, 'home')}."
    else:
        sentence = "Every home is paid up."
    if cases:
        sentence += f" {_n(cases, 'home is', 'homes are')} with collections."
    return {
        "sentence": sentence,
        "tiles": [
            {
                "label": "Owed by owners",
                "value": cents(owed),
                "hint": f"Unpaid by {_n(behind, 'home')}" if behind else "Nothing unpaid",
                "url": reverse("ledger_home"),
            },
            {
                "label": "Paid ahead by owners",
                "value": cents(ahead),
                "hint": (
                    f"Prepayment credits of {_n(ahead_homes, 'home')}"
                    if ahead_homes
                    else "Prepayment credits: none"
                ),
                "url": reverse("ledger_home"),
            },
            {
                "label": "In collections",
                "value": str(cases),
                "hint": "Open collection cases",
                "url": reverse("collections"),
            },
        ],
    }


def approved_unpaid() -> list[tuple[int, int | None]]:
    """Approved bills not yet paid in full: (cents left, reimbursement id or
    None) each, in one query. What we owe on the Finance overview and the
    dashboard's Money at a glance ("bills to pay") read it."""
    from django.db.models import F, Sum, Value
    from django.db.models.functions import Coalesce

    from operations.models import Invoice

    approved = (
        Invoice.objects.filter(state="approved")
        .annotate(paid=Coalesce(Sum("payments__amount_cents"), Value(0)))
        .annotate(left=F("amount_cents") - F("paid"))
        .filter(left__gt=0)
    )
    return list(approved.values_list("left", "reimbursement__id"))


def bills_to_pay() -> tuple[int, int]:
    """The "Bills to pay" tile: approved bills (not pay-backs) not yet paid,
    as (cents, how many)."""
    bills = [left for left, claim in approved_unpaid() if claim is None]
    return sum(bills), len(bills)


def _we_owe(ctx) -> dict:
    """What we owe: approved bills not yet paid (the payables), pay-backs
    approved and not yet paid, and bills still waiting for approval. Two
    queries, never one per bill."""
    from django.db.models import Count, Sum, Value
    from django.db.models.functions import Coalesce

    from core.templatetags.portal import cents
    from operations.models import Invoice

    if not policy.can(ctx.user, "finance.view"):
        return {}
    bills = approved_unpaid()
    to_pay = sum(left for left, claim in bills if claim is None)
    to_pay_n = sum(1 for _left, claim in bills if claim is None)
    payback = sum(left for left, claim in bills if claim is not None)
    payback_n = sum(1 for _left, claim in bills if claim is not None)
    waiting = Invoice.objects.filter(state="pending_approval").aggregate(
        n=Count("id"), s=Coalesce(Sum("amount_cents"), Value(0))
    )
    total = to_pay + payback
    sentence = (
        f"In all we owe {cents(total)}: {cents(to_pay)} in approved bills"
        + (f" and {cents(payback)} to pay back to people who paid for us" if payback else "")
        + "."
        if total
        else "Every approved bill is paid."
    )
    if waiting["n"]:
        sentence += (
            f" {_n(waiting['n'], 'bill')} of {cents(waiting['s'])} "
            f"{'waits' if waiting['n'] == 1 else 'wait'} for approval."
        )
    tiles = [
        {
            "label": "Bills to pay",
            "value": cents(to_pay),
            "hint": f"{_n(to_pay_n, 'approved bill')} not yet paid",
            "url": reverse("invoices") + "?state=approved",
        },
        {
            "label": "Bills waiting for approval",
            "value": cents(waiting["s"]),
            "hint": _n(waiting["n"], "bill"),
            "url": reverse("invoices") + "?state=pending_approval",
        },
    ]
    if features.url_name_enabled("reimbursements", ctx.request) and policy.can(
        ctx.user, "reimbursement.view_all"
    ):
        tiles.append(
            {
                "label": "To pay back",
                "value": cents(payback),
                "hint": f"{_n(payback_n, 'approved reimbursement')} not yet paid",
                "url": reverse("reimbursements"),
            }
        )
    return {"sentence": sentence, "tiles": tiles}


def _compared_from(counted_from: list[dict]) -> str:
    """From which month it compares, when the portal's figures begin later (D-FIRST-YEAR-BUDGET)."""
    return "".join(
        f" For {c['what']} it is compared from {c['day']:%B %Y}, when the portal's figures begin."
        if c["day"]
        else f" The portal has no figures for {c['what']} yet."
        for c in counted_from
    )


def _year_so_far(ctx) -> dict:
    """How the year is going: the year so far against its budget, from the
    same source as the owners' Budget and money (``insights.budget_progress``:
    the imported history's months, the portal's books, and the ledger for
    months with neither; owner 2026-12-02, so both pages agree): money in,
    spending and the reserve contribution against the budget, and the result
    with its working (money in less spending less the reserve contribution)."""
    from core.templatetags.portal import cents
    from ledger import insights

    if not policy.can(ctx.user, "finance.view"):
        return {}
    fy = insights.current_year(ctx.today)
    progress = insights.budget_progress(fy, ctx.today)
    if progress["source"] is None:
        return {
            "sentence": "No budget is adopted yet, so there is nothing to compare with.",
            "tiles": [],
        }
    detail = reverse("budgets")
    totals = progress["totals"]

    def pair(kind):
        return (totals[kind]["actual"], totals[kind]["budget_ytd"])

    income, spend, reserve = pair("income"), pair("expense"), pair("reserve")
    result = tuple(income[i] - spend[i] - reserve[i] for i in (0, 1))
    if not progress["months_done"]:
        when = f"The first month of fiscal year {fy} has not ended yet."
    else:
        when = f"Fiscal year {fy} through {progress['through']:%B %Y} (months ended)."
        when += _compared_from(progress["counted_from"])

    def hint(pair):
        diff = pair[0] - pair[1]
        if not diff:
            return f"On budget ({cents(pair[1])})"
        return f"Budget {cents(pair[1])}: {cents(abs(diff))} {'over' if diff > 0 else 'under'}"

    return {
        "sentence": when,
        "tiles": [
            {
                "label": "Money in so far",
                "value": cents(income[0]),
                "hint": hint(income),
                "url": detail,
            },
            {
                "label": "Spending so far",
                "value": cents(spend[0]),
                "hint": hint(spend),
                "url": detail,
            },
            {
                "label": "Set aside for the reserves",
                "value": cents(reserve[0]),
                "hint": hint(reserve),
                "url": detail,
            },
        ],
        "working": {
            "income": income[0],
            "spend": spend[0],
            "reserve": reserve[0],
            "result": result[0],
            "budget_result": result[1],
            "url": detail,
        },
    }


def _invested_tile(request) -> dict:
    """The investments held per fund at principal, for a small tile under
    the bank tiles (``templates/ledger/_investment_tile.html``); empty when
    none are held or the person may not see them."""
    if not policy.can(request.user, "investments.view"):
        return {}
    from ledger import investments

    by_fund = investments.fund_totals_rows()
    if not by_fund:
        return {}
    return {
        "by_fund": by_fund,
        "total": sum(f["cents"] for f in by_fund),
        "soon": len(investments.maturing()),
    }


def _reserve_minimum_tile(request) -> list[dict]:
    """D115: the reserve balance against the board's minimum."""
    from core.templatetags.portal import cents

    if not features.enabled("reserves", request) or not policy.can(request.user, "reserves.view"):
        return []
    from ledger import reserve_minimum

    st = reserve_minimum.status()
    if st is None:
        return []
    return [
        {
            "label": "Reserve against its target",
            "value": cents(st["balance_cents"]),
            "hint": (
                f"{cents(-st['above_cents'])} under the target of "
                if st["below"]
                else "At the target of "
            )
            + cents(st["minimum"].amount_cents),
            "source": st["label"],
            "url": reverse("reserve_plan") + "#minimum",
        }
    ]


def fund_cards(fund: dict, bank: dict | None) -> dict:
    """In the bank by purpose (owner, 2026-12-02: "accounts should be seen by
    purpose"): one card per fund (operating, reserve and any other), each
    with its money in the books (the one money source, its as-of line) and at
    the bank (the newest figure of each of the fund's accounts added up, with
    the oldest of their dates), the difference when there is one, and the
    fund's accounts as rows. Books and bank figures are never added
    together; the line under the cards names each. ``{"cards", "total"}``."""
    from ledger.books import funds as books_funds

    rows = (bank or {}).get("accounts") or []
    order = [f["fund"] for f in fund.get("funds") or []]
    order += [r["fund"] for r in rows if r["fund"] and r["fund"] not in order]
    if any(not r["fund"] for r in rows):
        order.append("")  # accounts not in the books yet: shown, never dropped
    books = {f["fund"]: f for f in fund.get("funds") or []}
    cards = []
    for key in order:
        mine = [r for r in rows if (r["fund"] or "") == key]
        known = [r for r in mine if r["bank"]]
        f = books.get(key)
        card = {
            "fund": key,
            "label": books_funds.FUND_LABELS.get(key, f"{str(key).title()} fund")
            if key
            else "Not in the books yet",
            "books": f["bank_cash"] if f else None,
            "invested": f["invested"] if f else 0,
            "fund_balance": f.get("fund_balance") if f else None,
            "held_elsewhere": f.get("held_elsewhere", 0) if f else 0,
            "books_label": fund.get("funds_label", ""),
            "url": f["url"] if f else "",
            "bank": sum(r["bank"].cents for r in known) if known else None,
            "bank_on": min(r["bank"].on for r in known) if known else None,
            "missing": len(mine) - len(known),
            "accounts": mine,
            "difference": None,
            "reconcile_url": next((r["reconcile_url"] for r in mine if r["reconcile_url"]), "")
            or reverse("reconcile"),
        }
        if card["books"] is not None and card["bank"] is not None and not card["missing"]:
            card["difference"] = card["books"] - card["bank"]
            card["difference_abs"] = abs(card["difference"])
        cards.append(card)
    with_books = [c["books"] for c in cards if c["books"] is not None]
    with_bank = [c["bank"] for c in cards if c["bank"] is not None]
    total = {
        "books": sum(with_books) if with_books else None,
        "bank": sum(with_bank) if with_bank else None,
        "missing": sum(c["missing"] for c in cards),
    }
    return {"cards": cards, "total": total if len(cards) > 1 else None}


def _fund_strip(request) -> dict:
    """Each fund's money from the one money source (``ledger.money.position``,
    D147): the same figures the forecast and the owners' summary read, with
    the source named under each ("From the books, end of October 2026
    (closed)", or "Typed, before the books started")."""
    if not policy.can(request.user, "finance.view"):
        return {"funds": [], "funds_as_of": None, "funds_label": ""}
    from ledger import money
    from ledger.books import funds

    pos = money.position()
    if pos.from_books and features.url_name_enabled("financial_statements", request):
        url = reverse("financial_statements")
    else:
        url = reverse("accounting")
    return {
        "funds": [
            {
                "fund": f.fund,
                "label": funds.FUND_LABELS.get(f.fund, f.fund),
                "cash": f.total,
                "bank_cash": f.cash,
                "invested": f.investments,
                # The fund balance, with what another fund holds for it (F3,
                # owner chose 2026-12-16: the reserve as its fund balance,
                # cash beneath).
                "fund_balance": f.fund_balance,
                "held_elsewhere": f.held_elsewhere,
                "url": url,
            }
            for f in pos.funds.values()
        ],
        "funds_as_of": pos.as_of,
        "funds_label": pos.label,
        "funds_from_books": pos.from_books,
    }
