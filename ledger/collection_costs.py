"""Charging a collection notice's mailing cost to the owner (D155).

The owner asked (2026-11-30) that the cost of mailing collection notices be
added to the owner's account. The Uniform Planned Community Act lets the
association recover collection costs only as the Declaration provides
(68 Pa.C.S. § 5302(a)(10)-(12), § 5315), so nothing is charged unless the
board records ``collections.mailing_costs_chargeable`` = yes with its
citation (Community settings, Collection policy).

* ``charge(letter, amount_cents, how=..., mailing_id=..., actor=...)``: one
  charge per letter, a collection cost (``legal_cost``, "Collection costs and
  attorney fees"; owner 2026-11-30, not an "other charge") on the case's
  account (the account whose arrears the case is about, even after a sale)
  described "Collection cost: mailing of <notice> (<citation>)", through
  ``services.post_charge`` so the usual
  guards hold (``ledger.manage``: board or manager; never the person's own
  home or account; not in a closed month). It reverses like any collection
  cost: a board decision (``legal.post_costs``, D146). An append-only
  ``CollectionMailingCost`` row links the letter, the mailing and the entry.
* ``how`` is "service" (the print-and-mail service's price for the letter's
  pieces, charged by the person who clicked Send, as part of that click) or
  "by_hand" (the postage a person entered for a notice the board mailed
  itself).

Audit: ids and amounts only.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction

from audit.services import record_event
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounts, services
from ledger.models import EntryKind, LetterKind
from ledger.models_collect import CollectionMailingCost

RULE = "collections.mailing_costs_chargeable"
MAX_BY_HAND_CENTS = 10_000  # $100: postage for one notice is far below this


class MailingCostError(ValueError):
    """A refusal with a message safe to show."""


def allowed() -> tuple[bool, str]:
    """(the rule says yes with a citation, the citation)."""
    from community.rules import rule_with_citation

    value, citation = rule_with_citation(RULE)
    return bool(value) and bool((citation or "").strip()), (citation or "").strip()


def explanation() -> str:
    ok, _citation = allowed()
    if ok:
        return ""
    return (
        "Mailing costs are not charged to the owner: the board has not recorded, with its "
        "citation, that the Declaration or the collection policy allows it (Community "
        "settings, Collection policy)."
    )


def description(letter, citation: str) -> str:
    kind = LetterKind(letter.kind).label if letter.kind in LetterKind.values else "notice"
    return f"Collection cost: mailing of {kind.lower()} ({citation})"[:200]


def existing(letter) -> CollectionMailingCost | None:
    with system_access("collection mailing cost"):
        return CollectionMailingCost.objects.filter(letter=letter).first()


def charged_for(mailing_ids) -> dict[int, int]:
    """{mailing id: cents} of the mailing costs still on owners' accounts (not
    reversed) for these mailings."""
    if not mailing_ids:
        return {}
    with system_access("collection mailing costs of letters not sent"):
        rows = CollectionMailingCost.objects.filter(
            mailing_id__in=list(mailing_ids), entry__reversed_by__isnull=True
        )
        return dict(rows.values_list("mailing_id", "amount_cents"))


def charge(
    letter, amount_cents: int, *, how: str, mailing_id=None, actor, request=None, sender=None
):
    """Charge ``amount_cents`` for mailing ``letter`` to the case's account.
    ``sender``: who clicked Send, kept on the record when the portal (SYSTEM)
    enters the cost once the service took the letter."""
    ok, citation = allowed()
    if not ok:
        raise MailingCostError(explanation())
    if how not in (CollectionMailingCost.SERVICE, CollectionMailingCost.BY_HAND):
        raise MailingCostError("Unknown type of mailing cost.")
    if amount_cents <= 0:
        raise MailingCostError("Enter the postage paid.")
    if how == CollectionMailingCost.BY_HAND and amount_cents > MAX_BY_HAND_CENTS:
        raise MailingCostError("That is more than the postage for one notice: check the amount.")
    with system_access("collection mailing cost"):
        case = letter.case
        lot = case.lot
    if case.state in ("closed",):
        raise MailingCostError("This case is closed.")
    from comms import papermail

    account_id = accounts.case_account_id(case)
    if papermail.case_costs_misplaced(case):  # the buyers never pay it
        raise MailingCostError(papermail.CASE_ACCOUNT_CLOSED)
    try:
        with transaction.atomic():
            if existing(letter) is not None:
                raise MailingCostError("This notice's mailing cost is already on the account.")
            entry = services.post_charge(
                lot=lot,
                kind=EntryKind.LEGAL_COST,
                amount_cents=amount_cents,
                description=description(letter, citation),
                account_id=account_id,
                collection_cost_citation=citation,
                actor=actor,
                request=request,
            )
            row = CollectionMailingCost.objects.create(
                letter=letter,
                entry=entry,
                mailing_id=mailing_id,
                amount_cents=amount_cents,
                citation=citation[:200],
                how=how,
                recorded_by=sender or actor,
            )
    except services.LedgerError as exc:
        raise MailingCostError(str(exc)) from exc
    except IntegrityError as exc:
        raise MailingCostError("This notice's mailing cost is already on the account.") from exc
    record_event(
        "collections.mailing_cost_charged",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=row,
        metadata={
            "case_id": case.pk,
            "letter_id": letter.pk,
            "entry_id": entry.pk,
            "amount_cents": amount_cents,
            "how": how,
        },
    )
    return row
