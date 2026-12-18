"""A check the bank returned unpaid, as one action on the payment (0.55.0).

"Check returned by the bank" on a home's account:

1. reverses the payment with the existing reversal (``services.reverse_entry``:
   a payment's reversal reopens the charges it paid; payments keep their
   reversal rules, D146 is about owner charges);
2. charges the returned-check fee of the rule
   ``collections.returned_check_fee_cents`` as an other charge whose
   description carries the rule's citation, through ``services.post_charge``
   (the existing other-charge rules: the board or the manager, never on one's
   own home). No rule value, no fee: the portal never invents a charge;
3. emails the owners on the account's deed and its household members what
   happened, the amount now due and how to pay;
4. offers the bank's returned-item line for matching (the bank feed's
   existing ``matching.confirm``, a person confirms).

One append-only ``ReturnedCheck`` row ties the payment, the reversal and the
fee together. Audit ids only.
"""

from __future__ import annotations

from types import SimpleNamespace

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse

from audit.services import record_event
from community.rules import rule_with_citation
from core.locks import lock
from core.money import format_cents
from core.policy import require
from core.site_name import short_name
from ledger.models import EntryKind, LedgerEntry
from ledger.models_collect import ReturnedCheck

FEE_RULE = "collections.returned_check_fee_cents"
REASON = "Check returned by the bank"
# Ways of paying the bank can return (cash cannot bounce; online payments are
# returned through Stripe, payments/sync.py).
RETURNABLE = frozenset({"check", "ach", "money_order", "other"})


class ReturnedCheckError(ValueError):
    """A refusal the page shows."""


def fee_entry_ids(end=None) -> set[int]:
    """The ledger entries that are returned-check fees (posted on or before
    ``end``): the journal books them to their own income account (D-FEES,
    Accounting setup ``returned_check_fee``), not to other owner charges."""
    from ledger.services import with_moved_copies

    rows = ReturnedCheck.objects.unscoped("returned check fees").exclude(fee=None)
    return _posted_by(with_moved_copies(rows.values_list("fee_id", flat=True)), end)


def check_fee_entry_ids(end=None) -> set[int]:
    """The ledger entries that are check convenience fees (D-FEES), for the
    journal's own account ``check_fee``."""
    from ledger.models_collect import CheckFee
    from ledger.services import with_moved_copies

    rows = CheckFee.objects.unscoped("check fees")
    return _posted_by(with_moved_copies(rows.values_list("fee_id", flat=True)), end)


def _posted_by(ids: set[int], end=None) -> set[int]:
    """Of the fee entries ``ids`` (moved copies included), those posted on or
    before ``end``."""
    from ledger.services import entry_ids_posted_by

    return set(ids) if end is None or not ids else entry_ids_posted_by(ids, end)


def method_of(entry) -> str:
    """The method recorded on a payment ("Payment (check)" -> "check")."""
    text = entry.description or ""
    if text.startswith("Payment (") and text.endswith(")"):
        return text[len("Payment (") : -1].strip().lower()
    return ""


def returnable(entry) -> bool:
    """A payment the bank can still return: a paper or bank payment, not
    reversed, not already recorded as returned."""
    return (
        entry.kind == EntryKind.PAYMENT
        and method_of(entry) in RETURNABLE
        and getattr(entry, "reversed_by", None) is None
        and not ReturnedCheck.objects.unscoped("returned check").filter(payment=entry).exists()
    )


def fee() -> tuple[int | None, str]:
    """(fee in cents or None, citation) from the board's rule."""
    value, citation = rule_with_citation(FEE_RULE)
    return (int(value) if value else None), (citation or "")


def fee_description(citation: str) -> str:
    return f"Returned check fee ({citation})" if citation else "Returned check fee"


def record(payment: LedgerEntry, *, actor, request=None) -> ReturnedCheck:
    """Reverse the payment, charge the rule's fee and email the owners."""
    from ledger import services

    require(actor, "ledger.manage")
    # Own matters (D65, D87): never on one's own home or own account.
    try:
        services._refuse_own(actor, payment, "returned_check", request)
        services._refuse_own_account(actor, payment.account_id, "returned_check", request)
    except services.LedgerError as exc:
        raise ReturnedCheckError(str(exc)) from exc
    if payment.kind != EntryKind.PAYMENT or method_of(payment) not in RETURNABLE:
        raise ReturnedCheckError("Only a check or bank payment recorded by hand can be returned.")
    amount, citation = fee()
    if amount and not citation:
        raise ReturnedCheckError(
            "The returned-check fee has no citation. Record where the Declaration or the "
            "collection policy allows it (Community settings, Collection policy) first."
        )
    to = recipients(payment)
    try:
        with transaction.atomic():
            lock(LedgerEntry, payment.pk)
            if ReturnedCheck.objects.unscoped("returned check").filter(payment=payment).exists():
                raise ReturnedCheckError("This check is already recorded as returned.")
            if LedgerEntry.objects.unscoped("returned check").filter(reverses=payment).exists():
                raise ReturnedCheckError("This payment is already reversed.")
            reversal = services.reverse_entry(payment, reason=REASON, actor=actor, request=request)
            take_back_check_fee(payment, request=request)
            charge = None
            if amount:
                charge = services.post_charge(
                    lot=payment.lot,
                    kind=EntryKind.OTHER_CHARGE,
                    amount_cents=amount,
                    description=fee_description(citation),
                    account_id=payment.account_id,
                    by_rule=FEE_RULE,  # the rule's fee, not a free-form charge (D146)
                    actor=actor,
                    request=request,
                )
            returned = ReturnedCheck.objects.create(
                payment=payment,
                reversal=reversal,
                fee=charge,
                fee_citation=citation[:200] if charge else "",
                emailed=len(to),
                recorded_by=actor,
            )
    except services.LedgerError as exc:
        raise ReturnedCheckError(str(exc)) from exc
    except IntegrityError as exc:
        raise ReturnedCheckError("This check is already recorded as returned.") from exc
    sent = _email_owners(returned, to)
    record_event(
        "ledger.check_returned",
        actor=actor,
        request=request,
        target=returned,
        metadata={
            "lot_id": payment.lot_id,
            "payment_id": payment.pk,
            "reversal_id": reversal.pk,
            "fee_id": charge.pk if charge else None,
            "emailed": sent,
        },
    )
    return returned


# --- The owners' email -------------------------------------------------------------------------


def recipients(payment: LedgerEntry) -> list[str]:
    """The owners on the payment's account and its household members, as a
    charge-back's notice goes (ledger.chargebacks.recipients)."""
    from ledger import accounts, chargebacks

    account_id = payment.account_id or accounts.account_on(payment.lot_id, payment.posted_on)
    return chargebacks.recipients(SimpleNamespace(lot_id=payment.lot_id, account_id=account_id))


def notice_text(returned: ReturnedCheck) -> tuple[str, str]:
    from ledger.accounts import CURRENT
    from ledger.services import balance

    payment = returned.payment
    lot = payment.lot
    # The balance of the account the payment was on (BUG-001, 0.55.0 full
    # check): a former owner's returned check never shows today's owners'
    # balance.
    owed = max(balance(lot.pk, account=payment.account_id or CURRENT), 0)
    base = settings.PORTAL_BASE_URL
    lines = [
        "Hello,",
        "",
        f"The bank returned unpaid the payment of {format_cents(-payment.amount_cents)} "
        f"recorded on {payment.posted_on:%B %-d, %Y} for {lot.label}"
        + (f" (check {payment.reference})." if payment.reference else "."),
        "",
        "The payment has been taken off your account, so the charges it paid are open again.",
    ]
    if returned.fee_id:
        lines.append(
            f"A returned-check fee of {format_cents(returned.fee.amount_cents)} was added, "
            f"under {returned.fee_citation}."
        )
    from payments.services import checks_accepted

    how = (
        "How to pay: see your account and pay online, or send a new check as your statement "
        "says. Please do not deposit the same check again unless your bank tells you to."
        if checks_accepted()
        else "How to pay: see your account and pay online. Please do not deposit the same "
        "check again unless your bank tells you to."
    )
    lines += [
        "",
        f"Amount now due: {format_cents(owed)}",
        "",
        how,
        f"Your account: {base}{reverse('my_account')}",
        "",
        "If you think this is a mistake, tell the board: open a request (Billing question).",
        f"Requests: {base}{reverse('requests')}?mine=1&about=billing",
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return f"[{short_name()}] A payment on your account was returned by the bank", "\n".join(lines)


def _email_owners(returned: ReturnedCheck, to: list[str]) -> int:
    from comms import notify

    if not to:
        return 0
    subject, body = notice_text(returned)
    notify.send_now(to, subject=subject, body=body)
    return len(to)


# --- The bank's returned-item line -------------------------------------------------------------


def bank_lines(returned: ReturnedCheck) -> list:
    """Unmatched bank lines that fit this returned item (the bank feed's own
    rules: the exact amount, a nearby date and the check number on the line),
    with whether one is already matched to it."""
    from core import features

    if not features.enabled("bank_feeds"):
        return []
    from ledger.bankfeeds import matching

    out = []
    for row in matching.suggestions():
        for c in row["candidates"]:
            if c.kind == "returned" and c.object_id == returned.reversal_id:
                out.append(row["line"])
    return out


def matched_line(returned: ReturnedCheck):
    from ledger.bankfeeds import matching

    m = (
        matching.active_matches()
        .filter(kind="returned", object_id=returned.reversal_id)
        .select_related("transaction")
        .first()
    )
    return m.transaction if m else None


def match(returned: ReturnedCheck, line_id: int, *, actor, request=None):
    from ledger.bankfeeds import matching
    from ledger.models import BankTransaction

    line = BankTransaction.objects.filter(pk=line_id).first()
    if line is None or line not in bank_lines(returned):
        raise ReturnedCheckError("Choose one of the bank lines shown.")
    return matching.confirm(
        line, kind="returned", object_id=returned.reversal_id, actor=actor, request=request
    )


def for_entry(user, entry_id: int):
    return ReturnedCheck.objects.for_user(user).filter(payment_id=entry_id).first()


def take_back_check_fee(payment: LedgerEntry, *, request=None) -> None:
    """A check payment taken back (returned by the bank, or reversed as
    entered in error) was never a payment by check: its convenience fee
    (D-FEES) is reversed with it (the returned-check fee, if any, is charged
    as usual). A payment or fee moved to another account (``moved_from``)
    is followed: the fee's copy still standing is reversed (0.129.0 review
    BUG-002)."""
    from ledger import services
    from ledger.models_collect import CheckFee

    if payment.kind != EntryKind.PAYMENT:
        return
    first = services.first_of(payment)
    row = (
        CheckFee.objects.unscoped("check payment taken back: its fee").filter(payment=first).first()
    )
    if row is None:
        return
    fee = services.live_copy(row.fee)
    if fee is None:
        return
    from core.policy import SYSTEM

    services.reverse_entry(
        fee, reason="The check payment was taken back", actor=SYSTEM, request=request
    )
