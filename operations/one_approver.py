"""One board member instead of two on small things (D-ONE-APPROVER, owner 2026-12-24).
On from the start (``operations.standing_start``), except where the board wants two
people; approval rule ``automation.one_approver``.

* A small journal entry or charge-back may be finished by the board member who entered
  it, up to an amount each and a total in thirty days. So may a board letter's wording.
* A payment plan within the standard terms needs no other approval.

``core.approval_rules.alone`` asks ``within_limit``, always with a fresh passkey or app
check; each step is recorded, audited and emailed to the board. Checked again as it is
saved (``still_within``). What stays: nobody decides their own matter, the manager
decides nothing, and refunds, write-offs, settlements, the reserve fund and anything
between funds need two people.
"""

from __future__ import annotations

import datetime
import itertools

from django.urls import reverse
from django.utils import timezone

from core.approval_rules import BASIS_STANDING
from core.locks import lock
from core.money import format_cents
from core.scoping import system_access
from operations import standing
from operations.standing_specs import ONE_CHARGEBACK, ONE_JOURNAL, ONE_LETTER, PLANS

# The approval rule of the step each one shortens.
STEP_RULES = {
    ONE_JOURNAL: "books.adjustment",
    ONE_CHARGEBACK: "ledger.chargeback",
    ONE_LETTER: "board_letters.agree",
    PLANS: "ledger.payment_plan",
}
DAYS = 30  # what the total is counted over
MONTH_AT_LEAST = 28  # and its payments are no closer together than a month
FIRST_DUE_DAYS = 31  # a standard plan starts within about a month
MOST_MONTHS = 24
TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "jr", "sr", "and"})


def check_limits(limits: dict) -> None:
    if limits["total_cents"] < limits["each_cents"]:
        raise standing.StandingError("The total can't be less than the amount of one.")


def check_plan(limits: dict) -> None:
    if limits["months"] > MOST_MONTHS:
        raise standing.StandingError(f"Enter {MOST_MONTHS} months or fewer.")


def on(kind: str):
    """``standing.in_force``, but one the portal started by itself never counts where the
    board wants two people (``standing_start.held``)."""
    from operations import standing_start

    st = standing.in_force(kind)
    if st is not None and st.from_start and standing_start.held(st.spec):
        return None
    return st


def plans_start_for(user, st) -> bool:
    """Whether a standard plan ``user`` prepares starts at once under ``st``. The manager
    decides nothing: theirs does only within terms the board itself approved."""
    from core import policy

    return st is not None and (not st.from_start or policy.roles_for(user).has(policy.BOARD))


# --- What one person finished ---------------------------------------------------------------


def _finished(rule_key: str) -> list[int]:
    """The ids of what one person finished under this in the last days, each once."""
    from core.models import ApprovalRuleUse

    since = timezone.now() - datetime.timedelta(days=DAYS)
    rows = ApprovalRuleUse.objects.filter(key=rule_key, basis=BASIS_STANDING, at__gte=since)
    return [int(i) for i in set(rows.values_list("target_id", flat=True))]


def _fits(kind: str, cents: int, spent: int) -> bool:
    st = on(kind)
    return st is not None and (
        0 < cents <= st.limits["each_cents"] and spent + cents <= st.limits["total_cents"]
    )


def journal(cents: int, funds: set[str]) -> bool:
    """Whether one board member may finish a journal entry of ``cents`` in ``funds``: in
    the operating fund alone, so nothing leaves or enters the reserve."""
    from ledger.books import adjustments
    from ledger.books.models import Fund
    from ledger.models_adjustments import JournalEntry

    if funds != {Fund.OPERATING}:
        return False
    done = JournalEntry.objects.filter(pk__in=_finished(adjustments.RULE))
    return _fits(ONE_JOURNAL, cents, sum(done.values_list("total_cents", flat=True)))


def chargeback(cents: int, lot_id: int) -> bool:
    """The same for a charge-back; its total is counted for each home."""
    from ledger import chargebacks
    from ledger.models_adjustments import ChargeBack

    with system_access("one approver: charge-backs of one home"):
        done = ChargeBack.objects.filter(pk__in=_finished(chargebacks.RULE), lot_id=lot_id)
        spent = sum(done.values_list("amount_cents", flat=True))
    return _fits(ONE_CHARGEBACK, cents, spent)


def letter(version, actor) -> bool:
    """Whether the writer may agree this wording alone: never a letter to themself, to their
    household or a home of theirs, or to a vendor they disclosed an interest in, as far as
    the name and address say so, also written a little differently."""
    return on(ONE_LETTER) is not None and not to_own(version, actor)


def _plain(text: str) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in text.casefold()).split())


def to_own(version, actor) -> bool:
    from community.models import Lot, Person
    from community.services import kept_person_id
    from core import conflicts
    from core.people import display_name
    from operations import bills
    from operations.models import Vendor

    name = version.recipient_name
    where = " ".join(bills._address_key(version.recipient_address))
    if same_name(name, display_name(actor)):
        return True
    if version.owner_lot_id and conflicts.party_to_lots(actor, {version.owner_lot_id}):
        return True  # the owner chosen on the form, whatever name was typed (D-LETTER-WAYS)
    with system_access("one approver: a letter to one's own home"):
        if version.owner_person_id:  # and the record they were merged into (D-MERGE)
            ids = {version.owner_person_id, kept_person_id(version.owner_person_id)}
            for chosen in Person.objects.filter(pk__in=ids):
                if conflicts.shares_a_home(actor, chosen, override=False):
                    return True
        for lot in Lot.objects.all():
            street = " ".join(bills._address_key(lot.street_address))
            # Whole words: 2 Hillcrest Lane is not 12 Hillcrest Lane.
            if (
                street
                and f" {street} " in f" {where} "
                and conflicts.party_to_lots(actor, {lot.pk})
            ):
                return True
        for person in Person.objects.all():
            theirs = same_name(name, person.display_name) or same_name(name, person.legal_name)
            if theirs and conflicts.shares_a_home(actor, person, override=False):
                return True
    return any(
        any(same_name(name, n) for n in bills._vendor_names(v)) and conflicts.is_own(actor, v)
        for v in Vendor.objects.all()
    )


def same_name(to: str, name: str) -> bool:
    """Whether ``to`` may mean ``name``: one holds the other, or its words."""
    from operations import bills

    x, y = _plain(to), _plain(name)
    if not x or not y:
        return False
    # Without initials and titles: "Ms. Casey Reed" is Casey A. Reed.
    long_x, long_y = (
        {w for w in t.split() if (len(w) > 1 or w.isdigit()) and w not in TITLES} for t in (x, y)
    )
    same = min(len(long_x), len(long_y)) >= 2 and (long_x <= long_y or long_y <= long_x)
    # Whole words: "Ann Lee" is not in "Joann Leeds".
    held = f" {y} " in f" {x} " or f" {x} " in f" {y} "
    return held or same or bills.similar_name(to, name)


def still_within(kind: str, fits, error) -> None:
    """In the transaction that saves it: ``fits()`` again, one at a time, so that two at
    once can't go over the total together, nor finish after it was turned off."""
    lock("operations_one_approver", kind)
    st = on(kind)
    if st is None or not standing.hold(st) or not fits():
        raise error("This now needs a second board member: the limit was reached or turned off.")


# --- Payment plans --------------------------------------------------------------------------


def standard_plan(plan, installments: list[tuple[datetime.date, int]], st) -> bool:
    """Whether a plan just prepared has the terms the board approved (``st``): paid about monthly
    from about a month on, no later payment larger than the first, no note, and no earlier
    plan on this account that the board declined, was canceled or was given up."""
    from ledger.models import PaymentPlan, PaymentPlanEvent, PlanEventKind

    if plan.note or not plans_start_for(plan.prepared_by, st):
        return False
    days = [d for d, _c in installments]
    amounts = [c for _d, c in installments]
    gaps = [(b - a).days for a, b in itertools.pairwise(days)]
    with system_access("standard payment plan: earlier plans"):
        broken = PaymentPlanEvent.objects.filter(
            plan__in=PaymentPlan.objects.filter(account_id=plan.account_id),
            kind__in=(
                PlanEventKind.DECLINED,
                PlanEventKind.CANCELLED,
                PlanEventKind.DEFAULTED,
            ),
        ).exists()
    return (
        plan.total_cents <= st.limits["total_cents"]
        and len(installments) <= st.limits["months"]
        and (days[0] - timezone.localdate()).days <= FIRST_DUE_DAYS
        and all(MONTH_AT_LEAST <= gap <= FIRST_DUE_DAYS for gap in gaps)
        and max(amounts) == amounts[0]
        and not broken
    )


# --- The page of automations ----------------------------------------------------------------


def _alone(rule_key: str, model, words, url_name: str) -> list[tuple]:
    from core.models import ApprovalRuleUse

    uses = ApprovalRuleUse.objects.filter(key=rule_key, basis=BASIS_STANDING).order_by("-at")[:6]
    with system_access("one approver: what was finished lately"):
        found = model.objects.in_bulk([int(u.target_id) for u in uses])
    return [
        (u.at, words(found[int(u.target_id)]), reverse(url_name, args=[u.target_id]))
        for u in uses
        if int(u.target_id) in found
    ]


def recent_journal() -> list[tuple]:
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalEntry

    return _alone(
        adjustments.RULE,
        JournalEntry,
        lambda e: f"Journal entry {e.number}, {format_cents(e.total_cents)}",
        "journal_entry",
    )


def recent_chargebacks() -> list[tuple]:
    from ledger import chargebacks
    from ledger.models_adjustments import ChargeBack

    return _alone(
        chargebacks.RULE,
        ChargeBack,
        lambda cb: f"Charge-back of {format_cents(cb.amount_cents)}",
        "chargeback_detail",
    )


def recent_letters() -> list[tuple]:
    from documents import board_letters
    from documents.models import BoardLetter

    return _alone(
        board_letters.AGREE_RULE, BoardLetter, lambda x: f"Board letter {x.ref}", "board_letter"
    )


def recent_plans() -> list[tuple]:
    from operations import standing_acts

    return [
        (
            a.at,
            f"Approved a payment plan of {format_cents(a.detail['cents'])}",
            reverse("payment_plan_detail", args=[a.key.split(":")[1]]),
        )
        for a in standing_acts.rows(PLANS)
    ]
