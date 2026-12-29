"""An expense claim paid back as a credit on the claimant's homeowner account
(D-CLAIM-CREDIT, owner 2026-12-24).

* **The claimant asks**: once their claim is approved, someone who owns a home
  in the community may ask for it to be credited to that home's account to
  offset its future charges, instead of being paid out. The credit belongs to
  the account, so to every owner on it: they agree to those words first
  (``agreement``), which are kept. Until it is credited they may ask to be
  paid back instead.
* **Another board member credits it** (``credit``): never the claimant, never
  an owner of that home, never the manager. The payment on the claim's invoice
  (method ``credit``) and the credit on the account are one step.
* **Books**: 2150 Due to board and committee members (or the expense itself,
  while the books do not carry the claim) against owner receivables, from the
  account's entry (``ledger.accounting.journal_lines``). No cash: the payment
  is left out of the bank's figures, deposits and matching
  (``InvoicePayment.cash``), and the Treasurer's register names it so.
* **Undoing it** (``undo``) reverses both sides together, and the claim is owed
  to the member again. The account's entry is never reversed on its own.
* **A sale or a refund**: the credit is money on the ownership account like any
  other, so it stays with that account's owners.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction

from audit.services import record_event
from community.terms import term_text
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require, roles_for
from core.scoping import system_access
from operations.models import (
    ClaimCredit,
    ClaimCreditChoice,
    ClaimCreditUndo,
    CreditWish,
    Invoice,
    InvoicePayment,
    PaymentMethod,
    ReimbursementClaim,
)
from operations.reimbursements import (
    ReimbursementError,
    _clean,
    own_claim,
    payment_refusal,
    refuse_item,
    refuse_payment,
    state,
    tell_claimant,
)

PERMISSION = "ledger.credit_owner"  # the board, as for any credit on an account
OPTION = "Credit my homeowner account to offset future {terms}"
NOT_OWNER = "Only a claim of someone who owns a home here can be credited to a homeowner account."
PRINTED = (
    "A check was printed for this claim, so it can't be credited now. If the check was destroyed, "
    "a board member records it on Checks and voids it there; then the credit can be asked for."
)
NOT_CREDITING = "A board member credits a homeowner account."
TERMS_CHANGED = "What you agree to changed since you opened the page. Read it again."
SHARED = "The credit belongs to the home's account, so to every owner on it, not to me alone."
CHANGED = "The claimant has not asked for this credit, or changed their mind. Open the claim again."


@dataclass(frozen=True)
class Home:
    account_id: int
    lot: object
    others: int  # other owners on the account

    @property
    def label(self) -> str:
        return self.lot.label


def option_words() -> str:
    """The choice as the claimant reads it, with the community's own word."""
    return term_text(OPTION)


def agreement(home: Home, cents: int) -> str:
    """What the claimant agrees to before a credit."""
    shared = (
        SHARED if home.others else "The credit belongs to the home's account, not to me personally."
    )
    return term_text(
        f"Credit {format_cents(cents)} to the homeowner account of {home.label} instead of "
        "paying me. It pays anything owed on the account now, then future {terms}. "
        f"{shared} If the home is sold or the credit is refunded, it goes to the owners on "
        "that account."
    )


def homes(claim) -> list[Home]:
    """The homes the claimant is on the deed of today, by today's account."""
    from community.models import Ownership
    from ledger import accounts

    with system_access("claim credit: the claimant's homes"):
        rows = list(
            Ownership.objects.active()
            .filter(person_id=claim.claimant_id, account_id__isnull=False)
            .select_related("lot")
            .order_by("lot__number", "pk")
        )
        out = []
        for row in rows:
            if accounts.current_account_id(row.lot_id) != row.account_id:
                continue
            others = (
                Ownership.objects.active()
                .filter(account_id=row.account_id)
                .exclude(person_id=claim.claimant_id)
                .values("person_id")
                .distinct()
                .count()
            )
            out.append(Home(row.account_id, row.lot, others))
    return out


# --- What the claimant asked for -----------------------------------------------------------


def _is_claimant(actor, claim) -> bool:
    return actor is not SYSTEM and roles_for(actor).person_id == claim.claimant_id


def _pending(claim=None) -> dict[int, ClaimCreditChoice]:
    """Claim id -> the credit its claimant asked for and still waits for:
    of one claim, or of all of them."""
    newest: dict[int, ClaimCreditChoice] = {}
    of = {} if claim is None else {"claim": claim}
    with system_access("claim credit: what the claimants asked for"):
        for row in (
            ClaimCreditChoice.objects.filter(**of)
            .select_related("account__lot", "credit")
            .order_by("pk")
        ):
            newest[row.claim_id] = row
    return {
        claim_id: row
        for claim_id, row in newest.items()
        if row.wish == CreditWish.CREDIT and not hasattr(row, "credit")
    }


def _stands(row, found: list[Home]) -> bool:
    """Whether what the claimant asked for still holds: they own that home, and
    nobody joined the account since they agreed to it as its only owner."""
    home = next((h for h in found if h.account_id == row.account_id), None)
    return home is not None and (not home.others or row.shared)


def asked(claim, st: dict | None = None) -> ClaimCreditChoice | None:
    """The credit the claimant waits for, while the claim is still to be paid
    and it still holds (``_stands``). After a sale, the claim is paid out."""
    if (st or state(claim))["status"] != "approved":
        return None
    row = _pending(claim).get(claim.pk)
    return row if row is not None and _stands(row, homes(claim)) else None


def waiting(claims) -> dict[int, ClaimCreditChoice]:
    """``asked`` for many approved claims (claim id -> what was asked)."""
    from core import request_cache

    if not claims:
        return {}
    by_id = {c.pk: c for c in claims}
    # Read once per page: My items and its counts ask several times.
    pending = request_cache.remember("claim_credit.pending", _pending)
    return {
        pk: row for pk, row in pending.items() if pk in by_id and _stands(row, homes(by_id[pk]))
    }


def waiting_accounts() -> dict[int, int]:
    """{account: cents} of the credits asked for on approved claims that are still to reach it.
    The home is not asked meanwhile for money they would pay in full (D-COLLECT-AUTO): a
    small credit never holds a larger debt (#830)."""
    out: dict[int, int] = {}
    for row in _pending().values():
        if asked(row.claim) is not None:
            left = row.claim.amount_cents - state(row.claim)["paid_cents"]
            out[row.account_id] = out.get(row.account_id, 0) + left
    return out


def blocks_payout(claim) -> str:
    """Why the claim is not paid out now ("" when it may be)."""
    if asked(claim) is None:
        return ""
    return (
        "The claimant asked for this claim as a credit on their homeowner account: credit it "
        "from the claim's page. They can also ask there to be paid back instead."
    )


def refuse_printed(invoice, words: str = PRINTED) -> None:
    """No credit, and no bank transfer, while a paper check may be on its way:
    it would pay the claim twice. Holds the lock printing and recording a check take."""
    from operations import vendor_checks

    lock(Invoice, invoice.pk)
    if vendor_checks.printed_unrecorded(invoice):
        raise ReimbursementError(words)


def ask(
    claim, *, account_id, agreed: str, actor, request=None, whole_cents: int | None = None
) -> ClaimCreditChoice:
    """The claimant asks for the credit. ``agreed``: the words of ``agreement``
    they checked on the page (empty when they did not). ``whole_cents``: the
    whole request's amount, when the claim is one item of several."""
    from community.services import _refuse_read_only

    # No permission but being the claimant: their seat may have ended since.
    refuse_item(claim, whole_cents is not None)
    _refuse_read_only(actor)
    if not _is_claimant(actor, claim):
        raise ReimbursementError("Only the person who made the claim chooses how it is paid back.")
    with transaction.atomic():
        lock(ReimbursementClaim, claim.pk)
        st = state(claim)
        if st["status"] != "approved":
            raise ReimbursementError("Only an approved claim that is not paid yet can be credited.")
        home = next((h for h in homes(claim) if str(h.account_id) == str(account_id)), None)
        if home is None:
            raise ReimbursementError(NOT_OWNER)
        if not agreed:
            raise ReimbursementError("Check the box to agree to how the credit works.")
        if asked(claim, st) is not None:
            raise ReimbursementError("You have already asked for this credit.")
        left = claim.amount_cents - st["paid_cents"]
        words = agreement(home, left if whole_cents is None else whole_cents)
        if agreed != words:
            raise ReimbursementError(TERMS_CHANGED)
        refuse_printed(st["invoice"])
        if state(claim)["status"] != "approved":  # a check recorded while that waited its turn
            raise ReimbursementError("Only an approved claim that is not paid yet can be credited.")
        row = ClaimCreditChoice.objects.create(
            claim=claim,
            wish=CreditWish.CREDIT,
            account_id=home.account_id,
            agreed_words=words,
            shared=home.others > 0,
            by=actor,
        )
        record_event(
            "reimbursement.credit_asked",
            actor=actor,
            request=request,
            target=claim,
            metadata={"claim_id": claim.pk, "lot_id": home.lot.pk, "account_id": home.account_id},
        )
    return row


def ask_payout(claim, *, actor, request=None, whole: bool = False) -> ClaimCreditChoice:
    """The claimant changes their mind before the credit is made."""
    refuse_item(claim, whole)
    if not _is_claimant(actor, claim):
        raise ReimbursementError("Only the person who made the claim chooses how it is paid back.")
    with transaction.atomic():
        lock(ReimbursementClaim, claim.pk)
        if asked(claim) is None:
            raise ReimbursementError("There is no credit waiting on this claim.")
        row = ClaimCreditChoice.objects.create(claim=claim, wish=CreditWish.PAYOUT, by=actor)
        record_event(
            "reimbursement.payout_asked",
            actor=actor,
            request=request,
            target=claim,
            metadata={"claim_id": claim.pk},
        )
    return row


# --- Crediting it --------------------------------------------------------------------------


def _matter(actor, claim, account, since=None):
    """What a narrowed Board permission is judged on (D170): the home, when the
    chosen office shares it, else the claim itself."""
    lot = account.lot if account is not None else None
    if lot is not None and can(actor, PERMISSION, matter=lot, since=since):
        return lot
    return claim


def _may_credit(claim, account, since=None, row=None):
    """Whether a login could credit the claim or, with ``row``, undo that credit:
    judged as the step itself is."""
    from core import conflicts

    def may(user) -> bool:
        start = undo_since(row, user) if row is not None else since
        matter = _matter(user, claim, account, start)
        return (
            can(user, "reimbursement.pay")
            and can(user, PERMISSION, matter=matter, since=start)
            and not (
                account is not None
                and (conflicts.is_own(user, account.lot) or conflicts.is_own(user, account))
            )
        )

    return may


def refusal(actor, claim, account, since=None, row=None) -> str:
    """Why ``actor`` may not credit this claim, or undo it ("" when they may).
    ``since``: when the claimant asked for the credit; ``row``: the credit to undo."""
    from core import conflicts

    own = payment_refusal(actor, claim, _may_credit(claim, account, since, row))
    if own:
        return own
    matter = _matter(actor, claim, account, since)
    if not can(actor, PERMISSION, matter=matter, since=since):
        return NOT_CREDITING
    if conflicts.is_own(actor, account.lot) or conflicts.is_own(actor, account):
        return "This credit goes to your own home's account: another board member handles it."
    return ""


def _refuse(actor, claim, account, action: str, request, since=None, row=None) -> None:
    """Before the step's transaction, so the refusal stays on record."""
    from core import conflicts

    refuse_payment(actor, claim, action, request, _may_credit(claim, account, since, row))
    why = refusal(actor, claim, account, since, row) if account is not None else ""
    if why:
        if conflicts.is_own(actor, account.lot) or conflicts.is_own(actor, account):
            conflicts.audit_refusal(
                actor, claim, area="reimbursement", action=action, request=request
            )
        raise ReimbursementError(why)


def require_may(actor, claim, account, action: str, request, since=None, row=None) -> None:
    """Every check of who may credit ``claim``, or undo it. Called before any
    transaction starts, a whole request's too, so a refusal stays on record."""
    require(actor, "reimbursement.pay")
    matter = _matter(actor, claim, account, since)
    require(actor, PERMISSION, matter=matter, since=since, request=request)
    _refuse(actor, claim, account, action, request, since, row)


def credit(claim, *, choice_id, cents, actor, request=None, whole: bool = False) -> ClaimCredit:
    """Put the claim on the account the claimant chose. ``choice_id`` and
    ``cents`` are what the page showed: anything else now is refused."""
    refuse_item(claim, whole)
    from ledger import services as ledger_services
    from operations import services as ops

    shown = asked(claim)
    account = shown.account if shown else None
    since = shown.created_at if shown else None
    require_may(actor, claim, account, "credit", request, since)
    try:
        with transaction.atomic():
            lock(ReimbursementClaim, claim.pk)
            st = state(claim)
            choice = asked(claim, st)
            if choice is None or choice != shown or str(choice.pk) != str(choice_id):
                raise ReimbursementError(CHANGED)
            left = claim.amount_cents - st["paid_cents"]
            if str(left) != str(cents):
                raise ReimbursementError("What is left to pay changed. Open the claim again.")
            refuse_printed(st["invoice"])
            entry = ledger_services.post_credit(
                lot=choice.account.lot,
                account_id=choice.account_id,
                amount_cents=left,
                description=f"Expense claim #{claim.pk} credited to this account",
                since=since,
                actor=actor,
                request=request,
            )
            payment = ops.record_payment(
                st["invoice"],
                paid_on=entry.posted_on,
                method=PaymentMethod.CREDIT,
                amount_cents=left,
                note=f"Reimbursement claim #{claim.pk} credited to a homeowner account",
                actor=actor,
                request=request,
                from_claim=True,
            )
            row = ClaimCredit.objects.create(
                choice=choice,
                payment=payment,
                entry=entry,
                amount_cents=left,
                credited_by=actor,
            )
            record_event(
                "reimbursement.credited",
                actor=actor,
                request=request,
                target=claim,
                metadata={
                    "claim_id": claim.pk,
                    "payment_id": payment.pk,
                    "entry_id": entry.pk,
                    "lot_id": entry.lot_id,
                    "amount_cents": left,
                },
            )
            tell_claimant(claim, "credited", paid_cents=left)
    except (ops.OperationsError, ledger_services.LedgerError) as exc:
        raise ReimbursementError(str(exc)) from exc
    return row


def standing(claim) -> ClaimCredit | None:
    """The claim's credit that was not undone."""
    return (
        ClaimCredit.objects.filter(choice__claim=claim, undone__isnull=True)
        .select_related("entry__lot", "payment", "credited_by", "choice__account__lot")
        .first()
    )


def undo_since(row: ClaimCredit, actor):
    """A credit made because the chosen office let it wait (D170): whoever made
    it may undo it too. Any other credit follows the chosen office."""
    from core import board_matrix

    asked_at = row.choice.created_at
    mine = row.credited_by_id == actor.pk
    return asked_at if mine and board_matrix._waited(asked_at, row.created_at) else None


def undo_page(user, claim, row: ClaimCredit) -> dict:
    """What the page says about undoing the credit that stands."""
    if not can(user, "reimbursement.pay"):
        return {"may_undo": False}
    why = refusal(user, claim, row.choice.account, undo_since(row, user), row)
    if why == NOT_CREDITING:
        why = "A board member who may credit homeowner accounts undoes this credit."
    # The page already says that their own claim is not theirs to handle.
    return {"may_undo": not why, "why_no_undo": "" if own_claim(user, claim) else why}


def undo(
    claim, *, credit_id, reason: str, actor, request=None, whole: bool = False
) -> ClaimCreditUndo:
    """Take the credit back: both sides reversed together, dated today."""
    refuse_item(claim, whole)
    from ledger import services as ledger_services
    from operations.services import INVOICE

    now = standing(claim)
    account = now.choice.account if now else None
    since = undo_since(now, actor) if now else None
    require_may(actor, claim, account, "undo_credit", request, since, now)
    reason = _clean(reason, 150)
    if not reason:
        raise ReimbursementError("Give the reason for undoing the credit.")
    try:
        with transaction.atomic():
            lock(ReimbursementClaim, claim.pk)
            row = standing(claim)
            if row is None or str(row.pk) != str(credit_id):
                raise ReimbursementError("This credit is already undone. Open the claim again.")
            # The entry as it stands now: the board may have moved it by hand.
            entry = ledger_services.live_copy(row.entry)
            if entry is None:
                raise ReimbursementError("The credit is no longer on the account.")
            back = ledger_services.reverse_entry(
                entry, reason=reason, actor=actor, request=request, claim_credit=True
            )
            invoice = Invoice.objects.select_for_update().get(pk=row.payment.invoice_id)
            payment = InvoicePayment.objects.create(
                invoice=invoice,
                paid_on=back.posted_on,
                method=PaymentMethod.CREDIT,
                amount_cents=-row.amount_cents,
                note=f"Credit undone: {reason}"[:200],
                recorded_by=actor,
            )
            undone = ClaimCreditUndo.objects.create(
                credit=row, payment=payment, entry=back, reason=reason, undone_by=actor
            )
            if invoice.state == "paid":
                INVOICE.apply(invoice, "payment_voided", actor=SYSTEM, note="Credit undone")
            record_event(
                "reimbursement.credit_undone",
                actor=actor,
                request=request,
                target=claim,
                metadata={
                    "claim_id": claim.pk,
                    "payment_id": payment.pk,
                    "entry_id": back.pk,
                    "lot_id": back.lot_id,
                    "amount_cents": row.amount_cents,
                },
            )
            tell_claimant(claim, "credit_undone", reason, paid_cents=row.amount_cents)
    except ledger_services.LedgerError as exc:
        raise ReimbursementError(str(exc)) from exc
    return undone


# --- For the ledger ------------------------------------------------------------------------


def _with_copies(out: dict) -> dict:
    """``out`` (account entry -> anything) with the copies of a moved entry."""
    from ledger.models import LedgerEntry

    frontier = list(out)
    with system_access("claim credits: moved copies"):
        while frontier:
            copies = LedgerEntry.objects.filter(moved_from_id__in=frontier)
            frontier = []
            for pk, source in copies.values_list("pk", "moved_from_id"):
                if pk not in out:
                    out[pk] = out[source]
                    frontier.append(pk)
    return out


def journal_roles(entries) -> dict[int, Invoice]:
    """Account entry -> the claim's invoice it pays, copies of a moved entry
    included (reversals follow their entry: the caller reads ``reverses_id``).
    Read once per page, and only when ``entries`` has a credit at all."""
    from core import request_cache

    if not any("credit" in (e.kind, e.reverses.kind if e.reverses else "") for e in entries):
        return {}
    return request_cache.remember("claim_credit.journal_roles", _journal_roles)


def _journal_roles() -> dict[int, Invoice]:
    return _with_copies(
        {
            row.entry_id: row.payment.invoice
            for row in ClaimCredit.objects.select_related("payment__invoice__category")
        }
    )


def entry_ids() -> set[int]:
    """Every account entry that pays an expense claim, moved copies included."""
    return set(_with_copies(dict.fromkeys(ClaimCredit.objects.values_list("entry_id", flat=True))))


def claims_on(lot) -> dict[int, int]:
    """Account entry of this home (or its id) -> the claim it pays. The home's
    ledger page points there instead of offering to reverse it, and a sale
    recorded late leaves these on the claimant's account
    (``ledger.accounts.moves_after_change``)."""
    return _with_copies(
        dict(ClaimCredit.objects.filter(entry__lot=lot).values_list("entry_id", "choice__claim_id"))
    )


def refuse_reversal(entry, error=ReimbursementError) -> None:
    """The account's side is never reversed alone: the claim would stay paid."""
    if entry.kind != "credit":
        return
    from core import features
    from ledger.services import first_of

    if ClaimCredit.objects.filter(entry_id=first_of(entry).pk).exists():
        on = features.enabled("reimbursements")
        off = "" if on else " Switch on Expense reimbursements first."
        raise error(
            "This credit pays an expense claim: undo it from the claim's page, which takes back "
            f"both sides together.{off}"
        )


# --- For the claim's page ------------------------------------------------------------------


def page(claim, st: dict, user) -> dict:
    """What the claim's page shows about the credit."""
    from operations import vendor_checks

    out: dict = {"option": option_words()}
    row = standing(claim)
    if row is not None:
        out["credited"] = row
        out.update(undo_page(user, claim, row))
    out["undone"] = list(
        ClaimCreditUndo.objects.filter(credit__choice__claim=claim).select_related(
            "undone_by", "credit"
        )
    )
    choice = asked(claim, st)
    left = claim.amount_cents - st["paid_cents"]
    if choice is not None:
        why = refusal(user, claim, choice.account, choice.created_at)
        out.update(
            asked=choice,
            may_change=_is_claimant(user, claim),
            may_credit=can(user, "reimbursement.pay") and not why,
            why_not=why if can(user, "reimbursement.pay") else "",
        )
    elif st["status"] == "approved" and _is_claimant(user, claim):
        found = homes(claim)
        if found and vendor_checks.printed_unrecorded(st["invoice"]):
            out["printed"] = PRINTED
        else:
            out["homes"] = [{"home": h, "words": agreement(h, left)} for h in found]
    return out
