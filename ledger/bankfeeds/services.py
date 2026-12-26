"""Bank feed services: accounts, storing lines, importing files, balances.

The SimpleFIN feed is ``feed.py`` (re-exported here); statement import with
a preview is ``imports.py``.

Every function takes an explicit actor and checks the policy itself. Audit
metadata carries ids and counts only: never descriptions, amounts of single
lines, tokens or account numbers.
"""

from __future__ import annotations

import datetime
from collections import Counter, defaultdict

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.services import record_event
from core import features
from core.policy import SYSTEM, require
from ledger.bankfeeds import csvfile, ofx
from ledger.bankfeeds.base import (
    AccountInfo,
    BankFeedError,
    TransactionInfo,
    clean_check_number,
    clean_description,
    clean_text,
)
from ledger.bankfeeds.providers import FileProvider
from ledger.models import (
    BankBalance,
    BankConnection,
    BankConnectionStatus,
    BankProvider,
    BankTransaction,
    BankTransactionSource,
)


def _user(actor):
    return None if actor is SYSTEM else actor


def feature_on(request=None) -> bool:
    return features.enabled("bank_feeds", request)


def live_lines():
    """Bank lines in the books: every line not voided by an import reversal
    (D123). Balances, matching, coding, duplicate checks and the close read
    these only."""
    return BankTransaction.objects.filter(void__isnull=True)


VOIDED_LINE = (
    "This bank line was taken out of the books when its import was reversed: "
    "it cannot be coded, matched or used to clear a check."
)


def is_voided(line_id) -> bool:
    """True when the bank line was voided by an import reversal (D123). Read
    fresh from the database: a caller's copy of the line may predate it."""
    return BankTransaction.objects.filter(pk=line_id, void__isnull=False).exists()


def live_balances():
    """Bank balances not from a reversed statement import."""
    return BankBalance.objects.exclude(statement_import__batch__reversal__isnull=False)


def connections():
    return BankConnection.objects.exclude(status=BankConnectionStatus.DISCONNECTED)


# --- Accounts ------------------------------------------------------------------------------


def add_file_account(
    *,
    display_name: str,
    institution_name: str = "",
    last_four_digits: str = "",
    actor,
    request=None,
) -> BankConnection:
    """A bank account kept up to date by importing statement files."""
    require(actor, "bank_feed.import")
    name = clean_text(display_name, 80)
    if not name:
        raise BankFeedError("Give the account a name, e.g. Operating checking.")
    digits = (last_four_digits or "").strip()
    if digits and not (digits.isdigit() and len(digits) == 4):
        raise BankFeedError("Enter only the last four digits of the account number.")
    conn = BankConnection.objects.create(
        provider=BankProvider.FILE,
        display_name=name,
        institution_name=clean_text(institution_name, 80),
        account_last_four=digits,
        created_by=actor,
    )
    record_event(
        "bank_feed.connected",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={"connection_id": conn.pk, "provider": "file"},
    )
    return conn


# --- Storing lines -------------------------------------------------------------------------


def store_lines(conn, lines, *, source, actor, statement=None) -> tuple[int, int]:
    """Insert lines not seen before on this connection. (new, already there)."""
    require(actor, "bank_feed.import")
    by_id = {}
    for line in lines:
        by_id.setdefault(line.bank_id, line)
    with transaction.atomic():
        # One at a time per account, so a second sync sees the first one's lines
        # and the count is of lines really added.
        BankConnection.objects.select_for_update().get(pk=conn.pk)
        return _store(conn, by_id, source=source, actor=actor, statement=statement)


def _store(conn, by_id, *, source, actor, statement) -> tuple[int, int]:
    existing = set(
        live_lines()
        .filter(connection=conn, bank_id__in=list(by_id))
        .values_list("bank_id", flat=True)
    )
    # A line re-imported after its first import was reversed gets its own id
    # (the voided row keeps the original one, D123).
    voided = set(
        BankTransaction.objects.filter(
            connection=conn, bank_id__in=list(by_id), void__isnull=False
        ).values_list("bank_id", flat=True)
    )
    for bank_id in list(by_id):
        if bank_id in voided and bank_id not in existing:
            n, new_id = 1, f"{bank_id[:240]}~r1"
            taken = set(
                BankTransaction.objects.filter(
                    connection=conn, bank_id__startswith=f"{bank_id[:240]}~r"
                ).values_list("bank_id", flat=True)
            )
            while new_id in taken:
                n += 1
                new_id = f"{bank_id[:240]}~r{n}"
            line = by_id.pop(bank_id)
            by_id[new_id] = TransactionInfo(
                new_id,
                line.posted_on,
                line.amount_cents,
                line.description,
                line.kind,
                getattr(line, "check_number", ""),
            )
    fresh = [
        BankTransaction(
            connection=conn,
            bank_id=bank_id,
            posted_on=line.posted_on,
            amount_cents=line.amount_cents,
            description=clean_description(line.description),
            kind=clean_text(line.kind, 40),
            source=source,
            imported_by=_user(actor),
            statement_import=statement,
            check_number=clean_check_number(getattr(line, "check_number", "")),
        )
        for bank_id, line in by_id.items()
        if bank_id not in existing
    ]
    BankTransaction.objects.bulk_create(fresh, ignore_conflicts=True)
    return len(fresh), len(existing)


def store_balance(conn, balance, source, statement=None) -> None:
    if balance is not None:
        BankBalance.objects.create(
            connection=conn,
            as_of=balance.as_of,
            balance_cents=balance.balance_cents,
            source=source,
            statement_import=statement,
        )


# --- Importing statement files -----------------------------------------------------------


def _file_target(conn: BankConnection) -> None:
    if conn.status == BankConnectionStatus.DISCONNECTED:
        raise BankFeedError("This account is disconnected.")


def _pick_account(accounts: list[AccountInfo], conn: BankConnection) -> AccountInfo:
    if len(accounts) == 1:
        return accounts[0]
    same = [a for a in accounts if conn.account_last_four and a.last_four == conn.account_last_four]
    if len(same) == 1:
        return same[0]
    raise BankFeedError(
        "The file holds several accounts; add the last four digits to this account so the "
        "right one is imported."
    )


def import_ofx(conn: BankConnection, data: bytes, *, actor, request=None) -> dict:
    require(actor, "bank_feed.import")
    _file_target(conn)
    statement = ofx.parse(data)
    provider = FileProvider.from_ofx(statement)
    account = _pick_account(provider.list_accounts(), conn)
    if conn.account_last_four and account.last_four and account.last_four != conn.account_last_four:
        raise BankFeedError(
            f"This file is for the account ending {account.last_four}, not "
            f"{conn.account_last_four}."
        )
    lines = provider.transactions(account.external_id, datetime.date(1900, 1, 1))
    with transaction.atomic():
        new, seen = store_lines(conn, lines, source=BankTransactionSource.OFX, actor=actor)
        store_balance(conn, provider.balance(account.external_id), BankTransactionSource.OFX)
        if not conn.account_last_four and account.last_four:
            conn.account_last_four = account.last_four
            conn.save(update_fields=["account_last_four"])
    return _imported(conn, "ofx", new, seen, statement.skipped, actor, request)


def import_csv(conn: BankConnection, text: str, mapping, *, actor, request=None) -> dict:
    require(actor, "bank_feed.import")
    _file_target(conn)
    lines, skipped = csvfile.parse(text, mapping)
    with transaction.atomic():
        new, seen = store_lines(conn, lines, source=BankTransactionSource.CSV, actor=actor)
    return _imported(conn, "csv", new, seen, skipped, actor, request)


def _apply_coding_rules() -> None:
    """Books (D69): code the new lines by the board's rules at once."""
    if not features.enabled("books"):
        return
    from ledger.books.coding import apply_rules

    transaction.on_commit(apply_rules)


def _imported(conn, source, new, seen, skipped, actor, request) -> dict:
    if new:
        _apply_coding_rules()
    record_event(
        "bank_feed.imported",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={
            "connection_id": conn.pk,
            "source": source,
            "new": new,
            "seen": seen,
            "skipped": skipped,
        },
    )
    return {"new": new, "seen": seen, "skipped": skipped}


# --- Statement balance from the feed -------------------------------------------------------


FEEDS = (BankTransactionSource.SIMPLEFIN, BankTransactionSource.STRIPE_FA)


MAX_CHOICES = 32


def closing_choices(balance) -> tuple[int, ...]:
    """What the balance may have been at the end of its date. A statement's is one
    already; the feed's was read during the day, so the lines of that day which the feed
    brought after it are added (a line is stored with the balance that has it). Of a line
    that only a statement file brought later nobody can say from this balance whether it
    had it (the feed's own copy is left out): then one answer without it and one with it, and
    of several such lines one for each part of them that may have been in it."""
    if balance.source not in FEEDS:
        return (balance.balance_cents,)
    that_day = BankTransaction.objects.filter(
        connection_id=balance.connection_id, posted_on=balance.as_of
    ).exclude(source=BankTransactionSource.ENTERED)
    read_at = balance.recorded_at
    came = Counter()  # after the balance was read, and still here
    by_file = Counter()  # those of them a statement file brought
    here = defaultdict(list)  # in the account when it was read: when each came
    voided_since, voided_before = Counter(), defaultdict(list)
    for cents, text, check, at, voided, source in that_day.values_list(
        "amount_cents", "description", "check_number", "imported_at", "void__voided_at", "source"
    ):
        key = (cents, text.casefold(), check)
        if at > read_at:
            came[key] += voided is None
            by_file[key] += voided is None and source not in FEEDS
        elif voided is None:
            here[key].append(at)
        elif voided > read_at:
            here[key].append(at)
            voided_since[key] += 1
        else:
            voided_before[key].append(voided)
    # A line imported again after a reversal was in the balance already: the same
    # amount and words. One put back before the balance was read is not still to come;
    # a line that was there all along is another one, not the one put back.
    again = voided_since.copy()
    for key, voids in voided_before.items():
        put_back = sum(at > min(voids) for at in here[key])
        again[key] += max(len(voids) - put_back, 0)
    later = came - again
    unsure = later & by_file
    least = balance.balance_cents + _total(later - unsure)
    some = any(cents for cents, _text, _check in unsure)  # two may cancel out: still unsure
    return _with_some(least, unsure) if some else (least,)


def _with_some(least: int, unsure: Counter) -> tuple[int, ...]:
    """``least`` with none, any and all of the ``unsure`` lines: those two alone when there
    are more than ``MAX_CHOICES`` ways, as any figure would fit one then."""
    ways = {least}
    for cents, _text, _check in unsure.elements():
        ways |= {way + cents for way in ways}
        if len(ways) > MAX_CHOICES:
            return (least, least + _total(unsure))
    last = least + _total(unsure)
    return (least, *sorted(ways - {least, last}), last)


def _total(lines: Counter) -> int:
    return sum(cents for cents, _text, _check in lines.elements())


def closing_cents(balance) -> int | None:
    """The balance at the end of its date. Where the balance itself can't say
    (``closing_choices``) the bank's next one does (owner, #595): less the lines between,
    it is one of them. None while there is no next one, or when it fits neither."""
    choices = closing_choices(balance)
    if len(choices) == 1:
        return choices[0]
    after = (
        live_balances()
        .filter(connection_id=balance.connection_id, as_of__gt=balance.as_of)
        .order_by("as_of", "-id")
        .first()
    )
    closing = closing_cents(after) if after else None
    if closing is None:
        return None
    worked_out = closing - _moved(balance.connection_id, balance.as_of, after.as_of)
    return worked_out if worked_out in choices else None


def _moved(connection_id: int, after: datetime.date, through: datetime.date) -> int:
    lines = live_lines().filter(
        connection_id=connection_id, posted_on__gt=after, posted_on__lte=through
    )
    return lines.aggregate(t=Sum("amount_cents"))["t"] or 0


def feed_balance(conn: BankConnection, on: datetime.date) -> int | None:
    """The account's balance at the end of ``on``, worked out from the nearest
    balance the bank reported and the lines between; None when unknown."""
    return balance_on(conn, on)[0]


def balance_on(conn: BankConnection, on: datetime.date) -> tuple[int | None, bool]:
    """``feed_balance``, and whether it is only unknown because nobody can say yet if the
    bank's balance had a line that came from a statement file (``closing_cents``)."""
    after = live_balances().filter(connection=conn, as_of__gte=on).order_by("as_of", "-id").first()
    if after is not None:
        closing = closing_cents(after)
        return (
            (None, True) if closing is None else (closing - _moved(conn.pk, on, after.as_of), False)
        )
    before = live_balances().filter(connection=conn, as_of__lt=on).order_by("-as_of", "-id")
    before = before.first()
    synced = conn.last_synced_at and timezone.localdate(conn.last_synced_at) >= on
    if before is None or not synced:
        return None, False
    closing = closing_cents(before)
    return (None, True) if closing is None else (closing + _moved(conn.pk, before.as_of, on), False)


# --- For the online-payments reconciliation (payments.sync) --------------------------------


def lines_between(start: datetime.date, end: datetime.date) -> list[tuple[int, datetime.date, int]]:
    """Money in and out (id, posted date, signed cents) on every connected
    account between ``start`` and ``end``, for matching Stripe payouts to the
    bank: a payout is a deposit, a negative payout (refunds and disputes
    exceed the payments) is Stripe's withdrawal of that amount."""

    return list(
        live_lines()
        .filter(posted_on__gte=start, posted_on__lte=end)
        .exclude(amount_cents=0)
        .order_by("posted_on", "id")
        .values_list("id", "posted_on", "amount_cents")
    )


def matched_payouts() -> dict[int, int]:
    """Stripe payouts a person matched to a bank line (payout pk -> bank line
    id), from the confirmed, not undone, bank matches."""
    from ledger.bankfeeds.matching import active_matches

    return dict(active_matches().filter(kind="payout").values_list("object_id", "transaction_id"))


def matched_line_ids() -> set[int]:
    """Bank lines a person matched to any cash-book item."""
    from ledger.bankfeeds.matching import active_matches

    return set(active_matches().values_list("transaction_id", flat=True))


def _payout_lines():
    """The lines payouts are looked for among: the primary account's when it has any
    (payouts land there; another account may go back or on further), with those an
    earlier primary account has from before them (#619); else all."""
    from django.db.models import Min, Q

    from ledger.books import funds
    from ledger.books.models import BankAccountSetup

    primary = funds.primary()
    if primary is not None:
        own = live_lines().filter(connection_id=primary.connection_id)
        first = own.aggregate(m=Min("posted_on"))["m"]
        if first is not None:
            earlier = BankAccountSetup.objects.filter(was_primary=True).values("connection_id")
            return live_lines().filter(
                Q(connection_id=primary.connection_id)
                | Q(connection_id__in=earlier, posted_on__lt=first)
            )
    return live_lines()


def lines_from() -> datetime.date | None:
    """The oldest posted date the bank feed holds: nothing is known before it."""
    from django.db.models import Min

    return _payout_lines().aggregate(m=Min("posted_on"))["m"]


def lines_through() -> datetime.date | None:
    """The newest posted date the bank feed holds, so callers only compare
    dates the bank has actually reported."""
    from django.db.models import Max

    return _payout_lines().aggregate(m=Max("posted_on"))["m"]


# The SimpleFIN feed (D123) lives in feed.py; its entry points are offered here
# too, where callers have always found the bank feed's services.
# Bank connections (D148): several at once, each with its own key entry.
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    add as add_connection,
)
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    for_credential as connection_for_credential,
)
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    live as live_connections,
)
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    overview as connection_overview,
)
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    remove as remove_connection,
)
from ledger.bankfeeds.connections import (  # noqa: E402, F401
    rename as rename_connection,
)
from ledger.bankfeeds.feed import (  # noqa: E402, F401
    disconnect,
    needs_attention,
    sync,
    sync_all,
)
