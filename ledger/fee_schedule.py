"""Fees and fines (D-FEES, owner 2026-12-17): every charge an owner can be
asked to pay besides the {term}, in one schedule.

Each fee keeps its setting where it is used (Dues, Collection policy,
Resale, Online payments, Interest on overdue balances); this module reads
them, so the schedule is never a second copy of a number. For each fee:
what it is today, when it applies, the governing rule or board resolution
behind it (the setting's citation), whether it is charged now, and for the
board how it is booked: its income account and fund, its budget line,
whether it earns interest, and the setting to change it.

The same rows give owners the read-only schedule ("nothing you can be
charged is hidden") and the resale certificate's item 3, "other fees
payable by unit owners" (68 Pa.C.S. § 5407(a)(3)).

Fines: the portal never charges one (violations are tracked only). Under
the Act a fine needs notice and a chance to be heard (§ 5302(a)(11)), and
the governing documents decide whether there is a fine schedule at all; the
row says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.rules import INTEREST_MAX_BP, rule, rule_with_citation
from community.terms import term_text
from core import features
from core.money import format_cents
from core.scoping import internal
from ledger.models import FEE_INCOME_KEYS, AccountingSetup, IncomeSource

ACT = "68 Pa.C.S."
# Fees, charges, late charges, fines and interest charged under § 5302(a)(10)
# to (12) are enforceable as assessments (§ 5315(a)).
LIEN = f"Part of the association's lien on the home if unpaid ({ACT} § 5315(a))"
NOT_OWED = "Never owed: paid with the payment it is added to"
CHARGED, NOT_CHARGED = "charged", "not_charged"
NO_CITATION = (
    "Its setting has no citation yet: nothing is charged until the board records where the "
    "governing documents or its resolution allow it."
)
FUND_WORDS = {"operating": "Operating fund", "reserve": "Reserve fund"}
BUDGET_WORDS = dict(IncomeSource.choices)


@dataclass
class Fee:
    key: str
    name: str
    amount: str
    applies: str
    status: str
    authority: str
    who_pays: str = "The owners of the home"
    why_not: str = ""
    upcoming: bool = False  # adopted, charged from a later day
    # Board only.
    account: str = ""
    fund: str = "operating"
    budget: str = ""
    earns_interest: str = "No"
    lien: str = LIEN
    settings: list[tuple[str, str]] = field(default_factory=list)
    # Printed on the resale certificate's item 3 while charged.
    on_certificate: bool = True

    @property
    def charged(self) -> bool:
        return self.status == CHARGED

    @property
    def fund_words(self) -> str:
        return FUND_WORDS.get(self.fund, self.fund)

    @property
    def status_words(self) -> str:
        return "Charged" if self.charged else "Not charged"


def _setting(key: str, label: str) -> tuple[str, str]:
    return (term_text(label), f"{reverse('community_settings')}#rule-{key}")


def _cited(key: str) -> tuple[object, str]:
    value, citation = rule_with_citation(key)
    return value, (citation or "").strip()


def _authority(citation: str, fallback: str = "No citation recorded yet") -> str:
    return citation or fallback


def _percent(bp: int) -> str:
    return f"{bp / 100:g}%"


def _days(n, what: str) -> str:
    return f"{n} day{'s' if n != 1 else ''} {what}" if n is not None else what


def _budget_source(key: str) -> str:
    for source, keys in FEE_INCOME_KEYS.items():
        if key in keys:
            return source
    return IncomeSource.OTHER


def _budget_words(gl_key: str) -> str:
    source = _budget_source(gl_key)
    own = BUDGET_WORDS[source]
    if source == IncomeSource.OTHER:
        return BUDGET_WORDS[IncomeSource.OTHER]
    return f"{own} (its own line), else {BUDGET_WORDS[IncomeSource.OTHER]}"


def _late_fee(gl, include_fees: bool) -> Fee:
    cents, citation = _cited("late_fee.cents")
    grace = rule("late_fee.grace_days")
    special = bool(rule("special_assessment.late_fees"))
    cited = bool((citation or "").strip())  # none without the resolution (D-LATE-FEE-AUTO)
    on = bool(cents) and cited and settings.LEDGER_LATE_FEES_ENABLED
    why = ""
    if not cents:
        why = "The board has set no late fee."
    elif not cited:
        why = "The board resolution that sets it isn't recorded yet."
    elif not settings.LEDGER_LATE_FEES_ENABLED:
        why = "Late fees are switched off on this server."
    applies = term_text(
        "Once for each month's {term} still unpaid "
        + (f"{grace} days after its due date" if grace is not None else "after its due date")
        + (", and once for each special assessment installment" if special else "")
        + "."
    )
    if rule("payment_plan.suspend_late_fees"):
        applies += " Not while the owner keeps to a payment plan."
    return Fee(
        key="late_fee",
        name="Late fee",
        amount=format_cents(cents) if cents else "None",
        applies=applies,
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        account=gl.get("late_fee", ""),
        budget=_budget_words("late_fee"),
        earns_interest="Yes" if include_fees else "No",
        settings=[
            _setting("late_fee.cents", "Late fee"),
            _setting("late_fee.grace_days", "Grace days"),
            _setting("special_assessment.late_fees", "On special assessments"),
        ],
    )


def _interest(gl, include_fees: bool, request=None) -> Fee:
    bp, citation = _cited("interest.annual_rate_bp")
    cap = rule("interest.max_annual_rate_bp")
    grace = rule("interest.grace_days")
    feature = features.enabled("overdue_interest", request)
    too_high = bool(bp) and int(bp) > min(
        INTEREST_MAX_BP, INTEREST_MAX_BP if cap is None else int(cap)
    )
    on = bool(bp) and feature and not too_high
    why = ""
    if not feature:
        why = "Interest on overdue balances is switched off (Features)."
    elif not bp:
        why = "The board has set no interest rate."
    elif too_high:  # as ``interest.Policy.problem``: nothing is posted at such a rate
        why = "The rate on record is above the highest one allowed, so nothing is charged."
    what = "past-due balances, late fees and earlier interest" if include_fees else "{terms}"
    applies = term_text(
        f"Simple interest on past-due {what} "
        + (f"from {grace} days after the due date" if grace is not None else "")
        + ", posted monthly at one twelfth of the yearly rate."
    ).replace("  ", " ")
    if rule("interest.suspend_on_payment_plan"):
        applies += " Not while the owner keeps to a payment plan."
    return Fee(
        key="interest",
        name="Interest on overdue balances",
        amount=f"{_percent(int(bp))} a year" if bp else "None",
        applies=applies,
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        account=gl.get("interest", ""),
        budget=_budget_words("interest"),
        earns_interest="Yes (interest on interest)" if include_fees else "No",
        settings=[
            _setting("interest.annual_rate_bp", "Yearly rate"),
            _setting("interest.include_fees", "Interest on fees"),
        ],
    )


def _returned_check(gl, include_fees: bool) -> Fee:
    cents, citation = _cited("collections.returned_check_fee_cents")
    # Charged only as the posting service does: an amount with its citation
    # (returned_checks.record refuses one without; Aikido PR 210).
    on = bool(cents) and bool(citation)
    why = ""
    if not cents:
        why = "The board has set no returned check fee."
    elif not citation:
        why = NO_CITATION
    return Fee(
        key="returned_check_fee",
        name="Returned check fee",
        amount=format_cents(cents) if cents else "None",
        applies="When the bank returns a check or bank payment unpaid. The payment is taken "
        "back as well.",
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        account=gl.get("returned_check_fee", ""),
        budget=_budget_words("returned_check_fee"),
        earns_interest="No",
        settings=[_setting("collections.returned_check_fee_cents", "Returned check fee")],
    )


def _mailing_costs(gl) -> Fee:
    allowed, citation = _cited("collections.mailing_costs_chargeable")
    on = bool(allowed) and bool(citation)  # as collection_costs.allowed()
    return Fee(
        key="mailing_costs",
        name="Mailing cost of collection notices",
        amount="What the notice cost to mail" if on else "None",
        applies="When a delinquency notice is mailed: the mail service's price, or the "
        "postage for a notice mailed by hand.",
        status=CHARGED if on else NOT_CHARGED,
        why_not=""
        if on
        else (NO_CITATION if allowed else "The board has not allowed mailing costs to be charged."),
        authority=_authority(citation),
        account=gl.get("legal_cost", ""),
        budget=_budget_words("legal_cost"),
        settings=[_setting("collections.mailing_costs_chargeable", "Mailing costs")],
    )


def _legal_costs(gl, request=None) -> Fee:
    allowed, citation = _cited("legal.costs_chargeable")
    on = bool(allowed) and bool(citation)  # as legal.charge_cost refuses
    feature = features.enabled("collections_legal", request)
    why = ""
    if not feature:
        why = "Legal collection is switched off (Features)."
    elif not allowed:
        why = "The board has not allowed collection costs to be charged."
    elif not citation:
        why = NO_CITATION
    return Fee(
        key="legal_costs",
        name="Collection costs and attorney fees",
        amount="The actual cost" if on and feature else "None",
        applies="When an account is with counsel for collection: each cost is charged by a "
        "board member, one at a time.",
        status=CHARGED if on and feature else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        account=gl.get("legal_cost", ""),
        budget=_budget_words("legal_cost"),
        settings=[_setting("legal.costs_chargeable", "Collection costs")],
    )


def _resale(gl) -> Fee:
    cents, citation = _cited("resale.fee_cents")
    return Fee(
        key="resale_fee",
        name="Resale certificate fee",
        amount=format_cents(cents) if cents else "None",
        applies=f"When a seller asks for a resale certificate ({ACT} § 5407).",
        status=CHARGED if cents else NOT_CHARGED,
        why_not="" if cents else "The board has set no resale certificate fee.",
        authority=_authority(citation),
        who_pays="The seller",
        account=gl.get("resale_fee", ""),
        budget=BUDGET_WORDS[IncomeSource.RESALE_FEES],
        settings=[_setting("resale.fee_cents", "Resale certificate fee")],
    )


def _surcharge(gl, request=None) -> Fee:
    from payments import services as payment_services

    bp = payment_services.surcharge_bp()
    _value, citation = _cited(payment_services.SURCHARGE_RULE)
    feature = features.enabled("online_payments", request)
    # As checkout: no surcharge while the credit card cost is set to zero
    # (payments.services.surcharge; Aikido PR 210).
    on = feature and payment_services.surcharge_applies()
    why = ""
    if not feature:
        why = "Online payments are switched off (Features)."
    elif not bp:
        why = "The board has set no surcharge."
    elif not on:
        why = "The credit card processing cost is set to zero, so no surcharge is added."
    return Fee(
        key="card_surcharge",
        name="Credit card surcharge",
        amount=f"{_percent(bp)} of the payment" if bp else "None",
        applies="Only when paying online by credit card, shown before the owner pays; never "
        "more than the association's cost of that payment. Bank and debit card payments "
        "never carry a fee.",
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        who_pays="The person paying by credit card",
        account=gl.get("card_surcharge", ""),
        budget=_budget_words("card_surcharge"),
        lien=NOT_OWED,
        settings=[_setting(payment_services.SURCHARGE_RULE, "Credit card surcharge")],
    )


def _check_fee(gl, request=None) -> Fee:
    from payments import services as payment_services

    cents, citation = _cited(payment_services.CHECK_FEE_RULE)
    accepted = payment_services.checks_accepted(request)
    on = bool(cents) and bool(citation) and accepted
    why = ""
    if not cents:
        why = "The board has set no check fee."
    elif not citation:
        why = "The fee needs the board resolution that sets it."
    elif not accepted:
        why = "Checks are not accepted now."
    return Fee(
        key="check_fee",
        name="Check payment fee",
        amount=format_cents(cents) if cents else "None",
        applies="Each time a payment by check is recorded, while the association accepts "
        "checks. Owners are told wherever they are told how to pay by check. Taken back if "
        "the bank returns the check.",
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        authority=_authority(citation),
        account=gl.get("check_fee", ""),
        budget=_budget_words("check_fee"),
        settings=[
            _setting(payment_services.CHECK_FEE_RULE, "Check fee"),
            _setting(payment_services.ACCEPT_CHECKS_RULE, "Accept checks"),
        ],
    )


def _paper_fee(gl) -> Fee:
    """D-PAPERFEE (0.128.0): read from comms.paper_fee, the one place it is
    decided."""
    from comms import paper_fee

    fee = paper_fee.current()
    _cents, citation = _cited(paper_fee.FEE_RULE)
    every_home = not paper_fee.choice_counts()
    today = timezone.localdate()
    # Charged from its first day only, as mailing it does (Aikido PR 210).
    on = fee is not None and not every_home and fee.in_force(today)
    why = ""
    if fee is None:
        why = "The board has set no paper statement fee, its first day and the resolution for both."
    elif every_home:
        why = "Every home gets a paper statement each month, so nobody asks for one."
    elif not on:
        why = f"It starts on {fee.starts:%B} {fee.starts.day}, {fee.starts.year}."
    applies = (
        "For each monthly statement mailed to an owner who asked on My profile for a paper "
        "statement every month, even when nothing is owed. A statement mailed because the "
        "home owes is free, and so is everything else the association mails."
    )
    if fee is not None:
        applies += f" From {fee.starts:%B} {fee.starts.day}, {fee.starts.year}."
    return Fee(
        key="paper_fee",
        name="Paper statement fee",
        amount=fee.amount if fee is not None else "None",
        applies=applies,
        status=CHARGED if on else NOT_CHARGED,
        why_not=why,
        upcoming=fee is not None and not every_home and not on,
        authority=_authority(fee.citation if fee is not None else citation),
        account=gl.get("paper_fee", ""),
        budget=_budget_words("paper_fee"),
        settings=[
            _setting(paper_fee.FEE_RULE, "Paper statement fee"),
            _setting(paper_fee.FROM_RULE, "Paper statement fee from"),
        ],
    )


def _capital(gl) -> Fee:
    from ledger import capital_contribution

    t = capital_contribution.terms()
    return Fee(
        key="capital_contribution",
        name="Capital contribution on a sale",
        amount=f"{format_cents(t.amount_cents)} ({t.basis})" if t else "None",
        applies="When a sale is recorded, unless the board exempts the transfer. It is not an "
        "advance payment of assessments.",
        status=CHARGED if t else NOT_CHARGED,
        why_not="" if t else "The governing rules set no capital contribution.",
        authority=_authority(t.citation if t else ""),
        who_pays="The buyer",
        account=gl.get("capital_contrib", ""),
        fund="reserve",
        budget=BUDGET_WORDS[IncomeSource.CAPITAL],
        settings=[
            _setting("resale.capital_contribution_cents", "Fixed amount"),
            _setting("resale.capital_contribution_months", "Months of the {term}"),
        ],
        # The certificate states it in its own sentence (capital_contribution).
        on_certificate=False,
    )


def _chargebacks(gl) -> Fee:
    return Fee(
        key="chargeback",
        name="Charge-back of a cost",
        amount="The cost the association paid",
        applies="When the association pays for damage or work an owner is responsible for "
        "and a governing rule lets it charge the cost back; a second board member approves "
        "each one and the owners are told.",
        status=CHARGED,
        authority="The rule named on each charge-back",
        account=gl.get("other_charge", ""),
        budget=BUDGET_WORDS[IncomeSource.OTHER],
        lien=f"{LIEN}, where the governing documents make it an assessment against the home",
        on_certificate=False,
    )


def _fines() -> Fee:
    return Fee(
        key="fines",
        name="Fines for violations",
        amount="None",
        applies="The portal tracks violation notices only and never charges a fine.",
        status=NOT_CHARGED,
        why_not="A fine needs a fine schedule the governing documents allow, notice and a "
        f"chance to be heard ({ACT} § 5302(a)(11)).",
        authority=f"{ACT} § 5302(a)(11)",
        on_certificate=False,
    )


@internal("fees and fines: schedule")
def schedule(request=None, *, with_accounts: bool = True) -> list[Fee]:
    """Every owner charge besides the {term}, charged ones first.
    ``with_accounts=False`` leaves the accounts out (a count needs none)."""
    gl = AccountingSetup.get().accounts() if with_accounts else {}
    include_fees = bool(rule("interest.include_fees"))
    rows = [
        _late_fee(gl, include_fees),
        _interest(gl, include_fees, request),
        _returned_check(gl, include_fees),
        _mailing_costs(gl),
        _legal_costs(gl, request),
        _resale(gl),
        _surcharge(gl, request),
        _check_fee(gl, request),
        _paper_fee(gl),
        _capital(gl),
        _chargebacks(gl),
        _fines(),
    ]
    return sorted(rows, key=lambda f: not f.charged)


@internal("fees and fines: certificate item 3")
def certificate_text(request=None) -> str:
    """The resale certificate's item 3 ("other fees payable by unit
    owners", § 5407(a)(3)) from the schedule: each fee charged today with its
    amount, when it applies and its authority; "None" when nothing is."""
    lines = []
    for fee in schedule(request):
        if not (fee.charged and fee.on_certificate):
            continue
        cite = f" ({fee.authority})" if fee.authority != _authority("") else ""
        lines.append(f"{fee.name}: {fee.amount}. {fee.applies}{cite}")
    return "\n".join(lines) or "None"
