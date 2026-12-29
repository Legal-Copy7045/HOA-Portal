"""Money tools (Milestone 4 part 3): accounting export, deposit batches, bank
reconciliation, 1099 vendor totals, courtesy reminders and the collections
letter sequence.

Everything here is integer cents and append-only. Nothing is sent to owners
without the board: courtesy reminders run only when the board sets the
reminder day, and delinquency notices are generated for printing, never
mailed by the portal.
"""

from __future__ import annotations

import csv
import datetime
import io
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.services import record_event
from community.models import Lot
from community.rules import rule
from community.terms import term_text
from core.lists import safe_cell
from core.locks import lock
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger.accounts import CURRENT
from ledger.models import (
    AccountingSetup,
    BankReconciliation,
    CollectionCase,
    CollectionLetter,
    CourtesyReminder,
    DepositBatch,
    DepositItem,
    EntryKind,
    LedgerEntry,
    LetterKind,
    ReconciledItem,
)


class AccountingError(ValueError):
    pass


def _user(actor):
    return None if actor is SYSTEM else actor


def _cents(value) -> str:
    return f"{value // 100}.{value % 100:02d}" if value >= 0 else f"-{_cents(-value)}"


# --- Accounting setup -------------------------------------------------------------------

# One labeled input per account key on the setup form (UX review). Storage
# stays the "key = account" text in AccountingSetup.gl_accounts.
GL_LABELS = {
    "cash": "Bank (operating cash)",
    "receivable": "Owner receivables",
    "assessment": "{Term} income",
    "late_fee": "Late fee income",
    "resale_fee": "Resale certificate fees",
    "other_charge": "Other owner charges",
    "credit": "Owner credits and adjustments",
    # Online payments (D32-payments)
    "stripe_clearing": "Stripe clearing (balance at Stripe)",
    "card_surcharge": "Credit card surcharge income",
    "processing_fees": "Payment processing fees",
    # Disbursements (D52)
    "surplus_fund": "Surplus credited to owners",
    # Special assessments (D75)
    "special_assess": "Special assessment income",
    # Capital contribution on a sale (0.55.0)
    "capital_contrib": "Capital contributions from buyers",
    # Finance options (D80, D82)
    "interest": "Interest charged on overdue balances",
    "legal_cost": "Collection costs and attorney fees recovered",
    # Fees and fines (D-FEES)
    "returned_check_fee": "Returned check fees",
    "check_fee": "Check payment fees",
    "paper_fee": "Paper statement fees",
    # Bad-debt write-offs (0.55.0)
    "bad_debt": "Bad debt (charges written off)",
    "bad_debt_recovered": "Recovered bad debt",
}


def gl_rows(setup: AccountingSetup) -> list[dict]:
    accounts = setup.accounts()
    return [
        {"key": key, "label": term_text(label), "value": accounts.get(key, "")}
        for key, label in GL_LABELS.items()
    ]


# The setup page groups the accounts under plain headings, each with a line
# on what lands there (owner request 2026-11-26). Labels stay GL_LABELS.
GL_GROUPS = [
    (
        "Money coming in",
        [
            ("assessment", "Monthly {terms} owners are charged."),
            ("late_fee", "Late fees posted on overdue accounts."),
            ("resale_fee", "Fees for resale certificates when a home is sold."),
            (
                "other_charge",
                "Costs charged back to an owner (charge-backs) and any other owner charge "
                "without an account of its own.",
            ),
            ("special_assess", "Special assessment installments (D75)."),
            (
                "capital_contrib",
                "The capital contribution a buyer pays on a sale, in the fund the governing "
                "rule names (reserve by default).",
            ),
            ("interest", "Interest posted on overdue balances (D80)."),
            ("legal_cost", "Collection costs and attorney fees charged to owners (D82)."),
            ("returned_check_fee", "The fee for a check or bank payment returned unpaid."),
            ("check_fee", "The optional convenience fee for paying by check."),
            (
                "paper_fee",
                "The paper statement fee for owners who ask for a paper statement every month.",
            ),
            ("card_surcharge", "The surcharge owners pay when they pay by credit card."),
            (
                "credit",
                "Credits and adjustments given to owners: they reduce the income above.",
            ),
            (
                "bad_debt_recovered",
                "Money later received for charges written off in an earlier fiscal year.",
            ),
        ],
    ),
    (
        "Money owed to the association",
        [
            ("receivable", "What owners owe: every charge until it is paid."),
        ],
    ),
    (
        "Costs",
        [
            (
                "bad_debt",
                "Charges the board wrote off as uncollectible, in the fund of the charge.",
            ),
        ],
    ),
    (
        "Bank and card payments",
        [
            ("cash", "The bank account owners' checks and transfers are deposited into."),
            ("stripe_clearing", "Online payments while they sit at Stripe before the payout."),
            ("processing_fees", "What Stripe keeps for each online payment."),
        ],
    ),
    (
        "Money paid back to owners",
        [
            (
                "surplus_fund",
                "The operating surplus credited to owners (Declaration § 8.10; "
                "68 Pa.C.S. § 5313), in the operating fund.",
            ),
        ],
    ),
]


def standard_accounts() -> dict[str, str]:
    """The account each key uses when its box is left empty."""
    from ledger.models import (
        CAPITAL_GL,
        DEFAULT_GL,
        DISBURSEMENT_GL,
        FEE_GL,
        ONLINE_GL,
        OWNER_FINANCE_GL,
        SPECIAL_ASSESSMENT_GL,
        WRITE_OFF_GL,
    )

    defaults = {
        k.strip(): v.strip()
        for k, _, v in (line.partition("=") for line in DEFAULT_GL.splitlines())
    }
    return {
        **defaults,
        **ONLINE_GL,
        **DISBURSEMENT_GL,
        **SPECIAL_ASSESSMENT_GL,
        **OWNER_FINANCE_GL,
        **FEE_GL,
        **CAPITAL_GL,
        **WRITE_OFF_GL,
    }


def setup_groups(setup: AccountingSetup, values: dict[str, str] | None = None) -> list[dict]:
    """The setup form's rows by heading. A row's value is the account only
    when it differs from the standard one (shown as the placeholder), so
    saving without changes keeps every account as it was. ``values`` are
    what was typed, for a form shown again with errors."""
    accounts = setup.accounts()
    standard = standard_accounts()
    out = []
    for heading, rows in GL_GROUPS:
        items = []
        for key, help_text in rows:
            current = accounts.get(key, "")
            items.append(
                {
                    "key": key,
                    "label": term_text(GL_LABELS[key]),
                    "help": term_text(help_text),
                    "standard": standard.get(key, ""),
                    "value": values.get(key, "")
                    if values is not None
                    else ("" if current == standard.get(key) else current),
                }
            )
        out.append({"heading": heading, "rows": items})
    return out


def setup_summary(setup: AccountingSetup) -> dict:
    """One line for the Accounting page: how many accounts are mapped (and
    changed from the standard), and the opening balance and its date."""
    accounts = setup.accounts()
    standard = standard_accounts()
    return {
        "mapped": sum(1 for key in GL_LABELS if accounts.get(key)),
        "changed": sum(1 for key in GL_LABELS if accounts.get(key) != standard.get(key)),
        "opening_cents": setup.opening_cash_cents,
        "opening_on": setup.opening_cash_on,
        "is_set_up": setup.opening_cash_on is not None,
    }


def gl_text(setup: AccountingSetup, values: dict[str, str]) -> str:
    """The stored text from one value per key. A blank box keeps the default;
    keys the form does not show are kept as they were."""
    from ledger.models import PINNED_GL_KEYS

    accounts = setup.accounts()
    standard = standard_accounts()
    lines = []
    for key in GL_LABELS:
        value = " ".join((values.get(key) or "").replace("=", " ").split())[:80]
        if not value and key in PINNED_GL_KEYS:
            # Saved by name (0.52.0): the line marks a setup saved with the
            # 4910 standard, so it is never read as one saved before (LEGACY_GL).
            value = standard[key]
        if value:
            lines.append(f"{key} = {value}")
    lines += [f"{k} = {v}" for k, v in accounts.items() if k not in GL_LABELS]
    return "\n".join(lines)


def books_account_kind(label: str) -> str:
    from ledger.books.funds import account_kind

    return account_kind(label)


BALANCE_SHEET_KINDS = ("asset", "liability", "equity")


def _guard_closed_months(before: dict[str, str], after: dict[str, str], actor) -> None:
    """Finance review F7: closed months never change. Once a month is
    closed, an account of the balance sheet (bank, owner receivables, Stripe
    clearing, the surplus account) cannot change: its balance would split
    between two accounts. An income or expense account may: the change is
    recorded and used from the first open day, so earlier postings keep the
    account they had. A rename or renumber of the same account is no change."""
    from ledger import chart
    from ledger.books import closed_figures
    from ledger.books.funds import account_kind
    from ledger.books.models import GLMappingChange

    first_open = closed_figures.first_open_day()
    if first_open is None:
        return
    from ledger.models import AccountingSetup

    # The key's standard account says what it is, whatever label it now has
    # (an unnumbered account has no first digit to go by).
    defaults = AccountingSetup(gl_accounts="").accounts()

    def _kind_of(label: str) -> str:
        if not label:
            return ""
        found = chart.resolve(label)
        return found.kind if found and found.kind else account_kind(label)

    for key in sorted(set(before) | set(after)):
        old, new = before.get(key, ""), after.get(key, "")
        if not old or not new or chart.canonical(old) == chart.canonical(new):
            continue
        label = term_text(GL_LABELS.get(key, key))
        if {_kind_of(old), _kind_of(new), _kind_of(defaults.get(key, ""))} & set(
            BALANCE_SHEET_KINDS
        ):
            raise AccountingError(
                f"{label}: {old} is a balance sheet account and months are closed, so it "
                "cannot change (its balance would split between two accounts and closed "
                f"months would move). Keep {old}; rename it in the chart of accounts if "
                "only its name or number should change."
            )
        GLMappingChange.objects.create(
            key=key,
            old_account=old,
            new_account=new,
            effective_from=first_open,
            changed_by=_user(actor),
        )


def start_mark(setup: AccountingSetup) -> str:
    """The books' start and opening cash a page was drawn with, for its form to send back."""
    return f"{setup.opening_cash_on or ''}|{setup.opening_cash_cents}"


@transaction.atomic
def save_setup(
    *,
    gl_accounts: str,
    opening_cash_cents: int,
    opening_cash_on,
    actor,
    request=None,
    start_seen: str = "",
):
    """``start_seen``: the ``start_mark`` the form was drawn with. A start someone else
    recorded meanwhile is never undone by an older page (0.170.0 review SIR-502)."""
    from ledger.books import periods

    require(actor, "accounting.manage")
    # The books' lock before the chart's, as everywhere (``chart.claim``), and before
    # the start is compared: another save may have changed it while this one waited.
    setup = periods.lock_books()
    if start_seen and start_seen != start_mark(setup):
        raise AccountingError(
            "The books' start or opening balance changed after this page was opened. "
            "Open Setup again from the tabs above, then make your change again."
        )
    if (
        int(opening_cash_cents) != setup.opening_cash_cents
        or opening_cash_on != setup.opening_cash_on
    ):
        # D123: the books' start and its opening balance lock once bank lines
        # are in (feed or statements) or a month is closed.
        from ledger.books.opening import books_start_lock_reason

        reason = books_start_lock_reason()
        if reason:
            raise AccountingError(
                f"{reason} Correct an account's opening balance on Bank accounts and funds "
                "(a journal entry with a reason)."
            )
    text = (gl_accounts or "").strip()[:4000]
    from ledger.models import PINNED_GL_KEYS

    named = {line.partition("=")[0].strip() for line in text.splitlines() if "=" in line}
    in_effect = setup.accounts()
    for key in PINNED_GL_KEYS:
        if key not in named:
            # Not named in what was saved: the account in effect is kept and
            # stored by name (an install from before 0.52.0 keeps its 4900,
            # a new one its 4910), so a later change of the standard never moves it.
            text = (text + f"\n{key} = {in_effect[key]}").strip()
    from ledger import chart

    # One chart of accounts (0.54.0): each account named here is in the chart;
    # a number another account already has is refused, and the same number
    # with a new name renames that account wherever it is used.
    with transaction.atomic():
        out = []
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and value.strip():
                try:
                    value = chart.claim(
                        value.strip()[:80],
                        kind=books_account_kind(value.strip()),
                        previous=in_effect.get(key.strip(), ""),
                        actor=actor,
                        request=request,
                    ).label
                except chart.ChartError as exc:
                    raise AccountingError(str(exc)) from exc
                line = f"{key.strip()} = {value}"
            out.append(line)
        text = "\n".join(out)
        _guard_closed_months(in_effect, AccountingSetup(gl_accounts=text).accounts(), actor)
        setup = AccountingSetup.get()
        setup.gl_accounts = text
        setup.opening_cash_cents = int(opening_cash_cents)
        setup.opening_cash_on = opening_cash_on
        setup.updated_by = _user(actor)
        setup.updated_at = timezone.now()
        setup.save()
    record_event("accounting.setup_saved", actor=_user(actor), request=request, metadata={})
    return setup


# --- Accounting export -------------------------------------------------------------------

# D40: owners appear by address in the memo; "Lot number" (last) is for the
# accountant's matching to the plat and the register.
EXPORT_HEADER = [
    "Date",
    "Journal",
    "Reference",
    "Account",
    "Debit",
    "Credit",
    "Memo",
    "Lot number",
]


def journal_rows(start: datetime.date, end: datetime.date) -> list[list[str]]:
    """Double-entry journal lines for the period, for import into the
    accounting package (QuickBooks, Xero...). Owner charges and payments are
    identified by address and lot number only, never by name. Vendor payments are by
    vendor and expense category code."""
    return [line.row() for line in journal_lines(start, end)]


def journal_lines(start: datetime.date, end: datetime.date, basis: str = "modified_cash") -> list:
    """The journal as structured lines (ledger.books.journal.JLine), each side
    with its fund (D69): owner money is the operating fund's; cash is the
    fund of the bank account it is in (a match to a line of another account
    moves it there); a coded bank line is its category's and its account's;
    a surplus distribution is the operating fund's (0.109.0, D-NOVEMBER: nothing
    is paid out of the reserve; the rule ``books.surplus_from_reserve`` is
    retired).

    ``basis`` (D138): "modified_cash" (the default, unchanged) or "accrual",
    which adds the vendor invoice accruals and prepaid spreading
    (``ledger.books.accrual``) and has an accrued invoice's payment clear
    accounts payable instead of being the expense."""
    from ledger.books import closed_figures
    from ledger.books.journal import JLine, cash_locator
    from operations.models import InvoicePayment, PaymentMethod

    # Accounting setup's accounts as they were on each day (finance review
    # F7): an account changed while months are closed applies from the
    # first open day, so closed months never move.
    gl_on = closed_figures.effective_mapping(
        AccountingSetup.get().accounts(), closed_figures.changes()
    )
    lines: list = []
    locate = cash_locator()
    OP = "operating"
    surplus_fund = OP

    def pair(
        date,
        journal,
        ref,
        debit_acct,
        credit_acct,
        cents,
        memo,
        lot=None,
        *,
        dfund=OP,
        cfund=OP,
        dkind="",
        ckind="",
    ):
        if cents < 0:  # a reversal: swap sides
            debit_acct, credit_acct, cents = credit_acct, debit_acct, -cents
            dfund, cfund = cfund, dfund
            dkind, ckind = ckind, dkind
        number = str(lot.number) if lot is not None else ""
        n = len(lines) // 2 + 1
        lines.append(JLine(date, journal, ref, debit_acct, cents, 0, memo, number, dfund, dkind, n))
        lines.append(
            JLine(date, journal, ref, credit_acct, 0, cents, memo, number, cfund, ckind, n)
        )

    with system_access("accounting export"):
        entries = list(
            LedgerEntry.objects.filter(posted_on__range=(start, end))
            .select_related("lot", "reverses")
            .order_by("posted_on", "id")
        )
        payments = list(
            InvoicePayment.objects.filter(paid_on__range=(start, end))
            .select_related("invoice__vendor", "invoice__category")
            .order_by("paid_on", "id")
        )
    from ledger.models import SpecialAssessmentCharge

    with system_access("accounting export: special assessment funds"):
        special_funds = dict(
            SpecialAssessmentCharge.objects.filter(entry__posted_on__lte=end).values_list(
                "entry_id", "installment__assessment__fund"
            )
        )
    from ledger import capital_contribution

    capital_funds = capital_contribution.fund_of_entries(end)
    from ledger import returned_checks

    # D-FEES: a returned-check fee is income of its own (and so is its reversal).
    returned_fees = returned_checks.fee_entry_ids(end)
    check_fees = returned_checks.check_fee_entry_ids(end)
    from comms.services import paper_fee_entry_ids

    paper_fees = paper_fee_entry_ids(end)
    from payments.services import journal_items, online_entry_ids

    online = online_entry_ids()
    from ledger import disbursements, writeoffs

    written_off = writeoffs.JournalRoles(entries)

    from core import request_cache

    # Once per page: My items works out the books for several periods.
    paid_out = request_cache.remember("disbursements.journal_roles", disbursements.journal_roles)
    # A member's expense claim put on their homeowner account (D-CLAIM-CREDIT):
    # what is owed to them (or, while the books don't have it, the expense)
    # against owner receivables. Its payment on the claim is the same event.
    from operations import claim_credit

    claims_credited = claim_credit.journal_roles(entries)
    from ledger.books import accrual as books_accrual
    from ledger.books import funds as books_funds

    accrued = books_accrual.payables_of_invoices() if basis == "accrual" else {}
    for e in entries:
        gl = gl_on(e.posted_on)
        kind = e.reverses.kind if e.kind == EntryKind.REVERSAL and e.reverses else e.kind
        memo = f"{e.lot.label}: {e.get_kind_display()}"
        ref = f"L{e.pk}"
        role = paid_out.get(e.pk) or paid_out.get(e.reverses_id)
        claim_invoice = claims_credited.get(e.pk) or claims_credited.get(e.reverses_id)
        if claim_invoice is not None:
            category = claim_invoice.category
            fund, owed = accrued.get(claim_invoice.pk, (claim_invoice.fund or OP, None))
            pair(
                e.posted_on,
                "Owner credits",
                ref,
                owed or f"{category.code} {category.name}".strip(),
                gl["receivable"],
                -e.amount_cents,
                f"{e.lot.label}: expense claim {claim_invoice.number} credited",
                e.lot,
                dfund=fund,
                dkind="liability" if owed else "expense",
            )
        elif role == disbursements.SURPLUS_CREDIT:
            # Surplus returned as a statement credit (D52): out of the fund,
            # owners owe that much less.
            pair(
                e.posted_on,
                "Disbursements",
                ref,
                gl["surplus_fund"],
                gl["receivable"],
                -e.amount_cents,
                f"{e.lot.label}: surplus distribution credit",
                e.lot,
                dfund=surplus_fund,
            )
        elif role == disbursements.REFUND_CHECK:
            # An owner's credit refunded by check (D52); a void reverses it.
            cash, fund = locate.entry(e)
            pair(
                e.posted_on,
                "Disbursements",
                ref,
                gl["receivable"],
                cash,
                e.amount_cents,
                f"{e.lot.label}: credit refunded by check",
                e.lot,
                cfund=fund,
            )
        elif kind == EntryKind.PAYMENT:
            # A payment is a negative entry: debit cash, credit receivables.
            # Online payments sit at Stripe until the payout reaches the bank.
            is_online = e.pk in online or e.reverses_id in online
            cash, fund = (gl["stripe_clearing"], OP) if is_online else locate.entry(e)
            pair(
                e.posted_on,
                "Owner payments",
                ref,
                cash,
                gl["receivable"],
                -e.amount_cents,
                memo + (" (online)" if is_online else ""),
                e.lot,
                dfund=fund,
            )
        elif kind == EntryKind.REFUND:
            # Part of an online payment refunded at Stripe (D33-acctfix-5):
            # the owner owes it again; the money left Stripe clearing.
            pair(
                e.posted_on,
                "Owner payments",
                ref,
                gl["receivable"],
                gl["stripe_clearing"],
                e.amount_cents,
                memo + " (online)",
                e.lot,
            )
        elif kind == EntryKind.WRITE_OFF:
            # A board-approved write-off (0.55.0): bad debt expense in the
            # fund of the charge's income, against owner receivables.
            fund = written_off.fund_of(e)
            pair(
                e.posted_on,
                "Owner write-offs",
                ref,
                gl["bad_debt"],
                gl["receivable"],
                -e.amount_cents,
                memo,
                e.lot,
                dfund=fund,
            )
        elif kind == EntryKind.WRITE_OFF_RECOVERY:
            # Money received for written-off charges: the receivable is
            # reinstated (the money that came with it then pays it, as any
            # payment). Written off this fiscal year: the expense is taken
            # back; an earlier year: income, recovered bad debt.
            fund, method = written_off.recovery_of(e)
            pair(
                e.posted_on,
                "Owner write-offs",
                ref,
                gl["receivable"],
                gl["bad_debt"] if method == "expense" else gl["bad_debt_recovered"],
                e.amount_cents,
                memo,
                e.lot,
                cfund=fund,
            )
        elif kind == EntryKind.CREDIT:
            pair(
                e.posted_on,
                "Owner credits",
                ref,
                gl["credit"],
                gl["receivable"],
                -e.amount_cents,
                memo,
                e.lot,
            )
        else:
            # Each charge kind has its own income account (interest D80 and
            # legal costs D82 included); a special assessment installment is
            # income of the levy's fund (D75), owed in operating receivables.
            income = gl.get(kind, gl["other_charge"])
            # A fee with its own account (D-FEES); its reversal follows the
            # account the fee itself was booked to, on its own date (a fee
            # from a month closed before its account changed stays there;
            # 0.129.0 review SEC-001).
            fee_key = None
            if kind == EntryKind.OTHER_CHARGE:
                own = e.reverses_id or e.pk
                if own in returned_fees:
                    fee_key = "returned_check_fee"
                elif own in check_fees:
                    fee_key = "check_fee"
                elif own in paper_fees:
                    fee_key = "paper_fee"
            if fee_key:
                when = e.reverses.posted_on if e.reverses_id and e.reverses else e.posted_on
                income = gl_on(when)[fee_key]
            pair(
                e.posted_on,
                "Owner charges",
                ref,
                gl["receivable"],
                income,
                e.amount_cents,
                memo,
                e.lot,
                cfund=special_funds.get(e.reverses_id or e.pk, OP)
                if kind == EntryKind.SPECIAL_ASSESSMENT
                else capital_funds.get(e.reverses_id or e.pk, OP)
                if kind == EntryKind.CAPITAL_CONTRIBUTION
                else OP,
            )
    stripe = journal_items(start, end)
    for day, ref, cents, lot in stripe["surcharges"]:
        gl = gl_on(day)
        memo = f"{lot.label}: credit card surcharge"
        pair(
            day,
            "Online payments",
            ref,
            gl["stripe_clearing"],
            gl["card_surcharge"],
            cents,
            memo,
            lot,
        )
    for day, ref, cents, lot in stripe["surcharge_refunds"]:
        gl = gl_on(day)
        memo = f"{lot.label}: surcharge refunded"
        pair(
            day,
            "Online payments",
            ref,
            gl["card_surcharge"],
            gl["stripe_clearing"],
            cents,
            memo,
            lot,
        )
    for day, ref, cents, kind in stripe["fees"]:
        gl = gl_on(day)
        memo = f"Stripe fee ({kind})"
        pair(day, "Online payments", ref, gl["processing_fees"], gl["stripe_clearing"], cents, memo)
    for day, ref, cents, payout_id in stripe["payouts"]:
        gl = gl_on(day)
        memo = f"Stripe payout {payout_id}"[:120]
        cash, fund = locate.item("payout", int(ref[1:]) if ref[:1] == "O" else 0)
        pair(day, "Online payments", ref, cash, gl["stripe_clearing"], cents, memo, dfund=fund)
    # Surplus distribution checks post no owner entry: fund to bank (D52).
    for day, ref, cents, lot, memo in disbursements.surplus_check_journal(start, end):
        gl = gl_on(day)
        cash, fund = locate.item("check", int(ref[1:].rstrip("V")))
        pair(
            day,
            "Disbursements",
            ref,
            gl["surplus_fund"],
            cash,
            cents,
            memo,
            lot,
            dfund=surplus_fund,
            cfund=fund,
        )
    for p in payments:
        if p.method in (PaymentMethod.CREDIT, PaymentMethod.LESS):
            continue  # no cash: booked with the homeowner's credit, or with the accrual
        inv = p.invoice
        expense = f"{inv.category.code} {inv.category.name}".strip()
        memo = f"{inv.vendor.name} invoice {inv.number}"[:120]
        cash, fund = locate.item("payment", p.pk)
        if p.invoice_id in accrued:
            # Accrual (D138): the expense was booked on approval; paying it
            # clears accounts payable in the invoice's fund (what is due to a
            # board or committee member for their claim, D-ADVANCES).
            owed_fund, owed_account = accrued[p.invoice_id]
            pair(
                p.paid_on,
                "Vendor payments",
                f"P{p.pk}",
                owed_account,
                cash,
                p.amount_cents,
                memo,
                dfund=owed_fund,
                cfund=fund,
                dkind="liability",
            )
            continue
        pair(
            p.paid_on,
            "Vendor payments",
            f"P{p.pk}",
            expense,
            cash,
            p.amount_cents,
            memo,
            dfund=fund,
            cfund=fund,
            dkind="expense",
        )
    if basis == "accrual":
        for (
            day,
            jname,
            ref,
            debit,
            credit,
            cents,
            memo,
            fund,
            dkind,
            ckind,
        ) in books_accrual.journal_items(start, end):
            pair(
                day,
                jname,
                ref,
                debit,
                credit,
                cents,
                memo,
                dfund=fund,
                cfund=fund,
                dkind=dkind,
                ckind=ckind,
            )
    # Bank lines coded to a category (D69): bank interest, fees, debits,
    # transfers between the association's accounts.
    from ledger.books.models import GLEntry

    for g in (
        GLEntry.objects.filter(posted_on__range=(start, end))
        .select_related("category", "transaction")
        .order_by("posted_on", "id")
    ):
        memo = (g.category.name + (f" - {g.memo}" if g.memo else ""))[:120]
        ref = f"B{g.transaction_id}" + ("R" if g.reverses_id else "")
        pair(
            g.posted_on,
            "Bank",
            ref,
            g.cash_account,
            g.category_account,
            g.amount_cents,
            memo,
            dfund=g.cash_fund,
            cfund=g.fund,
            dkind="asset",
            # A vendor refund credited back to an expense (finance review F10)
            # is a negative expense, whatever the refund category's own kind.
            ckind="expense"
            if g.category.key == "refunds_received" and g.category_account != g.category.account
            else g.category.kind,
        )
    # Corrections of locked opening balances (D123), once agreed: the bank
    # account against the fund balance at the start.
    from ledger.books import opening as books_opening

    for c in books_opening.agreed(start, end):
        cash_account, cash_fund = books_funds.cash_account_of(c.connection_id)
        pair(
            c.posted_on,
            "Opening",
            f"OB{c.pk}" + ("R" if c.reverses_id else ""),
            cash_account,
            books_funds.OPENING_EQUITY,
            c.amount_cents,
            "Opening balance correction",
            dfund=cash_fund,
            cfund=cash_fund,
            dkind="asset",
            ckind="equity",
        )
    # Adjusting journal entries once approved (0.54.0), each as balanced pairs.
    from ledger.books import adjustments

    for (
        day,
        jname,
        ref,
        debit,
        credit,
        cents,
        memo,
        dfund,
        cfund,
        dkind,
        ckind,
    ) in adjustments.journal_items(start, end, basis):
        pair(
            day,
            jname,
            ref,
            debit,
            credit,
            cents,
            memo,
            dfund=dfund,
            cfund=cfund,
            dkind=dkind,
            ckind=ckind,
        )
    # The budget's reserve contribution due to the reserve until the money
    # moves (0.111.0, D-RESERVE-DUE): accrued, settled by a transfer, or
    # released at the sweep; no cash.
    from ledger import reserve_due

    for (
        day,
        jname,
        ref,
        debit,
        credit,
        cents,
        memo,
        dfund,
        cfund,
        dkind,
        ckind,
    ) in reserve_due.journal_items(start, end, basis):
        pair(
            day,
            jname,
            ref,
            debit,
            credit,
            cents,
            memo,
            dfund=dfund,
            cfund=cfund,
            dkind=dkind,
            ckind=ckind,
        )
    # Petty cash receipts (0.55): each is spent out of the petty cash asset,
    # charged to its expense account, operating fund.
    from ledger import petty_cash

    for day, ref, account, kind, cents, memo in petty_cash.journal_items(start, end):
        pair(
            day,
            "Petty cash",
            ref,
            account,
            books_funds.PETTY_CASH_ACCOUNT,
            cents,
            memo,
            dfund="operating",
            cfund="operating",
            dkind=kind or "expense",
            ckind="asset",
        )
    # Investments (0.54.0): purchases, interest, redemptions and rollovers of
    # the association's CDs, Treasuries, money market and brokerage holdings.
    from ledger import investments as books_investments

    for day, ref, debit, dfund, credit, cfund, cents, memo in books_investments.journal_items(
        start, end
    ):
        pair(
            day,
            "Investments",
            ref,
            debit,
            credit,
            cents,
            memo,
            dfund=dfund,
            cfund=cfund,
        )
    # The chart of accounts (0.54.0): a renamed or renumbered account's earlier
    # records (coded bank lines, accruals) carry its old label; the journal
    # shows every line under the account's label now, so history follows it.
    from ledger import chart

    renamed = chart.renames()
    if renamed:
        import dataclasses

        lines = [
            dataclasses.replace(x, account=renamed[x.account]) if x.account in renamed else x
            for x in lines
        ]
    return lines


def export_csv(start, end, *, actor, request=None) -> bytes:
    require(actor, "finance.view")
    if end < start:
        raise AccountingError("The end date is before the start.")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(EXPORT_HEADER)
    rows = journal_rows(start, end)
    for row in rows:
        # Spreadsheet formula injection: text cells never start with = + - @
        # (the debit and credit columns are plain positive numbers).
        writer.writerow([c if i in (4, 5) else safe_cell(c) for i, c in enumerate(row)])
    record_event(
        "accounting.exported",
        actor=_user(actor),
        request=request,
        metadata={"start": start.isoformat(), "end": end.isoformat(), "rows": len(rows)},
    )
    return buf.getvalue().encode()


# --- Deposit batches ----------------------------------------------------------------------


def _deposited_ids() -> set[int]:
    """Payments in a (non-voided) deposit. A payment moved to another
    ownership account (D34-fixmoney-1) is the same check: its copy counts as
    deposited when the original was. Read once per page (0.56.0); each caller
    gets its own copy."""
    from core import request_cache

    return set(request_cache.remember("accounting.deposited_ids", _read_deposited_ids))


def _read_deposited_ids() -> set[int]:
    with system_access("deposited payments"):
        deposited = set(
            DepositItem.objects.values("entry_id")
            .annotate(total=Sum("amount_cents"))
            .exclude(total=0)
            .values_list("entry_id", flat=True)
        )
        moved = dict(
            LedgerEntry.objects.filter(
                kind=EntryKind.PAYMENT, moved_from__isnull=False
            ).values_list("moved_from_id", "pk")
        )
    frontier = list(deposited)
    while frontier:
        copy = moved.get(frontier.pop())
        if copy is not None and copy not in deposited:
            deposited.add(copy)
            frontier.append(copy)
    return deposited


def undeposited_payments():
    """Owner payments not in a (non-voided) deposit yet."""
    with system_access("undeposited payments"):
        deposited = _deposited_ids()
        from payments.services import online_entry_ids

        return list(
            LedgerEntry.objects.filter(kind=EntryKind.PAYMENT, reversed_by__isnull=True)
            .exclude(pk__in=list(deposited))
            .exclude(pk__in=list(online_entry_ids()))
            .select_related("lot")
            .order_by("posted_on", "id")
        )


def create_deposit(*, entry_ids, deposited_on, bank_reference="", actor, request=None):
    require(actor, "accounting.manage")
    ids = {int(i) for i in entry_ids}
    if not ids:
        raise AccountingError("Choose the payments in this deposit.")
    if deposited_on > timezone.localdate():
        raise AccountingError("A deposit date cannot be in the future.")
    from ledger.books.periods import refuse_closed

    refuse_closed(deposited_on, error=AccountingError, what="The deposit date")
    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        available = {e.pk: e for e in undeposited_payments() if e.pk in ids}
        if set(available) != ids:
            raise AccountingError("Some of those payments are already deposited or not payments.")
        total = sum(-e.amount_cents for e in available.values())
        batch = DepositBatch.objects.create(
            deposited_on=deposited_on,
            bank_reference=" ".join((bank_reference or "").split())[:40],
            total_cents=total,
            created_by=actor,
        )
        for e in available.values():
            DepositItem.objects.create(batch=batch, entry=e, amount_cents=-e.amount_cents)
    record_event(
        "accounting.deposit_created",
        actor=actor,
        request=request,
        target=batch,
        metadata={"count": len(ids), "total_cents": total},
    )
    return batch


def void_deposit(batch: DepositBatch, *, actor, request=None) -> DepositBatch:
    """Reverse a mistaken deposit: its payments become undeposited again."""
    require(actor, "accounting.manage")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(DepositBatch, batch.pk)
        batch = DepositBatch.objects.get(pk=batch.pk)
        if batch.voids_id or DepositBatch.objects.filter(voids=batch).exists():
            raise AccountingError("This deposit is already voided (or is a void).")
        if ReconciledItem.objects.filter(kind="deposit", object_id=batch.pk).exists():
            raise AccountingError("This deposit is on a reconciled statement.")
        void = DepositBatch.objects.create(
            deposited_on=timezone.localdate(),
            bank_reference=f"VOID {batch.pk}",
            total_cents=-batch.total_cents,
            voids=batch,
            created_by=actor,
        )
        with system_access("void deposit items"):
            for item in DepositItem.objects.filter(batch=batch):
                DepositItem.objects.create(
                    batch=void, entry_id=item.entry_id, amount_cents=-item.amount_cents
                )
    record_event(
        "accounting.deposit_voided", actor=actor, request=request, target=batch, metadata={}
    )
    return void


# --- Bank reconciliation ----------------------------------------------------------------


def _cleared_ids(kind: str) -> set[int]:
    """What is on a reconciled statement. A page that is only read asks for each kind
    in turn and reads them together, once (D-SPEED-SHARED)."""
    from core import request_cache

    if not request_cache.active():
        return set(ReconciledItem.objects.filter(kind=kind).values_list("object_id", flat=True))

    def read() -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        for a_kind, pk in ReconciledItem.objects.values_list("kind", "object_id"):
            out.setdefault(a_kind, set()).add(pk)
        return out

    return set(request_cache.remember("accounting.cleared", read).get(kind, ()))


def _returned_items(since, as_of):
    """Owner payments that were deposited and then bounced: the reversal of a
    deposited payment is money the bank takes back (BUG-016). Moving a
    payment to another ownership account is not a return (D34-fixmoney-1)."""
    with system_access("returned items"):
        deposited = _deposited_ids()
        return list(
            LedgerEntry.objects.filter(
                kind=EntryKind.REVERSAL,
                reverses_id__in=deposited,
                posted_on__gt=since,
                posted_on__lte=as_of,
            )
            .exclude(reverses__moved_to__isnull=False)
            .select_related("lot")
            .order_by("posted_on", "id")
        )


@dataclass(frozen=True)
class PayoutItem:
    """A Stripe payout as a cash-book deposit: online payments reach the bank
    only in payouts, never in deposit batches, so each payout counts once,
    on its arrival date (D33-acctfix-6)."""

    pk: int
    payout_id: str
    arrival_date: datetime.date
    amount_cents: int
    status: str

    @property
    def stripe_says_arrived(self) -> bool:
        return self.status == "paid"


def _payouts(since, as_of) -> list[PayoutItem]:
    """Stripe payouts arriving after ``since`` through ``as_of``."""
    from payments.sync import payouts_for_matching

    if as_of <= since:
        return []
    return [
        PayoutItem(p["id"], p["payout_id"], p["arrival_date"], p["amount_cents"], p["status"])
        for p in payouts_for_matching(since + datetime.timedelta(days=1), as_of)
        if p["status"] not in ("failed", "canceled")
    ]


def book_balance(as_of: datetime.date) -> int:
    """Opening cash + deposits + Stripe payouts - vendor payments - bounced
    deposited payments, through ``as_of``. Once per page and date (0.56.0)."""
    from core import request_cache

    return request_cache.remember(
        f"accounting.book_balance:{as_of.isoformat()}", lambda: _read_book_balance(as_of)
    )


def _read_book_balance(as_of: datetime.date) -> int:
    from operations.models import InvoicePayment

    setup = AccountingSetup.get()
    since = setup.opening_cash_on or datetime.date(1900, 1, 1)
    deposits = (
        DepositBatch.objects.filter(deposited_on__gt=since, deposited_on__lte=as_of).aggregate(
            t=Sum("total_cents")
        )["t"]
        or 0
    )
    paid = (
        InvoicePayment.cash.filter(paid_on__gt=since, paid_on__lte=as_of).aggregate(
            t=Sum("amount_cents")
        )["t"]
        or 0
    )
    returned = sum(e.amount_cents for e in _returned_items(since, as_of))
    payouts = sum(p.amount_cents for p in _payouts(since, as_of))
    from ledger import disbursements

    checks = disbursements.book_cents(since, as_of)  # owner checks (D52)
    return setup.opening_cash_cents + deposits + payouts - paid - returned - checks


def uncleared(as_of: datetime.date) -> dict:
    """Deposits, Stripe payouts and vendor payments through ``as_of`` not yet
    on a statement."""
    from operations.models import InvoicePayment

    setup = AccountingSetup.get()
    since = setup.opening_cash_on or datetime.date(1900, 1, 1)
    cleared_deposits = _cleared_ids("deposit")
    deposits = [
        d
        for d in DepositBatch.objects.filter(deposited_on__gt=since, deposited_on__lte=as_of)
        if d.pk not in cleared_deposits
    ]
    from ledger.bankfeeds.settle import undone_payment_ids

    gone = _cleared_ids("payment") | undone_payment_ids()
    payments = [
        p
        for p in InvoicePayment.cash.filter(paid_on__gt=since, paid_on__lte=as_of).select_related(
            "invoice__vendor"
        )
        if p.pk not in gone
    ]
    cleared_returns = _cleared_ids("returned")
    returned = [e for e in _returned_items(since, as_of) if e.pk not in cleared_returns]
    cleared_payouts = _cleared_ids("payout")
    payouts = [p for p in _payouts(since, as_of) if p.pk not in cleared_payouts]
    from ledger import disbursements

    return {
        "deposits": deposits,
        "payments": payments,
        "returned": returned,
        "payouts": payouts,
        # Checks to owners (D52), outstanding until they clear.
        "checks": disbursements.outstanding_checks(since, as_of),
    }


def _outstanding(open_items, dep_ids, pay_ids, ret_ids, po_ids, ck_ids) -> tuple[int, int]:
    """The unticked deposits (in) and payments (out) of a statement."""
    dep = sum(d.total_cents for d in open_items["deposits"] if d.pk not in dep_ids)
    dep += sum(p.amount_cents for p in open_items["payouts"] if p.pk not in po_ids)
    pay = sum(p.amount_cents for p in open_items["payments"] if p.pk not in pay_ids)
    pay += sum(e.amount_cents for e in open_items["returned"] if e.pk not in ret_ids)
    pay += sum(c.amount_cents for c in open_items["checks"] if c.pk not in ck_ids)
    return dep, pay


def reconcile(
    *,
    statement_date,
    statement_balance_cents: int,
    cleared_deposit_ids,
    cleared_payment_ids,
    cleared_returned_ids=(),
    cleared_payout_ids=None,
    cleared_check_ids=None,
    note: str = "",
    actor,
    request=None,
    connection=None,
    statement_import=None,
) -> BankReconciliation:
    """Record a statement: the ticked items clear; the rest are outstanding.
    The difference should be zero; a non-zero one is recorded as found.

    ``cleared_payout_ids``: the Stripe payouts ticked. Left out (None), the
    payouts Stripe reports as paid (arrived at the bank) clear and any
    others stay outstanding; the reconciliation page always sends the
    board's ticks.

    ``cleared_check_ids``: the owner checks ticked (D52). Left out (None),
    checks recorded as cleared on or before the statement date clear.

    D147: no page records these any more (one reconciliation engine, the
    books' per-account ``journal.reconcile_account``); the records made
    earlier stay readable on Accounting. Once the books are in use this is
    refused outright."""
    require(actor, "accounting.manage")
    from ledger.books import close as books_close

    if books_close.books_in_use():
        raise AccountingError(
            "The books are in use: reconcile each bank account on its own page in the books."
        )
    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        open_items = uncleared(statement_date)
        deposits = {d.pk: d for d in open_items["deposits"]}
        payments = {p.pk: p for p in open_items["payments"]}
        returned = {e.pk: e for e in open_items["returned"]}
        payouts = {p.pk: p for p in open_items["payouts"]}
        checks = {c.pk: c for c in open_items["checks"]}
        if cleared_check_ids is None:
            ck_ids = {
                k for k, c in checks.items() if c.cleared_on and c.cleared_on <= statement_date
            }
        else:
            ck_ids = {int(i) for i in cleared_check_ids}
        dep_ids = {int(i) for i in cleared_deposit_ids}
        pay_ids = {int(i) for i in cleared_payment_ids}
        ret_ids = {int(i) for i in cleared_returned_ids}
        if cleared_payout_ids is None:
            po_ids = {k for k, p in payouts.items() if p.stripe_says_arrived}
        else:
            po_ids = {int(i) for i in cleared_payout_ids}
        if not (
            dep_ids <= set(deposits)
            and pay_ids <= set(payments)
            and ret_ids <= set(returned)
            and po_ids <= set(payouts)
            and ck_ids <= set(checks)
        ):
            raise AccountingError("Some checked items are not open on this date.")
        outstanding_dep, outstanding_pay = _outstanding(
            open_items, dep_ids, pay_ids, ret_ids, po_ids, ck_ids
        )
        book = book_balance(statement_date)
        adjusted_bank = statement_balance_cents + outstanding_dep - outstanding_pay
        rec = BankReconciliation.objects.create(
            statement_date=statement_date,
            statement_balance_cents=statement_balance_cents,
            book_balance_cents=book,
            outstanding_deposits_cents=outstanding_dep,
            outstanding_payments_cents=outstanding_pay,
            difference_cents=adjusted_bank - book,
            note=(note or "").strip()[:2000],
            connection=connection,
            statement_import=statement_import,
            reconciled_by=actor,
        )
        for k in dep_ids:
            ReconciledItem.objects.create(
                reconciliation=rec,
                kind="deposit",
                object_id=k,
                amount_cents=deposits[k].total_cents,
            )
        for k in ret_ids:
            ReconciledItem.objects.create(
                reconciliation=rec,
                kind="returned",
                object_id=k,
                amount_cents=returned[k].amount_cents,
            )
        for k in pay_ids:
            ReconciledItem.objects.create(
                reconciliation=rec,
                kind="payment",
                object_id=k,
                amount_cents=payments[k].amount_cents,
            )
        for k in po_ids:
            ReconciledItem.objects.create(
                reconciliation=rec,
                kind="payout",
                object_id=k,
                amount_cents=payouts[k].amount_cents,
            )
        for k in ck_ids:
            ReconciledItem.objects.create(
                reconciliation=rec, kind="check", object_id=k, amount_cents=checks[k].amount_cents
            )
    record_event(
        "accounting.reconciled",
        actor=actor,
        request=request,
        target=rec,
        metadata={"difference_cents": rec.difference_cents},
    )
    return rec


# --- 1099 vendor totals -------------------------------------------------------------------


def paid_to_vendors(year: int):
    """The payments of a calendar year that count for the 1099 figures: what
    vendors were really paid. A voided check and a payment taken back leave with
    what took them back, whichever year either is dated in (#830): neither the
    year the check was written nor the next counts them. Expense reimbursements
    (D77) repay a volunteer, not a vendor."""
    from ledger.bankfeeds import settle
    from operations import vendor_checks
    from operations.models import InvoicePayment

    nothing = vendor_checks.voided_payment_ids() | settle.undone_payment_ids()
    return InvoicePayment.made.filter(
        paid_on__year=year, invoice__reimbursement__isnull=True
    ).exclude(pk__in=nothing)


def vendor_1099_totals(year: int) -> list[dict]:
    """Payments to each vendor in a calendar year (by paid date), flagged at
    the threshold (a rule, since the IRS changes it). Left out: expense
    reimbursements (D77) and card payments (the card processor reports them
    on Form 1099-K; IRS Instructions for Forms 1099-MISC and 1099-NEC).
    ``reportable`` is vendor onboarding's answer for the entity type
    (corporations generally not, attorneys always; unknown counts as yes);
    ``listed`` = over the threshold and reportable. The treasurer decides;
    this is a worksheet, not a filing."""
    from ledger.books import tax
    from operations.models import PaymentMethod, Vendor

    threshold = rule("accounting.1099_threshold_cents") or 0
    paid = paid_to_vendors(year)

    def by_vendor(qs) -> dict:
        return dict(
            qs.values("invoice__vendor_id")
            .annotate(t=Sum("amount_cents"))
            .values_list("invoice__vendor_id", "t")
        )

    totals = by_vendor(paid.exclude(method=PaymentMethod.CARD))
    card = by_vendor(paid.filter(method=PaymentMethod.CARD))
    out = []
    for vendor in Vendor.objects.filter(pk__in=set(totals) | set(card)).order_by("name"):
        total = totals.get(vendor.pk) or 0
        over = bool(threshold) and total >= threshold
        reportable = tax.needs_1099(vendor)
        out.append(
            {
                "vendor": vendor,
                "total_cents": total,
                "card_cents": card.get(vendor.pk) or 0,
                "over": over,
                "reportable": reportable,
                "listed": over and reportable,
                "w9": tax.w9_on_file(vendor),
            }
        )
    return out


def vendor_1099_csv(year: int, *, actor, request=None) -> bytes:
    require(actor, "finance.view")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Vendor",
            "Paid in year",
            "At or over threshold",
            "W-9 on file",
            "Paid by card (left out: reported by the card processor)",
            "Reportable entity type",
            "On the 1099 list",
        ]
    )
    for row in vendor_1099_totals(year):
        name = safe_cell(row["vendor"].name)
        writer.writerow(
            [
                name,
                _cents(row["total_cents"]),
                "yes" if row["over"] else "",
                "yes" if row["w9"] else "no",
                _cents(row["card_cents"]) if row["card_cents"] else "",
                "yes" if row["reportable"] else "no",
                "yes" if row["listed"] else "",
            ]
        )
    record_event(
        "accounting.1099_exported", actor=_user(actor), request=request, metadata={"year": year}
    )
    return buf.getvalue().encode()


# --- Courtesy payment reminders ------------------------------------------------------------


def send_courtesy_reminders(*, today=None) -> int:
    """On the board's chosen day of the month, a courtesy email to owners with
    a past-due balance. Off unless the board sets the day. Once per lot per
    month; never to the board's legal-notice standard (that is the letters)."""
    from ledger import carried_stage, collection_holds, collection_policy

    day = rule("collections.courtesy_reminder_day") or 0
    today = today or timezone.localdate()
    if not day or today.day < int(day):
        return 0
    period = today.strftime("%Y-%m")
    sent = 0
    held = collection_holds.in_force_map()
    with system_access("courtesy reminders"):
        for lot in Lot.objects.order_by("number"):
            if CourtesyReminder.objects.filter(lot=lot, period=period).exists():
                continue
            # D169: an account with the attorney gets nothing from the portal.
            if carried_stage.with_attorney(lot.pk, today) or lot.pk in held:
                continue
            owed = collection_policy.reminder_asks(lot.pk, today)
            emails = collection_policy.reminder_emails(lot) if owed > 0 else []
            if not emails:
                continue
            try:
                sent += bool(collection_policy.send_courtesy_email(lot, emails, owed, today))
            except (
                collection_policy.CollectionPolicyError
            ):  # sent by hand, or put on hold meanwhile
                continue
    if sent:
        record_event("collections.courtesy_sent", actor=None, metadata={"count": sent})
    return sent


# --- Collections letter sequence ----------------------------------------------------------

SEQUENCE = [LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL]
_TRANSITION_FOR = {
    LetterKind.FIRST: "send_reminder",
    LetterKind.SECOND: "send_second_reminder",
    LetterKind.FINAL: "send_final_notice",
}


def next_letter(case: CollectionCase) -> str | None:
    from ledger import carried_stage

    sent = set(
        CollectionLetter.objects.unscoped("case letters")
        .filter(case=case)
        .values_list("kind", flat=True)
    )
    # The previous manager's notices count as sent (D169).
    sent |= set(carried_stage.letters_sent(carried_stage.for_case(case)))
    for kind in SEQUENCE:
        if kind not in sent:
            return kind
    return None


def letter_due_on(case: CollectionCase) -> datetime.date | None:
    """When the next letter is due: at once for the first, then the notice
    period after the previous one."""
    last = (
        CollectionLetter.objects.unscoped("case letters").filter(case=case).order_by("-id").first()
    )
    days = int(rule("collections.notice_days") or 10)
    if last is None:
        from ledger import carried_stage

        carried = carried_stage.for_case(case)
        if carried_stage.letters_sent(carried):
            # The notice period runs from the previous manager's last notice.
            return carried_stage.notice_day(carried) + datetime.timedelta(days=days)
        return timezone.localdate(case.opened_at)
    return last.generated_on + datetime.timedelta(days=days)


def generate_case_letter(case: CollectionCase, *, actor, request=None) -> tuple[bytes, str]:
    """The next notice in the sequence, as a PDF to print and mail; logged,
    and the case moves to the matching step. A copy is emailed to the owners
    who accepted email notice (D153). Never from a case opened before the home
    was sold: it is about the previous owner's account."""
    from ledger import letters, notice_email
    from ledger.services import COLLECTION, past_due

    require(actor, "collections.manage")
    from core import conflicts

    conflicts.refuse(
        actor, case, area="collection", action="letter", request=request, error=AccountingError
    )
    if case.state in ("closed", "referred"):
        raise AccountingError("This case is closed or referred.")
    from ledger import carried_stage, collection_holds

    if carried_stage.with_attorney(case.lot_id):
        raise AccountingError(carried_stage.ATTORNEY_REFUSAL)
    if held := collection_holds.refusal(case.lot_id):
        raise AccountingError(held)
    with transaction.atomic():
        # Locked so a double-click cannot record the same letter twice (BUG-013).
        case = CollectionCase.objects.unscoped("letter").select_for_update().get(pk=case.pk)
        if case.state in ("closed", "referred"):
            raise AccountingError("This case is closed or referred.")
        if case.state == "payment_plan":
            raise AccountingError(
                "This home is on a payment plan: no notice goes out while the plan stands."
            )
        from ledger.collection_policy import is_sellers_case

        if is_sellers_case(case):
            raise AccountingError(
                "This home was sold since the case was opened, so its notice would go to the new "
                "owners. Write to the former owners from Former owners still owing, on the "
                "Collections page, and close this case or refer it once it can be."
            )
        kind = next_letter(case)
        if kind is None:
            raise AccountingError("All three notices have been generated; the board decides next.")
        due = letter_due_on(case)
        if kind != LetterKind.FIRST and due and due > timezone.localdate():
            raise AccountingError(
                f"The notice period from the last letter runs until {due:%B %-d}; "
                "the next letter can go out then."
            )
        owed = past_due(case.lot_id, account=CURRENT)  # the current owners' account
        if owed <= 0:
            raise AccountingError("This account is not past due.")
        from ledger import go_live

        if go_live.past_due_not_held(case.lot_id, account=CURRENT) <= 0:
            raise AccountingError(
                "Nothing past due is due a notice: "
                f"{go_live.notice_words(case.lot_id, account=CURRENT)}. "
                "No new notice until then."
            )
        owed = go_live.amount_to_ask(case.lot_id, account=CURRENT)  # as the letter says
        data = letters.notice_pdf(case.lot, kind)
        # A copy by email to the owners who accepted email notice (D153)
        # and, for collection letters only, to every other owner's email on
        # file, login or not (owner 2026-12-17); the mailed letter stays official.
        to = notice_email.collection_recipients(case.lot_id)
        CollectionLetter.objects.create(
            case=case,
            kind=kind,
            amount_cents=owed,
            generated_by=_user(actor),
            generated_on=timezone.localdate(),
            emailed_to=len(to),
        )
        notice_email.send_after_commit(kind=kind, owed_cents=owed, pdf=data, to=to)
        action = _TRANSITION_FOR[kind]
        if action in [t.action for t in COLLECTION.available(case, actor)]:
            COLLECTION.apply(case, action, actor=actor, request=request)
    record_event(
        "ledger.notice_generated",
        actor=_user(actor),
        request=request,
        target=case.lot,
        metadata={"kind": kind, "lot_id": case.lot_id, "emailed": len(to)},
    )
    return data, kind


def letters_due(today=None) -> list[dict]:
    """Open cases whose next notice is due (for the collections page and My items)."""

    today = today or timezone.localdate()
    out = []
    with system_access("letters due"):
        cases = list(
            CollectionCase.objects.exclude(
                state__in=("closed", "referred", "payment_plan")
            ).select_related("lot")
        )
    from ledger.collection_policy import is_sellers_case

    for case in cases:
        kind = next_letter(case)
        due = letter_due_on(case)
        if kind and due and due <= today and not is_sellers_case(case):
            out.append({"case": case, "kind": kind, "due_on": due})
    return out
