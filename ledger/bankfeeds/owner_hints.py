"""Owner suggestions for bank deposits without a reference (0.48.0, D123).

Owner money is never matched on the amount alone (D123): in a 44-home
community most homes pay the same $40. A deposit line that carries no
deposit reference or check number used to stay unmatched for a person to
assign. Now, when its bank description names an owner, the workbench
*suggests* that owner's account:

* the last name of an owner on the account (the last word of the name as
  the register has it, suffixes such as Jr or III left out; 3 letters at
  least), or
* the home's street number and street name ("12 Oak Creek", the suffix
  Lane/Ln, Road/Rd... left out on both sides),

compared as whole words after normalising (upper case, punctuation and
accents dropped). Nothing is ever matched automatically, not even by the
books' automatic matching: a board member confirms the suggestion with one
click (``confirm``, ``books.reconcile_match``). Confirming matches the bank
line to the deposit holding that account's payment of the same amount when
there is one, else records the payment on that account (dated the bank
line's day), deposits it and matches it, in one transaction, audited
(``bank_feed.owner_match_confirmed``: ids and the reason, never a name).
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass

from django.db import transaction

from audit.services import record_event
from core.policy import require
from core.scoping import system_access
from ledger.bankfeeds.base import BankFeedError

NAME, ADDRESS = "name", "address"
WHY_WORDS = {NAME: "the owner's last name", ADDRESS: "the home's street address"}
MIN_NAME = 3
MAX_PER_LINE = 3
NAME_SUFFIXES = frozenset({"JR", "SR", "II", "III", "IV", "V", "ESQ", "MD", "PHD"})
STREET_SUFFIXES = frozenset(
    {
        "STREET", "ST", "ROAD", "RD", "LANE", "LN", "DRIVE", "DR", "COURT", "CT", "AVENUE",
        "AVE", "AV", "CIRCLE", "CIR", "PLACE", "PL", "WAY", "WY", "BOULEVARD", "BLVD",
        "TERRACE", "TER", "TRAIL", "TRL", "PIKE", "PKWY", "PARKWAY", "RUN", "LOOP", "PATH",
        "ROW", "SQUARE", "SQ", "HOLLOW", "HOLW",
    }
)  # fmt: skip
# Words a bank puts in every description: never an owner's name.
BANK_WORDS = frozenset(
    {
        "DEPOSIT", "MOBILE", "ACH", "CREDIT", "TRANSFER", "ZELLE", "FROM", "PAYMENT", "HOA",
        "ONLINE", "BRANCH", "ATM", "CHECK", "WIRE", "BANK", "THE", "AND",
    }
)  # fmt: skip


def words(text: str) -> list[str]:
    """Upper-case words without accents or punctuation ("O'Neil" is ONEIL)."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).upper()
    text = re.sub("['\u2019`]", "", text)
    return re.findall(r"[A-Z0-9]+", text)


def last_name(display_name: str) -> str:
    parts = [w for w in words(display_name) if w not in NAME_SUFFIXES]
    if not parts:
        return ""
    name = parts[-1]
    return name if len(name) >= MIN_NAME and not name.isdigit() and name not in BANK_WORDS else ""


def street_words(address: str) -> list[str]:
    """The street number and name of an address's first line, without the
    suffix: "12 Oak Creek Lane" is [12, OAK, CREEK]; [] without a number."""
    first = (address or "").strip().splitlines()
    first = first[0].split(",")[0] if first else ""
    parts = words(first)
    if len(parts) < 2 or not parts[0].isdigit():
        return []
    name = parts[1:]
    while len(name) > 1 and name[-1] in STREET_SUFFIXES:
        name = name[:-1]
    return [parts[0].lstrip("0") or "0", *name]


def _contains(haystack: list[str], needle: list[str]) -> bool:
    if not needle:
        return False
    n = len(needle)
    return any(haystack[i : i + n] == needle for i in range(len(haystack) - n + 1))


@dataclass(frozen=True)
class OwnerHint:
    lot_id: int
    account_id: int
    lot_label: str
    account_number: str
    why: str  # name | address

    @property
    def why_words(self) -> str:
        return WHY_WORDS[self.why]


def _accounts_on(day: datetime.date) -> list[dict]:
    from community.models import Account, Ownership

    with system_access("bank matching: owner suggestions"):
        accounts = list(Account.objects.active(day).select_related("lot"))
        names: dict[int, set[str]] = {}
        for account_id, name in (
            Ownership.objects.active(day)
            .filter(account__isnull=False)
            .values_list("account_id", "person__display_name")
        ):
            last = last_name(name)
            if last:
                names.setdefault(account_id, set()).add(last)
    return [
        {
            "account": a,
            "names": names.get(a.pk, set()),
            "street": street_words(a.lot.street_address),
        }
        for a in accounts
    ]


def hints_for(
    line, cache: dict | None = None, *, most: int | None = MAX_PER_LINE
) -> list[OwnerHint]:
    """The owner accounts a money-in bank line's description names (by last
    name or street address), at most ``most`` (None: all); [] for money out or no name."""
    if line.amount_cents <= 0:
        return []
    text = words(line.description)
    if not text:
        return []
    cache = {} if cache is None else cache
    if line.posted_on not in cache:
        cache[line.posted_on] = _accounts_on(line.posted_on)
    found: list[OwnerHint] = []
    for row in cache[line.posted_on]:
        account = row["account"]
        why = ""
        if _contains(text, row["street"]):
            why = ADDRESS
        elif any(name in text for name in row["names"]):
            why = NAME
        if why:
            found.append(
                OwnerHint(account.lot_id, account.pk, account.lot.label, account.number, why)
            )
    found.sort(key=lambda h: (h.why != ADDRESS, h.lot_label))
    return found[:most]


def suggestions(
    lines, *, referenced: set[int] | None = None, most: int | None = MAX_PER_LINE
) -> list[dict]:
    """Owner suggestions for the money-in lines that the referenced matching
    found nothing for (``referenced``: ids of lines that have a candidate)."""
    referenced = referenced or set()
    cache: dict = {}
    out = []
    for line in lines:
        if line.pk in referenced or line.amount_cents <= 0:
            continue
        for hint in hints_for(line, cache, most=most):
            out.append({"line": line, "hint": hint})
    return out


def _deposit_for(line, account_id: int):
    """An open deposit of the line's amount, near its date, whose payments
    are all on ``account_id``."""
    from ledger.bankfeeds import matching
    from ledger.models import DepositItem

    for c in matching._open_items(line.posted_on):
        if c.kind != "deposit" or c.amount_cents != line.amount_cents:
            continue
        if abs((line.posted_on - c.on).days) > matching.DEPOSIT_DAYS:
            continue
        with system_access("bank matching: deposit accounts"):
            on = set(
                DepositItem.objects.filter(batch_id=c.object_id).values_list(
                    "entry__account_id", flat=True
                )
            )
        if on == {account_id}:
            return c
    return None


def _payment_for(line, account_id: int):
    """The payment of the line's amount already recorded on ``account_id`` near
    its date and not deposited yet: its receipt is this line, never a second
    credit. More than one: a person says which."""
    from ledger import accounting as acc
    from ledger.bankfeeds import matching

    found = [
        e
        for e in acc.undeposited_payments()
        if e.account_id == account_id
        and -e.amount_cents == line.amount_cents
        and abs((line.posted_on - e.posted_on).days) <= matching.DEPOSIT_DAYS
    ]
    if len(found) > 1:
        raise BankFeedError(
            f"{len(found)} payments of this amount are already recorded on this account and "
            "not deposited yet. Put the right one in a deposit first, then match this line."
        )
    return found[0] if found else None


def confirm(line, *, lot_id: int, account_id: int, actor, request=None):
    """A board member confirms an owner suggestion (one click). Returns the
    ``BankMatch``."""
    from community.models import Lot
    from ledger import accounting as acc
    from ledger import services as ledger
    from ledger.bankfeeds import matching
    from ledger.bankfeeds import services as bank_services
    from ledger.books.close import refuse_match_into_closed
    from ledger.models import AccountingSetup, BankMatch

    require(actor, "books.reconcile_match")
    hint = next(
        (h for h in hints_for(line) if h.lot_id == lot_id and h.account_id == account_id), None
    )
    if hint is None:
        raise BankFeedError("This bank line does not name that owner's account.")

    def refuse_taken():
        if bank_services.is_voided(line.pk):
            # Its statement import was taken back since the page was opened (#399).
            raise BankFeedError(bank_services.VOIDED_LINE)
        if line.pk in matching._taken()[0]:
            raise BankFeedError("This bank line is already matched.")
        matching.refuse_coded(line)
        refuse_match_into_closed(line, line.posted_on, error=BankFeedError)

    # Before the own-matter step, which records a sole board member's (#456).
    refuse_taken()
    # Own matters (D65, D87) on both branches, also when a deposit is
    # already there and no payment is recorded (CodeRabbit sweep).
    with system_access("own matter: owner suggestion"):
        own_lot = Lot.objects.get(pk=lot_id)
    try:
        ledger._refuse_own(actor, own_lot, "record_payment", request)
        ledger._refuse_own_account(actor, account_id, "record_payment", request)
    except ledger.LedgerError as exc:
        raise BankFeedError(str(exc)) from exc
    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        refuse_taken()
        existing = _deposit_for(line, account_id)
        if existing is not None:
            # The deposit's own date too: one of a closed month stays in the
            # account it was in (D70, catch-up #399).
            refuse_match_into_closed(line, existing.on, error=BankFeedError)
            deposit_id, recorded = existing.object_id, False
        else:
            entry = _payment_for(line, account_id)
            recorded = entry is None
            if entry is None:
                with system_access("bank matching: owner payment"):
                    lot = Lot.objects.get(pk=lot_id)
                entry = ledger.record_payment(
                    lot=lot,
                    amount_cents=line.amount_cents,
                    received_on=line.posted_on,
                    method="bank",
                    account_id=account_id,
                    actor=actor,
                    request=request,
                )
            deposit = acc.create_deposit(
                entry_ids=[entry.pk],
                deposited_on=line.posted_on,
                bank_reference=f"Bank line {line.pk}",
                actor=actor,
                request=request,
            )
            deposit_id = deposit.pk
        match = BankMatch.objects.create(
            transaction=line, kind="deposit", object_id=deposit_id, confirmed_by=actor
        )
    record_event(
        "bank_feed.owner_match_confirmed",
        actor=actor,
        request=request,
        target=match,
        metadata={
            "connection_id": line.connection_id,
            "lot_id": lot_id,
            "account_id": account_id,
            "deposit_id": deposit_id,
            "why": hint.why,
            "payment_recorded": recorded,
        },
    )
    return match
