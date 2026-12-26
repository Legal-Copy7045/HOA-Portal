"""Insurance claims (D85, optional feature "insurance_claims").

Claims against the association's own policies. The board and the manager
record a claim and keep it current (dates, the adjuster, the insurer's
answers, deadlines, photos and documents, related work orders, money
expected and received); accepting a settlement and closing or reopening a
claim are board decisions. A settlement at or above rule
``insurance.second_approval_cents`` needs two different board members.

    reported -> under_review -> approved / denied -> paid -> closed
    closed or denied -> reopened (under review again)

Owners never see claims (board, manager and auditor only). Proof of loss
due dates and appeal deadlines put a reminder on My items 14 days ahead.
The books code the bank lines; this records what is expected and
what arrived.
"""

from __future__ import annotations

import datetime
import re

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from community.rules import rule
from core.money import format_cents
from core.policy import can, require
from operations.models_options import (
    ClaimState,
    InsuranceClaim,
    InsuranceClaimEvent,
    InsuranceMoney,
    SettlementApproval,
    SettlementOffer,
)

FEATURE = "insurance_claims"
FILE_LABEL = "Claim file"
OPEN_STATES = (ClaimState.REPORTED, ClaimState.UNDER_REVIEW, ClaimState.APPROVED, ClaimState.PAID)

for _name, _text, _fields in (
    ("insurance.claim_recorded", "Insurance claim recorded", ("claim_id",)),
    ("insurance.claim_updated", "Insurance claim details changed", ("claim_id",)),
    ("insurance.claim_state", "Insurance claim status changed", ("claim_id", "from", "to")),
    ("insurance.offer_recorded", "Settlement offer recorded", ("claim_id", "amount_cents")),
    (
        "insurance.offer_approved",
        "Settlement acceptance approved",
        ("claim_id", "approvals", "required"),
    ),
    ("insurance.money_recorded", "Insurance money recorded", ("claim_id", "kind", "amount_cents")),
    (
        "insurance.proceeds_recorded",
        "Insurance payment received into the books",
        ("claim_id", "amount_cents", "fund", "line_id", "entry_id"),
    ),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))


class ClaimError(ValueError):
    """A refusal the page shows."""


# --- The association policy (document renewals, D72) -------------------------------------


def _norm(text: str) -> str:
    return "".join((text or "").split()).casefold()


def policy_for(claim: InsuranceClaim):
    """The association's policy (documents renewals ``InsurancePolicy``) the
    claim is against, read from the carrier and policy number typed on the
    claim: the term with that number (or, without a number, with that
    carrier) in force on the incident date, else the latest such term. None
    when nothing matches."""
    from documents.renewal_models import InsurancePolicy

    number, carrier = _norm(claim.policy_number), _norm(claim.carrier)
    if not number and not carrier:
        return None
    candidates = [
        p
        for p in InsurancePolicy.objects.order_by("-starts_on", "-id")
        if (number and _norm(p.policy_number) == number)
        or (not number and carrier and _norm(p.carrier) == carrier)
    ]
    for p in candidates:
        if p.starts_on <= claim.incident_on <= p.ends_on:
            return p
    return candidates[0] if candidates else None


def policy_label(claim: InsuranceClaim) -> str:
    """The policy as people read it: the matching association policy record
    (kind, carrier, number), else the carrier and policy number typed on the
    claim."""
    policy = policy_for(claim)
    if policy is not None:
        parts = (
            f"{policy.get_kind_display()} insurance",
            policy.carrier,
            policy.policy_number,
        )
        return " · ".join(p for p in parts if p)
    return " · ".join(p for p in (claim.carrier, claim.policy_number) if p)


# --- Reading ---------------------------------------------------------------------------------


def money_totals(claim: InsuranceClaim) -> dict[str, int]:
    rows = dict(
        claim.money.values_list("kind").annotate(s=Sum("amount_cents")).values_list("kind", "s")
    )
    return {"expected": rows.get("expected", 0) or 0, "received": rows.get("received", 0) or 0}


def books_totals(claim: InsuranceClaim) -> dict[str, int]:
    """Money received in the books (its deposit coded to insurance claim
    proceeds and not undone) against money received but not linked."""
    received = money_totals(claim)["received"]
    in_books = sum(
        m.amount_cents
        for m in claim.money.filter(kind=InsuranceMoney.RECEIVED, gl_entry__isnull=False)
        if books_status(m) == "in_books"
    )
    return {"in_books": in_books, "not_in_books": received - in_books}


def books_status(m: InsuranceMoney) -> str:
    """Where a money row stands in the books: "in_books" (its bank deposit
    is coded to insurance claim proceeds), "undone" (that coding was undone
    since), "not_linked" (a received row typed without its deposit) or ""
    (expected money)."""
    if m.kind != InsuranceMoney.RECEIVED:
        return ""
    if m.gl_entry_id is None:
        return "not_linked"
    from ledger.books.models import GLEntry

    if GLEntry.objects.filter(reverses_id=m.gl_entry_id).exists():
        return "undone"
    return "in_books"


def offer_status(offer: SettlementOffer) -> str:
    count = offer.approvals.count()
    if count >= offer.required_approvals:
        return "accepted"
    if count:
        from core import approval_rules

        if approval_rules.approved_alone(offer, "insurance.accept"):
            return "accepted"  # initial setup mode (D112)
    return "pending"


def accepted_offer(claim: InsuranceClaim) -> SettlementOffer | None:
    for offer in reversed(list(claim.offers.prefetch_related("approvals"))):
        if offer_status(offer) == "accepted":
            return offer
    return None


def deadlines(claim: InsuranceClaim) -> list[tuple[str, datetime.date]]:
    out = []
    if claim.proof_of_loss_due and claim.state in (ClaimState.REPORTED, ClaimState.UNDER_REVIEW):
        out.append(("Proof of loss due", claim.proof_of_loss_due))
    if claim.appeal_deadline and claim.state == ClaimState.DENIED:
        out.append(("Appeal deadline", claim.appeal_deadline))
    return out


# --- Changes ---------------------------------------------------------------------------------


def _event(claim, action, actor, *, from_state="", to_state="", note=""):
    InsuranceClaimEvent.objects.create(
        claim=claim,
        action=action,
        from_state=from_state,
        to_state=to_state,
        note=note[:2000],
        by=actor,
    )


FIELDS = (
    "carrier",
    "policy_number",
    "incident_on",
    "discovered_on",
    "description",
    "location",
    "common_area",
    "claim_number",
    "adjuster_name",
    "adjuster_contact",
    "estimate_cents",
    "deductible_cents",
    "proof_of_loss_due",
    "appeal_deadline",
)


def _check(values: dict) -> None:
    if not (values.get("carrier") or "").strip():
        raise ClaimError("Name the insurance company.")
    if not values.get("incident_on"):
        raise ClaimError("Give the date of the loss.")
    if not (values.get("description") or "").strip():
        raise ClaimError("Describe what happened.")
    if values["incident_on"] > timezone.localdate():
        raise ClaimError("The date of the loss cannot be in the future.")
    found = values.get("discovered_on")
    if found and found < values["incident_on"]:
        raise ClaimError("It cannot have been found before it happened.")


def create(*, actor, request=None, work_orders=(), **values) -> InsuranceClaim:
    require(actor, "insurance.record")
    values = {k: v for k, v in values.items() if k in FIELDS}
    _check(values)
    for key, value in list(values.items()):
        if isinstance(value, str):
            values[key] = value.strip()
    with transaction.atomic():
        claim = InsuranceClaim.objects.create(created_by=actor, **values)
        if work_orders:
            claim.work_orders.set(work_orders)
        _event(claim, "reported", actor, to_state=claim.state)
    record_event(
        "insurance.claim_recorded",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk},
    )
    return claim


def _locked(claim: InsuranceClaim) -> InsuranceClaim:
    """The caller's claim read again under its row lock (inside a transaction)."""
    InsuranceClaim.objects.select_for_update().get(pk=claim.pk)
    claim.refresh_from_db()
    return claim


def update(claim: InsuranceClaim, *, actor, request=None, work_orders=None, **values):
    require(actor, "insurance.record")
    values = {k: v for k, v in values.items() if k in FIELDS}
    with transaction.atomic():
        _locked(claim)
        if claim.state == ClaimState.CLOSED:
            raise ClaimError("Reopen the claim to change it.")
        merged = {f: getattr(claim, f) for f in FIELDS} | values
        _check(merged)
        for key, value in values.items():
            setattr(claim, key, value.strip() if isinstance(value, str) else value)
        # These fields only: the claim's state has its own steps.
        claim.save(update_fields=list(values))
        if work_orders is not None:
            claim.work_orders.set(work_orders)
        _event(claim, "updated", actor, note=", ".join(sorted(values)))
    record_event(
        "insurance.claim_updated",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk},
    )
    return claim


TRANSITIONS = {
    # action: (sources, target, permission, label, note required)
    "review": (
        {ClaimState.REPORTED},
        ClaimState.UNDER_REVIEW,
        "insurance.record",
        "Insurer is reviewing",
        False,
    ),
    "deny": (
        {ClaimState.REPORTED, ClaimState.UNDER_REVIEW},
        ClaimState.DENIED,
        "insurance.record",
        "Insurer denied the claim",
        True,
    ),
    "close": (
        {ClaimState.PAID, ClaimState.DENIED, ClaimState.APPROVED},
        ClaimState.CLOSED,
        "insurance.decide",
        "Close the claim",
        True,
    ),
    "reopen": (
        {ClaimState.CLOSED, ClaimState.DENIED},
        ClaimState.UNDER_REVIEW,
        "insurance.decide",
        "Reopen (appeal or new information)",
        True,
    ),
}


def _settled_again(claim: InsuranceClaim, action: str) -> bool:
    """A reopened claim whose newest offer was accepted before can be closed again
    without a new offer to accept."""
    if action != "close" or claim.state != ClaimState.UNDER_REVIEW:
        return False
    latest = claim.offers.order_by("-created_at", "-id").first()
    return latest is not None and offer_status(latest) == "accepted"


def change_state(claim: InsuranceClaim, action: str, *, actor, note: str = "", request=None):
    if action not in TRANSITIONS:
        raise ClaimError("Unknown step.")
    sources, target, permission, _label, note_required = TRANSITIONS[action]
    # D170 (0.60.1 review BUG-001): one board member's step, never a second
    # approval, so a narrowing of the permission applies.
    from core.workflow import waiting_since

    require(
        actor, permission, matter=claim, since=waiting_since(claim), second=False, request=request
    )
    if note_required and not note.strip():
        raise ClaimError("Please add a note explaining this step.")
    with transaction.atomic():
        claim = InsuranceClaim.objects.select_for_update().get(pk=claim.pk)
        if claim.state not in sources and not _settled_again(claim, action):
            raise ClaimError(f"Not possible while {claim.get_state_display().lower()}.")
        before = claim.state
        InsuranceClaim.objects.filter(pk=claim.pk).update(
            state=target, state_changed_at=timezone.now()
        )
        _event(claim, action, actor, from_state=before, to_state=target, note=note)
    record_event(
        "insurance.claim_state",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk, "from": before, "to": target},
    )
    claim.refresh_from_db()
    return claim


def available_steps(claim: InsuranceClaim, user) -> list[tuple[str, str, bool]]:
    return [
        (action, label, note_required)
        for action, (sources, _t, permission, label, note_required) in TRANSITIONS.items()
        if (claim.state in sources or _settled_again(claim, action)) and can(user, permission)
    ]


RULE = "insurance.settlement"  # its approval rule (D181, core.approval_rules)


def approvals_needed(amount_cents: int) -> int:
    """Its approval rule (D181): by default one, two at or above the amount
    (no amount recorded, or 0: one)."""
    from core import approval_rules

    threshold = rule("insurance.second_approval_cents") or 0
    return approval_rules.approvals_needed(RULE, amount_cents if threshold else None)


def record_offer(
    claim: InsuranceClaim, *, amount_cents: int, note: str = "", actor, request=None
) -> SettlementOffer:
    """The insurer's settlement offer, recorded by the board or manager."""
    require(actor, "insurance.record")
    if claim.state not in (ClaimState.REPORTED, ClaimState.UNDER_REVIEW, ClaimState.APPROVED):
        raise ClaimError("Offers are recorded while the claim is open.")
    if not amount_cents or amount_cents <= 0:
        raise ClaimError("The offer must be more than zero.")
    offer = SettlementOffer.objects.create(
        claim=claim,
        amount_cents=amount_cents,
        required_approvals=approvals_needed(amount_cents),
        note=note.strip(),
        recorded_by=actor,
    )
    _event(claim, "offer", actor, note=f"Offer {format_cents(amount_cents)}")
    record_event(
        "insurance.offer_recorded",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk, "amount_cents": amount_cents},
    )
    return offer


def may_accept(offer: SettlementOffer, user) -> bool:
    """For the claim's page and My items: whether a press of Accept settlement
    could count: not approved by them yet, or theirs to finish alone (#533)."""
    from core import approval_rules

    if offer_status(offer) != "pending":
        return False
    return not offer.approvals.filter(approver=user).exists() or approval_rules.could_fall_back(
        RULE, user, started_at=offer.created_at
    )


def _refuse_twice(offer: SettlementOffer, actor, request) -> bool:
    """Whether ``actor`` approved this offer before and may now finish it alone; refused
    when they may not."""
    from core import approval_rules

    if not offer.approvals.filter(approver=actor).exists():
        return False
    if not approval_rules.fallback(RULE, actor, request, started_at=offer.created_at):
        raise ClaimError(
            approval_rules.refusal(
                RULE,
                "You have already approved accepting this offer.",
                request=request,
                started_at=offer.created_at,
                starter=False,
                actor=actor if offer_status(offer) == "pending" else None,
            )
        )
    return True


def approve_offer(offer: SettlementOffer, *, actor, request=None) -> str:
    """One board member's approval to accept the settlement. When it has the
    approvals it needs, the claim is approved and the amount is expected."""
    require(
        actor,
        "insurance.decide",
        matter=offer.claim,
        second=offer.approvals.exclude(approver=actor).exists(),
        request=request,
    )
    from core import approval_rules

    # Refused before any sign-in check that couldn't help (#537). One acting alone after an
    # approval that needed a second is asked for the check and finishes it (#533 SIR-561).
    _refuse_twice(offer, actor, request)
    # Its approval rule's fresh check (D181; off unless the board sets it).
    approval_rules.require_fresh(RULE, request, error=ClaimError)
    claim = offer.claim
    with transaction.atomic():
        claim = InsuranceClaim.objects.select_for_update().get(pk=claim.pk)
        if claim.state not in (ClaimState.REPORTED, ClaimState.UNDER_REVIEW):
            raise ClaimError("This claim is not waiting on a settlement.")
        if offer.claim.offers.order_by("-created_at", "-id").first().pk != offer.pk:
            raise ClaimError("A newer offer was recorded; decide that one.")
        if offer_status(offer) == "accepted":
            # A claim reopened since: its amount is expected already.
            raise ClaimError(
                "This offer is already accepted. Record the insurer's new offer to decide on it."
            )
        again = _refuse_twice(offer, actor, request)
        threshold = rule("insurance.second_approval_cents") or 0
        # D181 (the inventory's finding): the one who recorded the offer no
        # longer accepts it alone, unless its approval rule is set to one.
        recorder = offer.recorded_by_id == actor.pk and approval_rules.needs_second(
            RULE, offer.amount_cents if threshold else None
        )
        fallback = approval_rules.fallback(RULE, actor, request, started_at=offer.created_at)
        if recorder and not fallback:
            raise ClaimError(
                approval_rules.refusal(
                    RULE,
                    "You recorded this offer; a different board member accepts it.",
                    request=request,
                    started_at=offer.created_at,
                    actor=actor if offer_status(offer) == "pending" else None,
                    amount_cents=offer.amount_cents if threshold else None,
                )
            )
        by_rule = approval_rules.starter_alone(
            RULE,
            actor,
            request,
            is_starter=offer.recorded_by_id == actor.pk and not fallback,
            amount_cents=offer.amount_cents if threshold else None,
            error=ClaimError,
            words="You recorded this offer; a different board member accepts it.",
        )
        if not again:
            try:
                with transaction.atomic():
                    SettlementApproval.objects.create(offer=offer, approver=actor)
            except IntegrityError as exc:
                raise ClaimError("You have already approved accepting this offer.") from exc
        count = offer.approvals.count()
        alone = (count < offer.required_approvals or recorder) and fallback
        if alone:
            approval_rules.record_alone(
                RULE, actor, request, "insurance.accept", offer, basis=alone
            )
        elif by_rule and count >= offer.required_approvals:
            approval_rules.record_alone(
                RULE, actor, request, "insurance.accept", offer, basis=by_rule
            )
        if count >= offer.required_approvals or alone:
            InsuranceClaim.objects.filter(pk=claim.pk).update(
                state=ClaimState.APPROVED, state_changed_at=timezone.now()
            )
            InsuranceMoney.objects.create(
                claim=claim,
                kind=InsuranceMoney.EXPECTED,
                amount_cents=offer.amount_cents,
                on=timezone.localdate(),
                reference=f"Settlement #{offer.pk}",
                recorded_by=actor,
            )
            _event(
                claim,
                "settlement_accepted",
                actor,
                from_state=claim.state,
                to_state=ClaimState.APPROVED,
                note=format_cents(offer.amount_cents),
            )
        else:
            _event(
                claim, "settlement_approval", actor, note=f"{count} of {offer.required_approvals}"
            )
    record_event(
        "insurance.offer_approved",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk, "approvals": count, "required": offer.required_approvals},
    )
    return offer_status(offer)


# A form sent twice; a real second payment has its own reference.
SAME_MONEY = datetime.timedelta(minutes=10)


def record_money(
    claim: InsuranceClaim,
    *,
    kind: str,
    amount_cents: int,
    on: datetime.date,
    reference: str = "",
    actor,
    request=None,
) -> InsuranceMoney:
    """Money expected or received (negative corrects an earlier line). The
    first receipt on an approved claim marks it paid."""
    require(actor, "insurance.record")
    if kind not in (InsuranceMoney.EXPECTED, InsuranceMoney.RECEIVED):
        raise ClaimError("Expected or received?")
    if not amount_cents:
        raise ClaimError("Give the amount.")
    with transaction.atomic():
        _locked(claim)
        if claim.state == ClaimState.CLOSED:
            raise ClaimError("Reopen the claim to record money on it.")
        again = claim.money.filter(
            kind=kind,
            amount_cents=amount_cents,
            on=on,
            reference=reference.strip()[:80],
            recorded_by=actor,
            gl_entry__isnull=True,
            created_at__gte=timezone.now() - SAME_MONEY,
        ).last()
        # One corrected since was taken off again: typing it anew is no repeat.
        if (
            again is not None
            and not claim.money.filter(
                kind=kind, amount_cents=-amount_cents, pk__gt=again.pk
            ).exists()
        ):
            raise ClaimError(
                "You recorded this same amount a moment ago, so it was not added again. A "
                "second payment like it needs its own reference."
            )
        row = InsuranceMoney.objects.create(
            claim=claim,
            kind=kind,
            amount_cents=amount_cents,
            on=on,
            reference=reference.strip()[:80],
            recorded_by=actor,
        )
        if kind == InsuranceMoney.RECEIVED:
            _mark_paid(claim, actor)
    record_event(
        "insurance.money_recorded",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk, "kind": kind, "amount_cents": amount_cents},
    )
    claim.refresh_from_db()
    return row


_DATES = re.compile(r"\b(?:[0-9]{1,2}/[0-9]{1,2}(?:/[0-9]{2,4})?|[0-9]{4}(?:-[0-9]{2}){2})\b")
TYPED_DAYS = 10  # how far a receipt's typed date may be from its deposit


def _typed_before(claim: InsuranceClaim, amount_cents: int, on, reference: str = ""):
    """A receipt of this amount typed by hand within a few days of the deposit and neither
    corrected nor linked since. Another reference is another check (#619)."""
    typed = claim.money.filter(kind=InsuranceMoney.RECEIVED, gl_entry__isnull=True)
    left = list(typed.filter(amount_cents=amount_cents).order_by("id"))
    # A correction carries any date: it takes off the receipt of its own date, else the
    # last one typed before it.
    for fix in typed.filter(amount_cents=-amount_cents).order_by("id"):
        before = [r for r in left if r.pk < fix.pk]
        same = [r for r in before if r.on == fix.on] or before
        # The portal's own names the receipt it linked (two may share a date).
        same = [r for r in same if fix.reference == _linked_words(r)] or same
        if same:
            left.remove(same[-1])
    said = _reference_words(reference)
    check = _check_number(reference)

    def another(row) -> bool:
        """Another check number, or neither one's own number is in the other: part of a date
        shared is nothing."""
        theirs = _check_number(row.reference)
        says = _reference_words(row.reference)
        if check and theirs:
            return not (check in says or theirs in said)
        return bool(said and says and not (said[0] in says or says[0] in said))

    near = [r for r in left if abs((r.on - on).days) <= TYPED_DAYS and not another(r)]
    return near[0] if near else None


def _linked_words(typed) -> str:
    """What the correction of a typed receipt says once its deposit is linked."""
    return f"Now linked to its deposit: {typed.reference or 'typed receipt'}"[:80]


def _check_number(text: str) -> str:
    """The number after the word check: "Check no. 1042, claim 887766" is 1042."""
    named = r"\b(?:check|cheque|chk|ck)\b[\s.:#]*(?:(?:number|num|no)\b[\s.:#]*)?0*([0-9]+)"
    found = re.search(named, _DATES.sub(" ", text or ""), re.I)
    return found.group(1) if found else ""


def _reference_words(text: str) -> list[str]:
    """What two ways of writing one reference share: "Check #1042, 5/3" and "1042" have a
    number in common. Its numbers without dates, the longest first, else its words as one."""
    plain = _DATES.sub(" ", text or "")
    numbers = [n.lstrip("0") for n in re.findall(r"[0-9]+", plain)]
    words = " ".join((text or "").casefold().split())
    return sorted(filter(None, numbers), key=len, reverse=True) or ([words] if words else [])


def _mark_paid(claim: InsuranceClaim, actor) -> None:
    """The first receipt on an approved claim marks it paid."""
    if claim.state == ClaimState.APPROVED:
        InsuranceClaim.objects.filter(pk=claim.pk).update(
            state=ClaimState.PAID, state_changed_at=timezone.now()
        )
        _event(claim, "paid", actor, from_state=claim.state, to_state=ClaimState.PAID)


def deposit_choices() -> list:
    """Bank deposits not yet in the books, for "Received into the bank"."""
    from ledger import services as ledger_services

    return ledger_services.insurance_deposit_lines()


def record_proceeds(
    claim: InsuranceClaim,
    *,
    line_id: int,
    fund: str,
    reference: str = "",
    actor,
    request=None,
) -> InsuranceMoney:
    """A payment received, linked to its bank deposit: the deposit is coded
    to Insurance claim proceeds (4850) in ``fund``, the fund that pays the
    repair, and the claim's "received" row carries that coding, so the claim
    and the books cannot drift apart. Undoing the coding in the books shows
    on the claim."""
    from ledger import services as ledger_services

    require(actor, "insurance.record")
    with transaction.atomic():
        _locked(claim)
        if claim.state == ClaimState.CLOSED:
            raise ClaimError("Reopen the claim to record money on it.")
        if claim.state in (ClaimState.REPORTED, ClaimState.DENIED):
            raise ClaimError("Record a payment once the claim is under review or approved.")
        try:
            entry = ledger_services.code_insurance_proceeds(
                line_id,
                fund=fund,
                memo=f"Insurance claim C{claim.pk}",
                actor=actor,
                request=request,
            )
        except ledger_services.LedgerError as exc:
            raise ClaimError(str(exc)) from exc
        typed = _typed_before(claim, entry.amount_cents, entry.transaction.posted_on, reference)
        if typed is not None:
            # The same money, typed before its deposit reached the bank: taken off again,
            # so the claim counts it once, with its deposit.
            InsuranceMoney.objects.create(
                claim=claim,
                kind=InsuranceMoney.RECEIVED,
                amount_cents=-typed.amount_cents,
                on=typed.on,
                reference=_linked_words(typed),
                recorded_by=actor,
            )
        row = InsuranceMoney.objects.create(
            claim=claim,
            kind=InsuranceMoney.RECEIVED,
            amount_cents=entry.amount_cents,
            on=entry.transaction.posted_on,
            reference=(reference or "").strip()[:80],
            gl_entry=entry,
            recorded_by=actor,
        )
        _mark_paid(claim, actor)
    record_event(
        "insurance.proceeds_recorded",
        actor=actor,
        request=request,
        target=claim,
        metadata={
            "claim_id": claim.pk,
            "amount_cents": entry.amount_cents,
            "fund": entry.fund,
            "line_id": entry.transaction_id,
            "entry_id": entry.pk,
        },
    )
    claim.refresh_from_db()
    row.replaced = typed  # for the page's words
    return row


# --- My items --------------------------------------------------------------------------------

# A claim deadline as a plain step (b068, WP-BOARD-007): what to do, not the
# insurer's term.
TODO_TITLES = {
    "Proof of loss due": "Send the insurer the proof of loss",
    "Appeal deadline": "Decide whether to appeal the denial",
}


def my_items(user) -> list:
    from django.urls import reverse

    from core.dates import short_date
    from core.my_items import Item

    out = []
    today = timezone.localdate()
    if can(user, "insurance.record"):
        for claim in InsuranceClaim.objects.filter(
            state__in=[ClaimState.REPORTED, ClaimState.UNDER_REVIEW, ClaimState.DENIED]
        ):
            for label, due in deadlines(claim):
                if due <= today + datetime.timedelta(days=14):
                    out.append(
                        Item(
                            "Finance overview",
                            f"{TODO_TITLES.get(label, label)} (claim "
                            f"{claim.claim_number or '#' + str(claim.pk)})",
                            f"{policy_label(claim)} · {label.lower()} {short_date(due)}",
                            reverse("insurance_claim_detail", args=[claim.pk]),
                            "danger" if due < today else "warning",
                            due,
                            nav="insurance_claims",
                            icon="shield",
                        )
                    )
    if can(user, "insurance.decide"):
        for offer in SettlementOffer.objects.filter(
            claim__state__in=[ClaimState.REPORTED, ClaimState.UNDER_REVIEW]
        ).select_related("claim"):
            latest = offer.claim.offers.order_by("-created_at", "-id").first()
            if latest.pk != offer.pk or not may_accept(offer, user):
                continue
            out.append(
                Item(
                    "Second approvals",
                    f"Accept insurance settlement of {format_cents(offer.amount_cents)}",
                    f"Claim {offer.claim.claim_number or '#' + str(offer.claim_id)} · "
                    f"{policy_label(offer.claim)}",
                    reverse("insurance_claim_detail", args=[offer.claim_id]) + "#settlement",
                    "warning",
                    nav="insurance_claims",
                    icon="shield",
                )
            )
    return out
