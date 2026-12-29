"""Capital contribution on a sale (0.55.0, owner-approved).

Many Declarations have the buyer of a home pay the association a capital
contribution when title transfers (also called a working-capital or
initiation fee; the association's own history books it as "Initiation
Funds" in the reserve). The amount, the fund and the exemptions are
governing rules with their citation (``community/rules.py``, group Resale):

* ``resale.capital_contribution_cents``: a fixed amount; when empty,
* ``resale.capital_contribution_months``: that many months of the monthly
  charge in effect on the transfer date (``ledger.dues``); neither set
  (or 0): no contribution;
* ``resale.capital_contribution_fund``: always ``reserve`` (D-CAPRES, owner
  2026-12-12: never operating income); contributions recorded before then
  keep the fund they were recorded with (append-only);
* ``resale.capital_contribution_exemptions``: the kinds of transfer the
  board may exempt (spouse, own trust, estate by default).

The buyer pays, never the seller. The resale certificate states the
contribution due (``certificate_text``). When the board records the
transfer (``community.services.transfer_lot``) it says how the contribution
is settled, and ``record_on_transfer`` keeps that with the sale
(append-only ``CapitalContribution``):

* **charge**: a ``capital_contrib`` charge on the buyers' new ownership
  account, dated the transfer date, described with the fund and citation
  (what owners see on their account);
* **closing**: collected at closing by the title company: the same charge,
  and a payment with the title company's check number (never a bank
  account number) that settles it;
* **exempt**: nothing is posted; a board member other than the one who
  recorded the transfer approves the exemption, or declines it and the
  charge is posted then (``decide``). Initial setup mode lets one board
  member with a fresh second factor decide alone (D112). Nobody decides on a
  sale they are a party to, as buyer or seller (D65).

In the books (``ledger.accounting.journal_lines``) the charge debits owner
receivables (operating) and credits the ``capital_contrib`` account of the
Accounting setup (standard "4600 Capital contributions", in the chart of
accounts) in the contribution's fund; the two funds balance through the
interfund account.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from community.rules import REGISTRY, choice_values, rule, rule_with_citation
from core import conflicts, locks
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from ledger.models import (
    CapitalContribution,
    CapitalContributionDecision,
    CapitalContributionEntry,
    ContributionMethod,
    EntryKind,
    LedgerEntry,
    PaymentApplication,
)

AMOUNT_RULE = "resale.capital_contribution_cents"
MONTHS_RULE = "resale.capital_contribution_months"
FUND_RULE = "resale.capital_contribution_fund"
EXEMPTIONS_RULE = "resale.capital_contribution_exemptions"
FUND_WORDS = {"reserve": "reserve fund", "operating": "operating fund"}
# A check number or short reference; long digit runs look like bank account
# numbers and are refused (never stored).
_REFERENCE = re.compile(r"^[A-Za-z0-9 #./-]{1,40}$")
_LONG_DIGITS = re.compile(r"[0-9]{9,}")

RULE = "ledger.capital_contribution"  # its approval rule (D181, core.approval_rules)


def _spec(name: str, description: str, *fields: str) -> None:
    audit_actions.register(audit_actions.ActionSpec(name, description, frozenset(fields)))


_spec(
    "capital_contribution.recorded",
    "Capital contribution recorded with a sale",
    "lot_id",
    "method",
    "amount_cents",
    "fund",
)
_spec(
    "capital_contribution.exemption_decided",
    "Capital contribution exemption decided",
    "lot_id",
    "approved",
    "alone",
)


class ContributionError(ValueError):
    """A refusal with a message safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


@dataclass(frozen=True)
class Terms:
    amount_cents: int
    fund: str
    basis: str
    citation: str
    exemptions: tuple[tuple[str, str], ...]
    # In months of the monthly amount: how many, and for a transfer on which day.
    months: int = 0
    on: datetime.date | None = None

    @property
    def fund_words(self) -> str:
        return FUND_WORDS.get(self.fund, self.fund)


def exemption_choices() -> tuple[tuple[str, str], ...]:
    spec = REGISTRY[EXEMPTIONS_RULE]
    raw = rule(EXEMPTIONS_RULE) or ""
    chosen = choice_values(spec, raw)
    labels = dict(spec.choices)
    return tuple((k, labels[k]) for k in chosen)


def terms(on: datetime.date | None = None) -> Terms | None:
    """The contribution a sale on that day (today when not given) carries, or
    None when the governing rules set none. In months, it follows the monthly
    amount in effect on the transfer date, so a sale recorded ahead of a
    budget's change, or after it, charges what the page showed."""
    months = None
    fixed, fixed_cite = rule_with_citation(AMOUNT_RULE)
    if fixed:
        amount, basis, citation = fixed, "fixed amount", fixed_cite
    else:
        months, months_cite = rule_with_citation(MONTHS_RULE)
        # From the adopted schedule (CodeRabbit sweep: a budget changes the
        # schedule, not the starting rule).
        from ledger.dues import current_amount, rate_for, this_month

        # A sale dated before the first scheduled amount uses today's; a month the
        # schedule sets to nothing stays at nothing (CodeRabbit, PR 463).
        month = this_month(on)
        dues = current_amount(month)
        if not dues and rate_for(month.year, month.month) is None:
            dues = current_amount()
        if not months or not dues:
            return None
        from community.terms import official_term

        # The resale record: the covenants' official title (D-EVERYDAY-TERM).
        term = official_term().variants()["term"]
        amount = months * dues
        basis = f"{months} month{'s' if months != 1 else ''} of the {format_cents(dues)} {term}"
        citation = months_cite
    # Always the reserve fund (D-CAPRES, owner 2026-12-12): capital
    # contributions never count as operating income, whatever an old setting says.
    fund = "reserve"
    if fund not in FUND_WORDS:
        fund = "reserve"
    return Terms(
        int(amount),
        fund,
        basis[:120],
        (citation or "")[:200],
        exemption_choices(),
        months=int(months or 0),
        on=on or timezone.localdate(),
    )


def resale_date(expected: datetime.date | None) -> datetime.date:
    """The transfer date a resale certificate states the contribution for:
    the expected settlement, or today when it is not known or has passed."""
    today = timezone.localdate()
    return max(expected, today) if expected else today


def date_words(t: Terms) -> str:
    """For a contribution in months: the transfer date the stated amount is
    for, and the amount after the next scheduled change ("" when fixed). The
    buyer is charged the transfer date's amount, so the certificate says it."""
    if not t.months or t.on is None:
        return ""
    from django.utils.formats import date_format

    from ledger import dues

    words = f" This is the amount for a transfer on {date_format(t.on, 'F j, Y')}"
    change = dues.next_change(t.on)
    if change:
        cents = t.months * (change["amount_cents"] or 0)
        words += (
            f"; for a transfer from {date_format(change['month'], 'F j, Y')} it is "
            f"{format_cents(cents) if cents else 'nothing'}"
        )
    return words + "."


def later_words(on: datetime.date | None = None) -> str:
    """When a transfer on that day carries none because the schedule sets the monthly
    amount to nothing, and a later scheduled amount brings the contribution back: the
    certificate says so, since the closing may slip (catch-up #464 SIR-1031). "" otherwise."""
    if terms(on) is not None:
        return ""
    months, cite = rule_with_citation(MONTHS_RULE)
    if not months:
        return ""
    from django.utils.formats import date_format

    from ledger import dues

    on = on or timezone.localdate()
    change = dues.next_change(on)
    if not change or not change["amount_cents"]:
        return ""
    return (
        f"No capital contribution is due for a transfer on {date_format(on, 'F j, Y')}; for a "
        f"transfer from {date_format(change['month'], 'F j, Y')} the buyer pays the Association "
        f"{format_cents(months * change['amount_cents'])} to the {FUND_WORDS['reserve']}"
        f"{f' ({cite})' if cite else ''}."
    )


def certificate_text(on: datetime.date | None = None) -> str:
    """The resale certificate's sentence for a transfer on that day (plain;
    the certificate bolds the figures), or "" when there is no contribution."""
    t = terms(on)
    if t is None:
        return later_words(on)
    cite = f" ({t.citation})" if t.citation else ""
    exempt = ", ".join(label.lower() for _k, label in t.exemptions)
    return (
        f"On the transfer of title the buyer pays the Association a capital contribution of "
        f"{format_cents(t.amount_cents)} ({t.basis}) to the {t.fund_words}{cite}. It is not an "
        f"advance payment of assessments.{date_words(t)}"
        + (f" Transfers the board may exempt: {exempt}." if exempt else "")
    )


def charge_description(c: CapitalContribution) -> str:
    cite = f" ({c.citation})" if c.citation else ""
    return f"Capital contribution to the {FUND_WORDS.get(c.fund, c.fund)}{cite}"[:200]


# --- Recording with a transfer ---------------------------------------------------------


def _posting_date(day):
    """The transfer date, or today when that month is closed (D70: nothing
    posts into a closed month)."""
    from ledger.books.periods import is_closed

    return timezone.localdate() if is_closed(day) else day


def _post(c: CapitalContribution, *, actor, collected: bool, on=None) -> list[LedgerEntry]:
    on = _posting_date(on or c.transfer_date)
    charge = LedgerEntry.objects.create(
        lot_id=c.lot_id,
        account_id=c.account_id,
        posted_on=on,
        kind=EntryKind.CAPITAL_CONTRIBUTION,
        amount_cents=c.amount_cents,
        description=charge_description(c),
        posted_by=_user(actor),
    )
    CapitalContributionEntry.objects.create(contribution=c, entry=charge, role="charge")
    out = [charge]
    if collected:
        payment = LedgerEntry(
            lot_id=c.lot_id,
            account_id=c.account_id,
            posted_on=on,
            kind=EntryKind.PAYMENT,
            amount_cents=-c.amount_cents,
            description="Capital contribution paid at closing (title company)",
            reference=c.check_reference[:40],
            posted_by=_user(actor),
        )
        payment._apply_to = [charge.pk]  # read by ledger.allocation
        payment.save()
        CapitalContributionEntry.objects.create(contribution=c, entry=payment, role="payment")
        out.append(payment)
    return out


def clean_reference(value: str) -> str:
    value = " ".join((value or "").split())
    if not value:
        raise ContributionError("Enter the title company's check number or reference.")
    if not _REFERENCE.match(value) or _LONG_DIGITS.search(value.replace(" ", "")):
        raise ContributionError(
            "Enter a check number or short reference, never a bank account number."
        )
    return value


@internal("ledger service")
def record_on_transfer(
    *,
    lot,
    account,
    seller_account=None,
    transfer_date,
    method: str = ContributionMethod.CHARGE,
    check_reference: str = "",
    exemption: str = "",
    exemption_reason: str = "",
    actor,
    request=None,
) -> CapitalContribution | None:
    """Keep the sale's capital contribution (called by the transfer, in its
    transaction). None when the rules set no contribution."""
    if actor is not SYSTEM:
        require(actor, "ownership.manage")
    t = terms(transfer_date)
    if t is None:
        return None
    method = method or ContributionMethod.CHARGE
    if method not in ContributionMethod.values:
        raise ContributionError("Choose how the capital contribution is settled.")
    reference = clean_reference(check_reference) if method == ContributionMethod.CLOSING else ""
    reason = " ".join((exemption_reason or "").split())[:300]
    if method == ContributionMethod.EXEMPT:
        if actor is SYSTEM:
            # Review 0.85.0 (Info 14): an exemption is decided by a second
            # board member after the one who recorded it; with no recorder,
            # one board member would decide it alone.
            raise ContributionError(
                "An exemption is recorded by a board member, never by the portal itself."
            )
        if exemption not in dict(t.exemptions):
            raise ContributionError(
                "Choose the type of transfer the exemption is for, from the Declaration's list."
            )
        if not reason:
            raise ContributionError("Give the reason for the exemption.")
    else:
        exemption, reason = "", ""
    try:
        with transaction.atomic():
            c = CapitalContribution.objects.create(
                lot=lot,
                account=account,
                seller_account=seller_account,
                transfer_date=transfer_date,
                amount_cents=t.amount_cents,
                fund=t.fund,
                basis=t.basis,
                citation=t.citation,
                method=method,
                check_reference=reference,
                exemption=exemption,
                exemption_reason=reason,
                recorded_by=_user(actor),
            )
            if method != ContributionMethod.EXEMPT:
                _post(c, actor=actor, collected=method == ContributionMethod.CLOSING)
    except IntegrityError as exc:
        raise ContributionError("This sale's capital contribution is already recorded.") from exc
    record_event(
        "capital_contribution.recorded",
        actor=_user(actor),
        request=request,
        target=c,
        metadata={
            "lot_id": lot.pk,
            "method": method,
            "amount_cents": t.amount_cents,
            "fund": t.fund,
        },
    )
    return c


# --- A sale that moved to another day, or fell through (D-SALE-MOVED) --------------------


def _standing(c: CapitalContribution, role: str) -> LedgerEntry | None:
    """The contribution's charge or closing payment that still counts, or None."""
    row = (
        CapitalContributionEntry.objects.filter(
            contribution=c, role=role, entry__reversed_by__isnull=True
        )
        .select_related("entry")
        .order_by("-pk")
        .first()
    )
    return row.entry if row else None


def _lock_entries(c: CapitalContribution) -> None:
    """Before reading which of them stand: one being reversed by hand finishes first."""
    ids = CapitalContributionEntry.objects.filter(contribution=c).values_list("entry_id", flat=True)
    if ids:
        locks.lock(LedgerEntry, *ids)


def _reverse(entry: LedgerEntry, why: str, *, actor, defer: bool = False) -> LedgerEntry:
    """``defer``: ``allocation.post_moved`` applies it, together with the copies."""
    from ledger.books.periods import open_date

    reversal = LedgerEntry(
        lot_id=entry.lot_id,
        posted_on=open_date(entry.posted_on),  # never into a closed month (D70)
        kind=EntryKind.REVERSAL,
        amount_cents=-entry.amount_cents,
        reverses=entry,
        description=f"{why}: #{entry.pk}"[:200],
        posted_by=_user(actor),
    )
    reversal._defer_allocation = defer
    reversal.save()
    return reversal


@internal("ledger service")
def sale_moved(account_id: int, to: datetime.date, *, actor) -> None:
    """The recorded sale moved to another day: the contribution (and the title
    company's payment of it) is dated that day too, by a reversal and a copy
    on the same account. The amount stays as recorded. A payment already in
    the bank keeps its day, as the bank has it, and pays the charge's copy."""
    from ledger import allocation
    from ledger.services import payment_banked

    c = CapitalContribution.objects.filter(account_id=account_id).first()
    if c is None:
        return
    _lock_entries(c)
    on = _posting_date(to)
    banked = _standing(c, "payment")
    if banked is not None and not payment_banked(banked):
        banked = None
    roles = ("charge",) if banked is not None else ("charge", "payment")
    entries = [(role, _standing(c, role)) for role in roles]
    entries = [(role, e) for role, e in entries if e is not None and e.posted_on != on]
    if not entries:
        return
    with transaction.atomic():
        why = "Moved to the new day of the sale"
        reversals = [_reverse(entry, why, actor=actor, defer=True) for _role, entry in entries]
        copies = [banked] if banked is not None else []
        for role, entry in entries:
            copy = LedgerEntry(
                lot_id=entry.lot_id,
                account_id=entry.account_id,
                posted_on=on,
                kind=entry.kind,
                amount_cents=entry.amount_cents,
                description=entry.description,
                reference=entry.reference,
                moved_from=entry,
                posted_by=_user(actor),
            )
            copy._defer_allocation = True  # applied below, all together
            copy.save()
            CapitalContributionEntry.objects.create(contribution=c, entry=copy, role=role)
            copies.append(copy)
        charge = _standing(c, "charge")
        allocation.post_moved(
            c.lot_id,
            [(e, [charge.pk] if charge and e.amount_cents < 0 else []) for e in copies],
            reversals,
        )


@internal("ledger service")
def take_back_unheld(lot_id: int, *, actor) -> int:
    """A sale whose owners never held the home (it ended the day it began: it
    fell through, or was recorded on the wrong home) owes no contribution: the
    charge is reversed, and the title company's payment with it unless the
    bank already has that check (then it stays as a credit to refund). Run
    after every change of the home's account periods. Returns how many."""
    from ledger.services import payment_banked

    count = 0
    unheld = CapitalContribution.objects.filter(
        lot_id=lot_id, account__closed_on=F("account__opened_on")
    )
    for c in unheld:
        _lock_entries(c)
        charge, payment = _standing(c, "charge"), _standing(c, "payment")
        if payment is not None and payment_banked(payment):
            payment = None
        for entry in (charge, payment):
            if entry is not None:
                _reverse(entry, "The sale did not go ahead", actor=actor)
                count += 1
    return count


@internal("ledger service")
def recorded_amount(account_id: int) -> int | None:
    """The contribution recorded for the sale that opened this account, or None."""
    return (
        CapitalContribution.objects.filter(account_id=account_id)
        .exclude(decision__approve=True)
        .values_list("amount_cents", flat=True)
        .first()
    )


@internal("ledger service")
def was_exempt(account_id: int) -> bool:
    """The board approved an exemption for the sale that opened this account."""
    return CapitalContribution.objects.filter(
        account_id=account_id, decision__approve=True
    ).exists()


def entry_ids(lot_id: int) -> set[int]:
    """The entries of the home's contributions, and the payments that ever paid
    one (a buyer's own check): always the buyers' of that sale, whatever day it
    is dated, so a change of dates never moves them."""
    own = set(
        CapitalContributionEntry.objects.unscoped("contributions stay with their sale")
        .filter(contribution__lot_id=lot_id)
        .values_list("entry_id", flat=True)
    )
    if not own:
        return own
    # Undone applications count too: a sale moved to another day has just reversed
    # the charge the check paid.
    paid = PaymentApplication.objects.unscoped("contributions stay with their sale")
    return own | set(
        paid.filter(lot_id=lot_id, charge_id__in=own).values_list("source_id", flat=True)
    )


# --- The exemption decision -------------------------------------------------------------


def status(c: CapitalContribution) -> str:
    """charged, paid_at_closing, awaiting, exempt, charged_after_decline or called_off."""
    if _unheld(c):
        return "called_off"
    if c.method == ContributionMethod.CHARGE:
        return "charged"
    if c.method == ContributionMethod.CLOSING:
        return "paid_at_closing"
    decision = CapitalContributionDecision.objects.filter(contribution=c).first()
    if decision is None:
        return "awaiting"
    return "exempt" if decision.approve else "charged_after_decline"


def _buyers_account(c: CapitalContribution):
    from community.models import Account

    with system_access("capital contribution: the buyers' account"):
        return Account.objects.get(pk=c.account_id)


def _sale_day(c: CapitalContribution) -> datetime.date:
    """The sale's day as it is now, after any move."""
    return _buyers_account(c).opened_on


def _lock_home(lot_id: int) -> None:
    from community.models import Lot

    with system_access("capital contribution: lock the home"):
        list(Lot.objects.select_for_update().filter(pk=lot_id).values_list("pk"))


def _unheld(c: CapitalContribution) -> bool:
    """The sale was called off: its buyers never held the home."""
    account = _buyers_account(c)
    return account.closed_on is not None and account.closed_on == account.opened_on


STATUS_WORDS = {
    "called_off": "Nothing due: the sale did not go ahead",
    "charged": "Charged to the buyers' account",
    "paid_at_closing": "Paid at closing by the title company",
    "awaiting": "Exemption waiting for a second board member",
    "exempt": "Exempt (approved)",
    "charged_after_decline": "Exemption declined; charged to the buyers' account",
}


def _refuse_own(actor, c: CapitalContribution, action: str, request=None) -> None:
    """Buyer or seller: nobody decides on their own sale (D65)."""
    from community.models import Account

    conflicts.refuse(
        actor,
        c,
        area="capital_contribution",
        action=action,
        request=request,
        error=ContributionError,
    )
    if c.seller_account_id:
        with system_access("capital contribution: seller account"):
            seller = Account.objects.get(pk=c.seller_account_id)
        conflicts.refuse(
            actor,
            seller,
            area="capital_contribution",
            action=action,
            request=request,
            error=ContributionError,
        )


def decide(
    c: CapitalContribution, *, approve: bool, note: str = "", actor, request=None
) -> CapitalContributionDecision:
    """A board member other than the one who recorded the transfer approves
    the exemption (nothing is charged) or declines it (the charge posts)."""
    from core import approval_rules

    require(actor, "capital_contribution.decide")
    waiting_only = "Only an exemption waiting for a decision can be decided."
    if status(c) != "awaiting":  # before any check that couldn't help (#556)
        raise ContributionError(waiting_only)
    note = " ".join((note or "").split())[:300]
    if not approve and not note:
        raise ContributionError("Say why the exemption is declined.")
    _refuse_own(actor, c, "decide", request)
    alone = ""
    if c.recorded_by_id == actor.pk:
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words="You recorded this transfer; another board member decides the exemption "
            "(two people).",
            error=ContributionError,
            started_at=c.created_at,
        )
    with transaction.atomic():
        _lock_home(c.lot_id)  # a sale being moved or called off finishes first
        locks.lock(CapitalContribution, c.pk)
        if c.method != ContributionMethod.EXEMPT or status(c) != "awaiting":
            raise ContributionError(waiting_only)
        if alone:
            approval_rules.record_alone(
                RULE, actor, request, "capital_contribution.decide", c, basis=alone
            )
        decision = CapitalContributionDecision.objects.create(
            contribution=c, approve=bool(approve), note=note, decided_by=actor
        )
        if not approve:
            # The sale may have moved since the transfer was recorded (D-SALE-MOVED).
            _post(c, actor=actor, collected=False, on=_sale_day(c))
        record_event(
            "capital_contribution.exemption_decided",
            actor=actor,
            request=request,
            target=c,
            metadata={"lot_id": c.lot_id, "approved": bool(approve), "alone": bool(alone)},
        )
    return decision


# --- Reading --------------------------------------------------------------------------


def for_lot(lot_id: int) -> list[dict]:
    """The lot's contributions with their status, newest first (board pages)."""
    with system_access("capital contributions of a home"):
        rows = list(
            CapitalContribution.objects.filter(lot_id=lot_id).select_related("account")[:20]
        )
    return [{"c": c, "status": status(c), "words": STATUS_WORDS[status(c)]} for c in rows]


def fund_of_entries(end) -> dict[int, str]:
    """entry id -> the fund of the contribution it charged (the journal)."""
    with system_access("accounting export: capital contribution funds"):
        return dict(
            CapitalContributionEntry.objects.filter(
                role="charge", entry__posted_on__lte=end
            ).values_list("entry_id", "contribution__fund")
        )


def board_items(user) -> list:
    """My items: exemptions waiting for this board member's decision."""
    from core.my_items import Item

    if not can(user, "capital_contribution.decide"):
        return []
    out = []
    with system_access("capital contribution items"):
        waiting = list(
            CapitalContribution.objects.filter(
                method=ContributionMethod.EXEMPT, decision__isnull=True
            )
            .exclude(account__closed_on=F("account__opened_on"))  # the sale was called off
            .select_related("lot")[:50]
        )
    for c in waiting:
        if c.recorded_by_id == user.pk or conflicts.own_matter(user, c):
            continue
        out.append(
            Item(
                "Second approvals",
                f"Capital contribution exemption: {c.lot.label}",
                f"{format_cents(c.amount_cents)} to the {FUND_WORDS.get(c.fund, c.fund)}; "
                "approve or decline the exemption",
                reverse("capital_contribution_detail", args=[c.pk]),
                "warning",
            )
        )
    return out
