"""Several expenses on one reimbursement request (D-CLAIM-ITEMS, owner
2026-12-24: "can you put multiple items on a reimbursement request?").

* **Each item is a claim** (``ReimbursementClaim``) with its own amount, date,
  expense line and receipt, so the books, the budget and the receipts work as
  for a single claim. The request holds them together.
* **One approval**: the approver decides every item at once; an item can be
  declined with its reason while the others are approved (``decide``). The
  approvals needed are counted on the request's total as submitted, so
  splitting an expense over items never avoids the second approval.
* **One payout**: a transfer (``pay_by_transfer``) or a check
  (``operations.vendor_checks``) for everything approved. The bank sees one
  amount; each item has its own payment on its expense line, held together by
  a ``RequestPayout``, so a bank line matches them together.
* **One credit** (``ask_credit``, ``credit``): everything approved goes to the
  claimant's homeowner account in one step, a line for each item.

The rules are the claim's own (``operations.reimbursements``,
``operations.claim_credit``): this module takes each step on every item in one
transaction, so a refused item refuses the step.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.urls import reverse

from core.leftover_files import removed_on_failure
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from core.scoping import system_access
from operations import claim_credit
from operations import reimbursements as rb
from operations.models import (
    ClaimCreditUndo,
    ReimbursementClaim,
    ReimbursementRequest,
    RequestPayout,
    RequestPayoutItem,
)
from operations.reimbursements import ReimbursementError

MAX_ITEMS = 10
CHANGED = "The request changed since you opened it. Look at it again."


# --- Reading ---------------------------------------------------------------------------


def items(req) -> list[ReimbursementClaim]:
    with system_access("the items of a reimbursement request the caller may see"):
        return list(
            ReimbursementClaim.objects.filter(request=req)
            .select_related("claimant", "category", "submitted_by")
            .order_by("pk")
        )


def together(claims, states: dict) -> dict:
    """The request's state from its items' (``reimbursements.states``): the
    step it waits for, and what is approved, paid and credited in all."""
    sts = [states[c.pk] for c in claims]
    # Withdrawn after one of two approvers declined an item: withdrawn as a whole.
    order = ("awaiting", "approved", "paid", "withdrawn", "declined")
    status = next(s for s in order if any(st["status"] == s for st in sts))
    waiting = [st for st in sts if st["status"] == status]
    approved = [c for c in claims if states[c.pk]["status"] in ("approved", "paid")]
    return {
        "status": status,
        "have": min(st["have"] for st in waiting),
        "need": waiting[0]["need"],
        "approvers": set().union(*(st["approvers"] for st in waiting)),
        "approved_cents": sum(c.amount_cents for c in approved),
        "paid_cents": sum(st["paid_cents"] for st in sts),
        "credited_cents": sum(st["credited_cents"] for st in sts),
        "owed_cents": sum(
            c.amount_cents - states[c.pk]["paid_cents"]
            for c in claims
            if states[c.pk]["status"] == "approved"
        ),
    }


def state(req) -> dict:
    claims = items(req)
    return together(claims, rb.states(claims))


def budgets(claims, lines: dict, memo: dict | None = None) -> dict:
    """Claim id -> the budget of its expense line, with every other of
    ``claims`` on the same line and year counted in (``reimbursements.budget_of``)."""
    memo = {} if memo is None else memo
    out = {c.pk: rb.budget_of(c, lines[c.pk], memo) for c in claims}
    alike: dict = {}
    for c in claims:
        alike.setdefault((lines[c.pk].pk, out[c.pk]["fiscal_year"]), []).append(c)
    for group in alike.values():
        if len(group) > 1:
            cents = sum(c.amount_cents for c in group)
            out |= {c.pk: rb.budget_of(c, lines[c.pk], memo, cents=cents) for c in group}
    return out


def title(claims) -> str:
    """Such as "3 items: Hardware store, Post office"."""
    shops = list(dict.fromkeys(c.payee for c in claims))
    return f"{len(claims)} items: {', '.join(shops)}"


# --- Submit, withdraw --------------------------------------------------------------------


def submit(rows: list[dict], *, startup: bool = False, actor, request=None):
    """Submit the items (each as ``reimbursements.checked_item``) together.
    ``number``: the item's own on the form, when one before it is empty."""
    from documents.services import DocumentError

    person_id = rb.claimant_of(actor)
    if len(rows) < 2:
        raise ReimbursementError("A request with several items needs at least two.")
    if len(rows) > MAX_ITEMS:
        raise ReimbursementError(f"Put at most {MAX_ITEMS} items on one request.")
    checked = []
    for place, row in enumerate(rows, 1):
        number = row.get("number", place)
        try:
            fields = rb.checked_item(**{k: v for k, v in row.items() if k != "number"})
            checked.append((number, *fields))
        except ReimbursementError as exc:
            raise ReimbursementError(f"Item {number}: {exc}") from exc
    total = sum(fields["amount_cents"] for _number, fields, _files in checked)
    if total > rb.MAX_CENTS:
        raise ReimbursementError(f"A request is at most {format_cents(rb.MAX_CENTS)}.")
    need = rb.approvals_needed(total)
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        req = ReimbursementRequest.objects.create(
            claimant_id=person_id, submitted_by=actor, total_cents=total
        )
        for number, fields, files in checked:
            try:
                claim = rb.create(
                    fields,
                    files,
                    need=need,
                    person_id=person_id,
                    startup=startup,
                    actor=actor,
                    request=request,
                    of=req,
                    written=written,
                )
            except DocumentError as exc:
                raise ReimbursementError(
                    f"Item {number}: the receipt was not accepted: {exc}"
                ) from exc
            rb.submitted(claim, actor, request)
    return req


def withdraw(req, *, actor, request=None) -> None:
    """Every item that still waits."""
    rb.refuse_withdrawal(actor, req)
    with transaction.atomic():
        waiting = _locked(req, "awaiting")
        if not waiting:
            raise ReimbursementError("Only a claim waiting for approval can be withdrawn.")
        for claim in waiting:
            rb.withdraw(claim, actor=actor, request=request, whole=True)
        declined = _item_lines(req, only="declined")
        if declined:  # the first of two approvers declined them: not told of yet
            text = "you withdrew it. A board member had declined:"
            tell(req, "withdrawn", text + "\n\n" + "\n".join(declined))


def _locked(req, status: str) -> list[ReimbursementClaim]:
    """The items in ``status``, held until the transaction ends."""
    claims = items(req)
    lock(ReimbursementClaim, *[c.pk for c in claims])
    states = rb.states(claims)
    return [c for c in claims if states[c.pk]["status"] == status]


# --- Approve, decline ---------------------------------------------------------------------


def _require_decline(actor, claim, request) -> None:
    """Declining is never open as a second approval is (D170, EXP-002). Checked
    before the transaction, so the refusal stays on record, and said on the
    page, which keeps what was filled in."""
    from core.board_matrix import NarrowedError

    try:
        require(
            actor,
            "reimbursement.approve",
            matter=claim,
            since=claim.created_at,
            second=False,
            request=request,
        )
    except NarrowedError as exc:
        raise ReimbursementError(f"You can't decline an item here. {exc}") from exc


def decide(req, choices: dict[int, dict], *, note: str = "", actor, request=None) -> dict:
    """One decision on every waiting item. ``choices``: claim id ->
    ``{"approve": bool, "reason": why it is declined, "line": the expense line
    the page showed}``."""
    first = items(req)[0]
    others = state(req)["approvers"] - {actor.pk}
    require(
        actor,
        "reimbursement.approve",
        matter=first,
        since=first.created_at,
        second=bool(others),
        request=request,
    )
    declines = not all(choice["approve"] for choice in choices.values())
    if declines:
        _require_decline(actor, first, request)
    # Someone else counts only if they could make this very decision: who may decline may
    # approve too, but not the other way around.
    rb._refuse_own(actor, first, "decline" if declines else "approve", request)
    with transaction.atomic():
        waiting = _locked(req, "awaiting")
        if not waiting:
            raise ReimbursementError("Only a claim waiting for approval can be decided.")
        if {c.pk for c in waiting} != set(choices):
            raise ReimbursementError(CHANGED)
        approved = [c for c in waiting if choices[c.pk]["approve"]]
        over = [b["warning"] for b in budgets(approved, rb.lines_of(approved)).values()]
        if any(over) and not note.strip():
            words = " ".join(dict.fromkeys(w for w in over if w))
            raise ReimbursementError(f"{words} Add a note saying why you approve it anyway.")
        for number, claim in enumerate(items(req), 1):
            choice = choices.get(claim.pk)
            if choice is None:
                continue
            try:
                if choice["approve"]:
                    rb.approve(
                        claim,
                        note=note,
                        category_id=choice.get("line"),
                        actor=actor,
                        request=request,
                        whole=True,
                    )
                else:
                    rb.decline(
                        claim,
                        note=choice.get("reason") or "",
                        actor=actor,
                        request=request,
                        whole=True,
                    )
            except ReimbursementError as exc:
                raise ReimbursementError(f"Item {number}: {exc}") from exc
        now = state(req)
        if now["status"] != "awaiting":
            _tell_decided(req, now)
    return now


# --- Paying ------------------------------------------------------------------------------


def record_payout(req, payments, *, actor) -> RequestPayout:
    """In the transaction that records ``payments``."""
    payout = RequestPayout.objects.create(request=req, paid_by=actor)
    for payment in payments:
        RequestPayoutItem.objects.create(payout=payout, payment=payment)
    return payout


def payments_with(payment) -> list:
    """The payments one check or transfer made with ``payment`` (itself alone
    when it paid a single invoice), by id."""
    row = RequestPayoutItem.objects.filter(payment=payment).first()
    if row is None:
        return [payment]
    return [
        r.payment
        for r in RequestPayoutItem.objects.filter(payout_id=row.payout_id)
        .select_related("payment__invoice")
        .order_by("payment_id")
    ]


def pay_by_transfer(req, *, paid_on: datetime.date, reference: str, cents, actor, request=None):
    """One bank transfer for everything approved. ``cents``: what the page said."""
    reference = rb.check_transfer(items(req)[0], paid_on, reference, actor, request)
    with transaction.atomic():
        payments = [
            rb._transfer(claim, paid_on, reference, actor, request)
            for claim in _locked(req, "approved")
        ]
        if not payments:
            raise ReimbursementError("Only an approved, unpaid claim can be paid.")
        total = sum(p.amount_cents for p in payments)
        if str(total) != str(cents):
            raise ReimbursementError(CHANGED)
        payout = record_payout(req, payments, actor=actor)
        tell(req, "paid", f"{format_cents(total)} was paid by bank transfer.")
    return payout


# --- As a credit on the claimant's homeowner account ------------------------------------------


def _owed(claims) -> int:
    states = rb.states(claims)
    return sum(c.amount_cents - states[c.pk]["paid_cents"] for c in claims)


def ask_credit(req, *, account_id, agreed: str, actor, request=None) -> None:
    with transaction.atomic():
        claims = _locked(req, "approved")
        if not claims:
            raise ReimbursementError("Only an approved claim that is not paid yet can be credited.")
        total = _owed(claims)
        for claim in claims:
            claim_credit.ask(
                claim,
                account_id=account_id,
                agreed=agreed,
                actor=actor,
                request=request,
                whole_cents=total,
            )


def ask_payout(req, *, actor, request=None) -> None:
    with transaction.atomic():
        claims = [c for c in _locked(req, "approved") if claim_credit.asked(c)]
        if not claims:
            raise ReimbursementError("There is no credit waiting on this claim.")
        for claim in claims:
            claim_credit.ask_payout(claim, actor=actor, request=request, whole=True)


def credit(req, *, choice_id, cents, actor, request=None) -> None:
    """``choice_id`` (the first item's) and ``cents`` (in all) as the page showed."""
    first, shown = next(((c, a) for c in items(req) if (a := claim_credit.asked(c))), (None, None))
    if shown is None:
        require(actor, "reimbursement.pay")
        raise ReimbursementError(claim_credit.CHANGED)
    claim_credit.require_may(actor, first, shown.account, "credit", request, shown.created_at)
    with transaction.atomic():
        claims = _locked(req, "approved")
        asked = {c.pk: claim_credit.asked(c) for c in claims}
        if not claims or None in asked.values() or str(asked[claims[0].pk].pk) != str(choice_id):
            raise ReimbursementError(claim_credit.CHANGED)
        total = _owed(claims)
        if str(total) != str(cents):
            raise ReimbursementError(CHANGED)
        for claim in claims:
            claim_credit.credit(
                claim,
                choice_id=asked[claim.pk].pk,
                cents=_owed([claim]),
                actor=actor,
                request=request,
                whole=True,
            )
        tell(
            req,
            "credited",
            f"{format_cents(total)} is now a credit on your homeowner account, as you asked. You "
            "see it on My account.",
        )


def standing_credits(req) -> list:
    """The items' credits that were not undone."""
    return [row for claim in items(req) if (row := claim_credit.standing(claim)) is not None]


def undo_credit(req, *, credit_id, reason: str, actor, request=None) -> None:
    claims = items(req)
    now = standing_credits(req)
    account = now[0].choice.account if now else None
    since = claim_credit.undo_since(now[0], actor) if now else None
    claim_credit.require_may(
        actor, claims[0], account, "undo_credit", request, since, now[0] if now else None
    )
    with transaction.atomic():
        lock(ReimbursementClaim, *[c.pk for c in claims])
        rows = standing_credits(req)
        if not rows or str(rows[0].pk) != str(credit_id):
            raise ReimbursementError("This credit is already undone. Open the request again.")
        for row in rows:
            claim_credit.undo(
                next(c for c in claims if c.pk == row.choice.claim_id),
                credit_id=row.pk,
                reason=reason,
                actor=actor,
                request=request,
                whole=True,
            )
        total = sum(row.amount_cents for row in rows)
        tell(
            req,
            "credit_undone",
            f"The credit of {format_cents(total)} was taken back from your homeowner account. It "
            f"is owed to you again. The reason: {rb._clean(reason, 150)}",
        )


def undone_credits(claims) -> list[dict]:
    """The credits taken back, each step once with its total, oldest first."""
    steps: list[dict] = []
    seen: set = set()
    for row in (
        ClaimCreditUndo.objects.filter(credit__choice__claim__in=claims)
        .select_related("undone_by", "credit__choice")
        .order_by("pk")
    ):
        claim_id = row.credit.choice.claim_id
        if not steps or claim_id in seen:  # an item comes back: a later step
            seen = set()
            steps.append(
                {
                    "credit": {"amount_cents": 0},
                    "undone_by": row.undone_by,
                    "reason": row.reason,
                    "created_at": row.created_at,
                }
            )
        seen.add(claim_id)
        steps[-1]["credit"]["amount_cents"] += row.credit.amount_cents
    return steps


def credit_page(req, claims, states: dict, st: dict, user) -> dict:
    """What the request's page shows about the credit, as ``claim_credit.page``."""
    from operations import vendor_checks

    out: dict = {"option": claim_credit.option_words(), "undone": undone_credits(claims)}
    rows = standing_credits(req) if st["credited_cents"] else []
    if rows:
        out["credited"] = {
            "pk": rows[0].pk,
            "amount_cents": sum(r.amount_cents for r in rows),
            "choice": rows[0].choice,
            "credited_by": rows[0].credited_by,
            "created_at": rows[0].created_at,
        }
        out.update(claim_credit.undo_page(user, claims[0], rows[0]))
    approved = [c for c in claims if states[c.pk]["status"] == "approved"]
    if st["status"] != "approved" or not approved:
        return out
    first = approved[0]
    choice = claim_credit.asked(first, states[first.pk])
    mine = claim_credit._is_claimant(user, first)
    if choice is not None:
        why = claim_credit.refusal(user, first, choice.account, choice.created_at)
        pays = can(user, "reimbursement.pay")
        out.update(
            asked=choice, may_change=mine, may_credit=pays and not why, why_not=why if pays else ""
        )
    elif mine:
        found = claim_credit.homes(first)
        printed = any(vendor_checks.printed_unrecorded(states[c.pk]["invoice"]) for c in approved)
        if found and printed:
            out["printed"] = claim_credit.PRINTED
        else:
            out["homes"] = [
                {"home": h, "words": claim_credit.agreement(h, st["owed_cents"])} for h in found
            ]
    return out


# --- Telling the claimant --------------------------------------------------------------------


def tell(req, what: str, text: str) -> None:
    """One email for the request, not one an item."""
    rb.mail_claimant(
        req.claimant_id,
        what,
        f"Your reimbursement request of {format_cents(req.total_cents)}: {text}",
        reverse("reimbursement_request", args=[req.pk]),
    )


def _item_lines(req, only: str = "") -> list[str]:
    """A line for each item (in the state ``only``): approved, or why not."""
    claims = items(req)
    states = rb.states(claims)
    lines = []
    for claim in claims:
        st = states[claim.pk]
        if only and st["status"] != only:
            continue
        words = f"- {claim.payee}, {format_cents(claim.amount_cents)}: "
        if st["status"] == "declined":
            reason = next(d.note for d in st["decisions"] if d.decision == "decline")
            words += f"declined. The reason: {reason}"
        else:
            words += "approved." + rb.line_words(claim)
        lines.append(words)
    return lines


def _tell_decided(req, now: dict) -> None:
    if now["status"] == "approved":
        text = f"{format_cents(now['approved_cents'])} was approved; it will be paid next."
        if claim_credit.homes(items(req)[0]):
            text += (
                " If you would rather have it as a credit, open the request and choose "
                f'"{claim_credit.option_words()}".'
            )
        what = "approved"
    else:
        text, what = "it was declined.", "declined"
    tell(req, what, text + "\n\n" + "\n".join(_item_lines(req)))
