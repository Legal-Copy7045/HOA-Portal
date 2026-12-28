"""Vendors that charge the association's account as it uses them (D-USE-CHARGES,
owner 2026-12-24: "the postgrid charges needs to be for any vendor that does that").

Such a vendor sends no bill to wait for: its approved invoices are entered here as the
service is used, at what the use should cost, and a day later the bank shows one charge
for one or several of them, often a few cents off. With the automation on for a vendor
(``operations.standing``, kind ``use_charges``) the portal settles a charge by itself:

* the charge covers the vendor's oldest open invoices, as many as add up to it, exactly
  or within the tolerance the board approved (percent, dollars, or both: the smaller).
  When two sets fit, the one at least ``NEARER`` times nearer is taken, or nobody's is;
* the difference goes in the books on the invoices' own expense lines, split by their
  amounts to the cent (``_shares``): more is one new invoice a line, less voids the
  line's largest invoice and enters it again for what was charged. Nothing is edited;
* ``ledger.bankfeeds.settle.settle`` then records the payment, which now adds up.

Everything else is a row of "Bank payments to check" (``waiting``): another amount, two
sets that fit, an invoice nobody approved, no invoice, a charge over the limit, money
back. A board member accepts the difference there (``accept``) or picks other invoices.

It knows nothing about any one vendor. The mailing page asks ``outcome``.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from audit.services import record_event
from core import conflicts, request_cache
from core.money import format_cents
from core.policy import SYSTEM, require
from core.tolerance import Tolerance
from ledger.bankfeeds import settle
from ledger.bankfeeds.settle import Bill, SettleError, Waiting
from operations import standing
from operations.models import (
    Invoice,
    InvoicePayment,
    PaymentMethod,
    VendorCharge,
    VendorChargeBill,
)

KIND = "use_charges"
RECENT = 5
# Invoice ids -> the invoices each belongs with, for one that corrects earlier ones.
GOES_WITH = ("comms.postgrid_trueup.goes_with",)
MORE_RECENT = ("comms.mail_prices.recent",)  # what somebody else learned from the charges
EARLY_DAYS = 1  # a charge may post this long before its invoice's date (time zones)
OLDEST_DAYS = 120
UNPAID_DAYS = 30
CLOSE_DAYS = 5  # a charge this near an invoice of the same amount is that invoice's
TWICE_DAYS = 5  # the same amount again this soon, with nothing left to pay, may be a mistake
NEARER = 3  # of two sets within the tolerance, how many times nearer the first must be
NOT_YET = ("draft", "pending_approval")


class ChargeError(ValueError):
    """A refusal with a message safe to show."""


def tolerance(limits: dict) -> Tolerance:
    return Tolerance(limits.get("tolerance_percent"), limits.get("tolerance_cents"))


def loosens(old: dict, new: dict) -> bool:
    """Whether ``new`` settles a charge that ``old`` left to a person."""
    if new["charge_cents"] > old["charge_cents"]:
        return True
    was, now = tolerance(old), tolerance(new)
    # Both rise with the invoices' amount, then stay level: they can only cross where one
    # bends. ``most``: the largest amount a charge at the limit can still settle.
    most = 10**12
    if now.cents is not None:
        most = new["charge_cents"] + now.cents
    if now.percent is not None and now.percent < 100:
        most = min(most, new["charge_cents"] * 100 // (100 - now.percent) + 1)
    bends = {1, new["charge_cents"], most}
    for t in (was, now):
        if t.percent and t.cents:
            bend = t.cents * 100 // t.percent
            bends |= {bend, bend + 1}
    if now.percent and was.cents is not None:
        bends.add((was.cents + 1) * 100 // now.percent + 1)
    if was.percent and now.cents is not None:
        bends.add(max(1, now.cents * 100 // was.percent))
    return any(now.room(x) > was.room(x) for x in bends if 0 < x <= most)


def _on(states=None) -> dict[int, standing.State]:
    """vendor id -> the approval in force."""
    found = standing.states(KIND) if states is None else states
    return {
        s.approval.vendor_id: s
        for s in found
        if s.approval.kind == KIND and s.status == standing.IN_FORCE
    }


def vendor_ids() -> set[int]:
    """For pages: the vendors whose charges settle by themselves."""
    if not settle._features_on():
        return set()
    return set(_on(request_cache.remember("standing_states", standing.states)))


def in_force(vendor_id: int) -> standing.State | None:
    return standing.in_force(KIND, vendor_id) if settle._features_on() else None


def paid_by_charge():
    """Approved invoices nobody has to pay: the vendor takes the money, and the bank shows
    it within ``UNPAID_DAYS``. Older ones are on the list of invoices to pay again."""
    since = timezone.localdate() - datetime.timedelta(days=UNPAID_DAYS)
    return Q(vendor_id__in=vendor_ids(), invoice_date__gte=since)


# --- Which charge covers what ----------------------------------------------------------


def held_line_ids(lines) -> set[int]:
    """The bank lines naming such a vendor: the general matching and the coding rules
    leave them to this module (``settle.OWN_MATCHERS``)."""
    on = vendor_ids()
    if not on or not lines or not settle._features_on():
        return set()
    names = settle._Names()
    out = set()
    for line in lines:
        vendor, sure = names.vendor(line)
        # Money coming in is this vendor's only when the line says so clearly.
        if vendor is not None and vendor.pk in on and (sure or line.amount_cents < 0):
            out.add(line.pk)
    return out


def _vendor_of(line) -> set[int]:
    """The vendor with this automation on whose charge ``line`` is, if any."""
    vendor = settle._Names().vendor(line)[0] if held_line_ids([line]) else None
    return {vendor.pk} if vendor is not None else set()


def _first_dates(bills) -> dict[int, datetime.date]:
    """invoice id -> its date, or that of the invoice it was entered again for."""
    out = {b.invoice.pk: b.invoice.invoice_date for b in bills}
    was = {
        row.replacement_id: row.invoice
        for row in VendorChargeBill.objects.filter(replacement__isnull=False).select_related(
            "invoice"
        )
    }
    for pk in out:
        at, seen = pk, set()
        while at in was and at not in seen:
            seen.add(at)
            out[pk], at = min(out[pk], was[at].invoice_date), was[at].pk
    return out


def _open(vendor_ids_) -> dict[int, list[Bill]]:
    """Each vendor's invoices to pay, oldest first, and those not approved yet."""
    out: dict[int, list[Bill]] = {pk: [] for pk in vendor_ids_}
    for bill in settle.open_bills():
        if bill.invoice.vendor_id in out:
            out[bill.invoice.vendor_id].append(bill)
    for invoice in Invoice.objects.filter(
        vendor_id__in=list(out), state__in=NOT_YET
    ).select_related("vendor"):
        out[invoice.vendor_id].append(Bill(invoice, invoice.amount_cents))
    for bills in out.values():
        place = {b.invoice.pk: (b.invoice.invoice_date, b.invoice.pk) for b in bills}
        after = {pk: ids[-1] for pk, ids in _corrects(bills).items()}  # right after its last
        bills.sort(
            key=lambda b: (*place.get(after.get(b.invoice.pk), place[b.invoice.pk]), b.invoice.pk)
        )
    return out


def _corrects(bills) -> dict[int, list[int]]:
    """Each of ``bills`` that corrects others of them -> those, oldest first."""
    out: dict[int, list[int]] = {}
    for path in GOES_WITH:
        out |= import_string(path)([b.invoice.pk for b in bills])
    return out


def _twice(found: list[Bill], bills: list[Bill]) -> Invoice | None:
    """An open invoice that already holds the difference of some of ``found``."""
    held = {b.invoice.pk for b in found}
    for pk, ids in _corrects(bills).items():
        if pk not in held and held & set(ids):
            return next(b.invoice for b in bills if b.invoice.pk == pk)
    return None


def _total(bills) -> int:
    return sum(b.remaining for b in bills)


def _runs(bills: list[Bill], *, first: bool) -> list[list[Bill]]:
    """Invoices one after another, from the oldest (``first``) or from any."""
    starts = range(1) if first else range(len(bills))
    return [bills[i:j] for i in starts for j in range(i + 1, len(bills) + 1)]


def _approved(bills) -> bool:
    return all(b.invoice.state not in NOT_YET for b in bills)


@dataclass
class _Found:
    bills: list[Bill]
    why: str = ""


def _find(cents: int, bills: list[Bill], allowed: Tolerance, day=None) -> _Found:
    """What a charge of ``cents`` on ``day`` covers, and why a person must look."""
    ready = [b for b in bills if _approved([b])]
    for pool in (ready, bills):
        exact = [r for r in _runs(pool, first=True) if _total(r) == cents]
        if exact:
            return _Found(exact[0])
    # One invoice of exactly this amount from the days before settles: an older one that was
    # never charged doesn't hold up all later charges (#808). Any other set that comes to it
    # is for a person, before a tolerance is tried; so is one still waiting for approval.
    exact = {
        tuple(b.invoice.pk for b in r): r
        for pool in (bills, ready)
        for r in _runs(pool, first=False)
        if _total(r) == cents
    }
    if day is not None and exact:
        found = min(exact.values(), key=lambda r: (not _approved(r), len(r)))
        close = abs((day - found[0].invoice.invoice_date).days) <= CLOSE_DAYS
        if len(exact) == 1 and len(found) == 1 and close and _approved(found):
            return _Found(found)
        return _Found(found, "It fits these invoices, but an older one is still open.")
    for pool in (ready, bills):
        near = [r for r in _runs(pool, first=True) if allowed.allows(_total(r), cents)]
        near.sort(key=lambda r: abs(_total(r) - cents))
        off = [abs(_total(r) - cents) for r in near[:2]]
        # One more small letter often fits a tolerance too: the plainly nearer set wins.
        if len(near) == 1 or (near and off[0] * NEARER <= off[1]):
            return _Found(near[0])
        if near:
            return _Found(near[0], "More than one set of invoices fits this charge.")
    later = [r for r in _runs(ready[-60:], first=False) if allowed.allows(_total(r), cents)]
    if later:
        best = min(later, key=lambda r: abs(_total(r) - cents))
        return _Found(best, "It fits these invoices, but an older one is still open.")
    pool = ready or bills
    if not pool:
        return _Found([])
    best = min(_runs(pool, first=True), key=lambda r: abs(_total(r) - cents))
    return _Found(best, "The amount differs by more than the board allows.")


def _look(line, st, names, bills: list[Bill], undone: set[int]) -> Waiting:
    vendor, sure = names.vendor(line)
    row = Waiting(line, vendor=vendor)
    if line.amount_cents > 0:
        row.why = row.blocked = f"Money back from {vendor.name}."
        row.open_bill = True  # so the page offers the expense line, not a new bill
        return row
    day = line.posted_on
    dates = _first_dates(bills)
    near = [b for b in bills if -EARLY_DAYS <= (day - dates[b.invoice.pk]).days <= OLDEST_DAYS]
    row.open_bill = bool(near)
    if not near:
        row.why = _nothing_open(line, vendor)
        return row
    found = _find(row.cents, near, tolerance(st.limits), day)
    row.together = found.bills
    total = _total(found.bills)
    row.expected = total if total != row.cents else None
    waits = [b.invoice.number for b in found.bills if not _approved([b])]
    if waits:
        row.why = row.blocked = (
            f"{', '.join(waits[:3])} is not approved yet: this charge settles once it is."
        )
        return row
    if line.pk in undone:
        row.why = "It was recorded as a payment before and undone."
    elif found.why:
        row.why = found.why
    elif not sure:
        row.why = names.doubt(line, vendor)
    elif row.cents > st.limits["charge_cents"]:
        row.why = f"Over the {format_cents(st.limits['charge_cents'])} limit for one charge."
    row.others = [b for b in near if _approved([b])]
    row.blocked = settle._blocked(row)
    part = [b.invoice.number for b in found.bills if b.remaining != b.invoice.amount_cents]
    if row.ready and part and row.cents < total:
        row.why = f"{part[0]} is part paid, so the portal can't lower it to what was charged."
    if total != row.cents and (other := _twice(found.bills, bills)):
        # Also when it waits for another reason: nothing is offered that is refused (#786).
        # A guess says nothing about the other invoices: those can still be picked.
        held = f"{other.number} already holds a difference for these invoices."
        if found.why and not row.blocked and len(row.others) > 1:
            row.not_these = f"{held} Choose the invoices this charge paid."
        else:
            row.blocked = f"{held} Once a board member voids it, this charge settles with its own."
            row.why = row.why or row.blocked
    if row.ready and not _carried(st, found.bills, abs(total - row.cents)):
        row.why = "The difference needs a board member's approval."
    if row.ready:
        row.why = row.blocked
    return row


def _carried(st, bills: list[Bill], difference: int) -> bool:
    """Whether the people behind the automation may approve that difference."""
    from operations import authorize

    return not difference or authorize.approval_carries(st.approval, bills[0].invoice, difference)


def _nothing_open(line, vendor) -> str:
    since = line.posted_on - datetime.timedelta(days=TWICE_DAYS)
    same = VendorCharge.objects.filter(
        settlement__undone_by__isnull=True,
        charged_cents=-line.amount_cents,
        bills__invoice__vendor=vendor,
        settlement__transaction__posted_on__range=(since, line.posted_on),
    ).exists()
    if same:
        return (
            f"{vendor.name} charged this amount a few days ago too, and nothing is left to pay: "
            "it may have charged twice."
        )
    return f"Nothing from {vendor.name} is waiting for a payment."


def _rows() -> list[tuple[Waiting, standing.State]]:
    """Every charge, oldest first; what an earlier one covers is gone for the next."""
    if not settle._features_on():
        return []
    on = _on()
    if not on:
        return []
    lines = settle.lines_of(held_line_ids)
    if not lines:
        return []
    names, bills = settle._Names(), _open(on)
    undone = settle.undone_line_ids()
    named = [(x, names.vendor(x)[0]) for x in sorted(lines, key=lambda x: (x.posted_on, x.pk))]
    named = [(line, vendor) for line, vendor in named if vendor.pk in on]
    recorded = settle._recorded([Waiting(line, vendor=vendor) for line, vendor in named])
    out = []
    for line, vendor in named:
        row = _look(line, on[vendor.pk], names, bills[vendor.pk], undone)
        row.why = row.why or recorded.get(line.pk, "")
        if row.ready:
            taken = {b.invoice.pk for b in row.together}
            bills[vendor.pk] = [b for b in bills[vendor.pk] if b.invoice.pk not in taken]
        out.append((row, on[vendor.pk]))
    return out


def waiting() -> list[Waiting]:
    """The charges a person looks at (``settle.MORE_ROWS``). One that should have settled
    by itself and is still here a day later is among them: nothing fails unseen."""
    if not vendor_ids():
        return []
    late = timezone.now() - datetime.timedelta(days=1)
    out = []
    for row, _st in _rows():
        if row.ready and row.line.imported_at < late:
            row.why = (
                "The portal has not settled it yet. It tries again every night, or settle it here."
            )
        if row.ready:
            continue
        if row.together and not row.blocked:
            row.accept_url = reverse("charge_accept")
        else:
            row.others = []
        out.append(row)
    return out


# --- The difference in the books -----------------------------------------------------------


def _shares(bills: list[Bill], cents: int) -> list[int]:
    """``cents`` split over ``bills`` by their amounts, to the cent."""
    total = _total(bills)
    out = [cents * b.remaining // total for b in bills]
    # What rounding down left goes to those it took the most from.
    order = sorted(range(len(bills)), key=lambda i: (-(cents * bills[i].remaining % total), i))
    for i in order[: cents - sum(out)]:
        out[i] += 1
    return out


def _number(vendor, wanted: str) -> str:
    wanted = wanted[:50]
    taken = set(
        Invoice.objects.filter(vendor=vendor, number__startswith=wanted).values_list(
            "number", flat=True
        )
    )
    tries = [wanted, *(f"{wanted}-{n}" for n in range(2, len(taken) + 3))]
    return next(t for t in tries if t not in taken)


def _enter(basis: dict, request, **fields) -> Invoice:
    """An invoice of the difference, approved on ``basis``."""
    from operations import authorize, services

    invoice = services.create_invoice(actor=SYSTEM, request=request, **fields)
    invoice = authorize.authorize(
        invoice, estimated_cents=invoice.amount_cents, request=request, **basis
    )
    if invoice.state != "approved":
        raise ChargeError("The difference could not be entered, so the charge waits.")
    return invoice


def _more(line, bills, cents, *, basis, request) -> Invoice:
    invoice = bills[0].invoice
    numbers = ", ".join(b.invoice.number for b in bills[:5]) + (" and others" * (len(bills) > 5))
    return _enter(
        basis,
        request,
        vendor=invoice.vendor,
        number=_number(invoice.vendor, f"CHARGE-{line.pk}"),
        invoice_date=line.posted_on,
        amount_cents=cents,
        category=invoice.category,
        fund=invoice.fund,
        description=(
            f"What {invoice.vendor.name}'s bank charge was more than expected for {numbers}."
        ),
    )


def _less(bills, cents, *, basis, request) -> dict[int, Invoice | None]:
    """Take ``cents`` off the line's largest invoices: each voided, and entered again
    for the rest. invoice id -> its replacement (None: nothing was left of it)."""
    from operations import services

    out: dict[int, Invoice | None] = {}
    for bill in sorted(bills, key=lambda b: (-b.remaining, b.invoice.pk)):
        if not cents:
            break
        old = bill.invoice
        if bill.remaining != old.amount_cents:
            raise ChargeError(f"{old.number} is part paid, so its amount can't be corrected here.")
        off = min(cents, bill.remaining)
        cents -= off
        services.INVOICE.apply(
            old, "void_approved", actor=SYSTEM, note="The bank charge was lower: entered again"
        )
        out[old.pk] = (
            _enter(
                basis,
                request,
                vendor=old.vendor,
                number=_number(old.vendor, f"{old.number}-charged"),
                # Today, as the void: the month of the first invoice may be closed.
                invoice_date=timezone.localdate(),
                amount_cents=old.amount_cents - off,
                category=old.category,
                fund=old.fund,
                due_date=old.due_date,
                work_order=old.work_order,
                contract=old.contract,
                covers_from=old.covers_from,
                covers_months=old.covers_months,
                description=(
                    f"{old.description} The bank charge was {format_cents(off)} lower, so "
                    f"{old.number} is entered again."
                ),
            )
            if old.amount_cents > off
            else None
        )
        if out[old.pk] and old.contract_period:  # its month under the contract stays used
            Invoice.objects.filter(pk=out[old.pk].pk).update(contract_period=old.contract_period)
    return out


def _settle(line, bills: list[Bill], *, basis: dict, actor, request=None) -> VendorCharge:
    """Book the difference, record the payment, and keep what was expected: together,
    or not at all."""
    from operations.services import OperationsError

    charged, expected = -line.amount_cents, _total(bills)
    difference = charged - expected
    shares = _shares(bills, abs(difference))
    lines: dict[tuple, list[int]] = {}
    for i, b in enumerate(bills):
        lines.setdefault((b.invoice.category_id, b.invoice.fund), []).append(i)
    added: dict[int, Invoice] = {}  # position -> the invoice of its line's difference
    again: dict[int, Invoice | None] = {}
    pay = {b.invoice.pk: b.invoice for b in bills}
    try:
        for where in lines.values() if difference else ():
            part, cents = [bills[i] for i in where], sum(shares[i] for i in where)
            if not cents:
                continue
            if difference > 0:
                invoice = _more(line, part, cents, basis=basis, request=request)
                pay[invoice.pk] = invoice
                added.update(dict.fromkeys(where, invoice))
            else:
                again |= _less(part, cents, basis=basis, request=request)
        for old, new in again.items():
            del pay[old]
            if new is not None:
                pay[new.pk] = new
        done = settle.settle(line, list(pay.values()), actor=actor, request=request)
    except (OperationsError, SettleError) as exc:
        raise ChargeError(str(exc)) from exc
    charge = VendorCharge.objects.create(
        settlement=done,
        approval=basis.get("standing"),
        accepted_by=basis.get("person"),
        expected_cents=expected,
        charged_cents=charged,
    )
    sign = 1 if difference > 0 else -1
    VendorChargeBill.objects.bulk_create(
        VendorChargeBill(
            charge=charge,
            invoice=b.invoice,
            estimated_cents=b.remaining,
            charged_cents=b.remaining + sign * shares[i],
            difference=added.get(i),
            replacement=again.get(b.invoice.pk),
        )
        for i, b in enumerate(bills)
    )
    record_event(
        "vendor.charge_settled",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=charge,
        metadata={
            "line_id": line.pk,
            "invoices": len(bills),
            "expected_cents": expected,
            "charged_cents": charged,
            "automatic": actor is SYSTEM,
        },
    )
    return charge


def lock_settlements() -> None:
    """The lock every bank settlement takes: one at a time."""
    from ledger.models import AccountingSetup

    AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)


def _still_open(bills: list[Bill]) -> bool:
    """Each is still to pay, for as much as was looked at."""
    now = {b.invoice.pk: b.remaining for b in settle.open_bills()}
    return all(now.get(b.invoice.pk) == b.remaining for b in bills)


def _held_already(line, bills: list[Bill]) -> Invoice | None:
    """Under the lock: the invoice that already holds a difference ``line`` would book."""
    if _total(bills) == -line.amount_cents:
        return None
    vendor_id = bills[0].invoice.vendor_id
    return _twice(bills, _open([vendor_id])[vendor_id])


def settle_waiting() -> int:
    """Settle every charge nobody needs to look at."""
    from core.workflow import WorkflowError
    from operations import authorize

    authorize.finish_waiting()
    done, stuck = 0, set()
    for row, st in _rows():
        vendor_id = st.approval.vendor_id
        if not row.ready or vendor_id in stuck:
            continue
        try:
            with transaction.atomic():
                lock_settlements()
                if (
                    not standing.hold(st)
                    or not _still_open(row.together)
                    or _held_already(row.line, row.together)
                ):
                    raise ChargeError("Changed meanwhile.")
                _settle(row.line, row.together, basis={"standing": st.approval}, actor=SYSTEM)
        except (ChargeError, WorkflowError):
            stuck.add(vendor_id)  # later ones were worked out as if this one had settled
            continue
        done += 1
    return done


def accept(line, invoice_ids, *, actor, request=None) -> VendorCharge:
    """A board member says ``line`` paid these invoices and accepts the difference."""
    from core import approval_rules
    from core.workflow import WorkflowError
    from operations import services

    ids = set(invoice_ids)
    bills = [b for b in settle.open_bills() if b.invoice.pk in ids]
    if not ids or len(bills) != len(ids):
        raise ChargeError("One of these invoices was paid or changed meanwhile. Look again.")
    if len({b.invoice.vendor_id for b in bills}) != 1:
        raise ChargeError("One bank charge pays the invoices of one vendor.")
    if line.amount_cents >= 0:
        raise ChargeError("Only money paid out can pay an invoice.")
    invoice = bills[0].invoice
    if invoice.vendor_id not in _vendor_of(line):
        raise ChargeError(f"This bank line is not a charge of {invoice.vendor.name}.")
    require(actor, "invoice.approve", matter=invoice, second=False, request=request)
    require(actor, "invoice.record_payment")
    require(actor, "bank_feed.match")
    for b in bills:
        conflicts.refuse(
            actor, b.invoice, area="invoice", action="settle", request=request, error=ChargeError
        )
    why = services.own_interest(actor, invoice)
    if why:
        conflicts.audit_refusal(actor, invoice, area="invoice", action="settle", request=request)
        raise ChargeError(f"{why}, so another board member decides.")
    difference = abs(_total(bills) + line.amount_cents)
    if approval_rules.approvals_needed(services.INVOICE_RULE, difference) > 1:
        raise ChargeError(
            f"The difference of {format_cents(difference)} needs two approvals: enter it as an "
            "invoice instead."
        )
    approval_rules.require_fresh(services.INVOICE_RULE, request, error=ChargeError)
    try:
        with transaction.atomic():
            lock_settlements()
            if not _still_open(bills):
                raise ChargeError("One of these invoices was paid or changed meanwhile.")
            if other := _held_already(line, bills):
                raise ChargeError(
                    f"{other.number} already holds a difference for these invoices. Void it first."
                )
            return _settle(line, bills, basis={"person": actor}, actor=actor, request=request)
    except WorkflowError as exc:
        raise ChargeError(str(exc)) from exc


def undone(done) -> None:
    """A settlement was taken back (``settle.AFTER_UNDO``): the invoice of its
    difference goes too, or the next match would count it twice. One entered again for
    less stays: the vendor's next charge settles it."""
    from operations import services

    for pk in set(
        VendorChargeBill.objects.filter(
            charge__settlement=done, difference__isnull=False
        ).values_list("difference_id", flat=True)
    ):
        invoice = Invoice.objects.get(pk=pk)
        if invoice.state == "approved":
            services.INVOICE.apply(
                invoice, "void_approved", actor=SYSTEM, note="Its bank charge was undone"
            )


# --- Shown -----------------------------------------------------------------------------


def _standing_bills():
    return VendorChargeBill.objects.filter(charge__settlement__undone_by__isnull=True)


def now_owed(invoices) -> dict[int, int | None]:
    """invoice id -> what it comes to now: its share of the bank's charge, its amount,
    or None when it is owed no longer (voided or declined)."""
    invoices = list(invoices)
    out = {i.pk: None if i.state in ("void", "rejected") else i.amount_cents for i in invoices}
    for row in VendorChargeBill.objects.filter(invoice_id__in=list(out)).select_related(
        "replacement"
    ):
        new = row.replacement
        if out[row.invoice_id] is None and new is not None:
            out[row.invoice_id] = now_owed([new])[new.pk]
    entered = {i.pk: i.amount_cents for i in invoices}
    for pk, expected, cents in (
        _standing_bills()
        .filter(invoice_id__in=list(out))
        .values_list("invoice_id", "estimated_cents", "charged_cents")
    ):
        out[pk] = entered[pk] + cents - expected  # part of it may have been paid before
    for pk, cents in InvoicePayment.objects.filter(
        invoice_id__in=list(out), method=PaymentMethod.LESS
    ).values_list("invoice_id", "amount_cents"):
        if out[pk] is not None:
            out[pk] -= cents  # closed without paying (D-BILL-LESS)
    return out


@dataclass(frozen=True)
class Outcome:
    """What an estimated invoice came to at the bank."""

    estimated_cents: int
    charged_cents: int
    on: datetime.date
    together: int = 1  # invoices the same charge covered

    @property
    def difference_cents(self) -> int:
        return self.charged_cents - self.estimated_cents

    @property
    def off_cents(self) -> int:
        return abs(self.difference_cents)


def outcome(invoice) -> Outcome | None:
    """The bank charge that paid ``invoice``, or None while there is none."""
    if invoice is None:
        return None
    first, seen = invoice.amount_cents, set()
    while invoice is not None and invoice.pk not in seen:
        seen.add(invoice.pk)
        row = (
            _standing_bills()
            .filter(invoice=invoice)
            .select_related("charge__settlement__transaction")
            .first()
        )
        if row is not None:
            charge = row.charge
            return Outcome(
                first,
                invoice.amount_cents + row.charged_cents - row.estimated_cents,
                charge.settlement.transaction.posted_on,
                charge.bills.count(),
            )
        # Entered again for less by a charge that was undone since.
        again = VendorChargeBill.objects.filter(invoice=invoice, replacement__isnull=False)
        found = again.select_related("replacement").last()
        if found is None:
            break
        invoice = found.replacement
    paid = (
        InvoicePayment.objects.filter(
            invoice=invoice, settlement_item__settlement__in=settle.standing()
        )
        .order_by("pk")
        .last()
    )
    if paid is None or invoice.state != "paid":
        return None
    return Outcome(first, invoice.amount_cents, paid.paid_on)


def recent() -> list[tuple]:
    """(when, words, url) of the charges settled lately, newest first."""
    rows = VendorCharge.objects.filter(
        settlement__undone_by__isnull=True, approval__isnull=False
    ).prefetch_related("bills__invoice__vendor")[:RECENT]
    out = []
    for c in rows:
        bills = list(c.bills.all())
        off = c.difference_cents
        out.append(
            (
                c.at,
                f"{bills[0].invoice.vendor.name}: {format_cents(c.charged_cents)} settled "
                f"{len(bills)} invoice{'' if len(bills) == 1 else 's'}"
                + (
                    f", {format_cents(abs(off))} {'more' if off > 0 else 'less'} than expected"
                    if off
                    else ""
                ),
                reverse("invoice_detail", args=[bills[0].invoice_id]),
            )
        )
    for path in MORE_RECENT:
        out += import_string(path)()
    return sorted(out, key=lambda row: row[0], reverse=True)
