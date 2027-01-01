"""Financial anomaly checks (D106): explainable rules, no AI.

A daily task (``ledger.tasks.anomaly_checks``) runs every rule over recent
records (rule ``anomaly.lookback_days``) with the history before them as the
baseline. Each finding is an append-only ``AnomalyFinding`` with the figures
that made it fire; its ``key`` keeps a re-run from recording it twice. A
board member dismisses it with a reason or opens a task: the decision is a
new ``AnomalyDecision``. The manager and the auditor see findings but never
decide (the manager never decides); nobody decides a finding about their own
action or their own home (core.conflicts, D65). New findings are emailed to
the board as one summary ("[Board] ...", counts and titles, no owner data).

The rules (thresholds are settings on the setup wizard's "Anomaly checks"
step):

* ``duplicate_invoice``: two invoices of one vendor whose numbers are the
  same once spaces, punctuation and leading zeros are ignored (or one letter
  apart), or with the same amount within ``anomaly.duplicate_window_days``;
* ``payee_changed``: a vendor payment within ``anomaly.payee_change_days``
  of a change to the vendor's name, address or email (or onboarding remit-to
  address), or a check made out to a name other than the vendor's;
* ``large_payment``: a vendor payment or an owner payment more than
  ``anomaly.history_multiple`` times the median of at least
  ``anomaly.history_min_count`` earlier ones, and at least
  ``anomaly.large_min_cents``;
* ``round_amount`` / ``just_under_limit``: an invoice that is a multiple of
  ``anomaly.round_amount_cents``, or within ``anomaly.just_under_percent`` %
  below the two-approval limit;
* ``split_invoice``: one vendor's invoices, each under the two-approval limit,
  entered within ``anomaly.split_window_days`` and together at or above it;
* ``split_claim``: expense reimbursement claims, each under the second-approval
  amount (``reimbursement.second_approval_cents``), by one claimant or paid to
  one shop, spent within ``anomaly.split_window_days`` of each other and
  together at or above it (adversarial simulation, 0.60.0: one expense split
  to need one approval instead of two);
* ``owner_credit``: an owner credit or refund of ``anomaly.owner_credit_cents``
  or more, or smaller ones that one person posts on one home within
  ``anomaly.split_window_days`` and that together reach it;
* ``bank_balance``: a bank account's balance moved between two statement
  dates by a different amount than its bank lines add up to;
* ``negative_fund``: the reserve (or operating) fund's cash below zero;
* ``off_hours``: money posted by a person outside
  ``anomaly.business_hours_start``-``anomaly.business_hours_end`` (local);
* ``unusual_actor``: a person recording a vendor payment who recorded none
  in the ``anomaly.unusual_actor_days`` before while others did;
* ``self_approved_vendor``: an invoice approved by the person who created
  the vendor or changed its payee details;
* ``new_vendor_no_w9``: an invoice approved or paid for a vendor added within
  ``anomaly.new_vendor_days`` (90; 0 off) before it was entered, with no W-9 on
  file (``vendor_onboarding.w9_on_file``), whether vendor onboarding is on or
  off (adversarial simulation, 0.60.0: a vendor that may not exist);
* ``reversal_cluster``: ``anomaly.reversal_cluster_count`` or more
  reversals by one person within ``anomaly.reversal_cluster_days``;
* ``check_gap``: check numbers skipped between two recorded checks (at most
  ``anomaly.check_gap_max`` missing; a bigger jump is a new check book).
"""

from __future__ import annotations

import datetime
import itertools
import re
import statistics
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core import conflicts, features
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from ledger.models import AnomalyDecision, AnomalyFinding, AnomalyOutcome, AnomalyRun

RULE_LABELS = {
    "duplicate_invoice": "Possible duplicate invoice",
    "payee_changed": "Payment soon after a payee change",
    "large_payment": "Payment far above the usual",
    "round_amount": "Round-number invoice",
    "just_under_limit": "Just under the approval limit",
    "split_invoice": "Invoices split under the approval limit",
    "split_claim": "Expense claims split under the approval limit",
    "owner_credit": "Large owner credit or refund",
    "bank_balance": "Bank balance moved without bank lines",
    "negative_fund": "Fund below zero",
    "off_hours": "Posted outside business hours",
    "unusual_actor": "Unusual person recording a payment",
    "self_approved_vendor": "Approved by the person who set up the vendor",
    "new_vendor_no_w9": "New vendor paid with no W-9 on file",
    "reversal_cluster": "Cluster of reversals",
    "check_gap": "Gap in check numbers",
}
FEATURE = "anomaly_checks"


class AnomalyError(ValueError):
    pass


@dataclass
class Found:
    rule: str
    key: str
    title: str
    explanation: str
    amount_cents: int | None = None
    target: object = None
    lot_id: int | None = None
    subject_id: int | None = None
    other_id: int | None = None
    severity: str = "warning"


def _who(users: dict, user_id) -> str:
    """A staff name for the explanation (board and staff act for the
    association; owners never appear by name)."""
    if user_id is None:
        return "the portal"
    return users.get(user_id) or f"login #{user_id}"


def _staff_names() -> dict:
    from community.models import BoardSeat, Person, RoleAssignment

    with system_access("anomaly staff names"):
        people = set(BoardSeat.objects.values_list("person_id", flat=True))
        people |= set(RoleAssignment.objects.values_list("person_id", flat=True))
        return dict(
            Person.objects.filter(pk__in=people, user__isnull=False).values_list(
                "user_id", "display_name"
            )
        )


def _norm_number(text: str) -> str:
    s = re.sub(r"[^0-9a-z]", "", (text or "").lower())
    # Longest word first, and repeated ("Invoice No. 1042"): BUG-008.
    s = re.sub(r"^(?:invoice|inv|no|nr)+", "", s)
    return s.lstrip("0") or s


def normalized_number(text: str) -> str:
    """An invoice number as the duplicate checks compare it (also used while a
    bill is being entered, operations.bills)."""
    return _norm_number(text)


def _one_apart(a: str, b: str) -> bool:
    """Levenshtein distance at most one (both at least 4 characters)."""
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) <= 1
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1 :] == a for i in range(len(b)))


def _retyped(a: str, b: str, *, days: int, window: int) -> bool:
    """One character apart, and not just the vendor's next bills (1041 in May, 1042 in
    June; #655): two plain numbers of the same length only when dated close together."""
    if not _one_apart(a, b):
        return False
    return days <= window or not (a.isdigit() and b.isdigit() and len(a) == len(b))


def _local(dt) -> datetime.datetime:
    return timezone.localtime(dt)


# --- The rules ------------------------------------------------------------------------------


def _own_sends() -> set[int]:
    """The invoices the portal entered itself for what it sent through the print-and-mail
    service (one for each mailing or letter, and what the bank or the month's bill came to
    more or less): alike in number and amount by nature. What is charged twice shows when
    the bank's charges are settled against them (#808)."""
    from comms.models import PostGridTrueUp, ProviderMailing, ProviderSettlement
    from documents.board_letter_models import BoardLetterEvent
    from operations.models import VendorChargeBill

    with system_access("anomaly checks: the portal's own mailings"):
        out = set(ProviderMailing.objects.values_list("invoice_id", flat=True))
        out |= set(ProviderSettlement.objects.values_list("invoice_id", flat=True))
        out |= set(PostGridTrueUp.objects.values_list("invoice_id", flat=True))
        out |= set(BoardLetterEvent.objects.values_list("invoice_id", flat=True))
        for pair in VendorChargeBill.objects.values_list("difference_id", "replacement_id"):
            out |= set(pair)
    return out - {None}


def _own_claims() -> set[int]:
    """The bills the portal made from approved expense claims: one for each claim, numbered
    by it ("Reimbursement claim #12"), so a number one apart is the next claim, not a typo."""
    from operations.models import ReimbursementInvoice

    return set(ReimbursementInvoice.objects.values_list("invoice_id", flat=True))


def _duplicate_invoices(since, today, names) -> list[Found]:
    from operations.models import Invoice

    window = rule("anomaly.duplicate_window_days")
    live = Invoice.objects.exclude(state__in=["void", "rejected"]).select_related("vendor")
    recent = list(live.filter(created_at__date__gte=since))
    out = []
    sends, claims = _own_sends(), _own_claims()
    for inv in recent:
        others = live.filter(vendor_id=inv.vendor_id).exclude(pk=inv.pk)
        for other in others:
            if other.created_at > inv.created_at or (
                other.created_at == inv.created_at and other.pk > inv.pk
            ):
                continue  # compare each new invoice with the earlier ones only
            a, b = _norm_number(inv.number), _norm_number(other.number)
            if a != b and inv.pk in sends and other.pk in sends:
                continue
            days = abs((inv.invoice_date - other.invoice_date).days)
            same_amount = inv.amount_cents == other.amount_cents
            same_number = a == b or (
                not (inv.pk in claims and other.pk in claims)
                and _retyped(a, b, days=days, window=window)
            )
            contract_periods = (
                inv.contract_id
                and other.contract_id
                and inv.contract_period
                and other.contract_period
                and inv.contract_period != other.contract_period
            )
            if not (same_number or (same_amount and days <= window)) or contract_periods:
                continue
            why = []
            if same_number:
                why.append(f'numbers "{inv.number}" and "{other.number}" match')
            if same_amount:
                why.append(f"same amount {format_cents(inv.amount_cents)}")
            why.append(f"dated {days} day{'s' if days != 1 else ''} apart")
            out.append(
                Found(
                    "duplicate_invoice",
                    f"dup:{min(inv.pk, other.pk)}:{max(inv.pk, other.pk)}",
                    f"Invoice {inv.number} from {inv.vendor.name} may duplicate {other.number}",
                    "Same vendor; " + ", ".join(why) + f" (window {window} days). "
                    f"Entered by {_who(names, inv.entered_by_id)}.",
                    inv.amount_cents,
                    inv,
                    subject_id=inv.entered_by_id,
                    # Whoever entered the earlier one is a party too (D65;
                    # CodeRabbit sweep): neither dismisses it.
                    other_id=other.entered_by_id,
                    severity="danger" if same_number and same_amount else "warning",
                )
            )
    out.extend(_duplicates_across_vendors(recent, live, names))
    return out


def _duplicates_across_vendors(recent, live, names) -> list[Found]:
    """The same bill entered under a second vendor record (adversarial
    simulation, 0.60.0): the same invoice number (as normalised) and the same
    amount under two different vendors, whatever the dates."""
    out = []
    for inv in recent:
        a = _norm_number(inv.number)
        if not a:
            continue
        for other in live.filter(amount_cents=inv.amount_cents).exclude(vendor_id=inv.vendor_id):
            if other.created_at > inv.created_at or (
                other.created_at == inv.created_at and other.pk > inv.pk
            ):
                continue  # each pair once: the newer against the earlier
            if _norm_number(other.number) != a:
                continue
            out.append(
                Found(
                    "duplicate_invoice",
                    f"dupvendor:{min(inv.pk, other.pk)}:{max(inv.pk, other.pk)}",
                    f"Invoice {inv.number} from {inv.vendor.name} may duplicate "
                    f"{other.number} from {other.vendor.name}",
                    "Two vendor records, the same invoice number and the same amount "
                    f"{format_cents(inv.amount_cents)}. One bill entered under a second "
                    "(look-alike) vendor looks like this; check both vendor records. Entered by "
                    f"{_who(names, inv.entered_by_id)}.",
                    inv.amount_cents,
                    inv,
                    subject_id=inv.entered_by_id,
                    other_id=other.entered_by_id,
                    severity="danger",
                )
            )
    return out


def _payee_changes(names) -> dict[int, list]:
    """vendor id -> [(when, actor id)] of changes to its payee details."""
    from audit.models import AuditEvent

    out: dict[int, list] = {}
    for ev in AuditEvent.objects.filter(
        action__in=["vendor.saved", "vendor.onboarding_activated"],
        target_type="operations.vendor",
        metadata__payee_changed=True,
    ).only("occurred_at", "actor_id", "target_id"):
        out.setdefault(int(ev.target_id), []).append((ev.occurred_at, ev.actor_id))
    return out


def _vendor_creators() -> dict[int, int]:
    from audit.models import AuditEvent

    out: dict[int, int] = {}
    for ev in AuditEvent.objects.filter(
        action="vendor.saved", target_type="operations.vendor", actor__isnull=False
    ).order_by("occurred_at", "id"):
        out.setdefault(int(ev.target_id), ev.actor_id)
    return out


def _payee_rules(since, names, changes) -> list[Found]:
    from operations.models import InvoicePayment, VendorCheck

    days = rule("anomaly.payee_change_days")
    out = []
    for p in InvoicePayment.cash.filter(created_at__date__gte=since, amount_cents__gt=0):
        inv = p.invoice
        for when, by in changes.get(inv.vendor_id, []):
            gap = (p.created_at - when).days
            if 0 <= gap <= days and when <= p.created_at:
                out.append(
                    Found(
                        "payee_changed",
                        f"payee:{p.pk}",
                        f"{format_cents(p.amount_cents)} to {inv.vendor.name} {gap} days after "
                        "its payee details changed",
                        f"The vendor's name, address or email was changed by {_who(names, by)} "
                        f"on {_local(when):%b %-d, %Y}; this payment for invoice {inv.number} "
                        f"was recorded by {_who(names, p.recorded_by_id)} (rule: within {days} "
                        "days). Confirm the change with the vendor by a known phone number.",
                        p.amount_cents,
                        inv,
                        subject_id=by,
                        other_id=p.recorded_by_id,
                        severity="danger",
                    )
                )
                break
    for c in VendorCheck.objects.filter(created_at__date__gte=since).select_related(
        "invoice__vendor"
    ):
        vendor = c.invoice.vendor
        if _norm_name(c.payee_name) and _norm_name(c.payee_name) != _norm_name(vendor.name):
            out.append(
                Found(
                    "payee_changed",
                    f"checkpayee:{c.pk}",
                    f"Check {c.number} is made out to someone other than {vendor.name}",
                    f'The check for invoice {c.invoice.number} names "{c.payee_name}"; the '
                    f"vendor on the invoice is {vendor.name}. Issued by "
                    f"{_who(names, c.issued_by_id)}.",
                    c.amount_cents,
                    c.invoice,
                    subject_id=c.issued_by_id,
                    severity="danger",
                )
            )
    return out


def _refund_payees(since, names) -> list[Found]:
    """A refund check made out to someone other than the account's owners
    (adversarial simulation, 0.60.0), like a vendor check made out to someone
    other than the vendor: the proposal's payee differs from the name the
    portal would write (``disbursements.payee_for``). Never refused (an
    estate or a corrected name is real); listed for a board member to check."""
    from ledger import disbursements
    from ledger.models import DisbursementKind, DisbursementLine, DisbursementMethod

    out = []
    with system_access("anomaly refund payees"):
        lines = DisbursementLine.objects.filter(
            batch__kind=DisbursementKind.REFUND,
            batch__created_at__date__gte=since,
            method=DisbursementMethod.CHECK,
        ).select_related("batch", "lot", "account")
        for line in lines:
            expected = disbursements.payee_for(line.account)[0]
            if _norm_name(line.payee_name) == _norm_name(expected):
                continue
            out.append(
                Found(
                    "payee_changed",
                    f"refundpayee:{line.pk}",
                    f"Refund check on {line.lot.label} is made out to someone other than the "
                    "account's owners",
                    f"The refund proposed by {_who(names, line.batch.proposed_by_id)} names "
                    f'"{line.payee_name}"; the account\'s owners are '
                    f'"{expected or "not on record"}". Confirm the payee with the owners by a '
                    "known phone number before the check is written.",
                    line.amount_cents,
                    line.batch,
                    lot_id=line.lot_id,
                    subject_id=line.batch.proposed_by_id,
                    severity="danger",
                )
            )
    return out


def _norm_name(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (text or "").lower())


def _large(amount, history) -> tuple[bool, int]:
    n = rule("anomaly.history_min_count")
    if len(history) < n or amount < rule("anomaly.large_min_cents"):
        return False, 0
    median = int(statistics.median(history))
    return median > 0 and amount > rule("anomaly.history_multiple") * median, median


def _large_payments(since, names) -> list[Found]:
    from ledger.models import EntryKind, LedgerEntry
    from operations.models import InvoicePayment

    times = rule("anomaly.history_multiple")
    out = []
    for p in InvoicePayment.cash.filter(
        created_at__date__gte=since, amount_cents__gt=0
    ).select_related("invoice__vendor"):
        history = list(
            InvoicePayment.cash.filter(
                invoice__vendor_id=p.invoice.vendor_id,
                created_at__lt=p.created_at,
                amount_cents__gt=0,
            ).values_list("amount_cents", flat=True)
        )
        big, median = _large(p.amount_cents, history)
        if big:
            out.append(
                Found(
                    "large_payment",
                    f"bigvendor:{p.pk}",
                    f"{format_cents(p.amount_cents)} to {p.invoice.vendor.name} is far above "
                    "its usual payment",
                    f"More than {times} times the median ({format_cents(median)}) of its "
                    f"{len(history)} earlier payments. Recorded by "
                    f"{_who(names, p.recorded_by_id)}.",
                    p.amount_cents,
                    p.invoice,
                    subject_id=p.recorded_by_id,
                )
            )
    with system_access("anomaly owner payments"):
        for e in LedgerEntry.objects.filter(
            kind=EntryKind.PAYMENT, created_at__date__gte=since
        ).select_related("lot"):
            history = [
                -c
                for c in LedgerEntry.objects.filter(
                    account_id=e.account_id, kind=EntryKind.PAYMENT, created_at__lt=e.created_at
                ).values_list("amount_cents", flat=True)
                if c < 0
            ]
            big, median = _large(-e.amount_cents, history)
            if big:
                out.append(
                    Found(
                        "large_payment",
                        f"bigowner:{e.pk}",
                        f"{format_cents(-e.amount_cents)} payment on {e.lot.label} is far above "
                        "the account's usual payment",
                        f"More than {times} times the median ({format_cents(median)}) of the "
                        f"account's {len(history)} earlier payments.",
                        -e.amount_cents,
                        e,
                        lot_id=e.lot_id,
                        subject_id=e.posted_by_id,
                    )
                )
    return out


def _limit_rules(since, names) -> list[Found]:
    from operations.models import Invoice, ReimbursementInvoice

    round_to = rule("anomaly.round_amount_cents") or 0
    pct = rule("anomaly.just_under_percent") or 0
    limit = rule("invoice.dual_approval_cents") or 0
    # A claim that had two approvals (an item counts its whole request) avoided nothing.
    twice = set(
        ReimbursementInvoice.objects.filter(claim__required_approvals__gte=2).values_list(
            "invoice_id", flat=True
        )
    )
    out = []
    for inv in Invoice.objects.filter(created_at__date__gte=since).exclude(
        state__in=["void", "rejected"]
    ):
        if round_to and inv.amount_cents >= round_to and inv.amount_cents % round_to == 0:
            out.append(
                Found(
                    "round_amount",
                    f"round:{inv.pk}",
                    f"Invoice {inv.number} from {inv.vendor.name} is a round "
                    f"{format_cents(inv.amount_cents)}",
                    f"An exact multiple of {format_cents(round_to)}: real invoices rarely are. "
                    f"Check it against the work and the vendor's quote. Entered by "
                    f"{_who(names, inv.entered_by_id)}.",
                    inv.amount_cents,
                    inv,
                    subject_id=inv.entered_by_id,
                )
            )
        near = limit and pct and limit * (100 - pct) <= inv.amount_cents * 100 < limit * 100
        if near and inv.pk not in twice:
            out.append(
                Found(
                    "just_under_limit",
                    f"under:{inv.pk}",
                    f"Invoice {inv.number} ({format_cents(inv.amount_cents)}) is just under the "
                    "two-approval limit",
                    f"Within {pct}% below {format_cents(limit)}, the amount that needs a second "
                    "board approval; look for a related invoice split from it. Entered by "
                    f"{_who(names, inv.entered_by_id)}.",
                    inv.amount_cents,
                    inv,
                    subject_id=inv.entered_by_id,
                )
            )
    return out


def _credited_together(since) -> tuple[dict[int, int], set[int]]:
    """A reimbursement request with several items is credited in one step, an
    entry for each item (D-CLAIM-ITEMS): (its first entry -> the cents of the
    others, the ids of those others), so it reads as the one credit it is."""
    from operations.models import ClaimCredit

    steps: dict[tuple, list] = {}
    for row in (
        ClaimCredit.objects.filter(
            created_at__date__gte=since, choice__claim__request__isnull=False
        )
        .select_related("choice__claim")
        .order_by("entry_id")
    ):
        # An item is credited once a step: after an undo, a later step.
        again = sum(row.choice.claim_id == r.choice.claim_id for rs in steps.values() for r in rs)
        steps.setdefault((row.choice.claim.request_id, again), []).append(row)
    joined = {rs[0].entry_id: sum(r.amount_cents for r in rs[1:]) for rs in steps.values()}
    return joined, {r.entry_id for rs in steps.values() for r in rs[1:]}


def _owner_credits(since, names) -> list[Found]:
    from ledger import opening_import
    from ledger.models import EntryKind, LedgerEntry

    floor = rule("anomaly.owner_credit_cents")
    out = []
    small: dict[tuple, list] = {}
    joined, inside = _credited_together(since)
    with system_access("anomaly owner credits"):
        for e in LedgerEntry.objects.filter(
            kind__in=[EntryKind.CREDIT, EntryKind.REFUND], created_at__date__gte=since
        ).select_related("lot"):
            if e.moved_from_id or e.pk in inside:
                continue
            if opening_import.agreed(e):
                continue  # paid ahead before the portal, checked by two members (#655)
            cents = abs(e.amount_cents) + joined.get(e.pk, 0)
            if cents < floor:
                small.setdefault((e.posted_by_id, e.lot_id), []).append((e.created_at, e, cents))
                continue
            out.append(
                Found(
                    "owner_credit",
                    f"credit:{e.pk}",
                    f"{e.get_kind_display()} of {format_cents(cents)} on {e.lot.label}",
                    f"At or above {format_cents(floor)}. Posted by {_who(names, e.posted_by_id)} "
                    f"on {e.posted_on:%b %-d, %Y}.",
                    cents,
                    e,
                    lot_id=e.lot_id,
                    subject_id=e.posted_by_id,
                )
            )
    # One amount split into parts each under the floor (adversarial simulation, 0.54.0): the
    # credits and refunds one person posts on one home within anomaly.split_window_days are
    # added up.
    days = rule("anomaly.split_window_days")
    for (user_id, lot_id), items in small.items():
        for group in _split_groups(items, days, floor):
            entries = [e for _at, e, _c in group]
            total = sum(c for _at, _e, c in group)
            first, last = entries[0], entries[-1]
            parts = ", ".join(
                f"{e.get_kind_display().lower()} {format_cents(c)} on {e.posted_on:%b %-d}"
                for _at, e, c in group
            )
            out.append(
                Found(
                    "owner_credit",
                    f"creditsplit:{user_id}:{lot_id}:{first.pk}",
                    f"{len(entries)} credits or refunds adding up to {format_cents(total)} on "
                    f"{first.lot.label}",
                    f"Each is under {format_cents(floor)}, but together they reach it: {parts}, "
                    f"all posted by {_who(names, user_id)} within {days} days. One credit "
                    "split into parts looks like this; check each one's reason.",
                    total,
                    last,
                    lot_id=lot_id,
                    subject_id=user_id,
                )
            )
    return out


def _split_groups(items: list, days: int, floor: int) -> list[list]:
    """Runs of ``(when, obj, cents)`` (two or more, within ``days`` of the
    first) whose amounts add up to ``floor`` or more. Each item is in at
    most one run; a run starts at its earliest item, so its key stays the
    same when the daily run sees it again."""
    if not floor or not days:
        return []
    items = sorted(items, key=lambda t: (t[0], t[1].pk))
    window = datetime.timedelta(days=days)
    out, i = [], 0
    while i < len(items):
        j = i
        while j < len(items) and items[j][0] - items[i][0] < window:
            j += 1
        run = items[i:j]
        if len(run) >= 2 and sum(c for _w, _o, c in run) >= floor:
            out.append(run)
            i = j
        else:
            i += 1
    return out


def _split_invoices(since, names) -> list[Found]:
    """One vendor's invoices, each under the two-approval limit, entered
    within ``anomaly.split_window_days`` and together at or above it: one
    bill split to need one approval instead of two. (Invoices pre-approved
    under a contract are left out: the contract caps them. So are expense
    claims, which ``_split_claims`` reads.)"""
    from operations.models import Invoice

    limit = rule("invoice.dual_approval_cents") or 0
    days = rule("anomaly.split_window_days")
    by_vendor: dict[int, list] = {}
    for inv in (
        Invoice.objects.filter(
            created_at__date__gte=since, amount_cents__gt=0, amount_cents__lt=limit
        )
        .exclude(state__in=["void", "rejected"])
        # An expense claim's approvals are counted on the claim (_split_claims).
        .filter(contract_period="", reimbursement__isnull=True)
        .select_related("vendor")
    ):
        by_vendor.setdefault(inv.vendor_id, []).append((inv.created_at, inv, inv.amount_cents))
    out = []
    for vendor_id, items in by_vendor.items():
        for group in _split_groups(items, days, limit):
            invs = [inv for _at, inv, _c in group]
            total = sum(c for _at, _i, c in group)
            parts = ", ".join(
                f"{inv.number} {format_cents(inv.amount_cents)} entered by "
                f"{_who(names, inv.entered_by_id)}"
                for inv in invs
            )
            out.append(
                Found(
                    "split_invoice",
                    f"splitinv:{vendor_id}:{invs[0].pk}",
                    f"{len(invs)} invoices from {invs[0].vendor.name} add up to "
                    f"{format_cents(total)}, over the two-approval limit",
                    f"Each is under {format_cents(limit)}, the amount that needs a second board "
                    f"approval, but within {days} days they add up to {format_cents(total)}: "
                    f"{parts}. Check they are separate pieces of work.",
                    total,
                    invs[-1],
                    subject_id=invs[-1].entered_by_id,
                )
            )
    return out


def _split_claims(since, names) -> list[Found]:
    """Expense reimbursement claims, each under the second-approval amount,
    by one claimant (or paid to one shop, by anyone), spent within
    ``anomaly.split_window_days`` of each other and together at or above it:
    one expense split into claims that need one approval each instead of two
    (adversarial simulation, 0.60.0). Withdrawn and declined claims are left
    out; a claim that needed two approvals when submitted is not a part."""
    from operations.models import ReimbursementClaim, ReimbursementDecision

    limit = rule("reimbursement.second_approval_cents") or 0
    days = rule("anomaly.split_window_days")
    if not limit or not days:
        return []
    dropped = set(
        ReimbursementDecision.objects.filter(decision__in=["decline", "withdraw"]).values_list(
            "claim_id", flat=True
        )
    )
    claims = [
        c
        for c in ReimbursementClaim.objects.unscoped("anomaly split claims").filter(
            created_at__date__gte=since,
            amount_cents__gt=0,
            # A part is a claim that needed one approval when submitted (fixed on
            # the claim), whatever the rule says today (0.61.0 review BUG-003).
            required_approvals__lte=1,
        )
        if c.pk not in dropped
    ]
    by_claimant: dict[int, list] = {}
    by_payee: dict[str, list] = {}
    for c in claims:
        item = (c.spent_on, c, c.amount_cents)
        by_claimant.setdefault(c.claimant_id, []).append(item)
        payee = _norm_name(c.payee)
        if payee:
            by_payee.setdefault(payee, []).append(item)
    out, covered = [], []
    groups = [("claimant", k, items) for k, items in by_claimant.items()]
    groups += [("payee", k, items) for k, items in by_payee.items()]
    for how, _k, items in groups:
        for group in _split_groups(items, days, limit):
            parts = [c for _on, c, _cents in group]
            ids = {c.pk for c in parts}
            if any(ids <= seen for seen in covered):
                continue  # the same claims already found by claimant
            covered.append(ids)
            total = sum(cents for _on, _c, cents in group)
            first, last = parts[0], parts[-1]
            listed = ", ".join(
                f"#{c.pk} {format_cents(c.amount_cents)} spent {c.spent_on:%b %-d} at {c.payee}, "
                f"submitted by {_who(names, c.submitted_by_id)}"
                for c in parts
            )
            same = "by one claimant" if how == "claimant" else f"paid to {first.payee}"
            out.append(
                Found(
                    "split_claim",
                    f"splitclaim:{how[0]}:{first.pk}",
                    f"{len(parts)} expense claims {same} add up to {format_cents(total)}, over "
                    "the second-approval amount",
                    f"Each is under {format_cents(limit)}, the amount that needs a second board "
                    f"approval, but spent within {days} days they add up to "
                    f"{format_cents(total)}: {listed}. Check the receipts are separate "
                    "expenses.",
                    total,
                    last,
                    subject_id=last.submitted_by_id,
                    other_id=first.submitted_by_id
                    if first.submitted_by_id != last.submitted_by_id
                    else None,
                )
            )
    return out


def _bank_balances(since) -> list[Found]:
    from django.db.models import Sum

    from ledger.bankfeeds.services import closing_cents, closing_choices, live_balances, live_lines
    from ledger.models import BankConnection

    def answers(balance) -> list[int]:
        closing = closing_cents(balance)
        return list(closing_choices(balance)) if closing is None else [closing]

    out = []
    for conn in BankConnection.objects.all():
        latest: dict = {}
        # Voided lines and a reversed import's balances count nowhere (BUG-005).
        for b in live_balances().filter(connection=conn).order_by("as_of", "recorded_at", "id"):
            latest[b.as_of] = b
        days = sorted(latest)
        before: list[int] = []  # what the day before may have closed at
        for prev, cur in itertools.pairwise(days):
            if cur < since:
                continue
            # A day can have several answers (a line only a statement file brought) until
            # the next balance says which; those that fit the day before go on to the next.
            before = before or answers(latest[prev])
            now = answers(latest[cur])
            lines = (
                live_lines()
                .filter(connection=conn, posted_on__gt=prev, posted_on__lte=cur)
                .aggregate(s=Sum("amount_cents"))["s"]
                or 0
            )
            moved = now[-1] - before[-1]
            fits = [b for b in now if b - lines in before]
            before = fits or now
            if not fits:
                out.append(
                    Found(
                        "bank_balance",
                        f"bal:{conn.pk}:{prev}:{cur}",
                        f"{conn.label}: balance moved {format_cents(moved)} but its lines add up "
                        f"to {format_cents(lines)}",
                        f"From {prev:%b %-d} to {cur:%b %-d, %Y} the bank balance changed by "
                        f"{format_cents(moved)}; the bank lines in the books for those days add "
                        f"up to {format_cents(lines)}, leaving {format_cents(moved - lines)} "
                        "unexplained. A line may be missing from the feed or import.",
                        moved - lines,
                        conn,
                        severity="danger",
                    )
                )
    return out


def _negative_funds(today) -> list[Found]:
    from ledger.books import close
    from ledger.books.funds import FUND_LABELS

    if not close.books_in_use():
        return []
    out = []
    for fund, pos in close.fund_positions(today).items():
        if pos["cash"] < 0:
            out.append(
                Found(
                    "negative_fund",
                    f"neg:{fund}:{today:%Y-%m}",
                    f"{FUND_LABELS.get(fund, fund)} cash is below zero",
                    f"{format_cents(pos['cash'])} on {today:%b %-d, %Y}: the fund has spent "
                    "money it does not hold. Check for a payment from the wrong account.",
                    pos["cash"],
                    severity="danger",
                )
            )
    return out


def _off_hours(since, names) -> list[Found]:
    from ledger.books.models import GLEntry
    from ledger.models import LedgerEntry
    from operations.models import InvoiceApproval, InvoicePayment

    start, end = rule("anomaly.business_hours_start"), rule("anomaly.business_hours_end")
    out = []

    def check(obj, user_id, what, cents, lot_id=None):
        if user_id is None:
            return
        at = _local(obj.created_at)
        if start <= at.hour < end:
            return
        out.append(
            Found(
                "off_hours",
                f"hours:{type(obj).__name__}:{obj.pk}",
                f"{what} recorded at {at:%-I:%M %p} by {_who(names, user_id)}",
                f"Outside business hours ({start}:00 to {end}:00) on {at:%a %b %-d, %Y}. "
                "Usually nothing: confirm the person did it.",
                cents,
                obj,
                lot_id=lot_id,
                subject_id=user_id,
            )
        )

    # A claim credited to a homeowner account is no vendor payment: its credit is read below.
    for p in InvoicePayment.cash.filter(created_at__date__gte=since):
        check(p, p.recorded_by_id, "Vendor payment", p.amount_cents)
    for a in InvoiceApproval.objects.filter(created_at__date__gte=since):
        check(a, a.approver_id, "Invoice approval", a.amount_cents)
    for g in GLEntry.objects.filter(created_at__date__gte=since, coded_by__isnull=False):
        check(g, g.coded_by_id, "Bank line coding", g.amount_cents)
    with system_access("anomaly off hours"):
        for e in LedgerEntry.objects.filter(
            created_at__date__gte=since, posted_by__isnull=False, moved_from__isnull=True
        ).exclude(kind="assessment"):
            check(
                e, e.posted_by_id, f"Owner {e.get_kind_display().lower()}", e.amount_cents, e.lot_id
            )
    return out


def _unusual_actor(since, names) -> list[Found]:
    from operations.models import InvoicePayment

    days = rule("anomaly.unusual_actor_days")
    out = []
    for p in InvoicePayment.cash.filter(created_at__date__gte=since, recorded_by__isnull=False):
        before = InvoicePayment.cash.filter(
            recorded_by__isnull=False,  # one the portal recorded says nothing about people
            created_at__lt=p.created_at,
            created_at__gte=p.created_at - datetime.timedelta(days=days),
        )
        mine = before.filter(recorded_by_id=p.recorded_by_id).count()
        others = before.exclude(recorded_by_id=p.recorded_by_id).count()
        if mine == 0 and others >= rule("anomaly.history_min_count"):
            out.append(
                Found(
                    "unusual_actor",
                    f"actor:{p.pk}",
                    f"First vendor payment in {days} days recorded by "
                    f"{_who(names, p.recorded_by_id)}",
                    f"{others} vendor payments in that time were recorded by others. Usually a "
                    "change of who does the work; confirm it.",
                    p.amount_cents,
                    p.invoice,
                    subject_id=p.recorded_by_id,
                )
            )
    return out


def _self_approved(since, names, changes, creators) -> list[Found]:
    from operations.models import InvoiceApproval

    out = []
    for a in InvoiceApproval.objects.filter(
        created_at__date__gte=since, decision="approve"
    ).select_related("invoice__vendor"):
        vendor_id = a.invoice.vendor_id
        setup = {creators.get(vendor_id)} | {by for _w, by in changes.get(vendor_id, [])}
        if a.approver_id in setup - {None}:
            # Once a year for this vendor and approver, and again after its payee details
            # change: not with every bill (#808).
            changed = sum(1 for when, _by in changes.get(vendor_id, []) if when <= a.created_at)
            year = timezone.localdate(a.created_at).year
            out.append(
                Found(
                    "self_approved_vendor",
                    f"selfvendor:{vendor_id}:{a.approver_id}:{year}:{changed}",
                    f"Invoice {a.invoice.number} approved by the person who set up "
                    f"{a.invoice.vendor.name}",
                    f"{_who(names, a.approver_id)} created the vendor or changed its payee "
                    "details and also approved this invoice; another board member should "
                    "check it. This is said once a year for each vendor, not for every invoice.",
                    a.amount_cents,
                    a.invoice,
                    subject_id=a.approver_id,
                )
            )
    return out


def _new_vendors_without_w9(since, names, creators) -> list[Found]:
    """An invoice approved or paid for a vendor added within
    ``anomaly.new_vendor_days`` before the invoice was entered, while no W-9
    is on file. Left out: a vendor the board approved for work that asks for no
    W-9 (an online service, a utility), and expense reimbursements (paid to the claimant through the
    system payee) are left out. Names no home: the vendor's creator and the
    invoice's entrant are its parties."""
    from operations.models import Invoice, ReimbursementInvoice
    from operations.vendor_onboarding import not_asked, w9_on_file

    days = rule("anomaly.new_vendor_days") or 0
    if days <= 0:
        return []
    claims = set(ReimbursementInvoice.objects.values_list("invoice_id", flat=True))
    out = []
    w9: dict[int, bool] = {}
    for inv in (
        Invoice.objects.filter(state__in=["approved", "paid"], state_changed_at__date__gte=since)
        .exclude(pk__in=claims)
        .select_related("vendor")
    ):
        vendor = inv.vendor
        age = (inv.created_at - vendor.created_at).days
        if not 0 <= age <= days:
            continue
        if vendor.pk not in w9:
            w9[vendor.pk] = w9_on_file(vendor) or "w9" in not_asked(vendor)
        if w9[vendor.pk]:
            continue
        creator = creators.get(vendor.pk)
        out.append(
            Found(
                "new_vendor_no_w9",
                f"now9:{inv.pk}",
                f"Invoice {inv.number} from {vendor.name}, a vendor added "
                f"{vendor.created_at:%b %-d, %Y}, is {inv.state} with no "
                "W-9 on file",
                f"{vendor.name} was added by {_who(names, creator)} {age} day"
                f"{'' if age == 1 else 's'} before this invoice was entered by "
                f"{_who(names, inv.entered_by_id)} (rule: within {days} days), and no W-9 is on "
                "file. Confirm the vendor is real (its W-9, a known phone number) before paying.",
                inv.amount_cents,
                inv,
                subject_id=creator,
                other_id=inv.entered_by_id,
            )
        )
    return out


def _reversal_clusters(since, today, names) -> list[Found]:
    from ledger.books.models import GLEntry
    from ledger.models import EntryKind, LedgerEntry

    count, days = rule("anomaly.reversal_cluster_count"), rule("anomaly.reversal_cluster_days")
    by_user: dict[int, list] = {}
    with system_access("anomaly reversals"):
        for e in LedgerEntry.objects.filter(
            kind=EntryKind.REVERSAL,
            posted_by__isnull=False,
            created_at__date__gte=since,
            reverses__moved_to__isnull=True,
        ):
            by_user.setdefault(e.posted_by_id, []).append(e.created_at)
    for g in GLEntry.objects.filter(
        reverses__isnull=False, coded_by__isnull=False, created_at__date__gte=since
    ):
        by_user.setdefault(g.coded_by_id, []).append(g.created_at)
    out = []
    for user_id, times in by_user.items():
        times.sort()
        for i in range(len(times) - count + 1):
            first, last = times[i], times[i + count - 1]
            if (last - first).days < days:
                out.append(
                    Found(
                        "reversal_cluster",
                        f"rev:{user_id}:{_local(first):%Y-%m-%d}",
                        f"{count} or more reversals by {_who(names, user_id)} within {days} days",
                        f"From {_local(first):%b %-d} to {_local(last):%b %-d, %Y}. Reversals "
                        "correct mistakes; many at once can also hide them. Look at each one's "
                        "reason in the audit export or the home's ledger.",
                        None,
                        subject_id=user_id,
                    )
                )
                break
    return out


def _check_gaps(since) -> list[Found]:
    from ledger.models import DisbursementCheck
    from operations.models import VendorCheck

    biggest = rule("anomaly.check_gap_max")
    with system_access("anomaly check numbers"):
        rows = list(DisbursementCheck.objects.values_list("number", "issued_on"))
    rows += list(VendorCheck.objects.values_list("number", "issued_on"))
    nums = sorted({(int(n), d) for n, d in rows if n.isdigit()})
    out = []
    for (a, _da), (b, db) in itertools.pairwise(nums):
        missing = b - a - 1
        if 0 < missing <= biggest and db >= since:
            out.append(
                Found(
                    "check_gap",
                    f"gap:{a}:{b}",
                    f"Check numbers {a + 1}"
                    + (f" to {b - 1}" if missing > 1 else "")
                    + " are not recorded",
                    f"Checks {a} and {b} are recorded but the {missing} between them are not. "
                    "A check may have been written outside the portal, or spoiled: record or "
                    "void it.",
                    None,
                )
            )
    return out


@internal("anomaly checks")
def detect(today: datetime.date | None = None) -> list[Found]:
    today = today or timezone.localdate()
    since = today - datetime.timedelta(days=rule("anomaly.lookback_days"))
    names = _staff_names()
    changes = _payee_changes(names)
    creators = _vendor_creators()
    found: list[Found] = []
    found += _duplicate_invoices(since, today, names)
    found += _payee_rules(since, names, changes)
    found += _refund_payees(since, names)
    found += _large_payments(since, names)
    found += _limit_rules(since, names)
    found += _split_invoices(since, names)
    found += _split_claims(since, names)
    found += _owner_credits(since, names)
    found += _bank_balances(since)
    found += _negative_funds(today)
    found += _off_hours(since, names)
    found += _unusual_actor(since, names)
    found += _self_approved(since, names, changes, creators)
    found += _new_vendors_without_w9(since, names, creators)
    found += _reversal_clusters(since, today, names)
    found += _check_gaps(since)
    return found


@internal("anomaly checks")
def run(*, actor=SYSTEM, today: datetime.date | None = None, request=None) -> AnomalyRun | None:
    """Run every rule; record what is new; email the board a summary."""
    if not features.enabled(FEATURE):
        return None
    if actor is not SYSTEM:
        require(actor, "anomaly.run")
    found = detect(today)
    known = set(
        AnomalyFinding.objects.filter(key__in=[f.key for f in found]).values_list("key", flat=True)
    )
    new, seen = [], set()
    for f in found:
        if f.key not in known and f.key not in seen:
            seen.add(f.key)
            new.append(f)
    by_rule: dict[str, int] = {}
    for f in new:
        by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
    created = []
    with transaction.atomic():
        run_ = AnomalyRun.objects.create(
            ran_by=None if actor is SYSTEM else actor, found=len(new), by_rule=by_rule
        )
        for f in new:
            target = f.target
            try:
                with transaction.atomic():
                    row = AnomalyFinding.objects.create(
                        run=run_,
                        rule=f.rule,
                        key=f.key[:160],
                        severity=f.severity,
                        title=f.title[:200],
                        explanation=f.explanation,
                        amount_cents=f.amount_cents,
                        target_type=target._meta.label_lower if target is not None else "",
                        target_id=str(target.pk) if target is not None else "",
                        lot_id=f.lot_id,
                        subject_user_id=f.subject_id,
                        other_user_id=f.other_id,
                        found_on=today or timezone.localdate(),
                    )
            except IntegrityError:
                continue  # recorded by a run at the same moment
            created.append(row)
    record_event(
        "anomaly.run",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=run_,
        metadata={"found": len(created), "rules": len(by_rule)},
    )
    if created and rule("anomaly.email_summary"):
        transaction.on_commit(lambda: _email(created))
    return run_


def _email(rows) -> None:
    from django.conf import settings

    from comms.notify import mail_board
    from community.services import board_emails

    link = f"{settings.PORTAL_BASE_URL}{reverse('anomalies')}"
    lines = [f"- {RULE_LABELS.get(r.rule, r.rule)}: {r.title}" for r in rows[:20]]
    if len(rows) > 20:
        lines.append(f"- and {len(rows) - 20} more")
    body = (
        f"The daily financial checks found {len(rows)} new item"
        f"{'' if len(rows) == 1 else 's'} to look at:\n\n"
        + "\n".join(lines)
        + "\n\nWhat to do: a board member dismisses each with a reason or opens a task; nobody "
        f"decides one about their own action.\n\nReview them: {link}\n"
    )
    mail_board(
        board_emails(),
        subject=(
            f"Financial checks: {len(rows)} new item{'' if len(rows) == 1 else 's'} to review"
            + (f" ({RULE_LABELS.get(rows[0].rule, rows[0].rule)})" if len(rows) == 1 else "")
        )[:200],
        body=body,
        area="Finance",
    )


# --- Reading and deciding -------------------------------------------------------------------


def open_findings(user=None):
    qs = (
        AnomalyFinding.objects.unscoped("anomaly list")
        if user is None
        else AnomalyFinding.objects.for_user(user)
    )
    return qs.filter(decision__isnull=True).select_related("lot").order_by("-created_at", "-id")


def is_open(finding: AnomalyFinding) -> bool:
    return not AnomalyDecision.objects.filter(finding_id=finding.pk).exists()


def decide(
    finding: AnomalyFinding,
    *,
    outcome: str,
    reason: str,
    actor,
    request=None,
    assignee=None,
    due_date=None,
) -> AnomalyDecision:
    """Dismiss with a reason, or open a task (board only; never the person
    whose action it is about, nor an owner of the home it concerns)."""
    require(actor, "anomaly.decide")
    if actor is SYSTEM:
        raise AnomalyError("A board member decides a finding.")
    if outcome not in AnomalyOutcome.values:
        raise AnomalyError("Dismiss it or open a task.")
    reason = (reason or "").strip()
    if not reason:
        raise AnomalyError("Say why: the reason is kept with the finding.")
    conflicts.refuse(
        actor,
        finding,
        area="anomaly",
        action=outcome,
        request=request,
        error=AnomalyError,
        message="This finding is about your own action or home: another board member decides it.",
    )
    task = None
    with transaction.atomic():
        if AnomalyDecision.objects.filter(finding_id=finding.pk).exists():
            raise AnomalyError("This finding is already decided.")
        if outcome == AnomalyOutcome.TASK:
            from operations import services as ops

            task = ops.create_task(
                title=f"Look into: {finding.title}"[:200],
                description=f"{finding.explanation}\n\n{reason}",
                assignee=assignee,
                due_date=due_date,
                actor=actor,
                request=request,
            )
        try:
            decision = AnomalyDecision.objects.create(
                finding=finding, outcome=outcome, reason=reason, task=task, decided_by=actor
            )
        except IntegrityError as exc:
            raise AnomalyError("This finding is already decided.") from exc
    record_event(
        "anomaly.decided",
        actor=actor,
        request=request,
        target=finding,
        metadata={"finding_id": finding.pk, "rule": finding.rule, "outcome": outcome},
    )
    return decision


def board_items(user) -> list:
    """One My item per open finding this person may decide (at most 20,
    then one line for the rest)."""
    from core.my_items import Item

    if not features.enabled(FEATURE) or not can(user, "anomaly.decide"):
        return []
    url = reverse("anomalies")
    rows = [f for f in open_findings() if not conflicts.own_matter(user, f)]
    out = [
        Item(
            "Finance overview",
            f"Review: {f.title}",
            RULE_LABELS.get(f.rule, f.rule) + ". Dismiss it with a reason or open a task.",
            reverse("anomaly_detail", args=[f.pk]),
            "danger" if f.severity == "danger" else "warning",
            nav="anomalies",
        )
        for f in rows[:20]
    ]
    if len(rows) > 20:
        out.append(
            Item(
                "Finance overview",
                f"{len(rows) - 20} more financial check findings to review",
                "Each one is on the Anomaly checks page.",
                url,
                "warning",
                nav="anomalies",
            )
        )
    return out


def overview_line(user) -> str:
    n = open_findings().count()
    if not n:
        return "Nothing unusual found."
    return f"{n} open finding{'' if n == 1 else 's'} to review."
